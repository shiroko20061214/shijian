# 拾笺 · Codex 交接说明

> 生成：2026-12-08 10:21
> 更新：2026-12-08 11:11（Codex 第 1 轮：日志与 UI 重构）
> **更新：2026-12-08 11:49（Codex 第 2 轮：运行时管理与设置页，已合并）**
> **更新：2026-12-11 19:15（第 5 轮：按外部反馈修接口契约）**
> 第 4 轮：进度条、提权、全接口、CC BY-SA
> 存档：`I:\_NTQQ_BACKUP_20261211_1815`（第 4 轮后）
> 旧存档：`I:\_NTQQ_BACKUP_20261208_1111`（第 1 轮后）
> 前一份：`I:\_NTQQ_BACKUP_20261208_1021`（第 1 轮前）
> 更早：`I:\_NTQQ_BACKUP_20261207_1741`
> 工程目录：`<repo>`

---

## 〇-2、Codex 第 2 轮改了什么（已合并）

### 新架构：通用运行时管理

新增 `ntqq/runtime_setup.py`（227 行），把「下载 node」升级成
**通用 RuntimeManager**，同时管 node 和 python：

```python
PACKAGES = {
    "node":   Node.js 26.14.0   39.2 MB  SHA256 锁定
    "python": Python 3.14.10    14.9 MB  SHA256 锁定
}
```

安装目录：`%LOCALAPPDATA%\Shijian\Runtimes\{node,python}-{version}\`

### 它比我原来的 `nodedl.py` 强在哪

| 能力 | 我的 nodedl | Codex runtime_setup |
|---|---|---|
| SHA256 校验 | ✗ | ✓ 整包校验 |
| 大小校验 | 粗略 | ✓ 精确字节数 |
| 原子发布 | ✗ | ✓ staging → rename |
| 文件锁 | ✗ | ✓ `msvcrt.locking` 防双开 |
| 可取消 | 半支持 | ✓ `_cancel` 事件 |
| 启动验证 | ✓ | ✓ `--version` 比对 |
| 路径穿越防护 | ✓ | ✓ 更严（含符号链接） |
| 发布重试 | ✗ | ✓ 12 次 × 0.4s（Windows 文件锁） |

### 其他新增

| 文件 | 作用 |
|---|---|
| `ntqq/history_client.py` | 155 行，OneBot 历史客户端（从 `desktop_gateway.py` 抽出） |
| `ntqq/desktop_gateway.py` | 8.2 → 0.7 KB，只剩兼容层 |
| `ntqq/ui/settings.js` | 148 行，新「设置」页 |
| `ntqq/ui/settings.css` | 56 行 |
| `tests/test_runtime_setup.py` | 81 行，4 个测试 |

### 界面变化

`index.html` 新增第三个导航项「设置」：

```
数据源 / 会话查看器 / 设置
                          └─ 运行时环境列表（node / python）
                             重新检测 · 打开目录 · 安装
```

### 我做的合并工作

**问题**：两套运行时系统并存，`qqhook.node_exe()` 只认 `nodedl`，
看不到 Codex 装到 `Runtimes\` 的 node。

**解决 1**：`nodedl.find_node()` 改成 5 级优先级

```
1. runtime_setup 校验过的（Runtimes\node-26.14.0\）  ← 最优先
2. nodedl 自己下载的（Shijian\node\）
3. 环境变量 NODE_EXE
4. PATH 里的 node
5. 本机 原生模块（开发期）
```

**解决 2**：`Desktop.dep_status / dep_install_node / dep_node_progress`
改成复用 `RuntimeManager`，不再维护两套安装逻辑。

原来的「直连 QQ」卡片按钮仍可用，只是后端换成 Codex 的加密校验流程。

### 验证结果

```
13 个单测全过（含 Codex 新增的 4 个）
打包 16.0 MB  self-test 0
--grab-key    DBKEY=<DBKEY>
--test-direct [5] db_key: ok=True
GUI 冒烟      ✓ 正常

exe 内含全部模块：
  ntqq.runtime_setup / ntqq.history_client / settings.js / settings.css
  ntqq.nodedl / ntqq.pipeclient / ntqq.injector / ntqq.nativebundle
  shijian-core.dll / .node
