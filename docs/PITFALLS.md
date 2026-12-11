# 已知坑

按踩坑顺序排列。**先看完这一页，能省一天。**

---

## 坑 1：不复制 `-wal`，丢最新消息 or 报 malformed

### 现象

```
sqlcipher3.dbapi2.DatabaseError: database disk image is malformed
```

或：能打开，但**最新的几百条消息不见了**。

### 原因

QQ 运行时用 WAL（Write-Ahead Log）模式。已提交但未 checkpoint 的页只在 `nt_msg.db-wal` 里，主库文件没有。

只剥头不复制 WAL → SQLite 找不到这些页 → 判定为损坏。

### 解法

```python
strip_header(src_db, work_db)     # 剥 1024 字节头
attach_wal(src_db, work_db)       # 把 src-wal 复制成 work-wal
checkpoint(work_db, key)          # 让它自己回放并合并
```

实测：加上 WAL 后行数从 3,506,554 → **3,507,077**，多出 523 行。

### 注意

副本**不要和源库同名**。如果副本叫 `nt_msg.db` 且放在源目录，SQLite 会打开源库的 `-wal`，把真实库改坏。

---

## 坑 2：用 `[40021]` 查群 → 全表扫描 → 撞坏页

### 现象

```sql
SELECT count(*) FROM group_msg_table WHERE [40021] = '<GROUP_ID>'
-- sqlcipher3.dbapi2.DatabaseError: database disk image is malformed
```

### 原因

`[40021]` 是 TEXT 类型的群号字符串，**没有索引**。SQLite 只能全表扫描 350 万行，途中必然撞到历史上损坏的页。

### 解法

用 `[40027]`（INTEGER，有索引）：

```sql
SELECT count(*) FROM group_msg_table WHERE [40027] = <GROUP_ID>
-- 0.5 秒返回
```

### 实测对比

| 写法 | 耗时 | 结果 |
|---|---|---|
| `WHERE [40021] = '<GROUP_ID>'` | 2s+ | ❌ malformed |
| `WHERE [40027] = <GROUP_ID>` | **0.5s** | ✅ 153,066 |

**任何按群的查询都必须 `WHERE [40027] = ?`。**

---

## 坑 3：列名是数字，不加方括号炸

### 现象

```sql
SELECT 40021, count(*) FROM group_msg_table GROUP BY 40021
-- OperationalError: 1st GROUP BY term out of range - should be between 1 and 2
```

### 原因

`40021` 被解析成**数字字面量**（四万零二十一），不是列名。`GROUP BY 40021` 就是按常量分组，SQLite 拒绝。

### 解法

```sql
SELECT [40021], count(*) FROM group_msg_table GROUP BY [40021]
```

**所有列引用一律加 `[ ]`。**

---

## 坑 4：PRAGMA 顺序错 → `file is not a database`

### 现象

```
sqlcipher3.dbapi2.DatabaseError: file is not a database
```

密钥明明是对的。

### 原因

SQLCipher 的 `PRAGMA cipher_*` 分两类：

- `cipher_page_size` 影响**页布局**，必须在 `key` 之前设
- `kdf_iter` / `cipher_hmac_algorithm` / `cipher_kdf_algorithm` 影响**密钥派生**，必须在**第一次读页之前**设（`key` 之后即可）

顺序错 → 用默认参数派生密钥 → 密钥不匹配 → 报"不是数据库"，且**不告诉你是顺序问题**。

### 解法

```python
conn.execute("PRAGMA cipher_page_size = 4096")        # ① 最先
conn.execute("PRAGMA key = '...'")                    # ②
conn.execute("PRAGMA kdf_iter = 4000")                # ③
conn.execute("PRAGMA cipher_hmac_algorithm = HMAC_SHA1")     # ④
conn.execute("PRAGMA cipher_kdf_algorithm = PBKDF2_HMAC_SHA512")  # ⑤
conn.execute("SELECT count(*) FROM sqlite_master")    # ⑥ 首次读
```

### 自检方法

自己造一个已知密钥的库，用同样的参数顺序打开：

```python
conn = sc.connect("selftest.db")
conn.execute("PRAGMA cipher_page_size = 4096")
conn.execute("PRAGMA key = '0123456789abcdef'")
conn.execute("PRAGMA kdf_iter = 4000")
conn.execute("PRAGMA cipher_hmac_algorithm = HMAC_SHA1")
conn.execute("PRAGMA cipher_kdf_algorithm = PBKDF2_HMAC_SHA512")
conn.execute("CREATE TABLE t(a)")     # 建库时也要同样顺序
```

如果建库与读库顺序不一致，自己建的库自己都打不开。

---

