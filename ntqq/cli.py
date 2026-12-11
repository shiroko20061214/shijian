# -*- coding: utf-8 -*-
"""
CLI（python -m ntqq）

子命令：
    inspect       看头部结构（不需登录态）
    key           取密钥 + 生成明文副本 + 校验
    prepare       用已有 key 只生成副本
    tables        列表与行数
    groups        列出库里的群号与条数
    export-group  导出整群
    export-user   导出某人在某群的全部发言
    export-c2c    导出私聊
    dump          打印某条消息的 40800 字段树（调试用）
    selftest      端到端自检
"""
from __future__ import annotations

import argparse
import os
import sys

from .cipher import open_cipher, prepare, selftest_cipher, selftest_negative
from .const import NTQQ_HEADER_SIZE, SALT_LEN, SALT_OFFSET
from .header import extract_salt, inspect_header, make_probe_file
from .keyfetch import OneBotClient, get_key, verify_key
from .proto import dump_tree
from .query import (
    export_c2c,
    export_group,
    export_user,
    group_time_range,
    list_groups,
    list_tables,
)

DEFAULT_WORK_DB = "nt_msg_work.db"
DEFAULT_OUT = "./out"


def _log(msg: str) -> None:
    print(msg, flush=True)


# ══════════════════════════════════════════════════════════════════
# 子命令实现
# ══════════════════════════════════════════════════════════════════

def cmd_inspect(a) -> int:
    info = inspect_header(a.db)
    for k, v in info.items():
        if k == "salt" and v:
            v = f"{v[:32]}...{v[-8:]}"
        _log(f"  {k:20} = {v!r}")

    if info["is_plain_sqlite"]:
        _log("\n[!] 这是未加密的普通 SQLite，无需解密")
        return 0
    if not info["is_ntqq"]:
        _log("\n[!] 非 NTQQ 数据库（缺少 'QQ_NT DB' 标识）")
        return 2
    if not info["salt"]:
        _log("\n[!] 未能提取 dbSalt")
        return 2
    _log("\n[+] 有效 NTQQ 库，dbSalt 提取成功")
    _log(f"    header = {NTQQ_HEADER_SIZE}B, salt = [{SALT_OFFSET}:{SALT_OFFSET + SALT_LEN}]")
    return 0


def cmd_key(a) -> int:
    info = inspect_header(a.db)
    if not info["is_ntqq"]:
        _log("[!] 非 NTQQ 数据库")
        return 2

    _log(f"[1/4] 库 {info['size'] / 1024**3:.2f} GiB, salt = {info['salt'][:24]}…")
    cli = OneBotClient(a.url, a.token, a.timeout)
    key = get_key(cli, a.db, a.method, a.action)
    _log(f"[2/4] db_key = {key!r} ({len(key)} B)")

    with open(a.key_out, "w", encoding="utf-8") as f:
        f.write(key)
    _log(f"      已写入 {a.key_out}")

    if a.no_copy:
        _log("[3/4] --no-copy，跳过副本生成")
        return 0

    _log("[3/4] 生成明文副本")
    prepare(a.db, a.work, key)

    _log("[4/4] 校验")
    return 0 if verify_key(a.work, key) else 3


def cmd_prepare(a) -> int:
    prepare(a.db, a.work, a.key)
    return 0 if verify_key(a.work, a.key) else 3


def cmd_tables(a) -> int:
    conn = open_cipher(a.db, a.key, readonly=True)
    list_tables(conn)
    conn.close()
    return 0


def cmd_groups(a) -> int:
    conn = open_cipher(a.db, a.key, readonly=True)
    rows = list_groups(conn)
    if a.range and rows:
        _log("\n时间范围（前 5 个）")
        for gid, _ in rows[:5]:
            r = group_time_range(conn, gid)
            if r and r[0]:
                _log(f"  群 {gid}: {r[0]} → {r[1]}  ({r[2]} 条)")
    conn.close()
    return 0


