# -*- coding: utf-8 -*-
r"""
pipeclient —— 纯 Python 的命名管道客户端（零外部依赖）

为什么重要
----------
之前用 Node 的 net.createConnection 连管道，因为 Python 的
CreateFileW 一直报 err=231。真正原因是两个 bug：

  ① 句柄判断错误：ctypes 里 INVALID_HANDLE_VALUE 是
     0xFFFFFFFFFFFFFFFF，用 `h != -1` 永远判成功
  ② 没用 FILE_FLAG_OVERLAPPED：服务端是
     overlapped 模式，客户端也必须用

改用 `CreateFileW(..., FILE_FLAG_OVERLAPPED)` + `OVERLAPPED` 读写后，
Python 能直接连上，**不需要 node.exe（81 MB）**。

这意味着 Shijian.exe 可以真正做到单文件分发，不依赖：
  · node.exe
    · 它的 WebUI 登录

只依赖随包的 2 个 native 模块（约 540 KB）。

帧协议（实测确认）
------------------
40 字节头 + cmd + msg + body
  0:4   magic    u32 = 827344977
  4:6   version  u16 = 1
  6:8   op       u16
  8:12  requestId u32
  12:16 status   i32
  16:20 flags    u32
  20:24 cmdLen   u32 (≤4096)
  24:28 msgLen   u32 (≤65536)
  28:32 bodyLen  u32 (≤16MiB)
  32:40 value0   u64

op: 1=hello(服务端推) 2=请求 3=ACK 4=回复 7=登录
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import struct
import threading
import time
from typing import Optional

PIPE_MAGIC = 827344977

OP_HELLO = 1
OP_REQUEST = 2
OP_ACK = 3
OP_REPLY = 4
OP_LOGIN = 7

FLAG_WANT_REPLY = 1
FLAG_LOGGED_IN = 4

MAX_CMD = 4096
MAX_MSG = 65536
MAX_BODY = 16 * 1024 * 1024

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
FILE_FLAG_OVERLAPPED = 0x40000000
INVALID_HANDLE = 0xFFFFFFFFFFFFFFFF
ERROR_IO_PENDING = 997
ERROR_PIPE_BUSY = 231
ERROR_FILE_NOT_FOUND = 2
ERROR_ACCESS_DENIED = 5

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateFileW.restype = ctypes.c_void_p
k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p,
                            wt.DWORD, wt.DWORD, ctypes.c_void_p]
k32.CloseHandle.argtypes = [ctypes.c_void_p]
k32.CloseHandle.restype = wt.BOOL
k32.ReadFile.argtypes = [ctypes.c_void_p, ctypes.c_char_p, wt.DWORD,
                         ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
k32.ReadFile.restype = wt.BOOL
k32.WriteFile.argtypes = [ctypes.c_void_p, ctypes.c_char_p, wt.DWORD,
                          ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
k32.WriteFile.restype = wt.BOOL
k32.GetOverlappedResult.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                    ctypes.POINTER(wt.DWORD), wt.BOOL]
k32.GetOverlappedResult.restype = wt.BOOL
k32.CreateEventW.restype = wt.HANDLE
k32.CreateEventW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR]
k32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
k32.WaitForSingleObject.restype = wt.DWORD
k32.WaitNamedPipeW.argtypes = [wt.LPCWSTR, wt.DWORD]
k32.WaitNamedPipeW.restype = wt.BOOL
k32.CancelIoEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
k32.CancelIoEx.restype = wt.BOOL


class OVERLAPPED(ctypes.Structure):
    _fields_ = [("Internal", ctypes.c_void_p),
                ("InternalHigh", ctypes.c_void_p),
                ("Offset", wt.DWORD),
                ("OffsetHigh", wt.DWORD),
                ("hEvent", wt.HANDLE)]


# ══════════════════════════════════════════════════════
# 帧编解码
# ══════════════════════════════════════════════════════

def encode_frame(op: int = OP_REQUEST, request_id: int = 0, status: int = 0,
                 flags: int = 0, value0: int = 0, cmd: str = "",
                 msg: str = "", body: bytes = b"") -> bytes:
    cmd_b = cmd.encode("utf-8")
    msg_b = msg.encode("utf-8")
    if len(cmd_b) > MAX_CMD:
        raise ValueError(f"cmd 超过 {MAX_CMD} 字节")
    if len(msg_b) > MAX_MSG:
        raise ValueError(f"msg 超过 {MAX_MSG} 字节")
    if len(body) > MAX_BODY:
        raise ValueError(f"body 超过 {MAX_BODY} 字节")
    hdr = struct.pack("<IHHIIIIIIQ", PIPE_MAGIC, 1, op,
                      request_id & 0xFFFFFFFF, status, flags,
                      len(cmd_b), len(msg_b), len(body), value0)
    assert len(hdr) == 40, f"头长度 {len(hdr)}"
    return hdr + cmd_b + msg_b + body


def decode_header(blob: bytes) -> Optional[dict]:
    if len(blob) < 40:
        return None
    magic = struct.unpack_from("<I", blob, 0)[0]
    if magic != PIPE_MAGIC:
        return None
    d = {
        "magic": magic,
        "version": struct.unpack_from("<H", blob, 4)[0],
        "op": struct.unpack_from("<H", blob, 6)[0],
        "request_id": struct.unpack_from("<I", blob, 8)[0],
        "status": struct.unpack_from("<i", blob, 12)[0],
        "flags": struct.unpack_from("<I", blob, 16)[0],
        "cmd_len": struct.unpack_from("<I", blob, 20)[0],
        "msg_len": struct.unpack_from("<I", blob, 24)[0],
        "body_len": struct.unpack_from("<I", blob, 28)[0],
        "value0": struct.unpack_from("<Q", blob, 32)[0],
    }
    d["total"] = 40 + d["cmd_len"] + d["msg_len"] + d["body_len"]
    return d


# ══════════════════════════════════════════════════════
# 管道连接
# ══════════════════════════════════════════════════════

class PipeError(OSError):
    pass


def pipe_name(pid: int, suffix: str = "control") -> str:
    return rf"\\.\pipe\mojo.{pid}.{suffix}"


def open_pipe(pid: int, suffix: str = "control",
              wait_ms: int = 3000) -> int:
    """
    打开管道，返回句柄。失败抛 PipeError（带可读原因）。

    必须先 WaitNamedPipe + OVERLAPPED，且显式比对 INVALID_HANDLE_VALUE。
    """
    name = pipe_name(pid, suffix)
    deadline = time.time() + wait_ms / 1000

    while True:
        p = k32.CreateFileW(name, GENERIC_READ | GENERIC_WRITE, 0, None,
                            OPEN_EXISTING, FILE_FLAG_OVERLAPPED, None)
        h = int(p) if p else 0
        if h not in (0, INVALID_HANDLE):
            return h

        err = ctypes.get_last_error()
        if err == ERROR_FILE_NOT_FOUND:
            raise PipeError(f"管道不存在（DLL 未注入或已卸载）: {name}")
        if err == ERROR_ACCESS_DENIED:
            raise PipeError(f"拒绝访问（需管理员权限）: {name}")
        if err != ERROR_PIPE_BUSY:
            raise PipeError(f"打开管道失败 err={err}: {name}")

        if time.time() > deadline:
            raise PipeError(
                f"管道忙 {wait_ms}ms（有别的客户端占着，"
                f"或需要重新载入）: {name}")
        k32.WaitNamedPipeW(name, 300)


class PipeConnection:
    """一条管道连接。只支持一次连接（断开后要重新载入模块）。"""

    def __init__(self, pid: int, suffix: str = "control",
                 wait_ms: int = 3000):
        self.pid = pid
        self.suffix = suffix
        self.handle = open_pipe(pid, suffix, wait_ms)
        self.hello: Optional[dict] = None
        self.login: Optional[dict] = None
        self._next_id = 1
        self._pending: dict[int, dict] = {}
        self._lock = threading.Lock()
        self._buffer = b""
        self._closed = False
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    # ── 底层 I/O ────────────────────────────────
    def _write(self, data: bytes, timeout_ms: int = 5000) -> int:
        ev = k32.CreateEventW(None, True, False, None)
        ov = OVERLAPPED()
        ov.hEvent = ev
        n = wt.DWORD(0)
        try:
            ok = k32.WriteFile(ctypes.c_void_p(self.handle), data, len(data),
                               ctypes.byref(n), ctypes.byref(ov))
            if not ok:
                err = ctypes.get_last_error()
                if err != ERROR_IO_PENDING:
                    raise PipeError(f"写失败 err={err}")
                if k32.WaitForSingleObject(ev, timeout_ms) != 0:
                    k32.CancelIoEx(ctypes.c_void_p(self.handle), ctypes.byref(ov))
                    raise PipeError("写超时")
                if not k32.GetOverlappedResult(ctypes.c_void_p(self.handle),
                                               ctypes.byref(ov), ctypes.byref(n),
                                               False):
                    raise PipeError(f"写完成失败 err={ctypes.get_last_error()}")
            return n.value
        finally:
            k32.CloseHandle(ev)

    def _read_once(self, size: int = 65536,
                   timeout_ms: int = 500) -> bytes:
        ev = k32.CreateEventW(None, True, False, None)
        ov = OVERLAPPED()
        ov.hEvent = ev
        buf = ctypes.create_string_buffer(size)
        n = wt.DWORD(0)
        try:
            ok = k32.ReadFile(ctypes.c_void_p(self.handle), buf, size,
                              ctypes.byref(n), ctypes.byref(ov))
            if not ok:
                err = ctypes.get_last_error()
                if err != ERROR_IO_PENDING:
                    return b""
                r = k32.WaitForSingleObject(ev, timeout_ms)
                if r != 0:
                    k32.CancelIoEx(ctypes.c_void_p(self.handle), ctypes.byref(ov))
                    return b""
                if not k32.GetOverlappedResult(ctypes.c_void_p(self.handle),
                                               ctypes.byref(ov), ctypes.byref(n),
                                               False):
                    return b""
            return buf.raw[:n.value]
        finally:
            k32.CloseHandle(ev)

    def _read_loop(self):
        """后台读线程：拆帧、分发。"""
        while not self._closed:
            try:
                chunk = self._read_once(65536, 300)
            except Exception:                                 # noqa: BLE001
                break
            if not chunk:
                if self._closed:
                    break
                continue
            self._buffer += chunk
            while True:
                if len(self._buffer) < 40:
                    break
                d = decode_header(self._buffer)
                if not d:
                    # 帧头损坏，丢弃
                    self._buffer = b""
                    break
                if len(self._buffer) < d["total"]:
                    break
                raw = self._buffer[:d["total"]]
                self._buffer = self._buffer[d["total"]:]
                o = 40
                cmd = raw[o:o + d["cmd_len"]].decode("utf-8", "replace")
                o += d["cmd_len"]
                msg = raw[o:o + d["msg_len"]].decode("utf-8", "replace")
                o += d["msg_len"]
                body = raw[o:o + d["body_len"]]
                self._dispatch({**d, "cmd": cmd, "msg": msg, "body": body})

    def _dispatch(self, f: dict):
        op = f["op"]
        if op == OP_HELLO:
            self.hello = {"pid": str(f["value0"]), "pipe": f["msg"],
                          "flags": f["flags"]}
        elif op == OP_LOGIN:
            self.login = {"uin": str(f["value0"]), "msg": f["msg"],
                          "logged_in": bool(f["flags"] & FLAG_LOGGED_IN),
                          "flags": f["flags"]}
        elif op == OP_REPLY:
            with self._lock:
                p = self._pending.pop(f["request_id"], None)
            if p:
                p["result"] = {
                    "status": f["status"], "flags": f["flags"],
                    "value0": str(f["value0"]), "cmd": f["cmd"],
                    "msg": f["msg"], "body": f["body"],
                }
                p["event"].set()

    # ── 握手 ────────────────────────────────────
    def wait_hello(self, timeout_ms: int = 4000) -> dict:
        """等服务端推 hello + 登录通知。"""
        deadline = time.time() + timeout_ms / 1000
        while time.time() < deadline:
            if self.hello and self.login:
                break
            time.sleep(0.05)
        return {"hello": self.hello, "login": self.login}

    # ── 请求 ────────────────────────────────────
    def call(self, service_cmd: str, body: bytes = b"",
             uin: Optional[str] = None, timeout: float = 30) -> dict:
        """
        发一个请求，等回复。

        返回 {'ok', 'status', 'error_code', 'reply', 'body', 'error'}
        """
        if self._closed:
            return {"ok": False, "error": "连接已关闭"}

        with self._lock:
            rid = self._next_id
            self._next_id += 1
            slot = {"event": threading.Event(), "result": None}
            self._pending[rid] = slot

        login_uin = (self.login or {}).get("uin") or "0"
        frame = encode_frame(
            op=OP_REQUEST, request_id=rid, flags=FLAG_WANT_REPLY,
            value0=int(uin or login_uin or 0),
            cmd=service_cmd, body=body)

        try:
            self._write(frame)
        except Exception as exc:                              # noqa: BLE001
            with self._lock:
                self._pending.pop(rid, None)
            return {"ok": False, "error": str(exc)}

        if not slot["event"].wait(timeout):
            with self._lock:
                self._pending.pop(rid, None)
            return {"ok": False, "error": f"等回复超时 {timeout}s"}

        res = slot["result"] or {}
        return {
            "ok": True,
            "request_id": rid,
            "status": res.get("status"),
            "reply": res.get("body", b""),
            "body": res.get("body", b""),
            "cmd": res.get("cmd", ""),
            "msg": res.get("msg", ""),
        }

    def close(self):
        self._closed = True
        try:
            k32.CloseHandle(ctypes.c_void_p(self.handle))
        except Exception:                                     # noqa: BLE001
            pass


def probe(pid: int, suffix: str = "control") -> dict:
    """探测管道可用性（不建立长连接）。"""
    name = pipe_name(pid, suffix)
    p = k32.CreateFileW(name, GENERIC_READ | GENERIC_WRITE, 0, None,
                        OPEN_EXISTING, 0, None)
    h = int(p) if p else 0
    if h in (0, INVALID_HANDLE):
        err = ctypes.get_last_error()
        hint = {ERROR_FILE_NOT_FOUND: "不存在（未载入）",
                ERROR_PIPE_BUSY: "忙（被占用或需重新载入）",
                ERROR_ACCESS_DENIED: "拒绝访问"}.get(err, "未知")
        return {"ok": False, "err": err, "hint": hint, "name": name}
    k32.CloseHandle(ctypes.c_void_p(h))
    return {"ok": True, "err": 0, "hint": "可用", "name": name}


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        pass

    pid = int(sys.argv[1]) if len(sys.argv) > 1 else 22000
    print(f"探测 {pipe_name(pid)}: {probe(pid)}")
    if len(sys.argv) > 2 and sys.argv[2] == "--connect":
        c = PipeConnection(pid)
        try:
            print(f"握手: {c.wait_hello()}")
        finally:
            c.close()
