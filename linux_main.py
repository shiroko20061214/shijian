#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""
linux_main —— 拾笺 Linux 版入口（无 GUI、无 MCP，只提供 HTTP API）

用法
----
    # 1. 取密钥（gdb 断点；需要 QQ 正在运行）
    python3 linux_main.py --capture-key --db ~/.config/QQ/nt_qq_xxx/nt_db/nt_msg.db

    # 2. 起 API（密钥直接传）
    python3 linux_main.py --db <nt_msg.db> --key '<16位密钥>' --api 8737

    # 3. 自检（不需要 QQ）
    python3 linux_main.py --self-test

    # 4. 补索引（内部用）
    python3 linux_main.py --fts <索引文件>
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

if getattr(sys, "frozen", False):
    _base = Path(getattr(sys, "_MEIPASS", ROOT))
    _tp = _base / "gi_typelibs"
    if _tp.is_dir():
        os.environ["GI_TYPELIB_PATH"] = str(_tp)
    if Path("/usr/share/glib-2.0/schemas").is_dir():
        os.environ.setdefault("GSETTINGS_SCHEMA_DIR", "/usr/share/glib-2.0/schemas")


def _self_test() -> int:
    from ntqq.desktop_store import build_index, page
    from ntqq.linux_core import LinuxCore

    row = {
        "conv": "group:1", "kind": "group", "peer": "1",
        "title": "自检群", "time": 1700000000,
        "sender_uin": "10001", "sender_uid": "u1", "nickname": "甲",
        "type": "text", "type_label": "文本", "text": "hello 自检",
        "msg_id": "1", "seq": "1",
    }
    tmp = Path(tempfile.mkdtemp(prefix="shijian-linux-"))
    core = LinuxCore(str(tmp))
    info = core._import(iter([dict(row)]), "自检", None, fast=True)
    assert info["messages"] == 1, info
    got = page(core._index, {"conv": "group:1"}, None)
    assert got["items"] and "hello" in got["items"][0]["text"], got
    print("PASS 索引 / 查询")
    core._shutdown()
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="拾笺 Linux 版（HTTP API）")
    ap.add_argument("--api", nargs="?", const=8737, type=int,
                    help="启动 HTTP API（默认端口 8737）")
    ap.add_argument("--ui", action="store_true",
                    help="启动桌面界面（GTK / WebKit2）")
    ap.add_argument("--db", default="", help="nt_msg.db 路径")
    ap.add_argument("--key", default="", help="数据库密钥（16 字节）")
    ap.add_argument("--home", default="", help="数据目录（默认 ~/.cache/shijian）")
    ap.add_argument("--capture-key", action="store_true",
                    help="用 gdb 断点取密钥并打印")
    ap.add_argument("--pid", type=int, default=0, help="指定 QQ 进程")
    ap.add_argument("--timeout", type=int, default=120, help="取密钥超时秒数")
    ap.add_argument("--fts", default="", help="给索引补全文（内部用）")
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--version", action="store_true")
    a = ap.parse_args()

    if a.version:
        print("shijian-linux 1.0.0")
        return 0

    if a.self_test:
        return _self_test()

    if a.fts:
        from ntqq.desktop_store import build_fts
        build_fts(a.fts, progress=lambda m: print(m, flush=True))
        return 0

    if a.capture_key:
        from ntqq import linux_key
        r = linux_key.capture(db_path=a.db, pid=a.pid, timeout=a.timeout)
        if r.get("ok"):
            print(json.dumps({"ok": True, "key": r["key"],
                              "hint": r.get("hint", "")},
                             ensure_ascii=False))
            return 0
        print(json.dumps({"ok": False, "error": r.get("error"),
                          "hint": r.get("hint")}, ensure_ascii=False))
        return 2

    if a.ui:
        if a.home:
            os.environ["SHIJIAN_HOME"] = a.home
        from ntqq.desktop_app import run
        run()
        return 0

    if a.api:
        if a.home:
            os.environ["SHIJIAN_HOME"] = a.home
        if a.db:
            os.environ["SHIJIAN_DB"] = str(Path(a.db).expanduser())
        if a.key:
            os.environ["SHIJIAN_KEY"] = a.key
        os.environ["SHIJIAN_BACKEND"] = "linux"
        from ntqq.api import serve
        print(f"Shijian Linux API: http://127.0.0.1:{a.api}", flush=True)
        if not a.db:
            print("提示：未指定 --db，可先 GET /sources 查看本机库，"
                  "再 POST /open。", flush=True)
        serve(a.api)
        return 0

    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
