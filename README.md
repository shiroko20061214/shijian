# 拾笺 · Shijian

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](https://github.com/the-shop/mitnc/blob/main/LICENSE) ![Anthropic: NO CLAUDE](docs/badges/no-claude.svg)

在 Windows 上浏览、搜索和导出 QQ 与微信聊天记录。支持 MCP 和 HTTP API，让 AI 客户端也能读取、检索聊天档案。

## 下载与使用

**[下载拾笺 · Shijian-Plus.exe](https://github.com/shiroko20061214/shijian/releases/latest/download/Shijian-Plus.exe)** · Windows 10 / 11 x64

QQ 和微信共用一个程序。下载后双击运行，启动需管理员权限，无需另装 Python。

在「数据源」里选择本机账号，或打开已有的聊天档案。读取本机账号前，请先登录对应客户端。其他版本与 SHA-256 校验文件见[发布页](https://github.com/shiroko20061214/shijian/releases)。

## 主要功能

- **QQ（NTQQ）**：浏览群聊与私聊，按关键词、发送者、日期或消息类型查找记录，查看消息详情。
- **微信 4.x**（已验证 4.2.1）：从「微信会话」选择本机账号，浏览群聊和私聊，搜索消息正文并导出会话。
- **导出与回看**：支持 TXT、CSV、JSONL 和 HTML。QQ 还支持 SJDB 档案，可重新打开并检索。
- **接入 AI**：通过 MCP 或本机 HTTP API 查询 QQ 和微信会话、检索消息和导出记录。
- **实验性 AI 工具**：`shijian_wechat_search`、`shijian_find_chat`、`shijian_context`、`shijian_recent`、`shijian_stats` 默认关闭；设置环境变量 `SHIJIAN_FEATURE_EXPERIMENTAL_AI=1` 后重启拾笺即可开启。

## 文档与许可

- [MCP 配置](mcp/README.md) · [HTTP API 与工具说明](docs/AI_API.md) · [从源码构建](build-desktop.ps1)
- 聊天档案在本机读取、检索和导出。头像与图片可按需联网获取。
- 源码采用 [MITNC-1.0](LICENSE)（MIT + NO CLAUDE）许可，欢迎公开审计。协议原文：[the-shop/mitnc](https://github.com/the-shop/mitnc)。
- **禁止 Anthropic 旗下所有模型（包括 Claude 系列）以任何形式参考、借鉴或使用本项目的代码、文档及其他内容。**

## macOS 支持

macOS（Apple Silicon / Intel）适配、独立 `.app` / `.dmg` 构建与 AI MCP 增强工具说明，请参见 [macOS 使用指南](docs/MACOS.md)。
