"""Verified, user-local Windows x64 runtimes for the desktop settings page."""
import ctypes
try:
    from ctypes import wintypes
except Exception:                     # Linux 没有 wintypes
    wintypes = None
from dataclasses import dataclass
import hashlib
try:
    import msvcrt
except ImportError:
    msvcrt = None
import os
from pathlib import Path, PureWindowsPath
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import urllib.request
import zipfile


@dataclass(frozen=True)
class Package:
    name: str
    version: str
    url: str
    digest: str
    size: int
    prefix: str
    executable: str


PACKAGES = {
    "node": Package("Node.js LTS", "26.14.0",
        "https://nodejs.org/dist/v26.14.0/node-v26.14.0-win-x64.zip",
        "3a86e25cddbf8d669289f91130c59ba6b0d4a0f4726a5a1d85f26ea50806920c",
        41097160, "node-v26.14.0-win-x64/", "node.exe"),
    "python": Package("Python", "3.14.10",
        "https://api.nuget.org/v3-flatcontainer/python/3.14.10/python.3.14.10.nupkg",
        "f54ba67c9951c3d773ea47d2bb095150c037c399f0423a968bcda22809241784",
        15589216, "tools/", "python.exe"),
}


def system_runtime(executable):
    """Read the PATH executable's version resource without launching it."""
    path = shutil.which(executable)
    if not path or "windowsapps" in (s.lower() for s in Path(path).parts):
        return None
    library = ctypes.windll.version
    length = library.GetFileVersionInfoSizeW(path,None)
    version = ""
    if length:
        buf = ctypes.create_string_buffer(length)
        value, size = ctypes.c_void_p(), wintypes.UINT()
        if library.GetFileVersionInfoW(path,0,length,buf):
            if library.VerQueryValueW(buf,r"\VarFileInfo\Translation",ctypes.byref(value),ctypes.byref(size)) and size.value>=4:
                lang,code = ctypes.cast(value,ctypes.POINTER(wintypes.WORD))[:2]
                key = fr"\StringFileInfo\{lang:04x}{code:04x}\ProductVersion"
                if library.VerQueryValueW(buf,key,ctypes.byref(value),ctypes.byref(size)) and size.value:
                    version = ctypes.wstring_at(value)
    return {"path":str(path),"version":version}


def install_package(package, folder, fetch, progress, check):
    """Verify the whole pinned artifact, extract into staging, then publish atomically."""
    folder = Path(folder)
    folder.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".install-",dir=folder.parent) as tmp:
        staging = Path(tmp)
        archive = staging/"package.zip"
        digest = hashlib.sha256()
        downloaded = 0
        progress("下载中",0)
        with fetch(package.url,timeout=20) as response, archive.open("xb") as out:
            while True:
                check()
                block = response.read(512*1024)
                if not block: break
                downloaded += len(block)
                if downloaded>package.size:
                    raise ValueError("安装包大小异常，请重试。")
                digest.update(block)
                out.write(block)
                progress("下载中",int(100*downloaded/package.size))
        check()
        progress("校验中",100)
        if downloaded!=package.size or digest.hexdigest()!=package.digest:
            raise ValueError("安装包完整性校验失败，请重新下载。")
        root = staging/"runtime"
        root.mkdir()
        progress("安装中",0)
        with zipfile.ZipFile(archive) as z:
            files = [i for i in z.infolist() if i.filename.startswith(package.prefix) and not i.is_dir()]
            total = sum(i.file_size for i in files)
            done = 0
            for item in files:
                check()
                rel = PureWindowsPath(item.filename[len(package.prefix):])
                if (rel.anchor or not rel.parts or ".." in rel.parts or ":" in str(rel)
                        or stat.S_ISLNK(item.external_attr>>16)):
                    raise ValueError("安装包目录结构无效。")
                target = root.joinpath(*rel.parts)
                target.parent.mkdir(parents=True,exist_ok=True)
                with z.open(item) as src,target.open("xb") as out:
                    shutil.copyfileobj(src,out,512*1024)
                done += item.file_size
                progress("安装中",int(100*done/max(1,total)))
        check()
        env = {k:v for k,v in os.environ.items() if k.upper() not in ("NODE_OPTIONS","NODE_PATH","PYTHONHOME","PYTHONPATH")}
        flags = ["-I"] if package.executable=="python.exe" else []
        result = subprocess.run([str(root/package.executable),*flags,"--version"],cwd=root,env=env,
            capture_output=True,text=True,timeout=20,creationflags=subprocess.CREATE_NO_WINDOW)
        reported = (result.stdout or result.stderr).strip().removeprefix("Python ").removeprefix("v")
        if result.returncode or reported!=package.version:
            raise ValueError("运行环境启动验证失败。")
        (root/".shijian-package").write_text(package.digest,"ascii")
        check()
        # Windows can briefly hold a newly verified executable open after process exit.
        progress("完成安装",100)
        for attempt in range(12):
            check()
            try:
                root.rename(folder)
                break
            except PermissionError as exc:
                if attempt==11 or exc.winerror not in (5,32,33):
                    raise
                time.sleep(0.4)


