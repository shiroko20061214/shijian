# -*- coding: utf-8 -*-
"""
01 — 只看头部结构（不需要登录态、不需要密钥）

    python examples/01_inspect.py "%USERPROFILE%\\Documents\\Tencent Files\\<QQ>\\nt_qq\\nt_db\\nt_msg.db"
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ntqq.header import inspect_header

DB = sys.argv[1] if len(sys.argv) > 1 else r"%USERPROFILE%\\Documents\Tencent Files\<QQ>\nt_qq\nt_db\nt_msg.db"

info = inspect_header(DB)

print(f"文件        {DB}")
print(f"大小        {info['size']:,} B  ({info['size'] / 1024**3:.3f} GiB)")
print(f"头 16 字节  {info['magic']!r}")
print(f"是 NTQQ 库  {info['is_ntqq']}")
print(f"是明文库    {info['is_plain_sqlite']}")
print(f"加密标识    {info['cipher_hint']!r}")
print(f"头部长度    {info['header_size']} B")
if info["salt"]:
    print(f"dbSalt      {info['salt']}   ← 偏移 {info['salt_offset']}, 长度 {len(info['salt'])}")
else:
    print("dbSalt      提取失败")
