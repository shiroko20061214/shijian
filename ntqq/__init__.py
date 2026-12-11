# -*- coding: utf-8 -*-
"""
ntqq-toolkit
============

NTQQ（QQ 9.9.x）数据库离线解密与导出。

模块
----
    header    1024 字节头识别、dbSalt 提取、探针文件
    cipher    SQLCipher4 连接、剥头、WAL 附加、checkpoint、自检
    keyfetch  通过 OneBot v11 端点取密钥（action / oidb 双路）
    proto     protobuf wire 解码、40800 解析
    query     表列举、群/私聊迭代、导出
    cli       python -m ntqq

典型用法
--------
    >>> from ntqq import header, cipher, keyfetch, query
    >>> salt = header.extract_salt("nt_msg.db")
    >>> cli  = keyfetch.OneBotClient("http://127.0.0.1:3000/", token="xxx")
    >>> key  = keyfetch.get_key(cli, "nt_msg.db")
    >>> cipher.prepare("nt_msg.db", "nt_msg_work.db", key)
    >>> conn = cipher.open_cipher("nt_msg_work.db", key, readonly=True)
    >>> n, _ = query.export_group(conn, <GROUP_ID>, "out/group.jsonl")
"""

__version__ = "0.1.0"
__all__ = ["header", "cipher", "keyfetch", "proto", "query", "const", "cli"]
