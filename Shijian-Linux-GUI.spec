# -*- mode: python ; coding: utf-8 -*-
"""拾笺 Linux GUI 打包（GTK/WebKit2，单文件）"""
from pathlib import Path

root = Path(SPECPATH)

data = [
    (str(root / "ntqq/ui"), "ntqq/ui"),
    (str(root / "docs/AI_API.md"), "docs"),
    (str(root / "docs/LINUX.md"), "docs"),
    (str(root / "LICENSE"), "."),
]

a = Analysis(
    [str(root / "linux_main.py")],
    pathex=[str(root)],
    datas=data,
    hiddenimports=[
        "webview", "webview.platforms.gtk",
        "gi", "gi.repository.Gtk", "gi.repository.WebKit2",
        "psutil", "sqlcipher3", "sqlcipher3.dbapi2",
    ],
    excludes=["tkinter", "PyQt5", "PyQt6", "PySide6", "PySide2",
              "pythonnet", "clr", "numpy", "matplotlib"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="shijian-linux-gui",
    console=True,
    upx=False,
    strip=False,
)
