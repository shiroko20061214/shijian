# 拾笺 · AI 接口

两种接入方式：**MCP**（给 AI 客户端）或 **HTTP API**（给脚本）。

---

## 一、MCP（推荐，AI 直接调用）

MCP = Model Context Protocol，Claude Desktop / Cursor / Continue 等原生支持。
走 stdio + JSON-RPC，不占端口，不需要开 GUI。

### 配置

在 AI 客户端的 MCP 配置文件里加：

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

把 `command` 换成你机器上的实际路径。

常见位置：

| 客户端 | 配置文件 |
|---|---|
| Claude Desktop | `%APPDATA%\Claude\claude_desktop_config.json` |
| Cursor | `.cursor/mcp.json` 或全局设置 |
| Continue | `~/.continue/config.json` |

### 提供的工具

| 工具 | 作用 |
|---|---|
| `shijian_sources` | 列出本机消息库 + 运行中的 QQ |
| `shijian_open` | 打开库并建索引（可只开一个会话） |
| `shijian_chats` | 列出会话（群/私聊，含消息数） |
| `shijian_search` | 搜索：关键词 / 发送者 / 类型 / 身份 / 日期 |
| `shijian_messages` | 按会话翻页 |
| `shijian_export` | 导出 jsonl / csv / txt |
| `shijian_qq_status` | 直连状态 |
| `shijian_qq_groups` | 实时群列表（含人数） |
| `shijian_qq_key` | 取数据库密钥 |
| `shijian_pictures` | 图片设置读写 |

### 典型对话

```
用户：看看我 QQ 里最近的群消息

AI：→ shijian_sources
     找到 2 个消息库：
     · QQ <QQ>  4736 MiB（登录中）
       %USERPROFILE%\\Documents\Tencent Files\<QQ>\nt_qq\nt_db\nt_msg.db

AI：→ shijian_open {path: "F:\...\nt_msg.db", conv: "group:<GROUP_ID>"}
     已打开会话 group:<GROUP_ID>
     消息 153,059 条

AI：→ shijian_messages {conv: "group:<GROUP_ID>", limit: 10}
     · 2026-11-29 05:11:05 <TARGET_UID>: 你妈死了
     ...
```

---

## 二、HTTP API（给脚本）

### 启动

**方式 A**：GUI 设置页 →「AI 接口」→ 勾选「启动时开启 HTTP API」

**方式 B**：命令行

```powershell
dist\Shijian.exe --api 8737
```

**方式 C**：Python 直接跑

```powershell
python -m ntqq.api 8737
```

### 鉴权

每次启动生成随机 token，写入：

```
%LOCALAPPDATA%\Shijian\api.json
```

```json
{
  "token": "InCMVtC--GSZa9it5gI66KWn5GZFP7Il",
  "port": 8737,
  "host": "127.0.0.1"
}
```

请求带 `Authorization: Bearer <token>`，或 `?token=<token>`。

`/health` 不需要 token（用于探活）。

### 端点

| 方法 | 路径 | 参数 |
|---|---|---|
| GET | `/health` | — |
| GET | `/` | 服务信息 + 端点列表 |
| GET | `/sources` | — |
| POST | `/open` | `{path, key?, conv?}` |
| GET | `/chats` | — |
| GET | `/messages` | `?conv=&q=&sender=&type=&role=&start=&end=&limit=&cursor=` |
| GET | `/chats/{conv}/count` | — |
| POST | `/export` | `{conv, out, fmt?}` |
| GET | `/qq/status` | — |
| POST | `/qq/attach` | — |
| GET | `/qq/key` | `?path=` |
| GET | `/qq/groups` | — |
| GET | `/pictures/prefs` | — |
| POST | `/pictures/prefs` | `{online?, export_images?, ...}` |

### 返回格式

统一：

```json
{"ok": true, "data": ...}
{"ok": false, "error": "具体原因"}
```

### 示例

