# -*- coding: utf-8 -*-
"""
03 — 导出整群

    python examples/03_export_group.py nt_msg_work.db <DBKEY> <GROUP_ID>
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ntqq.cipher import open_cipher
from ntqq.query import export_group, group_time_range, list_groups

DB = sys.argv[1]
KEY = sys.argv[2]
GROUP = int(sys.argv[3]) if len(sys.argv) > 3 else <GROUP_ID>

conn = open_cipher(DB, KEY, readonly=True)

print("库内群列表：")
groups = list_groups(conn)

r = group_time_range(conn, GROUP)
print(f"\n目标群 {GROUP}  占用 {r[2] if r else '?'} 条  {r[0] if r else '?'} → {r[1] if r else '?'}")

t0 = time.time()
n, n_text = export_group(conn, GROUP, f"out/group_{GROUP}.jsonl")
conn.close()

print(f"\n完成: {n} 条（含文本 {n_text}）  耗时 {time.time() - t0:.1f}s")
print(f"输出: out/group_{GROUP}.jsonl")
