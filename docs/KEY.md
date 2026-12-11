# 如何获取 dbKey（完整指南）

`nt_msg.db` 的密钥不是破解出来的。有**四条路**，按推荐顺序：

| 优先级 | 方法 | 需要重启 QQ | 需要额外工具 | 稳定性 |
|---|---|---|---|---|
| **A** | 已登录协议端 + OIDB 请求 | 否 | OneBot 端点 | ★★★★★ 版本无关 |
| **B** | Frida hook `nt_sqlite3_key_v2` | 是（需重新登录） | Frida | ★★★★ 版本弱相关 |
| **C** | 调试器断点（IDA / x64dbg / LLDB） | 是 | 调试器 | ★★★ 版本相关 |
| **D** | 内存扫描 + 页校验 | 否 | 无 | ★ 实测失败 |

---

## 方法 A：已登录协议端 + OIDB 请求（首选）

### 原理

QQ 客户端里有官方接口 `RequestDbKey`：

```
OIDB  command    = 3294 = 0xCDE
      subCommand = 2
请求   { info: { db_salt: "<128 hex>" } }
响应   { info: { dbKey:   "<16 字节 ASCII>" } }
```

`dbSalt` 就明文写在 `nt_msg.db` 第 47..174 字节。
**服务器按你的登录态算出该库专属的 dbKey 回传** —— 这是官方下发，不是后门。

所以只要有一个**已登录的进程**能替你发这个请求，就拿到了。

### A-1：用 原生模块（实测通过）

```powershell
# 1) 确认 原生模块 在跑，且 QQ 已登录
Get-Process | Where-Object { $_.ProcessName -match 'node' } | Select-Object Id, Path

# 2) 看 OneBot 配置
Get-Content "D:\原生模块\config\onebot_<你的QQ号>.json"
```

配置里关键是：

```json
{
  "networks": {
    "httpServers": [{
      "name": "http-default",
      "accessToken": "xxxxxxxx",     ← 后面要用
      "host": "127.0.0.1",
      "port": 3000,                  ← 端点地址
      "path": "/",
      "enableWebSocket": false
    }]
  }
}
```

如果 `httpServers` 是空数组，说明 HTTP 服务没开：在 原生模块 的 WebUI（`runtime.json` 里的 `webuiPort`，默认 5099）→「网络配置」里加一个 HTTP Server，或用 WebSocket（端口 3001，需自己实现 ws 客户端）。

**验证端点活着：**

```powershell
$tok = "配置里的accessToken"
$h = @{ Authorization = "Bearer $tok" }
$body = @{ action = "get_login_info"; params = @{} } | ConvertTo-Json -Compress
Invoke-RestMethod -Uri "http://127.0.0.1:3000/" -Method Post -Headers $h `
  -ContentType "application/json" -Body $body
# → {"status":"ok","data":{"user_id":123456,"nickname":"..."}}
```

**⚠️ 坑：原生模块 的 `request_decrypt_key` 有 2 GiB 限制**

它的实现是 `await readFile(db_path)` 整文件读，然后只取 `[47:175]`。4 GiB 的库直接报：

```
File size (4429186048) is greater than 2 GiB
```

解法：造一个 175 字节的**探针文件**（前 47 字节填 0 + 128 字节真 salt），路径指向它。
它读到的东西与真实库完全一致，但文件够小。

```powershell
# 本项目已实现：ntqq/header.py::make_probe_file()
python -c "from ntqq.header import make_probe_file; print(make_probe_file(r'F:\...\nt_msg.db', 'salt_probe.bin'))"
```

然后调用：

```powershell
$body = @{ action = "request_decrypt_key"; params = @{ db_path = "G:\...\salt_probe.bin" } } |
        ConvertTo-Json -Compress
Invoke-RestMethod -Uri "http://127.0.0.1:3000/" -Method Post -Headers $h `
  -ContentType "application/json" -Body $body
# → {"status":"ok","data":{"db_key":"<DBKEY>"}}
```

**Python 一行搞定：**

```bash
python -m ntqq key "F:\...\nt_msg.db" --url http://127.0.0.1:3000/ --token 你的token
```

它会自动：读 salt → 造探针 → 请求 → 写 `db_key.txt` → 剥头 → checkpoint → 校验。

### A-2：用 NapCat / Lagrange / LLOneBot

这些端不保证有 `request_decrypt_key`，但多数提供 **OIDB 透传**：

```json
{ "action": "send_oidb_0xcde_2", "params": { "db_salt": "<128 hex>" } }
```

`keyfetch.py` 里的 `OIDB_NAMES` 已包含 `send_oidb_0xcde_2` / `oidb_0xcde_2` / `send_oidb`，
`get_key(method="auto")` 会先试 action 再试 oidb。

