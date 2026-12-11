# 原理

## 一、文件结构

`nt_msg.db` 既不是普通 SQLite，也不是标准 SQLCipher 文件。它的布局是：

```
offset 0x000  ┌────────────────────────────────────────────┐
              │ 53 51 4C 69 74 65 20 68 65 61 64 65 72 20 33 00
              │ "SQLite header 3\0"                        │ 16 B
              │   ← 伪装头。真 SQLite 是 "SQLite format 3\0"
offset 0x010  │ 04 00 10 00 00 00 00 00 ...                │ 16 B
offset 0x020  │ "QQ_NT DB"                                 │  9 B
              │   ← 真正的格式标识，判断依据就是这 8 字节
offset 0x029  │ 9D 00 00 00 12 80 01                       │
              │   ← 内部结构版本
offset 0x02F  │ <NTQQ_SALT_HEX>...585d747a                │ 128 B
              │   ← dbSalt：128 个十六进制字符，每库唯一，明文存放
offset 0x0AF  │ 1A 07 "1.1.0.1" 1A 09 "HMAC_SHA1(" ...    │
              │   ← 加密参数标识
offset 0x0C8  │ 00 00 ... 00                               │ 填充
offset 0x400  ├────────────────────────────────────────────┤
              │                                            │
              │ SQLCipher 4 加密的 SQLite 页数据             │
              │ （第一个页 = SQLite header 的密文）           │
              │                                            │
              └────────────────────────────────────────────┘
```

### 关键常量

| 名称 | 值 | 说明 |
|---|---|---|
| `NTQQ_HEADER_SIZE` | **1024** | 自定义头长度，之后才是 SQLCipher 数据 |
| `SALT_OFFSET` | **47**（0x2F） | dbSalt 起始偏移 |
| `SALT_LEN` | **128** | dbSalt 长度（hex 字符数） |

### 判定逻辑

```python
is_ntqq = b"QQ_NT DB" in first_1024_bytes
salt    = first_1024_bytes[47:175]   # 必须是 128 个 [0-9a-fA-F]
```

**注意**：不能用 `head[:15] == "SQLite header 3"` 判断，因为这是伪装；也不能用 `"SQLite format 3"` 判断，因为那说明是**普通未加密** SQLite（极少数情况）。唯一可靠依据是 `QQ_NT DB`。

---

## 二、密钥来源：OIDB 协议下发，不是破解

### 协议定义

客户端里有一个官方 OIDB 命令，源码符号为 `RequestDbKey`：

```javascript
// 反编译自客户端（示意）
_RequestDbKey.command    = 3294;   // 0xCDE
_RequestDbKey.subCommand = 2;
_RequestDbKey.serialize  = (ctx, p) => {
    // OidbBase.Oidb0xcdeReq { info: { db_salt: string } }
};
_RequestDbKey.deserialize = (ctx, body) => {
    const dbKey = body.info?.dbKey;
    if (!dbKey) throw new Error("Oidb 0xcde_2 payload empty (Missing dbKey)");
    return dbKey;
};
```

### 数据流

```
[本地]  nt_msg.db[47:175]              →  dbSalt (128 hex)
            │
            │  OIDB 0xCDE_2
            │  body = { info: { db_salt: "<128 hex>" } }
            ▼
[腾讯服务器]  按当前登录态（uin + 设备标识 + 会话密钥）计算
            │  resp = { info: { dbKey: "<16 字节 ASCII>" } }
            ▼
[本地]  dbKey  ──►  SQLCipher4  PRAGMA key
```

### 结论

- `dbKey` 是**服务器下发**的，不是从内存里抠或暴力猜的
- `dbSalt` 是每个数据库文件独有的，所以不同库的 key 不同
- **只要有一个已登录的进程能发这个 OIDB 请求**，就能拿到 key

因此本工具不实现"取密钥"的具体网络协议，而是**复用任意一个 OneBot v11 端点的能力**：

| 协议端 | 支持的取密钥方式 |
|---|---|
| 原生模块 | `request_decrypt_key { db_path }` |
| NapCat | `send_oidb_0xcde_2 { db_salt }` 或自定义 |
| Lagrange | `nc_get_db_key` / oidb 透传 |
| LLOneBot | oidb 透传 |

`keyfetch.get_key(method="auto")` 会依次尝试，成功即返回。

### 原生模块 的 2 GiB 限制与探针文件

原生模块 的 `request_decrypt_key` 实现是：

```javascript
const fileHandle = await readFile(p.db_path);          // ← 整文件读
if (fileHandle.length < 175) return failed(...);
fileHandle.copy(buffer, 0, 47, 175);                   // ← 只要 47..175
const dbSalt = buffer.toString("utf8");
if (!/^[0-9a-fA-F]{128}$/.test(dbSalt)) return failed(...);
return okResponse({ db_key: await ctx.bridge.apis.misc.getDecryptKey(dbSalt) });
```

`readFile` 在 4 GiB 的库上会抛 `File size is greater than 2 GiB`。

**解法**：造一个 175 字节的探针文件（前 47 字节填 0，后 128 字节是真 salt），把这个路径交给它。它读到的东西一模一样，但文件够小。

```python
probe = bytes(47) + salt.encode("ascii")   # 正好 175 字节
```

---

## 三、SQLCipher 4 参数

### 参数表

