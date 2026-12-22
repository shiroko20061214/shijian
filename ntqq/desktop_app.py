"""Native dialogs and lifecycle for the offline desktop reader."""
import json
import os
import re
import time
import hashlib
import base64
import subprocess
import tempfile
import threading
import uuid
import sys
from contextlib import contextmanager, nullcontext
from pathlib import Path

import webview

from .runtime_setup import RuntimeManager, RuntimeSettings

from . import appsettings
from . import desktop_store as store
from . import desktop_windows as win
from . import desktop_connection as connection
from . import keyauto
from . import chats
from . import localprofile
from . import qlogo
from . import loginstate
from .desktop_gateway import Gateway
from . import desktop_ui
from .desktop_source import file_kind, json_records, sql_records, SourceBusy

UI = Path(__file__).parent / "ui"
ROOT = Path(__file__).resolve().parent.parent

# 从进度文字里抠 "1234 / 5000" 这种分数，用来算百分比
_FRACTION = re.compile(r"(\d[\d,]*)\s*/\s*(\d[\d,]*)")


def _iso(ts: float) -> str:
    """epoch → 2026-12-11T18:24:10Z（空值给空串）。"""
    if not ts:
        return ""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def interface():
    return desktop_ui.render(UI)


def _keylog(msg):
    """把取密钥过程写进日志，方便诊断打包版为何回退。"""
    import datetime
    import os
    import tempfile
    try:
        p = os.path.join(tempfile.gettempdir(), "shijian_key.log")
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}\n")
    except Exception:
        pass
    # 同时推给界面日志
    try:
        _push_ui_log("info", msg)
    except Exception:
        pass


_UI_LOG: list = []


def _push_ui_log(level: str, text: str):
    """把后端事件放进环形缓冲，前端轮询取走。"""
    import time as _t
    _UI_LOG.append({"t": _t.time(), "level": level, "text": str(text)})
    if len(_UI_LOG) > 800:
        del _UI_LOG[:len(_UI_LOG) - 800]


def drain_ui_log(since: float = 0.0) -> list[dict]:
    """取走 since 之后的后端日志（前端 1 秒轮询一次）。"""
    return [x for x in _UI_LOG if x["t"] > since]


def _pb_text(data, field):
    """从 protobuf 里取指定字段的文本（错误消息用）。"""
    from .qqclient import _walk
    for f, w, v in _walk(data or b""):
        if f == field and w == 2:
            return v.decode("utf-8", "replace")
    return ""


