# -*- coding: utf-8 -*-
"""
localprofile —— 从本机 QQ 资料库补全昵称与头像

为什么需要它
------------
导出/索引里只存了「发言时记录的昵称」，很多消息是空的（群成员未缓存、
或对方改过名）。而 `profile_info.db` 里有本机缓存的全量资料：

    profile_info_v6.1002   QQ 号
    profile_info_v6.1000   UID
    profile_info_v6.20002  昵称      ★
    profile_info_v6.20009  备注/群名片
    profile_info_v6.20011  个性签名
    profile_info_v6.20004  头像 URL（带 ek 签名，会过期，不长用）

这个库与 `nt_msg.db` 用**同一把 dbKey**，同样要剥 1024 字节头。

与 onlineAvatars 的区别
------------------------
在线头像是走 qlogo 公开 CDN（`p.qlogo.cn`），不需要鉴权，但同样拿不到昵称。
腾讯没有免鉴权的昵称接口，所以昵称只能来自本机这个库——
它就是「在线昵称」在离线场景下的等价物（本机缓存的当前资料）。
"""
from __future__ import annotations

import os
import shutil
import sqlite3
from pathlib import Path
from typing import Callable, Optional

HEADER = 1024

# profile_info_v6 字段映射
F_QQ = "1002"
F_UID = "1000"
F_NICK = "20002"
F_REMARK = "20009"
F_SIGN = "20011"
F_FACE = "20004"


def _work_path(db_path: str) -> str:
    """profile_info.db → .profile_info_work.db（与 chats.work_path_for 同规则）。"""
    p = Path(db_path)
    return str(p.parent / ("." + p.stem + "_work.db"))


def ensure_decrypted(db_path: str, key: str,
                     say: Optional[Callable[[str], None]] = None) -> Optional[str]:
    """
    生成 profile_info.db 的剥头副本并打开。失败返回 None（不阻断主流程）。
    """
    log = say or (lambda m: None)
    src = Path(db_path)
    if not src.is_file():
        return None

    work = Path(_work_path(str(src)))
    want = src.stat().st_size - HEADER
    if want <= 0:
        return None

    if not (work.exists() and work.stat().st_size >= want * 0.99):
        log("正在读取本机资料库…")
        try:
            with open(src, "rb") as f, open(work, "wb") as o:
                f.seek(HEADER)
                left = want
                while left > 0:
                    b = f.read(min(2 << 20, left))
                    if not b:
                        break
                    o.write(b)
                    left -= len(b)
            wal = Path(str(src) + "-wal")
            if wal.exists():
                shutil.copy2(wal, str(work) + "-wal")
        except OSError:
            return None
    else:
        wal = Path(str(src) + "-wal")
        try:
            if wal.exists():
                shutil.copy2(wal, str(work) + "-wal")
        except OSError:
            pass

    try:
        from sqlcipher3 import dbapi2 as sc
        conn = sc.connect(f"file:{work}?mode=ro", uri=True)
        conn.execute("PRAGMA cipher_page_size = 4096")
        conn.execute(f"PRAGMA key = '{key}'")
        conn.execute("PRAGMA kdf_iter = 4000")
        conn.execute("PRAGMA cipher_hmac_algorithm = HMAC_SHA1")
        conn.execute("PRAGMA cipher_kdf_algorithm = PBKDF2_HMAC_SHA512")
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        return str(work)
    except Exception:                                         # noqa: BLE001
        return None


def load(db_path: str, key: str,
         say: Optional[Callable[[str], None]] = None) -> dict[str, dict]:
    """
    读出 {QQ号: {nick, remark, sign, uid}}。

    QQ 号统一转成字符串，方便与消息里的 sender_uin 比对。
    """
    log = say or (lambda m: None)
    work = ensure_decrypted(db_path, key, say)
    if not work:
        return {}

    names: dict[str, dict] = {}
    try:
        from sqlcipher3 import dbapi2 as sc
        conn = sc.connect(f"file:{work}?mode=ro", uri=True)
        conn.execute("PRAGMA cipher_page_size = 4096")
        conn.execute("PRAGMA key = '" + key + "'")
        conn.execute("PRAGMA kdf_iter = 4000")
        conn.execute("PRAGMA cipher_hmac_algorithm = HMAC_SHA1")
        conn.execute("PRAGMA cipher_kdf_algorithm = PBKDF2_HMAC_SHA512")

        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(profile_info_v6)")}
        if F_QQ not in cols:
            log("资料库结构不匹配，跳过昵称补全")
            return {}

        sel = ",".join(f"[{c}]" for c in (F_QQ, F_NICK, F_REMARK, F_SIGN, F_UID)
                       if c in cols)
        picked = [c for c in (F_QQ, F_NICK, F_REMARK, F_SIGN, F_UID) if c in cols]
        # 注意：1002 有的行是 TEXT 有的是 INTEGER，不能用数值比较过滤
        sql = (f"SELECT {sel} FROM profile_info_v6 "
               f"WHERE [{F_QQ}] IS NOT NULL")
        for row in conn.execute(sql):
            rec = dict(zip(picked, row))
            qq = rec.get(F_QQ)
            if not qq:
                continue
            nick = (rec.get(F_NICK) or "").strip()
            remark = (rec.get(F_REMARK) or "").strip()
            sign = (rec.get(F_SIGN) or "").strip()
            if not (nick or remark):
                continue
            names[str(qq)] = {"nick": nick, "remark": remark,
                              "sign": sign, "uid": rec.get(F_UID) or ""}
        conn.close()
    except Exception as exc:                                  # noqa: BLE001
        log(f"读取资料库失败：{type(exc).__name__}: {exc}")
        return {}

    log(f"资料库共 {len(names)} 条昵称")
    return names


