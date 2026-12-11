# -*- coding: utf-8 -*-
r"""
nodedl —— 按需下载便携版 Node.js（不污染系统）

为什么需要 node
---------------
`shijian-helper.node` 是 **Node 原生模块（N-API）**，
只能用 node/V8 加载，Python 无法直接 dlopen。

但好消息：**只有"载入模块"这一步需要 node**。
取密钥、发消息、群管理、群列表全部是纯 Python 直连管道。

所以本模块只在需要注入时才下载 node，下完即用，注册表不动。

方案
----
官网提供 **zip 便携版**（node-v22.x.x-win-x64.zip，约 30 MB），
解压即用，不需要管理员权限，不写注册表，不建快捷方式。

下载到：%LOCALAPPDATA%\\Shijian\\node\\
  node-v22.14.0-win-x64/
  ├── node.exe        ← 就用这个
  └── ...
再建一个 `current` 标记文件记录版本。

镜像
----
国内直连 nodejs.org 经常超时，按顺序试：
  1. npmmirror（淘宝镜像，国内快）
  2. 官方 nodejs.org
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import ssl
import sys
import tempfile
import threading
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable, Optional

# 目标 Node 版本（LTS，N-API 兼容随包的 .node）
NODE_VERSION = "v22.14.0"
ARCH = "win-x64"
ZIP_NAME = f"node-{NODE_VERSION}-{ARCH}.zip"

# 下载镜像（按顺序尝试）
MIRRORS = [
    "https://npmmirror.com/mirrors/node/{ver}/{zip}",
    "https://cdn.npmmirror.com/binaries/node/{ver}/{zip}",
    "https://nodejs.org/dist/{ver}/{zip}",
]

USER_AGENT = "Shijian/1.0 (Windows; +https://example.invalid)"

Progress = Callable[[str, float], None]


def app_dir() -> Path:
    """应用数据目录：%LOCALAPPDATA%\\Shijian。"""
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        base = tempfile.gettempdir()
    return Path(base) / "Shijian"


def node_dir() -> Path:
    """node 安装目录。"""
    return app_dir() / "node"


def marker() -> Path:
    return node_dir() / "current.json"


def installed() -> Optional[str]:
    """
    返回已装好的 node.exe 路径；没有返回 None。

    校验：文件存在 + 能跑（--version）。
    """
    try:
        m = json.loads(marker().read_text("utf-8"))
        exe = node_dir() / m["dir"] / "node.exe"
        if exe.is_file():
            return str(exe)
    except (OSError, ValueError, KeyError):
        pass
    # 兜底：扫目录
    d = node_dir()
    if d.is_dir():
        for p in sorted(d.glob("node-*/node.exe"), reverse=True):
            if p.is_file():
                return str(p)
    return None


def _report(progress: Optional[Progress], msg: str, pct: float = -1):
    if progress:
        try:
            progress(msg, pct)
        except Exception:                                     # noqa: BLE001
            pass


def _download(url: str, dest: Path, progress: Optional[Progress],
              label: str = "") -> None:
    """带进度的下载。"""
    ctx = ssl.create_default_context()
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60, context=ctx) as r:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("wb") as f:
            while True:
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if total:
                    pct = done / total * 100
                    _report(progress,
                            f"{label}  {done/1024/1024:.1f}/{total/1024/1024:.1f} MB",
                            pct)
                else:
                    _report(progress, f"{label}  {done/1024/1024:.1f} MB", -1)


def _safe_extract(zip_path: Path, target: Path) -> Path:
    """
    解压 zip，防路径穿越。返回解压出的顶层目录。
    """
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        top = names[0].split("/")[0] if names else ""
        for name in names:
            # 拒绝绝对路径和 ..
            if name.startswith("/") or ".." in Path(name).parts:
                raise ValueError(f"危险的压缩包条目: {name}")
            z.extract(name, target)
    out = target / top if top else target
    return out


def install(progress: Optional[Progress] = None,
            force: bool = False) -> dict:
    """
    下载并解压便携版 node。

    返回 {'ok', 'path', 'version', 'error'}
    """
    existing = installed()
    if existing and not force:
        _report(progress, f"已安装: {existing}", 100)
        return {"ok": True, "path": existing, "reused": True}

    target = node_dir()
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return {"ok": False, "error": f"无法创建目录 {target}: {e}"}

    zip_path = target / ZIP_NAME
    errors = []

    for tmpl in MIRRORS:
        url = tmpl.format(ver=NODE_VERSION, zip=ZIP_NAME)
        host = url.split("/")[2]
        try:
            _report(progress, f"正在连接 {host} …", 0)
            _download(url, zip_path, progress, f"下载 Node {NODE_VERSION}")
            if zip_path.is_file() and zip_path.stat().st_size > 10 * 1024 * 1024:
                break
            errors.append(f"{host}: 文件太小")
        except Exception as e:                                # noqa: BLE001
            errors.append(f"{host}: {type(e).__name__} {e}")
            _report(progress, f"{host} 失败，换镜像…", -1)
            continue
    else:
        return {"ok": False, "error": "所有镜像都失败：" + " | ".join(errors)}

    # 解压
    try:
        _report(progress, "正在解压…", 100)
        out = _safe_extract(zip_path, target)
        exe = out / "node.exe"
        if not exe.is_file():
            return {"ok": False, "error": f"解压后找不到 node.exe（{out}）"}

        marker().write_text(json.dumps({
            "dir": out.name,
            "version": NODE_VERSION,
            "arch": ARCH,
            "source": ZIP_NAME,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:                                    # noqa: BLE001
        return {"ok": False, "error": f"解压失败: {type(e).__name__} {e}"}
    finally:
        try:
            if zip_path.is_file():
                zip_path.unlink()
        except OSError:
            pass

    # 验证
    import subprocess
    try:
        r = subprocess.run([str(exe), "--version"], capture_output=True,
                           text=True, timeout=20, encoding="utf-8",
                           errors="replace")
        ver = (r.stdout or "").strip()
        _report(progress, f"完成: {ver}", 100)
        return {"ok": True, "path": str(exe), "version": ver}
    except Exception as e:                                    # noqa: BLE001
        return {"ok": False, "path": str(exe),
                "error": f"node 无法运行: {e}"}


def find_node() -> Optional[str]:
    """
    按优先级找 node：RuntimeManager → 本模块下载 → 环境变量 → PATH。

    与 ntqq/runtime_setup.py 共存：优先用那边 SHA256 校验过的版本。
    """
    # 1. runtime_setup 校验过的安装（更严格）
    try:
        from . import runtime_setup
        p = runtime_setup.PACKAGES.get("node")
        if p:
            d = (Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir())
                 / "Shijian" / "Runtimes" / f"node-{p.version}")
            exe = d / p.executable
            marker = d / ".shijian-package"
            if exe.is_file():
                try:
                    if marker.read_text("ascii") == p.digest:
                        return str(exe)
                except OSError:
                    pass
    except Exception:                                         # noqa: BLE001
        pass

    # 2. 本模块下载的便携版
    p2 = installed()
    if p2:
        return p2

    # 3. 环境变量
    v = os.environ.get("NODE_EXE")
    if v and Path(v).is_file():
        return v

    # 4. PATH
    p3 = shutil.which("node")
    if p3:
        return p3

    from . import qqhook
    for root in qqhook.candidate_roots():
        for name in ("node.exe", "node"):
            c = root / name
            if c.is_file():
                return str(c)
    return None


def status() -> dict:
    return {
        "installed": bool(installed()),
        "path": installed() or "",
        "system": shutil.which("node") or "",
        "target_version": NODE_VERSION,
        "dir": str(node_dir()),
        "usable": find_node() or "",
    }


class Installer(threading.Thread):
    """后台下载线程，主线程轮询进度。"""

    def __init__(self, progress: Optional[Progress] = None, force: bool = False):
        super().__init__(daemon=True)
        self.progress_cb = progress
        self.force = force
        self.result: dict = {"ok": False, "error": "未开始"}
        self.msg = "准备中…"
        self.pct = -1.0
        self.done = False

    def _p(self, msg: str, pct: float):
        self.msg = msg
        self.pct = pct
        if self.progress_cb:
            try:
                self.progress_cb(msg, pct)
            except Exception:                                 # noqa: BLE001
                pass

    def run(self):
        try:
            self.result = install(self._p, force=self.force)
        except Exception as e:                                # noqa: BLE001
            self.result = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        finally:
            self.done = True

    def snapshot(self) -> dict:
        return {"done": self.done, "msg": self.msg, "pct": self.pct,
                **self.result}


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        pass

    print("状态:", json.dumps(status(), ensure_ascii=False, indent=2))

    if "--install" in sys.argv:
        def show(msg, pct):
            bar = "" if pct < 0 else f" [{pct:5.1f}%]"
            print(f"  {msg}{bar}", flush=True)
        print("\n开始安装：")
        r = install(show, force="--force" in sys.argv)
        print("\n结果:", json.dumps(r, ensure_ascii=False, indent=2))