class Desktop(RuntimeSettings):
    def __init__(self, folder, qq_persist_dir=None):
        self._dir = Path(folder)
        self._qq_dir = Path(qq_persist_dir) if qq_persist_dir else self._dir
        self._qq_dir.mkdir(parents=True, exist_ok=True)
        self._runtimes = RuntimeManager()
        self._index = self._qq_dir / "messages.sqlite"
        self._qq_meta_path = self._qq_dir / "meta.json"
        self._window = None
        self._worker = threading.Lock()
        # ⚠️ 必须可重入：messages() 持锁时会调用 _attach_pictures，
        #    后者可能再次进入读路径。普通 Lock 会自锁死。
        self._reader = threading.RLock()
        self._cancel = threading.Event()
        self._closing = False
        self._status = ""
        self._source = ""
        self._selection = {}
        self._roots = []
        self._gateway = None
        self._source_path = None
        self._archive_handle = None
        self._session_keys = {}
        self._active_conv = None          # 当前会话的增量加载状态
        self._active = None               # {path, key, work}
        self._local_names = None          # {QQ: {nick, remark, sign}}
        self._local_names_stamp = None
        self._qq = None                   # 直连模式客户端
        self._qq_lock = threading.Lock()   # 串行化连接动作，避免并发起 node
        self._api_server = None           # 本地 HTTP API（可选）
        self._dep = None                  # node 下载器
        self._fts_proc = None             # 后台补索引的子进程（可被取消直接杀）
        # 结构化进度：界面进度条、HTTP API、MCP 读的都是这一份
        self._prog = {"phase": "", "cur": 0, "total": 0, "pct": None,
                      "at": 0.0, "started": 0.0}
        self._prog_lock = threading.Lock()
        self._cancel_at = 0.0

    def _reset_progress(self, phase=""):
        with self._prog_lock:
            self._prog = {"phase": phase, "cur": 0, "total": 0,
                          "pct": None, "at": time.time(),
                          "started": time.time() if phase else 0.0}

    def _set_status(self, value):
        """
        进度回调。既接纯文字，也接 {text, cur, total, pct}。

        纯文字里的 "1234 / 5000" 会被解析成百分比，这样各模块
        原来的进度文案不用改就能喂进度条。
        """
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
            m = _FRACTION.search(text)
            if m:
                cur = int(m.group(1).replace(",", ""))
                total = int(m.group(2).replace(",", ""))
                with self._prog_lock:
                    if total > 0 and 0 <= cur <= total:
                        self._prog.update(cur=cur, total=total,
                                          pct=round(100.0 * cur / total, 1))
                    self._prog["at"] = time.time()
        self._status = text
        # 进度文字同时进后端日志，界面能完整回溯
        if text:
            _push_ui_log("info", text)

    def _check(self):
        if self._cancel.is_set() or self._closing:
            raise InterruptedError("操作已取消。")

    @contextmanager
    def _job(self, title):
        # 取消后上一次操作可能还在收尾，给它一点时间退出
        if not self._worker.acquire(timeout=3.0):
            raise ValueError("请等待当前操作完成。")
        try:
            self._cancel.clear()
            from . import pictures
            pictures.reset_abort()          # 清掉上一次的截断标记
            self._check()
            self._status = title
            self._reset_progress(title)
            yield
        finally:
            self._status = ""
            self._reset_progress("")
            self._worker.release()

    def _shutdown(self):
        self.api_stop()
        self._runtimes.shutdown()
        self._closing = True
        self._cancel.set()
        with self._worker, self._reader:
            self._session_keys.clear()
            self._gateway = None
            if self._archive_handle:
                self._archive_handle.close()

    def status(self):
        return self._status

    def ui_log(self, since=0.0):
        """前端轮询取后端日志（进度、密钥、连接等）。"""
        return drain_ui_log(float(since or 0.0))

    def cancel(self):
        """
        立刻截断当前操作。

        三层同时下手，保证「点了就停」：
          1. 置取消位 —— 各循环里的 _check() 立刻抛 InterruptedError
          2. 关掉正在读的网络响应 —— 卡在 socket 里的下载立即异常退出
          3. 杀掉后台补索引的子进程 —— fts5 rebuild 在 C 层跑，
             进程内拦不住，只能连进程一起掐
        最后把窗口提到最前，让用户看见确实停了。
        """
        first = not self._cancel.is_set()
        self._cancel.set()
        if first:
            self._cancel_at = time.time()
        if not first:
            return {"stopped": True, "already": True,
                    "cancel_at": _iso(self._cancel_at)}
        _push_ui_log("warn", "已请求停止：正在截断当前操作")
        try:
            from . import pictures
            pictures.abort_streams()
        except Exception:                                     # noqa: BLE001
            pass
        proc = self._fts_proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                _push_ui_log("warn", "已终止后台索引进程")
            except Exception:                                 # noqa: BLE001
                pass
        self.bring_to_front()
        return {"stopped": True, "already": False,
                "cancel_at": _iso(self._cancel_at)}

    def bring_to_front(self):
        """把主窗口提到最前（取消时用，保证用户看到结果）。"""
        if sys.platform != "win32":
            return False
        try:
            import ctypes
            from ctypes import wintypes
        except Exception:                                     # noqa: BLE001
            return False
        try:
            user32 = ctypes.windll.user32
            pid = os.getpid()
            found = []
            CB = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

            def _cb(hwnd, _lparam):
                p = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
                if p.value == pid and user32.IsWindowVisible(hwnd):
                    found.append(hwnd)
                return True

            cb = CB(_cb)
            user32.EnumWindows(cb, 0)
            if not found:
                return False
            hwnd = found[0]
            user32.ShowWindow(hwnd, 9)                       # SW_RESTORE
            user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0003)  # TOPMOST
            user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, 0x0003)  # NOTOPMOST
            user32.SetForegroundWindow(hwnd)
            return True
        except Exception:                                     # noqa: BLE001
            return False

    def job(self):
        """
        当前任务的结构化进度。

        界面轮询它画进度条，HTTP API `/job` 和 MCP `shijian_job`
        读的也是它——三处看到的百分比完全一致。
        """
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

    def cancel_receipt(self):
        """给 API/MCP 的取消回执：区分「没收到」和「收到了但没生效」。"""
        r = self.cancel()
        r["accepted"] = True
        r["cancel_requested_at"] = (_iso(self._cancel_at)
                                    if self._cancel.is_set() else None)
        return r

    # ── 平台信息（供前端动态适配 macOS / Windows 文案与 MCP 配置）──
    def platform_info(self):
        import platform as _plat
        from .appdirs import app_dir
        is_mac = sys.platform == "darwin"
        arch = _plat.machine() or "x64"
        label = f"macOS ({arch})" if is_mac else "Windows x64"
        root = Path(getattr(sys, "_MEIPASS", ROOT))
        if getattr(sys, "frozen", False):
            cmd, args = str(Path(sys.executable)), ["--mcp"]
        elif sys.platform == "win32":
            cmd, args = str(root / "dist" / "Shijian-Plus.exe"), ["--mcp"]
        else:
            cmd, args = str(Path(sys.executable)), [str(root / "desktop_main.py"), "--mcp"]
        return {
            "platform": sys.platform,
            "is_macos": is_mac,
            "arch": arch,
            "label": label,
            "app_dir": str(app_dir()),
            "mcp_command": cmd,
            "mcp_args": args,
        }

    # ── 权限 ────────────────────────────────────────
    def elevated(self):
        return bool(win.is_admin())

    def elevate(self):
        """
        以管理员身份重启自己。

        典型场景：把索引放在受保护目录、或文件被别的账户占着，
        写入时 [WinError 5] 拒绝访问。提权后旧进程自己退出。
        """
        if win.is_admin():
            return {"ok": True, "already": True, "restarted": False}
        if sys.platform != "win32":
            return {"ok": False, "error": "macOS 下无需通过 UAC 提权重启。"}
        if self._window is None:
            # 无界面进程（API / MCP）里重启自己没意义，别弹 UAC
            return {"ok": False,
                    "error": "提权只在主界面可用，请在设置里点「以管理员身份重启」。"}
        if getattr(sys, "frozen", False):
            target, argv = sys.executable, list(sys.argv[1:])
        else:
            target = sys.executable
            argv = [str(Path(sys.argv[0]).resolve())] + list(sys.argv[1:])
        cmdline = subprocess.list2cmdline(argv)
        try:
            import ctypes
            rc = ctypes.windll.shell32.ShellExecuteW(
                None, "runas", target, cmdline,
                str(Path.cwd()), 1)
        except Exception as exc:                              # noqa: BLE001
            return {"ok": False, "error": f"提权失败：{exc}"}
        if int(rc) <= 32:
            # 32 = 用户点了「否」，5 = 被策略拦下
            return {"ok": False, "error": f"提权被拒绝（ShellExecute={int(rc)}）"}

        def quit_soon():
            time.sleep(1.2)
            try:
                self._shutdown()
            finally:
                w = self._window
                if w is not None:
                    try:
                        w.destroy()
                    except Exception:                          # noqa: BLE001
                        pass

        threading.Thread(target=quit_soon, name="elevate-quit",
                         daemon=True).start()
        _push_ui_log("info", "已请求管理员权限，正在重启…")
        return {"ok": True, "restarted": True}

    # ── 设置（界面 / API / MCP 共用）───────────────
    def settings_all(self):
        """四组设置 + 运行状态，一次拿全。"""
        data = appsettings.settings_all()
        data["runtime"] = {
            "admin": win.is_admin(),
            "frozen": bool(getattr(sys, "frozen", False)),
            "exe": str(sys.executable),
            "workdir": str(self._dir),
            "index": str(self._index),
        }
        api = self._api_server
        data["api"].update({
            "running": api is not None,
            "url": api.url if api else "",
            "token": api.token if api else "",
        })
        return data

    def save_settings(self, patch=None):
        """写设置。图片组沿用原来的校验，其余组由 appsettings 管。"""
        patch = dict(patch or {})
        data = appsettings.save(patch)
        api = patch.get("api") or {}
        # 只有 GUI 进程才真的去起/停监听；API/MCP 进程里改设置只落盘，
        # 免得在后台进程里又开一个 HTTP 服务。
        if api and self._window is not None:
            if "enabled" in api:
                self.api_toggle(bool(api["enabled"]))
            elif "port" in api and self._api_server:
                self.api_stop()
                self.api_start(api["port"])
        data["runtime"] = {"admin": win.is_admin()}
        api_now = self._api_server
        data["api"].update({"running": api_now is not None,
                            "url": api_now.url if api_now else "",
                            "token": api_now.token if api_now else ""})
        return data


    def do_action(self, name, args=None, kwargs=None):
        """
        通用动作入口：让 API / MCP 能调到界面的任何操作。

        只挡三个会把进程搞死的名字（改名、退出、自带主循环）。
        """
        name = str(name or "").strip()
        blocked = {"_shutdown", "run", "status", "job", "do_action",
                   "save_settings", "settings_all"}
        if not name or name.startswith("_") or name in blocked:
            raise ValueError(f"不支持的动作：{name}")
        fn = getattr(self, name, None)
        if not callable(fn):
            raise ValueError(f"没有这个动作：{name}")
        args = list(args or [])
        kwargs = dict(kwargs or {})
        return fn(*args, **kwargs)

    def actions(self):
        """列出可调用的动作（给接口文档用）。"""
        out = []
        for name in dir(self):
            if name.startswith("_") or name in {"run", "status", "job"}:
                continue
            fn = getattr(self, name, None)
            if callable(fn) and not isinstance(fn, type):
                out.append(name)
        return sorted(out)

    def detect(self):
        data = win.find_stores(self._roots + win.roots())
        for d in data:
            self._selection[d["path"]] = Path(d["path"])
            # 附上登录状态，界面直接显示「登录中 / 15 天前」
            st = loginstate.activity(d["path"])
            d["login_age"] = st["age"]
            d["login_active"] = st["active"]
            if not d.get("account"):
                d["account"] = st["account"]
        # 顺便后台预热图片索引（3.6 万个文件，首次约 3 秒）
        self._warm_pictures(data)
        return {"processes": win.instances(), "stores": data}

    def _warm_pictures(self, stores):
        """后台扫描图片索引，避免第一次翻消息时卡 3 秒。"""
        if getattr(self, "_pic_warm", False) or not stores:
            return
        self._pic_warm = True

        def work():
            try:
                from . import pictures
                # nt_msg.db 在 .../nt_qq/nt_db/ 下，上两级就是 nt_qq
                p = Path(stores[0]["path"])
                root = p.parent.parent
                if root.name != "nt_qq":
                    return
                idx = pictures.PictureIndex(root)
                st = idx.scan()
                if st.get("hashes"):
                    self._picidx = idx
                    self._ntqq_root = root
            except Exception:                             # noqa: BLE001
                pass

        threading.Thread(target=work, name="pic-warm", daemon=True).start()

    # ── HTTP API ────────────────────────────────────
    def api_status(self):
        """API 运行状态 + 连接信息。"""
        from . import api as apimod
        info = apimod.load_token()
        srv = self._api_server
        return {
            "running": srv is not None,
            "url": srv.url if srv else "",
            "token": srv.token if srv else info.get("token", ""),
            "port": srv.port if srv else info.get("port", 0),
            "info_file": str(apimod.token_path()),
        }

    def api_start(self, port=None):
        """开启本地 HTTP API。"""
        from . import api as apimod
        if self._api_server:
            return self.api_status()
        p = int(port or apimod.DEFAULT_PORT)
        # 端口占用就顺延
        for i in range(20):
            try:
                self._api_server = apimod.ApiServer(p + i)
                self._api_server.start()
                _push_ui_log("info", f"HTTP API 已启动: {self._api_server.url}")
                break
            except OSError:
                continue
        return self.api_status()

    def api_stop(self):
        """关闭 HTTP API。"""
        if self._api_server:
            try:
                self._api_server.stop()
            except Exception:                                 # noqa: BLE001
                pass
            self._api_server = None
            _push_ui_log("info", "HTTP API 已停止")
        return self.api_status()

    def api_toggle(self, on):
        """按开关启停。"""
        return self.api_start() if on else self.api_stop()

    def api_handoff(self):
        """
        一键交接：确保 API 在跑，返回一段给 AI 的极短提示词。

        前端负责复制到剪贴板。提示词只含：
          · 应用名与「正在运行」
          · 文档路径（超级完整的使用文档 + AI 接口文档）
          · API 地址与 token
          · MCP 配置
        """
        import os
        from . import api as apimod

        # 1. 确保 API 已启动
        if not self._api_server:
            self.api_start()
        st = self.api_status()
        url = st.get("url") or f"http://127.0.0.1:{apimod.DEFAULT_PORT}"
        token = st.get("token") or ""

        # 2. 把文档落到用户本机的持久目录（_MEIPASS 是临时目录，关掉就没了）
        import sys
        root = Path(__file__).resolve().parent.parent
        meipass = getattr(sys, "_MEIPASS", None)
        doc_src = None
        for base in ([Path(meipass)] if meipass else []) + [root]:
            p = base / "docs" / "AI_API.md"
            if p.is_file():
                doc_src = p
                break

        # 用户数据目录（持久，重启也在）
        try:
            from . import api as _apimod
            docs_dir = _apimod.app_dir() / "docs"
        except Exception:                                     # noqa: BLE001
            docs_dir = Path(tempfile.gettempdir()) / "Shijian" / "docs"
        ai_doc = docs_dir / "AI_API.md"
        if doc_src and doc_src.is_file():
            try:
                docs_dir.mkdir(parents=True, exist_ok=True)
                need = (not ai_doc.is_file()
                        or ai_doc.stat().st_size != doc_src.stat().st_size)
                if need:
                    import shutil
                    shutil.copy2(doc_src, ai_doc)
            except OSError:
                pass
        if not ai_doc.is_file() and doc_src:
            ai_doc = doc_src      # 复制失败就退回源路径

        # 3. 当前程序入口的真实路径（每台机器不一样，运行时取）
        plus = desktop_ui.has_plus(UI)
        if getattr(sys, "frozen", False):
            exe = Path(sys.executable)
            mcp_args = ["--mcp"]
        elif sys.platform == "win32":
            exe = root / "dist" / "Shijian-Plus.exe"
            mcp_args = ["--mcp"]
        else:
            exe = Path(sys.executable)
            mcp_args = [str(root / "desktop_main.py"), "--mcp"]

        lines = [
            f"本机有一个「拾笺{' Plus' if plus else ''}」(Shijian) 应用正在运行，"
            "它能读取本机 QQ 的加密聊天记录"
            + ("，以及微信 4.x 的本地数据库。" if plus else "。"),
            "",
            "完整使用文档（先读它）：",
            f"  {ai_doc}",
            "",
            f"程序位置：{exe}",
            "",
            f"HTTP API（已开启，仅回环）：{url}",
            f"  鉴权头：Authorization: Bearer {token}",
            f"  GET /health 探活；GET / 列出全部端点",
            f"  常用：GET /qq/groups → 实时群列表",
            f"       POST /open {{path,conv}} → 打开会话",
            f"       GET /messages?q=关键词 → 搜索",
            f"       GET /job → 当前进度；GET /settings → 全部设置",
            f"       POST /settings / POST /action → 改任何设置、做任何操作",
        ]
        if plus:
            wx_tip = ("微信 4.x（需要微信已登录或已缓存密钥）："
                      if sys.platform == "darwin"
                      else "微信 4.x（需要微信已登录，并以管理员身份运行）：")
            lines += [
                "",
                wx_tip,
                f"  GET  /wx/accounts → 账号 / db_storage",
                f"  POST /wx/open {{db_dir?}} → 解密、建索引",
                f"  GET  /wx/chats → 微信会话",
                f"  GET  /wx/messages?conv=&q=&cursor= → 消息 / 搜索",
                f"  POST /wx/export {{conv, fmt, out}} → 导出 jsonl/csv/txt/html",
                f"  GET  /wx/job → 进度；POST /wx/cancel → 取消",
            ]
        lines += [
            "",
            "MCP（AI 客户端可直接接入）：",
            "  " + json.dumps({"mcpServers": {"shijian": {"command": str(exe), "args": mcp_args}}}, ensure_ascii=False),
            "",
            "MCP 工具：sources / open / chats / search / messages / export / "
            "qq_status / qq_groups / qq_key / pictures / job / settings / "
            "actions / action / elevate / picture_download / cancel"
            + (" / wechat_accounts / wechat_open / wechat_chats / "
               "wechat_messages / wechat_export" if plus else ""),
            "注意：联网下载图片很慢（每张 2~15 秒），用 /job 或 shijian_job 看进度。",
        ]
        return {"text": "\n".join(lines), "url": url, "token": token,
                "running": bool(self._api_server)}


    # ── 依赖检测与安装 ──────────────────────────────
    def dep_status(self):
        """
        依赖状态：native 文件、node、Python。

        Python 已内置在 exe 里，不需要装；
        只有 node 在载入模块 时需要。

        安装走 RuntimeManager（SHA256 校验 + 原子替换），
        与设置页共用同一套逻辑。
        """
        from . import nativebundle, nodedl
        nb = nativebundle.status()
        usable = nodedl.find_node() or ""
        try:
            rt = self._runtimes.status(refresh=True)
        except Exception:                                     # noqa: BLE001
            rt = {}
        node_rt = rt.get("node") or {}
        return {
            "native": nb,
            "node": {
                "usable": usable,
                "installed": bool(node_rt.get("ready")),
                "system": (node_rt.get("system") or {}).get("path", ""),
                "version": node_rt.get("version", ""),
                "phase": node_rt.get("phase", ""),
                "error": node_rt.get("error", ""),
            },
            "node_ok": bool(usable),
            "python_ok": True,
            "python_version": sys.version.split()[0],
            "needs_install": not usable,
            "ready": bool(nb["found"]) and bool(usable),
        }

    def dep_install_node(self):
        """
        安装 Node.js（走 RuntimeManager，约 39 MB，SHA256 校验）。

        解压到 %LOCALAPPDATA%\\Shijian\\Runtimes，
        不写注册表、不要管理员权限、不动 PATH。
        """
        with self._job("正在下载 Node.js…"):
            self._runtimes.start("node")
            # 轮询到结束（可被取消）
            while True:
                self._check()
                st = self._runtimes.status().get("node") or {}
                if not st.get("busy"):
                    break
                self._set_status(f"{st.get('phase') or '安装中'} "
                                 f"{st.get('percent') or 0}%")
                time.sleep(0.3)
            st = self._runtimes.status().get("node") or {}
            if st.get("error"):
                raise ValueError(st["error"])
            if not st.get("ready"):
                raise ValueError("安装未完成")
            from . import nodedl
            return {"ok": True, "path": nodedl.find_node() or "",
                    "version": st.get("version", "")}

    def dep_node_progress(self):
        """安装进度（供前端轮询）。"""
        try:
            st = self._runtimes.status().get("node") or {}
        except Exception:                                     # noqa: BLE001
            return {"done": True, "msg": "", "pct": -1}
        return {
            "done": not st.get("busy"),
            "msg": f"{st.get('phase') or ''} {st.get('percent') or 0}%".strip(),
            "pct": float(st.get("percent") or 0),
            "error": st.get("error", ""),
        }

    # ── 聊天图片偏好 ────────────────────────────────
    def picture_prefs(self):
        """读图片设置（联网开关、大小上限等）。"""
        from . import pictures
        return {"prefs": pictures.load_prefs(),
                "path": str(pictures.prefs_path())}

    def set_picture_prefs(self, patch=None):
        """改图片设置，立即落盘。"""
        from . import pictures
        return {"prefs": pictures.save_prefs(patch or {})}

    def picture_stats(self):
        """本地图片缓存统计（Pic + Emoji）。"""
        from . import pictures
        root = getattr(self, "_ntqq_root", None) or self._guess_ntqq_root()
        if not root:
            return {"exists": False, "reason": "未定位到 QQ 数据目录"}
        idx = pictures.PictureIndex(root)
        st = idx.scan()
        st["prefs"] = pictures.load_prefs()
        return st

    def _guess_ntqq_root(self):
        """从当前打开的库路径反推 nt_qq 根目录。"""
        try:
            sel = getattr(self, "_selection", {}) or {}
            for p in sel.values():
                p = Path(p)
                # .../nt_qq/nt_db/nt_msg.db → nt_qq
                for parent in p.parents:
                    if parent.name == "nt_qq":
                        return parent
        except Exception:                                     # noqa: BLE001
            pass
        return None


    # ── 微信 4.x 页面 ─────────────────────────────
    def _wx4(self):
        if getattr(self, "_wx4_core", None) is None:
            from .wechat4_core import WeChat4Core
            self._wx4_core = WeChat4Core()
        return self._wx4_core

    def wx_detect(self):
        return self._wx4().detect()

    def wx_open(self, db_dir=None):
        return self._wx4().open(db_dir)

    def wx_resume(self, db_dir=None, sync=True):
        return self._wx4().resume(db_dir, sync=bool(sync))

    def wx_open_smart(self, db_dir=None, mode="auto"):
        return self._wx4().open_smart(db_dir, mode=mode)

    def wx_sync(self, db_dir=None, force=False, allow_default=False):
        return self._wx4().sync_incremental(db_dir, force=bool(force), allow_default=bool(allow_default))

    def wx_chats(self):
        return self._wx4().chats()

    def wx_messages(self, conv, q="", cursor=None):
        return self._wx4().messages(conv, q, cursor)

    def wx_job(self):
        return self._wx4().job()

    def wx_cancel(self):
        return self._wx4().cancel()

    def wx_export_to(self, conv, fmt="jsonl", out=""):
        """无窗口导出（HTTP API / MCP 用）。"""
        if not out:
            raise ValueError("需要输出路径 out")
        return self._wx4().export(conv, fmt, out)

    def wx_export(self, conv, fmt="jsonl"):
        if not self._window:
            raise ValueError("需要在窗口里导出。")
        is_txt = (fmt or "").lower() == "txt"
        sel = self._window.create_file_dialog(
            webview.FileDialog.SAVE,
            save_filename="wechat.txt" if is_txt else "wechat.jsonl",
            file_types=(("TXT (*.txt)", "所有文件 (*.*)") if is_txt
                        else ("JSONL (*.jsonl)", "所有文件 (*.*)")))
        if not sel:
            return None
        out = sel if isinstance(sel, str) else sel[0]
        return self._wx4().export(conv, fmt, out)

    # ── 直连模式：自写加载器 + 管道 ──
    def qq_status(self):
        """直连模式状态：native 文件、QQ 进程、是否已连接。"""
        if sys.platform == "darwin":
            return {
                "ok": False,
                "platform": "darwin",
                "attached": False,
                "qq_pids": [p["pid"] for p in win.instances()],
                "error": "macOS 暂不支持 Windows DLL 直连；请使用协议端（NapCat/LLOneBot）、本地密钥缓存或打开已导出档案。",
            }
        from . import qqclient, qqhook
        info = qqclient.describe()
        try:
            info["qq_pids"] = qqhook.qq_pids()
        except Exception:                                     # noqa: BLE001
            info["qq_pids"] = []
        info["attached"] = bool(getattr(self, "_qq", None) and
                                self._qq.connected)
        if self._qq and self._qq.connected:
            info["account"] = self._qq.account_uin
        return info

    def qq_attach(self):
        """
        直连：把模块载入 QQ 并连管道。

        连接 QQ 并直连管道取密钥（唯一路径）。
        """
        from . import qqclient

        with self._job("正在连接 QQ…"):
            if not self._qq:
                self._qq = qqclient.QQClient(verbose=False)
            r = self._qq.attach(reset=True)
            if r.get("ok"):
                self._set_status(f"已连接 QQ {self._qq.account_uin}")
            return r

    def qq_key(self, db_path):
        """直连取数据库密钥（OIDB 3294/2），约 0.1 秒。"""
        from . import qqclient

        with self._job("正在向 QQ 请求数据库密钥…"):
            if not self._qq or not self._qq.connected:
                self._qq = qqclient.QQClient(verbose=False)
                a = self._qq.attach(reset=True)
                if not a.get("ok"):
                    raise ValueError(a.get("error") or "无法连接 QQ")
            r = self._qq.db_key(str(db_path))
            if not r.get("ok"):
                raise ValueError(r.get("error") or "请求密钥失败")
            if not r.get("db_key"):
                raise ValueError(f"接口未返回密钥（error_code={r.get('error_code')}）")
            return {"key": r["db_key"], "account": self._qq.account_uin,
                    "db_salt": r.get("db_salt", "")}

    def qq_call(self, service_cmd, body_hex="", uin=""):
        """直连调用任意 OIDB：serviceCmd + 完整 body（hex）。"""
        from . import qqclient

        with self._job(f"正在调用 {service_cmd}…"):
            if not self._qq or not self._qq.connected:
                raise ValueError("尚未连接 QQ，请先点「连接 QQ」")
            body = bytes.fromhex(body_hex or "")
            r = self._qq.call_raw(service_cmd, body, uin or None)
            if not r.get("ok"):
                raise ValueError(r.get("error") or "调用失败")
            return {"status": r.get("status"), "error_code": r.get("error_code"),
                    "bodyHex": r.get("bodyHex"), "innerHex":
                    (r.get("inner") or b"").hex()}

    def _qq_ready(self):
        """确保已连接；未连接则自动附加（带互斥，避免并发连接）。"""
        from . import qqclient
        with self._qq_lock:
            if self._qq and self._qq.connected:
                return self._qq
            self._qq = qqclient.QQClient(verbose=False)
            a = self._qq.attach(reset=True)
            if not a.get("ok"):
                self._qq = None
                raise ValueError(a.get("error") or "无法连接 QQ")
            return self._qq

    def qq_group_list(self):
        """实时群列表（含名称、人数）。"""
        with self._job("正在拉取群列表…"):
            c = self._qq_ready()
            return c.group_list()

    def qq_group_members(self, group_uin):
        """群成员列表。"""
        with self._job("正在拉取群成员…"):
            c = self._qq_ready()
            return c.group_members(int(group_uin))

    def qq_send_group(self, group_uin, text):
        """发送群文本消息。"""
        with self._job("正在发送消息…"):
            c = self._qq_ready()
            r = c.send_group_msg(int(group_uin), str(text))
            if not r.get("ok"):
                raise ValueError(r.get("error") or "发送失败")
            return {"success": r.get("success"),
                    "error_code": r.get("error_code"),
                    "error_text": r.get("error_text"),
                    "message_id": r.get("message_id")}

    def qq_kick(self, group_uin, target_uid, reject_add=False, reason=""):
        """踢出群成员。"""
        with self._job("正在移出成员…"):
            c = self._qq_ready()
            r = c.kick_member(int(group_uin), str(target_uid),
                              bool(reject_add), str(reason))
            if not r.get("ok"):
                raise ValueError(r.get("error") or "操作失败")
            body = r.get("inner") or b""
            return {"error_code": r.get("error_code"),
                    "error_text": _pb_text(body, 2)}

    def qq_mute(self, group_uin, target_uid, duration=600):
        """禁言成员（duration 秒，0=解除）。"""
        with self._job("正在设置禁言…"):
            c = self._qq_ready()
            r = c.mute_member(int(group_uin), str(target_uid), int(duration))
            if not r.get("ok"):
                raise ValueError(r.get("error") or "操作失败")
            body = r.get("inner") or b""
            return {"error_code": r.get("error_code"),
                    "error_text": _pb_text(body, 2)}

    def qq_set_card(self, group_uin, target_uid, name):
        """修改群名片。"""
        with self._job("正在修改名片…"):
            c = self._qq_ready()
            r = c.set_member_card(int(group_uin), str(target_uid), str(name))
            if not r.get("ok"):
                raise ValueError(r.get("error") or "操作失败")
            body = r.get("inner") or b""
            return {"error_code": r.get("error_code"),
                    "error_text": _pb_text(body, 2)}


    def accounts(self):
        """列出本机所有账号及其登录状态。"""
        return loginstate.all_accounts(self._roots + win.roots())

    def login_check(self, db_path):
        """
        判断某个库现在能不能取到密钥。

        只有登录中的账号，其数据库才被 QQ 打开过、密钥才在内存里。
        """
        return loginstate.check(str(db_path))

    def add_root(self):
        sel = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        if not sel:
            return None
        self._roots.append(Path(sel[0]))
        return self.detect()

    def launch_qq(self):
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-a", "QQ"])
            return True
        exe = win.qq_path()
        if not exe:
            sel = self._window.create_file_dialog(webview.FileDialog.OPEN, file_types=("QQ 客户端 (*.exe)",))
            if not sel:
                return None
            exe = sel[0]
        if Path(exe).name.casefold() != "qq.exe":
            raise ValueError("请选择 QQ 安装目录中的 QQ.exe。")
        subprocess.Popen([exe], cwd=str(Path(exe).parent))
        return True

    def pick_file(self):
        sel = self._window.create_file_dialog(webview.FileDialog.OPEN,
              file_types=("聊天记录 (*.db;*.sqlite;*.sqlite3;*.jsonl;*.ndjson;*.sjdb)", "所有文件 (*.*)"))
        if not sel:
            return None
        path = Path(sel[0])
        self._selection[str(path)] = path
        return self.describe(str(path))

    def describe(self, key):
        path = self._selection[key]
        return {"path":str(path), "name":path.name, "encrypted":file_kind(path) in ("ntqq","cipher")}

    def _publish(self, staging, owned):
        """
        用 staging 顶替已有的索引文件。

        ⚠️ Windows 上目标文件只要还被别人打开着，os.replace 就会抛
           [WinError 5] 拒绝访问——不是权限不够，而是句柄没放。
           sqlite 连接、上一次的 webview 读句柄都可能残留，所以这里
           退避重试；最后还是不行才先删再换，并把错误讲清楚。
        """
        import gc

        last = None
        for i in range(12):
            try:
                os.replace(staging, owned)
                return True
            except PermissionError as exc:
                last = exc
                gc.collect()
                time.sleep(0.15 * (1 + (i % 4)))
        try:
            owned.unlink(missing_ok=True)
            os.replace(staging, owned)
            return True
        except OSError:
            hint = (f"索引文件被占用，无法替换：{owned}\n"
                    "请关掉其它拾笺窗口后重试；"
                    "若仍失败，到「设置 → 运行权限」点「以管理员身份重启」。")
            raise PermissionError(hint) from last

    def _load_qq_meta(self) -> dict:
        try:
            data = json.loads(self._qq_meta_path.read_text("utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_qq_meta(self, source: str, source_path) -> None:
        payload = {
            "source": str(source or ""),
            "source_path": str(source_path or ""),
            "updated_at": int(time.time()),
        }
        tmp = self._qq_meta_path.with_suffix(".json.tmp")
        try:
            self._qq_dir.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), "utf-8")
            os.replace(tmp, self._qq_meta_path)
        except OSError:
            tmp.unlink(missing_ok=True)

    def qq_resume(self):
        """快速恢复上次已持久化的 QQ 索引，避免每次重启重新解密建库。"""
        with self._reader:
            if not self._index.is_file():
                return {"resumed": False, "reason": "no_index"}
            try:
                info = store.describe_index(self._index)
            except Exception:                                 # noqa: BLE001
                return {"resumed": False, "reason": "corrupt_index"}
            if not info.get("messages") and not info.get("chats"):
                return {"resumed": False, "reason": "empty_index"}
            meta = self._load_qq_meta()
            src = meta.get("source") or "QQ 缓存记录"
            src_path = meta.get("source_path") or ""
            self._source = src
            self._source_path = src_path or None
            return dict(info, resumed=True, source=src, source_path=src_path, fts_ready=True)

    def _import(self, rows, title, source=None, in_job=False, fast=False):
        self._qq_dir.mkdir(parents=True, exist_ok=True)
        staging = self._qq_dir / (uuid.uuid4().hex + ".building")
        try:
            with (nullcontext() if in_job else self._job("准备导入…")):
                with closing_iterator(rows):
                    store.build_index(staging, rows, self._set_status,
                                      self._check, fast=fast)
                info = store.describe_index(staging)
                self._check()
                with self._reader:
                    owned = self._qq_dir / "messages.sqlite"
                    self._publish(staging, owned)
                    if self._archive_handle:
                        self._archive_handle.close()
                        self._archive_handle = None
                    self._index = owned
                    self._source, self._source_path = title, source
                    self._save_qq_meta(title, source)
                # fast 模式：全文索引丢到后台补，界面立刻可用
                if fast:
                    self._spawn_fts(owned)
                return dict(info, source=title, fts_ready=not fast)
        finally:
            staging.unlink(missing_ok=True)

    def _spawn_fts(self, index_path):
        """
        后台补建索引（不阻塞界面）。

        ⚠️ 必须延迟启动：导入刚替换完文件，主线程马上要读第一页，
           后台立刻写会抢文件锁，把 0.7 秒的加载拖成 15 秒。

        ⚠️ 必须用子进程：fts5 trigram rebuild 在 C 层跑，占着 GIL，
           进程内既打断不了也挡不住界面卡顿。子进程可以一键 terminate。
        """
        def work():
            for _ in range(40):                 # 约 4 秒，每秒看一次取消
                if self._cancel.is_set():
                    return
                time.sleep(0.1)
            if self._cancel.is_set():
                return
            try:
                if getattr(sys, "frozen", False):
                    cmd = [sys.executable, "--fts", str(index_path)]
                else:
                    cmd = [sys.executable, str(ROOT / "desktop_main.py"),
                           "--fts", str(index_path)]
                popen_kw = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
                if sys.platform == "win32":
                    popen_kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                self._fts_proc = subprocess.Popen(cmd, **popen_kw)
                code = self._fts_proc.wait()
                if self._cancel.is_set():
                    self._set_status("已停止（全文索引没建完，搜索会慢一些）")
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

    def import_file(self, key, password):
        path = self._selection[key]
        if path.suffix.lower() == ".sjdb":
            with self._job("正在打开索引档案…"):
                self._qq_dir.mkdir(parents=True, exist_ok=True)
                staging = self._qq_dir / (uuid.uuid4().hex + ".building")
                try:
                    store.copy_archive(path, staging, self._set_status, self._check)
                    info = store.describe_index(staging)
                    self._check()
                    with self._reader:
                        owned = self._qq_dir / "messages.sqlite"
                        self._publish(staging, owned)
                        self._index = owned
                        self._source_path = path.resolve()
                        self._active_conv = None
                        self._source = path.name
                        self._save_qq_meta(self._source, self._source_path)
                        if self._archive_handle:
                            self._archive_handle.close()
                            self._archive_handle = None
                    return dict(info, source=path.name)
                finally:
                    staging.unlink(missing_ok=True)
        return self._read_file(path, password)

    def _offer_chats(self, path, key):
        """
        取到密钥后列出群，交给前端让用户挑。

        ⚠️ 这一步**不能碰 nt_msg.db（4.6 GB）**：
           列群名只需要同目录的 group_info.db（26 MB），
           剥头大库会让用户干等半分钟，白白卡在"读取群列表"。
           消息库等用户选中具体群时再剥头。
        """
        try:
            self._set_status("正在读取群资料…")
            items = chats.list_conversations(
                str(path), key, db_dir=os.path.dirname(str(path)),
                progress=self._set_status)

            # 私聊：需要先把 profile_info.db 的昵称读出来（失败就用 QQ 号）
            names = {}
            try:
                db = localprofile.locate(str(path))
                if db:
                    stamp = (db, key, os.path.getmtime(db))
                    if getattr(self, "_local_names_stamp", None) != stamp:
                        self._local_names = localprofile.load(
                            db, key, self._set_status)
                        self._local_names_stamp = stamp
                    names = self._local_names or {}
            except Exception:                                 # noqa: BLE001
                names = {}
            self._check()
            # 私聊列表要读 c2c 表，必须先有剥头副本；首次会建立缓存
            work = chats.work_path_for(str(path))
            try:
                need = Path(path).stat().st_size - chats.HEADER_SIZE
                if not Path(work).is_file() or Path(work).stat().st_size < need * 0.99:
                    self._set_status("首次读取私聊，正在建立消息缓存（约 1 分钟）…")
                    work = chats.ensure_work(str(path), progress=self._set_status,
                                             stop=self._check, pause=0.004)
            except Exception:
                pass
            _p = Path(path)
            _acc = (_p.parents[2].name
                    if _p.parent.name == "nt_db" and _p.parent.parent.name == "nt_qq"
                    else "")
            private = chats.list_private(
                work, key, names=names, account=_acc,
                progress=self._set_status) if Path(work).is_file() else []
            items = private + items

            # 记住路径与密钥；work 副本推迟到真正读取时再建
            self._active = {"path": str(path), "key": key, "work": None}

            self._check()
            return {"step": "choose", "chats": items, "source": str(path),
                    "note": (f"共 {len(items)} 个会话（{len(private)} 个私聊），"
                             "选择要查看或导出的那个。")}
        except SourceBusy:
            return {"step": "busy",
                    "reason": "已取得此库密钥，但 QQ 正独占数据库文件。"
                              "请关闭提示后重试，或从托盘退出 QQ。"}
        except Exception as exc:                              # noqa: BLE001
            self._set_status(f"列表读取失败：{exc}")
            return None

    def _ensure_active_work(self):
        """
        按需建立消息库的剥头副本。

        ⚠️ 只有用户真正点了某个群才会走到这里。
           取密钥、列群列表都不复制大库。
           首次复制 4.6 GB 时限速进行（约 60~90 秒），避免把 QQ 拖卡死。
        """
        active = getattr(self, "_active", None)
        if not active:
            raise ValueError("请先打开消息库并取得密钥。")
        if not active.get("work"):
            active["work"] = chats.ensure_work(
                active["path"],
                progress=self._set_status,
                stop=self._check,
                pause=0.004)
        return active

    def load_conversation(self, kind, cid, limit=3000):
        """
        加载选中的会话：先给第一批让界面立刻能用，剩余在后台继续追加。

        会顺便用本机 profile_info.db 补全缺失昵称（相当于"在线昵称"）。
        """
        with self._job("正在读取会话…"):
            self._check()
            active = self._ensure_active_work()
            title = f"{'群' if kind == 'group' else 'QQ'} {cid}"

            self._active_conv = {"kind": kind, "cid": str(cid), "title": title,
                                 "loaded": 0, "pending": 0}

            rows = chats.iter_conversation(
                active["work"], active["key"], kind, str(cid),
                progress=self._set_status, stop=self._check,
                limit=limit or None)
            archive = self._import(rows, title, Path(active["path"]),
                                   in_job=True, fast=True)

            # ── 用本机资料库补全昵称（一次加载，缓存在内存里）
            self._fill_names(active)

            total = chats.count_of(chats.open_work(active["work"], active["key"]),
                                   kind, str(cid))
            loaded = archive.get("messages", 0)
            self._active_conv["loaded"] = loaded
            self._active_conv["pending"] = max(0, total - loaded)

            archive["pending"] = self._active_conv["pending"]
            archive["loaded"] = loaded
            archive["total"] = total
            if self._active_conv["pending"]:
                archive["note"] = f"已显示最近 {loaded:,} 条，正在后台加载剩余 {self._active_conv['pending']:,} 条…"
            else:
                archive["note"] = f"已加载全部 {loaded:,} 条"
            return archive

    def _fill_names(self, active):
        """
        用 profile_info.db 补全昵称；失败静默跳过。

        跨主机关怀：
          · 资料库位置靠 localprofile.locate() 多路探测，不写死路径
          · 缓存按「资料库路径 + dbKey 指纹」区分，
            切换账号或换库时会重新加载，不会沿用上一个库的昵称
          · 找不到 profile_info.db 时直接跳过，不报错
        """
        try:
            db = localprofile.locate(active["path"])
            if not db:
                self._set_status("未找到本机资料库，跳过昵称补全")
                return

            stamp = (db, active["key"], os.path.getmtime(db))
            if self._local_names_stamp != stamp:
                self._set_status("正在读取本机资料库（昵称）…")
                self._local_names = localprofile.load(db, active["key"],
                                                      self._set_status)
                self._local_names_stamp = stamp

            if self._local_names:
                n = localprofile.apply_to_index(
                    str(self._index), self._local_names,
                    self._set_status, self._check)
                if n:
                    self._set_status(f"已补全 {n} 条昵称")
        except Exception:                                     # noqa: BLE001
            pass

    def load_more(self, count=5000):
        """
        继续加载上一批之前更早的消息，追加到索引里。

        返回 {"loaded": 累计, "pending": 剩余, "chats":..., "types":..., "messages":...}
        """
        conv = getattr(self, "_active_conv", None)
        if not conv or conv["pending"] <= 0:
            return {"done": True, "pending": 0}

        with self._job("正在加载更早的消息…"):
            self._check()
            active = self._active
            from .chats import open_work
            import sqlite3 as _sq

            # 已加载的最小 seq
            db = _sq.connect(f"file:{self._index}?mode=ro", uri=True)
            try:
                row = db.execute("SELECT min(CAST(seq AS INTEGER)) FROM msg "
                                 "WHERE conv=?", (f"{conv['kind']}:{conv['cid']}",)).fetchone()
                min_seq = row[0] if row and row[0] is not None else None
            finally:
                db.close()

            if min_seq is None:
                return {"done": True, "pending": 0}

            rows = chats.iter_before(active["work"], active["key"],
                                     conv["kind"], conv["cid"], min_seq, count,
                                     progress=self._set_status, stop=self._check)
            info = store.append_index(self._index, rows, self._set_status, self._check)

            added = info.get("messages", 0)
            conv["loaded"] += added
            conv["pending"] = max(0, conv["pending"] - added)
            if added == 0:
                conv["pending"] = 0

            described = store.describe_index(self._index)
            return {
                "added": added,
                "loaded": conv["loaded"],
                "pending": conv["pending"],
                "done": conv["pending"] <= 0,
                **described,
                "source": conv["title"],
            }

    def export_conversation(self, kind, cid, fmt, name_hint="", images=False):
        """
        只导出选中的那个会话。

        images: False（默认）= 只导文本；True = 同时下载图片。
                API/MCP 不传就是 False —— 别让脚本一上来掉进
                「每张 2~15 秒 × 上千张」的坑。
        """
        fmt = (fmt or "jsonl").lower()
        if fmt not in ("jsonl", "csv", "txt"):
            raise ValueError("导出格式应为 jsonl、csv 或 txt。")

        stem = re.sub(r'[\\/:*?"<>|]+', "_", name_hint or f"{kind}_{cid}")[:60]
        sel = self._window.create_file_dialog(
            webview.FileDialog.SAVE, save_filename=f"{stem}.{fmt}")
        if not sel:
            return {"saved": False}
        target = sel if isinstance(sel, str) else sel[0]

        with self._job("正在导出…"):
            self._check()
            active = self._ensure_active_work()
            from . import pictures
            prefs = dict(pictures.load_prefs())
            want = bool(images)
            source = "request" if images else "default"
            idx = None
            images_dir = None
            if want:
                prefs["online"] = True
                idx, _ = self._picture_index()
                if idx is not None:
                    images_dir = str(Path(target).parent / "images")
                    self._set_status({"text": "正在准备图片…", "pct": 0.0})
            stats = {"written": 0, "images": 0, "downloads": 0}
            try:
                n = chats.export_conversation(
                    active["work"], active["key"], kind, str(cid), target, fmt,
                    progress=self._set_status, stop=self._check,
                    pictures=idx, images_dir=images_dir, prefs=prefs,
                    stats=stats)
            except InterruptedError:
                # 取消：文件是逐行写的，已完成部分保留
                return {"saved": True, "path": str(target),
                        "count": stats.get("written", 0), "partial": True,
                        "images": images_dir or "",
                        "images_effective": want, "images_source": source,
                        "slow_images": want}
            return {"saved": True, "path": str(target), "count": n,
                    "partial": False, "images": images_dir or "",
                    "images_effective": want, "images_source": source,
                    "slow_images": want}


    def _read_file(self, path, password, in_job=False):
        mode = file_kind(path)
        rows = json_records(path, self._check) if mode=="jsonl" else sql_records(path, password, self._dir, self._set_status, self._check)
        return self._import(rows, path.name, path.resolve(), in_job)

    def automatic(self, key, port, token, confirm_backup, remember):
        with self._job("正在核对登录账号…"):
            return self._automatic(key, port, token, confirm_backup, remember)

    def _automatic(self, key, port, token, confirm_backup, remember):
        """The bridge returns account status and records only. Keys stay in Python memory."""
        path = self._selection[key].resolve()
        with path.open("rb") as stream:
            fingerprint = (str(path), hashlib.sha256(stream.read(175)).digest())
        cached = self._session_keys.get(fingerprint)
        if not cached or port:
            # ── 零交互路径：没指定端口时，直接连接 QQ 取密钥
            if not port and not connection.saved() and not self._gateway:
                # 账号校验只作提示，不作硬拦截
                # （QQ 刚登录时 WAL 可能还没写，误判会直接挡住取密钥）
                state = loginstate.check(str(path))
                _keylog(f"loginstate: ok={state['ok']} "
                        f"account={state['account']} active={state['active']} "
                        f"reason={state.get('reason') or '-'}")

                self._set_status(f"正在从 QQ {state['account'] or ''} 进程读取密钥…")

                # ── macOS 路径：优先查本地缓存 / SHIJIAN_QQ_KEY，未命中则回退协议端（keyauto）──
                if sys.platform == "darwin":
                    direct = None
                    try:
                        from . import keyscan
                        salt = keyscan.read_salt(str(path))
                        work = keyscan.prepare_work(str(path))
                        direct = keyscan._load_cached_qq_key(salt, keyscan.make_verifier(work))
                    except Exception as exc:                  # noqa: BLE001
                        _keylog(f"macOS 缓存校验跳过: {exc}")
                    if direct:
                        self._session_keys[fingerprint] = direct
                        self._check()
                        picked = self._offer_chats(path, direct)
                        if picked is not None:
                            return picked
                    # 未命中缓存时继续往下走协议端（keyauto）发现流程
                else:
                    # ── Windows 直连：连接 + OIDB 3294（唯一路径，秒级）──
                    # 每次重新建立连接，避免复用上一步留下的死连接
                    direct = None
                    direct_err = ""
                    try:
                        from . import qqclient
                        # 丢弃旧客户端，强制新建（管道只能连一次）
                        with self._qq_lock:
                            if self._qq is not None:
                                try:
                                    self._qq.close()
                                except Exception:             # noqa: BLE001
                                    pass
                                self._qq = None
                            self._qq = qqclient.QQClient(verbose=False)

                            self._set_status("正在连接 QQ…")
                            a = self._qq.attach(reset=True)
                        if not a.get("ok"):
                            direct_err = str(a.get("error") or "附加失败")
                            _keylog(f"attach 失败: {direct_err}  "
                                    f"inject={a.get('inject', {}).get('error')}  "
                                    f"connect={a.get('connect', {}).get('error')}")
                        else:
                            self._set_status("正在向 QQ 请求数据库密钥…")
                            kr = self._qq.db_key(str(path))
                            if kr.get("ok") and kr.get("db_key"):
                                direct = kr["db_key"]
                                self._set_status(
                                    f"已从 QQ {self._qq.account_uin} 取得密钥")
                            else:
                                direct_err = (f"请求失败 err={kr.get('error_code')} "
                                              f"{kr.get('error') or ''}")
                                _keylog(f"db_key 失败: {direct_err}")
                    except Exception as exc:                  # noqa: BLE001
                        direct = None
                        direct_err = f"{type(exc).__name__}: {exc}"
                        _keylog(f"直连异常: {direct_err}")
                        import traceback
                        _keylog(traceback.format_exc()[-800:])

                    _keylog(f"直连结果 direct={bool(direct)} err={direct_err}")

                    # 直连是唯一路径：失败就明确报错
                    if not direct:
                        return {
                            "step": "connect",
                            "reason": (f"无法从 QQ 取得密钥：{direct_err}\n\n"
                                       "请确认：\n"
                                       "· QQ 已启动并登录\n"
                                       "· 本程序与 QQ 权限一致（不需要管理员）\n"
                                       "· 详细日志见系统临时目录下的 shijian_key.log"),
                            "account": state["account"],
                            "accounts": self.accounts(),
                        }
                    if direct:
                        self._session_keys[fingerprint] = direct
                        self._check()
                        # 拿到密钥后先列会话让用户挑，而不是把 250 万条全读进来
                        picked = self._offer_chats(path, direct)
                        if picked is not None:
                            return picked

            if port:
                gw = Gateway(port, token)
            else:
                # 自动模式：先用本进程已连接的，再用手动保存的，最后自动发现本机协议端
                saved = connection.saved()
                if self._gateway:
                    gw = self._gateway
                elif saved:
                    gw = Gateway(*saved)
                else:
                    self._set_status("正在查找本机已登录的协议端…")
                    gw = Gateway(*keyauto.best_endpoint(str(path)))
            try:
                account = gw.identity()
            except (ValueError, OSError) as exc:
                return {"step":"connect","reason":str(exc)}
            expected = path.parents[2].name if (len(path.parents)>2 and path.parent.name.casefold()=="nt_db"
                       and path.parents[1].name.casefold()=="nt_qq" and path.parents[2].name.isdecimal()) else None
            if expected and account != expected:
                return {"step":"connect","reason":f"数据库属于 QQ {expected}，当前接口登录的是 {account}。请切换账号或连接对应端口。"}
            self._gateway = gw
            self._check()
            if port and remember:
                connection.remember(gw.port, gw.token)
            if not expected and not confirm_backup:
                return {"step":"confirm","account":account}
            try:
                self._set_status("正在向已登录服务申请此库密钥…")
                cached = keyauto.fetch(str(path), gw.port, gw.token)
            except ValueError:
                self._check()
                result = gw.connect()
                if result["account"] != account:
                    raise ValueError("服务已切换账号，请重新打开数据库。")
                return dict(result, step="history", reason="此服务未返回数据库密钥。可直接选择会话，从登录账号读取历史记录。")
            if gw.identity() != account:
                raise ValueError("请求期间服务已切换账号，请重试。")
            self._session_keys[fingerprint] = cached
        try:
            self._check()
            return {"step":"ready", "archive":self._read_file(path, cached, in_job=True)}
        except SourceBusy:
            return {"step":"busy", "reason":"已取得此库密钥。可直接读取在线会话，或从托盘退出 QQ 后点击重试，打开整份数据库。"}
        except ValueError:
            self._session_keys.pop(fingerprint,None)
            raise

    def online_chats(self):
        if not self._gateway:
            # 零交互模式（直接从 QQ 内存取密钥）没有协议端；
            # 这里尝试自动发现一个，找不到就明确告知该走哪条路。
            try:
                port, token = keyauto.best_endpoint(None)
                gw = Gateway(port, token)
                gw.connect()
                self._gateway = gw
            except (ValueError, OSError) as exc:
                raise ValueError(
                    "未检测到本机 OneBot 接口，无法读取在线会话。\n\n"
                    "数据库密钥已经取得，可直接打开完整记录——"
                    "请关闭此提示后点「重试完整库」。") from exc
        previous = self._gateway.account
        result = self._gateway.connect()
        if previous and result["account"] != previous:
            self._gateway = None
            raise ValueError("服务已切换账号，请重新连接。")
        return result

    def connect_gateway(self, port, token, remember):
        gw = Gateway(port, token)
        with self._job("正在读取本机会话列表…"):
            result = gw.connect()
            if remember:
                connection.remember(gw.port, gw.token)
            self._gateway = gw
            return result

    def forget_connection(self):
        connection.forget()
        self._gateway = None
        self._session_keys.clear()

    def gateway_page(self, conv, count, sequence, continuous):
        gw = self._gateway
        if not gw:
            raise ValueError("请先连接本机接口。")
        info = self._import(gw.history(conv, count, sequence, continuous, self._check), gw.chats[conv]["title"] + " · 接口历史")
        return dict(info, note=gw.history_note)

    def messages(self, filters, cursor):
        with self._reader:
            if not self._index.is_file():
                return {"items": [], "next": None, "total": 0}
            result = store.page(self._index, filters, cursor)
            # 头像只传输一次：同页内相同图片用索引去重
            avatars: dict[int, str] = {}
            seen: dict[str, int] = {}
            for row in result["items"]:
                image = row.pop("avatar_data", "")
                if not image:
                    continue
                idx = seen.get(image)
                if idx is None:
                    idx = len(avatars)
                    avatars[idx] = image
                    seen[image] = idx
                row["avatar_index"] = idx
            if avatars:
                result["avatars"] = avatars
            # 聊天图片：本页内附带缩略图（base64），不回传原图
            self._attach_pictures(result["items"])
            return result

    def _picture_index(self):
        """惰性建图片索引（Pic + Emoji）。"""
        from . import pictures
        root = getattr(self, "_ntqq_root", None) or self._guess_ntqq_root()
        if not root:
            return None, None
        idx = getattr(self, "_picidx", None)
        if idx is None or idx.root != Path(root):
            idx = pictures.PictureIndex(root)
            idx.scan()
            self._picidx = idx
            self._ntqq_root = root
        return idx, pictures.load_prefs()

    def _attach_pictures(self, items, mode="meta"):
        """
        给消息补图片。

        ⚠️ 只读本地缓存，**绝不联网**。
           联网下载会阻塞整个消息列表（每张最多 15 秒超时），
           24 条带图消息就能让界面假死几分钟。
           需要下载时由前端调 picture_download() 按需触发。

        只传缩略图 data URI（控制体积），原图路径另给。
        """
        from . import pictures

        if mode == "none":
            return
        # 快速判断本页有没有图片
        if not any(m.get("extra", {}).get("segments") for m in items):
            return
        idx, prefs = self._picture_index()
        if idx is None:
            return

        # 强制离线：本次只查本地
        local_only = dict(prefs)
        local_only["online"] = False

        cache: dict[str, dict] = {}

        for m in items:
            segs = (m.get("extra") or {}).get("segments") or []
            pics = [s for s in segs if s.get("type") == 2]
            if not pics:
                continue
            got = []
            for seg in pics[:4]:            # 单条消息最多 4 张
                key = seg.get("pic_md5") or ""
                if key and key in cache:
                    got.append(cache[key])
                    continue
                r = pictures.resolve_for_display(seg, idx, local_only, None)
                info = {
                    "state": r["state"],
                    "reason": r["reason"],
                    "width": seg.get("pic_w"),
                    "height": seg.get("pic_h"),
                    "emoji": bool(seg.get("pic_emoji")),
                    "md5": str(seg.get("pic_md5") or ""),
                    "path": r["path"],
                }
                data = r["data"]
                if mode == "inline":
                    if data and len(data) <= 400_000:
                        info["data"] = (f"data:{r['mime'] or 'image/png'};base64,"
                                        + base64.b64encode(data).decode())
                    elif data:
                        info["state"] = "toobig"
                        info["reason"] = f"图片过大（{len(data)/1024:.0f} KB）"
                # 没本地缓存但有下载链接 → 告诉前端可以按需拉
                if info["state"] == "missing" and seg.get("pic_urls"):
                    info["can_download"] = True
                got.append(info)
                if key:
                    cache[key] = info
            m["pictures"] = got
            if not m.get("text") or m.get("text", "").startswith("["):
                labels = []
                for p in got:
                    if p["state"] in ("local", "downloaded"):
                        labels.append(f"[图片 {p['width']}x{p['height']}]")
                    else:
                        labels.append("[图片·未缓存]")
                m["text"] = " ".join(labels)

    def picture_download(self, wanted):
        """
        按需下载图片。wanted 可以是 MD5 列表，也可以是带下载信息的段列表。

        ⚠️ 很慢：每张 2~15 秒（图床限速 + 链接鉴权）。所以：
           · 进度用 job() 暴露，界面进度条、HTTP API、MCP 三处一致
           · 受 settings.pictures.max_per_load / max_bytes / timeout 约束
        """
        from . import pictures

        items = []
        for item in (wanted or [])[:30]:
            items.append(item if isinstance(item, dict)
                         else {"md5": str(item)})
        if not items:
            return {"images": {}, "missing": [], "total": 0, "done": 0}

        prefs = pictures.load_prefs()
        if not prefs.get("online"):
            raise ValueError("联网下载已在「设置 → 聊天图片」里关闭。")

        idx, _ = self._picture_index()
        if idx is None:
            raise ValueError("未定位到 QQ 图片缓存目录。")

        out: dict[str, str] = {}
        missing: list[str] = []
        limit = max(1, int(prefs.get("max_per_load") or 20))
        todo = items[:limit]
        timeout = int(prefs.get("timeout") or 15)
        cap = int(prefs.get("max_bytes") or 5 * 1024 * 1024)

        with self._job("正在下载图片…"):
            total = len(todo)
            for i, seg in enumerate(todo, 1):
                self._check()
                md5 = str(seg.get("md5") or seg.get("pic_md5") or "").lower()
                self._set_status(f"正在下载图片 {i} / {total}（每张 2~15 秒）")
                p = idx.lookup(md5) if md5 else None
                data = mime = None
                if p:
                    data, mime = pictures.read_image(p)
                else:
                    got = pictures.download(seg, timeout=timeout, max_bytes=cap)
                    if got:
                        data, mime = got
                if not data:
                    if md5:
                        missing.append(md5)
                    continue
                key = md5 or f"#{i}"
                out[key] = (f"data:{mime};base64,"
                            + base64.b64encode(data).decode())
        return {"images": out, "missing": missing, "total": len(items),
                "done": len(out), "slow": True,
                "note": "联网取图很慢，每张 2~15 秒；已缓存的走了本地，不会重复下载。"}



    def avatar_probe(self, kind, ident, size=100):
        """
        探测某个号码是否有真实头像（排除默认占位图）。

        界面用它决定显示真实头像还是首字色块，避免给不存在的号码
        都挂同一张灰色默认图。
        """
        return {"state": qlogo.check(kind, str(ident), size),
                "url": qlogo.url_for(kind, ident, size)}

    def avatar_caps(self):
        """qlogo 能力说明（供「关于」展示）。"""
        return qlogo.describe()

    def contacts(self):
        """导入 CSV/JSON 通讯录，补全昵称与头像。"""
        from . import archive_profiles

        with self._job("选择通讯录…"):
            sel = self._window.create_file_dialog(
                webview.FileDialog.OPEN,
                file_types=("通讯录 (*.csv;*.json)",))
            if not sel:
                return None
            path = Path(sel[0] if not isinstance(sel, str) else sel)
            with self._reader, closing(sqlite3.connect(self._index)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    matched = archive_profiles.import_contacts(db, path, self._check)
                    self._check()
                info = store.describe_index(self._index)
            name = self._source_path.name if self._source_path else "当前档案"
            return dict(info, matched=matched, source=name)

    def use_profile_db(self):
        """
        手动指定本机资料库（profile_info.db）。

        用途：换主机、或把 nt_msg.db 单独拷到别处时，
        自动探测找不到资料库，让用户自己选一次。
        """
        with self._job("选择资料库…"):
            sel = self._window.create_file_dialog(
                webview.FileDialog.OPEN,
                file_types=("QQ 资料库 (profile_info.db;*.db)",))
            if not sel:
                return {"ok": False}
            path = Path(sel[0] if not isinstance(sel, str) else sel)

            active = getattr(self, "_active", None)
            if not active:
                raise ValueError("请先打开消息库并取得密钥。")

            self._set_status("正在读取资料库…")
            names = localprofile.load(str(path), active["key"], self._set_status)
            if not names:
                raise ValueError(
                    "无法读取这个资料库。请确认它属于同一个 QQ 账号"
                    "（不同账号的数据库密钥不同）。")

            self._local_names = names
            self._local_names_stamp = (str(path), active["key"],
                                       os.path.getmtime(str(path)))

            n = localprofile.apply_to_index(
                str(self._index), names, self._set_status, self._check)
            info = store.describe_index(self._index)
            return dict(info, matched=len(names), filled=n, source=str(path))

    def export(self, filters, fmt):
        if fmt not in ("txt","jsonl","csv","html","sjdb"):
            raise ValueError("请选择导出格式。")
        with self._job("选择保存位置…"):
            stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", filters.get("conv") or "QQ聊天记录")[:80]
            sel = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=stem + "." + fmt,
                                                 file_types=(fmt.upper()+" 文件 (*."+fmt+")",))
            if not sel:
                return None
            path = Path(sel if isinstance(sel, str) else sel[0])
            if path.suffix.lower() != "." + fmt:
                raise ValueError("扩展名应为 ." + fmt + "，请重新选择保存位置。")
            if self._source_path and path.exists() and os.path.samefile(path, self._source_path):
                raise ValueError("请选择与当前源文件不同的导出文件名。")
            self._set_status("正在导出…")
            if fmt == "sjdb":
                count = store.export_index(self._index, path, filters, self._set_status, self._check)
            else:
                count = store.export_file(self._index, path, fmt, filters, self._set_status, self._check)
            return {"count":count,"path":str(path)}

    def save_log(self, text):
        return desktop_ui.save_log(self._window, text)

    def licenses(self):
        base = UI / "vendor"
        files = sorted(base.glob("*.txt"))
        notices = Path(getattr(sys, "_MEIPASS", UI)) / "notices"
        if notices.is_dir():
            files.extend(p for p in sorted(notices.rglob("*")) if p.is_file())
        text = "\n\n".join(p.name + "\n" + p.read_text("utf-8", errors="replace")
                           for p in files)
        # 本程序自己的许可协议（GPL-3.0）
        for root in (Path(getattr(sys, "_MEIPASS", UI)), UI.parent.parent):
            lic = root / "LICENSE"
            if lic.is_file():
                body = lic.read_text("utf-8", errors="replace")
                return ("拾笺 · GPL-3.0\n" + body + "\n\n" + text)
        return text