class RuntimeManager:
    def __init__(self, root=None, fetch=urllib.request.urlopen):
        if root:
            self.root = Path(root)
        else:
            from .appdirs import app_dir
            self.root = app_dir() / "Runtimes"
        self._fetch = fetch
        self._lock = threading.RLock()
        self._thread = None
        self._cancel = threading.Event()
        self._active = None
        self._jobs = {}
        self._system = {}

    def _folder(self, key):
        return self.root/(key+"-"+PACKAGES[key].version)

    def _ready(self, key):
        folder = self._folder(key)
        try:
            return ((folder/PACKAGES[key].executable).is_file()
                    and (folder/".shijian-package").read_text("ascii")==PACKAGES[key].digest)
        except (OSError,UnicodeError):
            return False

    def status(self, refresh=False):
        with self._lock:
            if refresh or not self._system:
                self._system = {k:system_runtime(p.executable) for k,p in PACKAGES.items()}
            return {k:{"version":p.version,"size":p.size,"path":str(self._folder(k)),
                       "system":self._system[k],"ready":self._ready(k),"busy":self._active==k,
                       **self._jobs.get(k,{"phase":"","percent":0,"error":""})}
                    for k,p in PACKAGES.items()}

    def start(self, key):
        if key not in PACKAGES: raise ValueError("未知的运行环境。")
        with self._lock:
            if self._active: raise ValueError("已有安装任务正在进行。")
            if not self._ready(key):
                self._active = key
                self._cancel.clear()
                self._jobs[key] = {"phase":"准备中","percent":0,"error":""}
                self._thread = threading.Thread(target=self._run,args=(key,),name="runtime-install")
                self._thread.start()
            return self.status()

    def _run(self, key):
        def check():
            if self._cancel.is_set(): raise InterruptedError("安装已取消。")

        def progress(phase, percent):
            with self._lock:
                self._jobs[key] = {"phase":phase,"percent":percent,"error":""}
        try:
            self.root.mkdir(parents=True,exist_ok=True)
            with (self.root/(".lock-"+key)).open("a+b") as lockfile:
                lockfile.seek(0)
                try: msvcrt.locking(lockfile.fileno(),msvcrt.LK_NBLCK,1)
                except OSError as exc: raise ValueError("另一个拾笺窗口正在安装，请稍后重新检测。") from exc
                if not self._ready(key):
                    if self._folder(key).exists():
                        raise ValueError("安装目录已存在且不完整。请移走该目录后重试。")
                    install_package(PACKAGES[key],self._folder(key),self._fetch,progress,check)
            progress("已安装",100)
        except InterruptedError:
            progress("已取消",0)
        except Exception as exc:
            with self._lock:
                self._jobs[key] = {"phase":"安装失败","percent":0,"error":str(exc)}
        finally:
            with self._lock:
                self._active = None

    def cancel(self):
        self._cancel.set()

    def shutdown(self):
        self.cancel()
        with self._lock:
            thread = self._thread
        if thread: thread.join()

    def open_folder(self, key):
        if key not in PACKAGES or not self._ready(key):
            raise ValueError("此环境尚未安装。")
        os.startfile(self._folder(key))


class RuntimeSettings:
    """Expose the fixed package catalog through the native desktop bridge."""
    def runtime_status(self, refresh=False):
        return self._runtimes.status(refresh)

    def install_runtime(self, key):
        return self._runtimes.start(key)

    def cancel_runtime(self):
        self._runtimes.cancel()

    def open_runtime_folder(self, key):
        self._runtimes.open_folder(key)