```

---

## 〇、Codex 第 1 轮改了什么（已合入并验证）

### 改动的文件

| 文件 | 变化 | 内容 |
|---|---|---|
| `ntqq/log.js` | 7.6 → 3.4 KB | 精简 240 行 → 80 行 |
| `ntqq/log.css` | 3.4 → 2.0 KB | 精简 |
| `ntqq/ui/app.js` | 36.4 → 39.7 KB | 增加 |
| `ntqq/ui/style.css` | 11.5 → 15.5 KB | 增加 |
| `ntqq/ui/index.html` | 8.0 → 8.5 KB | 日志面板结构改 |
| `ntqq/desktop_ui.py` | **新增 1.8 KB** | 抽出 UI 渲染 + 原生保存对话框 |
| `ntqq/desktop_app.py` | 43.6 → 43.0 KB | 精简 |

### 三处改进（质量不错，已保留）

**1. 日志导出改原生对话框**（`desktop_ui.py: save_log`）

```python
window.create_file_dialog(webview.FileDialog.SAVE, ...)
# 原子写：tempfile.mkstemp + os.replace
```

原来是 `<a download>`，pywebview 里体验差。

**2. 日志渲染性能**

```js
if (!scheduled) { scheduled = true; requestAnimationFrame(paint); }
body.replaceChildren(fragment);              // 而非 innerHTML
if (atEnd) body.scrollTop = body.scrollHeight;  // 只在贴底时自动滚
```

- `requestAnimationFrame` 合并连续 push
- `DocumentFragment` 批量插入
- **只在用户已滚到底才自动滚**（原来强制滚，看历史会被打断）

**3. 抽出 `ntqq/desktop_ui.py`**

`render(ui, archive=False)`，`desktop_app.py` 和 `archive_app.py` 共用。

### 一个功能回退（可补）

原来的 `LOG.show()` / `LOG.isHidden()` —— **有错误时自动展开日志面板**被删了。

现在错误只让 `#logCount` 变红，不自动弹。

已确认无悬空引用（`app.js` 只调 `info/warn/error/debug`，与 `log.js` 导出完全匹配）。

### 未受影响的（已验证）

```
native\shijian-core.dll     243.0 KB   ✓ 在
native\shijian-helper.node    299.5 KB   ✓ 在
nativebundle.status() → source: bundle

attach: True  账号 <QQ>
密钥: '<DBKEY>'
群列表: 174 个
```

### 重新打包

```
dist\Shijian.exe    16 MB    10:56:30   self-test: 0
```

---

## 一、这个项目是什么

Windows 桌面工具「拾笺」，读本机 NTQQ 的加密聊天库，支持搜索、过滤、导出。

核心突破：**不需要 原生模块 服务**，自己注入 QQ 进程走 OIDB 协议拿密钥。

---

## 二、当前状态（可运行）

| 项 | 状态 |
|---|---|
| `dist\Shijian.exe` | **16 MB**，self-test 通过 |
| 取数据库密钥 | ✅ 4 秒（注入 4s + OIDB 0.1s） |
| 实时群列表 | ✅ 174 个群，0.3 秒 |
| 群成员 | ✅ 500 个 uid |
| 发消息 | ✅ 服务端正确解析 |
| 踢人 / 禁言 / 改名片 | ✅ 协议格式正确 |
| 前端运行日志 | ✅ 底部面板，13/13 检查通过 |

---

## 三、架构（重要，优化时不要破坏）

```
Shijian.exe (Python 3.12 + pywebview)
    │
    ├─ ntqq/injector.py     手工 PE 映射注入
    │     VirtualAllocEx → 写 PE 头+节 → 重定位(827) → 修 IAT(100)
    │     → CreateRemoteThread 调 DllMain
    │     ⚠️ 关键：原生模块 的 loadModuleManual 不修 IAT，
    │        直接用会崩 QQ（0xC0000409）。必须自己修。
    │
    ├─ native/shijian-core.dll   已注入到 QQ 内存
    │     └─ 建管道 \\.\pipe\mojo.{pid}.control
    │
    ├─ ntqq/pipeclient.py   纯 Python 管道客户端
    │     ⚠️ 必须用 FILE_FLAG_OVERLAPPED
    │     ⚠️ INVALID_HANDLE_VALUE = 0xFFFFFFFFFFFFFFFF（不是 -1）
    │     帧格式：40 字节头 + cmd + msg + body
    │
    └─ ntqq/qqclient.py     高层协议封装
          OIDB 格式：1=command 2=sub 3=errorCode 4=body
          serviceCmd = "OidbSvcTrpcTcp.0x{cmd:X}_{sub}"
```

