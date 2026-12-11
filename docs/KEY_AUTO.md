# 取密钥（移植版）

只做一件事：**给定 `nt_msg.db` 路径，返回它的 dbKey。**

不启动进程、不注入 QQ、不 hook、不扫内存、不解密、不导出。

---

## 两个文件

| 文件 | 用途 | 依赖 |
|---|---|---|
| `ntqq/keyauto.py` | 供主程序 import | 标准库 |
| `tools/getkey_min.py` | 单文件命令行 | 标准库，**不导入 sqlcipher** |

两者逻辑一致，`getkey_min.py` 是可直接拷走的精简版。

---

## 原理

```
dbSalt = nt_msg.db[47:175]              ← 明文，128 位十六进制
   │
   ├─ POST /  {"action":"request_decrypt_key","params":{"db_path":...}}
   │      └─ 协议端读 salt → OIDB 0xCDE_2 → 腾讯服务器
   │             └─ 按登录态算出该库专属 dbKey（16 字节 ASCII）
   ▼
dbKey ──► PRAGMA key
```

`dbKey` 是服务器下发的，不是破解。协议端已登录，我们只是请它代发一次请求。

---

## 用法

### 主程序

```python
from ntqq import keyauto

key = keyauto.fetch(db_path)                        # 自动发现端点
key = keyauto.fetch(db_path, port=3000, token="")   # 指定端点
```

集成点：`Desktop._automatic()` 在未指定端口时的优先级

```
1. 本进程已连接的网关           self._gateway
2. 用户手动保存的凭据           connection.saved()
3. 自动发现                     keyauto.best_endpoint(db_path)   ← 新增
```

### 命令行

```bash
# 只看有哪些端点（不需要 db）
python -m ntqq discover

# 自动发现 + 取密钥
python -m ntqq discover "<nt_msg.db>" --key-out db_key.txt

# 指定端点
python -m ntqq discover "<nt_msg.db>" --port 3000 --token xxxx
```

### 精简版

```bash
python tools/getkey_min.py "%USERPROFILE%\\Documents\Tencent Files\<QQ>\nt_qq\nt_db\nt_msg.db"
```

输出：

```
库       %USERPROFILE%\\Documents\Tencent Files\<QQ>\nt_qq\nt_db\nt_msg.db
端点     :3000
密钥     <DBKEY>
长度     16 字节
```

机器可读：

```bash
python tools/getkey_min.py "<db>" --json
# {"db":"...","port":3000,"db_key":"...","length":16}
```

拿到密钥后去解密：

```bash
python -m ntqq prepare "<db>" --key "<密钥>"
```

---

## 四个必须处理的细节

### 1. 2 GiB 限制 → 175 字节探针

协议端用 `readFile` 整文件读，4.8 GB 的库直接失败：

```
File size (4831839232) is greater than 2 GiB
```

`fetch()` 的处理：

```
① 按真实路径请求      → 成功则返回（协议端若支持分块读就直接过）
② 失败 → 造 175 字节探针 → 重试
③ 用完删除探针
```

探针 = `bytes(47) + salt(128)`，协议端读 `[47:175]` 结果与真实库完全一致。

### 2. 两种请求形态都要试

```
envelope=True    POST /            body={"action":..,"params":{..}}   ← 原生模块
envelope=False   POST /<action>    body={..}                          ← 部分端
```

`_request_key()` 两种都试，都失败才报错。这点踩过坑：只发 envelope 形态时，
per-action 端点会返回 404，导致误判为“不支持取密钥”而退回历史记录模式。

### 3. 端点优选要按数据库所属 QQ

```python
want = db_account(db_path)       # ...\\Tencent Files\\<uin>\\nt_qq\\nt_db\\nt_msg.db

score  = 100 if account == want else 0
score +=  50 if alive else 0
score +=  10 if kind == "native" else 0
score +=   5 if token else 0
```

一个机器上常有多个账号的配置（`onebot_111111.json`、`onebot_222222.json`），
不按 uin 匹配就会连错账号，拿到的是别的库的 key（必然解不开）。

### 4. 配置形状不统一

| 端 | 配置 | 端口 | 令牌 |
|---|---|---|---|
| 原生模块 | `config/onebot_<QQ>.json` → `networks.httpServers[]` | `port` | `accessToken` |
| NapCat | `config/onebot11_<QQ>.json` → `httpServers[]` | `port` | `token` |
| Lagrange | `appsettings.json` → `Implementations[]` | `Port` | `AccessToken` |
| 其他 | 任意 JSON，任一 dict 同时含 `port` + 上述令牌键 | `port`/`Port` | 四种键名 |

`wsServers`（带 `role` 或 `enableWebSocket: true`）自动跳过。

---

## 端点发现范围

按代价从小到大：

```
环境变量   SHIJIAN_PROTOCOL_ROOT / NTQQ_PROTOCOL_ROOT / SHIJIAN_NATIVE
常见位置   %LOCALAPPDATA% / %APPDATA% / %USERPROFILE% / Program Files
各盘根目录 名字含 native / napcat / lagrange / llonebot 的目录（只枚举一层）
最后兜底   盲探 3000 3001 8080 5700 6700 3002
```

不递归深扫，避免在大硬盘上卡住。

---

## 自检

不需要真实 QQ / 原生模块：

```bash
python tools/selftest_keyauto.py
```

```
T1  配置解析 OK  (原生模块 / NapCat / Lagrange)
T2  探活 OK  (正确令牌 / 错误令牌 / 未登录 / 接口报错)
T2b 无鉴权端点 OK
T3  真实路径取密钥 OK
T4  2 GiB 限制自动降级 OK  (真实路径失败 → 探针 175B 成功)
T5  端点优选 OK  (按数据库所属 QQ 匹配)
T6  精简版 getkey_min OK  (含探针降级)
全部通过 ✓
```

自检起的是假 OneBot 端点，`only_probe=True` 的那个专门模拟 2 GiB 限制
（只要路径大小 ≠ 175 就返回 `File size is greater than 2 GiB`），
用来验证降级路径。

---

## 主程序验收

Codex 的契约测试：

```powershell
cd <旧工作目录>
& ".\buildenv\Scripts\python.exe" -u verify_delivery.py
```

```
PASS per-action auth, account isolation, automatic key, locked retry, WAL-only rows, history fallback/pagination
PASS root-envelope auth, account isolation, automatic key, locked retry, WAL-only rows, history fallback/pagination
PASS 100000 messages, index 2.04s, 10 literal hits 3.5ms, both archive scopes, pagination, cancellation
```

覆盖 `envelope=True` 与 `envelope=False` 两种形态，正是细节 2 修的那处。

---

## 不做什么

| 不做 | 原因 |
|---|---|
| 启动 / 重启协议端 | 登录要人扫码，自动化只会制造僵尸进程 |
| 轮询等 QQ 登录 | 登录耗时不可控，应交给用户操作，工具只负责“有端点时取 key” |
| 注入 QQ / hook `sqlite3_key_v2` | 可行但需重启 QQ 并重新登录；作为备选见 `tools/frida_ntqq_key.js` |
| 扫内存找 key | 实测 29,938 候选 0 命中（`docs/PITFALLS.md` 坑 7） |

协议端没起来时，`fetch()` 会明确报：

```
:3000 上没有可用的 OneBot 服务。
  · 确认协议端已启动并登录 QQ
  · 或手动指定：--port 3000 --token xxxx
  · 或无协议端时改用：tools/frida_ntqq_key.js
```
