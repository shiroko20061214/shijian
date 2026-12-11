# -*- coding: utf-8 -*-
"""
1024 字节自定义头的识别与 dbSalt 提取

布局（实测）：

    offset 0x000  "SQLite header 3\\0"    ← 伪装头
    offset 0x020  "QQ_NT DB"             ← 真正的标识
    offset 0x02F  128 hex = dbSalt       ← 明文存放
    offset 0x400  SQLCipher 4 数据

见 docs/PRINCIPLE.md
"""
from __future__ import annotations

import os
import re

from .const import (
    MAGIC_FAKE,
    MAGIC_REAL,
    NTQQ_HEADER_SIZE,
    SALT_LEN,
    SALT_OFFSET,
)

_HEX128 = re.compile(r"[0-9a-fA-F]{128}")


def inspect_header(path: str) -> dict:
    """
    判定文件是否为 NTQQ 加密库并解析结构。

    返回 dict:
        path            文件路径
        size            字节数
        magic           头 16 字节
        is_ntqq         是否为 NTQQ 库（依据 "QQ_NT DB"）
        is_plain_sqlite 是否为未加密的普通 SQLite
        cipher_hint     加密算法标识，如 "HMAC_SHA1("
        salt            dbSalt（128 位小写 hex），提取失败为 None
        salt_offset     dbSalt 偏移
        header_size     自定义头长度
    """
    if not os.path.exists(path):
        raise FileNotFoundError(path)

    with open(path, "rb") as f:
        head = f.read(NTQQ_HEADER_SIZE)

    info = {
        "path": path,
        "size": os.path.getsize(path),
        "magic": head[:16],
        "is_ntqq": MAGIC_REAL in head,
        "is_plain_sqlite": b"SQLite format 3\x00" == head[:16],
        "cipher_hint": None,
        "salt": None,
        "salt_offset": SALT_OFFSET,
        "header_size": NTQQ_HEADER_SIZE,
    }

    # 加密算法标识：找 "HMAC_SHA1("
    i = head.find(b"HMAC_SHA")
    if i >= 0:
        j = head.find(b"(", i)
        end = (j + 1) if j > 0 else i + 16
        info["cipher_hint"] = head[i:end].decode("ascii", "replace")

    # dbSalt：47..175，必须是 128 hex
    raw = head[SALT_OFFSET:SALT_OFFSET + SALT_LEN]
    try:
        s = raw.decode("ascii")
        if _HEX128.fullmatch(s):
            info["salt"] = s.lower()
    except UnicodeDecodeError:
        pass

    # 兼容：极少数版本头长度不同，扫描前 2 KiB 找 128 hex
    if info["salt"] is None and info["is_ntqq"]:
        with open(path, "rb") as f:
            wide = f.read(2048)
        for m in _HEX128.finditer(wide.decode("latin-1")):
            info["salt"] = m.group().lower()
            info["salt_offset"] = m.start()
            info["salt_scan_fallback"] = True
            break

    return info


def extract_salt(path: str) -> str:
    """只取 dbSalt，失败抛异常。"""
    info = inspect_header(path)
    if not info["is_ntqq"]:
        if info["is_plain_sqlite"]:
            raise ValueError(f"{path} 是未加密的普通 SQLite，无需解密")
        raise ValueError(f"{path} 缺少 'QQ_NT DB' 标识，不是 NTQQ 数据库")
    if not info["salt"]:
        raise ValueError(
            f"{path} 第 {SALT_OFFSET}..{SALT_OFFSET + SALT_LEN} 字节不是合法 128 hex；"
            f"可能是旧版布局、文件损坏，或并非 nt_msg 系列库"
        )
    return info["salt"]


def make_probe_file(path: str, out_path: str) -> str:
    """
    生成 175 字节探针文件：前 47 字节 0 + 128 字节真 salt。

    用途：某些协议端用 readFile 整文件读，>2 GiB 会失败。
    指向探针文件即可绕过，它读到的内容与真实库完全一致。
    """
    salt = extract_salt(path)
    with open(out_path, "wb") as f:
        f.write(bytes(SALT_OFFSET) + salt.encode("ascii"))
    size = os.path.getsize(out_path)
    assert size == SALT_OFFSET + SALT_LEN, f"探针大小异常: {size}"
    return out_path
