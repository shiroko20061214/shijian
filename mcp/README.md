# 拾笺 MCP 接入说明（给 AI / 脚本看）

本仓库的 `Shijian.exe` 自带一个 **stdio MCP 服务器**（JSON-RPC 2.0，协议版本 `2024-11-05`）。
不需要 Node、不需要联网、不需要单独安装 MCP 运行时。

## 1. 安装

```powershell
irm https://raw.githubusercontent.com/shiroko20061214/shijian/main/install.ps1 | iex
```

或直接把 [`dist/Shijian.exe`](../dist/Shijian.exe) 放到任意目录。

## 2. 配置

任意支持 stdio MCP 的客户端（Claude Desktop / Cursor / Cline / Continue / 自写脚本）：

```json
{
  "mcpServers": {
    "shijian": {
      "command": "C:\\Users\\<你>\\AppData\\Local\\Shijian\\Shijian.exe",
      "args": ["--mcp"]
    }
  }
}
```

机器可读清单：[`server.json`](server.json)。

## 3. 最小调用链

```
initialize  {protocolVersion:"2024-11-05", clientInfo:{name,version}, capabilities:{}}
tools/list  {}
tools/call  {name:"shijian_sources"}
tools/call  {name:"shijian_open", arguments:{path:"…\\nt_msg.db", conv:"group:123456"}}
tools/call  {name:"shijian_search", arguments:{q:"关键词", limit:20}}
tools/call  {name:"shijian_export", arguments:{conv:"group:123456", out:"D:\\x.jsonl", dry_run:true}}
```

## 4. 工具语义

| 工具 | 关键参数 | 说明 |
|---|---|---|
| `shijian_sources` | — | 本机 nt_msg.db 列表 |
| `shijian_open` | `path`, `key?`, `conv?` | 不带 conv 读整库（更慢，需 QQ 退出）；带 conv 走缓存副本 |
| `shijian_chats` | — | 会话列表（人数、最后时间） |
| `shijian_search` | `q`, `sender?`, `type?`, `start?`, `end?` | 全文检索 |
| `shijian_messages` | `conv`, `limit`, `cursor`, `images` | 每页硬顶 60，`images` 默认 `meta` |
| `shijian_export` | `conv`, `out`, `fmt`, `images`, `dry_run` | `images` 默认 false；`dry_run` 只统计 |
| `shijian_job` | — | `{busy,pct,cur,total,text,cancel_requested_at}` |
| `shijian_cancel` | — | 立刻截断 |
| `shijian_settings` | `patch?` | 四组设置：pictures / api / view / app |
| `shijian_actions` / `shijian_action` | `name`, `args`, `kwargs` | 调界面任意动作 |
| `shijian_qq_*` | — | 直连 QQ：状态 / 群列表 / 密钥 |
| `shijian_picture_download` | `items` | 联网取图，**每张 2~15 秒** |

## 5. 注意事项

- 需要本机已登录 QQ；密钥由 QQ 进程向服务器申请，不落盘
- 图片下载很慢，先 `dry_run` 看张数与预估耗时
- 取消是「截断」：读取/导出/下载都会在 1 秒内停下，导出保留已完成部分
- 所有数据留在本机；MCP 进程除了取图不发起网络请求