```powershell
$j = Get-Content "$env:LOCALAPPDATA\Shijian\api.json" -Raw | ConvertFrom-Json
$h = @{Authorization = "Bearer $($j.token)"}
$base = "http://127.0.0.1:$($j.port)"

# 取密钥（约 3 秒，含连接）
Invoke-RestMethod "$base/qq/key?path=%USERPROFILE%\\Documents\Tencent Files\<QQ>\nt_qq\nt_db\nt_msg.db" -Headers $h

# 打开一个群（约 25 秒）
Invoke-RestMethod "$base/open" -Method Post -Headers $h -ContentType application/json `
  -Body '{"path":"%USERPROFILE%\\Documents\\Tencent Files\\<QQ>\\nt_qq\\nt_db\\nt_msg.db","conv":"group:<GROUP_ID>"}'

# 搜索
Invoke-RestMethod "$base/messages?q=测试&limit=10" -Headers $h

# 实时群列表
Invoke-RestMethod "$base/qq/groups" -Headers $h
```

Python 版：

```python
import json, os, urllib.request

info = json.load(open(os.path.expandvars(r"%LOCALAPPDATA%\Shijian\api.json"), encoding="utf-8"))
base = f"http://127.0.0.1:{info['port']}"

def api(path, body=None):
    req = urllib.request.Request(
        base + path,
        data=json.dumps(body).encode() if body else None,
        headers={"Authorization": "Bearer " + info["token"],
                 "Content-Type": "application/json"},
        method="POST" if body else "GET")
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())

print(api("/qq/groups")["data"]["groups"][:3])
print(api("/messages?q=测试&limit=5")["data"]["items"])
```

---

## 三、性能参考（实测）

| 操作 | 耗时 |
|---|---|
| 取密钥 | 2.8 秒（首次）→ 之后 0.1 秒 |
| 实时群列表（174 群） | 0.3 秒 |
| 打开单会话（15 万条） | 首次 25 秒，之后 0.8 秒（有缓存） |
| 下载一张图片（联网） | 2~15 秒（很慢，见第六节） |
| 搜索（15 万条库） | < 1 秒 |
| 翻页 | < 0.2 秒 |

---

## 四、注意

**关于 `conv` 参数**

格式 `group:<群号>` 或 `private:<QQ号>`。

传 `conv` 只索引一个会话，25 秒，QQ 运行中也能读（走缓存副本）。
不传则索引整库，约 60 秒，**需要 QQ 完全退出**（它独占数据库文件）。

**关于密钥**

不传 `key` 时自动向已登录的 QQ 请求（OIDB 3294/2）。
需要 QQ 已启动并登录。取到后 0.1 秒内可重复使用。

**关于隐私**

API 只监听 `127.0.0.1`，外部网络访问不到。
token 每次启动重新生成，旧 token 自动失效。

---

## 五、进度、设置与任意动作

长操作（打开大库、导出、下图片）不要在请求里干等，用轮询：

```http
GET /job
→ {"ok":true,"data":{"busy":true,
   "text":"正在下载图片 3 / 20（每张 2~15 秒）",
   "pct":15.0,"cur":3,"total":20,"cancelling":false}}
