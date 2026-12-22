# -*- coding: utf-8 -*-
r"""
api —— 供 AI / 外部程序调用的本地 HTTP API

设计
----
· 只监听 127.0.0.1（回环），默认端口 8737
· 不需要登录态，但每次启动生成随机 token，写入
  %LOCALAPPDATA%\Shijian\api.json，供同机程序读取
· GET 查询类，POST 操作类
· 返回统一 JSON：{"ok": true, "data": ...} / {"ok": false, "error": "..."}

端点
----
    GET  /                    服务信息 + 端点列表
    GET  /health              健康检查（不需要 token）

    GET  /sources             已探测的消息库
    GET  /chats               会话列表（需先 open 或自动 open）
    POST /open                打开消息库（body: {"path": "...", "key": "..."}）
    GET  /messages            查消息（conv/q/sender/type/role/start/end/limit/cursor）
    GET  /chats/{conv}/count  某会话消息数
    POST /export              导出（body: {"conv","fmt","out"}）

    GET  /qq/status           直连状态
    POST /qq/attach           连接 QQ
    GET  /qq/key              取数据库密钥
    GET  /qq/groups           实时群列表

    GET  /pictures/prefs      图片设置
    POST /pictures/prefs      改图片设置

鉴权
----
请求头 `Authorization: Bearer <token>`，或查询参数 `?token=<token>`。
token 在 api.json 里。
"""
from __future__ import annotations

import json
import os
import secrets
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs, urlencode

DEFAULT_PORT = 8737


def _fingerprint(token: str) -> str:
    """token 指纹（4 位），给脚本判断「重启过没」用。"""
    import hashlib
    if not token:
        return ""
    return hashlib.sha256(token.encode()).hexdigest()[:4]
HOST = "127.0.0.1"
MAX_BODY = 8 * 1024 * 1024


def app_dir() -> Path:
    from .appdirs import app_dir as _app_dir
    return _app_dir()


def token_path() -> Path:
    return app_dir() / "api.json"


def load_token() -> dict:
    try:
        return json.loads(token_path().read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def save_token(token: str = "", port: int = DEFAULT_PORT) -> dict:
    info = {"token": token or secrets.token_urlsafe(24), "port": port,
            "host": HOST, "started": int(time.time())}
    p = token_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(info, ensure_ascii=False, indent=2), "utf-8")
    except OSError:
        pass
    return info


