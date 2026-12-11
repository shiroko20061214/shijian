# -*- coding: utf-8 -*-
"""
通过 OneBot v11 端点获取数据库密钥

原理（详见 docs/PRINCIPLE.md）：
    客户端把 dbSalt 发给服务器（OIDB 0xCDE_2），服务器按登录态换算出该库专属的
    16 字节 dbKey 回传。本模块只负责"借一个已登录的端点"发这个请求。

支持的取密钥方式（自动降级）：
    action  —— request_decrypt_key { db_path }        部分协议端
    oidb    —— send_oidb_0xcde_2    { db_salt }       NapCat / Lagrange 等

见 docs/TODO.md #2：需要补更多端的具体 action 名。
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Optional

from .header import extract_salt, make_probe_file

# 各端可能的 action 名，按尝试顺序
ACTION_NAMES = ("request_decrypt_key", "nc_get_db_key", "get_db_key", "request_db_key")
OIDB_NAMES = ("send_oidb_0xcde_2", "oidb_0xcde_2", "send_oidb")


class OneBotClient:
    """极简 OneBot v11 HTTP 客户端。"""

    def __init__(self, url: str, token: str = "", timeout: int = 60):
        self.url = url.rstrip("/") + "/"
        self.token = token
        self.timeout = timeout

    def call(self, action: str, params: Optional[dict] = None) -> dict:
        body = json.dumps(
            {"action": action, "params": params or {}, "echo": "ntqq"},
            ensure_ascii=False,
        ).encode("utf-8")

        req = urllib.request.Request(self.url, data=body, method="POST")
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        req.add_header("Content-Type", "application/json; charset=utf-8")

        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def try_ok(self, action: str, params: Optional[dict] = None) -> Optional[dict]:
        """成功返回 data，任何失败返回 None（不抛异常，便于降级尝试）。"""
        try:
            r = self.call(action, params)
        except urllib.error.HTTPError:
            return None
        except Exception:                                     # noqa: BLE001
            return None
        if str(r.get("status")) != "ok":
            return None
        return r.get("data")

    def supported_actions(self) -> Optional[list]:
        """部分端提供 action 清单。"""
        for act in ("get_supported_actions", "get_actions", "get_version_info"):
            d = self.try_ok(act)
            if d:
                return d if isinstance(d, list) else [d]
        return None


# ══════════════════════════════════════════════════════════════════
# 方式 A：action（把文件路径交过去，端自己读 salt）
# ══════════════════════════════════════════════════════════════════

def get_key_via_action(cli: OneBotClient, db_path: str,
                       action: Optional[str] = None) -> str:
    """
    常见实现风格。用探针文件绕过端的 2 GiB 限制。
    """
    probe_dir = os.path.join(os.path.dirname(os.path.abspath(db_path)), ".ntqq_probe")
    os.makedirs(probe_dir, exist_ok=True)
    probe = os.path.join(probe_dir, "salt_probe.bin")
    make_probe_file(db_path, probe)

    names = (action,) if action else ACTION_NAMES
    last_err = None
    for name in names:
        data = cli.try_ok(name, {"db_path": probe})
        if not data:
            last_err = f"{name}: 无有效响应"
            continue
        for k in ("db_key", "dbKey", "key", "db_key_hex"):
            if isinstance(data, dict) and data.get(k):
                return data[k]
        last_err = f"{name}: 返回体无密钥字段 {list(data) if isinstance(data, dict) else data}"
    raise RuntimeError(f"action 方式全部失败\n  " + "\n  ".join(str(last_err)))


# ══════════════════════════════════════════════════════════════════
# 方式 B：oidb 透传（直接把 salt 交过去）
# ══════════════════════════════════════════════════════════════════

def get_key_via_oidb(cli: OneBotClient, db_path: str,
                     action: Optional[str] = None) -> str:
    salt = extract_salt(db_path)
    names = (action,) if action else OIDB_NAMES
    last_err = None
    for name in names:
        for params in ({"db_salt": salt}, {"salt": salt}, {"dbSalt": salt}):
            data = cli.try_ok(name, params)
            if not data:
                continue
            if isinstance(data, str):
                return data
            for k in ("dbKey", "db_key", "key"):
                if data.get(k):
                    return data[k]
            last_err = f"{name}: 返回体无密钥字段 {list(data)}"
    raise RuntimeError(f"oidb 方式全部失败\n  " + str(last_err))


# ══════════════════════════════════════════════════════════════════
# 统一入口
# ══════════════════════════════════════════════════════════════════

def get_key(cli: OneBotClient, db_path: str,
            method: str = "auto", action: Optional[str] = None) -> str:
    """
    method:
        'action'  只用 action 方式
        'oidb'    只用 oidb 方式
        'auto'    先 action 后 oidb（默认）
    """
    if method == "action":
        return get_key_via_action(cli, db_path, action)
    if method == "oidb":
        return get_key_via_oidb(cli, db_path, action)

    errors = []
    for fn in (get_key_via_action, get_key_via_oidb):
        try:
            key = fn(cli, db_path, action)
            print(f"[+] 取密钥成功（{fn.__name__}）", flush=True)
            return key
        except Exception as e:                                # noqa: BLE001
            errors.append(f"{fn.__name__}: {e}")
    raise RuntimeError("所有取密钥方式均失败：\n  " + "\n  ".join(errors))


def verify_key(work_db: str, key: str) -> bool:
    """用明文副本验证密钥。"""
    from .cipher import open_cipher
    try:
        c = open_cipher(work_db, key, readonly=True)
        n = c.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
        c.close()
        print(f"[+] 密钥有效，sqlite_master objects = {n}", flush=True)
        return n > 0
    except Exception as e:                                    # noqa: BLE001
        print(f"[-] 密钥无效: {e}", flush=True)
        return False
