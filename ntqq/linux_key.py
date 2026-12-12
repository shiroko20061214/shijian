# -*- coding: utf-8 -*-
r"""
linux_key —— Linux 版 NTQQ 数据库密钥提取

思路
----
Linux QQ（NTQQ）把密钥交给 `wrapper.node` 里的 `nt_sqlite3_key_v2`
（签名：db, zDb, pKey, nKey）。在登录/打开 `nt_msg.db` 的瞬间断下来，
从寄存器里把 16 字节密钥读出来。

三种方式，按可靠性排序
----------------------
1. `--key` 手动传（最稳，任何版本都能用）
2. gdb 断点（本模块 capture()，需要 gdb + 同用户 ptrace 权限）
3. Frida hook（tools/linux_key_hook.js，需要 frida）

限制
----
· 断点只在「QQ 打开 nt_msg.db」时触发；QQ 已经登录并打开过库时，
  需要重启 QQ 或切换账号后再试。
· ptrace 可能被 kernel.yama.ptrace_scope 拦住：
      sudo sysctl -w kernel.yama.ptrace_scope=0
· QQ 升级后 wrapper.node 的函数偏移会变；优先找导出符号，
  找不到就直接告诉你用 --key。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional


def qq_processes() -> list:
    """当前用户的 QQ 进程。"""
    try:
        import psutil
    except ImportError:
        return []
    out = []
    for proc in psutil.process_iter(["pid", "name", "exe"]):
        name = (proc.info.get("name") or "").lower()
        exe = proc.info.get("exe") or ""
        if name in ("qq", "qqnt") or "/opt/QQ" in exe:
            try:
                out.append({"pid": proc.info["pid"], "exe": exe,
                            "name": proc.info["name"]})
            except Exception:                                 # noqa: BLE001
                continue
    return out


def wrapper_candidates() -> list:
    home = Path.home()
    cands = [
        Path("/opt/QQ/resources/app/wrapper.node"),
        Path("/usr/share/QQ/resources/app/wrapper.node"),
        Path("/opt/qq/resources/app/wrapper.node"),
    ]
    for base in (home / ".config" / "QQ", home / ".local" / "share" / "QQ"):
        try:
            cands.extend(sorted(base.glob("versions/*/wrapper.node")))
            cands.extend(sorted(base.glob("versions/*/app/wrapper.node")))
        except OSError:
            continue
    return [p for p in cands if p.is_file()]


def find_wrapper() -> Optional[Path]:
    cands = wrapper_candidates()
    return cands[0] if cands else None


def symbol_offset(path: Path) -> Optional[int]:
    """
    找 nt_sqlite3_key_v2 的偏移。

    先查动态符号表（最可靠）；没有就看 readelf 的符号表。
    """
    for cmd in (["nm", "-D", "--defined-only", str(path)],
                ["readelf", "-sW", str(path)]):
        if not shutil.which(cmd[0]):
            continue
        try:
            r = subprocess.run(cmd, capture_output=True, text=True,
                               timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            continue
        for line in (r.stdout or "").splitlines():
            if "nt_sqlite3_key_v2" not in line:
                continue
            m = re.search(r"\b([0-9a-fA-F]{6,16})\b", line)
            if m:
                return int(m.group(1), 16)
    return None


def _parse_gdb_output(text: str):
    """从 gdb 输出里取出 nt_msg.db 那次命中的 16 字节。"""
    zdb = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("ZDB="):
            zdb = line[4:].strip()
        if not zdb.endswith("nt_msg.db"):
            continue
        m = re.match(r"^0x[0-9a-fA-F]+:\s*(.+)$", line)
        if not m:
            continue
        parts = re.findall(r"0x([0-9a-fA-F]{2})", m.group(1))
        if len(parts) != 16:
            continue
        raw = bytes(int(x, 16) for x in parts)
        try:
            key = raw.decode("latin1")
        except Exception:                                     # noqa: BLE001
            continue
        return key
    return None


def capture(db_path: str = "", pid: int = 0, timeout: int = 120) -> dict:
    """
    用 gdb 断点取密钥。

    返回 {"ok":bool, "key":str|"", "error":str, "hint":str}
    """
    if not shutil.which("gdb"):
        return {"ok": False, "key": "",
                "error": "没有安装 gdb。Debian/Ubuntu: sudo apt install gdb",
                "hint": "也可以手动取密钥，用 --key 传入"}

    procs = qq_processes()
    if pid:
        procs = [p for p in procs if p["pid"] == pid] or [{"pid": pid}]
    if not procs:
        return {"ok": False, "key": "",
                "error": "没有发现运行中的 QQ（先启动并登录）",
                "hint": "启动 QQ 后再运行 --capture-key"}

    wrapper = find_wrapper()
    if not wrapper:
        return {"ok": False, "key": "",
                "error": "找不到 wrapper.node（QQ 安装目录与数据目录都没找到）",
                "hint": "用 --wrapper 指定路径，或直接 --key"}

    off = symbol_offset(wrapper)
    if off is None:
        return {"ok": False, "key": "",
                "error": ("wrapper.node 里没有导出 nt_sqlite3_key_v2，"
                          "这个 QQ 版本改了符号"),
                "hint": "用 --key 手动传密钥；或改用 frida hook"}

    target = procs[0]["pid"]
    script = f"""set pagination off