class ApiService:
    """
    业务层：把 Desktop 的能力包装成纯数据接口。

    不依赖 webview，可独立测试。
    """

    def __init__(self):
        self._desktop = None
        self._lock = threading.Lock()
        self._opened: dict = {}       # {path, title, chats, types, messages}

    # ── 惰性拿 Desktop 能力（复用它的索引与协议层）──────────
    def _d(self):
        if self._desktop is None:
            import tempfile as _t
            from .desktop_app import Desktop
            self._desktop = Desktop(_t.mkdtemp(prefix="shijian-api-"),
                                    qq_persist_dir=app_dir() / "qq")
        return self._desktop

    def close(self):
        d = self._desktop
        if d is not None:
            try:
                d._runtimes.shutdown()
            except Exception:                                 # noqa: BLE001
                pass

    # ── 基础 ────────────────────────────────────────
    def health(self) -> dict:
        return {"service": "shijian-api", "version": 1,
                "ready": True, "time": int(time.time())}

    def info(self) -> dict:
        return {
            "service": "shijian-api",
            "version": 1,
            "opened": bool(self._opened),
            "source": self._opened.get("path", ""),
            "endpoints": [
                "GET  /health",
                "GET  /sources",
                "POST /open        {path, key?, conv?}",
                "GET  /chats",
                "GET  /messages    ?conv=&q=&...&limit=&cursor=&images=none|meta|inline",
                "     limit 硬顶 60；响应含 limit_applied / next_url",
                "POST /export      {conv, fmt, out, images?, dry_run?}",
                "GET  /qq/status",
                "POST /qq/attach",
                "GET  /qq/key",
                "GET  /qq/groups",
                "GET  /wx/accounts                微信 4.x 账号/数据库",
                "POST /wx/open      {db_dir?}     扫描密钥并建索引（需管理员）",
                "GET  /wx/chats                   微信会话",
                "GET  /wx/messages  ?conv=&q=&cursor=",
                "POST /wx/export    {conv, fmt, out}",
                "GET  /wx/job                     微信任务进度",
                "GET  /job                       当前进度 {pct, cur, total, text}",
                "GET  /settings                  全部设置（图片/接口/外观/运行）",
                "POST /settings     {组: {键: 值}}  改任意设置",
                "GET  /actions                   可执行动作清单",
                "POST /action       {name, args?, kwargs?}  执行任意界面动作",
                "POST /elevate                   以管理员身份重启",
                "POST /cancel | /job/cancel      立刻停止（回执含 cancel_at）",
                "GET  /pictures/prefs",
                "POST /pictures/prefs  {online?, export_images?, ...}",
                "POST /pictures/download {items: [{md5, pic_urls...}]}  很慢，看 /job",
            ],
        }

    # ── 数据源 ──────────────────────────────────────
    def sources(self) -> dict:
        d = self._d()
        data = d.detect()
        return {"stores": [{k: v for k, v in s.items() if k != "avatar_data"}
                           for s in data.get("stores", [])],
                "processes": data.get("processes", [])}

    # ── 微信 4.x ────────────────────────────────────
    def wx_accounts(self) -> dict:
        return self._d().wx_detect()

    def wx_open(self, db_dir: str = "", mode: str = "auto") -> dict:
        return self._d().wx_open_smart(db_dir or None, mode=mode or "auto")

    def wx_resume(self, db_dir: str = "", sync: bool = True) -> dict:
        return self._d().wx_resume(db_dir or None, sync=bool(sync))

    def wx_sync(self, db_dir: str = "", force: bool = False, allow_default: bool = True) -> dict:
        return self._d().wx_sync(db_dir or None, force=bool(force), allow_default=bool(allow_default))

    def qq_resume(self) -> dict:
        d = self._d()
        r = d.qq_resume()
        if r.get("resumed"):
            self._opened = {
                "path": r.get("source_path") or r.get("source") or "",
                "conv": "",
                "title": r.get("source") or "QQ 缓存记录",
                "chats": r.get("chats", []),
                "types": r.get("types", []),
                "messages": r.get("messages", 0),
            }
        return r

    def qq_index_path(self):
        d = self._d()
        idx = getattr(d, "_index", None)
        if idx:
            p = Path(idx)
            if p.is_file():
                return p
        return None

    def wx_index_path(self):
        d = self._d()
        wx = getattr(d, "_wx", None)
        if wx is not None:
            idx = getattr(wx, "_index", None)
            if idx and Path(idx).is_file():
                return Path(idx)
        from . import ai_tools
        return ai_tools.default_wx_index()

    def wx_chats(self) -> dict:
        return {"chats": self._d().wx_chats()}

    def wx_messages(self, conv: str, q: str = "", cursor=None) -> dict:
        if not conv:
            raise ValueError(
                "需要 conv，例如 private:wxid_xxx 或 group:123@chatroom")
        return self._d().wx_messages(str(conv), str(q or ""), cursor)

    def wx_export(self, conv: str, fmt: str = "jsonl",
                  out: str = "") -> dict:
        return self._d().wx_export_to(str(conv), str(fmt or "jsonl"),
                                      str(out or ""))

    def wx_job(self) -> dict:
        return self._d().wx_job()

    def wx_cancel(self) -> dict:
        return self._d().wx_cancel()

    def open(self, path: str = "", key: str = "", conv: str = "", mode: str = "auto") -> dict:
        """
        打开消息库。

        path : nt_msg.db 路径（可选；省略时优先恢复已缓存的 QQ 索引，否则自动选择主库）
        key  : 数据库密钥；留空则自动从钥匙串或 QQ 取
        conv : 只索引这一个会话（group:123 / private:456）。
               留空则读完整个库（15 万条约 60 秒）。
        mode : auto（默认，优先复用已有缓存索引）/ cached（仅用缓存）/ full（强制重建）

        ⚠️ QQ 运行时独占 db 文件，此时只能读会话级（走 work 缓存副本）。
        """
        from . import chats

        m = (mode or "auto").strip().lower()
        if not conv and m in ("auto", "cached"):
            resumed = self.qq_resume()
            if resumed.get("resumed"):
                want = str(Path(path).resolve()) if path else ""
                got_p = str(resumed.get("source_path") or "")
                try:
                    got_norm = str(Path(got_p).resolve()) if got_p else ""
                except OSError:
                    got_norm = got_p
                if not want or (got_norm and want == got_norm):
                    return {
                        "opened": got_p or resumed.get("source", ""),
                        "messages": self._opened["messages"],
                        "chats": len(self._opened["chats"]),
                        "resumed": True,
                    }
            if m == "cached":
                raise ValueError("本地还没有匹配的 QQ 缓存索引，请传 path 或使用 mode='auto'。")

        if not path:
            stores = self.sources().get("stores") or []
            if not stores:
                raise ValueError("未检测到本机 QQ 消息库（nt_msg.db），请手动传 path。")
            stores.sort(key=lambda s: (bool(s.get("login_active")), int(s.get("size") or 0)), reverse=True)
            path = str(stores[0].get("path") or "")

        p = Path(path)
        if not p.is_file():
            raise ValueError(f"文件不存在: {path}")

        d = self._d()

        if not key:
            # 优先查本机安全缓存（macOS 钥匙串 / 环境变量），无需 QQ 进程注入
            try:
                from . import keyscan
                salt = keyscan.read_salt(str(p))
                if salt:
                    cached = keyscan._load_cached_qq_key(salt, lambda _k: True)
                    if cached:
                        key = cached
            except Exception:                                 # noqa: BLE001
                pass

        if not key:
            from . import qqclient
            try:
                c = qqclient.QQClient(verbose=False)
                if c.attach(reset=True).get("ok"):
                    got = c.db_key(str(p))
                    c.close()
                    key = got.get("db_key") or ""
            except Exception:                                 # noqa: BLE001
                pass
        if not key:
            raise ValueError("需要数据库密钥。请传 key，或先启动并登录 QQ / 缓存 QQ 密钥。")

        d._selection[str(p)] = p
        d._active = {"path": str(p), "key": key, "work": None}
        d._source, d._source_path = str(p), str(p)

        # 单个会话：走 work 缓存副本，QQ 运行中也能读
        if conv:
            kind, _, peer = conv.partition(":")
            if not peer:
                raise ValueError("conv 格式应为 group:123 或 private:456")
            with d._job("正在打开会话…"):
                # 与 GUI 完全一致：ensure_work 内部用 _open_shared 共享读，
                # QQ 运行中也能复制（pause=0.004 约 47 MB/s）
                work = chats.ensure_work(
                    str(p), progress=d._set_status, stop=d._check, pause=0.004)
                d._active["work"] = work

                def rows():
                    yield from chats.iter_conversation(
                        work, key, kind, peer, progress=d._set_status,
                        stop=d._check)

                info = d._import(rows(), conv, str(p), in_job=True)
            self._opened = {"path": str(p), "conv": conv,
                            "title": info.get("source", conv),
                            "chats": info.get("chats", []),
                            "types": info.get("types", []),
                            "messages": info.get("messages", 0)}
            return {"opened": str(p), "conv": conv,
                    "messages": self._opened["messages"],
                    "chats": len(self._opened["chats"])}

        # 整库：需要 QQ 不独占文件
        with d._job("正在打开…"):
            from .desktop_source import sql_records
            rows = sql_records(str(p), key, d._dir, d._set_status, d._check)
            info = d._import(rows, str(p), str(p), in_job=True)

        self._opened = {"path": str(p), "conv": "",
                        "title": info.get("source", str(p)),
                        "chats": info.get("chats", []),
                        "types": info.get("types", []),
                        "messages": info.get("messages", 0)}
        return {"opened": str(p), "messages": self._opened["messages"],
                "chats": len(self._opened["chats"])}

    # ── 查询 ────────────────────────────────────────
    def chats(self) -> dict:
        self._need_open()
        d = self._d()
        if d._index.is_file():
            from . import desktop_store as store
            info = store.describe_index(d._index)
            self._opened.update(chats=info["chats"], types=info["types"],
                                messages=info["messages"])
        return {"source": self._opened.get("path", ""),
                "messages": self._opened.get("messages", 0),
                "types": self._opened.get("types", []),
                "chats": [{k: v for k, v in c.items()
                           if k != "avatar_data"}
                          for c in self._opened.get("chats", [])]}

    def messages(self, **q) -> dict:
        self._need_open()
        d = self._d()
        if not d._index.is_file():
            raise ValueError("尚未建立索引。")
        from . import desktop_store as store

        # images: none=完全不要图 / meta=只要 md5·宽高·路径（默认）/ inline=带 data URI
        mode = str(q.get("images") or "meta").lower()
        if mode not in ("none", "meta", "inline"):
            mode = "meta"

        limit_req = int(q.get("limit") or store.PAGE)
        applied = max(1, min(limit_req, store.PAGE))      # 服务端硬顶
        filters = {}
        for k in ("conv", "q", "sender", "type", "role", "start", "end",
                  "match", "order"):
            v = q.get(k)
            if v not in (None, ""):
                filters[k] = str(v)
        filters["limit"] = applied

        cursor = None
        cur = q.get("cursor")
        if cur:
            try:
                cursor = json.loads(cur) if isinstance(cur, str) else cur
            except ValueError:
                cursor = None

        with d._reader:
            page = store.page(d._index, filters, cursor, limit=applied)
            d._attach_pictures(page["items"], mode)

        nxt = page.get("next")
        next_url = None
        if nxt:
            params = {k: v for k, v in filters.items() if k != "limit"}
            params.update({"limit": str(applied), "images": mode,
                           "cursor": json.dumps(nxt)})
            next_url = "/messages?" + urlencode(params)
        return {
            "items": [{k: v for k, v in it.items() if k != "avatar_data"}
                      for it in page["items"]],
            "total": page.get("total"),
            "limit_requested": limit_req,
            "limit_applied": applied,
            "truncated_by": ("server_cap" if limit_req > applied else None),
            "images": mode,
            "next": (json.dumps(nxt) if nxt else None),
            "next_url": next_url,
        }

    def count(self, conv: str) -> dict:
        self._need_open()
        d = self._d()
        from . import desktop_store as store
        page = store.page(d._index, {"conv": conv}, None)
        return {"conv": conv, "total": page.get("total") or 0}

    def export(self, conv: str, fmt: str = "jsonl", out: str = "",
               images=False, dry_run: bool = False) -> dict:
        self._need_open()
        d = self._d()
        from . import chats, pictures

        kind, _, peer = conv.partition(":")
        if not peer:
            raise ValueError("conv 格式应为 group:123 或 private:456")

        # API 默认不下图：{images:true} 才下。
        # 优先级固定为 请求参数 > 代码默认；设置里的 export_images 只影响 GUI。
        want = bool(images)
        source = "request" if images else "default"

        active = d._ensure_active_work()

        if dry_run:
            with d._job("正在统计会话…"):
                cnt = chats.count_conversation(
                    active["work"], active["key"], kind, peer, d._check)
            lo, hi = cnt["images"] * 2, cnt["images"] * 15
            return {"dry_run": True, "conv": conv,
                    "messages": cnt["messages"], "images": cnt["images"],
                    "est_seconds": [lo, hi],
                    "would_download_images": want,
                    "images_effective": want, "images_source": source}

        if not out:
            return {"preview": True,
                    "note": "未指定 out，只返回预览。传 out 参数才会写文件；"
                            "先来一发 {\"dry_run\":true} 可以看图片张数与预估耗时。"}

        prefs = dict(pictures.load_prefs())
        idx = None
        images_dir = None
        if want:
            prefs["online"] = True
            idx, _ = d._picture_index()
            if idx:
                images_dir = str(Path(out).parent / "images")

        stats = {"written": 0, "images": 0, "downloads": 0}
        try:
            with d._job("正在导出…"):
                n = chats.export_conversation(
                    active["work"], active["key"], kind, peer, out, fmt,
                    progress=d._set_status, stop=d._check,
                    pictures=idx, images_dir=images_dir, prefs=prefs,
                    stats=stats)
        except InterruptedError:
            return {"out": out, "count": stats.get("written", 0),
                    "partial": True, "images": images_dir or "",
                    "images_effective": want, "images_source": source,
                    "slow_images": want}
        return {"out": out, "count": n, "partial": False,
                "images": images_dir or "",
                "images_effective": want, "images_source": source,
                "slow_images": want,
                "bytes": (Path(out).stat().st_size
                          if Path(out).is_file() else 0)}


    # ── QQ 直连 ─────────────────────────────────────
    def qq_status(self) -> dict:
        d = self._d()
        st = d.qq_status()
        return {k: v for k, v in st.items() if k != "native"}

    def qq_attach(self) -> dict:
        d = self._d()
        r = d.qq_attach()
        return {"ok": bool(r.get("ok")), "pid": r.get("pid"),
                "account": getattr(d._qq, "account_uin", "") if d._qq else "",
                "error": r.get("error") or ""}

    def qq_key(self, path: str = "") -> dict:
        d = self._d()
        target = path or self._opened.get("path", "")
        if not target:
            raise ValueError("需要 path 参数，或先 POST /open")
        r = d.qq_key(target)
        return r

    def qq_groups(self) -> dict:
        d = self._d()
        return {"groups": d.qq_group_list()}

    # ── 进度 / 设置 / 通用动作 ──────────────────────
    def job(self) -> dict:
        """当前任务进度（界面进度条读的就是这个）。"""
        return self._d().job()

    def settings(self) -> dict:
        """四组设置 + 运行状态，一次拿全。"""
        return self._d().settings_all()

    def save_settings(self, patch: dict) -> dict:
        """改设置。等同于在界面里点开关。"""
        return self._d().save_settings(patch or {})

    def actions(self) -> dict:
        """列出所有可执行动作（供 AI 自己发现能力）。"""
        return {"actions": self._d().actions()}

    def action(self, name: str, args=None, kwargs=None) -> dict:
        """执行任意界面动作，参数原样透传。"""
        d = self._d()
        return {"action": name,
                "result": d.do_action(name, args or [], kwargs or {})}

    def elevate(self) -> dict:
        d = self._d()
        return d.elevate()

    def cancel(self) -> dict:
        """立刻截断当前操作（读取 / 导出 / 下载图片）。"""
        d = self._d()
        return d.cancel()

    def picture_download(self, items) -> dict:
        d = self._d()
        return d.picture_download(items)

    # ── 图片 ────────────────────────────────────────
    def pictures_prefs(self) -> dict:
        from . import pictures
        return {"prefs": pictures.load_prefs(),
                "path": str(pictures.prefs_path())}

    def set_pictures_prefs(self, patch: dict) -> dict:
        from . import pictures
        return {"prefs": pictures.save_prefs(patch or {})}

    # ── 内部 ────────────────────────────────────────
    def _need_open(self):
        if not self._opened:
            try:
                from . import appsettings
                if (appsettings.get("mcp") or {}).get("allow_auto_qq", True):
                    self.qq_resume()
            except Exception:                                 # noqa: BLE001
                pass
        if not self._opened:
            raise ValueError(
                "尚未打开消息库。\n"
                "请先调用 shijian_open（MCP）或 POST /open（HTTP），"
                "传入 nt_msg.db 的路径。")


