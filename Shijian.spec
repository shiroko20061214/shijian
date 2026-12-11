# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from importlib import metadata
import sys

root = Path(SPECPATH)
data = [(str(root / "ntqq/ui"), "ntqq/ui"),
        # 随包的 2 个 native 模块（约 540 KB），单文件分发用
        (str(root / "native/shijian-helper.node"), "native"),
        (str(root / "native/shijian-core.dll"), "native"),
        (str(root / "docs/oidb_commands.json"), "docs"),
        (str(root / "docs/AI_API.md"), "docs"),
        (str(root / "LICENSE"), ".")]
for package in ("pywebview","sqlcipher3-wheels","psutil","pythonnet","clr-loader","cffi","pycparser",
                "proxy-tools","typing-extensions","bottle","pyinstaller"):
    dist = metadata.distribution(package)
    for item in dist.files or []:
        if item.name.lower().startswith(("license","copying","notice")) and ".dist-info" in str(item):
            data.append((str(dist.locate_file(item)), "notices/"+package))
python_license = Path(sys.base_prefix) / "LICENSE.txt"
if python_license.exists():
    data.append((str(python_license),"notices/python"))

a = Analysis([str(root/"desktop_main.py")], pathex=[str(root)], datas=data,
             hiddenimports=["webview.platforms.winforms","webview.platforms.edgechromium","clr","pythonnet",
                            "psutil"],
             excludes=["tkinter","numpy","PIL","PyQt5","PyQt6","PySide6","PySide2","cefpython3","matplotlib","pytest","IPython"])
# x64 uses only its WebView2 loader. Reducing the package here does not affect platform behavior.
def needed(entry):
    name = entry[0].replace("\\","/").lower()
    return not (name.endswith(".jar") or "webview2loader" in name and ("/x86/" in name or "/arm64/" in name))
a.datas = [e for e in a.datas if needed(e)]
a.binaries = [e for e in a.binaries if needed(e)]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="Shijian", console=False, upx=False,
          icon=str(root/"ntqq/ui/app.ico"), version=str(root/"desktop_version.txt"))