| PRAGMA | 值 |
|---|---|
| `cipher_page_size` | **4096** |
| `kdf_iter` | **4000** |
| `cipher_hmac_algorithm` | **HMAC_SHA1** |
| `cipher_kdf_algorithm` | **PBKDF2_HMAC_SHA512** |
| `cipher_page_size` 默认 | 4096（SQLCipher 4 默认就是，但显式写更稳） |

### 打开顺序（硬性）

```python
conn = sqlcipher3.connect(path)
conn.execute("PRAGMA cipher_page_size = 4096")        # ← 必须在 key 之前
conn.execute("PRAGMA key = '<dbKey>'")                # ← key 之后才能设其余参数
conn.execute("PRAGMA kdf_iter = 4000")
conn.execute("PRAGMA cipher_hmac_algorithm = HMAC_SHA1")
conn.execute("PRAGMA cipher_kdf_algorithm = PBKDF2_HMAC_SHA512")
conn.execute("SELECT count(*) FROM sqlite_master")    # ← 首次读页，触发校验
```

### 顺序错了会怎样

只会得到一句：

```
sqlcipher3.dbapi2.DatabaseError: file is not a database
```

不会告诉你哪一步错了。这是调试最容易卡住的地方——**密钥是对的、参数是对的，就是顺序不对**。

### 校验密钥是否正确的三种方法

| 方法 | 优缺点 |
|---|---|
| 打开后跑 `SELECT count(*) FROM sqlite_master` | ✅ 最准；❌ 需要生成副本（4 GiB IO） |
| 只读前 4096 字节手算 HMAC | ✅ 快；❌ 需要自己实现 SQLCipher 页布局，实测**极易算错**，不推荐 |
| 截断成 2 页小库试打开 | ⚠️ 能区分（正确的报 malformed，错误的报 not a database），但反而更慢 |

**结论：直接用 `open_cipher()` 打开完整副本，最省事。**

---

## 四、消息体 40800 结构

`group_msg_table` / `c2c_msg_table` 的 `[40800]` 列是 protobuf（wire format，无 schema 文件）。

### 层级

```
message.40800                 = repeated MsgContent
                                 ↑ 同一字段号重复 N 次 = 一条消息里的 N 个"段"
  MsgContent.45001            = uint64   子消息 ID
  MsgContent.45002            = uint64   内容类型
  MsgContent.45101            = string   渲染文本 ← 正文就从这里取
  MsgContent.45102            = uint64   文本子类型
  MsgContent.45105            = string   发送者 uid
  MsgContent.45411 / 45412    = uint64   图片宽 / 高
  MsgContent.47423            = message  引用/嵌套消息（内部又是一层 MsgContent）
```

### 45002 内容类型码

| 码 | 含义 | 45101 里有什么 |
|---|---|---|
| 1 | 文本 | 正文 |
| 2 | 图片 | `[图片]` 占位 |
| 3 | 文件 | `[文件]` 占位 |
| 4 | 语音 | `[语音]` |
| 5 | 视频 | `[视频]` |
| 6 | 表情 | `[动画表情]` |
| 7 | 引用 | `[聊天记录]` 等 |
| 8 | 系统 | 系统提示文本 |
| 9 | 卡片 | 卡片标题 |

### 为什么只取 45101

一条图片消息的 40800 里，CDN URL、本地缓存路径、缩略图路径、md5 全在**别的字段号**里，长度可达数百字节：

```
5D6710282C1AC812BA7A2BD0A6CED3DA.jpg
::NTOSFull::%USERPROFILE%\\Documents\...\nt_data\Emoji\emoji-recv\2026-07\Ori\5d67...png
EhSACfIZPShSHXF6NVOjdnUOjRWfExiyiwgg... /download?appid=1407&fileid=...
```

如果递归提取所有可打印字节串，正文会被这些噪音淹没。**只取 45101 就能得到干净可读的记录**：

```
[2026-07-07 10:11:27] @王勇猫 ？？？
[2026-07-07 10:14:07] 这里音理明显有情绪了！
[2026-07-07 10:14:26] 这个太搞笑了
```

### 极简 wire 解码原理

protobuf wire 格式没有 IDL 也能解：每个字段是 `<tag><value>`，`tag = (field_number << 3) | wire_type`。

```python
tag, i = varint(buf, i)
field, wt = tag >> 3, tag & 7
if wt == 0:   value = varint(buf, i)          # 整数
elif wt == 2: value = buf[i : i+len]          # 长度前缀的字节串
elif wt == 5: value = buf[i : i+4]            # 定长 32bit
elif wt == 1: value = buf[i : i+8]            # 定长 64bit
```

`proto.py` 里就是这 20 行。够用——因为只需要读固定的几个字段号，遇到未知字段跳过即可。

---

## 五、为什么不需要 hook / 内存 dump

| 方案 | 优点 | 缺点 |
|---|---|---|
| **本方案**（server 下发 key） | 稳定、无侵入、QQ 版本升级不受影响 | 需要已登录进程代发请求 |
| 内存扫描候选 + 页校验 | 完全离线 | 4 GiB 内存扫 30s+，候选 3 万个，逐个验证 6 分钟；且**实现错一步就全扫空**（我踩过：PBKDF2 参数类型错、页布局错、都导致 0 命中） |
| hook `nt_sqlite3_key_v2` | 精准 | 需要 Frida/调试器、需要重启 QQ、有时间窗问题 |
| 逆向 `wrapper.node` | 可离线 | 版本敏感，每次升级都要重做 |

**结论**：既然服务器愿意给你 key，就不要去内存里大海捞针。
