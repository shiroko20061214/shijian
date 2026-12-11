"""Windows entry point used by the single-file build."""
import sys


def _utf8_console():
    """Windows 控制台默认 GBK，打印中文/符号会乱码或崩溃。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def main():
    if ("--self-test" in sys.argv or "--grab-key" in sys.argv
             or "--test-direct" in sys.argv
             or "--handoff" in sys.argv):
        _utf8_console()

    try:
        if "--self-test" in sys.argv:
            from ntqq.desktop_verify import run_checks
            run_checks()
            return 0

        if "--test-direct" in sys.argv:
            # 诊断：完全复现 GUI 的直连取密钥路径，打印每步
            idx = sys.argv.index("--test-direct")
            db = (sys.argv[idx + 1] if idx + 1 < len(sys.argv)
                  else r"%USERPROFILE%\\Documents\Tencent Files\<QQ>\nt_qq\nt_db\nt_msg.db")
            print(f"库: {db}", flush=True)

            from ntqq import loginstate
            st = loginstate.check(db)
            print(f"[1] loginstate: ok={st['ok']} account={st['account']} "
                  f"active={st['active']}", flush=True)
            if st.get("reason"):
                print(f"    reason={st['reason']}", flush=True)
                return 1

            from ntqq import qqclient
            print("[2] import qqclient OK", flush=True)
            try:
                c = qqclient.QQClient(verbose=True)
                print("[3] 创建客户端 OK", flush=True)
                a = c.attach(reset=True)
                print(f"[4] attach: ok={a.get('ok')} error={a.get('error')}",
                      flush=True)
                if a.get("ok"):
                    kr = c.db_key(db)
                    print(f"[5] db_key: ok={kr.get('ok')} "
                          f"key={kr.get('db_key')!r} "
                          f"err_code={kr.get('error_code')}", flush=True)
                c.close()
            except Exception:
                import traceback
                print("[!] 异常：", flush=True)
                traceback.print_exc()
                return 1
            return 0

        if "--grab-key" in sys.argv:
            # 诊断用：只取密钥并打印，不启动 GUI
            # 优先直连模式（注入 + OIDB，约 0.1 秒），退回 Frida 内存扫描
            idx = sys.argv.index("--grab-key")
            if idx + 1 >= len(sys.argv):
                print("用法: Shijian.exe --grab-key <nt_msg.db> [--frida]", flush=True)
                return 2
            db = sys.argv[idx + 1]

            try:
                from ntqq import qqclient
                c = qqclient.QQClient(verbose=True)
                a = c.attach(reset=True)
                if a.get("ok"):
                    k = c.db_key(db)
                    if k.get("db_key"):
                        print(f"\n账号={c.account_uin}")
                        print(f"DBKEY={k['db_key']}", flush=True)
                        c.close()
                        return 0
                c.close()
                print(f"[失败] attach={a.get('ok')} {a.get('error') or ''}",
                      flush=True)
            except Exception as e:
                print(f"[异常] {type(e).__name__}: {e}", flush=True)
            print("\nDBKEY=<not-found>", flush=True)
            return 1

        if "--handoff" in sys.argv:
            # 诊断：不启 GUI，直接生成交接提示词并打印
            import tempfile
            from ntqq.desktop_app import Desktop
            d = Desktop(tempfile.mkdtemp(prefix="shijian-handoff-"))
            try:
                r = d.api_handoff()
                print(r["text"], flush=True)
                print(f"\n[API] {r['url']}  running={r['running']}", flush=True)
                doc = [ln.strip() for ln in r["text"].split("\n")
                       if ln.strip().endswith("AI_API.md")]
                if doc:
                    from pathlib import Path as _P
                    p = _P(doc[0])
                    print(f"[DOC] {p}  存在={p.is_file()}  "
                          f"大小={p.stat().st_size if p.is_file() else 0}",
                          flush=True)
            finally:
                try:
                    d.api_stop()
                    d._runtimes.shutdown()
                except Exception:                             # noqa: BLE001
                    pass
            return 0

        if "--fts" in sys.argv:
            # 后台补索引专用子进程：被取消时直接 terminate，不影响主进程
            idx = sys.argv.index("--fts")
            if idx + 1 >= len(sys.argv):
                print("用法: Shijian.exe --fts <索引文件>", flush=True)
                return 2
            from ntqq import desktop_store as store
            store.build_fts(sys.argv[idx + 1])
            return 0

        if "--mcp" in sys.argv:
            # MCP 服务器：stdio JSON-RPC，供 AI 客户端调用
            from ntqq.mcp_server import main as mcp_main
            mcp_main()
            return 0

        if "--api" in sys.argv:
            # 本地 HTTP API（默认 127.0.0.1:8737）
            idx = sys.argv.index("--api")
            port = 8737
            nxt = sys.argv[idx + 1] if idx + 1 < len(sys.argv) else ""
            if nxt.isdigit():
                port = int(nxt)
            from ntqq.api import serve
            serve(port)
            return 0

        from ntqq.desktop_app import run
        run()
        return 0
    except Exception as e:
        if "--self-test" in sys.argv or "--grab-key" in sys.argv:
            if sys.stderr:
                import traceback
                traceback.print_exc()
        else:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, str(e), "拾笺 · 启动失败", 0x10)
        return 1


if __name__ == "__main__":
    sys.exit(main())
