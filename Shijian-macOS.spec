# -*- mode: python ; coding: utf-8 -*-
from importlib import metadata
from pathlib import Path
import sys

root = Path(SPECPATH)
data = [
    (str(root / "ntqq/ui"), "ntqq/ui"),
    (str(root / "ntqq/ui_plus"), "ntqq/ui_plus"),
    (str(root / "docs/oidb_commands.json"), "docs"),
    (str(root / "docs/AI_API.md"), "docs"),
    (str(root / "docs/MACOS.md"), "docs"),
    (str(root / "LICENSE"), "."),
]

for package in (
    "pywebview", "sqlcipher3-wheels", "psutil", "pycryptodome",
    "zstandard", "proxy-tools", "typing-extensions", "bottle", "pyinstaller",
):
    try:
        dist = metadata.distribution(package)
    except metadata.PackageNotFoundError:
        continue
    for item in dist.files or []:
        if item.name.lower().startswith(("license", "copying", "notice")) and ".dist-info" in str(item):
            data.append((str(dist.locate_file(item)), "notices/" + package))

icon_path = root / "build-macos" / "Shijian.icns"
icon_arg = str(icon_path) if icon_path.is_file() else None

a = Analysis(
    [str(root / "desktop_main.py")],
    pathex=[str(root)],
    datas=data,
    hiddenimports=[
        "webview.platforms.cocoa",
        "objc",
        "Cocoa",
        "Foundation",
        "WebKit",
        "Quartz",
        "UniformTypeIdentifiers",
        "psutil",
        "sqlcipher3",
        "sqlcipher3.dbapi2",
        "ntqq.wechat4_core",
        "ntqq.wechat4_pc",
        "ntqq.ai_tools",
        "ntqq.keychain",
        "ntqq.keyscan",
        "ntqq.localprofile",
        "ntqq.updater",
        "Crypto",
        "Crypto.Cipher.AES",
        "zstandard",
    ],
    excludes=[
        "tkinter", "numpy", "PIL", "PyQt5", "PyQt6", "PySide6", "PySide2",
        "cefpython3", "matplotlib", "pytest", "IPython",
    ],
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Shijian",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    target_arch=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Shijian",
)

app = BUNDLE(
    coll,
    name="Shijian.app",
    icon=icon_arg,
    bundle_identifier="com.shijian.macos",
    info_plist={
        "CFBundleName": "拾笺",
        "CFBundleDisplayName": "拾笺 · Shijian",
        "CFBundleShortVersionString": "1.0.4",
        "CFBundleVersion": "1.0.4",
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "12.0",
    },
)
