# -*- coding: utf-8 -*-
"""
SQLCipher 4 连接与明文副本生成

关键点（详见 docs/PITFALLS.md）：
  1. PRAGMA 顺序敏感：cipher_page_size 必须在 key 前；其余在首次读页前
  2. 必须复制 -wal，否则丢最新消息 / 报 malformed
  3. 副本不要与源库同名，避免误用源库 -wal
"""
from __future__ import annotations

import os
import shutil
import time
import tempfile
from pathlib import Path
from contextlib import closing

from .const import (
    CIPHER_HMAC,
    CIPHER_KDF,
    CIPHER_KDF_ITER,
    CIPHER_PAGE_SIZE,
    NTQQ_HEADER_SIZE,
)


def _log(msg: str) -> None:
    print(msg, flush=True)


# ══════════════════════════════════════════════════════════════════
# 明文副本
# ══════════════════════════════════════════════════════════════════

def strip_header(src: str, dst: str, chunk: int = 8 << 20, verbose: bool = True) -> str:
    """
    跳过 1024 字节头，把余下内容复制到 dst。

    - 逐块复制，大库不占内存
    """
    if os.path.exists(dst) and os.path.samefile(src, dst):
        raise ValueError("源库与工作副本必须为不同文件。")

    total = os.path.getsize(src) - NTQQ_HEADER_SIZE
    if total <= 0:
        raise ValueError(f"{src} 小于 {NTQQ_HEADER_SIZE} 字节，不可能是 NTQQ 库")

    t0, done = time.time(), 0
    os.makedirs(os.path.dirname(os.path.abspath(dst)) or ".", exist_ok=True)
    with open(src, "rb") as f, open(dst, "wb") as o:
        f.seek(NTQQ_HEADER_SIZE)
        while True:
            buf = f.read(chunk)
            if not buf:
                break
            o.write(buf)
            done += len(buf)
            if verbose and done % (512 << 20) < chunk:
                _log(f"[.] {done / 1024**3:.2f}/{total / 1024**3:.2f} GiB  {time.time() - t0:.0f}s")
    if verbose:
        _log(f"[+] 剥头完成 → {dst}  ({os.path.getsize(dst)} B, {time.time() - t0:.0f}s)")
    return dst


def attach_wal(src_db: str, dst_db: str, verbose: bool = True) -> bool:
    """
    把源库 -wal 复制成 <dst>-wal，让 SQLite 自己回放未落盘页。

    QQ 运行时最新消息只在 WAL 里；漏掉会丢数据或报 malformed。
    """
    src_wal = src_db + "-wal"
    if not os.path.exists(src_wal):
        if verbose:
            _log("[!] 无 WAL（QQ 已退出或已 checkpoint）")
        return False
    dst_wal = dst_db + "-wal"
    shutil.copy2(src_wal, dst_wal)
    if verbose:
        _log(f"[+] 附加 WAL {os.path.getsize(src_wal) / 1024**2:.1f} MiB → {dst_wal}")
    return True


# ══════════════════════════════════════════════════════════════════
# SQLCipher 连接
# ══════════════════════════════════════════════════════════════════

def _apply_pragmas(conn, key: str) -> None:
    """
    顺序是硬性的，不要调整。
    顺序错只会得到 "file is not a database"，不会有任何提示。
    """
    conn.execute(f"PRAGMA cipher_page_size = {CIPHER_PAGE_SIZE}")     # ① 最先
    escaped_key = key.replace("'", "''")
    conn.execute(f"PRAGMA key = '{escaped_key}'")                     # ②
    conn.execute(f"PRAGMA kdf_iter = {CIPHER_KDF_ITER}")              # ③
    conn.execute(f"PRAGMA cipher_hmac_algorithm = {CIPHER_HMAC}")     # ④
    conn.execute(f"PRAGMA cipher_kdf_algorithm = {CIPHER_KDF}")       # ⑤


def open_cipher(path: str, key: str, readonly: bool = False):
    """
    以 SQLCipher4 参数打开库，并做一次读页验证。

    密钥错误 / PRAGMA 顺序错误都会抛 DatabaseError("file is not a database")。
    """
    from sqlcipher3 import dbapi2 as sc

    if readonly:
        uri = Path(path).resolve().as_uri() + "?mode=ro"
        conn = sc.connect(uri, uri=True)
    else:
        conn = sc.connect(path)

    try:
        _apply_pragmas(conn, key)
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except Exception:
        conn.close()
        raise
    return conn


def checkpoint(path: str, key: str, verbose: bool = True) -> None:
    """验证密钥并合并工作快照中的 WAL。"""
    with closing(open_cipher(path, key)) as conn:
        result = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if verbose:
            _log(f"[+] wal_checkpoint = {result}")
        if result[0] or conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0].lower() != "delete":
            raise RuntimeError("工作快照的 WAL 合并未完成。")


def prepare(src_db: str, work_db: str, key: str, verbose: bool = True) -> str:
    """从新快照生成可用的工作库，验证成功后发布。"""
    dest = Path(work_db).resolve()
    if dest == Path(src_db).resolve() or (dest.exists() and os.path.samefile(src_db, dest)):
        raise ValueError("源库和工作副本必须为不同文件。")
    if any(Path(str(dest) + ext).exists() for ext in ("-wal","-shm","-journal")):
        raise ValueError("目标副本存在活动日志，请关闭使用它的程序或选择新的工作文件名。")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".ntqq-", dir=dest.parent) as tmp:
        staged = str(Path(tmp) / "snapshot.db")
        if os.name == "nt":
            from .desktop_source import copy_snapshot
            copy_snapshot(src_db, staged, NTQQ_HEADER_SIZE, _log if verbose else lambda _: None, lambda: None)
        else:
            strip_header(src_db, staged, verbose=verbose)
            attach_wal(src_db, staged, verbose=verbose)
        checkpoint(staged, key, verbose=verbose)
        os.replace(staged, dest)
    return work_db


# ══════════════════════════════════════════════════════════════════
# 自检：构造已知密钥的库，验证参数顺序
# ══════════════════════════════════════════════════════════════════

def selftest_cipher(tmp_path: str = "selftest_ntqq.db", key: str = "0123456789abcdef") -> bool:
    """
    建一个同参数的库并立刻打开，验证 open_cipher 的参数顺序正确。

    ⚠️ 建库与读库必须用完全相同的 PRAGMA 顺序，否则自己建的库自己都打不开。
    """
    from sqlcipher3 import dbapi2 as sc

    if os.path.exists(tmp_path):
        os.remove(tmp_path)

    conn = sc.connect(tmp_path)
    _apply_pragmas(conn, key)
    conn.execute("PRAGMA journal_mode = delete")
    conn.execute("CREATE TABLE t(a TEXT)")
    for i in range(100):
        conn.execute("INSERT INTO t VALUES(?)", (f"row-{i}",))
    conn.commit()
    conn.close()

    try:
        c = open_cipher(tmp_path, key, readonly=True)
        n = c.execute("SELECT count(*) FROM t").fetchone()[0]
        c.close()
        return n == 100
    except Exception:                                         # noqa: BLE001
        return False


def selftest_negative(tmp_path: str = "selftest_ntqq.db") -> bool:
    """错误密钥必须打不开。"""
    try:
        c = open_cipher(tmp_path, "wrongkey12345678", readonly=True)
        c.close()
        return False
    except Exception:                                         # noqa: BLE001
        return True
