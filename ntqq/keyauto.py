# -*- coding: utf-8 -*-
"""
keyauto —— 从本机已登录的协议端取 NTQQ 数据库密钥

职责只有一个：**给定一个 nt_msg.db 路径，返回它的 dbKey。**

不启动任何进程，不注入 QQ，不 hook，不扫内存，不解密。
协议端（NapCat / Lagrange / LLOneBot）需要你自己先起好并登录 QQ。

原理
----
dbKey 由腾讯服务器按登录态下发（OIDB 0xCDE_2）。协议端已登录，
我们只是请它公开的 HTTP 接口 `request_decrypt_key` 代发一次请求：

    dbSalt = nt_msg.db[47:175]        ← 明文，128 hex
      └─ request_decrypt_key(db_path)
           └─ 协议端读 salt → OIDB 0xCDE_2 → 服务器 → dbKey (16 B ASCII)

已知坑
------
协议端用 readFile 整文件读，>2 GiB 的库会直接失败。
故先按真实路径请求，失败自动改用 175 字节探针文件重试。

用法
----
    from . import keyauto
    key = keyauto.fetch(db_path)                      # 自动发现端点
    key = keyauto.fetch(db_path, port=3000, token="")  # 指定端点

    python -m ntqq.keyauto "<nt_msg.db>"
"""
from __future__ import annotations

import json
import os
import re
import socket
import tempfile
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from typing import Optional

# ─── 常量 ────────────────────────────────────────────────
SALT_OFFSET = 47
SALT_LEN = 128
PROBE_SIZE = SALT_OFFSET + SALT_LEN          # 175

DEFAULT_PORTS = (3000, 3001, 8080, 5700, 6700, 3002)
PROBE_TIMEOUT = 1.5
KEY_TIMEOUT = 60

ENV_ROOT = ("SHIJIAN_PROTOCOL_ROOT", "NTQQ_PROTOCOL_ROOT")
ROOT_HINTS = ("napcat", "lagrange", "llonebot", "asterbot")

CFG_GLOBS = (
    "config/onebot_*.json",
    "config/onebot*.json",
    "config/onebot11_*.json",
    "napcat/config/onebot11_*.json",
    "config/*onebot*.json",
    "appsettings.json",
    "appsettings.*.json",
)
TOKEN_KEYS = ("accessToken", "access_token", "token", "access-token", "AccessToken")
KEY_FIELDS = ("db_key", "dbKey", "key")


# ══════════════════════════════════════════════════════════
# 一、dbSalt 与探针
# ══════════════════════════════════════════════════════════

def read_salt(db_path: str) -> str:
    """读第 47..175 字节的 128 位十六进制 dbSalt。"""
    with open(db_path, "rb") as f:
        head = f.read(PROBE_SIZE)
    if len(head) < PROBE_SIZE:
        raise ValueError("文件不足 175 字节，不是 NTQQ 数据库。")
    salt = head[SALT_OFFSET:SALT_OFFSET + SALT_LEN].decode("ascii", "replace")
    if not re.fullmatch(r"[0-9a-fA-F]{128}", salt):
        raise ValueError("第 47–175 字节不是 128 位十六进制 dbSalt。")
    return salt.lower()


def make_probe(db_path: str) -> str:
    """
    生成 175 字节探针文件：前 47 字节 0 + 128 字节真 salt。

    协议端读 [47:175] 得到的 salt 与真实库完全一致，
    但文件只有 175 字节，绕过它的 2 GiB 整读限制。
    """
    salt = read_salt(db_path)
    fd, tmp = tempfile.mkstemp(prefix="shijian_salt_", suffix=".bin")
    with os.fdopen(fd, "wb") as f:
        f.write(bytes(SALT_OFFSET) + salt.encode("ascii"))
    return tmp


# ══════════════════════════════════════════════════════════
# 二、端点发现
# ══════════════════════════════════════════════════════════

def candidate_roots(extra=None) -> list[Path]:
    """可能存放协议端的目录（浅层枚举，不深扫）。"""
    roots: list[Path] = []

    for env in ENV_ROOT:
        v = os.environ.get(env)
        if v:
            roots.append(Path(v))

    for base in (os.environ.get("LOCALAPPDATA"), os.environ.get("APPDATA"),
                 os.environ.get("USERPROFILE"), os.environ.get("ProgramFiles"),
                 os.environ.get("ProgramFiles(x86)")):
        if base:
            b = Path(base)
            for hint in ROOT_HINTS:
                roots.append(b / hint.capitalize())
                roots.append(b / hint)

    for letter in "CDEFGH":
        d = Path(f"{letter}:\\")
        try:
            if not d.exists():
                continue
            for child in d.iterdir():
                if child.is_dir() and any(h in child.name.casefold() for h in ROOT_HINTS):
                    roots.append(child)
        except (OSError, PermissionError):
            continue

    if extra:
        roots.extend(Path(p) for p in extra)

    seen, out = set(), []
    for r in roots:
        try:
            k = str(r.resolve()).casefold()
        except OSError:
            continue
        if k in seen or not r.is_dir():
            continue
        seen.add(k)
        out.append(r)
    return out