---

## 四、依赖情况

| 依赖 | 大小 | 说明 |
|---|---|---|
| Python | — | 已编译进 exe |
| native `.node` + `.dll` | 543 KB | 已打进 exe（`_MEIPASS/native`） |
| **Node.js** | 33 MB | ⚠️ **只有注入时需要**，有自动下载按钮 |

Node 只在 `qqhook.inject()` 里用（加载 `.node` 原生模块）。
取密钥、发消息、群管理全部纯 Python。

自动下载：`ntqq/nodedl.py`，界面「直连 QQ」卡片上的「下载 Node」按钮。
便携 zip，解压到 `%LOCALAPPDATA%\Shijian\node`，不写注册表。

---

## 五、可优化的地方（建议优先级）

### P0 — 彻底去掉 Node 依赖

**目标**：不再需要 33 MB 的 Node.js。

`ntqq/injector.py` 已经完整实现了：
- PE 头解析
- 节映射
- 重定位（827 条 DIR64）
- **IAT 修复（100 个 kernel32 函数）**
- 远程调用 DllMain

现在的问题是：DLL 文件由 `qqhook.inject()` 通过 node → `.node` 模块 → `loadModuleManual` 传入。

**可以改成**：Python 直接读 DLL 文件字节 → 用 `injector.inject()` 送进 QQ。

需要验证的点：
1. `loadModuleManual` 除了映射，是否还做了别的准备（如 `exceptionTable`）
2. `injector.inject()` 目前的 `call_entry` 是否等价于 addon 的处理

代码位置：`ntqq/injector.py` 里 `inject(dll, pid, call_entry, timeout_ms)`，
现在它接收的是 **DLL 路径**，可以直接用。

**如果这条走通，exe 只需 16 MB 且零外部依赖。**

### P1 — 群成员名字

`FetchGroupMemberListPage (4071/3)` 只返回 uid，名字字段号没提取出来。

现有资源：`ntqq/localprofile.py` 能读本机 `profile_info.db`
（`profile_info_v6`，49,526 条昵称），可以用 uid → QQ → 昵称 补全。

或者继续逆向 `D:\原生模块\index.mjs` 里
`protobuf_encode_OidbGroupMemberListBody`。它的写法和别的不一样
（用 `field201` 之类的间接引用），当时的提取脚本没抓住。

### P2 — 群详情 / 消息元素 / 撤回

| 项 | 现状 |
|---|---|
| 群详情 `2189/0` | 返回 status=69，`field1=537099973` + `config{uin, flags}` 结构不对 |
| 消息元素 | 只支持纯文本，`Elem` 的其他分支（图片/语音/文件）未实现 |
| 撤回 | 协议已定位 `trpc.msg.msg_svc.MsgService.SsoGroupRecallMsg` |
| 历史消息 | 协议已定位 `trpc.msg.register_proxy.RegisterProxy.SsoGetGroupMsg` |

### P3 — 前端细节

- `ntqq/ui/app.js` 34 KB，单文件，可以拆
- 日志面板已有，但没做虚拟滚动（超过 600 条会重新渲染）
- 会话列表首次加载 3000 条，可以改流式

---

## 六、关键常量（别改错）

```
PIPE_MAGIC       = 827344977
帧头              = 40 字节 "<IHHIIIIIIQ"
管道名            = \\.\pipe\mojo.{pid}.control / .recv
op: 1=hello(服务端推) 2=请求 3=ACK 4=回复 7=登录
flags: 1=WantReply 4=LoggedIn

注入               DLL 入口 RVA 0x13098，size_of_image 0x42000
                  重定位 827 条，IAT 100 个（只有 KERNEL32）
                  image_base 0x180000000
```

---

## 七、数据库结构备忘

