# -*- coding: utf-8 -*-
r"""
qqclient —— 自包含的 QQ 协议客户端

架构（已实测跑通）
------------------
    本项目 (Python)
        │  ① 自写加载器（修 IAT + 调 DllMain）
        ├──────────────► QQ.exe  ── native 模块在内存里
        │                            └─ \\.\pipe\mojo.{pid}.control
        │  ② 管道桥 (Node，libuv)
        └──────────────► 命名管道
                            └─ op=2 请求 → OIDB → 腾讯服务器

实测成功记录（2026-12-08）
--------------------------
    injector.inject()   → ok=True, relocs 827/827, iat 100/100, entry_rc=1
    管道                → mojo.22000.control  accepting=true
    hello               → op=1 value0=22000 msg="\\\\.\\pipe\\mojo.22000.control"
    登录通知            → op=7 value0=<QQ> flags=4 (LoggedIn)
    RequestDbKey        → op=4 body 里拿到 dbKey = <DBKEY>

关键约束
--------
· **管道只能连一次**：断开后重连会 SEM_TIMEOUT(121)，必须
  `unload + inject` 重置。所以客户端应保持长连接。
· 仍需 QQ 本身已登录——密钥和发消息都要登录态。
· serviceCmd 格式：`OidbSvcTrpcTcp.0x{command:X}_{sub}`
· 请求 body 是外层 OidbBase 包装：

      1: command     varint
      2: subCommand  varint
      3: errorCode   varint (0)
      4: body        bytes  ← 内层协议体
      5: errorMsg    string

用法
----
    c = QQClient()
    c.attach()                     # 连接
    print(c.db_key(db_salt))       # 取密钥（需 db_salt）
    c.call(3294, 2, inner_body)    # 任意 OIDB
    c.close()
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent / "tools"
BRIDGE = TOOLS / "pipebridge.cjs"


# ══════════════════════════════════════════════════════
# protobuf 原语
# ══════════════════════════════════════════════════════

def varint(n: int) -> bytes:
    out = bytearray()
    n = int(n)
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def pb_tag(field: int, wire: int) -> bytes:
    return varint((field << 3) | wire)


def pb_varint(field: int, value: int) -> bytes:
    return pb_tag(field, 0) + varint(value)


def pb_bytes(field: int, data: bytes) -> bytes:
    return pb_tag(field, 2) + varint(len(data)) + data


def pb_str(field: int, s: str) -> bytes:
    return pb_bytes(field, s.encode("utf-8"))


def oidb_wrap(command: int, sub: int, inner: bytes) -> bytes:
    """外层 OidbBase 包装。"""
    out = pb_varint(1, command) + pb_varint(2, sub) + pb_varint(3, 0)
    if inner:
        out += pb_bytes(4, inner)
    return out


def service_cmd(command: int, sub: int) -> str:
    return f"OidbSvcTrpcTcp.0x{command:X}_{sub}"


# ══════════════════════════════════════════════════════
# 读 db_salt
# ══════════════════════════════════════════════════════

def read_db_salt(db_path: str) -> str:
    """
    从 nt_msg.db 前 175 字节取 NTQQ 的 db_salt（128 个 hex 字符）。

    偏移 47:175，共 128 字节 ASCII。这是 RequestDbKey 必需的参数。
    """
    with open(db_path, "rb") as f:
        f.seek(47)
        raw = f.read(128)
    s = raw.decode("ascii", "replace").strip("\x00").strip()
    if len(s) < 64:
        # 退回 hex 形式
        s = raw.hex()
    return s


# ══════════════════════════════════════════════════════
# 客户端
# ══════════════════════════════════════════════════════

class QQClient:
    def __init__(self, pid: Optional[int] = None, verbose: bool = False):
        self.pid = pid
        self.verbose = verbose
        self._conn = None                 # pipeclient.PipeConnection
        self._seq = 0
        self._lock = threading.Lock()
        self._native: Optional[dict] = None
        self.hello: Optional[dict] = None
        self.login: Optional[dict] = None
        self.inject_report: Optional[dict] = None

    # ── 基础 ────────────────────────────────────
    def _log(self, msg: str):
        if self.verbose:
            print(f"  [{time.strftime('%H:%M:%S')}] {msg}", flush=True)

    def native(self) -> Optional[dict]:
        if self._native is None:
            from . import qqhook
            self._native = qqhook.native_files()
        return self._native

    def find_process(self) -> list[int]:
        from . import qqhook
        return qqhook.qq_pids()

    @property
    def account_uin(self) -> str:
        if self.login:
            return str(self.login.get("uin") or "")
        return ""

    # ── 连接 ────────────────────────────────────
    def attach(self, dll: Optional[str] = None, reset: bool = True) -> dict:
        """
        找 QQ → 载入模块 → 连管道。

        reset=True 时先 unload 已载入的模块，让管道实例释放
        （管道只能连一次，断开后必须重置）。
        """
        from . import injector, qqhook

        nf = self.native()
        if not nf:
            return {"ok": False,
                    "error": "找不到 native 模块（shijian-helper.node / shijian-core.dll）"}

        node = nf.get("node_exe")
        if not node:
            return {"ok": False,
                    "error": "找不到 Node.js（载入模块 需要）。"
                             "请到「设置」页点「安装」。"}

        pids = self.find_process()
        if not pids:
            # 重试一次：qq_pids 会起 node 子进程，偶发失败不该直接判死
            time.sleep(0.6)
            sys.modules["ntqq.qqhook"]._PIDS_CACHE["at"] = 0.0  # 强制刷缓存
            pids = self.find_process()
        if not pids:
            return {"ok": False,
                    "error": "没有检测到运行中的 QQ 主进程。\n"
                             f"· QQ 是否已启动并登录？\n"
                             f"· node: {node}\n"
                             f"· native: {nf.get('source')}\n"
                             f"详细原因见 %TEMP%\\shijian_key.log"}
        # 复用已有 pid 只在它仍然存活时；否则用新的（QQ 可能重开过）
        if self.pid not in pids:
            self.pid = pids[0]
        self._log(f"目标 QQ 主进程 {self.pid}（候选 {pids}）")

        target_dll = dll or nf["dll"]

        if reset:
            # 先卸载旧模块（如果能拿到 handle）
            try:
                r = qqhook.inject(self.pid)
                if r.get("ok"):
                    qqhook.uninstall(self.pid, r["handle"])
                    self._log("已卸载旧模块，释放管道")
                    time.sleep(1.0)
            except Exception:                                 # noqa: BLE001
                pass

        self._log(f"载入模块 {target_dll}")
        rep = injector.inject(target_dll, self.pid, call_entry=True, timeout_ms=15000)
        self.inject_report = rep
        self._log(f"载入 ok={rep.get('ok')} relocs={rep.get('relocs')} "
                  f"iat={rep.get('iat_fixed')} entry_rc={rep.get('entry_rc')}")
        if not rep.get("ok"):
            return {"ok": False, "pid": self.pid, "inject": rep,
                    "error": rep.get("error") or "模块加载未成功"}

        time.sleep(1.5)
        conn = self.connect()
        return {"ok": bool(conn.get("ok")), "pid": self.pid,
                "inject": rep, "connect": conn}

    # ── 桥接 ────────────────────────────────────
    def _ensure_conn(self):
        """建立纯 Python 管道连接（不需要 node）。"""
        from . import pipeclient
        if self._conn is not None:
            return self._conn
        if not self.pid:
            raise ValueError("未指定 pq pid")
        self._conn = pipeclient.PipeConnection(self.pid, "control", wait_ms=4000)
        h = self._conn.wait_hello(4000)
        self.hello = h.get("hello")
        self.login = h.get("login")
        return self._conn

    def connect(self, wait_ms: int = 4000) -> dict:
        """连接管道并等 hello / 登录通知。"""
        if not self.pid:
            return {"ok": False, "error": "未指定 pid"}
        try:
            conn = self._ensure_conn()
            h = conn.wait_hello(wait_ms)
            self.hello, self.login = h.get("hello"), h.get("login")
            return {"ok": bool(self.hello), "hello": self.hello,
                    "login": self.login}
        except Exception as exc:                              # noqa: BLE001
            self._conn = None
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def close(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:                                 # noqa: BLE001
                pass
            self._conn = None

    @property
    def connected(self) -> bool:
        return self._conn is not None and bool(self.hello)


    # ── OIDB 调用 ───────────────────────────────
    def call(self, command: int, sub: int, inner: bytes = b"",
             uin: Optional[str] = None, timeout: float = 40) -> dict:
        """
        发一个 OIDB 请求。

        inner 是**内层**协议体；外层 OidbBase 包装由本方法自动加。
        要自己控制外层，用 call_raw()。
        """
        return self.call_raw(service_cmd(command, sub),
                             oidb_wrap(command, sub, inner), uin, timeout)

    def call_raw(self, service_cmd_str: str, body: bytes,
                 uin: Optional[str] = None, timeout: float = 40) -> dict:
        """直接指定 serviceCmd 和完整 body（已含外层包装）。"""
        try:
            conn = self._ensure_conn()
        except Exception as exc:                              # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

        r = conn.call(service_cmd_str, body, uin, timeout)
        if not r.get("ok"):
            return r
        reply = r.get("reply") or b""
        r["reply"] = reply
        r["inner"] = _extract_field_bytes(reply, 4) or b""
        ec = _extract_varint(reply, 3)
        r["error_code"] = ec if ec is not None else r.get("status")
        return r


    # ── 已验证的能力 ────────────────────────────
    def db_key(self, db_path: str) -> dict:
        """
        取数据库密钥（RequestDbKey 3294/2）。

        实测已成功：返回 <DBKEY>
        """
        salt = read_db_salt(db_path)
        inner = pb_bytes(2, pb_str(1, salt))
        r = self.call(3294, 2, inner)
        if not r.get("ok"):
            return r
        key = _extract_field_bytes(r.get("inner", b""), 2) or b""
        key2 = _extract_field_bytes(key, 1) or b""
        r["db_salt"] = salt
        r["db_key"] = key2.decode("utf-8", "replace") if key2 else ""
        return r

    def group_list(self) -> list[dict]:
        """
        实时群列表（FetchGroupList 4069/2）。实测成功，返回 73 KB。

        返回 [{'uin','name','members','max_members','uid'}, ...]

        回复结构（实测还原）：
            field2 (repeated):
              field3 = 群号
              field4 = 群信息
                field1.field2 = 群 UID
                field3 = 人数上限
                field4 = 当前人数
                field5 = 群名
        """
        inner = pb_bytes(
            1,
            pb_bytes(1, b"".join(pb_varint(f, 1)
                                 for f in list(range(1, 33)) + [5001, 5002, 5003]))
            + pb_bytes(2, b"".join(pb_varint(f, 1) for f in range(1, 9)))
            + pb_bytes(3, b"".join(pb_varint(f, 1) for f in (5, 6))),
        )
        r = self.call(4069, 2, inner, timeout=40)
        if not r.get("ok"):
            return []
        out = []
        for field, wire, val in _walk(r.get("inner") or b""):
            if field != 2 or wire != 2:
                continue
            uin = 0
            info = b""
            for f2, w2, v2 in _walk(val):
                if f2 == 3 and w2 == 0:
                    uin = v2
                elif f2 == 4 and w2 == 2:
                    info = v2
            if not uin:
                continue
            rec = {"uin": str(uin), "name": "", "members": 0,
                   "max_members": 0, "uid": ""}
            for f3, w3, v3 in _walk(info):
                if f3 == 1 and w3 == 2:
                    for f4, w4, v4 in _walk(v3):
                        if f4 == 2 and w4 == 2:
                            rec["uid"] = v4.decode("utf-8", "replace")
                elif f3 == 3 and w3 == 0:
                    rec["max_members"] = v3
                elif f3 == 4 and w3 == 0:
                    rec["members"] = v3
                elif f3 == 5 and w3 == 2:
                    rec["name"] = v3.decode("utf-8", "replace")
            out.append(rec)
        return out

    # ── 群管理（OIDB）────────────────────────────
    def kick_member(self, group_uin: int, target_uid: str,
                    reject_add: bool = False, reason: str = "") -> dict:
        """
        踢人（OIDB 2208/1）。

        OidbKickMember:
          1 groupUin (varint)
          3 targetUid (bytes)   ← 是 uid，不是 QQ 号
          4 rejectAddRequest (varint)
          5 reason (bytes)
        """
        inner = pb_varint(1, int(group_uin))
        inner += pb_bytes(3, target_uid.encode())
        inner += pb_varint(4, 1 if reject_add else 0)
        if reason:
            inner += pb_str(5, reason)
        return self.call(2208, 1, inner)

    def mute_member(self, group_uin: int, target_uid: str,
                    duration: int = 600, mute_type: int = 0) -> dict:
        """
        禁言（OIDB 4691/1）。

        OidbMuteMember:
          1 groupUin (varint)
          2 type (varint)
          3 body (msg) { 1 targetUid, 2 duration }

        duration 单位秒，0 表示解除禁言。
        """
        body = pb_bytes(1, target_uid.encode()) + pb_varint(2, int(duration))
        inner = (pb_varint(1, int(group_uin)) + pb_varint(2, mute_type)
                 + pb_bytes(3, body))
        return self.call(4691, 1, inner)

    def set_member_card(self, group_uin: int, target_uid: str,
                        name: str) -> dict:
        """
        改群名片（OIDB 2300/3）。

        OidbRenameMember:
          1 groupUin (varint)
          3 body (msg) { 1 targetUid, 8 targetName }
        """
        body = pb_bytes(1, target_uid.encode()) + pb_bytes(8, name.encode())
        inner = pb_varint(1, int(group_uin)) + pb_bytes(3, body)
        return self.call(2300, 3, inner)

    # ── 发消息 ──────────────────────────────────
    SEND_MSG_CMD = "MessageSvc.PbSendMsg"

    def send_group_msg(self, group_uin: int, text: str,
                       timeout: float = 30) -> dict:
        """
        发送群文本消息。

        协议（已实测验证：服务端正确解析群号与内容）
            serviceCmd = "MessageSvc.PbSendMsg"
            SendMessageRequest:
              1 routingHead { 2 grp { 1 groupCode } }
              2 contentHead { 1 msgType = 1 }
              3 messageBody { 1 richText { 2 elems[] { 1 text { 1 str } } } }
              4 clientSequence  5 random  6 syncCookie
              8 via  9 dataStatist  14 multiSendSeq
        """
        import random as _rnd

        text_elem = pb_bytes(1, pb_str(1, text))
        elem = pb_bytes(1, text_elem)
        rich = pb_bytes(2, elem)
        mbody = pb_bytes(1, rich)
        content = pb_varint(1, 1)
        grp = pb_varint(1, int(group_uin))
        routing = pb_bytes(2, grp)

        out = b""
        out += pb_bytes(1, routing)
        out += pb_bytes(2, content)
        out += pb_bytes(3, mbody)
        out += pb_varint(4, 0)
        out += pb_varint(5, _rnd.randint(1, 0x7FFFFFFF))
        out += pb_bytes(6, b"")
        out += pb_varint(8, 0)
        out += pb_varint(9, 0)
        out += pb_varint(14, 0)

        r = self.call_raw(self.SEND_MSG_CMD, out, timeout=timeout)
        if not r.get("ok"):
            return r
        reply = r.get("reply") or b""
        # 错误文本在 field 2
        err = _extract_field_bytes(reply, 2)
        r["message_id"] = _extract_varint(reply, 1)
        r["error_text"] = (err.decode("utf-8", "replace") if err else "")
        r["success"] = (r.get("error_code") == 0)
        return r

    def group_members(self, group_uin: int, page: int = 0) -> list[dict]:
        flags = b"".join(pb_varint(f, 1)
                         for f in (1, 2, 3, 13, 16, 17, 18, 20, 21, 22, 23,
                                   24, 25, 103, 104, 105, 106, 108, 200, 201))
        inner = (pb_varint(1, group_uin) + pb_varint(2, 5) + pb_varint(3, 2)
                 + pb_bytes(4, flags))
        if page:
            inner += pb_varint(5, page)
        r = self.call(4071, 3, inner, timeout=40)
        if not r.get("ok"):
            return []

        out = []
        for field, wire, val in _walk(r.get("inner") or b""):
            if field != 2 or wire != 2:
                continue
            rec = {"uid": "", "uin": "", "name": "", "card": "", "role": ""}
            for f2, w2, v2 in _walk(val):
                if f2 == 1 and w2 == 2:          # 身份
                    for f3, w3, v3 in _walk(v2):
                        if f3 == 2 and w3 == 2:
                            rec["uid"] = v3.decode("utf-8", "replace")
                elif f2 == 2 and w2 == 0:
                    rec["uin"] = str(v2)
                elif f2 == 10 and w2 == 2:
                    rec["name"] = v2.decode("utf-8", "replace")
                elif f2 == 11 and w2 == 2:
                    rec["card"] = v2.decode("utf-8", "replace")
                elif f2 == 20 and w2 == 0:
                    rec["role"] = {2: "admin", 4: "owner"}.get(v2, "member")
            out.append(rec)
        return out



# ══════════════════════════════════════════════════════
# 极简 protobuf 解析（只够用）
# ══════════════════════════════════════════════════════

def _read_varint(data: bytes, off: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while off < len(data):
        b = data[off]
        off += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            break
        shift += 7
    return result, off


def _walk(data: bytes):
    """产出 (field, wire, value_or_bytes)。"""
    off = 0
    while off < len(data):
        try:
            tag, off = _read_varint(data, off)
        except Exception:                                     # noqa: BLE001
            return
        field = tag >> 3
        wire = tag & 7
        if field == 0:
            return
        if wire == 0:
            v, off = _read_varint(data, off)
            yield field, wire, v
        elif wire == 2:
            n, off = _read_varint(data, off)
            yield field, wire, data[off:off + n]
            off += n
        elif wire == 5:
            yield field, wire, data[off:off + 4]
            off += 4
        elif wire == 1:
            yield field, wire, data[off:off + 8]
            off += 8
        else:
            return


def _extract_varint(data: bytes, field: int) -> Optional[int]:
    for f, w, v in _walk(data):
        if f == field and w == 0:
            return v
    return None


def _extract_field_bytes(data: bytes, field: int) -> Optional[bytes]:
    for f, w, v in _walk(data):
        if f == field and w == 2:
            return v
    return None


def describe() -> dict:
    from . import oidb, qqhook
    return {
        "native": qqhook.describe(),
        "protocols": len(oidb.COMMANDS),
        "engine": "pure-python-pipe",
        "verified": ["inject", "pipe connect", "hello", "login notice",
                     "RequestDbKey (3294/2)"],
        "note": ("自写加载器 + 管道直连，不依赖任何外部服务。"
                 "仍需 QQ 本身已登录。"),
    }


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        pass

    print(json.dumps(describe(), ensure_ascii=False, indent=2))

    db = r"%USERPROFILE%\\Documents\Tencent Files\<QQ>\nt_qq\nt_db\nt_msg.db"
    c = QQClient(verbose=True)
    r = c.attach()
    print(json.dumps(r, ensure_ascii=False, indent=2, default=str))

    if r.get("ok"):
        print(f"\n登录账号: {c.account_uin}")
        k = c.db_key(db)
        print(f"密钥结果: ok={k.get('ok')} db_key={k.get('db_key')!r}")
        print(f"  error_code={k.get('error_code')} status={k.get('status')}")
    c.close()
