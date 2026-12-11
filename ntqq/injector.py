# -*- coding: utf-8 -*-
r"""
injector —— 自己写的 DLL 注入器（修复 IAT + 跑 DllMain）

为什么自己写映射
---------------------------------------
实测它会崩（0xC0000409）。静态分析找到了原因：

    IAT 有 101 项，磁盘文件里存的是 **RVA**（0x397F0 这类）
    手工映射后如果不修复 IAT，DLL 调 CreateFileW 就会跳到数据区 → 崩

而常见的手工映射实现没做 IAT 修复
（也可能做了但方式不同，从 addon 的行为看不太像）。

本模块的做法
------------
标准注入 + 手动修复 IAT：

  1. VirtualAllocEx 在目标进程分配 size 内存
  2. 逐节写入节数据到 base+RVA
  3. 应用重定位（.reloc，处理 delta）
  4. **修复 IAT**：遍历导入表，LoadLibrary + GetProcAddress 拿真实地址
  5. 调 entry(base, DLL_PROCESS_ATTACH, 0)
  6. 可选：注册到 PEB->Ldr（让模块列表能查到）

这个 DLL 无 CRT、无 TLS、无 CFG、只导入 KERNEL32，条件很理想：
  · 不需要跑 CRT 初始化
  · 不需要处理 TLS 回调
  · IAT 只需修 kernel32 的 101 个函数

风险
----
· 仍可能崩（如果 DLL 依赖 DllMain 之外的隐式初始化）
· 崩的是 QQ 进程 → 需重新登录
· 所以：先备份密钥和缓存（已有），再试
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import struct
import sys
from pathlib import Path

k32 = ctypes.WinDLL("kernel32", use_last_error=True)

PROCESS_ALL_ACCESS = 0x1F0FFF
MEM_COMMIT = 0x1000
MEM_RESERVE = 0x2000
MEM_RELEASE = 0x8000
PAGE_EXECUTE_READWRITE = 0x40
PAGE_READWRITE = 0x04
PAGE_EXECUTE_READ = 0x20
DLL_PROCESS_ATTACH = 1
DLL_PROCESS_DETACH = 0

k32.OpenProcess.restype = wt.HANDLE
k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
k32.VirtualAllocEx.restype = ctypes.c_void_p
k32.VirtualAllocEx.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_size_t,
                               wt.DWORD, wt.DWORD]
k32.VirtualFreeEx.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_size_t, wt.DWORD]
k32.VirtualProtectEx.restype = wt.BOOL
k32.VirtualProtectEx.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_size_t,
                                 wt.DWORD, ctypes.POINTER(wt.DWORD)]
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
k32.GetModuleHandleW.restype = ctypes.c_void_p
k32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
k32.GetProcAddress.restype = ctypes.c_void_p
k32.GetProcAddress.argtypes = [ctypes.c_void_p, wt.LPCSTR]


# ══════════════════════════════════════════════════════
# PE 解析
# ══════════════════════════════════════════════════════

class PE:
    def __init__(self, path: str):
        self.data = Path(path).read_bytes()
        d = self.data
        e = struct.unpack_from("<I", d, 0x3C)[0]
        assert d[e:e + 4] == b"PE\0\0", "不是 PE"
        coff = e + 4
        self.machine, self.nsec = struct.unpack_from("<HH", d, coff)
        opt_size = struct.unpack_from("<H", d, coff + 16)[0]
        opt = coff + 20
        self.pe32plus = struct.unpack_from("<H", d, opt)[0] == 0x20B
        self.image_base = struct.unpack_from("<Q" if self.pe32plus else "<I", d, opt + 24)[0]
        self.size_of_image = struct.unpack_from("<I", d, opt + 56)[0]
        self.entry_rva = struct.unpack_from("<I", d, opt + 16)[0]
        dd = opt + (112 if self.pe32plus else 96)
        self.dirs = [struct.unpack_from("<II", d, dd + i * 8) for i in range(16)]

        self.sections = []
        so = opt + opt_size
        for i in range(self.nsec):
            b = so + i * 40
            nm = d[b:b + 8].rstrip(b"\0").decode("ascii", "replace")
            vsize, vaddr, rsize, raddr = struct.unpack_from("<IIII", d, b + 8)
            chars = struct.unpack_from("<I", d, b + 36)[0]
            self.sections.append({"name": nm, "vsize": vsize, "vaddr": vaddr,
                                  "rsize": rsize, "raddr": raddr,
                                  "chars": chars})

    def rva2off(self, rva: int) -> int:
        for s in self.sections:
            if s["vaddr"] <= rva < s["vaddr"] + max(s["vsize"], s["rsize"]):
                return s["raddr"] + (rva - s["vaddr"])
        return -1

    def read_str(self, rva: int) -> str:
        o = self.rva2off(rva)
        if o < 0:
            return ""
        end = self.data.index(b"\0", o)
        return self.data[o:end].decode("ascii", "replace")

    def imports(self) -> list[dict]:
        """[(dllname, [(iat_rva, name|ordinal)])]"""
        rva = self.dirs[1][0]
        if not rva:
            return []
        out = []
        o = self.rva2off(rva)
        while True:
            rec = self.data[o:o + 20]
            if len(rec) < 20 or rec == b"\0" * 20:
                break
            oft, _ts, _fc, name_rva, ft = struct.unpack("<IIIII", rec)
            dll = self.read_str(name_rva)
            thunk_rva = oft or ft
            items = []
            to = self.rva2off(thunk_rva)
            i = 0
            step = 8 if self.pe32plus else 4
            fmt = "<Q" if self.pe32plus else "<I"
            while True:
                v = struct.unpack_from(fmt, self.data, to + i * step)[0]
                if v == 0:
                    break
                if v & (1 << (63 if self.pe32plus else 31)):
                    items.append((ft + i * step, ("ord", v & 0xFFFF)))
                else:
                    items.append((ft + i * step,
                                  ("name", self.read_str((v & 0x7FFFFFFF) + 2))))
                i += 1
            out.append({"dll": dll, "items": items})
            o += 20
        return out

    def relocs(self) -> list[tuple[int, int]]:
        """[(rva, type)] type: 10=DIR64, 3=HIGHLOW"""
        rva, size = self.dirs[5]
        if not rva:
            return []
        o = self.rva2off(rva)
        end = o + size
        out = []
        while o < end:
            page = struct.unpack_from("<II", self.data, o)[0]
            block_size = struct.unpack_from("<I", self.data, o + 4)[0]
            if block_size == 0:
                break
            n = (block_size - 8) // 2
            for i in range(n):
                e = struct.unpack_from("<H", self.data, o + 8 + i * 2)[0]
                typ = e >> 12
                off = e & 0xFFF
                if typ in (3, 10):
                    out.append((page + off, typ))
            o += block_size
        return out


# ══════════════════════════════════════════════════════
# 注入
# ══════════════════════════════════════════════════════

def inject(dll_path: str, pid: int, call_entry: bool = True,
           timeout_ms: int = 15000) -> dict:
    """
    完整手工映射注入。

    返回 {'ok', 'base', 'entry', 'iat_fixed', 'relocs', 'entry_rc'}
    """
    pe = PE(dll_path)
    rep = {"ok": False, "dll": dll_path, "pid": pid,
           "image_base": hex(pe.image_base),
           "size_of_image": pe.size_of_image,
           "entry_rva": hex(pe.entry_rva)}

    h = k32.OpenProcess(PROCESS_ALL_ACCESS, False, pid)
    if not h:
        rep["error"] = f"OpenProcess err={ctypes.get_last_error()}"
        return rep

    base = None
    try:
        # 1. 分配映像
        base = k32.VirtualAllocEx(h, None, pe.size_of_image,
                                  MEM_COMMIT | MEM_RESERVE,
                                  PAGE_EXECUTE_READWRITE)
        if not base:
            rep["error"] = f"VirtualAllocEx err={ctypes.get_last_error()}"
            return rep
        base = int(base)
        rep["base"] = hex(base)

        # 2. 写 PE 头 + 各节
        hdr_size = pe.sections[0]["raddr"] if pe.sections else 0x400
        _write(h, base, pe.data[:hdr_size])

        for s in pe.sections:
            if not s["rsize"]:
                continue
            chunk = pe.data[s["raddr"]:s["raddr"] + s["rsize"]]
            if not _write(h, base + s["vaddr"], chunk):
                rep["error"] = f"写节 {s['name']} 失败"
                return rep

        # 3. 重定位
        delta = base - pe.image_base
        relocs = pe.relocs()
        fixed = 0
        if delta:
            for rva, typ in relocs:
                old = _read(h, base + rva, 8 if typ == 10 else 4)
                if not old:
                    continue
                if typ == 10:
                    v = struct.unpack("<Q", old)[0] + delta
                    if _write(h, base + rva, struct.pack("<Q", v & 0xFFFFFFFFFFFFFFFF)):
                        fixed += 1
                else:
                    v = struct.unpack("<I", old)[0] + delta
                    if _write(h, base + rva, struct.pack("<I", v & 0xFFFFFFFF)):
                        fixed += 1
        rep["relocs"] = {"total": len(relocs), "fixed": fixed, "delta": hex(delta)}

        # 4. ★ 修复 IAT
        imports = pe.imports()
        iat_ok = 0
        iat_fail = []
        iat_detail = []
        for imp in imports:
            dllname = imp["dll"]
            hm = k32.GetModuleHandleW(dllname)
            if not hm:
                iat_fail.append({"dll": dllname, "why": "模块未加载"})
                continue
            for ft_rva, (kind, val) in imp["items"]:
                if kind == "name":
                    addr = k32.GetProcAddress(hm, val.encode())
                    label = val
                else:
                    addr = k32.GetProcAddress(hm, ctypes.cast(val, wt.LPCSTR))
                    label = f"#{val}"
                if not addr:
                    iat_fail.append({"dll": dllname, "item": label})
                    continue
                if _write(h, base + ft_rva,
                          struct.pack("<Q" if pe.pe32plus else "<I",
                                      int(addr) if pe.pe32plus else int(addr) & 0xFFFFFFFF)):
                    iat_ok += 1
                    if len(iat_detail) < 6:
                        iat_detail.append(f"{label}=0x{int(addr):X}")
        rep["iat_fixed"] = iat_ok
        rep["iat_failed"] = iat_fail[:10]
        rep["iat_sample"] = iat_detail

        if iat_fail:
            rep["error"] = f"{len(iat_fail)} 个导入未能解析"
            return rep

        # 5. 调入口点
        entry = base + pe.entry_rva
        rep["entry"] = hex(entry)
        if call_entry:
            r = _call(h, entry, (base, DLL_PROCESS_ATTACH, 0), timeout_ms)
            rep["entry_rc"] = r
            rep["ok"] = bool(r.get("ok"))
        else:
            rep["ok"] = True
        return rep
    finally:
        k32.CloseHandle(h)


def _write(h, addr: int, data: bytes) -> bool:
    n = ctypes.c_size_t(0)
    ok = k32.WriteProcessMemory(h, ctypes.c_void_p(addr), data, len(data),
                                ctypes.byref(n))
    return bool(ok) and n.value == len(data)


def _read(h, addr: int, size: int) -> bytes:
    buf = ctypes.create_string_buffer(size)
    n = ctypes.c_size_t(0)
    if not k32.ReadProcessMemory(h, ctypes.c_void_p(addr), buf, size, ctypes.byref(n)):
        return b""
    return buf.raw[:n.value]


def _call(h, func: int, args: tuple, timeout_ms: int) -> dict:
    """在目标进程调 func(args)，x64 约定 RCX/RDX/R8/R9。"""
    sc = bytearray()
    regs = [b"\x48\xB9", b"\x48\xBA", b"\x49\xB8", b"\x49\xB9"]
    for i, v in enumerate(args[:4]):
        sc += regs[i]
        sc += int(v).to_bytes(8, "little", signed=False)
    sc += b"\x48\x83\xEC\x28"              # sub rsp, 0x28
    sc += b"\x48\xB8"                      # mov rax, func
    sc += int(func).to_bytes(8, "little", signed=False)
    sc += b"\xFF\xD0"                      # call rax
    sc += b"\x48\x83\xC4\x28"              # add rsp, 0x28
    sc += b"\xC3"                          # ret

    addr = k32.VirtualAllocEx(h, None, 0x200, MEM_COMMIT | MEM_RESERVE,
                              PAGE_EXECUTE_READWRITE)
    if not addr:
        return {"ok": False, "error": "shellcode 分配失败"}
    addr = int(addr)
    try:
        if not _write(h, addr, bytes(sc)):
            return {"ok": False, "error": "shellcode 写入失败"}
        tid = wt.DWORD(0)
        th = k32.CreateRemoteThread(h, None, 0, ctypes.c_void_p(addr), None, 0,
                                    ctypes.byref(tid))
        if not th:
            return {"ok": False, "error": f"CreateRemoteThread err={ctypes.get_last_error()}"}
        try:
            wait = k32.WaitForSingleObject(th, timeout_ms)
            code = wt.DWORD(0)
            k32.GetExitCodeThread(th, ctypes.byref(code))
            return {"ok": wait == 0, "rc": code.value,
                    "rc_hex": hex(code.value), "timed_out": wait != 0}
        finally:
            k32.CloseHandle(th)
    finally:
        k32.VirtualFreeEx(h, ctypes.c_void_p(addr), 0, MEM_RELEASE)


if __name__ == "__main__":
    import json
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        pass

    if len(sys.argv) < 3:
        print("用法: python -m ntqq.injector <dll> <pid> [--noentry]")
        sys.exit(1)
    dll, pid = sys.argv[1], int(sys.argv[2])
    ce = "--noentry" not in sys.argv
    r = inject(dll, pid, call_entry=ce)
    print(json.dumps(r, ensure_ascii=False, indent=2))
