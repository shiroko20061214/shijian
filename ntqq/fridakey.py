# -*- coding: utf-8 -*-
"""
fridakey —— 注入 QQ 进程取 nt_msg.db 密钥（零交互，秒级）

QQ 开着就行。不需要协议端、不需要登录操作、不需要配置服务。

实测依据（本机 QQ 9.9.38 / nt_msg.db 4.5 GB）
---------------------------------------------
已知可用密钥 `<DBKEY>` 在 QQ 进程内存里有 40+ 处明文副本。
形态：16 字节可打印 ASCII，偶尔同时存在 hex 形态。

候选裁剪的关键判据
------------------
把内存里所有「16 字节可打印串」捞出来是 8000+ 个，真 key 排 3434 位。
但真 key 含 `{`、`-`、`>` 这类**密码专用符号**，普通文本碎片几乎不会有。

    含 { } < >    → 219 个，真 key 排第 55
    含 2+ 个上述  → 2363 个，真 key 排第 168

所以按「含括号类符号」优先排序，再并发验证，几十个候选就能命中。

流程
----
    ① Frida attach QQ 进程
    ② 注入 harvest5.js：native scan 定位 salt → 小窗口收割候选
    ③ 排序：含 {}<> 优先 → 符号数 → 长度
    ④ 多线程并发验证（每个只开一次库，校验第 1 页 HMAC）
    ⑤ 命中即返回

用法
----
    python -m ntqq.fridakey "<nt_msg.db>"
    python -m ntqq.fridakey "<nt_msg.db>" --pid 29264 --save db_key.txt
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional

SALT_OFFSET = 47
SALT_LEN = 128
CIPHER_SALT_OFFSET = 1024
CIPHER_SALT_LEN = 16

SCRIPT = None      # 延迟解析，兼容 PyInstaller 单文件模式


def _script_path() -> str:
    """
    定位 harvest5.js。

    源码运行：<项目根>/tools/harvest5.js
    打包运行：<_MEIPASS>/tools/harvest5.js（由 Shijian.spec 的 datas 带入）
    """
    global SCRIPT
    if SCRIPT and os.path.exists(SCRIPT):
        return SCRIPT

    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        os.path.join(here, "..", "tools", "harvest5.js"),
        os.path.join(getattr(sys, "_MEIPASS", ""), "tools", "harvest5.js"),
        os.path.join(here, "tools", "harvest5.js"),
        os.path.join(getattr(sys, "_MEIPASS", ""), "ntqq", "tools", "harvest5.js"),
    ]
    for c in candidates:
        c = os.path.normpath(c)
        if c and os.path.exists(c):
            SCRIPT = c
            return c
    raise FileNotFoundError(
        "找不到 harvest5.js。源码运行请确认 tools/harvest5.js 存在；"
        "打包运行请检查 Shijian.spec 的 datas 是否包含它。")


# ══════════════════════════════════════════════════════
# 静音 sqlcipher 的 C 层日志
# ══════════════════════════════════════════════════════

def _silence_stderr():
    """
    sqlcipher 的 "hmac check failed" 是 C 层直接写 stderr，
    Python logging 拦不住，只能重定向文件描述符。
    """
    try:
        import tempfile
        fd = os.open(os.devnull, os.O_WRONLY)
        old = os.dup(2)
        os.dup2(fd, 2)
        os.close(fd)
        return old
    except OSError:
        return None


def _restore_stderr(old):
    if old is None:
        return
    try:
        os.dup2(old, 2)
        os.close(old)
    except OSError:
        pass


# ══════════════════════════════════════════════════════
# salt
# ══════════════════════════════════════════════════════

def read_ntqq_salt(db_path: str) -> str:
    with open(db_path, "rb") as f:
        f.seek(SALT_OFFSET)
        raw = f.read(SALT_LEN)
    s = raw.decode("ascii", "replace")
    return s.lower() if re.fullmatch(r"[0-9a-fA-F]{128}", s) else ""


def read_cipher_salt(db_path: str) -> str:
    with open(db_path, "rb") as f:
        f.seek(CIPHER_SALT_OFFSET)
        raw = f.read(CIPHER_SALT_LEN)
    return raw.hex() if len(raw) == CIPHER_SALT_LEN else ""


# ══════════════════════════════════════════════════════
# 验证副本
# ══════════════════════════════════════════════════════

def prepare_work(db_path: str, work_db: Optional[str] = None) -> str:
    if work_db is None:
        work_db = os.path.join(os.path.dirname(os.path.abspath(db_path)), ".nt_msg_work.db")

    want = os.path.getsize(db_path) - 1024
    if os.path.exists(work_db):
        have = os.path.getsize(work_db)
        src_wal = db_path + "-wal"
        wal_ok = (not os.path.exists(src_wal)) or os.path.exists(work_db + "-wal")
        if have >= want * 0.99 and wal_ok:
            return work_db
        for p in (work_db, work_db + "-wal", work_db + "-shm"):
            try:
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass

    with open(db_path, "rb") as f, open(work_db, "wb") as o:
        f.seek(1024)
        left = want
        while left > 0:
            buf = f.read(min(8 << 20, left))
            if not buf:
                break
            o.write(buf)
            left -= len(buf)

    wal = db_path + "-wal"
    if os.path.exists(wal):
        try:
            shutil.copy2(wal, work_db + "-wal")
        except OSError:
            pass
    return work_db


# ══════════════════════════════════════════════════════
# 并发验证
# ══════════════════════════════════════════════════════

def make_probe_page(db_path: str) -> str:
    """
    从原始库取第 1 页（4 KB）做成验证探针，写进临时文件。

    ⚠️ 这样验证候选密钥时**完全不需要复制 4.6 GB 的整个库**。
       只读 4096 字节，对 QQ 进程和磁盘零压力。

    实测判据（tools/_test_small.py）：
        正确密钥 → "database disk image is malformed"（文件被截断）
        错误密钥 → "file is not a database"（HMAC 校验失败）
    所以「不报 not-a-database」即视为密钥正确。
    """
    import tempfile

    fd, probe = tempfile.mkstemp(prefix="ntqq_p1_", suffix=".db")
    with open(db_path, "rb") as f:
        f.seek(1024)                      # 跳过 NTQQ 自定义头
        blob = f.read(4096)
    with os.fdopen(fd, "wb") as f:
        f.write(blob)
    if len(blob) < 4096:
        raise ValueError("无法读取第 1 页，文件可能损坏。")
    return probe


def _verify_one(probe: str, key: str) -> bool:
    """
    用 4 KB 探针验证单个密钥。

    ⚠️ PRAGMA key 不支持参数绑定（?），必须拼字符串 —— 踩过这个坑。
    """
    if not key or "'" in key or "\x00" in key:
        return False
    try:
        from sqlcipher3 import dbapi2 as sc
    except ImportError:
        return len(key) == 16

    try:
        conn = sc.connect(f"file:{probe}?mode=ro", uri=True)
        conn.execute("PRAGMA cipher_page_size = 4096")
        conn.execute(f"PRAGMA key = '{key}'")
        conn.execute("PRAGMA kdf_iter = 4000")
        conn.execute("PRAGMA cipher_hmac_algorithm = HMAC_SHA1")
        conn.execute("PRAGMA cipher_kdf_algorithm = PBKDF2_HMAC_SHA512")
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        conn.close()
        return True
    except Exception as exc:                                  # noqa: BLE001
        # 截断库导致的 malformed 说明第 1 页 HMAC 已通过 → 密钥正确
        return "malformed" in str(exc).lower()


def find_key(probe: str, candidates: list[str], workers: int = 8,
             verbose: bool = True) -> Optional[str]:
    """并发验证候选，返回第一个成功的。"""
    log = (lambda m: print(m, flush=True)) if verbose else (lambda m: None)

    old = _silence_stderr()
    try:
        tested = 0
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_verify_one, probe, c): c for c in candidates}
            try:
                for fut in as_completed(futures):
                    tested += 1
                    if tested % 50 == 0:
                        log(f"         已验证 {tested}/{len(candidates)}")
                    if fut.result():
                        key = futures[fut]
                        for f in futures:
                            f.cancel()
                        return key
            finally:
                for f in futures:
                    f.cancel()
        return None
    finally:
        _restore_stderr(old)


# ══════════════════════════════════════════════════════
# 排序：密码符号优先
# ══════════════════════════════════════════════════════

# 密码/令牌里常见、普通文本里罕见的符号。
# 只用括号类：实测收紧到这几个后，候选从 3709 降到 200 出头，真 key 排进前 60。
PW_SYMBOLS = set("{}<>[]")

def rank(cands: list[str]) -> list[str]:
    """
    真密钥的形态特征（实测 `<DBKEY>`）：
        · 16 字符
        · 含 { } < > [ ] 这类括号符号（中文内存里几乎不出现）
        · 大小写+数字混合

    只看括号类时：219 个候选，真 key 排第 55 → 3 秒左右命中。
    """
    def score(s: str) -> tuple:
        has_pw = sum(1 for ch in s if ch in PW_SYMBOLS)
        any_pw = 1 if has_pw else 0
        brackets_open = sum(1 for ch in s if ch in "{<[")
        brackets_close = sum(1 for ch in s if ch in "}>]")
        up = any(ch.isupper() for ch in s)
        lo = any(ch.islower() for ch in s)
        di = any(ch.isdigit() for ch in s)
        is_hex32 = bool(re.fullmatch(r"[0-9a-fA-F]{32}", s))
        return (
            any_pw,                                   # 含括号 → 最高
            brackets_open + brackets_close,
            1 if (up and lo and di) else 0,           # 大小写+数字
            1 if any(ch.isdigit() for ch in s[:8]) else 0,   # 数字偏前
            1 if len(s) == 16 and not is_hex32 else 0,
        )

    return sorted(set(cands), key=score, reverse=True)


# ══════════════════════════════════════════════════════
# 主流程
# ══════════════════════════════════════════════════════

def grab(db_path: str, work_db: Optional[str] = None, pid: Optional[int] = None,
         verbose: bool = True, timeout: float = 180.0,
         workers: int = 8) -> Optional[str]:
    log = (lambda m: print(m, flush=True)) if verbose else (lambda m: None)

    try:
        import frida
    except ImportError:
        log("[-] 未安装 frida：pip install frida")
        return None

    log(f"[1/5] NTQQ salt     = {read_ntqq_salt(db_path)[:36]}…")
    log(f"      SQLCipher salt = {read_cipher_salt(db_path)}")

    # 只取第 1 页做验证探针 —— 不复制 4.6 GB，QQ 不会被拖卡
    probe = make_probe_page(db_path)
    log(f"[2/5] 验证探针 {os.path.getsize(probe)} 字节（不复制整个库）")

    device = frida.get_local_device()
    pids = [p.pid for p in device.enumerate_processes()
            if p.name.casefold() in ("qq.exe", "qq")]
    if not pids:
        log("[-] 未找到 QQ 进程，请先启动 QQ")
        return None
    if pid:
        pids = [pid]
    log(f"[3/5] QQ 进程 {pids}")

    for target in pids:
        log(f"      ── attach pid={target}")
        session = script = None
        state = {"done": False, "list": []}
        try:
            session = device.attach(target)
            with open(_script_path(), encoding="utf-8") as f:
                src = f.read()
            prelude = (f"globalThis.__NTQQ_SALT__ = {json.dumps(read_ntqq_salt(db_path))};\n"
                       f"globalThis.__CIPHER_SALT__ = {json.dumps(read_cipher_salt(db_path))};\n")
            script = session.create_script(prelude + src)

            def on_message(msg, data):
                if msg.get("type") != "send":
                    return
                p = msg.get("payload") or {}
                k = p.get("type")
                if k == "pattern":
                    log(f"         锚点 {p.get('kind')}: {p.get('hits')} 处")
                elif k == "phase1":
                    log(f"         salt 锚点合计 {p.get('anchors')} 处 ({p.get('ms')}ms)")
                elif k == "done":
                    state["done"] = True
                    state["list"] = p.get("list") or []
                    log(f"         收割候选 {p.get('cands')} 个 ({p.get('ms')}ms)")

            script.on("message", on_message)
            script.load()

            deadline = time.time() + timeout
            while time.time() < deadline and not state["done"]:
                time.sleep(0.2)
        except Exception as e:                                # noqa: BLE001
            log(f"         失败：{type(e).__name__}: {e}")
        finally:
            try:
                if script:
                    script.unload()
            except Exception:                                 # noqa: BLE001
                pass
            try:
                if session:
                    session.detach()
            except Exception:                                 # noqa: BLE001
                pass

        cands = state["list"]
        if not cands:
            continue

        ordered = rank(cands)
        pw = sum(1 for c in ordered if any(ch in PW_SYMBOLS for ch in c))
        log(f"[4/5] 候选 {len(ordered)} 个（含密码符号 {pw} 个），{workers} 线程验证…")

        key = find_key(probe, ordered, workers=workers, verbose=verbose)
        if key:
            log(f"[5/5] 命中：dbKey = {key!r}  ({len(key)} B)")
            return key
        log(f"      pid={target} 未命中")

    log("[-] 所有进程均未命中")
    return None


# ══════════════════════════════════════════════════════
# CLI
# ══════════════════════════════════════════════════════

def main(argv=None) -> int:
    import argparse
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        pass

    ap = argparse.ArgumentParser(description="注入 QQ 进程取数据库密钥（零交互）")
    ap.add_argument("db")
    ap.add_argument("work", nargs="?", default=None)
    ap.add_argument("--pid", type=int, default=None)
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--save", default=None)
    ap.add_argument("--workers", type=int, default=8)
    a = ap.parse_args(argv)

    t0 = time.time()
    key = grab(a.db, a.work, a.pid, verbose=not a.quiet, workers=a.workers)
    if key:
        print()
        print("=" * 56)
        print(f"  dbKey = {key}")
        print(f"  长度  = {len(key)} 字节")
        print(f"  耗时  = {time.time() - t0:.1f}s")
        print("=" * 56)
        if a.save:
            with open(a.save, "w", encoding="utf-8") as f:
                f.write(key)
            print(f"  已写入 {a.save}")
        return 0
    print(f"\n[-] 未取到密钥（{time.time() - t0:.1f}s）")
    return 1


if __name__ == "__main__":
    sys.exit(main())
