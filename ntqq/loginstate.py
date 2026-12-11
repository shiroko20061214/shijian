# -*- coding: utf-8 -*-
"""
loginstate —— 判断哪个 QQ 账号当前是登录状态

为什么需要它
------------
取数据库密钥靠 Frida 从 QQ 进程内存里捞。但**只有登录中的那个账号**，
其数据库才会被 QQ 打开过、密钥才会出现在内存里。

如果拿 A 账号的库、却对着登录着 B 账号的 QQ 取密钥，必然失败。
所以在取密钥前必须先确认：这个库属于当前登录的账号吗？

判据（实测）
------------
QQ 运行时会持续写这几类文件，只有**登录中**的账号目录会动：

    <QQ号>/nt_qq/nt_db/nt_msg.db-wal        消息库预写日志
    <QQ号>/nt_qq/nt_db/nt_msg.db            主库
    <QQ号>/nt_qq/nt_db/guild_msg.db-wal     频道库
    <QQ号>/nt_qq/nt_data/OnlineStatus       在线状态

所以「最近 N 秒内有写入」= 该账号登录中。

补充判据
--------
`nt_data/mmkv` 下常有登录态缓存；`nt_temp` 存在说明进程活跃。
这些都只是辅助，主判据仍看文件修改时间。

用法
----
    from . import loginstate
    who = loginstate.current(across_roots())     # 返回 {'account':..., 'activity':...}
    loginstate.check(db_path)                    # 该库是否属于当前登录账号
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Optional

# 「活跃」的时间窗（秒）。QQ 空闲时也会定期写 WAL，120 秒足够宽松。
ACTIVE_WINDOW = 180

# 这些文件被写入说明该账号在登录
_HOT_FILES = (
    "nt_qq/nt_db/nt_msg.db-wal",
    "nt_qq/nt_db/nt_msg.db",
    "nt_qq/nt_db/guild_msg.db-wal",
    "nt_qq/nt_db/misc.db-wal",
    "nt_qq/nt_db/profile_info.db-wal",
    "nt_qq/nt_data/OnlineStatus",
)


def _account_from_db(db_path: str) -> str:
    """从 ...\\Tencent Files\\<uin>\\nt_qq\\nt_db\\nt_msg.db 提取 uin。"""
    p = Path(db_path)
    for cand in list(p.parents)[:5]:
        if cand.name.isdecimal() and 5 <= len(cand.name) <= 12:
            return cand.name
    return ""


def account_dir(db_path: str) -> Optional[str]:
    """返回该库所属账号的根目录（<...>/<uin>）。"""
    p = Path(db_path)
    for cand in list(p.parents)[:5]:
        if cand.name.isdecimal() and 5 <= len(cand.name) <= 12:
            return str(cand)
    return None


def activity(db_path: str) -> dict:
    """
    检查某个库所属账号的「活跃度」。

    返回 {'account', 'latest', 'age', 'active', 'files'}：
        latest  最近一次写入的时间戳
        age     距今秒数
        active  age <= ACTIVE_WINDOW
    """
    acct = _account_from_db(db_path)
    root = account_dir(db_path)
    if not root:
        return {"account": acct, "latest": 0, "age": None,
                "active": False, "files": 0}

    latest = 0
    touched = 0
    for rel in _HOT_FILES:
        f = Path(root) / rel
        try:
            if f.is_file():
                mt = f.stat().st_mtime
                touched += 1
                if mt > latest:
                    latest = mt
        except OSError:
            continue

    age = (time.time() - latest) if latest else None
    return {
        "account": acct,
        "latest": latest,
        "age": int(age) if age is not None else None,
        "active": bool(age is not None and age <= ACTIVE_WINDOW),
        "files": touched,
    }


def current(db_paths) -> Optional[dict]:
    """
    从一组库路径里找出当前登录的账号。

    返回 {'account', 'path', 'age', 'active'}；都不活跃时返回最接近的，
    全无信息返回 None。
    """
    scored = []
    for p in db_paths:
        a = activity(str(p))
        if a["age"] is None:
            continue
        scored.append({"account": a["account"], "path": str(p),
                       "age": a["age"], "active": a["active"]})
    if not scored:
        return None
    scored.sort(key=lambda x: x["age"])
    return scored[0]


def check(db_path: str) -> dict:
    """
    判断「这个库能不能在现在取到密钥」。

    返回 {'ok': bool, 'account', 'active', 'age', 'reason'}。
    调用方据此在界面上给出明确提示，而不是等 Frida 扫完才失败。
    """
    a = activity(db_path)
    acct = a["account"]
    if not acct:
        return {"ok": True, "account": "", "active": a["active"],
                "age": a["age"], "reason": ""}

    if a["active"]:
        return {"ok": True, "account": acct, "active": True, "age": a["age"],
                "reason": ""}

    if a["age"] is None:
        return {"ok": False, "account": acct, "active": False, "age": None,
                "reason": f"QQ {acct} 从未在本机登录过（找不到它的数据文件）。"}

    human = _human_age(a["age"])
    return {
        "ok": False, "account": acct, "active": False, "age": a["age"],
        "reason": (f"QQ {acct} 当前未登录（数据最后一次写入是 {human} 前）。"
                   f"请先登录这个账号，或改选正在登录的账号的库。"),
    }


def _human_age(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} 秒"
    if seconds < 3600:
        return f"{seconds // 60} 分钟"
    if seconds < 86400:
        return f"{seconds // 3600} 小时"
    return f"{seconds // 86400} 天"


def all_accounts(root_paths) -> list[dict]:
    """
    列出本机所有账号及其活跃状态（供界面显示）。
    """
    seen = {}
    for root in root_paths:
        root = Path(root)
        for parent in (root, root / "Tencent Files"):
            try:
                for sub in parent.iterdir():
                    if not sub.is_dir() or not sub.name.isdecimal():
                        continue
                    db = sub / "nt_qq" / "nt_db" / "nt_msg.db"
                    if db.is_file():
                        seen[str(db)] = str(db)
            except OSError:
                continue

    out = []
    for p in seen.values():
        a = activity(p)
        out.append({"path": p, "account": a["account"], "age": a["age"],
                    "active": a["active"]})
    out.sort(key=lambda x: (x["age"] if x["age"] is not None else 1 << 60))
    return out


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        pass

    roots = sys.argv[1:] or [r"%USERPROFILE%\\Documents"]
    print("=== 本机账号 ===")
    for a in all_accounts(roots):
        state = "登录中" if a["active"] else (
            f"{_human_age(a['age'])}前" if a["age"] is not None else "未知")
        print(f"  QQ {a['account']:<12} {state:<10} {a['path']}")
