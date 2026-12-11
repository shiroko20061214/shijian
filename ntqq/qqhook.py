# -*- coding: utf-8 -*-
r"""
qqhook —— 直连 QQ 进程内的管道（不经过任何外部服务）

做法
----
自己把 native 模块载入 QQ，然后连命名管道发 OIDB 请求。
全程只依赖本程序自带的两个 native 文件。

已验证的事实
------------
1. 注入器可用：
       addon.loadModuleManual(pid, dll) → {base, entry, exceptionTable, size}
       addon.unloadModuleManual(pid, h)
       addon.getAllMainProcess()        → [QQ 主进程 PID]

2. 它是**手工映射**（manual map）：
   · 进程模块列表里查不到（不挂 PEB->Ldr）
   · 注入后不自动建管道 → 说明 DllMain 没跑
   · 需要自己 CreateRemoteThread 调 entry，或找导出初始化函数

3. 管道协议（从 index.mjs 的 encodeFrame 反推）：
       40 字节头 + cmd + msg + body
         [0:4]   magic    u32 = 827344977
         [4:6]   version  u16 = 1
         [6:8]   op       u16 (2=请求)
         [8:12]  requestId u32
         [12:16] status   i32
         [16:20] flags    u32 (1=WantReply, 4=LoggedIn)
         [20:24] cmdLen   u32 (≤4096)
         [24:28] msgLen   u32 (≤65536)
         [28:32] bodyLen  u32 (≤16MiB)
         [32:40] value0   u64 (承载 uin)
   管道名：\\.\pipe\mojo.{pid}.control / .recv
   **服务端主动推 hello，客户端只等，不要发**

4. 协议是数字 OIDB（无需字符串表）：
       _FetchGroupDetail.command = 2189; subCommand = 0;
       共 105 个协议类 / 76 个 command 编号，见 docs/oidb_commands.json

5. Windows 管道探测的坑：
   · CreateFileW 失败返回 INVALID_HANDLE_VALUE = 0xFFFFFFFFFFFFFFFF
     ctypes 里必须显式比对这个值，`h != -1` / `h > 0` 都会误判
   · Python 用 CreateFileW 打开这些管道一律 err=231 (PIPE_BUSY)
     Node 的 net.createConnection 才行 → 所以管道 I/O 走 Node 子进程

设计
----
Python 侧只负责：定位 DLL、注入、解析结果。
管道的实际读写交给一个 **Node 辅助进程**（tools/pipebridge.mjs），
因为 libuv 已经正确处理了 Windows 命名管道的打开语义。

Node 与 Python 之间用 stdin/stdout 的 NDJSON 通信：
    → {"op":"connect","pid":123}
    ← {"ok":true}
    → {"op":"call","command":4069,"sub":2,"body":"<hex>","uin":"..."}
    ← {"ok":true,"data":"<hex>"}
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

# 协议常量
PIPE_MAGIC = 827344977
OP_REQUEST = 2
FLAG_WANT_REPLY = 1
FLAG_LOGGED_IN = 4

# 自定义 native 目录（仅开发时用）
ENV_ROOTS = ("SHIJIAN_NATIVE",)

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent / "tools"


# ══════════════════════════════════════════════════════
# 定位 native 模块
# ══════════════════════════════════════════════════════

def candidate_roots() -> list[Path]:
    """自定义 native 目录（仅开发时用）。"""
    out: list[Path] = []
    for env in ENV_ROOTS:
        v = os.environ.get(env)
        if v:
            out.append(Path(v))
    seen, uniq = set(), []
    for r in out:
        try:
            k = str(r.resolve()).casefold()
        except OSError:
            continue
        if k in seen or not r.is_dir():
            continue
        seen.add(k)
        uniq.append(r)
    return uniq


def node_exe() -> Optional[str]:
    """
    找 node 可执行文件（调用 .node 原生模块必需）。

    .node 是 Node 原生模块（N-API），只能用 node/V8 加载，
    Python 无法直接调用。所以**只有"载入模块"这一步需要 node**。

    查找顺序：
      1. 本程序下载的便携版（%LOCALAPPDATA%\\Shijian\\node）
      2. 环境变量 NODE_EXE
      3. PATH 里的 node
      4. 随包的 native 模块自带环境
    """
    from . import nodedl
    return nodedl.find_node()


def native_files() -> Optional[dict]:
    """
    返回 {'root','node','addon','dll','node_exe'}，找不到返回 None。

    node    = .node 原生模块路径（开发期兼容旧字段名）
    addon   = 同上（明确命名）
    node_exe = node 可执行文件（加载 .node 用）
    """
    from . import nativebundle

    f = nativebundle.find()
    if not f:
        return None
    d = Path(f["dir"])
    return {
        "root": str(d.parent if d.name == "native" else d),
        "node": f["node"],          # .node 模块（旧代码依赖这个字段名）
        "addon": f["node"],
        "dll": f["dll"],
        "node_exe": node_exe(),
        "source": f["source"],
    }


def _find_node() -> Optional[str]:
    import shutil
    return shutil.which("node")


def is_available() -> bool:
    f = native_files()
    return bool(f and f.get("node"))


# ══════════════════════════════════════════════════════
# 注入
# ══════════════════════════════════════════════════════

INJECT_JS = r"""
// ⚠️ 路径必须用正斜杠：process.dlopen 对反斜杠路径会报
//    "The specified module could not be found"（实测）
const slash = (p) => String(p).replace(/\\/g, "/");
const cfg = JSON.parse(process.argv[2]);
const addonPath = cfg.addonPath || cfg.addon;
const dllPath = cfg.dllPath || cfg.dll;
const pid = cfg.pid || 0;
const mod = { exports: {} };
const out = { ok: false };
try {
    process.dlopen(mod, slash(addonPath));
    const addon = mod.exports;
    if (pid) {
        const h = addon.loadModuleManual(pid, slash(dllPath));
        out.ok = true;
        out.handle = JSON.parse(JSON.stringify(h, (k, v) =>
            typeof v === "bigint" ? v.toString() : v));
    } else {
        out.pids = addon.getAllMainProcess();
    }
} catch (e) {
    out.error = String(e && e.message);
}
process.stdout.write(JSON.stringify(out));
"""


def _script(name: str, content: str) -> str:
    """
    把辅助脚本写到可写位置并返回路径。

    ⚠️ PyInstaller 单文件模式下 HOST/tools 是 _MEIPASS 解压目录，
       只读且不会被清理重建；直接 write_text 会抛异常。
       所以统一写到系统临时目录。
    """
    import tempfile

    d = Path(tempfile.gettempdir()) / "shijian_js"
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    try:
        old = p.read_text(encoding="utf-8") if p.is_file() else None
    except OSError:
        old = None
    if old != content:
        p.write_text(content, encoding="utf-8")
    return str(p)


_PIDS_LOCK = threading.Lock()
_PIDS_CACHE: dict = {"at": 0.0, "pids": []}
_PIDS_TTL = 3.0          # 3 秒内复用结果，避免频繁起 node


def qq_pids() -> list[int]:
    """
    用注入器的 getAllMainProcess 列出 QQ 主进程（比枚举 exe 名可靠）。

    ⚠️ 每次都要起一个 node 子进程（约 0.3 秒），所以：
       · 加锁，避免 GUI 多个调用点并发起进程
       · 缓存 3 秒
    """
    now = time.time()
    with _PIDS_LOCK:
        if now - _PIDS_CACHE["at"] < _PIDS_TTL:
            return list(_PIDS_CACHE["pids"])

        f = native_files()
        if not f:
            _diag("qq_pids: 找不到 native 文件")
            return []                # ⚠️ 失败不缓存，下次重试
        node = f.get("node_exe")
        if not node:
            _diag("qq_pids: 找不到 node 可执行文件")
            return []                # ⚠️ 失败不缓存
        try:
            js = _script("_qqpids.cjs", INJECT_JS)
            r = subprocess.run([node, js, json.dumps(f)],
                               capture_output=True, text=True, timeout=20,
                               encoding="utf-8", errors="replace",
                               creationflags=getattr(subprocess,
                                                     "CREATE_NO_WINDOW", 0))
            if r.returncode != 0:
                _diag(f"qq_pids: node 返回 {r.returncode}  "
                      f"stderr={(r.stderr or '')[:300]}")
                return []            # ⚠️ 失败不缓存
            obj = json.loads(r.stdout.strip() or "{}")
            if obj.get("error"):
                _diag(f"qq_pids 失败: {obj.get('error')}")
            pids = [int(x) for x in (obj.get("pids") or []) if int(x) > 0]
            # 只有拿到结果才缓存（空结果也缓存，因为"确实没 QQ"是有效信息，
            # 但只在成功执行时缓存，避免异常被缓存 3 秒）
            _PIDS_CACHE.update(at=now, pids=pids)
            return list(pids)
        except FileNotFoundError as exc:
            _diag(f"qq_pids: 执行 node 失败（{node}）: {exc}")
        except subprocess.TimeoutExpired:
            _diag(f"qq_pids: node 超时 20s（{node}）")
        except Exception as exc:                              # noqa: BLE001
            _diag(f"qq_pids 异常: {type(exc).__name__}: {exc}")
        return []


def _diag(msg: str):
    """诊断日志（%TEMP%/shijian_key.log）。"""
    import datetime
    import tempfile
    try:
        p = Path(tempfile.gettempdir()) / "shijian_key.log"
        with p.open("a", encoding="utf-8") as fh:
            fh.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}  [qqhook] {msg}\n")
    except Exception:                                         # noqa: BLE001
        pass


def inject(pid: int) -> dict:
    """
    把 DLL 注入指定进程。

    注意：loadModuleManual 是手工映射，**不会执行 DllMain**，
    所以注入后管道不会自动出现。需要再调入口点（见 call_entry）。
    """
    f = native_files()
    if not f:
        return {"ok": False, "error": "找不到 native 模块文件"}

    js = _script("_qqinject.cjs", INJECT_JS)

    payload = dict(f, pid=int(pid))
    try:
        r = subprocess.run([f["node_exe"], str(js), json.dumps(payload)],
                           capture_output=True, text=True, timeout=60,
                           encoding="utf-8", errors="replace")
        if r.returncode != 0:
            return {"ok": False, "error": (r.stderr or "")[:300]}
        return json.loads(r.stdout.strip() or "{}")
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "注入超时"}
    except Exception as e:                                    # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def uninstall(pid: int, handle) -> dict:
    """卸载已注入的模块。"""
    f = native_files()
    if not f:
        return {"ok": False, "error": "找不到 native 文件"}
    js = _script("_qqunload.cjs", r"""
