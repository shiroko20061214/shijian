# -*- coding: utf-8 -*-
"""
02 — 取密钥并生成明文副本

前提：本机有一个已登录的 OneBot v11 HTTP 端点（NapCat / Lagrange / LLOneBot 任一）

    python examples/02_fetch_key.py "F:\\...\\nt_msg.db" --url http://127.0.0.1:3000/ --token xxx
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ntqq.cipher import open_cipher, prepare
from ntqq.header import inspect_header
from ntqq.keyfetch import OneBotClient, get_key

p = argparse.ArgumentParser()
p.add_argument("db")
p.add_argument("--url", default="http://127.0.0.1:3000/")
p.add_argument("--token", default="")
p.add_argument("--method", default="auto", choices=["auto", "action", "oidb"])
p.add_argument("--work", default="nt_msg_work.db")
a = p.parse_args()

# ① 头部
info = inspect_header(a.db)
print(f"[1/4] {a.db}  {info['size'] / 1024**3:.2f} GiB  is_ntqq={info['is_ntqq']}")
assert info["is_ntqq"], "不是 NTQQ 数据库"
print(f"      dbSalt = {info['salt'][:32]}…")

# ② 密钥
cli = OneBotClient(a.url, a.token)
key = get_key(cli, a.db, a.method)
print(f"[2/4] db_key = {key!r}  ({len(key)} B)")

# ③ 副本
print("[3/4] 剥头 + WAL + checkpoint …")
prepare(a.db, a.work, key)

# ④ 校验
conn = open_cipher(a.work, key, readonly=True)
n_tables = conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
n_group = None
try:
    n_group = conn.execute("SELECT count(*) FROM group_msg_table").fetchone()[0]
except Exception as e:                                        # noqa: BLE001
    print("      group_msg_table 读取失败:", e)
conn.close()

print(f"[4/4] 校验通过  sqlite_master={n_tables}  group_msg_table={n_group}")
print(f"      明文副本: {a.work}")