```

`pct` 为 `null` 表示这一步还量化不了（界面显示成不确定进度）。
取消：`POST /action {"name":"cancel"}`。

### 设置：一次拿全，按组改

```http
GET  /settings
POST /settings   {"view":{"online_avatars":false},"api":{"enabled":true,"port":8737}}
```

四组：`pictures`（图片）、`api`（接口）、`view`（外观）、`app`（杂项）。
界面里点的开关和这里改的是同一份值，改完界面立刻能看到。

### 任意动作

```http
GET  /actions                 # 列出全部动作名
POST /action {"name":"qq_group_list"}
POST /action {"name":"qq_send_group","args":["<GROUP_ID>","测试"]}
```

界面上的每个操作都是一个动作，参数原样透传。
只有 `run` / `_shutdown` 这类会立即结束进程的名字被挡掉。

### 立刻停止

```http
POST /cancel
→ {"ok":true,"data":{"stopped":true,"already":false}}
```

点了就停，不等收尾：置取消位 → 关掉正在读的网络响应 → 杀掉后台补索引的子进程
→ 窗口提到最前。读取、导出、下载图片都会在 1 秒内截断。
已经在停止中再调一次返回 `already:true`。

### 提权

写入被拒（`WinError 5 拒绝访问`，常见于索引文件被占用或目录受保护）：

```http
POST /elevate
→ 已请求管理员权限，程序会自动重启
```

---

## 六、图片下载：先说清楚很慢

```http
POST /pictures/download
{"items":[{"md5":"...","pic_urls":{"198":"/download?..."}}]}
```

- **每张 2~15 秒**（图床限速 + 链接鉴权），几十张就是几分钟
- 已在本机 QQ 缓存里的直接命中，不会重复下载
- 受 `pictures.max_per_load`（每批上限）、`max_bytes`（单张上限）、
  `timeout` 约束
- 进度看 `GET /job`，`text` 里带 `i / n`

导出时也可以带图片：`POST /export {"conv":...,"out":...,"images":true}`，
同样很慢，同样用 `/job` 看进度。

---

## 七、接口契约（参数上限 / 默认值 / 编码）

### `/messages`

| 参数 | 默认 | 硬顶 | 说明 |
|---|---|---|---|
| `limit` | 50 | **60** | 超过会被截到 60，响应里 `limit_applied` 会告诉你 |
| `cursor` | 空 | — | 上一页的 `next` 原样回传，是 `"[时间, 序号]"` 的字符串 |
| `images` | `meta` | — | `none` / `meta` / `inline` |
| `order` | `desc` | — | `asc` 最早在前 |

响应：

```json
{
  "items": [...],
  "total": 1421,
  "limit_requested": 100,
  "limit_applied": 60,
  "truncated_by": "server_cap",
  "images": "meta",
  "next": "[1792849818, 1362]",
  "next_url": "/messages?conv=group%3A205032330&limit=60&images=meta&cursor=%5B1792849818%2C+1362%5D"
}
```

**翻页优先用 `next_url`**，已经做好 URL 编码，不用自己拼 `cursor`。

`images=meta` 时每条消息的 `pictures[]` 只有 `md5 / width / height / state / path / can_download`，
不带 `data`，一页几十 KB。要像素才用 `inline`（每张最多 400 KB）。

### `/export`

```http
POST /export {"conv":"group:205032330","fmt":"jsonl","out":"D:\\x.jsonl","images":false}
→ {"out":"...","count":1421,"partial":false,"images":"",
   "images_effective":false,"images_source":"default","bytes":812345}
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `images` | **false** | 只有显式 `true` 才会逐张下图（每张 2~15 秒） |
| `dry_run` | false | 只统计，不写文件 |
| `fmt` | jsonl | jsonl / csv / txt |

先来一发 dry_run，别拿生产脚本试：

```http
POST /export {"conv":"group:205032330","dry_run":true}
→ {"dry_run":true,"messages":1421,"images":948,
   "est_seconds":[1896,14220],"would_download_images":false}
```

取消时返回 `partial:true` 与已写入条数；文件是逐行写的，**已完成部分保留**。

### `/cancel`（或 `/job/cancel`）

```json
{"ok":true,"data":{"stopped":true,"already":false,
 "cancel_at":"2026-12-11T18:24:10Z","accepted":true}}
```

`/job` 里对应 `cancel_requested_at`，能区分「没收到」和「收到了没生效」。

### 错误与鉴权

- 401 会直接告诉你去读 `%LOCALAPPDATA%\Shijian\api.json`
- `GET /health` 带 `token_fingerprint`（4 位），脚本可比对后自动重读
- 请求体支持 `application/x-www-form-urlencoded`（`name=cancel&args=[]`）
- JSON 带 UTF-8 BOM 会给出明确提示 + 前 64 字节十六进制

### 事件类型

| 场景 | `type_label` | `extra.event` |
|---|---|---|
| 戳一戳 | 戳一戳 | `poke` |
| 其他系统提示 | 系统 | `system` |
| 引用回复 | 引用回复 | — （见 `extra.reply_to`） |

引用回复顶层多给一个：

```json
"reply_to": {"sender_uid":"u_xxx","text":"@小x呆猫命","msg_type":1}
```