def config_files(roots=None) -> list[Path]:
    """按 glob 找 onebot 配置文件。"""
    files: list[Path] = []
    for root in (roots if roots is not None else candidate_roots()):
        for pat in CFG_GLOBS:
            try:
                files.extend(p for p in root.glob(pat) if p.is_file())
            except (OSError, ValueError):
                continue
        try:
            for sub in root.iterdir():
                if not sub.is_dir():
                    continue
                for pat in ("config/onebot_*.json", "config/onebot11_*.json"):
                    try:
                        files.extend(p for p in sub.glob(pat) if p.is_file())
                    except (OSError, ValueError):
                        continue
        except (OSError, PermissionError):
            continue

    seen, out = set(), []
    for f in files:
        try:
            k = str(f.resolve()).casefold()
        except OSError:
            continue
        if k not in seen:
            seen.add(k)
            out.append(f)
    return out


def endpoints_from_config(path: Path) -> list[dict]:
    """
    从一份配置里抽出 HTTP 端点。

    兼容：
      NapCat    {"httpServers":[{"host","port","token"}]}
      Lagrange  {"Implementations":[{"Host","Port","AccessToken"}]}
    """
    try:
        data = json.loads(path.read_text("utf-8", errors="replace"))
    except (OSError, ValueError):
        return []

    m = re.search(r"(\d{5,12})", path.stem)
    uin = m.group(1) if m else ""
    kind = next((k for k in ("napcat", "lagrange", "llonebot")
                 if k in str(path).casefold()), "onebot")

    out: list[dict] = []
    stack = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            # 跳过 WebSocket 服务
            if node.get("enableWebSocket") is True or "role" in node:
                stack.extend(node.values())
                continue

            port = node.get("port") or node.get("Port")
            if isinstance(port, str) and port.isdigit():
                port = int(port)
            if isinstance(port, int) and 1 <= port <= 65535:
                host = node.get("host") or node.get("Host") or "127.0.0.1"
                if not isinstance(host, str) or host in ("127.0.0.1", "localhost",
                                                         "0.0.0.0", "::1", ""):
                    token = next((node[k] for k in TOKEN_KEYS
                                  if isinstance(node.get(k), str) and node[k].strip()), "")
                    out.append({"port": port, "token": token, "uin": uin,
                                "source": str(path), "kind": kind})
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return out


# ══════════════════════════════════════════════════════════
# 三、探活
# ══════════════════════════════════════════════════════════

def _post(port: int, action: str, params: dict, token: str,
          envelope: bool = True, timeout: float = 20):
    """POST 一次；成功返回解析后的 dict，失败返回 None。"""
    body = json.dumps({"action": action, "params": params} if envelope else params).encode()
    hdr = {"Content-Type": "application/json"}
    if token:
        hdr["Authorization"] = "Bearer " + token

    try:
        c = HTTPConnection("127.0.0.1", port, timeout=timeout)
        c.request("POST", "/" if envelope else "/" + action, body, hdr)
        r = c.getresponse()
        blob = r.read(4 << 20)
        c.close()
    except (OSError, socket.timeout, HTTPException):
        return None

    if r.status != 200:
        return None
    try:
        return json.loads(blob)
    except (UnicodeError, ValueError):
        return None


def probe(port: int, token: str = "", timeout: float = PROBE_TIMEOUT) -> Optional[str]:
    """
    探活：返回登录的 QQ 号；服务活着但未登录返回 ''；不可达返回 None。
    """
    for envelope in (True, False):
        obj = _post(port, "get_login_info", {}, token, envelope, timeout)
        if obj is None:
            continue
        if obj.get("status") != "ok":
            continue
        uin = str((obj.get("data") or {}).get("user_id") or "")
        return uin if uin.isdecimal() else ""
    return None