@contextmanager
def closing_iterator(rows):
    try:
        yield
    finally:
        if hasattr(rows, "close"):
            rows.close()


def run():
    if not win.ensure_runtime():
        return
    with tempfile.TemporaryDirectory(prefix="Shijian-") as tmp:
        from .appdirs import app_dir as _app_dir
        api = Desktop(tmp, qq_persist_dir=_app_dir() / "qq")
        try:
            webview.settings["ALLOW_FILE_URLS"] = False
            webview.settings["ALLOW_DOWNLOADS"] = False
        except Exception:                                     # noqa: BLE001
            pass
        markup = interface()
        initial_uri = "data:text/html;charset=utf-8;base64," + base64.b64encode(markup.encode("utf-8")).decode("ascii")
        plus = desktop_ui.has_plus(UI)
        title = desktop_ui.window_title(plus) + ("（管理员）" if win.is_admin() else "")
        window = webview.create_window(title, html=markup, js_api=api, width=1180, height=800,
                    min_size=(840,600), background_color="#f6f8fc" if plus else "#f5f7f5", text_select=True)
        api._window = window
        # 设置里勾了「启动时开启 HTTP API」就直接起（失败不影响界面）
        try:
            prefs = appsettings.get("api") or {}
            if prefs.get("enabled"):
                api.api_start(prefs.get("port"))
        except Exception:                                     # noqa: BLE001
            pass
        def restrict_navigation():
            if sys.platform != "win32":
                return
            view = window.native.webview
            view.AllowExternalDrop = False
            def local_only(sender, event):
                if str(event.Uri) not in ("about:blank", initial_uri):
                    event.Cancel = True
            view.NavigationStarting += local_only
        window.events.before_show += restrict_navigation
        window.events.closing += lambda: api.cancel()
        try:
            if sys.platform == "win32":
                webview.start(gui="edgechromium", private_mode=True,
                              storage_path=str(Path(tmp) / "webview"),
                              icon=str(UI / "app.ico"))
            else:
                webview.start(private_mode=True,
                              storage_path=str(Path(tmp) / "webview"))
        finally:
            api._shutdown()
