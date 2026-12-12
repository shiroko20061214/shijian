# -*- mode: python ; coding: utf-8 -*-
"""拾笺 Linux 版打包（单文件、控制台、只带 HTTP API）"""
from pathlib import Path

root = Path(SPECPATH)

data = [
    (str(root / "docs/AI_API.md"), "docs"),
    (str(root / "docs/LINUX.md"), "docs"),
    (str(root / "LICENSE"), "."),
]

a = Analysis(
    [str(root / "linux_main.py")],
    pathex=[str(root)],
    datas=data,
    hiddenimports=["psutil", "sqlcipher3", "sqlcipher3.dbapi2"],
    excludes=["webview", "clr", "pythonnet", "tkinter", "PyQt5", "PySide6"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="shijian-linux",
    console=True,
    upx=False,
    strip=False,
)
