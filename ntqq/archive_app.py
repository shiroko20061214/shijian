"""Desktop entry for local archives and user-selected offline database backups."""
import base64
import os
import re
import sqlite3
import sys
import tempfile
import threading
from contextlib import closing, contextmanager
from pathlib import Path

import webview

from .runtime_setup import RuntimeManager, RuntimeSettings

from . import desktop_ui, archive_profiles, desktop_store as store, desktop_windows as win
from .history_client import HistoryClient
from .desktop_source import file_kind, json_records, sql_records

UI = Path(__file__).parent / "ui"


def interface():
    return desktop_ui.render(UI, archive=True)


class ArchiveReader(RuntimeSettings):
    def __init__(self, folder):
        self._dir = Path(folder)
        self._runtimes = RuntimeManager()
        self._index = self._dir / "messages.sqlite"
        self._window = None
        self._selection = {}
        self._source_path = None
        self._source_title = ''
        self._history = None
        self._latest_query = None
        self._worker = threading.Lock()
        self._reader = threading.Lock()
        self._cancel = threading.Event()
        self._closing = False
        self._status = ""

    def _set_status(self, value):
        self._status = value

    def _check(self):
        if self._cancel.is_set() or self._closing:
            raise InterruptedError("操作已取消。")

    @contextmanager
    def _job(self, title):
        if not self._worker.acquire(False):
            raise ValueError("请等待当前操作完成。")
        try:
            self._cancel.clear()
            self._check()
            self._status = title
            yield
        finally:
            self._status = ""
            self._worker.release()

    def _shutdown(self):
        self._runtimes.shutdown()
        self._closing = True
        self._cancel.set()
        with self._worker, self._reader:
            self._selection.clear()
            self._history = None

    def status(self):
        return self._status

    def cancel(self):
        self._cancel.set()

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

    def _open(self, path=None, password="", *, history=None):
        title = history[0] if history else path.name
        staging = self._dir / "opening.sqlite"
        with self._job("正在打开档案…"):
            try:
                if path and path.suffix.lower() == ".sjdb":
                    store.copy_archive(path,staging,self._set_status,self._check)
                else:
                    if history:
                        rows = history[1]
                    elif file_kind(path) == "jsonl":
                        rows = json_records(path, self._check)
                    else:
                        rows = sql_records(path,password,self._dir,self._set_status,self._check)
                    with closing(rows):
                        store.build_index(staging, rows, self._set_status, self._check)
                info = store.describe_index(staging)
                self._check()
                with self._reader:
                    os.replace(staging,self._index)
                    self._source_path = path
                    self._source_title = title
                return dict(info,source=title)
            finally:
                staging.unlink(missing_ok=True)

    def connect_history(self, port, token):
        with self._job("正在获取本机会话列表…"):
            client = HistoryClient(port,token)
            result = client.connect()
            self._history = client
            return result

    def gateway_page(self, conv, count, sequence, continuous):
        client = self._history
        if not client or conv not in client.chats:
            raise ValueError("请重新连接并选择会话。")
        rows = client.history(conv,count,sequence,continuous,self._check)
        info = self._open(history=(client.chats[conv]["title"],rows))
        return dict(info,note=client.history_note)

    def import_file(self, key, password=""):
        return self._open(self._selection[key],password)

    def contacts(self):
        with self._job("选择通讯录…"):
            sel = self._window.create_file_dialog(webview.FileDialog.OPEN,
                        file_types=("通讯录 (*.csv;*.json)",))
            if not sel:
                return None
            with self._reader, closing(sqlite3.connect(self._index)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    matched = archive_profiles.import_contacts(db,Path(sel[0]),self._check)
                    self._check()
                info = store.describe_index(self._index)
            return dict(info, matched=matched, source=self._source_title)

    def messages(self, filters, cursor):
        ticket = object()
        self._latest_query = ticket
        def check():
            if self._closing or ticket is not self._latest_query:
                raise InterruptedError("检索已更新。")
        with self._reader:
            check()
            if not self._index.is_file():
                return {"items":[],"next":None,"total":0}
            result=store.page(self._index,filters,cursor,check)
            # Transfer each portrait once per page over the WebView bridge.
            avatars={}
            for row in result["items"]:
                image=row.pop("avatar_data","")
                if image:
                    row["avatar_index"]=avatars.setdefault(image,len(avatars))
            result["avatars"]=list(avatars)
            return result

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
        return "\n\n".join(p.name + "\n" + p.read_text("utf-8", errors="replace")
                           for p in files)


def run():
    if not win.ensure_runtime():
        return
    with tempfile.TemporaryDirectory(prefix="Shijian-") as tmp:
        api = ArchiveReader(tmp)
        webview.settings["ALLOW_FILE_URLS"] = False
        webview.settings["ALLOW_DOWNLOADS"] = False
        markup = interface()
        initial_uri = "data:text/html;charset=utf-8;base64," + base64.b64encode(markup.encode("utf-8")).decode("ascii")
        window = webview.create_window("拾笺 · 聊天档案查看器", html=markup, js_api=api, width=1180, height=800,
                    min_size=(840,600), background_color="#f5f7f5", text_select=True)
        api._window = window
        def restrict_navigation():
            view = window.native.webview
            view.AllowExternalDrop = False
            def local_only(sender, event):
                if str(event.Uri) not in ("about:blank", initial_uri):
                    event.Cancel = True
            view.NavigationStarting += local_only
        window.events.before_show += restrict_navigation
        window.events.closing += lambda: api.cancel()
        try:
            webview.start(gui="edgechromium", private_mode=True, storage_path=str(Path(tmp)/"webview"), icon=str(UI/"app.ico"))
        finally:
            api._shutdown()


