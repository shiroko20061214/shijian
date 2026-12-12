# 拾笺 · Shijian

把本机 QQ（NTQQ）的加密聊天记录读出来，离线检索、按会话导出，并开放 **HTTP API** 与 **MCP** 给 AI 用。

Windows x64 单文件程序，不装 Python、不连任何外部服务、不上传任何数据。

- 许可：**CC BY-SA 4.0**
- 成品： [`dist/Shijian.exe`](dist/Shijian.exe)（约 16 MB，双击即用）
- 文档：[`docs/AI_API.md`](docs/AI_API.md) · [`docs/MIGRATE.md`](docs/MIGRATE.md) · [`docs/PRINCIPLE.md`](docs/PRINCIPLE.md) · [`docs/PITFALLS.md`](docs/PITFALLS.md)

---

## 能做什么

| 能力 | 说明 |
|---|---|
| 读本机消息库 | 直连已登录的 QQ 进程取数据库密钥（约 0.1 秒），解密 `nt_msg.db` |
| 全文检索 | 本地 fts5 trigram 索引，十几万条里搜中文 10 ms 级 |
| 按会话导出 | JSONL / CSV / TXT / HTML / SJDB，可选打包图片 |
| 图片 | 优先读本机缓存；未缓存的按需联网取（很慢，见文档） |
| 群资料 | 群名、人数、成员、身份（群主/管理员/成员） |
| 协议调用 | 105 个 OIDB 协议，发消息 / 禁言 / 踢人 / 改名片 |
| HTTP API | 只监听 `127.0.0.1`，随机 token，`GET /job` 看进度 |
| MCP | stdio JSON-RPC，AI 客户端一行配置接入 |

---


## 为什么不走协议端

市面上另一类做法是：把 QQ 账号登录进一个第三方客户端（NapCat / OneBot 一类），再从协议层导记录。

能做，但代价是这个账号：

- **多一台登录设备**：异地登录、风控、封号面都由协议端承担
- **依赖上游活着**：协议端要持续适配 QQ 版本，上游一停，用户就被冻在某个 QQ 版本上
- **要常驻一个无界面 QQ**：机器上始终跑着第二个客户端

拾笺走另一条路：只在本机 QQ 进程里取一次数据库密钥，之后全部离线读本地库。

- 不新增登录设备，不改变账号的登录状态
- 不依赖任何协议端上游
- 关掉 QQ 也能读（有库即可）

代价是只覆盖 Windows，且 QQ 大版本升级后需要跟着适配密钥与库结构。
这条边界写在这里，方便你按自己的场景选。

---

## 快速开始

### 方式一：直接跑成品

1. 下载 [`dist/Shijian.exe`](dist/Shijian.exe)
2. 启动并登录 QQ（NTQQ）
3. 双击 exe → 「数据源」里选自己的账号 → 读取

不需要管理员权限，不需要安装运行时。

### 方式二：一行安装（PowerShell）

```powershell
irm https://raw.githubusercontent.com/shiroko20061214/shijian/main/install.ps1 | iex
```

装到 `%LOCALAPPDATA%\Shijian\Shijian.exe`，并打印可直接粘贴的 MCP 配置。

---


## Linux（HTTP API）

Linux 版有窗口和纯 API 两种形态：窗口复用同一套界面，API 只监听 127.0.0.1。
MCP 仍然只在 Windows 版里。

`ash
sudo apt install -y python3-venv gdb
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-linux.txt

python3 linux_main.py --db ~/.config/QQ/nt_qq_*/nt_db/nt_msg.db \
    --key '<16位密钥>' --api 8737

# 或者开窗口（需要 GTK/WebKit2）
python3 linux_main.py --ui
`

取密钥（gdb 断点）、systemd、完整端点示例见 [docs/LINUX.md](docs/LINUX.md)。
GitHub Actions 会在 push/打 tag 时自动构建 Linux 包，见 .github/workflows/build-linux.yml。

---

## 给 AI：MCP 接入

程序自带 MCP 服务器（stdio），不需要联网、不需要额外服务：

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

模板见 [`mcp/mcp.json`](mcp/mcp.json)，机器可读的说明见 [`mcp/README.md`](mcp/README.md)。

**工具**（共 17 个）：

```
shijian_sources        列出本机消息库
shijian_open           打开库/会话（path, key?, conv?）
shijian_chats          会话列表
shijian_search         关键词搜索
shijian_messages       翻页读取（images=none|meta|inline）
shijian_export         导出（images 默认 false，可 dry_run）
shijian_job            当前进度（pct / cur / total）
shijian_cancel         立刻停止当前操作
shijian_settings       读/改全部设置
shijian_actions        可执行动作清单
shijian_action         执行任意界面动作
shijian_elevate        以管理员身份重启
shijian_picture_download  联网取图（很慢，看 job）
shijian_qq_status      连接状态
shijian_qq_groups      实时群列表
shijian_qq_key         取数据库密钥
shijian_pictures       图片设置
```

典型流程：

```
shijian_open   {"path": "…\\nt_msg.db", "conv": "group:123456"}
shijian_search {"q": "关键词"}
shijian_export {"conv": "group:123456", "out": "D:\\x.jsonl", "dry_run": true}
shijian_export {"conv": "group:123456", "out": "D:\\x.jsonl"}
```

---

## 给脚本：HTTP API

界面上「设置 → AI 接口」开启，或 `Shijian.exe --api 8737`。
token 在 `%LOCALAPPDATA%\Shijian\api.json`。

```powershell
$t = (Get-Content "$env:LOCALAPPDATA\Shijian\api.json" -Raw | ConvertFrom-Json).token
curl "http://127.0.0.1:8737/health" -H "Authorization: Bearer $t"
```

完整端点、参数上限、编码要求见 [`docs/AI_API.md`](docs/AI_API.md)。
`GET /` 会列出全部端点；`GET /job` 看进度；`POST /cancel` 立刻截断。

---

## 从源码构建

```powershell
python -m pip install -r requirements-desktop.txt
.\build-desktop.ps1
```

需要 Windows x64 + Python 3.12。构建脚本会先做 JS/Python 语法检查，再跑打包版自检。

目录：

```
ntqq/            业务代码（解密、索引、协议、图片、API、MCP）
ntqq/ui/         界面（原生 HTML/CSS/JS，无框架）
native/          随包的两个原生模块（管道与协议转发）
docs/            原理、排错、接口文档
tests/           单元测试
dist/            成品 exe
mcp/             MCP 配置模板与说明
```

---

## 隐私

- 所有解析都在本机完成，程序不发起任何遥测请求
- HTTP API 只监听回环地址，token 每次启动轮换
- 导出的文件由你自己保存；本仓库不含任何聊天数据

---

## 许可

[CC BY-SA 4.0](LICENSE)（署名—相同方式共享）。转载、修改、再分发请保留署名，并以相同协议分发衍生作品。
