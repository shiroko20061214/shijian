# -*- coding: utf-8 -*-
"""
qlogo —— 腾讯公开头像服务（免鉴权）

能拿到什么（2026-12 实测）
-------------------------
**只有头像，没有昵称。**

    群/频道   https://p.qlogo.cn/gh/{群号}/{群号}/{size}/
    用户      https://q1.qlogo.cn/g?b=qq&nk={QQ}&s={size}

    size = 0(原图) / 40 / 100 / 140 / 640

昵称拿不到。以下接口全部要求登录态：
    users.qzone.qq.com/fcg-bin/cgi_get_portrait.fcg    → need login
    users.qzone.qq.com/cgi-bin/user/cgi_personal_card  → HTTP 500
    qun.qq.com/cgi-bin/qun_mgr/search_group_members    → no login
所以昵称只能来自本机 `profile_info.db`（见 localprofile.py）。

重要：默认头像识别
-----------------
不存在的号码**不会**返回 404，而是返回一张默认占位图：

    群默认图  1657 B  md5=fc691036c2bf...
    用户默认图 5894 B  md5=4700116072a9...

实测 3 个假号码返回完全相同的字节。所以判真伪要看**内容指纹**，
不能只看 HTTP 200——否则界面会给每个不存在的号码都显示同一张灰头像。

本模块内置这两个默认图的指纹，命中即视为"无真实头像"，
让界面回退到首字色块。
"""
from __future__ import annotations

import hashlib
import threading
import urllib.request
from typing import Optional

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

SIZES = (0, 40, 100, 140, 640)
DEFAULT_GROUP_SIZE = 100
DEFAULT_USER_SIZE = 100

# 默认占位图指纹（实测：所有不存在的号码返回同一张，但各尺寸不同）
#   size    群默认图            用户默认图
#   0     —                   971 B  bad9cbb852b2
#   40    —                   971 B  bad9cbb852b2
#   100   1657 B fc691036c2bf  5894 B 4700116072a9
#   140   —                   971 B  bad9cbb852b2
#   640   —                   971 B  bad9cbb852b2
_PLACEHOLDER: dict[tuple[str, int], tuple[int, str]] = {
    ("group", 100): (1657, "fc691036c2bf"),
    ("private", 0): (971, "bad9cbb852b2"),
    ("private", 40): (971, "bad9cbb852b2"),
    ("private", 100): (5894, "4700116072a9"),
    ("private", 140): (971, "bad9cbb852b2"),
    ("private", 640): (971, "bad9cbb852b2"),
}
# 通用兜底：971 B 那张小灰图在多个尺寸复用
_PLACEHOLDER_ANY = (971, "bad9cbb852b2")

_lock = threading.Lock()
_cache: dict[str, Optional[str]] = {}   # url -> 'ok' | 'placeholder' | 'error'


def group_url(gid, size: int = DEFAULT_GROUP_SIZE) -> str:
    g = str(gid or "").strip()
    if not g.isdigit() or not (5 <= len(g) <= 12):
        return ""
    return f"https://p.qlogo.cn/gh/{g}/{g}/{size if size in SIZES else DEFAULT_GROUP_SIZE}/"


def user_url(qq, size: int = DEFAULT_USER_SIZE) -> str:
    q = str(qq or "").strip()
    if not q.isdigit() or not (5 <= len(q) <= 12):
        return ""
    return f"https://q1.qlogo.cn/g?b=qq&nk={q}&s={size if size in SIZES else DEFAULT_USER_SIZE}"


def url_for(kind: str, ident, size: int = 100, original: bool = False) -> str:
    """kind: 'group' | 'private'；original=True 取原图。"""
    s = 0 if original else size
    return group_url(ident, s) if kind == "group" else user_url(ident, s)


def _classify(kind: str, size: int, blob: bytes) -> str:
    """判断返回的是真头像还是默认占位图。"""
    if not blob:
        return "error"

    md5 = hashlib.md5(blob).hexdigest()
    # 该尺寸的已知默认图
    known = _PLACEHOLDER.get((kind, size))
    if known and len(blob) == known[0] and md5.startswith(known[1]):
        return "placeholder"
    # 跨尺寸复用的小灰图
    if len(blob) == _PLACEHOLDER_ANY[0] and md5.startswith(_PLACEHOLDER_ANY[1]):
        return "placeholder"

    head = blob[:4]
    if head == b"\x89PNG" or blob[:2] == b"\xff\xd8" or head == b"RIFF":
        return "ok"
    return "error"


def check(kind: str, ident, size: int = 100, timeout: float = 6.0) -> str:
    """
    探测头像状态，返回 'ok' | 'placeholder' | 'error'。

    结果缓存（同一会话内不重复请求）。
    """
    url = url_for(kind, ident, size)
    if not url:
        return "error"
    with _lock:
        if url in _cache:
            return _cache[url] or "error"

    state = "error"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            blob = r.read(200 << 10)
        state = _classify(kind, size, blob)
    except Exception:                                         # noqa: BLE001
        state = "error"

    with _lock:
        _cache[url] = state
    return state


def has_avatar(kind: str, ident, size: int = 100) -> bool:
    """该号码是否有真实头像（排除默认占位图）。"""
    return check(kind, ident, size) == "ok"


def describe() -> dict:
    """能力说明，供界面/文档展示。"""
    return {
        "avatar": True,
        "nickname": False,
        "sizes": list(SIZES),
        "default_avatar_bytes": {f"{k[0]}_{k[1]}": v[0] for k, v in _PLACEHOLDER.items()},
        "note": "腾讯公开服务只提供头像图片；昵称需登录态，无法免鉴权获取。",
        "endpoints": {
            "group": "https://p.qlogo.cn/gh/{群号}/{群号}/{size}/",
            "user": "https://q1.qlogo.cn/g?b=qq&nk={QQ}&s={size}",
        },
        "nickname_sources": [
            "本机 profile_info.db（推荐，见 localprofile.py）",
            "通讯录 CSV/JSON 导入（见 archive_profiles.py）",
        ],
    }


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        pass

    print("能力：", describe()["note"])
    print()
    targets = [("group", "<GROUP_ID>"), ("group", "999999991"),
               ("private", "<QQ>"), ("private", "999999991")]
    for kind, ident in targets:
        state = check(kind, ident)
        label = {"ok": "✓ 真实头像", "placeholder": "○ 默认占位图",
                 "error": "✗ 失败"}[state]
        print(f"  {kind:<8} {ident:<14} {label}")
