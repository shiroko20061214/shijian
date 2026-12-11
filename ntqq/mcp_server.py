# -*- coding: utf-8 -*-
r"""
mcp_server —— 把拾笺能力暴露成 MCP（Model Context Protocol）工具

为什么这样做
------------
MCP 是 AI 客户端（Claude Desktop / Cursor / Continue 等）调用外部工具的标准协议。
走 stdio + JSON-RPC 2.0，不需要 HTTP 端口，也不占进程。

启动方式（在 AI 客户端的 MCP 配置里）
------------------------------------
    {
      "mcpServers": {
        "shijian": {
          "command": "F:\\路径\\Shijian.exe",
          "args": ["--mcp"]
        }
      }
    }

或者用 Python 直接跑：
    python -m ntqq.mcp_server

提供的工具
----------
    shijian_sources          列出本机消息库
    shijian_open             打开消息库（可选只开一个会话）
    shijian_chats            列出会话
    shijian_search           搜索消息
    shijian_messages         按会话翻页
    shijian_export           导出会话
    shijian_qq_status        直连状态
    shijian_qq_groups        实时群列表
    shijian_qq_key           取数据库密钥
    shijian_pictures         图片设置读写

协议版本：2024-11-05
"""
from __future__ import annotations

import json
import sys
import traceback

PROTOCOL_VERSION = "2024-11-05"
SERVER_NAME = "shijian"
SERVER_VERSION = "1.0.0"

# ══════════════════════════════════════════════════════
# 工具定义（JSON Schema）
# ══════════════════════════════════════════════════════

_S = {"type": "string"}
_I = {"type": "integer"}
_B = {"type": "boolean"}