// 卸载已注入的模块（路径用正斜杠，dlopen 对反斜杠会失败）
const slash = (p) => String(p).replace(/\\/g, "/");
const { addonPath, pid, handle } = JSON.parse(process.argv[2]);
const mod = { exports: {} };
try {
    process.dlopen(mod, slash(addonPath));
    mod.exports.unloadModuleManual(pid, handle);
    process.stdout.write(JSON.stringify({ ok: true }));
} catch (e) {
    process.stdout.write(JSON.stringify({ ok: false, error: String(e && e.message) }));
}
""")
    try:
        r = subprocess.run(
            [f["node_exe"], str(js), json.dumps({"addonPath": f["addon"],
                                             "pid": pid, "handle": handle})],
            capture_output=True, text=True, timeout=30,
            encoding="utf-8", errors="replace")
        return json.loads(r.stdout.strip() or "{}")
    except Exception as e:                                    # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


# ══════════════════════════════════════════════════════
# 管道桥（Node 辅助进程）
# ══════════════════════════════════════════════════════

class PipeBridge:
    """
    通过 Node 辅助进程读写命名管道。

    为什么不用纯 Python：
        Python 的 CreateFileW 对这些管道一律 err=231 (PIPE_BUSY)，
        libuv 的 net.createConnection 才能正确打开。
    """

    def __init__(self, node: str, script: Path):
        self.node = node
        self.script = script
        self.proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        self._seq = 0

    def start(self) -> bool:
        if self.proc and self.proc.poll() is None:
            return True
        try:
            self.proc = subprocess.Popen(
                [self.node, str(self.script)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, bufsize=1,
                encoding="utf-8", errors="replace")
            return True
        except Exception:                                     # noqa: BLE001
            return False

    def request(self, payload: dict, timeout: float = 30) -> dict:
        if not self.start():
            return {"ok": False, "error": "无法启动管道桥"}
        with self._lock:
            self._seq += 1
            payload = dict(payload, id=self._seq)
            try:
                self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                self.proc.stdin.flush()
            except Exception as e:                            # noqa: BLE001
                return {"ok": False, "error": f"写入失败: {e}"}

            # 简单同步读（本项目是单线程调用管道）
            deadline = time.time() + timeout
            while time.time() < deadline:
                line = self.proc.stdout.readline()
                if not line:
                    return {"ok": False, "error": "管道桥已退出"}
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if obj.get("id") == payload["id"]:
                    return obj
            return {"ok": False, "error": "等待响应超时"}

    def stop(self):
        if self.proc:
            try:
                self.proc.stdin.close()
                self.proc.terminate()
                self.proc.wait(timeout=3)
            except Exception:                                 # noqa: BLE001
                pass
            self.proc = None


def describe() -> dict:
    """状态摘要。"""
    f = native_files()
    from . import oidb
    return {
        "available": is_available(),
        "root": (f or {}).get("root", ""),
        "node": (f or {}).get("node", ""),
        "addon": (f or {}).get("addon", ""),
        "dll": (f or {}).get("dll", ""),
        "protocols": len(oidb.COMMANDS),
        "note": ("自写加载器 + 管道直连，不依赖任何外部服务。"
                 "但仍需 QQ 本身已登录——密钥与发消息都要登录态。"),
    }


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        pass

    info = describe()
    print("=== qqhook 状态 ===")
    for k, v in info.items():
        print(f"  {k}: {v}")

    pids = qq_pids()
    print(f"\nQQ 主进程: {pids}")
    if pids:
        print("\n尝试注入（仅测试，注入后需手动调入口点才建管道）")
        r = inject(pids[0])
        print(f"  {r}")
