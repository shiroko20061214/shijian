# macOS 临时关闭与重新开启 SIP（系统完整性保护）教程

> [!CAUTION]
> **重要安全警告：SIP（System Integrity Protection）是 macOS 的核心安全防线，只允许为「首次提取微信数据库密钥」而临时关闭！**
> - **绝对不要长期关闭 SIP**，这会显著降低系统对恶意软件与提权攻击的防护能力；
> - 提取到密钥并存入 macOS 钥匙串后，**请务必立即按本文第 4 步重新开启 SIP（`csrutil enable`）**；
> - 密钥缓存完成后，拾笺的日常使用、微信 WAL 实时增量同步、QQ 读取与 MCP 服务**全程在 SIP 开启状态下正常工作**。

---

## 1. 检查当前 SIP 状态

打开「终端（Terminal）」，输入：

```bash
csrutil status
```

- 显示 `System Integrity Protection status: enabled.` → **已开启**（正常安全状态）
- 显示 `System Integrity Protection status: disabled.` → **已关闭**（用完请尽快重新开启）

---

## 2. 进入 macOS 恢复模式（Recovery Mode）

### Apple Silicon（M1 / M2 / M3 / M4 系列）
1. 点击屏幕左上角苹果菜单 `` → **关机**，等待电脑完全熄屏；
2. **长按电源键（Touch ID 键）不松手**，直到屏幕出现「正在载入启动选项（Loading startup options）」再松开；
3. 点击 **选项（Options）** → **继续**；
4. 按提示选择管理员账号并输入开机密码。

### Intel 芯片 Mac
1. 点击苹果菜单 `` → **重新启动**；
2. 刚重启时立刻同时按住 **`Command (⌘) + R`** 不松手，直到出现苹果标志或地球图标再松开；
3. 按提示选择管理员账号并输入开机密码。

---

## 3. 临时关闭 SIP（仅用于首次获取微信密钥）

1. 进入恢复模式后，在屏幕顶部菜单栏点击 **实用工具（Utilities）** → **终端（Terminal）**；
2. 在终端中输入并回车：
   ```bash
   csrutil disable
   ```
3. 按提示输入 `y` 并输入管理员密码确认；
4. 看到提示已关闭后，输入重启命令回到正常桌面：
   ```bash
   reboot
   ```
5. 回到桌面后，可运行 `csrutil status` 确认状态为 `disabled`，然后立即返回 [macOS 使用指南](MACOS.md#2-首次获取数据库密钥一次性) 提取微信密钥。

---

## 4. 重新开启 SIP（提取完成后务必立刻执行！）

> [!IMPORTANT]
> 拿到微信密钥并确认拾笺可以正常读取聊天记录后，请**立刻**执行以下步骤恢复系统安全防护：

1. 再次按第 2 步进入 **macOS 恢复模式**；
2. 顶部菜单栏点击 **实用工具（Utilities）** → **终端（Terminal）**；
3. 输入并回车：
   ```bash
   csrutil enable
   ```
4. 重启电脑：
   ```bash
   reboot
   ```
5. 回到桌面后打开终端验证：
   ```bash
   csrutil status
   ```
   确认输出 **`System Integrity Protection status: enabled.`** 即大功告成。