TOOLS = [
    {
        "name": "shijian_sources",
        "description": "列出本机找到的 QQ 消息库（nt_msg.db）和正在运行的 QQ 进程。",
        "inputSchema": {"type": "object", "properties": {},
                        "additionalProperties": False},
    },
    {
        "name": "shijian_open",
        "description": (
            "打开 QQ 消息库并建立索引。"
            "传 conv 只索引一个会话（如 group:<GROUP_ID>，约 25 秒）；"
            "不传 conv 索引整库（15 万条约 60 秒，需要 QQ 关闭）。"
            "密钥可省略，程序会自动向已登录的 QQ 请求。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": dict(_S, description="nt_msg.db 的完整路径"),
                "conv": dict(_S, description="可选，如 group:123 或 private:456"),
                "key": dict(_S, description="可选，数据库密钥；省略则自动获取"),
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "shijian_chats",
        "description": "列出已打开索引里的会话（群聊/私聊），含消息数、最后时间。",
        "inputSchema": {"type": "object", "properties": {},
                        "additionalProperties": False},
    },
    {
        "name": "shijian_search",
        "description": (
            "在消息里搜索。支持关键词、发送者、类型、身份、日期范围。"
            "返回匹配的消息，带时间、昵称、正文、图片信息。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "q": dict(_S, description="关键词（2 字以上用 FTS 索引，1 字走 LIKE）"),
                "conv": dict(_S, description="限定会话，如 group:<GROUP_ID>"),
                "sender": dict(_S, description="昵称片段、QQ 号或 uid"),
                "type": dict(_S, description="消息类型，如 文本/图片/文件"),
                "role": dict(_S, description="group/owner/admin/member"),
                "start": dict(_S, description="开始日期 YYYY-MM-DD"),
                "end": dict(_S, description="结束日期 YYYY-MM-DD"),
                "match": dict(_S, description="literal（连续片段）或 words（全词）"),
                "limit": dict(_I, description="返回条数，默认 50，最大 500"),
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "shijian_messages",
        "description": ("按会话翻页读取消息。用返回的 next 作为 cursor 继续翻。"
                        "每页硬顶 60 条，响应会给 limit_applied。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "conv": dict(_S, description="会话，如 group:<GROUP_ID>"),
                "limit": dict(_I, description="每页条数，默认 50，硬顶 60"),
                "cursor": dict(_S, description="上一页返回的 next 值（原样回传）"),
                "order": dict(_S, description="asc（最早在前）或 desc（默认）"),
                "images": {"type": "string",
                           "enum": ["none", "meta", "inline"],
                           "description": ("图片信息级别：none 不要、"
                                           "meta 只要 md5/尺寸（默认）、"
                                           "inline 带 base64（很占体积）")},
            },
            "required": ["conv"],
            "additionalProperties": False,
        },
    },
    {
        "name": "shijian_export",
        "description": ("导出会话到文件（jsonl/csv/txt）。images=true 会一并下载图片——"
                        "很慢，每张 2~15 秒，进度用 shijian_job 看。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "conv": dict(_S, description="会话，如 group:<GROUP_ID>"),
                "out": dict(_S, description="输出文件完整路径"),
                "fmt": dict(_S, description="jsonl / csv / txt，默认 jsonl"),
                "images": {"type": "boolean",
                           "description": ("是否下载图片。默认 false；"
                                           "true 很慢（每张 2~15 秒）")},
                "dry_run": {"type": "boolean",
                            "description": ("只统计不发车：返回消息数、图片数、"
                                            "预估耗时，不写文件")},
            },
            "required": ["conv", "out"],
            "additionalProperties": False,
        },
    },
    {
        "name": "shijian_qq_status",
        "description": "直连 QQ 的状态：是否已连接、登录账号、可用协议数。",
        "inputSchema": {"type": "object", "properties": {},
                        "additionalProperties": False},
    },
    {
        "name": "shijian_qq_groups",
        "description": "从 QQ 服务器实时拉取群列表（群号、群名、人数、上限）。",
        "inputSchema": {"type": "object", "properties": {},
                        "additionalProperties": False},
    },
    {
        "name": "shijian_qq_key",
        "description": "向已登录的 QQ 请求数据库密钥（约 0.1 秒）。",
        "inputSchema": {
            "type": "object",
            "properties": {"path": dict(_S, description="nt_msg.db 路径")},
            "additionalProperties": False,
        },
    },
    {
        "name": "shijian_pictures",
        "description": "读或改图片设置。不传 patch 则只读。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "patch": {
                    "type": "object",
                    "description": ("要改的项：online(联网下载)、"
                                    "export_images(导出打包图片)、"
                                    "max_bytes(单张上限)、max_per_load(每次上限)"),
                    "additionalProperties": True,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "shijian_job",
        "description": ("当前任务进度：pct / cur / total / text。"
                        "长操作（打开大库、导出、下图片）时轮询它。"),
        "inputSchema": {"type": "object", "properties": {},
                        "additionalProperties": False},
    },
    {
        "name": "shijian_settings",
        "description": ("读全部设置（图片 / 接口 / 外观 / 运行状态）。"
                        "传 patch 则改，例如 "
                        "{\"view\":{\"online_avatars\":false}}、"
                        "{\"api\":{\"enabled\":true,\"port\":8737}}。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "patch": {"type": "object",
                          "description": "按组改：pictures / api / view / app",
                          "additionalProperties": True},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "shijian_actions",
        "description": "列出所有可执行动作名（界面上的每个操作都能调）。",
        "inputSchema": {"type": "object", "properties": {},
                        "additionalProperties": False},
    },
    {
        "name": "shijian_action",
        "description": ("执行任意界面动作，参数原样透传。"
                        "先用 shijian_actions 查名字。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": dict(_S, description="动作名，如 qq_group_list"),
                "args": {"type": "array", "description": "位置参数"},
                "kwargs": {"type": "object", "description": "关键字参数"},
            },
            "required": ["name"],
            "additionalProperties": False,
        },
    },
    {
        "name": "shijian_elevate",
        "description": "以管理员身份重启（写入被拒 WinError 5 时用）。",
        "inputSchema": {"type": "object", "properties": {},
                        "additionalProperties": False},
    },
    {
        "name": "shijian_cancel",
        "description": ("立刻停止当前操作：截断读取/导出/图片下载，"
                        "杀掉后台索引进程，马上返回。"),
        "inputSchema": {"type": "object", "properties": {},
                        "additionalProperties": False},
    },
    {
        "name": "shijian_picture_download",
        "description": ("按需联网下载图片。⚠️ 极慢：每张 2~15 秒，"
                        "几十张可能几分钟。进度用 shijian_job 看。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "description": ("段列表，每项含 md5 及下载字段"
                                    "（pic_urls / pic_host / pic_name）。"
                                    "也可只给 md5，已缓存时直接命中。"),
                    "items": {"type": "object", "additionalProperties": True},
                },
            },
            "required": ["items"],
            "additionalProperties": False,
        },
    },
]


