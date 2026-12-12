"""跨平台发现与运行时：Windows（WebView2）/ Linux（GTK WebKit2）。

Windows 行为与原来完全一致；非 Windows 上提供最小可用实现，
让 Desktop 的界面逻辑可以直接复用。
"""
import configparser
import ctypes
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path

import psutil

IS_WIN = os.name == "nt"

try:                                                          # noqa: SIM105
    import winreg
except ImportError:                                           # pragma: no cover
    winreg = None


def regval(root, key, name=None, flags=0):
    if winreg is None:
        return ""
    try:
        with winreg.OpenKey(root, key, 0, winreg.KEY_READ | flags) as handle:
            return winreg.QueryValueEx(handle, name)[0]
    except OSError:
        return ""


def is_admin():
    """当前进程是不是管理员（写入被拒时用来决定要不要提示提权）。"""
    if not IS_WIN:
        return os.geteuid() == 0 if hasattr(os, "geteuid") else False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:                                         # noqa: BLE001
        return False


def documents(common=False):
    if not IS_WIN:
        return Path.home()
    buf = ctypes.create_unicode_buffer(32768)
    code = ctypes.windll.shell32.SHGetFolderPathW(None, 0x2e if common else 5, None, 0, buf)
    return Path(buf.value) if not code else Path.home() / "Documents"


def roots():
    if not IS_WIN:
        home = Path.home()
        out = [home / ".config" / "QQ", home / ".local" / "share" / "QQ"]
        # macOS（暂未支持，但先把路径列进来）
        out += [home / "Library" / "Application Support" / "QQ",
                home / "Library" / "Containers" / "com.tencent.qq" / "Data"
                / "Library" / "Application Support" / "QQ"]
        xdg = os.environ.get("XDG_CONFIG_HOME")
        if xdg:
            out.insert(0, Path(xdg) / "QQ")
        return list(dict.fromkeys(out))

    paths = [documents() / "Tencent Files"]
    for base in (documents(True) / "Tencent" / "QQ", documents() / "Tencent Files" / "All Users"):
        cfg = base / "UserDataInfo.ini"
        if not cfg.is_file():
            continue
        raw = cfg.read_bytes()
        for codec in ("utf-8-sig", "utf-16", "gb18030", "mbcs"):
            try:
                ini = configparser.ConfigParser(interpolation=None, strict=False)
                ini.read_string(raw.decode(codec))
                folder = ini.get("UserDataSet", "UserDataSavePath", fallback="").strip().strip('"')
                if folder:
                    paths.insert(0, Path(os.path.expandvars(folder)))
                break
            except (UnicodeError, configparser.Error):
                continue
    return list(dict.fromkeys(paths))


def find_stores(root_paths):
    found = {}
    for root in root_paths:
        root = Path(root)
        candidates = [root / "nt_msg.db", root / "nt_db/nt_msg.db", root / "nt_qq/nt_db/nt_msg.db"]
        for parent in (root, root / "Tencent Files"):
            try:
                candidates.extend(p / "nt_qq/nt_db/nt_msg.db" for p in parent.iterdir() if p.is_dir())
            except OSError:
                pass
        # Linux/macOS：~/.config/QQ/nt_qq_xxx/nt_db/nt_msg.db
        try:
            candidates.extend(sorted(root.glob("nt_qq*/nt_db/nt_msg.db")))
        except OSError:
            pass
        for p in candidates:
            try:
                if p.is_file():
                    p = p.resolve()
                    account = p.parents[2].name if p.parent.name == "nt_db" and p.parent.parent.name == "nt_qq" else ""
                    found[str(p)] = {"path": str(p), "account": account, "size": p.stat().st_size}
            except OSError:
                continue
    return list(found.values())


def instances():
    result = []
    for proc in psutil.process_iter(["pid", "name", "exe", "cmdline"], ad_value=None):
        try:
            i = proc.info
            name = (i["name"] or "").casefold()
            exe = i["exe"] or ""
            if IS_WIN:
                if name != "qq.exe":
                    continue
                if any(arg.startswith("--type=") for arg in (i["cmdline"] or [])):
                    continue
            else:
                if name not in ("qq", "qqnt") and "/opt/QQ" not in exe:
                    continue
            result.append({"pid": i["pid"], "path": exe})
        except (psutil.Error, PermissionError):
            continue
    return result


