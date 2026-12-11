# -*- coding: utf-8 -*-
r"""
pictures —— 聊天图片：优先本地缓存，可选联网下载

数据来源（均已实测）
--------------------
图片段（45002 == 2）里存着：

    45402 = 'xxx.png'                 原始文件名
    45406 = 16 字节                   MD5 二进制
    45408 = 20 字节                   SHA1
    45411 / 45412                     宽 / 高
    45424 = '99CDE6DE...'             MD5 大写 hex ★
    45802 / 45803 / 45804             /download?...&spec=198|720|0
    45816 = 'multimedia.nt.qq.com.cn' 主机
    45812 / 45813 / 45814             本地绝对路径（带 ::NTOSFull:: 前缀）
    45815 = '[动画表情]'               表情标记

本地位置有两种：
    普通图片   nt_qq\nt_data\Pic\{年}-{月}\{Ori|Thumb}\{md5}[_尺寸].{ext}
    动画表情   nt_qq\nt_data\Emoji\emoji-recv\{年}-{月}\Thumb\{md5}_{尺寸}.{ext}

策略
----
1. **优先**：消息里的绝对路径（45812/13/14）→ 直接 stat
2. **其次**：Pic 目录按 MD5 索引
3. **最后**：Emoji 目录按 MD5 索引
4. 都没有 → 按设置决定是否联网下载

联网开关存 `%LOCALAPPDATA%\Shijian\picture_prefs.json`，
设置页可改，导出时也读它。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import urllib.request
from pathlib import Path
from typing import Optional

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}

# ── 中止开关 ────────────────────────────────────────
# 用户点「取消」时：置位 + 把所有正在读的响应体关掉。
# 这样卡在 socket read 里的下载会立刻抛异常退出，而不是等满 15 秒。
ABORT = threading.Event()
_STREAMS: set = set()
_STREAMS_LOCK = threading.Lock()


def reset_abort():
    ABORT.clear()


def abort_streams():
    """截断当前所有联网读取。可从任意线程调用。"""
    ABORT.set()
    with _STREAMS_LOCK:
        streams = list(_STREAMS)
        _STREAMS.clear()
    for resp in streams:
        try:
            resp.close()
        except Exception:                                     # noqa: BLE001
            pass


def stopping() -> bool:
    return ABORT.is_set()


# 单张图超过这个大小就用缩略图代替（内存友好）
MAX_ORI_BYTES = 8 * 1024 * 1024

# 清晰度偏好：原图 → 720 → 198
RES_PREF = ("0", "720", "198")

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) QQ/9.9"


# ══════════════════════════════════════════════════════
# 设置
# ══════════════════════════════════════════════════════

def prefs_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return Path(base) / "Shijian" / "picture_prefs.json"


DEFAULT_PREFS = {
    # 是否允许联网下载未缓存的图片
    "online": False,
    # 只下载不超过这个大小的图（字节）
    "max_bytes": 5 * 1024 * 1024,
    # 单次加载最多下载几张（防卡顿）
    "max_per_load": 20,
    # 下载超时（秒）
    "timeout": 15,
    # 导出时是否把图片一起打包
    "export_images": False,
}


def load_prefs() -> dict:
    p = prefs_path()
    try:
        data = json.loads(p.read_text("utf-8"))
        if isinstance(data, dict):
            return {**DEFAULT_PREFS, **{k: v for k, v in data.items()
                                        if k in DEFAULT_PREFS}}
    except (OSError, ValueError):
        pass
    return dict(DEFAULT_PREFS)


def save_prefs(patch: dict) -> dict:
    cur = load_prefs()
    for k, v in (patch or {}).items():
        if k in DEFAULT_PREFS:
            cur[k] = v
    p = prefs_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(cur, ensure_ascii=False, indent=2), "utf-8")
    except OSError:
        pass
    return cur


# ══════════════════════════════════════════════════════
# 索引
# ══════════════════════════════════════════════════════

def index_cache_path() -> Path:
    """图片索引的磁盘缓存（避免每次启动扫 3.6 万个文件）。"""
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return Path(base) / "Shijian" / "picture_index.json"


class PictureIndex:
    """
    本地图片索引：md5(lower) → 文件列表。

    同时扫 Pic（普通图）和 Emoji（表情）两个根。
    结果缓存到 %LOCALAPPDATA%\\Shijian\\picture_index.json，
    用两个根的 mtime 判断是否失效。
    """

    def __init__(self, ntqq_root: Path | str):
        self.root = Path(ntqq_root)
        self.pic_dir = self.root / "nt_data" / "Pic"
        self.emoji_dir = self.root / "nt_data" / "Emoji"
        self._index: dict[str, list[Path]] = {}
        self._count = 0
        self._scanned = False
        self._stat_cache: dict[str, bool] = {}

    # ── 索引缓存 ──────────────────────────────
    def _stamp(self) -> list:
        """用目录 mtime + 文件数判断缓存是否还有效。"""
        out = []
        for base in (self.pic_dir, self.emoji_dir):
            try:
                out.append([str(base), base.stat().st_mtime_ns if base.is_dir() else 0])
            except OSError:
                out.append([str(base), 0])
        return out

    def _load_cache(self) -> bool:
        """尝试从磁盘读索引；成功返回 True。"""
        p = index_cache_path()
        try:
            data = json.loads(p.read_text("utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(data, dict):
            return False
        if data.get("stamp") != self._stamp():
            return False
        raw = data.get("index")
        if not isinstance(raw, dict):
            return False
        try:
            idx = {k: [Path(f) for f in v] for k, v in raw.items()}
        except (TypeError, ValueError):
            return False
        self._index = idx
        self._count = int(data.get("count") or 0)
        self._scanned = True
        return True

    def _save_cache(self):
        p = index_cache_path()
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "stamp": self._stamp(),
                "count": self._count,
                "index": {k: [str(f) for f in v]
                          for k, v in self._index.items()},
            }
            p.write_text(json.dumps(payload, ensure_ascii=False), "utf-8")
        except OSError:
            pass

    # ── 建索引 ────────────────────────────────
    def scan(self, force: bool = False) -> dict:
        if self._scanned and not force:
            return self.stats()
        if not force and self._load_cache():
            return self.stats()

        self._index.clear()
        self._count = 0

        for base in (self.pic_dir, self.emoji_dir):
            if not base.is_dir():
                continue
            for f in base.rglob("*"):
                try:
                    if not f.is_file():
                        continue
                except OSError:
                    continue
                self._count += 1
                stem = f.stem.split("_")[0].lower()
                if len(stem) != 32:
                    continue
                self._index.setdefault(stem, []).append(f)

        for k in self._index:
            self._index[k].sort(key=self._rank)
        self._scanned = True
        self._save_cache()
        return self.stats()

    @staticmethod
    def _rank(p: Path) -> tuple:
        """
        原图优先，其次按清晰度 720 → 198 → 其它。

        ⚠️ 不调用 stat()：对 3.6 万个文件逐个 stat 要多花 1 秒多，
           而排序只需要路径和文件名。
        """
        s = str(p)
        is_ori = 0 if ("\\Ori" in s or "/Ori" in s) else 1
        order = 9
        stem = p.stem
        for i, t in enumerate(RES_PREF[1:]):     # 720 -> 0, 198 -> 1
            if stem.endswith("_" + t):
                order = i
                break
        return (is_ori, order, len(stem))

    def stats(self) -> dict:
        return {
            "pic_dir": str(self.pic_dir),
            "emoji_dir": str(self.emoji_dir),
            "exists": self.pic_dir.is_dir() or self.emoji_dir.is_dir(),
            "files": self._count,
            "hashes": len(self._index),
            "scanned": self._scanned,
        }

    # ── 查询 ──────────────────────────────────
    def _exists(self, p: str) -> bool:
        hit = self._stat_cache.get(p)
        if hit is None:
            try:
                hit = Path(p).is_file()
            except OSError:
                hit = False
            if len(self._stat_cache) > 20000:
                self._stat_cache.clear()
            self._stat_cache[p] = hit
        return hit

    def resolve(self, seg: dict) -> Optional[Path]:
        """
        给一个图片段，找本地文件。

        顺序：消息里的绝对路径 → Pic/Emoji 索引
        """
        # 1. 消息里直接给的路径（最准）
        for key in RES_PREF:
            p = (seg.get("pic_local") or {}).get(key)
            if p and self._exists(p):
                return Path(p)

        # 2. 按 MD5 找
        md5 = (seg.get("pic_md5") or "").lower()
        if md5:
            if not self._scanned:
                self.scan()
            files = self._index.get(md5)
            if files:
                return files[0]
        return None

    def variants(self, md5: str) -> list[Path]:
        if not self._scanned:
            self.scan()
        return list(self._index.get(md5.lower()) or [])


# ══════════════════════════════════════════════════════
# 读取 / 下载
# ══════════════════════════════════════════════════════

def _mime(path: Path) -> str:
    return {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".gif": "image/gif", ".webp": "image/webp",
            ".bmp": "image/bmp"}.get(path.suffix.lower(),
                                     "application/octet-stream")


def read_image(path: Path, prefer_thumb_above: int = MAX_ORI_BYTES
               ) -> tuple[bytes, str]:
    """读图片字节，返回 (data, mime)。超大图自动降到缩略图。"""
    p = Path(path)
    try:
        size = p.stat().st_size
    except OSError:
        return b"", "application/octet-stream"

    if size > prefer_thumb_above:
        stem = p.stem.split("_")[0]
        for t in ("720", "198"):
            cand = p.parent / f"{stem}_{t}{p.suffix}"
            try:
                if cand.is_file() and cand.stat().st_size < size:
                    p, size = cand, cand.stat().st_size
                    break
            except OSError:
                continue
    try:
        return p.read_bytes(), _mime(p)
    except OSError:
        return b"", "application/octet-stream"


def download(seg: dict, timeout: int = 15,
             max_bytes: int = 5 * 1024 * 1024) -> Optional[tuple[bytes, str]]:
    """
    按消息里的 URL 联网下载图片。

    ⚠️ 这些 URL 带 rkey，会过期（消息里的 45518 是有效期秒数）。
       过期后需重新登录 QQ 才能刷新。
    """
    urls = seg.get("pic_urls") or {}
    if not urls:
        return None
    for key in RES_PREF:
        if ABORT.is_set():
            return None
        url = urls.get(key)
        if not url:
            continue
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                with _STREAMS_LOCK:
                    _STREAMS.add(r)
                try:
                    length = int(r.headers.get("Content-Length") or 0)
                    if length and length > max_bytes:
                        continue
                    # 分块读：每 64 KB 检查一次中止，用户点取消立刻断
                    chunks = []
                    got = 0
                    while True:
                        if ABORT.is_set():
                            return None
                        block = r.read(65536)
                        if not block:
                            break
                        chunks.append(block)
                        got += len(block)
                        if got > max_bytes:
                            chunks = []
                            break
                    data = b"".join(chunks)
                    if not data or len(data) > max_bytes:
                        continue
                    ctype = (r.headers.get("Content-Type") or "").split(";")[0]
                    mime = ctype if ctype.startswith("image/") else "image/jpeg"
                    return data, mime
                finally:
                    with _STREAMS_LOCK:
                        _STREAMS.discard(r)
        except Exception:                                 # noqa: BLE001
            if ABORT.is_set():
                return None
            continue
    return None


# ══════════════════════════════════════════════════════
# 对外统一入口
# ══════════════════════════════════════════════════════

def resolve_for_display(seg: dict, index: PictureIndex,
                        prefs: Optional[dict] = None,
                        download_budget: Optional[list] = None
                        ) -> dict:
    """
    给界面/导出用：决定这张图怎么处理。

    返回：
        {"state": "local"|"downloaded"|"missing"|"skipped",
         "path": str, "data": bytes, "mime": str, "reason": str}
    """
    prefs = prefs or load_prefs()

    # 1. 本地缓存
    p = index.resolve(seg)
    if p:
        data, mime = read_image(p)
        return {"state": "local", "path": str(p), "data": data,
                "mime": mime, "reason": ""}

    # 2. 未缓存：看设置
    if not prefs.get("online"):
        return {"state": "missing", "path": "", "data": b"", "mime": "",
                "reason": "未缓存（联网下载已关闭）"}

    if download_budget is not None:
        if download_budget[0] <= 0:
            return {"state": "skipped", "path": "", "data": b"", "mime": "",
                    "reason": "本次已达下载上限"}
        download_budget[0] -= 1

    got = download(seg, timeout=int(prefs.get("timeout") or 15),
                   max_bytes=int(prefs.get("max_bytes") or 5 * 1024 * 1024))
    if got:
        return {"state": "downloaded", "path": "", "data": got[0],
                "mime": got[1], "reason": ""}

    return {"state": "missing", "path": "", "data": b"", "mime": "",
            "reason": "下载失败（链接可能已过期）"}


def describe(ntqq_root: Path | str) -> dict:
    """给设置页/状态用的快照。"""
    idx = PictureIndex(ntqq_root)
    st = idx.scan()
    st["prefs"] = load_prefs()
    st["prefs_path"] = str(prefs_path())
    st["supported"] = sorted(IMAGE_EXT)
    return st


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        pass

    root = Path(r"%USERPROFILE%\\Documents\Tencent Files\<QQ>\nt_qq")
    st = describe(root)
    print("索引状态:")
    for k, v in st.items():
        print(f"  {k}: {v}")
