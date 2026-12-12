# -*- coding: utf-8 -*-
r"""
linux_core —— Linux 无界面核心（解密读取 + 索引 + HTTP API 后端）

设计
----
· 不依赖 GUI（不装 pywebview），也不带 MCP；只服务 HTTP API
· 只做「单会话」模式：先 ensure_work 生成剥头副本，再建索引
· 密钥来源：手动 --key，或 linux_key.capture() 用 gdb 断点取
· 数据默认放 ~/.cache/shijian（可用 SHIJIAN_HOME 覆盖）
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager, nullcontext
from pathlib import Path

from . import appsettings
from . import chats
from . import desktop_store as store
from . import loginstate
from . import pictures

ROOT = Path(__file__).resolve().parent.parent

DEFAULT_HOME = Path.home() / ".cache" / "shijian"


def _iso(ts: float) -> str:
    if not ts:
        return ""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


class _Runtimes:
    """兼容 ApiService.close() 的占位。"""

    def shutdown(self):
        pass


class LinuxCore:
    """与 desktop_app.Desktop 相同的对外接口子集，专供 API 使用。"""

    platform = "linux"
    supports_full_db = False

    def __init__(self, workdir=None, db=None, key=""):
        self._dir = Path(workdir or os.environ.get("SHIJIAN_HOME")
                         or DEFAULT_HOME)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._index = self._dir / "messages.sqlite"
        self._worker = threading.Lock()
        self._reader = threading.RLock()
        self._cancel = threading.Event()
        self._cancel_at = 0.0
        self._prog = {"phase": "", "cur": 0, "total": 0, "pct": None,
                      "at": 0.0, "started": 0.0}
        self._prog_lock = threading.Lock()
        self._status = ""
        self._source = ""
        self._source_path = None
        self._selection = {}
        self._active = None
        self._picidx = None
        self._ntqq_root = None
        self._fts_proc = None
        self._runtimes = _Runtimes()
        self._qq = None

        if db:
            p = Path(db).expanduser().resolve()
            self._selection[str(p)] = p
            self._active = {"path": str(p), "key": key or "", "work": None}

    # ── 进度 ────────────────────────────────────────
    def _reset_progress(self, phase=""):
        with self._prog_lock:
            self._prog = {"phase": phase, "cur": 0, "total": 0, "pct": None,
                          "at": time.time(),
                          "started": time.time() if phase else 0.0}

    def _set_status(self, value):
        if isinstance(value, dict):
            text = str(value.get("text") or "")
            with self._prog_lock:
                if value.get("cur") is not None:
                    self._prog["cur"] = int(value["cur"] or 0)
                if value.get("total") is not None:
                    self._prog["total"] = int(value["total"] or 0)
                if value.get("pct") is not None:
                    self._prog["pct"] = float(value["pct"])
                elif self._prog["total"]:
                    self._prog["pct"] = round(
                        100.0 * self._prog["cur"] / self._prog["total"], 1)
                self._prog["at"] = time.time()
        else:
            text = str(value or "")
            m = re.search(r"(\d[\d,]*)\s*/\s*(\d[\d,]*)", text)
            if m:
                cur = int(m.group(1).replace(",", ""))
                total = int(m.group(2).replace(",", ""))
                with self._prog_lock:
                    if total > 0 and 0 <= cur <= total:
                        self._prog.update(cur=cur, total=total,
                                          pct=round(100.0 * cur / total, 1))
                    self._prog["at"] = time.time()
        self._status = text

    def _check(self):
        if self._cancel.is_set():
            raise InterruptedError("已停止。")

    @contextmanager
    def _job(self, title):
        if not self._worker.acquire(timeout=3.0):
            raise ValueError("请等待当前操作完成。")
        try:
            self._cancel.clear()
            pictures.reset_abort()
            self._check()
            self._status = title
            self._reset_progress(title)
            yield
        finally:
            self._status = ""
            self._reset_progress("")
            self._worker.release()

    def job(self):
        with self._prog_lock:
            p = dict(self._prog)
        pct = p.get("pct")
        return {
            "busy": self._worker.locked(),
            "text": self._status or "",
            "phase": p.get("phase") or self._status or "",
            "cur": int(p.get("cur") or 0),
            "total": int(p.get("total") or 0),
            "pct": None if pct is None else round(float(pct), 1),
            "cancelling": self._cancel.is_set(),
            "cancel_requested_at": (_iso(self._cancel_at)
                                    if self._cancel.is_set() else None),
            "started_at": _iso(p.get("started") or 0.0) or None,
            "at": p.get("at") or 0.0,
        }

    def cancel(self):
        first = not self._cancel.is_set()
        self._cancel.set()
        if first:
            self._cancel_at = time.time()
            self._status = "正在停止…"
            pictures.abort_streams()
            proc = self._fts_proc
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:                             # noqa: BLE001
                    pass
        return {"stopped": True, "already": not first,
                "cancel_at": _iso(self._cancel_at)}

    def bring_to_front(self):
        return False

    # ── 数据源 ──────────────────────────────────────
    @staticmethod
    def _qq_roots() -> list:
        home = Path.home()
        roots = [home / ".config" / "QQ", home / ".local" / "share" / "QQ"]
        xdg = os.environ.get("XDG_CONFIG_HOME")
        if xdg:
            roots.append(Path(xdg) / "QQ")
        return roots

    def detect(self):
        stores = []
        seen = set()
        for root in self._qq_roots():
            try:
                candidates = list(root.glob("nt_qq*/nt_db/nt_msg.db"))
            except OSError:
                continue
            for p in candidates:
                real = str(p.resolve())
                if real in seen:
                    continue
                seen.add(real)
                try:
                    size = p.stat().st_size
                except OSError:
                    size = 0
                st = loginstate.activity(real)
                stores.append({
                    "path": real, "size": size,
                    "account": st.get("account") or "",
                    "login_age": st.get("age"), "login_active": st.get("active"),
                })
                self._selection[real] = p
        return {"stores": stores, "processes": self._processes()}

    @staticmethod
    def _processes() -> list:
        try:
            import psutil
        except ImportError:
            return []
        out = []
        for proc in psutil.process_iter(["pid", "name", "exe"]):
            name = (proc.info.get("name") or "").lower()
            exe = proc.info.get("exe") or ""
            if name in ("qq", "qqnt") or "/opt/QQ" in exe:
                out.append({"pid": proc.info["pid"], "path": exe})
        return out

    def _account(self) -> str:
        active = self._active or {}
        path = active.get("path")
        if not path:
            return ""
        return loginstate.check(path).get("account") or ""

    def describe(self, key):
        path = self._selection[key]
        return {"path": str(path), "name": path.name,
                "encrypted": True}

    # ── 导入 ────────────────────────────────────────
    def _publish(self, staging, owned):
        last = None
        for i in range(8):
            try:
                os.replace(staging, owned)
                return True
            except OSError as exc:
                last = exc
                time.sleep(0.2 * (1 + i % 3))
        try:
            owned.unlink(missing_ok=True)
            os.replace(staging, owned)
            return True
        except OSError:
            raise PermissionError(
                f"索引文件被占用，无法替换：{owned}") from last

    def _import(self, rows, title, source=None, in_job=False, fast=False):
        staging = self._dir / (uuid.uuid4().hex + ".building")
        try:
            with (nullcontext() if in_job else self._job("准备导入…")):
                store.build_index(staging, rows, self._set_status,
                                  self._check, fast=fast)
                info = store.describe_index(staging)
                self._check()
                with self._reader:
                    owned = self._dir / "messages.sqlite"
                    self._publish(staging, owned)
                    self._index = owned
                    self._source = title
                    self._source_path = str(source) if source else None
                if fast:
                    self._spawn_fts(owned)
                return dict(info, source=title, fts_ready=not fast)
        finally:
            staging.unlink(missing_ok=True)

    def _spawn_fts(self, index_path):
        def work():
            for _ in range(40):
                if self._cancel.is_set():
                    return
                time.sleep(0.1)
            if self._cancel.is_set():
                return
            try:
                if getattr(sys, "frozen", False):
                    cmd = [sys.executable, "--fts", str(index_path)]
                else:
                    cmd = [sys.executable, str(ROOT / "linux_main.py"),
                           "--fts", str(index_path)]
                self._fts_proc = subprocess.Popen(
                    cmd, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL)
                code = self._fts_proc.wait()
                if self._cancel.is_set():
                    self._set_status("已停止（全文索引未建完）")
                elif code == 0:
                    self._set_status("索引已全部就绪")
                else:
                    self._set_status(f"索引补建失败（退出码 {code}）")
            except Exception as exc:                          # noqa: BLE001
                self._set_status(f"索引补建失败：{exc}")
            finally:
                self._fts_proc = None

        t = threading.Thread(target=work, name="fts-build", daemon=True)
        t.start()
        return t

    def _ensure_active_work(self):
        active = self._active
        if not active:
            raise ValueError("请先打开消息库并取得密钥。")
        if not active.get("key"):
            raise ValueError("缺少数据库密钥。用 --key 传入，或先运行 --capture-key。")
        if not active.get("work"):
            active["work"] = chats.ensure_work(
                active["path"], progress=self._set_status,
                stop=self._check, pause=0.004)
        return active

    # ── 查询 ────────────────────────────────────────
    def messages(self, filters, cursor):
        with self._reader:
            if not self._index.is_file():
                return {"items": [], "next": None, "total": 0}
            result = store.page(self._index, filters, cursor)
            for row in result["items"]:
                row.pop("avatar_data", None)
            self._attach_pictures(result["items"])
            return result

    def _guess_ntqq_root(self):
        active = self._active or {}
        p = Path(active.get("path") or "")
        if p.parent.name == "nt_db" and p.parent.parent.name.startswith("nt_qq"):
            return p.parent.parent
        return None

    def _picture_index(self):
        root = self._ntqq_root or self._guess_ntqq_root()
        if not root:
            return None, None
        idx = self._picidx
        if idx is None or idx.root != Path(root):
            idx = pictures.PictureIndex(root)
            idx.scan()
            self._picidx = idx
            self._ntqq_root = root
        return idx, pictures.load_prefs()

    def _attach_pictures(self, items, mode="meta"):
        if mode == "none":
            return
        if not any(m.get("extra", {}).get("segments") for m in items):
            return
        idx, prefs = self._picture_index()
        if idx is None:
            return
        local_only = dict(prefs)
        local_only["online"] = False
        cache = {}
        for m in items:
            segs = (m.get("extra") or {}).get("segments") or []
            pics = [s for s in segs if s.get("type") == 2]
            if not pics:
                continue
            got = []
            for seg in pics[:4]:
                key = seg.get("pic_md5") or ""
                if key and key in cache:
                    got.append(cache[key])
                    continue
                r = pictures.resolve_for_display(seg, idx, local_only, None)
                info = {
                    "state": r["state"], "reason": r["reason"],
                    "width": seg.get("pic_w"), "height": seg.get("pic_h"),
                    "emoji": bool(seg.get("pic_emoji")),
                    "md5": str(seg.get("pic_md5") or ""),
                    "path": r["path"],
                }
                data = r["data"]
                if mode == "inline" and data and len(data) <= 400_000:
                    info["data"] = (f"data:{r['mime'] or 'image/png'};base64,"
                                    + base64.b64encode(data).decode())
                if info["state"] == "missing" and seg.get("pic_urls"):
                    info["can_download"] = True
                got.append(info)
                if key:
                    cache[key] = info
            m["pictures"] = got

    def picture_download(self, wanted):
        prefs = pictures.load_prefs()
        if not prefs.get("online"):
            raise ValueError("联网下载已在设置里关闭。")
        idx, _ = self._picture_index()
        if idx is None:
            raise ValueError("未定位到 QQ 图片缓存目录。")
        items = [w if isinstance(w, dict) else {"md5": str(w)}
                 for w in (wanted or [])[:30]]
        if not items:
            return {"images": {}, "missing": [], "total": 0, "done": 0}
        out, missing = {}, []
        limit = max(1, int(prefs.get("max_per_load") or 20))
        todo = items[:limit]
        with self._job("正在下载图片…"):
            for i, seg in enumerate(todo, 1):
                self._check()
                md5 = str(seg.get("md5") or seg.get("pic_md5") or "").lower()
                self._set_status(f"正在下载图片 {i} / {len(todo)}")
                p = idx.lookup(md5) if md5 else None
                data = mime = None
                if p:
                    data, mime = pictures.read_image(p)
                else:
                    got = pictures.download(
                        seg, timeout=int(prefs.get("timeout") or 15),
                        max_bytes=int(prefs.get("max_bytes") or 5 * 1024 * 1024))
                    if got:
                        data, mime = got
                if not data:
                    if md5:
                        missing.append(md5)
                    continue
                out[md5 or f"#{i}"] = (
                    f"data:{mime};base64," + base64.b64encode(data).decode())
        return {"images": out, "missing": missing, "total": len(items),
                "done": len(out), "slow": True}

    # ── 直连 QQ（Linux：仅取密钥）──────────────────
    def qq_status(self):
        pids = [p["pid"] for p in self._processes()]
        return {"engine": "linux", "protocols": 0, "qq_pids": pids,
                "attached": bool(self._active and self._active.get("key")),
                "account": self._account(), "native": {"found": True,
                                                       "source": "system"}}

    def auto_key(self, db_path):
        from . import linux_key
        active = self._active or {}
        if active.get("key"):
            return active["key"]
        r = linux_key.capture(db_path=str(db_path))
        if r.get("ok"):
            return r["key"]
        raise ValueError(r.get("error") or "自动取密钥失败")

    def qq_attach(self):
        try:
            key = self.auto_key((self._active or {}).get("path") or "")
        except Exception as exc:                              # noqa: BLE001
            return {"ok": False, "error": str(exc)}
        if self._active:
            self._active["key"] = key
        return {"ok": True, "pid": (self._processes() or [{}])[0].get("pid"),
                "account": self._account()}

    def qq_key(self, db_path):
        key = self.auto_key(db_path)
        return {"ok": True, "key": key, "account": self._account()}

    def qq_group_list(self):
        return []

    # ── 设置 / 动作 ─────────────────────────────────
    def settings_all(self):
        data = appsettings.settings_all()
        data["runtime"] = {"platform": "linux", "admin": False,
                           "frozen": bool(getattr(sys, "frozen", False)),
                           "exe": str(sys.executable),
                           "workdir": str(self._dir),
                           "index": str(self._index)}
        data["api"] = {"running": True, "port": 0, "url": "", "token": ""}
        return data

    def save_settings(self, patch=None):
        return appsettings.save(dict(patch or {}))

    def elevate(self):
        return {"ok": True, "already": True, "restarted": False}

    def actions(self):
        blocked = {"run", "status", "job", "do_action", "actions",
                   "settings_all", "save_settings"}
        return sorted(n for n in dir(self)
                      if not n.startswith("_") and n not in blocked
                      and callable(getattr(self, n, None)))

    def do_action(self, name, args=None, kwargs=None):
        name = str(name or "").strip()
        if not name or name.startswith("_") or name in {
                "do_action", "cancel", "settings_all", "save_settings"}:
            raise ValueError(f"不支持的动作：{name}")
        fn = getattr(self, name, None)
        if not callable(fn):
            raise ValueError(f"没有这个动作：{name}")
        return fn(*list(args or []), **dict(kwargs or {}))

    # ── 生命周期 ────────────────────────────────────
    def status(self):
        return self._status

    def ui_log(self, since=0.0):
        return []

    def _shutdown(self):
        self._cancel.set()
        proc = self._fts_proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:                                 # noqa: BLE001
                pass