def qq_path():
    if not IS_WIN:
        for name in ("qq", "QQ", "qqnt"):
            p = shutil.which(name)
            if p:
                return p
        for p in ("/opt/QQ/qq", "/opt/QQ/bin/qq", "/usr/bin/qq"):
            if Path(p).is_file():
                return p
        return ""

    candidates = [p["path"] for p in instances() if p["path"]]
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for flags in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            value = regval(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\QQ.exe", flags=flags)
            if value:
                candidates.append(value.strip('"'))
            for key in (r"SOFTWARE\Tencent\QQ", r"SOFTWARE\Tencent\NTQQ"):
                for field in ("Install", "InstallPath", "InstallDir"):
                    folder = regval(hive, key, field, flags)
                    if folder:
                        candidates += [str(Path(folder) / name) for name in ("QQ.exe", "Bin/QQ.exe")]
    for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = Path(os.environ.get(env, ""))
        candidates.extend(str(base / n) for n in ("Tencent/QQNT/QQ.exe", "Tencent/QQ/QQ.exe", "Tencent/QQ/Bin/QQ.exe", "Programs/QQ/QQ.exe"))
    return next((str(Path(p).resolve()) for p in candidates if Path(p).is_file() and Path(p).name.casefold() == "qq.exe"), "")


def webview_installed():
    if not IS_WIN:
        try:
            import gi
            gi.require_version("WebKit2", "4.1")
            from gi.repository import WebKit2  # noqa: F401
            return True
        except Exception:                                     # noqa: BLE001
            try:
                import gi
                gi.require_version("WebKit2", "4.0")
                from gi.repository import WebKit2  # noqa: F401
                return True
            except Exception:                                 # noqa: BLE001
                return False

    key = r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    return any(re.match(r"^[1-9]\d*\.", str(regval(h, key, "pv", f))) for h in
               (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE) for f in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY))


def alert(text, flags=0x10):
    if not IS_WIN:
        print(text, flush=True)
        return 0
    return ctypes.windll.user32.MessageBoxW(None, str(text), "拾笺 · QQ 聊天记录", flags)


def ensure_runtime():
    if not IS_WIN:
        if not webview_installed():
            alert("缺少 GTK WebKit2 界面库。\n\n"
                  "Debian/Ubuntu:\n"
                  "  sudo apt install python3-gi gir1.2-gtk-3.0 "
                  "gir1.2-webkit2-4.1 libwebkit2gtk-4.1-0\n\n"
                  "或者用纯 API 模式：python3 linux_main.py --api 8737")
            return False
        return True

    if webview_installed():
        return True
    if alert("此电脑缺少 Microsoft Edge WebView2 界面运行时。现在从微软下载并静默安装到当前用户吗？\n\nPython 和数据库引擎已内置。", 0x24) != 6:
        return False
    with tempfile.TemporaryDirectory(prefix="Shijian-WebView2-") as tmp:
        installer = Path(tmp) / "MicrosoftEdgeWebview2Setup.exe"
        with urllib.request.urlopen("https://go.microsoft.com/fwlink/p/?LinkId=2124703", timeout=60) as src:
            if not src.geturl().lower().startswith("https://"):
                raise ValueError("微软安装包下载地址未使用 HTTPS。")
            installer.write_bytes(src.read(12 << 20))
        check = ("$s=Get-AuthenticodeSignature -LiteralPath $env:SHIJIAN_WEBVIEW_SETUP; "
                 "if ($s.Status -ne 'Valid' -or $s.SignerCertificate.Subject -notmatch '(?:^|, )CN=Microsoft Corporation(?:,|$)') {exit 1}")
        ps = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        subprocess.run([str(ps), "-NoProfile", "-NonInteractive", "-Command", check], check=True,
                       env=dict(os.environ, SHIJIAN_WEBVIEW_SETUP=str(installer)), creationflags=subprocess.CREATE_NO_WINDOW, timeout=90)
        subprocess.run([str(installer), "/silent", "/install"], check=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=900)
    if not webview_installed():
        raise RuntimeError("WebView2 尚不可用。请完成微软 WebView2 Evergreen Runtime 安装后重新打开。")
    return True