def cmd_export_group(a) -> int:
    conn = open_cipher(a.db, a.key, readonly=True)
    out = os.path.join(a.out, f"group_{a.group}.jsonl")
    export_group(conn, a.group, out, limit=a.limit)
    conn.close()
    return 0


def cmd_export_user(a) -> int:
    conn = open_cipher(a.db, a.key, readonly=True)
    base = os.path.join(a.out, f"user_{a.group}_{a.uin}")
    export_user(conn, a.group, a.uin, base + ".txt", base + ".jsonl")
    conn.close()
    return 0


def cmd_export_c2c(a) -> int:
    conn = open_cipher(a.db, a.key, readonly=True)
    name = f"c2c_{a.peer or 'all'}.jsonl"
    export_c2c(conn, a.peer, os.path.join(a.out, name))
    conn.close()
    return 0


def cmd_dump(a) -> int:
    """打印若干条消息的 40800 字段树，用于反推未知字段语义。"""
    conn = open_cipher(a.db, a.key, readonly=True)
    if a.msg_id:
        rows = conn.execute(
            "SELECT [40001],[40011],[40800] FROM group_msg_table "
            "WHERE [40001]=? LIMIT 1", (a.msg_id,)).fetchall()
    else:
        rows = conn.execute(
            "SELECT [40001],[40011],[40800] FROM group_msg_table "
            "WHERE length([40800])>0 LIMIT ?", (a.limit,)).fetchall()

    for mid, mt, body in rows:
        _log("=" * 70)
        _log(f"msg_id={mid}  msg_type={mt}  body={len(body) if body else 0}B")
        _log(dump_tree(body))
    conn.close()
    return 0


def cmd_discover(a) -> int:
    """自动发现本机协议端，并可选地取一次密钥。"""
    from . import keyauto

    _log(keyauto.describe(a.db))
    if not a.db:
        return 0

    try:
        key = keyauto.fetch(a.db, a.port, a.token)
    except ValueError as e:
        _log(f"\n[-] {e}")
        return 3

    _log(f"\n[+] db_key = {key!r}  ({len(key)} B)")
    if a.key_out:
        with open(a.key_out, "w", encoding="utf-8") as f:
            f.write(key)
        _log(f"    已写入 {a.key_out}")
    return 0


def cmd_selftest(a) -> int:
    _log("=" * 66)
    _log("[1/3] 自建库验证 PRAGMA 顺序")
    ok1 = selftest_cipher()
    _log(f"  正确密钥可打开: {ok1}")
    ok2 = selftest_negative()
    _log(f"  错误密钥被拒绝: {ok2}")
    if not (ok1 and ok2):
        _log("[-] PRAGMA 顺序或参数有误，后续步骤无意义")
        return 3

    if not a.db:
        _log("[2/3] 未提供真实库，跳过")
        _log("=" * 66)
        return 0 if (ok1 and ok2) else 3

    _log("[2/3] 真实库头部")
    info = inspect_header(a.db)
    _log(f"  is_ntqq={info['is_ntqq']}  salt={'OK' if info['salt'] else 'FAIL'}")

    _log("[3/3] 取密钥 → 剥头 → 读表")
    cli = OneBotClient(a.url, a.token, a.timeout)
    key = get_key(cli, a.db, a.method, a.action)
    _log(f"  key={key!r}")
    prepare(a.db, a.work, key)
    conn = open_cipher(a.work, key, readonly=True)
    n = conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
    _log(f"  sqlite_master objects = {n}")
    conn.close()
    _log("=" * 66)
    _log("[+] 自检通过" if n > 0 else "[-] 自检失败")
    return 0 if n > 0 else 3


# ══════════════════════════════════════════════════════════════════
# argparse
# ══════════════════════════════════════════════════════════════════

def _add_key(p, required=True):
    p.add_argument("--key", required=required, help="dbKey（16 字节 ASCII）")


def _add_out(p):
    p.add_argument("--out", default=DEFAULT_OUT, help=f"输出目录，默认 {DEFAULT_OUT}")


