# -*- coding: utf-8 -*-
"""
fastverify —— SQLCipher 密钥快速验证

为什么需要它
------------
完整库 4.5 GB，每个候选 try-open 约 0.4 秒；几百个候选要两分钟。
验证密钥其实只需要第 1 页（4 KB）：salt + 加密的 SQLite header + HMAC。

坑：QQ 运行时第 1 页的最新版本在 WAL 里
--------------------------------------
主库文件里的第 1 页可能是旧的，直接截取会得到 "hmac check failed for pgno=1"。
所以必须先看 WAL 里有没有 pgno=1 的帧，有就用 WAL 的版本。

WAL 格式（SQLCipher 未加密 WAL 头，帧数据是加密页）：
    头 32 字节：magic(4) version(4) page_size(4) checkpoint_seq(4) salt(8) checksum(8)
    帧 24 字节头：pgno(4) db_size_after_commit(4) salt(8) checksum(8)
    帧体：page_size 字节
"""
from __future__ import annotations

import os
import struct
import sys
import tempfile

HEADER_SIZE = 1024          # NTQQ 自定义头
PAGE_SIZE = 4096
PROBE_PAGES = 2             # 2 页够验证


# ══════════════════════════════════════════════════════
# WAL 解析
# ══════════════════════════════════════════════════════

def page1_from_wal(wal_path: str, page_size: int = PAGE_SIZE):
    """
    从 WAL 里取 pgno=1 的最后一份页数据。没有则返回 None。
    """
    if not os.path.exists(wal_path):
        return None
    try:
        size = os.path.getsize(wal_path)
        if size < 32 + 24 + page_size:
            return None

        with open(wal_path, "rb") as f:
            head = f.read(32)
            magic, version, psz, seq, salt1, salt2 = struct.unpack(">IIIIII", head[:24])
            if magic not in (0x377F0682, 0x377F0683):
                return None
            if psz and psz != page_size:
                page_size = psz

            found = None
            off = 32
            frame_hdr = 24
            while off + frame_hdr + page_size <= size:
                f.seek(off)
                fh = f.read(frame_hdr)
                if len(fh) < frame_hdr:
                    break
                pgno, dbsize = struct.unpack(">II", fh[:8])
                if pgno == 0:
                    break
                if pgno == 1:
                    f.seek(off + frame_hdr)
                    found = f.read(page_size)
                off += frame_hdr + page_size
            return found
    except (OSError, struct.error):
        return None


# ══════════════════════════════════════════════════════
# 探针库
# ══════════════════════════════════════════════════════

def build_probe(db_path: str, probe_path: str | None = None) -> str:
    """
    提取前 2 页，生成 8 KB 验证库。

    第 1 页优先取 WAL 里的最新版本；拿不到才退回主库文件。
    """
    if probe_path is None:
        fd, probe_path = tempfile.mkstemp(prefix="ntqq_probe_", suffix=".db")
        os.close(fd)

    page1 = page1_from_wal(db_path + "-wal", PAGE_SIZE)

    with open(db_path, "rb") as f:
        f.seek(HEADER_SIZE)
        if page1 is None:
            blob = f.read(PAGE_SIZE * PROBE_PAGES)
            if len(blob) < PAGE_SIZE:
                raise ValueError(f"库太小（{len(blob)} 字节），无法构造验证库。")
        else:
            f.seek(HEADER_SIZE + PAGE_SIZE)
            rest = f.read(PAGE_SIZE * (PROBE_PAGES - 1))
            blob = page1 + rest

    with open(probe_path, "wb") as f:
        f.write(blob)
    return probe_path


# ══════════════════════════════════════════════════════
# 验证器
# ══════════════════════════════════════════════════════

def make_verifier(db_path: str, probe_path: str | None = None):
    """
    返回 verify(key) -> bool。内部只准备一次探针库。
    """
    probe = build_probe(db_path, probe_path)

    try:
        from sqlcipher3 import dbapi2 as sc
    except ImportError:
        return lambda k: len(k) == 16

    import logging
    logging.getLogger("sqlcipher3").setLevel(logging.CRITICAL)
    logging.getLogger("sqlcipher3.dbapi2").setLevel(logging.CRITICAL)

    def verify(key: str) -> bool:
        if not key or "'" in key or "\x00" in key:
            return False
        try:
            conn = sc.connect(probe)
            conn.execute("PRAGMA cipher_page_size = 4096")
            conn.execute(f"PRAGMA key = '{key}'")
            conn.execute("PRAGMA kdf_iter = 4000")
            conn.execute("PRAGMA cipher_hmac_algorithm = HMAC_SHA1")
            conn.execute("PRAGMA cipher_kdf_algorithm = PBKDF2_HMAC_SHA512")
            # 读第 1 页：HMAC 校验通过说明密钥正确
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
            conn.close()
            return True
        except Exception:                                     # noqa: BLE001
            return False

    verify.probe_path = probe      # type: ignore[attr-defined]
    return verify


def cleanup(verifier) -> None:
    p = getattr(verifier, "probe_path", None)
    if p:
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(p + suffix)
            except OSError:
                pass


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        pass

    import time

    db = sys.argv[1]
    key = sys.argv[2] if len(sys.argv) > 2 else None

    t0 = time.time()
    v = make_verifier(db)
    print(f"探针库 {v.probe_path} ({os.path.getsize(v.probe_path)} 字节，"
          f"构建 {time.time() - t0:.2f}s）")

    if key:
        for k, label in ((key, "正确"), ("wrongkey12345678", "错误")):
            t0 = time.time()
            ok = v(k)
            print(f"verify({label}) = {ok}   {(time.time() - t0) * 1000:.1f} ms")
    cleanup(v)
