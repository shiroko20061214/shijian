# Linux 版（HTTP API）

Linux 版只做一件事：**读本机 NTQQ 的加密库，建索引，通过本地 HTTP API 提供查询与导出**。
没有 GUI，也没有 MCP；MCP 仍然在 Windows 版里。

- 平台：Linux x86_64，官方 QQ NT（deb / rpm）
- 数据：只读，不改 QQ 任何文件
- 监听：`127.0.0.1`，随机 token

---

## 1. 安装

```bash
sudo apt install -y python3 python3-venv gdb
git clone https://github.com/shiroko20061214/shijian.git
cd shijian

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-linux.txt
```

`sqlcipher3-binary` 是预编译轮子；装不上就：

```bash
sudo apt install -y libsqlcipher-dev build-essential
pip install sqlcipher3
```

## 2. 找到数据库

```bash
ls ~/.config/QQ/nt_qq*/nt_db/nt_msg.db
```

或者起来后 `GET /sources` 自动列。

## 3. 取密钥

### 方式 A：gdb 断点（推荐）

QQ 的密钥在 `wrapper.node` 的 `nt_sqlite3_key_v2` 里出现。断点只在**打开数据库**时命中，
所以顺序很重要：

```bash
# 1) 完全退出 QQ
# 2) 允许 ptrace（一次性）
sudo sysctl -w kernel.yama.ptrace_scope=0
# 3) 起取密钥（它会 attach 到 QQ）
python3 linux_main.py --capture-key
# 4) 另一个终端启动 QQ 并登录
```

抓到的输出：

```json
{"ok": true, "key": "xxxxxxxxxxxxxxxx"}
```

如果提示「断点没命中」，说明 QQ 已经打开过库：退出 QQ 重来一次。

### 方式 B：手动传

任何版本都能用：

```bash
python3 linux_main.py --db ~/.config/QQ/nt_qq_xxx/nt_db/nt_msg.db \
    --key '<16位密钥>' --api 8737
```

### 方式 C：Frida

```bash
python3 - <<'PY'
from ntqq import linux_key
w = linux_key.find_wrapper()
off = linux_key.symbol_offset(w)
open("/tmp/qq_key.js","w").write(linux_key.frida_script(w, off))
print(w, hex(off))
PY

frida -n qq -l /tmp/qq_key.js
```

## 4. 启动 API

```bash
python3 linux_main.py --db ~/.config/QQ/nt_qq_xxx/nt_db/nt_msg.db \
    --key '<密钥>' --api 8737
```

token 在 `~/.config/shijian/api.json`：

```bash
TOKEN=$(python3 -c "import json,pathlib;print(json.loads(pathlib.Path('~/.config/shijian/api.json').expanduser().read_text())['token'])")
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8737/health
```


## 4.5 桌面界面（与 Windows 同一套 UI）

Linux 也能开窗口，界面就是 
tqq/ui 那一套，和 Windows 完全一致：

`ash
sudo apt install -y python3-gi gir1.2-gtk-3.0 \
    gir1.2-webkit2-4.1 libwebkit2gtk-4.1-0
pip install pywebview

python3 linux_main.py --ui
`

它复用同一个 Desktop 类，只是取密钥换成 gdb（见上一节），
其余交互、搜索、导出、设置都和 Windows 一样。

## 5. 最小调用链

```bash
# 列本机库
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8737/sources

# 打开一个会话（Linux 只支持单会话）
curl -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"path":"/home/me/.config/QQ/nt_qq_x/nt_db/nt_msg.db","key":"<密钥>","conv":"group:123456"}' \
  http://127.0.0.1:8737/open

# 查消息
curl -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:8737/messages?conv=group:123456&limit=50&images=meta"

# 搜索
curl -H "Authorization: Bearer $TOKEN" \
  "http://127.0.0.1:8737/messages?conv=group:123456&q=关键词"

# 导出
curl -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"conv":"group:123456","fmt":"jsonl","out":"/tmp/chat.jsonl"}' \
  http://127.0.0.1:8737/export

# 进度 / 取消
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8737/job
curl -X POST -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8737/cancel
```

完整端点见 [AI_API.md](AI_API.md)。

## 6. systemd（可选）

```ini
# ~/.config/systemd/user/shijian.service
[Unit]
Description=Shijian QQ archive API
After=network.target

[Service]
ExecStart=%h/shijian/.venv/bin/python %h/shijian/linux_main.py \
  --db %h/.config/QQ/nt_qq_x/nt_db/nt_msg.db --key %h/.config/shijian/dbkey --api 8737
Restart=on-failure

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now shijian
```

## 7. 已知限制

| 限制 | 说明 |
|---|---|
| 只支持单会话 | 整库模式依赖 Windows 的共享读句柄，Linux 没做 |
| 导出不带图片 | 索引导出只出文本/JSONL/CSV/HTML；图片接口仍可单独取 |
| 密钥需要 gdb | 或者手动 `--key`；QQ 升级后符号可能变 |
| 无 GUI/MCP | 这是设计决定：Linux 只做 API |
| 需要同用户权限 | 读 `~/.config/QQ`；不需要 root，但 ptrace 可能被限制 |

## 8. 排错

| 现象 | 处理 |
|---|---|
| `ptrace: Operation not permitted` | `sudo sysctl -w kernel.yama.ptrace_scope=0` |
| 断点不命中 | 先退出 QQ，再 `--capture-key`，最后启动 QQ |
| `wrapper.node 里没有导出 nt_sqlite3_key_v2` | QQ 版本改了符号，用 `--key` 或 Frida |
| `数据库磁盘映像已损坏` | 密钥不对，重新取 |
| `请传 conv` | Linux 版不支持整库，传 `group:123` |

## 9. 在线打包（GitHub Actions）

仓库自带 .github/workflows/build-linux.yml：

| 触发 | 产物 |
|---|---|
| push 到 main / 手动运行 | shijian-linux-api.tar.gz（无 GUI，任何发行版可跑） |
| 同上 | shijian-linux-gui.tar.gz（GTK 版；打包失败时给源码包） |
| 打 tag（*） | API 包自动挂到 Release |

在 Actions 页面点进某次运行，底部 Artifacts 就能下载，不需要本地 Linux 机器。