def apply_to_index(index_path: str, names: dict[str, dict],
                   say: Optional[Callable[[str], None]] = None,
                   stop: Optional[Callable[[], bool]] = None) -> int:
    """
    把昵称写进索引的 profiles 表，让 `shown_name` 生效。

    只补「消息里没记昵称」的那些行（recorded nick 为空），
    不覆盖发言时记录的原名——那是历史事实。

    返回被补全的消息条数。
    """
    log = say or (lambda m: None)
    is_stop = stop or (lambda: False)
    if not names:
        return 0

    from . import archive_profiles as prof

    filled = 0
    with sqlite3.connect(index_path) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        try:
            prof.install(db)
        except sqlite3.OperationalError:
            pass
        has = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='profiles'").fetchone()
        if not has:
            return 0

        # 找出昵称为空、但能按 QQ 匹配到资料的 (account, conv, ident, sender)
        rows = db.execute(
            "SELECT DISTINCT account,conv,ident,sender FROM msg "
            "WHERE (nick IS NULL OR nick='') AND sender<>''").fetchall()

        payload = []
        for account, conv, ident, sender in rows:
            if is_stop():
                raise InterruptedError
            info = names.get(str(sender))
            if not info:
                continue
            name = info["remark"] or info["nick"]
            if not name:
                continue
            # 表结构：(account, scope, ident, name, name_time, image, image_time)
            payload.append((account or "", conv, ident or "", name, 0, "", 0))
            filled += 1
            if len(payload) >= 2000:
                db.executemany(prof.UPSERT, payload)
                payload.clear()
        if payload:
            db.executemany(prof.UPSERT, payload)
        db.commit()

    log(f"已用本机资料补全 {filled} 条昵称")
    return filled


def default_path(nt_msg_db: str) -> str:
    """profile_info.db 就在 nt_msg.db 同目录。"""
    return str(Path(nt_msg_db).parent / "profile_info.db")


def locate(nt_msg_db: str) -> Optional[str]:
    """
    在本机找 profile_info.db。跨主机时目录结构可能不同，这里做多路探测：

      ① nt_msg.db 同目录（标准布局）
      ② 上一级（nt_qq/profile_info.db，某些版本）
      ③ 再上一级（<uin>/profile_info.db）
      ④ 从 nt_msg.db 路径里找 <QQ号>/nt_qq/nt_db 结构，回到 <QQ号> 层再找
      ⑤ 同盘下 Tencent Files/*/nt_qq/nt_db/profile_info.db

    都找不到返回 None（调用方跳过昵称补全，不影响主流程）。
    """
    base = Path(nt_msg_db).resolve()
    tries = [
        base.parent / "profile_info.db",
        base.parent.parent / "profile_info.db",
        base.parent.parent.parent / "profile_info.db",
    ]
    for p in tries:
        if p.is_file():
            return str(p)

    # 从路径里认出 <uin>/nt_qq/nt_db 结构
    for parent in base.parents:
        if parent.name.casefold() == "nt_db":
            uin_dir = parent.parent.parent
            cand = uin_dir / "nt_qq" / "nt_db" / "profile_info.db"
            if cand.is_file():
                return str(cand)

    # 同盘其他账号
    for parent in base.parents:
        if parent.name.casefold() == "tencent files":
            for sub in parent.iterdir():
                cand = sub / "nt_qq" / "nt_db" / "profile_info.db"
                if cand.is_file():
                    return str(cand)
            break

    return None


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        pass

    if len(sys.argv) < 3:
        print("用法: python -m ntqq.localprofile <nt_msg.db 目录或文件> <dbKey>")
        sys.exit(1)

    target = sys.argv[1]
    key = sys.argv[2]
    # 允许传目录、nt_msg.db、或 profile_info.db
    if os.path.isdir(target):
        db = os.path.join(target, "profile_info.db")
    elif target.endswith("profile_info.db"):
        db = target
    else:
        db = default_path(target)
    say = lambda m: print("  " + m, flush=True)
    print(f"读取 {db}")
    names = load(db, key, say)
    print(f"\n共 {len(names)} 条。抽样：")
    for i, (qq, v) in enumerate(names.items()):
        if i >= 10:
            break
        print(f"  {qq:<12} {v['nick']!r}  备注={v['remark']!r}")
