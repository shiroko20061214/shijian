# 拾笺 · Shijian macOS 使用指南

> macOS 平台适配、`.app`/`.dmg` 打包与 AI MCP 增强工具由 **一千只纸鹤** 基于原项目开发，遵循原项目 [GPL-3.0](../LICENSE) 开源许可。

本指南介绍在 macOS（Apple Silicon / Intel）上运行拾笺桌面端、首次提取 QQ / 微信数据库密钥、配置 MCP 与打包 `.app`/`.dmg` 的完整流程。

---

## 1. 环境准备

如果使用预构建的 `.dmg` 安装包，可直接将 `Shijian.app` 拖入 `/Applications`。  
如需从源码运行或执行密钥提取脚本，推荐使用 `uv` 创建 Python 3.12 虚拟环境：

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements-macos.txt
```

---

## 2. 首次获取数据库密钥（一次性）

密钥获取成功后会自动加密保存在 **macOS 系统钥匙串（Keychain）** 中（不落明文文件），**后续日常使用、微信 WAL 增量同步与 MCP 查询均无需重复获取，也无需关闭 SIP**。

### 2.1 QQ（NTQQ，全程无需关闭 SIP）

完全退出 QQ 后运行：

```bash
.venv/bin/python tools/macos_qq_grab.py
# 如果你的 QQ.app 不在 /Applications/QQ.app（例如在外置硬盘或自定义目录），可指定路径：
# .venv/bin/python tools/macos_qq_grab.py --qq-app /path/to/QQ.app
```

脚本会创建一个临时 ad-hoc 签名的 QQ 副本并用 LLDB 挂载捕获（不改动原 `QQ.app`）。在弹出的临时窗口正常登录一次，待终端提示捕获成功后关闭窗口，脚本会自动校验并将 `dbKey` 写入 macOS 系统钥匙串（服务名 `Shijian/QQ/Keys`）。

---

### 2.2 微信 4.x（仅首次需要临时关闭 SIP）

> [!CAUTION]
> **安全提醒**：由于 macOS 的 Hardened Runtime 与 SIP 保护机制，读取微信进程内存中的数据库密钥需要**短暂关闭 SIP**。
> - **SIP 只能临时关闭，绝对不要长期保持关闭状态！**
> - 详细开关步骤与风险提示请阅读 👉 **[macOS 临时关闭与重新开启 SIP 教程](MACOS_SIP.md)**。
> - 提取到密钥并确认拾笺可用后，**务必立刻重新开启 SIP（`csrutil enable`）**。

#### 第一步：临时关闭 SIP
请先按照 [macOS 临时关闭与重新开启 SIP 教程](MACOS_SIP.md) 进入恢复模式执行 `csrutil disable` 并重启回到桌面。

#### 第二步：提取微信 4.x 数据库密钥

**方式 A：使用内置扫描脚本（优先尝试）**
1. 保持本机微信 4.x 已登录并在运行状态；
2. 在项目根目录执行：
   ```bash
   sudo .venv/bin/python tools/macos_grab_keys.py
   ```
3. 若扫描成功，密钥会自动写入 macOS 系统钥匙串（服务名 `Shijian/WeChat4/Keys`）。

**方式 B：微信 4.1.x / 4.2.x 硬件断点捕获账号主密钥（当方式 A 未命中时）**

新版 macOS 微信 4.1.x / 4.2.x 不再把原始解密密钥常驻在静态内存中，而是在登录打开数据库时通过 `CCKeyDerivationPBKDF`（PBKDF2-HMAC-SHA512，256,000 轮）使用 **32 字节（64 位十六进制）账号主密钥**派生各个分库密钥：

1. 可借助开源辅助工具（例如 [TraceMemo](https://github.com/Wxw-Gu/TraceMemo) 提供的 `xkey_helper`）在微信登录瞬间捕获 64 位十六进制账号主密钥（`account` key）：
   - 先退出微信，重新打开微信停留在登录界面；
   - 运行捕获工具监听微信进程，再点击「进入微信 / 登录」；
   - 终端会输出类似 `{"success":true,"key":"<64位十六进制密钥>","keyKind":"account"}` 的结果。
2. 拿到 64 位主密钥后，用下面这条命令将其**安全写入 macOS 系统钥匙串**（拾笺会自动为该账号全部 `message_*.db` / `contact.db` 完成 PBKDF2 派生与校验，不写入任何明文文件）：
   ```bash
   .venv/bin/python -c '
   import getpass
   from ntqq import keychain, wechat4_pc
   k = getpass.getpass("粘贴 64 位微信主密钥（输入不回显）: ").strip().lower()
   assert len(k) == 64, "密钥应为 64 位十六进制字符"
   keychain.save_json_map(wechat4_pc.WX_KEYCHAIN_SERVICE, {"_account_master_key": k})
   print("已安全写入 macOS 系统钥匙串。")
   '
   ```
   > 如不想写入钥匙串，也可以在每次启动时通过环境变量 `SHIJIAN_WECHAT_KEY=<64位密钥>` 临时传入。

#### 第三步：验证并立刻重新开启 SIP（必做！）
1. 启动拾笺，切到「微信」页面点击读取，确认会话与聊天记录能正常显示；
2. **立即**按 [重新开启 SIP 教程](MACOS_SIP.md#4-重新开启-sip提取完成后务必立刻执行) 回到恢复模式执行 `csrutil enable` 并重启；
3. 重启后在终端执行 `csrutil status`，确认显示 `enabled.`。此后拾笺会直接从系统钥匙串读取密钥，永远不再需要关闭 SIP。

---

## 3. 启动方式

- **桌面端 GUI**：
  ```bash
  ./run-macos.sh
  ```
- **本地 HTTP API（默认 `127.0.0.1:8737`）**：
  ```bash
  ./run-macos.sh --api 8737
  ```
- **MCP 服务器（stdio JSON-RPC）**：
  在支持 MCP 的 AI 客户端中配置（也可在桌面端「设置 → AI 接口 → MCP 配置」一键复制）：
  ```json
  {
    "mcpServers": {
      "shijian": {
        "command": "/Applications/Shijian.app/Contents/MacOS/Shijian",
        "args": ["--mcp"],
        "env": {
          "SHIJIAN_FEATURE_EXPERIMENTAL_AI": "1"
        }
      }
    }
  }
  ```
  - 源码运行时，将 `command` 替换为 `/path/to/shijian/.venv/bin/python`，`args` 设为 `["/path/to/shijian/desktop_main.py", "--mcp"]`。
  - `SHIJIAN_FEATURE_EXPERIMENTAL_AI=1` 用于开启下文第 5 节中的实验性 AI 增强工具（默认关闭）。

---

## 4. 构建 macOS `.app` 与 `.dmg` 安装包

```bash
./build-macos.sh
```

构建完成后生成：
- `dist-macos/Shijian.app`（独立原生应用，可直接拖入 `/Applications`）
- `dist-macos/Shijian-macOS-<arch>.dmg` 与 `SHA256SUMS-macos.txt`

首次打开如遇未公证拦截提示，可在「系统设置 → 隐私与安全性」中点击「仍要打开」。

---

## 5. 实验性 AI 增强 MCP 工具

设置环境变量 `SHIJIAN_FEATURE_EXPERIMENTAL_AI=1` 后，在原版工具基础上额外启用 6 个面向 AI 检索与总结的高频工具（并支持 macOS 本地离线 `shijian_qq_groups`）：

- `shijian_wechat_search`：微信全库跨会话搜索（支持关键词、发送者、消息类型、日期范围 `start`/`end`）
- `shijian_find_chat`：跨微信与 QQ 按名称模糊查找群聊/联系人，快速定位 `conv` ID
- `shijian_context`：按时间点展开某条命中消息前后的完整对话上下文（`before`/`after`）
- `shijian_recent`：拉取最近 N 小时（默认 24h）的跨平台聊天动态，适合日报与群聊总结
- `shijian_stats`：统计全库或单会话的消息总数、活跃天数、Top 发言人与消息类型分布
- `shijian_current_time`：获取本机当前时间、时区与常用日期边界（今天/昨天/本周一）

---

## 致谢

- macOS QQ（NTQQ）免关 SIP 的 Mach-O 定位与临时副本 LLDB 捕获辅助模块（`tools/macos_qq_helper/`）改编自开源项目 [qqnt-export-macos](https://github.com/jielosc/qqnt-export-macos)（GPL-3.0）。
- macOS 微信 4.1.x / 4.2.x 硬件断点提取账号主密钥思路参考开源项目 [TraceMemo](https://github.com/Wxw-Gu/TraceMemo)。