**如果两者都没有**：用方法 B。

### A-3：手写这 5 行（任何语言）

```python
import json, urllib.request
salt = open("nt_msg.db","rb").read(175)[47:175].decode()          # 128 hex
body = json.dumps({"action":"request_decrypt_key","params":{"db_path":"salt_probe.bin"}}).encode()
req  = urllib.request.Request("http://127.0.0.1:3000/", data=body, method="POST")
req.add_header("Authorization", "Bearer <token>")
print(json.load(urllib.request.urlopen(req))["data"]["db_key"])
```

---

## 方法 B：Frida hook `nt_sqlite3_key_v2`（通用，不依赖协议端）

### 为什么这条路最好

`nt_sqlite3_key_v2` 是 QQ 内部给 SQLCipher 设密钥的函数，原型：

```c
int sqlite3_key_v2(
    sqlite3     *db,       /* 哪个库 */
    const char  *zDbName,  /* 库名，如 "nt_msg.db" —— 关键！ */
    const void  *pKey,     /* 密钥指针 */
    int          nKey      /* 密钥长度 */
);
```

**hook 这个函数能同时拿到“哪个库”和“密钥”** —— 这就是内存扫描失败的原因：
内存里有几万个 16 字节串，你无法判断哪个属于 `nt_msg.db`；而这里库名是现成的参数。

x64 调用约定：`RCX=db, RDX=zDbName, R8=pKey, R9=nKey`

### 脚本

见 [`tools/frida_ntqq_key.js`](../tools/frida_ntqq_key.js)。核心逻辑：

```javascript
Interceptor.attach(addr, {
  onEnter(args) {
    const nKey = args[3].toInt32();
    if (nKey < 8 || nKey > 256) return;                       // 过滤噪音
    const dbName = args[1].isNull() ? "" : args[1].readUtf8String();
    if (!/nt_msg/i.test(dbName)) return;                      // 只认 nt_msg
    const key = args[2].readByteArray(nKey);
    send({ db: dbName, nKey, hex: hex(key) });
  }
});
```

### 运行步骤

```powershell
# 1. 装 frida
pip install frida-tools

# 2. 让 QQ 处于"已启动但未登录"状态（重要，见下方说明）

# 3. 找 PID
Get-Process QQ | Select-Object Id, Path
# 取加载了 wrapper.node 的那个（一般是最早启动、内存最大的）

# 4. attach 并加载脚本
frida -p 1284 -l "<repo>\tools\frida_ntqq_key.js"

# 5. 在 QQ 里登录 → 控制台会打印：
#    [KEY] db="nt_msg.db" nKey=16 ascii="<DBKEY>" hex=3934356b...
```

### ⚠️ 时机问题（最容易卡住的地方）

`sqlite3_key_v2` **只在数据库首次被打开时调用一次**。如果 QQ 已经登录并打开过 `nt_msg.db`，
你 attach 之后再也不会触发。

三种解法（任选）：

| 解法 | 操作 |
|---|---|
| **最稳** | QQ 启动到登录界面 → attach → 再登录 |
| 次稳 | attach 后**重启 QQ**，重新登录 |
| 应急 | attach 后打开「消息管理器」/ 切换账号，可能触发重新 open |

### 备用：导出名找不到时用特征码定位

QQ 版本不同，`wrapper.node` 的导出名可能变（`nt_sqlite3_key_v2` / `aNtSqlite3KeyV2`）。
脚本里已做三级降级：

1. `Process.getModuleByName("wrapper.node").findExportByName("nt_sqlite3_key_v2")`
2. 同上，试 `aNtSqlite3KeyV2`
3. **扫字符串** `nt_sqlite3_key_v2: db=%p zDb=%s`，往前找引用它的 LEA，得出函数地址

第 3 步等价于 IDA 里按 `X`（交叉引用）。脚本里已实现（用 `Memory.scan` 找特征字节）。

### 已知特征码（QQ 9.9.1.15043）

```
48 89 5C 24 08 48 89 6C 24 10 48 89 74 24 18 57
48 83 EC 20 41 8B F9 49 8B F0 4C 8B CA 4C 8B C1
48 8B EA 48 8B D9 48 8D 15 33 05 A0 00 B9 08 00
```

版本不同则失效，需自己用 IDA 重新取。取法：

1. IDA 打开 `F:\QQ\versions\<版本>\resources\app\wrapper.node`
2. `Shift+F12` 打开 Strings → 搜 `nt_sqlite3_key_v2: db=%p zDb=%s`
3. 双击该串 → 在 IDA View 里按 `X` 看交叉引用
4. 跳到的函数就是 `nt_sqlite3_key_v2`
5. Hex View 从函数起始复制前 32 字节，作为特征码