class Handler(BaseHTTPRequestHandler):
    server_version = "ShijianAPI/1"

    def log_message(self, fmt, *args):                        # noqa: A003
        pass          # 安静，避免刷屏

    @property
    def _api(self):
        return self.server.api_service

    @property
    def _token(self):
        return self.server.api_token

    # ── 工具 ────────────────────────────────────────
    def _send(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _ok(self, data):
        self._send({"ok": True, "data": data})

    def _err(self, msg, code=400):
        self._send({"ok": False, "error": str(msg)}, code)

    def _auth(self) -> bool:
        if not self._token:
            return True
        h = self.headers.get("Authorization") or ""
        if h.startswith("Bearer ") and h[7:].strip() == self._token:
            return True
        q = parse_qs(urlparse(self.path).query)
        return (q.get("token") or [""])[0] == self._token

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        if n > MAX_BODY:
            raise ValueError("请求体过大")
        raw = self.rfile.read(n)
        ctype = (self.headers.get("Content-Type") or "").lower()

        # 表单方式：name=cancel&args=[...]，脚本调用门槛更低
        if "application/x-www-form-urlencoded" in ctype:
            form = {k: v[0] for k, v in parse_qs(
                raw.decode("utf-8", "replace")).items()}
            for key in ("args", "kwargs", "images", "dry_run"):
                if key in form:
                    try:
                        form[key] = json.loads(form[key])
                    except ValueError:
                        pass
            return form

        bom = raw.startswith(b"\xef\xbb\xbf")
        if bom:
            raw = raw[3:]
        try:
            val = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            hint = ("（检测到 UTF-8 BOM，请去掉 BOM 再试）" if bom else "")
            head = " ".join(f"{b:02x}" for b in raw[:64]) or "(空)"
            raise ValueError(f"请求体不是合法 JSON{hint}；前 64 字节: {head}")
        return val if isinstance(val, dict) else {}

    # ── 路由 ────────────────────────────────────────
    def do_GET(self):                                          # noqa: N802
        try:
            u = urlparse(self.path)
            path = u.path.rstrip("/") or "/"
            q = {k: v[0] for k, v in parse_qs(u.query).items()}

            if path == "/health":
                data = self._api.health()
                data["token_fingerprint"] = _fingerprint(self._token)
                return self._ok(data)
            if not self._auth():
                return self._err(
                    "无效 token（程序重启后 token 会变，请重新读取 "
                    + str(token_path()) + "）", 401)

            if path == "/":
                return self._ok(self._api.info())
            if path == "/sources":
                return self._ok(self._api.sources())
            if path == "/chats":
                return self._ok(self._api.chats())
            if path == "/messages":
                return self._ok(self._api.messages(**q))
            if path.startswith("/chats/") and path.endswith("/count"):
                conv = path[len("/chats/"):-len("/count")]
                return self._ok(self._api.count(conv))
            if path == "/qq/status":
                return self._ok(self._api.qq_status())
            if path == "/qq/key":
                return self._ok(self._api.qq_key(q.get("path", "")))
            if path == "/qq/groups":
                return self._ok(self._api.qq_groups())
            if path == "/wx/accounts":
                return self._ok(self._api.wx_accounts())
            if path == "/wx/chats":
                return self._ok(self._api.wx_chats())
            if path == "/wx/messages":
                return self._ok(self._api.wx_messages(
                    q.get("conv", ""), q.get("q", ""), q.get("cursor")))
            if path == "/wx/job":
                return self._ok(self._api.wx_job())
            if path == "/pictures/prefs":
                return self._ok(self._api.pictures_prefs())
            if path == "/job":
                return self._ok(self._api.job())
            if path in ("/cancel", "/job/cancel"):
                return self._ok(self._api.cancel())
            if path == "/settings":
                return self._ok(self._api.settings())
            if path == "/actions":
                return self._ok(self._api.actions())
            return self._err(f"未知端点 {path}", 404)
        except Exception as exc:                              # noqa: BLE001
            return self._err(f"{type(exc).__name__}: {exc}", 500)

    def do_POST(self):                                         # noqa: N802
        try:
            u = urlparse(self.path)
            path = u.path.rstrip("/") or "/"
            if not self._auth():
                return self._err(
                    "无效 token（程序重启后 token 会变，请重新读取 "
                    + str(token_path()) + "）", 401)
            body = self._body()

            if path == "/open":
                return self._ok(self._api.open(body.get("path", ""),
                                               body.get("key", ""),
                                               body.get("conv", "")))
            if path == "/export":
                return self._ok(self._api.export(
                    body.get("conv", ""), body.get("fmt", "jsonl"),
                    body.get("out", ""), body.get("images", False),
                    bool(body.get("dry_run"))))
            if path == "/qq/attach":
                return self._ok(self._api.qq_attach())
            if path == "/wx/open":
                return self._ok(self._api.wx_open(body.get("db_dir", "")))
            if path == "/wx/export":
                return self._ok(self._api.wx_export(
                    body.get("conv", ""), body.get("fmt", "jsonl"),
                    body.get("out", "")))
            if path == "/wx/cancel":
                return self._ok(self._api.wx_cancel())
            if path == "/pictures/prefs":
                return self._ok(self._api.set_pictures_prefs(body))
            if path == "/settings":
                return self._ok(self._api.save_settings(body))
            if path == "/action":
                return self._ok(self._api.action(
                    body.get("name", ""), body.get("args"),
                    body.get("kwargs")))
            if path == "/elevate":
                return self._ok(self._api.elevate())
            if path in ("/cancel", "/job/cancel"):
                return self._ok(self._api.cancel())
            if path == "/pictures/download":
                return self._ok(self._api.picture_download(
                    body.get("items") or body.get("md5") or []))
            return self._err(f"未知端点 {path}", 404)
        except Exception as exc:                              # noqa: BLE001
            return self._err(f"{type(exc).__name__}: {exc}", 500)


class ApiServer:
    """后台线程态的 API 服务。"""

    def __init__(self, port: int = DEFAULT_PORT, token: str = ""):
        self.port = port
        self.api = ApiService()
        info = save_token(token, port)
        self.token = info["token"]
        self._httpd = None
        self._thread = None

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.port}"

    def start(self) -> dict:
        self._httpd = ThreadingHTTPServer((HOST, self.port), Handler)
        # 挂到 server 实例上，线程内 self.server 取用，避免类变量污染
        self._httpd.api_service = self.api
        self._httpd.api_token = self.token
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(target=self._httpd.serve_forever,
                                        name="shijian-api", daemon=True)
        self._thread.start()
        return {"url": self.url, "token": self.token,
                "info_file": str(token_path())}

    def stop(self):
        if self._httpd:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:                                 # noqa: BLE001
                pass
            self._httpd = None
        try:
            self._api.close()
        except Exception:                                     # noqa: BLE001
            pass


def serve(port: int = DEFAULT_PORT):
    """命令行启动（调试用）。"""
    srv = ApiServer(port)
    info = srv.start()
    print(f"API 已启动: {info['url']}")
    print(f"token: {info['token']}")
    print(f"信息文件: {info['info_file']}")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        srv.stop()


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        pass
    port = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PORT
    serve(port)
