# -*- coding: utf-8 -*-
r"""
nativebundle —— 随程序分发的 native 模块定位

打包内容（约 540 KB，随 exe 一起走）
-----------------------------------
    shijian-core.dll      243 KB   进程内模块：建立管道、转发协议
    shijian-helper.node   300 KB   辅助模块：枚举 QQ 主进程 / 载入句柄

搜索顺序
--------
1. 随程序打包的 `native/`（_MEIPASS 或源码目录）
2. 环境变量 `SHIJIAN_NATIVE`（开发时指向自定义目录）

单文件分发是硬要求：别人机器上不需要任何外部安装。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

NODE_NAME = "shijian-helper.node"
DLL_NAME = "shijian-core.dll"

ENV_ROOTS = ("SHIJIAN_NATIVE",)


def _bundle_dirs() -> list[Path]:
    """随程序打包的 native 目录候选。"""
    out = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        out.append(Path(meipass) / "native")
    out.append(ROOT / "native")
    out.append(HERE / "native")
    return out


def _external_roots() -> list[Path]:
    """环境变量指定的目录（只用于开发调试）。"""
    out = []
    for env in ENV_ROOTS:
        v = os.environ.get(env)
        if v:
            out.append(Path(v))
    return out


def find() -> Optional[dict]:
    """找 native 文件。返回 {'node','dll','dir','source'}；找不到返回 None。"""
    for d in _bundle_dirs():
        node = d / NODE_NAME
        dll = d / DLL_NAME
        if node.is_file() and dll.is_file():
            return {"node": str(node), "dll": str(dll),
                    "dir": str(d), "source": "bundle"}

    for root in _external_roots():
        for sub in (root / "native", root):
            node = sub / NODE_NAME
            dll = sub / DLL_NAME
            if node.is_file() and dll.is_file():
                return {"node": str(node), "dll": str(dll),
                        "dir": str(sub), "source": "external"}

    return None


def status() -> dict:
    f = find()
    return {
        "found": bool(f),
        "source": (f or {}).get("source", ""),
        "dir": (f or {}).get("dir", ""),
        "searched": [str(p) for p in (_bundle_dirs() + _external_roots())],
    }


def ensure(target_dir: Optional[Path] = None) -> Optional[dict]:
    """确保 native 文件可用，返回路径。"""
    f = find()
    if not f:
        return None
    if f["source"] != "external" or target_dir is None:
        return f
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        import shutil
        for name in (NODE_NAME, DLL_NAME):
            src = Path(f["dir"]) / name
            dst = target_dir / name
            if src.is_file() and (not dst.is_file()
                                  or dst.stat().st_size != src.stat().st_size):
                shutil.copy2(src, dst)
        return find()
    except OSError:
        return f


if __name__ == "__main__":
    import sys as _sys
    try:
        _sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        pass

    st = status()
    print(f"找到: {st['found']}  来源: {st['source'] or '-'}")
    if st["found"]:
        f = find()
        for k in ("node", "dll"):
            p = Path(f[k])
            print(f"  {k}: {p}  ({p.stat().st_size / 1024:.0f} KB)")
    print("\n搜索过的目录:")
    for d in st["searched"]:
        print(f"  {d}  {'✓' if Path(d).is_dir() else '✗'}")