def _add_onebot(p):
    p.add_argument("--url", default="http://127.0.0.1:3000/", help="OneBot HTTP 端点")
    p.add_argument("--token", default="", help="access token")
    p.add_argument("--method", default="auto", choices=["auto", "action", "oidb"],
                   help="取密钥方式，默认 auto（先 action 后 oidb）")
    p.add_argument("--action", default=None, help="自定义 action 名（覆盖默认探测）")
    p.add_argument("--timeout", type=int, default=60)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ntqq",
        description="NTQQ 数据库离线解密与导出",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("inspect", help="看头部结构（不需登录态）")
    sp.add_argument("db")
    sp.set_defaults(func=cmd_inspect)

    sp = sub.add_parser("key", help="取密钥 + 生成明文副本")
    sp.add_argument("db")
    _add_onebot(sp)
    sp.add_argument("--work", default=DEFAULT_WORK_DB)
    sp.add_argument("--key-out", default="db_key.txt")
    sp.add_argument("--no-copy", action="store_true", help="只取密钥，不生成副本")
    sp.set_defaults(func=cmd_key)

    sp = sub.add_parser("prepare", help="用已有 key 生成副本")
    sp.add_argument("db")
    _add_key(sp)
    sp.add_argument("--work", default=DEFAULT_WORK_DB)
    sp.set_defaults(func=cmd_prepare)

    sp = sub.add_parser("tables", help="列出表与行数")
    sp.add_argument("db")
    _add_key(sp)
    sp.set_defaults(func=cmd_tables)

    sp = sub.add_parser("groups", help="列出库内群号与条数")
    sp.add_argument("db")
    _add_key(sp)
    sp.add_argument("--range", action="store_true", help="同时打印时间范围")
    sp.set_defaults(func=cmd_groups)

    sp = sub.add_parser("export-group", help="导出整群")
    sp.add_argument("db")
    _add_key(sp)
    _add_out(sp)
    sp.add_argument("--group", type=int, required=True)
    sp.add_argument("--limit", type=int, default=None, help="只导前 N 条（调试用）")
    sp.set_defaults(func=cmd_export_group)

    sp = sub.add_parser("export-user", help="导出某人在某群的全部发言")
    sp.add_argument("db")
    _add_key(sp)
    _add_out(sp)
    sp.add_argument("--group", type=int, required=True)
    sp.add_argument("--uin", type=int, required=True)
    sp.set_defaults(func=cmd_export_user)

    sp = sub.add_parser("export-c2c", help="导出私聊")
    sp.add_argument("db")
    _add_key(sp)
    _add_out(sp)
    sp.add_argument("--peer", type=int, default=None, help="对方 QQ 号，省略为全部")
    sp.set_defaults(func=cmd_export_c2c)

    sp = sub.add_parser("dump", help="打印消息 40800 字段树（调试）")
    sp.add_argument("db")
    _add_key(sp)
    sp.add_argument("--msg-id", type=int, default=None)
    sp.add_argument("--limit", type=int, default=3)
    sp.set_defaults(func=cmd_dump)

    sp = sub.add_parser("discover", help="自动发现本机协议端并取密钥")
    sp.add_argument("db", nargs="?", default=None, help="nt_msg.db，可省略（只看端点）")
    sp.add_argument("--port", type=int, default=None, help="指定端口，跳过自动发现")
    sp.add_argument("--token", default=None, help="指定访问令牌")
    sp.add_argument("--key-out", default=None, help="把密钥写入该文件")
    sp.set_defaults(func=cmd_discover)

    sp = sub.add_parser("selftest", help="自检（不含真实库也能跑前两步）")
    sp.add_argument("db", nargs="?", default=None, help="真实 nt_msg.db，可省略")
    _add_onebot(sp)
    sp.add_argument("--work", default=DEFAULT_WORK_DB)
    sp.set_defaults(func=cmd_selftest)

    return p


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        pass

    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        _log("\n[!] 已中断")
        return 130
    except Exception as e:                                    # noqa: BLE001
        _log(f"\n[-] {type(e).__name__}: {e}")
        if os.environ.get("NTQQ_DEBUG"):
            import traceback
            traceback.print_exc()
        return 1
