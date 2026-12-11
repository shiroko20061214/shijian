# -*- coding: utf-8 -*-
r"""
remotecall —— 在目标进程里调用一个函数指针（跑 DLL 入口点）

用途
----
手工映射只映射 PE 段，不执行 DllMain。
结果：DLL 映像在内存里（管道对象存在），但没有线程 accept → 连接 EBUSY。

这里自己 CreateRemoteThread 调 entry(base, DLL_PROCESS_ATTACH, 0)，
让 DLL 的初始化代码跑起来，监听线程就会启动。

风险
----
· CRT 可能没初始化 → DllMain 里用到 CRT 的东西会崩
· 崩的是 QQ 进程
· 所以必须：① 先保存上下文 ② 能兜底 ③ 只在验证过的情况下用

实现
----
在目标进程分配两段内存：
  1. 参数块（放 base、reason）
  2. shellcode（x64，调 entry）

x64 calling convention: 前 4 个参数用 RCX/RDX/R8/R9
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import sys
import time

k32 = ctypes.WinDLL("kernel32", use_last_error=True)

PROCESS_ALL_ACCESS = 0x1F0FFF
MEM_COMMIT = 0x1000
MEM_RESERVE = 0x2000
MEM_RELEASE = 0x8000
PAGE_EXECUTE_READWRITE = 0x40
PAGE_READWRITE = 0x04
INFINITE = 0xFFFFFFFF

DLL_PROCESS_ATTACH = 1

k32.OpenProcess.restype = wt.HANDLE
k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
k32.VirtualAllocEx.restype = ctypes.c_void_p
k32.VirtualAllocEx.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_size_t,
                               wt.DWORD, wt.DWORD]
k32.VirtualFreeEx.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wt.DWORD]
k32.WriteProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_char_p,
                                   ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
k32.WriteProcessMemory.restype = wt.BOOL
k32.ReadProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_char_p,
                                  ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
k32.ReadProcessMemory.restype = wt.BOOL
k32.CreateRemoteThread.restype = wt.HANDLE
k32.CreateRemoteThread.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_size_t,
                                   ctypes.c_void_p, ctypes.c_void_p, wt.DWORD,
                                   ctypes.c_void_p]
k32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
k32.GetExitCodeThread.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
k32.CloseHandle.argtypes = [ctypes.c_void_p]


def _open(pid: int):
    h = k32.OpenProcess(PROCESS_ALL_ACCESS, False, pid)
    if not h:
        raise OSError(ctypes.get_last_error(), f"OpenProcess({pid}) 失败")
    return h


def _write(h, addr: int, data: bytes) -> bool:
    n = ctypes.c_size_t(0)
    ok = k32.WriteProcessMemory(h, ctypes.c_void_p(addr), data, len(data),
                                ctypes.byref(n))
    return bool(ok) and n.value == len(data)


def _read(h, addr: int, size: int) -> bytes:
    buf = ctypes.create_string_buffer(size)
    n = ctypes.c_size_t(0)
    if not k32.ReadProcessMemory(h, ctypes.c_void_p(addr), buf, size,
                                 ctypes.byref(n)):
        return b""
    return buf.raw[:n.value]


def call_address(pid: int, func_addr: int,
                 args: tuple[int, ...] = (), timeout_ms: int = 10000) -> dict:
    """
    在目标进程调用 func_addr(args...)。

    x64 调用约定：RCX, RDX, R8, R9 依次传前 4 个参数。

    返回 {'ok', 'exit_code', 'shellcode_ret'}。
    """
    if len(args) > 4:
        raise ValueError("最多支持 4 个参数")

    h = _open(pid)
    try:
        # ── 1. 写参数到目标进程
        # call 的目标要放在内存里，shellcode 用 mov r11, imm64 更简单
        # 这里直接在 shellcode 里硬编码地址（避免多一次读）
        sc = bytearray()

        # 参数：mov rcx/rdx/r8/r9, imm64
        regs = [b"\x48\xB9", b"\x48\xBA", b"\x49\xB8", b"\x49\xB9"]
        for i, v in enumerate(args):
            sc += regs[i]
            sc += int(v).to_bytes(8, "little", signed=False)

        # 预留 32 字节 shadow space（x64 要求）
        sc += b"\x48\x83\xEC\x28"          # sub rsp, 0x28

        # mov rax, func_addr ; call rax
        sc += b"\x48\xB8"
        sc += int(func_addr).to_bytes(8, "little", signed=False)
        sc += b"\xFF\xD0"                  # call rax

        # add rsp, 0x28 ; ret
        sc += b"\x48\x83\xC4\x28"
        sc += b"\xC3"

        size = max(len(sc), 0x100)
        addr = k32.VirtualAllocEx(h, None, size, MEM_COMMIT | MEM_RESERVE,
                                  PAGE_EXECUTE_READWRITE)
        if not addr:
            return {"ok": False, "error": "VirtualAllocEx 失败",
                    "errno": ctypes.get_last_error()}

        try:
            if not _write(h, addr, bytes(sc)):
                return {"ok": False, "error": "WriteProcessMemory 失败"}

            tid = wt.DWORD(0)
            th = k32.CreateRemoteThread(h, None, 0, ctypes.c_void_p(addr),
                                        None, 0, ctypes.byref(tid))
            if not th:
                return {"ok": False, "error": "CreateRemoteThread 失败",
                        "errno": ctypes.get_last_error()}
            try:
                wait = k32.WaitForSingleObject(th, timeout_ms)
                code = wt.DWORD(0)
                k32.GetExitCodeThread(th, ctypes.byref(code))
                # 返回值在 RAX，线程退出码就是它（低 32 位）
                return {"ok": wait == 0, "exit_code": code.value,
                        "timed_out": wait != 0}
            finally:
                k32.CloseHandle(th)
        finally:
            k32.VirtualFreeEx(h, ctypes.c_void_p(addr), 0, MEM_RELEASE)
    finally:
        k32.CloseHandle(h)


def call_entry(pid: int, entry: int, base: int, timeout_ms: int = 10000) -> dict:
    """
    调 DLL 入口点：DllMain(hinst=base, reason=DLL_PROCESS_ATTACH, reserved=0)。

    ⚠️ 可能崩掉目标进程。调用前务必确认 QQ 的消息已保存。
    """
    return call_address(pid, entry, (base, DLL_PROCESS_ATTACH, 0), timeout_ms)


def pipe_state(pid: int, suffix: str = "control") -> dict:
    """检查管道能否连接（用 WaitNamedPipe 非阻塞探测）。"""
    name = rf"\\.\pipe\mojo.{pid}.{suffix}"
    k32.WaitNamedPipeW.argtypes = [wt.LPCWSTR, wt.DWORD]
    k32.WaitNamedPipeW.restype = wt.BOOL
    ok = k32.WaitNamedPipeW(name, 0)
    if ok:
        return {"exists": True, "accepting": True, "err": 0}
    err = ctypes.get_last_error()
    # 231 = PIPE_BUSY  → 存在但满员/不 accept
    # 2   = FILE_NOT_FOUND → 不存在
    return {"exists": err == 231, "accepting": False, "err": err}


if __name__ == "__main__":
    import json
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        pass

    if len(sys.argv) < 4:
        print("用法: python -m ntqq.remotecall <pid> <entry_hex> <base_hex>")
        print("例:   python -m ntqq.remotecall 29264 0x1E8xxxx 0x1E8yyyy")
        sys.exit(1)

    pid = int(sys.argv[1])
    entry = int(sys.argv[2], 16)
    base = int(sys.argv[3], 16)

    print(f"调入口点 pid={pid} entry=0x{entry:X} base=0x{base:X}")
    r = call_entry(pid, entry, base)
    print("结果:", json.dumps(r, ensure_ascii=False))

    time.sleep(2)
    print("管道状态:", json.dumps(pipe_state(pid), ensure_ascii=False))