---

## 方法 C：调试器断点

### IDA / x64dbg

1. 符号定位同上（Strings 搜 `nt_sqlite3_key_v2: db=%p zDb=%s` → 交叉引用）
2. 在函数入口下断点
3. `F9` 附加到 `QQ.exe`（选第一个，加载 `wrapper.node` 的那个）
4. `F9` 继续运行
5. 点击登录，断下来
6. 看寄存器：
   - `RCX` = sqlite3 句柄
   - `RDX` = 库名指针（`readUtf8String` → `nt_msg.db`）
   - **`R8` = 密钥指针**
   - `R9` = 密钥长度（16）
7. 在 `R8` 上右键 → Follow in Hex Dump → 读 16 字节 ASCII

### LLDB（macOS）

```
(lldb) breakpoint set -n nt_sqlite3_key_v2
(lldb) process attach --name QQ --waitfor
(lldb) c
# 触发后
(lldb) register read r8 r9
(lldb) memory read -c 16 -f c $r8
```

### 注意：会拿到两个 key

QQ 至少有两个加密库：

| 库 | 密钥长度 | 密钥特征 |
|---|---|---|
| `login.db` | **20 字节** | 硬编码，所有账号所有设备相同 |
| `nt_msg.db` | **16 字节** | 每库唯一，服务器下发 |

**只认 `zDbName` 里含 `nt_msg` 且 `nKey == 16` 的那次。**
hook 到 20 字节的 `login.db` 属于正常现象，别拿去开 `nt_msg.db`。

---

## 方法 D：内存扫描（不推荐，实测失败）

我试过：`OpenProcess` + `ReadProcessMemory` 扫 4 个 QQ 进程全部可读内存（1170 MB），
正则抓 `[!-~]{16}` 得 **29,938** 个候选，逐个用 SQLCipher 页校验 → **0 命中**。

失败原因分析：

1. 16 字节密钥在内存里不以独立可打印串存在（可能被包在结构体里，前后是非可打印字节，正则的边界断言把它们滤掉了）
2. 我手写的 SQLCipher 页校验器有误（试了 9×2×3×3×3 种布局组合仍 0 命中，见 PITFALLS 坑 6）
3. `sqlite3_key_v2` 调用后 SQLCipher 内部可能擦除明文密钥

**结论**：能 hook 就别扫内存。

---

## 验证密钥

拿到 key 后必须先验证，别急着导出：

```bash
# 本项目
python -m ntqq prepare "F:\...\nt_msg.db" --key "<DBKEY>"
# → [+] 校验通过，表数量 = 99
```

或手动：

```python
from sqlcipher3 import dbapi2 as sc
c = sc.connect("nt_msg_work.db")     # 已剥头的副本
c.execute("PRAGMA cipher_page_size = 4096")
c.execute("PRAGMA key = '<DBKEY>'")
c.execute("PRAGMA kdf_iter = 4000")
c.execute("PRAGMA cipher_hmac_algorithm = HMAC_SHA1")
c.execute("PRAGMA cipher_kdf_algorithm = PBKDF2_HMAC_SHA512")
print(c.execute("SELECT count(*) FROM sqlite_master").fetchone())
# (99,)  ← 成功
```

失败只会报 `file is not a database`，**不告诉你原因**。可能：

- 密钥错（长度不对 / 拿到的是 `login.db` 的 20 字节 key）
- PRAGMA 顺序错（见 PITFALLS 坑 4）
- 忘了剥 1024 字节头
- 用错了文件（`nt_msg.db` vs `nt_msg.db-wal` 搞混）

---

## 常见问题

### Q：一定要重启 QQ 吗？

- 方法 A：不用
- 方法 B / C：要（`sqlite3_key_v2` 只在 open 时调用一次）

### Q：密钥会变吗？

会。重新登录、换设备、QQ 大版本升级后都可能变。所以**别把 key 硬编码**，每次跑工具重新取。

### Q：能离线拿到吗？

不能。服务器下发依赖登录态。完全离线只有方法 B/C，且必须让 QQ 跑一次登录流程。

### Q：多个账号？

每个账号一套 `Tencent Files\<QQ号>\`，各自的库有各自的 salt 和 key。
原生模块 是 `config/onebot_<QQ号>.json` 分开配置。

### Q：`nt_msg.db` 和 `nt_msg.db-wal` 都要吗？

解密只需要主库（剥头后）。但**导出最新消息**需要 WAL —— 见 PITFALLS 坑 1。