def port_open(port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def db_account(db_path: Optional[str]) -> str:
    """从路径推断所属 QQ：...\\Tencent Files\\<uin>\\nt_qq\\nt_db\\nt_msg.db"""
    if not db_path:
        return ""
    try:
        for cand in list(Path(db_path).parents)[:4]:
            if cand.name.isdecimal() and 5 <= len(cand.name) <= 12:
                return cand.name
    except (OSError, ValueError):
        pass
    return ""


def discover(db_path: Optional[str] = None, deep: bool = True) -> list[dict]:
    """
    返回候选端点（已排序）。每项含 port/token/uin/source/kind/alive/account/score。
    """
    want = db_account(db_path)

    ends: list[dict] = []
    for cfg in config_files():
        ends.extend(endpoints_from_config(cfg))

    # 同端口去重，优先留有 token 的
    merged: dict[int, dict] = {}
    for e in ends:
        old = merged.get(e["port"])
        if old is None or (not old["token"] and e["token"]):
            merged[e["port"]] = e
    ends = list(merged.values())

    # 配置没找到时盲探常见端口
    if deep:
        known = {e["port"] for e in ends}
        for p in DEFAULT_PORTS:
            if p not in known and port_open(p):
                ends.append({"port": p, "token": "", "uin": "", "source": "probe", "kind": "unknown"})

    for e in ends:
        account = probe(e["port"], e["token"])
        e["alive"] = account is not None
        e["account"] = account or ""
        score = 0
        if want and e["account"] == want:
            score += 100
        if e["alive"]:
            score += 50
        if e["token"]:
            score += 5
        if e["source"] != "probe":
            score += 3
        e["score"] = score

    ends.sort(key=lambda x: (-x["score"], x["port"]))
    return ends


def best_endpoint(db_path: Optional[str] = None, deep: bool = True) -> tuple[int, str]:
    """返回 (port, token)；找不到就退回 (3000, "")，让上层报正常的连接错误。"""
    ends = discover(db_path, deep=deep)
    for e in ends:
        if e["alive"]:
            return e["port"], e["token"]
    if ends:
        return ends[0]["port"], ends[0]["token"]
    return 3000, ""


# ══════════════════════════════════════════════════════════
# 四、取密钥
# ══════════════════════════════════════════════════════════

def _request_key(port: int, token: str, db_path) -> str:
    """
    调 request_decrypt_key。依次尝试两种请求形态：

        envelope=True    POST /          body={"action":..,"params":{..}}
        envelope=False   POST /<action>  body={..}        （部分端如此）

    两种都失败才报错。
    """
    errors = []
    for envelope in (True, False):
        obj = _post(port, "request_decrypt_key", {"db_path": str(db_path)},
                    token, envelope, KEY_TIMEOUT)
        if obj is None:
            errors.append("端点无响应或 HTTP 非 200")
            continue
        if obj.get("status") != "ok":
            errors.append(obj.get("wording") or f"retcode={obj.get('retcode')}")
            continue

        data = obj.get("data")
        if isinstance(data, dict):
            data = next((data[k] for k in KEY_FIELDS if data.get(k)), None)
        if not isinstance(data, str) or not data:
            errors.append("返回体无密钥字段")
            continue
        if len(data) > 512 or "\x00" in data:
            errors.append("返回的密钥格式异常")
            continue
        return data

    raise ValueError("；".join(dict.fromkeys(errors)) or "未知失败")


def fetch(db_path: str, port: Optional[int] = None,
          token: Optional[str] = None) -> str:
    """
    核心入口：返回 dbKey。

    port=None 时自动发现已登录端点；否则用指定端点。
    先按真实路径请求，失败自动用 175 字节探针重试（绕过 2 GiB 限制）。
    """
    if not port:
        port, token = best_endpoint(db_path)
    token = token or ""

    if probe(port, token, 3.0) is None:
        raise ValueError(
            f":{port} 上没有可用的 OneBot 服务。\n"
            f"  · 确认协议端已启动并登录 QQ\n"
            f"  · 或手动指定：--port 3000 --token xxxx\n"
            f"  · 或无协议端时改用：tools/frida_ntqq_key.js"
        )

    try:
        return _request_key(port, token, Path(db_path).resolve())
    except ValueError as first:
        probe_path = make_probe(db_path)
        try:
            return _request_key(port, token, probe_path)
        except ValueError:
            raise ValueError(f"{first}\n（175 字节探针重试也失败：多半是令牌错误，或该端不支持此接口）")
        finally:
            try:
                os.unlink(probe_path)
            except OSError:
                pass


# ══════════════════════════════════════════════════════════
# 五、CLI
# ══════════════════════════════════════════════════════════

def describe(db_path: Optional[str] = None) -> str:
    want = db_account(db_path) if db_path else ""
    lines = [f"目标库所属 QQ: {want or '(未从路径识别)'}", ""]

    files = config_files()
    lines.append(f"配置文件 {len(files)} 份:")
    for f in files:
        lines.append(f"  {f}")
    lines.append("")

    ends = discover(db_path)
    lines.append(f"端点 {len(ends)} 个（按优先级）:")
    for e in ends:
        state = f"在线({e['account']})" if e["alive"] else "离线/未登录"
        lines.append(f"  :{e['port']:<6} {e['kind']:<10} {state:<16} "
                     f"token={'有' if e['token'] else '无':<2} score={e['score']}  {e['source']}")

    if not any(e["alive"] for e in ends):
        lines.append("")
        lines.append("没有在线端点。本模块不启动协议端——")
        lines.append("请先把 NapCat / Lagrange 一类协议端启动并登录 QQ，再来取密钥。")
    return "\n".join(lines)


if __name__ == "__main__":
    import argparse
    import sys

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                        # noqa: BLE001
        pass

    ap = argparse.ArgumentParser(description="取 NTQQ 数据库密钥")
    ap.add_argument("db", nargs="?", default=None, help="nt_msg.db（省略则只列出端点）")
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--token", default=None)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    if not a.db:
        print(describe())
        sys.exit(0)

    try:
        key = fetch(a.db, a.port, a.token)
    except ValueError as e:
        print(f"[-] {e}")
        sys.exit(1)

    if a.json:
        print(json.dumps({"db": str(Path(a.db).resolve()),
                          "db_key": key, "length": len(key)}, ensure_ascii=False))
    else:
        print(f"库       {Path(a.db).resolve()}")
        print(f"密钥     {key}")
        print(f"长度     {len(key)} 字节")
