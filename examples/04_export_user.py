# -*- coding: utf-8 -*-
"""
04 — 导出某人在某群的全部发言

    python examples/04_export_user.py nt_msg_work.db <DBKEY> <GROUP_ID> <TARGET_UID>
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ntqq.cipher import open_cipher
from ntqq.query import export_user

DB = sys.argv[1]
KEY = sys.argv[2]
GROUP = int(sys.argv[3])
UIN = int(sys.argv[4])

conn = open_cipher(DB, KEY, readonly=True)
base = f"out/user_{GROUP}_{UIN}"
n = export_user(conn, GROUP, UIN, base + ".txt", base + ".jsonl")
conn.close()

print(f"\n共 {n} 条")
print(f"  可读文本: {base}.txt")
print(f"  结构化:   {base}.jsonl")

# 预览前 5 行
print("\n--- 预览 ---")
with open(base + ".txt", encoding="utf-8") as f:
    for i, line in enumerate(f):
        if i >= 8:
            break
        print(line.rstrip()[:120])
