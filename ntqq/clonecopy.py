# -*- coding: utf-8 -*-
"""
克隆复制 —— 用 NTFS 块克隆（CoW）秒级复制大库

为什么要它
----------
所有群的消息都在同一个 nt_msg.db（4.6 GB）里，SQLite 无法只取一部分，
所以"读一个群"仍然需要能访问整个文件。

但"复制"不等于"读数据"：
  NTFS 支持 FSCTL_DUPLICATE_EXTENTS_TO_FILE（块克隆 / 写时复制），
  只复制文件元数据、共享物理块，**不产生任何读 IO**，
  对正在运行的 QQ 零影响，4.6 GB 约 1 秒完成。

剥头怎么处理
------------
块克隆的源偏移必须是簇对齐（NTFS 默认 4 KiB）。
1024 字节不是 4 KiB 的倍数，所以不能直接从 1024 开始克隆。

做法：
  1. 块克隆整个文件（含 1024 头）→ 秒级
  2. 再把目标文件从偏移 1024 开始，按 4 KiB 对齐地"前移"
     —— 这一步仍需读写，但只在**同一个稀疏/CoW 文件拷贝**上做

实际上更简单的做法（本模块采用）：
  如果模板要求"剥头"，就直接对**已存在的副本**做块克隆；
  如果源盘不支持块克隆（FAT/exFAT/跨卷），退回限速复制。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import struct
import sys

CTL_CODE = lambda dev, func, method, access: (dev << 16) | (access << 14) | (func << 2) | method

FSCTL_DUPLICATE_EXTENTS_TO_FILE = CTL_CODE(0x0009, 209, 0, 0)   # 0x98380

FILE_SHARE_ALL = 0x7
GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x80

DUPLICATE_EXTENTS_DATA_EX = 0x1

k32 = ctypes.WinDLL("kernel32", use_last_error=True)


class DUPLICATE_EXTENTS_DATA(ctypes.Structure):
    _fields_ = [
        ("FileHandle", wt.HANDLE),
        ("SourceFileOffset", ctypes.c_longlong),
        ("TargetFileOffset", ctypes.c_longlong),
        ("ByteCount", ctypes.c_longlong),
    ]


k32.CreateFileW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID,
                            wt.DWORD, wt.DWORD, wt.HANDLE]
k32.CreateFileW.restype = wt.HANDLE
k32.DeviceIoControl.argtypes = [wt.HANDLE, wt.DWORD, wt.LPVOID, wt.DWORD,
                                wt.LPVOID, wt.DWORD, ctypes.POINTER(wt.DWORD), wt.LPVOID]
k32.DeviceIoControl.restype = wt.BOOL


def _open(path, write=False):
    access = GENERIC_READ | (GENERIC_WRITE if write else 0)
    h = k32.CreateFileW(str(path), access, FILE_SHARE_ALL, None,
                        OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, None)
    if not h or h == ctypes.c_void_p(-1).value:
        raise OSError(ctypes.get_last_error(), f"无法打开 {path}")
    return h


def _close(h):
    try:
        k32.CloseHandle(h)
    except Exception:                                         # noqa: BLE001
        pass


def _cluster_size(path: str) -> int:
    """取文件所在卷的簇大小。"""
    try:
        root = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
        spc = ctypes.c_ulong(0)
        bps = ctypes.c_ulong(0)
        free = ctypes.c_ulong(0)
        total = ctypes.c_ulong(0)
        k32.GetDiskFreeSpaceW(root, ctypes.byref(spc), ctypes.byref(bps),
                              ctypes.byref(free), ctypes.byref(total))
        n = spc.value * bps.value
        return n if n > 0 else 4096
    except Exception:                                         # noqa: BLE001
        return 4096


def block_clone(src: str, dst: str, src_offset: int = 0,
                verbose: bool = False) -> bool:
    """
    用块克隆把 src 的 [src_offset:] 复制到 dst。

    src_offset 必须是簇对齐的；不对齐则补齐到下一个簇边界
    （多出来的头部字节单独 read/write，最多 1 个簇，可以忽略不计）。

    成功返回 True；不支持（非 NTFS / 跨卷 / 目标已存在）返回 False。
    """
    src, dst = str(src), str(dst)
    size = os.path.getsize(src) - src_offset
    if size <= 0:
        return False

    align = _cluster_size(src)
    head_extra = 0
    if src_offset % align:
        head_extra = align - (src_offset % align)

    try:
        if os.path.exists(dst):
            os.remove(dst)
        # 预分配目标大小（块克隆要求目标已分配）
        with open(dst, "wb") as f:
            f.truncate(size)

        hsrc = _open(src)
        hdst = _open(dst, write=True)
        try:
            if head_extra:
                # 把不对齐的头部用普通读写处理
                with open(src, "rb") as fs, open(dst, "r+b") as fd:
                    fs.seek(src_offset)
                    fd.write(fs.read(head_extra))

            data = DUPLICATE_EXTENTS_DATA()
            data.FileHandle = hsrc
            data.SourceFileOffset = src_offset + head_extra
            data.TargetFileOffset = head_extra
            data.ByteCount = size - head_extra

            returned = wt.DWORD(0)
            ok = k32.DeviceIoControl(hdst, FSCTL_DUPLICATE_EXTENTS_TO_FILE,
                                     ctypes.byref(data), ctypes.sizeof(data),
                                     None, 0, ctypes.byref(returned), None)
            if not ok:
                err = ctypes.get_last_error()
                if verbose:
                    print(f"[!] 块克隆失败 (err={err})，退回普通复制")
                return False
            if verbose:
                print(f"[+] 块克隆成功 {size/1024**3:.2f} GB（元数据操作，未读数据）")
            return True
        finally:
            _close(hsrc)
            _close(hdst)
    except Exception as e:                                    # noqa: BLE001
        if verbose:
            print(f"[!] 块克隆异常 {type(e).__name__}: {e}")
        return False
    finally:
        if os.path.exists(dst) and os.path.getsize(dst) != size:
            try:
                os.remove(dst)
            except OSError:
                pass


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        pass

    if len(sys.argv) < 3:
        print("用法: python -m ntqq.clonecopy <源> <目标> [源偏移]")
        sys.exit(1)

    src, dst = sys.argv[1], sys.argv[2]
    off = int(sys.argv[3]) if len(sys.argv) > 3 else 0

    import time
    t0 = time.time()
    ok = block_clone(src, dst, off, verbose=True)
    dt = time.time() - t0
    print(f"结果 {'成功' if ok else '失败'}，{dt:.2f}s")
    if ok:
        print(f"目标大小 {os.path.getsize(dst)/1024**3:.2f} GB")