```
nt_msg.db          1024 字节自定义头 + SQLCipher4
  [47:175]         NTQQ 的 db_salt（128 个 hex 字符）← OIDB 3294 要用
  [1024:1040]      SQLCipher 真正的 salt（16 字节）

group_msg_table   .40027=群号(有索引) .40800=protobuf .45002=类型
                  .45101=文本 .40003=seq .40050/.40058=时间
                  ⚠️ ORDER BY 必须走索引，否则全表扫描会报 malformed
c2c_msg_table     .40030 = 对端 QQ

group_info.db     group_list: 60001=id 60007=名 60010=人数 60017=创建
profile_info.db   profile_info_v6: 1002=QQ 1000=UID 20002=昵称
                  20009=备注 20011=签名 20004=头像
```

---

## 八、目录结构

```
ntqq-toolkit\
├── ntqq\
│   ├── injector.py        ★ 手工 PE 映射（P0 优化的核心）
│   ├── pipeclient.py      ★ 纯 Python 管道
│   ├── qqclient.py        ★ 协议封装
│   ├── qqhook.py          native 定位 + 注入调度
│   ├── nodedl.py          Node 便携版下载器
│   ├── nativebundle.py    native 文件查找
│   ├── oidb.py            105 个协议注册表
│   ├── remotecall.py      远程调用函数
│   ├── desktop_app.py     主应用（1000 行）
│   ├── desktop_store.py   索引与分页
│   ├── chats.py           数据库读取
│   ├── localprofile.py    本机昵称库
│   ├── qlogo.py           头像
│   ├── loginstate.py      登录检测
│   ├── fridakey.py        ⚠️ 已弃用（不再被调用，可以从 spec 删）
│   └── ui\
│       ├── index.html
│       ├── app.js         34 KB
│       ├── style.css
│       ├── log.js         日志面板
│       └── log.css
├── native\                ★ 原生模块 的 2 个文件（543 KB）
├── docs\
│   ├── NATIVE_PROGRESS.md   ← 完整技术文档，先看这个
│   └── oidb_commands.json     105 个协议
├── dist\Shijian.exe       16 MB
├── Shijian.spec           打包配置
└── desktop_main.py        入口（--self-test / --grab-key / --test-direct）
```

---

## 九、调试命令

```powershell
# 自检
dist\Shijian.exe --self-test

# 取密钥（会打印注入详情）
dist\Shijian.exe --grab-key "%USERPROFILE%\\Documents\Tencent Files\<QQ>\nt_qq\nt_db\nt_msg.db"

# 直连诊断（复现 GUI 路径）
dist\Shijian.exe --test-direct "%USERPROFILE%\\Documents\...\nt_msg.db"

# 日志
%TEMP%\shijian_key.log
```

模块单独测：

```powershell
$env:PYTHONIOENCODING="utf-8"
python -m ntqq.nodedl
python -m ntqq.nativebundle
python -m ntqq.pipeclient 22000 --connect
```

---

## 十、踩过的坑（请勿重犯）

| 坑 | 正确做法 |
|---|---|
| 原生模块 的 `loadModuleManual` 不修 IAT | 必须自己修，否则 0xC0000409 |
| Python `CreateFileW` 连管道报 231 | 用 `FILE_FLAG_OVERLAPPED` |
| ctypes 里判 `INVALID_HANDLE_VALUE` | 是 `0xFFFFFFFFFFFFFFFF`，不是 `-1` |
| `PRAGMA key = ?` | SQLCipher 不支持绑定，要拼字符串 |
| `ORDER BY COALESCE(...)` | 破坏索引，改 `ORDER BY [40003]` |
| 全速复制 4.6 GB 库 | QQ 会卡死，要限速（`pause=0.020`） |
| 管道断开后重连 | `SEM_TIMEOUT(121)`，必须 unload + 重新注入 |
| 客户端发 hello | 服务端主动推，客户端只等 |
| `process.dlopen` 用反斜杠 | 必须 `.replace(/\\/g, "/")` |
| PyInstaller 里写 `_MEIPASS/tools` | 只读，写到 `%TEMP%` |
| `struct.pack("<IHHIIIIIQ")` | 少一个 I，应是 `"<IHHIIIIIIQ"` |