set confirm off
attach {target}
break *{off}
commands
silent
printf "ZDB=%s\\n", (char*)$rsi
if $rcx == 16
  x/16xb $rdx
end
continue
end
continue
"""
    tmp = Path(tempfile.mkdtemp(prefix="shijian-gdb-")) / "cmds.gdb"
    tmp.write_text(script, "utf-8")
    try:
        r = subprocess.run(["gdb", "-q", "-batch", "-x", str(tmp)],
                           capture_output=True, text=True, timeout=timeout)
        out = (r.stdout or "") + "\n" + (r.stderr or "")
        key = _parse_gdb_output(out)
        if key:
            return {"ok": True, "key": key, "error": "",
                    "hint": "已抓到密钥；若 QQ 是已登录状态，可能需要重启后再抓一次"}
        hint = ("断点没命中：QQ 已经打开过数据库。"
                "先完全退出 QQ，运行本命令后再启动 QQ 并登录。")
        if "ptrace" in out.lower() or "Operation not permitted" in out:
            hint = ("ptrace 被拒绝：sudo sysctl -w kernel.yama.ptrace_scope=0 "
                    "后重试，或用 sudo 运行")
        return {"ok": False, "key": "", "error": "没有抓到 nt_msg.db 的密钥",
                "hint": hint}
    except subprocess.TimeoutExpired:
        return {"ok": False, "key": "", "error": f"gdb 超时（{timeout}s）",
                "hint": "增大 --timeout，或直接 --key"}
    finally:
        try:
            tmp.unlink()
            tmp.parent.rmdir()
        except OSError:
            pass


def frida_script(wrapper: Path, offset: int) -> str:
    """生成 Frida hook 脚本（附加到 QQ，按模块基址+偏移断点）。"""
    return f"""// 由 linux_key.frida_script() 生成
const MODULE = "{wrapper.name}";
const OFF = {hex(offset)};

function hook() {{
  const m = Process.findModuleByName(MODULE);
  if (!m) {{ console.log("module not found: " + MODULE); return; }}
  const addr = m.base.add(OFF);
  Interceptor.attach(addr, {{
    onEnter(args) {{
      const zdb = args[1].readCString();
      const n = args[3].toInt32();
      if (zdb && zdb.endsWith("nt_msg.db") && n === 16) {{
        console.log("ZDB=" + zdb);
        console.log("KEYHEX=" + args[2].readByteArray(16));
      }}
    }}
  }});
  console.log("hooked at " + addr);
}}
setImmediate(hook);
"""
