# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from importlib import metadata
import sys

root = Path(SPECPATH)
data = [(str(root / "ntqq/ui"), "ntqq/ui"),
        (str(root / "LICENSE"), ".")]
for package in ("pywebview", "sqlcipher3-wheels", "psutil", "pythonnet", "clr-loader", "cffi",
                "pycparser", "proxy-tools", "typing-extensions", "bottle", "pyinstaller"):
    dist = metadata.distribution(package)
    for item in dist.files or []:
        if item.name.lower().startswith(("license","copying","notice")) and ".dist-info" in str(item):
            data.append((str(dist.locate_file(item)), "notices/"+package))
python_license = Path(sys.base_prefix) / "LICENSE.txt"
if python_license.exists():
    data.append((str(python_license),"notices/python"))

a = Analysis([str(root/"archive_main.py")], pathex=[str(root)], datas=data,
             hiddenimports=["webview.platforms.winforms","webview.platforms.edgechromium","clr","pythonnet"],
             excludes=["tkinter","numpy","PIL","PyQt5","PyQt6","PySide6","PySide2","cefpython3","matplotlib",
                       "pytest","IPython","frida","frida_tools","ntqq.fridakey","ntqq.keyauto","ntqq.desktop_app"])
def needed(entry):
    name = entry[0].replace("\\","/").lower()
    return not (name.endswith(".jar") or "webview2loader" in name and ("/x86/" in name or "/arm64/" in name))
a.datas = [e for e in a.datas if needed(e)]
a.binaries = [e for e in a.binaries if needed(e)]
exe = EXE(PYZ(a.pure), a.scripts, a.binaries, a.datas, [], name="Shijian-Reader", console=False,
          upx=False, icon=str(root/"ntqq/ui/app.ico"), version=str(root/"archive_version.txt"))