---

## 十一、绝不能动的东西

```
%USERPROFILE%\\Documents\Tencent Files\<QQ>\nt_qq\nt_db\nt_msg.db        4.63 GB 原始库
%USERPROFILE%\\Documents\Tencent Files\<QQ>\nt_qq\nt_db\.nt_msg_work.db  4.62 GB 缓存
```

缓存重建要 158 秒，别删。

---

## 十二、验证要求

改动后必须保持这三条绿：

```powershell
python `
  <旧工作目录>/verify_delivery.py
```

另外新增的两条：

```powershell
dist\Shijian.exe --self-test                               # 退出码 0
dist\Shijian.exe --test-direct <db路径>                     # [5] db_key: ok=True
```

---

## 〇-3、第 4 轮改了什么（2026-12-11）

### 1. 界面文案

用户可见处不再出现「注入」：统一说「连接 QQ」「载入模块」。
`injector.py` 这类文件名保留（工程标识，不影响界面）。

同时删掉三个入口：首页「在线会话」、直连卡「在线工具」（OIDB 手调窗）、
密钥弹窗里的「读取在线会话」。能力没删：

- OIDB 任意调用 → `POST /action {"name":"qq_call","args":[...]}`
- 本机协议端历史 → `_automatic()` 的 `step=history` 分支仍在（很少走到）

### 2. 进度条

原来只有一行转圈文字。现在后端维护一份结构化进度：

```python
self._prog = {"phase", "cur", "total", "pct", "at"}
```

- 文字里的 `1234 / 5000` 会被正则解析成百分比，各模块原有文案不用改
- 也接受 dict：`_set_status({"text": "...", "cur": n, "total": m})`
- `Desktop.job()` 对外暴露：`{busy, text, phase, cur, total, pct, cancelling}`

界面 `busy()` 每 350ms 轮询 `job()`，画圆环 + 进度条 + `已处理 x / y`。
百分比未知时圆环转圈、条走 indeterminate 动画。

**三处读同一份**：界面、`GET /job`、MCP `shijian_job`。

### 3. 提权

新增 `Desktop.elevate()`：`ShellExecuteW("runas")` 拉起自己，1.2 秒后旧进程退出。
窗口标题带「（管理员）」。设置页新增「运行权限」卡片。

### 4. WinError 5 的真实原因

```
[WinError 5] 拒绝访问：
'...\.building' -> '...\messages.sqlite'
```

不是权限不够，是**目标文件还被别人打开着**（sqlite 连接 / 上次读句柄没释放）。
`os.replace` 在 Windows 上遇到占用就是 WinError 5。

修法：`Desktop._publish()` —— 退避重试 12 次（0.15~0.6s），仍失败才先删再换，
最后给出可执行的提示（关其它窗口 / 提权）。

### 5. 全部设置、全部操作

新增 `ntqq/appsettings.py`，四组设置一份真值：

```
pictures  图片（沿用 picture_prefs.json）
api       端口、是否随程序启动
view      在线头像、头像尺寸   ← 在线头像默认开，且会记住
app       杂项
```

- 界面：`settings_all()` / `save_settings(patch)`
- HTTP：`GET/POST /settings`、`GET /actions`、`POST /action`、`POST /elevate`
- MCP：`shijian_settings`、`shijian_actions`、`shijian_action`、`shijian_elevate`
- 通用动作挡掉 `run` / `_shutdown` / `do_action`，其余界面方法都能调

### 6. 图片下载：明说要等

- 导出会话时弹窗多一个「同时下载图片」勾选，写明每张 2~15 秒
- `chats.export_conversation` 每下一张就报 `正在下载图片 i / cap（上限）`
- `Desktop.picture_download()` 现在真的会下载（段里带 `pic_urls` 时），
  不再只是查本地缓存；不带 url 的只回本地命中
- MCP `shijian_export` 描述、`shijian_picture_download` 描述都标了「很慢」

### 7. 协议

`LICENSE` 换成 CC BY-SA 4.0（官方 legalcode 原文 22 KB，随 exe 分发）。
「关于拾笺 → 开源组件及许可证」第一段就是本项目协议。
README 增加「许可」节。

### 验证

```
tools/_verify_round4.py   PASS 8/8    进度、设置、动作、危险名拦截
tools/_verify_api4.py     PASS 8/7    /job /settings /actions /action /elevate
tools/_verify_mcp4.py     PASS 7/7    MCP 新工具与错误路径
tools/_verify_exe4.py     PASS 8/7    打包版 MCP/HTTP/内置 LICENSE
tools/_check_ids.py       OK          JS 引用的 id 全在
tools/_check_wording.py   OK          渲染结果无「注入/在线工具/在线会话」
tests                    13 passed
dist\Shijian.exe --self-test  0
```
### 8. 取消：点了就停

原来只是置一个 flag，等循环自己走到检查点；遇到 fts rebuild（C 层）
或卡在 socket 里的下载，就会一直转。

现在四层一起下手：

| 层 | 动作 |
|---|---|
| 界面 | 点取消立刻把浮层收掉、`state.busy=false`、toast「已停止」 |
| 循环 | `_check()` 抛 `InterruptedError`；`chats.py` 里 4 处 `KeyboardInterrupt` 也换了 |
| 网络 | 下载改成 64 KB 分块读，`pictures.abort_streams()` 关响应体，立刻断 |
| 索引 | `build_fts` 改**子进程**（`Shijian.exe --fts`），取消直接 `terminate()` |

fts 必须走子进程的原因：trigram rebuild 在 C 层跑、占着 GIL，
进程内既打断不了也挡不住界面卡顿。

`POST /cancel` 与 MCP `shijian_cancel` 走同一条路径，返回立即，不等收尾。
重复取消返回 `already:true`。

---

## 〇-4、第 5 轮：外部开发者反馈修复（2026-12-11）

来源：`shijian-export/205032330/开发者反馈.md`（纯 HTTP 导出一个 1421 条群被卡住）。

### 已修

| 反馈 | 处理 |
|---|---|
| P0-1 cancel 哑的 | 上轮已做四层截断；本轮补回执：`cancel_at`、`/job.cancel_requested_at`、`POST /job/cancel` |
| P0-1 取消后文件 0 字节 | 导出逐行写、`stats` 实时回写条数；取消返回 `partial:true` + 已写入条数，文件保留 |
| P0-2 export 默认下图 | API/MCP 的 `images` 默认 **false**（只有显式 true 才下）；响应回 `images_effective` / `images_source`；GUI 勾选框默认不勾 |
| P0-2 无预览 | `POST /export {"dry_run":true}` → 消息数、图片数、预估秒数 |
| P0-3 `/messages` 静默 60 | 回 `limit_requested` / `limit_applied` / `truncated_by:"server_cap"` |
| P1-4 cursor 要自己编码 | 回 `next_url`（已 URL 编码）；`next` 原样保留 |
| P1-5 一页 1 MB base64 | `?images=none|meta|inline`，默认 **meta**（无 data） |
| P1-6 戳一戳被标视频 | `type_label:"戳一戳"`、`extra.event:"poke"`；有文字的 type 8 标 `system` |
| P1-7 引用回复被标卡片 | `type_label:"引用回复"`、顶层 `extra.reply_to{sender_uid,text,msg_type}` |
| P2-9 坏 JSON 说不清 | 自动剥 UTF-8 BOM；仍失败回前 64 字节 hex；支持 form-urlencoded |
| P2-10 token 轮换 | `GET /health` 带 `token_fingerprint`；401 直接写 api.json 路径 |

### 本轮没做（记下来，别当成已完成）

- `nickname` / `recorded_nickname` / `role_at_send` 仍然依赖本机资料库，未自动补
- `qq_group_members` 的 `name/card/uin` 仍是空（协议只回 uid）
- `/export` 的 `start`/`end` 区间、`since_seq` 增量、`sha256` 回执、`md` 格式
- `/job` 的 `job_id` / `phase_history`

### 验证

```
tools/_verify_feedback_api.py   9/9   limit 契约、next_url、BOM、表单、指纹、取消别名
tools/_verify_cancel2.py        7/7
tools/_verify_api4.py           8/7
tools/_verify_mcp4.py           7/7
tools/_verify_exe4.py           8/7
单测                            13 passed
```

---
