# -*- mode: python ; coding: utf-8 -*-
"""拾笺 Linux GUI 打包（GTK/WebKit2，单文件）"""
import glob
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

root = Path(SPECPATH)

data = [
    (str(root / "ntqq/ui"), "ntqq/ui"),
    (str(root / "docs/AI_API.md"), "docs"),
    (str(root / "docs/LINUX.md"), "docs"),
    (str(root / "LICENSE"), "."),
]

# 系统 gi + typelib（Gtk / WebKit2 都是动态加载，PyInstaller 静态分析看不到）
gi_data, gi_bins, gi_hidden = collect_all("gi")
data += gi_data

# collect_all 有时拿不到 _gi 扩展；直接把整个 gi 包当数据带上
try:
    import gi as _gi_mod
    data.append((str(Path(_gi_mod.__file__).parent), "gi"))
except Exception:
    pass
for _t in glob.glob("/usr/lib/x86_64-linux-gnu/girepository-1.0/*.typelib"):
    data.append((_t, "gi_typelibs"))

a = Analysis(
    [str(root / "linux_main.py")],
    pathex=[str(root)],
    datas=data,
    hiddenimports=[
        "webview", "webview.platforms.gtk",
        "gi", "gi._gi", "gi.repository", "gi.repository.Gtk", "gi.repository.WebKit2",
        "psutil", "sqlcipher3", "sqlcipher3.dbapi2",
    ] + gi_hidden,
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