# ══════════════════════════════════════════════════════
# 服务实现
# ══════════════════════════════════════════════════════

class McpServer:
    def __init__(self):
        self._svc = None
        self._lock = __import__("threading").Lock()

    @property
    def svc(self):
        if self._svc is None:
            from .api import ApiService
            self._svc = ApiService()
        return self._svc

    def close(self):
        if self._svc is not None:
            try:
                self._svc.close()
            except Exception:                                 # noqa: BLE001
                pass
            self._svc = None

    # ── 工具分发 ────────────────────────────────────
    def call(self, name: str, args: dict) -> str:
        """返回给 AI 的文本。所有结果都序列化成 JSON 字符串。"""
        a = args or {}
        with self._lock:
            if name == "shijian_sources":
                r = self.svc.sources()
                stores = r.get("stores", [])
                lines = [f"找到 {len(stores)} 个消息库："]
                for s in stores:
                    mb = (s.get("size") or 0) / 1048576
                    lines.append(
                        f"· QQ {s.get('account') or '?'}  {mb:.0f} MiB\n"
                        f"  {s.get('path')}\n"
                        f"  登录状态: {'进行中' if s.get('login_active') else '未登录'}")
                procs = r.get("processes", [])
                if procs:
                    lines.append(f"\n运行中的 QQ: "
                                 + ", ".join(f"PID {p.get('pid')}" for p in procs))
                return "\n".join(lines)

            if name == "shijian_open":
                r = self.svc.open(a.get("path", ""), a.get("key", ""),
                                  a.get("conv", ""))
                if r.get("conv"):
                    return (f"已打开会话 {r['conv']}\n"
                            f"消息 {r['messages']:,} 条")
                return (f"已打开 {r['opened']}\n"
                        f"消息 {r['messages']:,} 条 · 会话 {r['chats']} 个")

            if name == "shijian_chats":
                r = self.svc.chats()
                lines = [f"共 {r['messages']:,} 条消息，{len(r['chats'])} 个会话："]
                for c in r["chats"][:80]:
                    from datetime import datetime
                    t = c.get("last") or 0
                    when = (datetime.fromtimestamp(t).strftime("%Y-%m-%d")
                            if t else "无时间")
                    lines.append(f"· {c['conv']:<22} {c['title'][:24]:<26} "
                                 f"{c['total']:>7} 条  {when}")
                if len(r["chats"]) > 80:
                    lines.append(f"… 还有 {len(r['chats']) - 80} 个会话")
                return "\n".join(lines)

            if name == "shijian_search":
                limit = min(int(a.get("limit") or 50), 500)
                r = self.svc.messages(limit=limit, **{
                    k: a[k] for k in ("q", "conv", "sender", "type", "role",
                                      "start", "end", "match") if a.get(k)})
                items = r["items"]
                if not items:
                    return "没有匹配的消息。"
                lines = [f"匹配 {r['total']:,} 条，返回 {len(items)} 条："]
                for it in items:
                    who = it.get("nickname") or it.get("sender_uin") or "?"
                    txt = str(it.get("text") or "").replace("\n", " ")[:120]
                    pic = ""
                    if it.get("pictures"):
                        states = [p["state"] for p in it["pictures"]]
                        pic = f" [图片×{len(states)}: {','.join(states)}]"
                    lines.append(f"· {it.get('time_iso', '')} {who}: {txt}{pic}")
                if r.get("next"):
                    lines.append(f"\n翻页游标: {r['next']}")
                return "\n".join(lines)

            if name == "shijian_messages":
                r = self.svc.messages(
                    conv=a.get("conv", ""),
                    limit=int(a.get("limit") or 50),
                    cursor=a.get("cursor", ""),
                    order=a.get("order", ""),
                    images=a.get("images") or "meta")
                items = r["items"]
                if not items:
                    return "这个会话没有更多消息。"
                lines = [f"{a.get('conv')} · 本页 {len(items)} 条"
                         f"（总计 {r.get('total') or '?'}，"
                         f"limit {r.get('limit_applied')}）"]
                if r.get("truncated_by"):
                    lines.append(f"（请求 {r.get('limit_requested')} 条，"
                                 f"服务端截到 {r.get('limit_applied')}）")
                for it in items:
                    who = it.get("nickname") or it.get("sender_uin") or "?"
                    txt = str(it.get("text") or "").replace("\n", " ")[:150]
                    lines.append(f"· {it.get('time_iso', '')} {who}: {txt}")
                if r.get("next"):
                    lines.append(f"\n下一页 cursor: {r['next']}")
                    if r.get("next_url"):
                        lines.append(f"HTTP 等价的 next_url: {r['next_url']}")
                return "\n".join(lines)

            if name == "shijian_export":
                r = self.svc.export(a.get("conv", ""),
                                    a.get("fmt", "jsonl"), a.get("out", ""),
                                    a.get("images", False),
                                    bool(a.get("dry_run")))
                if r.get("dry_run"):
                    lo, hi = r["est_seconds"]
                    return (f"会话 {r['conv']}：{r['messages']:,} 条消息，"
                            f"{r['images']} 张图片。\n"
                            f"若下载图片约需 {lo}~{hi} 秒"
                            f"（每张 2~15 秒）。\n"
                            f"images_effective={r['images_effective']} "
                            f"({r['images_source']})")
                if r.get("preview"):
                    return r.get("note", "需要 out 参数")
                msg = f"已导出 {r['count']:,} 条到 {r['out']}"
                if r.get("partial"):
                    msg = f"已停止（部分导出）：{r['count']:,} 条已保存到 {r['out']}"
                if r.get("images"):
                    msg += f"\n图片目录: {r['images']}"
                if r.get("slow_images"):
                    msg += "\n（图片是逐张从腾讯取的，慢的时候每张十几秒）"
                return msg

            if name == "shijian_qq_status":
                r = self.svc.qq_status()
                lines = [f"引擎: {r.get('engine', '?')}",
                         f"协议数: {r.get('protocols', 0)}"]
                pids = r.get("qq_pids") or []
                lines.append(f"QQ 进程: {pids or '未检测到'}")
                if r.get("attached"):
                    lines.append(f"已连接账号: {r.get('account')}")
                else:
                    lines.append("未连接（可调 shijian_qq_key 自动连接）")
                return "\n".join(lines)

            if name == "shijian_qq_groups":
                r = self.svc.qq_groups()
                gs = r.get("groups", [])
                lines = [f"实时群列表 {len(gs)} 个："]
                for g in gs[:100]:
                    lines.append(f"· {g['uin']:<12} {g['name'][:26]:<28} "
                                 f"{g['members']}/{g['max_members']}")
                if len(gs) > 100:
                    lines.append(f"… 还有 {len(gs) - 100} 个")
                return "\n".join(lines)

            if name == "shijian_qq_key":
                r = self.svc.qq_key(a.get("path", ""))
                return (f"账号 {r.get('account')}\n"
                        f"密钥 {r.get('key')}\n"
                        f"salt {str(r.get('db_salt', ''))[:32]}…")

            if name == "shijian_pictures":
                patch = a.get("patch")
                if patch:
                    r = self.svc.set_pictures_prefs(patch)
                    return "已更新: " + json.dumps(r["prefs"], ensure_ascii=False)
                r = self.svc.pictures_prefs()
                return json.dumps(r["prefs"], ensure_ascii=False, indent=2)

            if name == "shijian_job":
                j = self.svc.job()
                if not j.get("busy") and not j.get("text"):
                    return "空闲"
                pct = j.get("pct")
                bar = "" if pct is None else f" {pct:.0f}%"
                return (f"{'进行中' if j.get('busy') else '空闲'}{bar}\n"
                        f"{j.get('text') or j.get('phase') or ''}\n"
                        f"{j.get('cur', 0)} / {j.get('total', 0)}")

            if name == "shijian_settings":
                patch = a.get("patch")
                if patch:
                    r = self.svc.save_settings(patch)
                    return "已更新:\n" + json.dumps(r, ensure_ascii=False,
                                                   indent=2, default=str)
                r = self.svc.settings()
                return json.dumps(r, ensure_ascii=False, indent=2, default=str)

            if name == "shijian_actions":
                return "\n".join(self.svc.actions().get("actions", []))

            if name == "shijian_action":
                r = self.svc.action(a.get("name", ""), a.get("args"),
                                    a.get("kwargs"))
                return json.dumps(r, ensure_ascii=False, indent=2, default=str)

            if name == "shijian_elevate":
                r = self.svc.elevate()
                if r.get("already"):
                    return "已经是管理员权限"
                return ("已请求管理员权限，程序正在重启"
                        if r.get("ok") else f"失败: {r.get('error')}")

            if name == "shijian_cancel":
                r = self.svc.cancel()
                return "已截断当前操作" if not r.get("already") else "已经在停止中"

            if name == "shijian_picture_download":
                r = self.svc.picture_download(a.get("items") or [])
                return (f"下载完成 {r.get('done', 0)}/{r.get('total', 0)}"
                        f"，缺 {len(r.get('missing') or [])} 张。"
                        f"\n{r.get('note', '')}")

            raise ValueError(f"未知工具: {name}")

    # ── JSON-RPC ────────────────────────────────────
    def handle(self, req: dict) -> dict | None:
        rid = req.get("id")
        method = req.get("method") or ""
        params = req.get("params") or {}

        def ok(result):
            return {"jsonrpc": "2.0", "id": rid, "result": result}

        def err(code, msg):
            return {"jsonrpc": "2.0", "id": rid,
                    "error": {"code": code, "message": str(msg)}}

        # 通知（无 id）不回复
        if rid is None and method.startswith("notifications/"):
            return None

        if method == "initialize":
            return ok({
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME,
                               "version": SERVER_VERSION},
            })

        if method == "initialized":
            return None

        if method == "tools/list":
            return ok({"tools": TOOLS})

        if method == "tools/call":
            name = params.get("name") or ""
            args = params.get("arguments") or {}
            try:
                text = self.call(name, args)
                return ok({"content": [{"type": "text", "text": text}],
                           "isError": False})
            except Exception as exc:                          # noqa: BLE001
                tb = traceback.format_exc()[-600:]
                return ok({"content": [{"type": "text",
                                        "text": f"调用失败: {exc}\n\n{tb}"}],
                           "isError": True})

        if method == "ping":
            return ok({})

        if method == "shutdown":
            return ok({})

        return err(-32601, f"未实现的方法: {method}")


def main():
    """stdio 主循环。每行一个 JSON-RPC 消息。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        pass

    srv = McpServer()
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except ValueError:
                continue
            try:
                resp = srv.handle(req)
            except Exception:                                 # noqa: BLE001
                resp = {"jsonrpc": "2.0", "id": req.get("id"),
                        "error": {"code": -32603,
                                  "message": traceback.format_exc()[-400:]}}
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
    except KeyboardInterrupt:
        pass
    finally:
        srv.close()


if __name__ == "__main__":
    main()
