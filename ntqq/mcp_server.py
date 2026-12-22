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
          "command": "F:\\路径\\Shijian-Plus.exe",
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

from . import features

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
            "path 可省略：省略时优先秒开已缓存的 QQ 索引，否则自动选择本机主账号库。"
            "传 conv 只索引一个会话（如 group:515222779）；"
            "mode 可选 auto（默认，优先复用缓存）/ cached（仅用缓存）/ full（强制重建）。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": dict(_S, description="可选，nt_msg.db 的完整路径；省略则自动恢复缓存或选主库"),
                "conv": dict(_S, description="可选，如 group:123 或 private:456"),
                "key": dict(_S, description="可选，数据库密钥；省略则自动获取"),
                "mode": {"type": "string", "enum": ["auto", "cached", "full"],
                         "description": "可选：auto（默认，优先复用缓存）/ cached / full（强制重建）"},
            },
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
                "conv": dict(_S, description="限定会话，如 group:515222779"),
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
                "conv": dict(_S, description="会话，如 group:515222779"),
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
                "conv": dict(_S, description="会话，如 group:515222779"),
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
        "name": "shijian_wechat_accounts",
        "description": "列出本机微信 4.x 账号目录（xwechat_files/<账号>/db_storage）。",
        "inputSchema": {"type": "object", "properties": {},
                        "additionalProperties": False},
    },
    {
        "name": "shijian_wechat_open",
        "description": (
            "读取微信 4.x。默认 mode='auto'：已有本地索引时直接秒开并增量同步 WAL 新消息；"
            "无索引或 mode='full' 时执行全量解密建索引。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "db_dir": dict(_S, description="可选，db_storage 路径；省略用上次或第一个账号"),
                "mode": {"type": "string", "enum": ["auto", "incremental", "full"],
                         "description": "可选：auto（默认，秒开+增量）/ incremental（仅增量）/ full（强制全量重建）"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "shijian_wechat_chats",
        "description": "列出已读取的微信会话（私聊/群聊），含消息数与最后时间。",
        "inputSchema": {"type": "object", "properties": {},
                        "additionalProperties": False},
    },
    {
        "name": "shijian_wechat_messages",
        "description": ("按微信会话翻页读取消息。用返回的 cursor 继续翻；"
                        "conv 形如 private:wxid_xxx 或 group:123@chatroom。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "conv": dict(_S, description="会话 conv"),
                "q": dict(_S, description="可选，正文关键词"),
                "cursor": dict(_S, description="上一页返回的 next"),
            },
            "required": ["conv"],
            "additionalProperties": False,
        },
    },
    {
        "name": "shijian_wechat_export",
        "description": "导出微信会话到文件（jsonl / csv / txt / html）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "conv": dict(_S, description="会话 conv"),
                "out": dict(_S, description="输出文件完整路径"),
                "fmt": dict(_S, description="jsonl / csv / txt / html，默认 jsonl"),
            },
            "required": ["conv", "out"],
            "additionalProperties": False,
        },
    },
    {
        "name": "shijian_wechat_search",
        "description": (
            "在微信全部会话中全局搜索消息（无需先指定 conv）。"
            "支持关键词、发送者、消息类型、日期范围（YYYY-MM-DD）；"
            "如果本机已建过微信索引可直接毫秒级查询。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "q": dict(_S, description="搜索关键词（可选，与发送者/日期组合过滤）"),
                "conv": dict(_S, description="可选，限定某个微信会话 conv"),
                "sender": dict(_S, description="可选，发送者昵称片段或 wxid"),
                "type": dict(_S, description="可选，消息类型，如 文本/图片/链接/文件"),
                "start": dict(_S, description="可选，开始日期 YYYY-MM-DD"),
                "end": dict(_S, description="可选，结束日期 YYYY-MM-DD"),
                "limit": dict(_I, description="返回条数，默认 30，最大 200"),
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "shijian_find_chat",
        "description": (
            "跨微信与 QQ 按名称模糊查找群聊或私聊，快速拿到 conv ID。"
            "支持同时匹配微信会话、QQ 本地群资料（group_info.db）与 QQ 联系人备注/昵称。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "q": dict(_S, description="群名、好友昵称、备注或 QQ/wxid 片段（留空列最近会话）"),
                "limit": dict(_I, description="最多返回条数，默认 30"),
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "shijian_context",
        "description": (
            "按时间点展开某条命中消息前后的完整对话上下文，"
            "用于理解某句搜索结果的前因后果。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "platform": {"type": "string", "enum": ["wechat", "qq"],
                             "description": "平台：wechat 或 qq"},
                "conv": dict(_S, description="会话 conv，如 group:123 或 private:wxid_xxx"),
                "ts": dict(_S, description="锚点时间：Unix 时间戳或 YYYY-MM-DD HH:MM:SS"),
                "before": dict(_I, description="向前取多少条，默认 10，最大 50"),
                "after": dict(_I, description="向后取多少条，默认 10，最大 50"),
            },
            "required": ["platform", "conv", "ts"],
            "additionalProperties": False,
        },
    },
    {
        "name": "shijian_recent",
        "description": (
            "拉取最近 N 小时内的聊天动态（支持合并微信和 QQ 按时间倒序），"
            "适合总结今天/本周群里和私聊发生了什么。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "hours": {"type": "number", "description": "回溯小时数，默认 24（如 168 表示最近 7 天）"},
                "platform": {"type": "string", "enum": ["all", "wechat", "qq"],
                             "description": "平台过滤，默认 all"},
                "conv": dict(_S, description="可选，仅看指定会话"),
                "limit": dict(_I, description="返回条数，默认 50，最大 200"),
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "shijian_current_time",
        "description": (
            "获取本机当前精确时间、时区、以及今天/昨天/本周一的 YYYY-MM-DD 日期。"
            "处理“今天/昨天/本周/刚才”等相对时间查询前应先调用此工具。"),
        "inputSchema": {"type": "object", "properties": {},
                        "additionalProperties": False},
    },
    {
        "name": "shijian_stats",
        "description": (
            "统计微信或 QQ（全库或单会话）的消息总数、活跃天数、Top 10 发言人与消息类型分布。"),
        "inputSchema": {
            "type": "object",
            "properties": {
                "platform": {"type": "string", "enum": ["wechat", "qq"],
                             "description": "平台：wechat 或 qq"},
                "conv": dict(_S, description="可选，限定单个会话；省略统计全库"),
                "start": dict(_S, description="可选，开始日期 YYYY-MM-DD"),
                "end": dict(_S, description="可选，结束日期 YYYY-MM-DD"),
            },
            "required": ["platform"],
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


_EXPERIMENTAL_TOOLS = {
    "shijian_wechat_search", "shijian_find_chat", "shijian_context",
    "shijian_recent", "shijian_stats",
}


def available_tools():
    """Hide experimental tools unless SHIJIAN_FEATURE_EXPERIMENTAL_AI=1."""
    if features.experimental_ai():
        return TOOLS
    return [t for t in TOOLS if t["name"] not in _EXPERIMENTAL_TOOLS]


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

    def _mcp_perm(self, key: str, default: bool = True) -> bool:
        try:
            from . import appsettings
            prefs = appsettings.get("mcp") or {}
            return bool(prefs.get(key, default))
        except Exception:                                     # noqa: BLE001
            return default

    def _try_wx_sync(self) -> str:
        """
        若设置允许 MCP 自动读取微信，则优先 resume 已有索引并触发增量刷新；
        失败时返回明确提示，不静默吞错。
        """
        if not self._mcp_perm("allow_auto_wechat", True):
            return ""
        resume_fn = getattr(self.svc, "wx_resume", None)
        if callable(resume_fn):
            try:
                r = resume_fn("", True)
                if isinstance(r, dict):
                    sync_r = r.get("sync")
                    if isinstance(sync_r, dict) and sync_r.get("error"):
                        return f"[提示] 微信增量刷新失败：{sync_r['error']}（以下为已有索引结果）"
                    if r.get("resumed"):
                        return ""
            except Exception as exc:                          # noqa: BLE001
                return f"[提示] 微信增量刷新失败：{exc}（以下为已有索引结果）"
        fn = getattr(self.svc, "wx_sync", None)
        if not callable(fn):
            return ""
        try:
            r = fn()
            if isinstance(r, dict) and r.get("error"):
                return f"[提示] 微信增量刷新失败：{r['error']}（以下为已有索引结果）"
            return ""
        except Exception as exc:                              # noqa: BLE001
            return f"[提示] 微信增量刷新失败：{exc}（以下为已有索引结果）"

    def _ensure_qq_ready(self) -> None:
        """若设置允许 MCP 自动读取 QQ 且尚未打开，则尝试秒开已持久化的 QQ 索引。"""
        if not self._mcp_perm("allow_auto_qq", True):
            return
        fn = getattr(self.svc, "qq_resume", None)
        if callable(fn) and not getattr(self.svc, "_opened", None):
            try:
                fn()
            except Exception:                                 # noqa: BLE001
                pass

    def _qq_index(self):
        from pathlib import Path
        fn = getattr(self.svc, "qq_index_path", None)
        if callable(fn):
            p = fn()
            if p:
                p = Path(p)
                if p.is_file():
                    return p
        return None

    def _wx_index(self):
        from pathlib import Path
        from . import ai_tools
        fn = getattr(self.svc, "wx_index_path", None)
        if callable(fn):
            p = fn()
            if p:
                p = Path(p)
                if p.is_file():
                    return p
        return ai_tools.default_wx_index()

    # ── 工具分发 ────────────────────────────────────
    def call(self, name: str, args: dict) -> str:
        """返回给 AI 的文本。所有结果都序列化成 JSON 字符串。"""
        a = args or {}
        if name in _EXPERIMENTAL_TOOLS and not features.experimental_ai():
            return ("实验性工具未启用。设置环境变量 "
                    "SHIJIAN_FEATURE_EXPERIMENTAL_AI=1 后重启拾笺。")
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
                                  a.get("conv", ""), a.get("mode", "auto"))
                tag = "（已复用本地缓存索引）" if r.get("resumed") else ""
                if r.get("conv"):
                    return (f"已打开会话 {r['conv']}{tag}\n"
                            f"消息 {r['messages']:,} 条")
                return (f"已打开 {r['opened']}{tag}\n"
                        f"消息 {r['messages']:,} 条 · 会话 {r['chats']} 个")

            if name == "shijian_chats":
                self._ensure_qq_ready()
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
                self._ensure_qq_ready()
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
                self._ensure_qq_ready()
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

            if name == "shijian_wechat_accounts":
                r = self.svc.wx_accounts()
                accs = r.get("accounts", [])
                lines = [f"找到 {len(accs)} 个微信 4.x 账号："]
                for acc in accs:
                    lines.append(f"· {acc.get('account')}\n  {acc.get('db_dir')}")
                return "\n".join(lines)

            if name == "shijian_wechat_open":
                r = self.svc.wx_open(a.get("db_dir", ""), a.get("mode", "auto"))
                mode_tag = "（秒开缓存 + 增量同步）" if r.get("resumed") else "（全量重建）"
                extra = ""
                if isinstance(r.get("sync"), dict) and r["sync"].get("added"):
                    extra = f" · 本次新增 {r['sync']['added']} 条"
                return (f"已读取微信 {r.get('account')}{mode_tag}："
                        f"{r.get('messages', 0):,} 条消息 · "
                        f"{r.get('chats', 0)} 个会话" + extra)

            if name == "shijian_current_time":
                from . import ai_tools
                t = ai_tools.current_time_info()
                return (
                    f"当前本机时间：{t['iso']}（时区 {t['timezone']}，时间戳 {t['timestamp']}）\n"
                    f"今天：{t['today']} · 昨天：{t['yesterday']} · 本周一：{t['week_start']}"
                )

            if name == "shijian_wechat_chats":
                sync_warn = self._try_wx_sync()
                chats = self.svc.wx_chats().get("chats", [])
                if not chats:
                    msg = "还没有读取微信，先调用 shijian_wechat_open。"
                    return f"{sync_warn}\n{msg}" if sync_warn else msg
                lines = ([sync_warn] if sync_warn else []) + [f"共 {len(chats)} 个微信会话："]
                for c in chats[:80]:
                    lines.append(f"· {c.get('conv', ''):<28} "
                                 f"{str(c.get('title') or '')[:24]:<26} "
                                 f"{c.get('count') or 0:>6} 条")
                if len(chats) > 80:
                    lines.append(f"… 还有 {len(chats) - 80} 个会话")
                return "\n".join(lines)

            if name == "shijian_wechat_messages":
                sync_warn = self._try_wx_sync()
                from . import ai_tools
                conv = a.get("conv", "")
                wx_idx = self._wx_index()
                if wx_idx and conv:
                    conv = ai_tools.resolve_conv(wx_idx, conv)
                r = self.svc.wx_messages(conv, a.get("q", ""),
                                         a.get("cursor"))
                items = r.get("items") or []
                if not items:
                    msg = "这个会话没有更多消息。"
                    return f"{sync_warn}\n{msg}" if sync_warn else msg
                lines = ([sync_warn] if sync_warn else []) + [
                    f"{conv} · 本页 {len(items)} 条（总计 {r.get('total', '?')}）"
                ]
                for it in items:
                    who = it.get("nickname") or it.get("sender_uin") or "?"
                    txt = str(it.get("text") or "").replace("\n", " ")[:150]
                    lines.append(f"· {it.get('time_iso', '')} {who}: {txt}")
                if r.get("next"):
                    lines.append(f"\n下一页 cursor: {r['next']}")
                return "\n".join(lines)

            if name == "shijian_wechat_export":
                r = self.svc.wx_export(a.get("conv", ""),
                                       a.get("fmt", "jsonl"),
                                       a.get("out", ""))
                return f"已导出 {r['count']:,} 条到 {r['out']}"

            if name == "shijian_wechat_search":
                sync_warn = self._try_wx_sync()
                from . import ai_tools
                wx_idx = self._wx_index()
                if not wx_idx:
                    msg = "尚未建立微信索引，请先调用 shijian_wechat_open。"
                    return f"{sync_warn}\n{msg}" if sync_warn else msg
                r = ai_tools.search_index(
                    wx_idx,
                    q=a.get("q", ""),
                    conv=a.get("conv", ""),
                    sender=a.get("sender", ""),
                    typ=a.get("type", ""),
                    start=a.get("start", ""),
                    end=a.get("end", ""),
                    limit=int(a.get("limit") or 30),
                )
                items = r["items"]
                if not items:
                    msg = "微信中没有匹配的消息。"
                    return f"{sync_warn}\n{msg}" if sync_warn else msg
                lines = ([sync_warn] if sync_warn else []) + [
                    f"微信全局搜索命中 {r['total']:,} 条，返回前 {len(items)} 条："
                ]
                for it in items:
                    txt = it["text"].replace("\n", " ")[:140]
                    lines.append(
                        f"· [{it['title']}] {it['time_iso']} {it['sender']}: {txt} "
                        f"(conv={it['conv']}, ts={it['ts']})"
                    )
                return "\n".join(lines)

            if name == "shijian_find_chat":
                self._try_wx_sync()
                self._ensure_qq_ready()
                from . import ai_tools
                wx_idx = self._wx_index()
                qq_idx = self._qq_index()
                items = ai_tools.find_chat(
                    a.get("q", ""),
                    wx_index=wx_idx,
                    qq_index=qq_idx,
                    limit=int(a.get("limit") or 30),
                )
                if not items:
                    return "未找到匹配的群聊或联系人。"
                lines = [f"找到 {len(items)} 个匹配会话/联系人："]
                for it in items:
                    lines.append(
                        f"· [{it['platform']}] {it['conv']:<26} {it['title'][:28]:<30} "
                        f"{it['kind']:<7} {it['last_iso']}"
                    )
                return "\n".join(lines)

            if name == "shijian_context":
                from . import ai_tools
                plat = a.get("platform", "wechat")
                if plat == "wechat":
                    self._try_wx_sync()
                else:
                    self._ensure_qq_ready()
                idx = self._wx_index() if plat == "wechat" else self._qq_index()
                if not idx or not idx.is_file():
                    return (f"尚未打开 {plat} 索引，请先调用 "
                            + ("shijian_wechat_open。" if plat == "wechat" else "shijian_open。"))
                r = ai_tools.get_context(
                    idx, a.get("conv", ""), a.get("ts", ""),
                    before=int(a.get("before") or 10),
                    after=int(a.get("after") or 10),
                )
                if not r["items"]:
                    return "该时间点附近没有消息。"
                lines = [f"[{plat}] {r['title']} ({r['conv']}) 上下文（共 {len(r['items'])} 条）："]
                for it in r["items"]:
                    mark = ">>> " if it["is_anchor"] else "    "
                    txt = it["text"].replace("\n", " ")[:180]
                    lines.append(f"{mark}{it['time_iso']} {it['sender']}: {txt}")
                return "\n".join(lines)

            if name == "shijian_recent":
                plat = a.get("platform") or "all"
                sync_warn = self._try_wx_sync() if plat in ("all", "wechat") else ""
                if plat in ("all", "qq"):
                    self._ensure_qq_ready()
                from . import ai_tools
                wx_idx = self._wx_index()
                qq_idx = self._qq_index()
                items = ai_tools.get_recent(
                    wx_index=wx_idx, qq_index=qq_idx,
                    hours=float(a.get("hours") or 24),
                    platform=plat,
                    conv=a.get("conv", ""),
                    limit=int(a.get("limit") or 50),
                )
                if not items:
                    msg = "最近指定时间范围内没有已索引的消息（如需刷新请先调用 shijian_wechat_open 或 shijian_open）。"
                    return f"{sync_warn}\n{msg}" if sync_warn else msg
                lines = ([sync_warn] if sync_warn else []) + [
                    f"最近 {a.get('hours') or 24} 小时动态（返回 {len(items)} 条）："
                ]
                for it in items:
                    txt = it["text"].replace("\n", " ")[:140]
                    lines.append(f"· [{it['platform']}|{it['title']}] {it['time_iso']} {it['sender']}: {txt}")
                return "\n".join(lines)

            if name == "shijian_stats":
                from . import ai_tools
                plat = a.get("platform", "wechat")
                if plat == "wechat":
                    self._try_wx_sync()
                else:
                    self._ensure_qq_ready()
                idx = self._wx_index() if plat == "wechat" else self._qq_index()
                if not idx or not idx.is_file():
                    return (f"尚未打开 {plat} 索引，请先调用 "
                            + ("shijian_wechat_open。" if plat == "wechat" else "shijian_open。"))
                r = ai_tools.get_stats(idx, conv=a.get("conv", ""),
                                       start=a.get("start", ""), end=a.get("end", ""))
                lines = [
                    f"[{plat}] 统计（{a.get('conv') or '全库'}）：",
                    f"· 总消息数：{r['total']:,} 条 · 活跃天数：{r['active_days']} 天",
                    f"· 时间范围：{r['first_iso']} ~ {r['last_iso']}",
                    "· Top 发言人：" + ", ".join(f"{s['sender']}({s['count']})" for s in r["top_senders"][:8]),
                    "· 消息类型：" + ", ".join(f"{t['type']}({t['count']})" for t in r["types"][:8]),
                ]
                return "\n".join(lines)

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
                if sys.platform == "darwin":
                    from . import ai_tools
                    gs = ai_tools.local_qq_groups()
                    if not gs:
                        return "未读到本地 QQ 群列表（请确认已缓存 QQ dbKey）。"
                    lines = [f"本地 QQ 群列表 {len(gs)} 个："]
                    for g in gs[:100]:
                        lines.append(f"· {g['uin']:<12} {g['name'][:26]:<28} {g['members']} 人")
                    if len(gs) > 100:
                        lines.append(f"… 还有 {len(gs) - 100} 个")
                    return "\n".join(lines)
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
            return ok({"tools": available_tools()})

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