## 坑 5：协议端的 2 GiB 限制 → 造探针文件

### 现象

```
{"status": "failed", "retcode": 100,
 "wording": "File size (4429186048) is greater than 2 GiB"}
```

### 原因

原生模块 的 `request_decrypt_key` 用 `readFile` **整文件读**，然后只取 `[47:175]`。Node.js 的 `readFile` 有 2 GiB 上限。

### 解法

造一个 175 字节的探针文件，它读到的东西完全一样：

```python
salt = extract_salt(real_db)                    # 128 hex
probe = bytes(47) + salt.encode("ascii")        # 47 + 128 = 175 字节
open("salt_probe.bin", "wb").write(probe)
# 把 probe 路径交给 request_decrypt_key
```

代码见 `keyfetch.make_probe_file()`。

---

## 坑 6：自查页面 HMAC 极易算错（浪费了 1 小时）

### 背景

想做"不生成 4 GiB 副本就能验证 key"的快速校验器，手算 SQLCipher 第 1 页。

### 现象

拿已知密钥的自建库校准：

```python
salt     = page[:16]
ct       = page[16 : 4096-36]
iv       = page[4096-36 : 4096-20]
mac      = page[4096-20 : 4096]
ek       = pbkdf2_hmac("sha512", pw, salt, 4000, 32)
hk       = pbkdf2_hmac("sha512", pw, salt ^ 0x3A, 4000, 32)
calc     = hmac.new(hk, ct + iv + pack("<I", 1), hashlib.sha1).digest()
# 正确密钥 → 依然 MAC_MISMATCH
```

试了 `reserve ∈ {20,32,36,48,64,80,84,96,100}` × `ct_start ∈ {0,16}` × `mac_len ∈ {20,32,64}` × 3 种拼接顺序 × 3 种 HMAC 算法 —— **0 命中**。

### 原因

SQLCipher 4 的实际页布局与文档示例有差异（含 per-page IV 的位置、KDF 上下文、HMAC 覆盖范围）。**从零复现有极高出错率**。

### 解法

**不要自己算。** 直接：

1. 剥头生成副本（4 GiB 约 40 秒）
2. `open_cipher()` 打开
3. `SELECT count(*) FROM sqlite_master` 验证

慢 40 秒，但 100% 正确。已删掉自研校验器。

### 教训

> 能用官方实现就不要自己实现密码学。

---

## 坑 7：内存扫描取密钥可行但极其低效（放弃）

### 曾尝试的路线

1. `OpenProcess` + `ReadProcessMemory` 扫 QQ 进程全部可读内存（1170 MB / 4 进程）
2. 正则抓 `[!-~]{16}` 候选 → 得 **29,938** 个
3. 用 SQLCipher 页校验逐个试 → 全量约 6 分钟

### 结果

**0 命中。** 原因可能有三：

- 16 字节密钥在内存里不以独立可打印串存在（可能被包在结构体里，前后有非可打印字节）
- 我最初的页校验器实现有误（见坑 6），即使候选里有正确 key 也会判 False
- `sqlite3_key_v2` 的 key 在调用后就被 SQLCipher 内部擦除

### 结论

**别走这条路。** 服务器愿意给你 key，就别在内存里大海捞针。

---

## 坑 8：控制台编码（Windows 专属）

### 现象

```
UnicodeEncodeError: 'gbk' codec can't encode character '\ufffd'
```

### 原因

Windows 控制台默认 GBK，打印中文 / emoji / 替换字符时崩。

### 解法

所有 CLI 入口加一段：

```python
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
```

配合 `$env:PYTHONIOENCODING="utf-8"` 更稳。

---

## 坑 9：`export_user` 输出目录不存在

### 现象

```
FileNotFoundError: [Errno 2] No such file or directory: './out/user_xxx.txt'
```

### 解法

写文件前 `os.makedirs(dirname, exist_ok=True)`。所有导出函数都要加。

---

## 速查表

| 症状 | 坑 | 一行修复 |
|---|---|---|
| `malformed` | #1 / #2 | 复制 WAL；改用 `[40027]` |
| 丢最新消息 | #1 | 复制 WAL |
| `GROUP BY term out of range` | #3 | 列名加 `[ ]` |
| `file is not a database`（key 正确） | #4 | 调 PRAGMA 顺序 |
| `greater than 2 GiB` | #5 | 175 字节探针文件 |
| 自研校验器 100% 失败 | #6 | 用官方 `open_cipher` |
| 内存扫 3 万候选 0 命中 | #7 | 放弃，走 server 下发 |
| 打印中文崩 | #8 | `stdout.reconfigure(utf-8)` |
| 导出报无目录 | #9 | `makedirs` |
