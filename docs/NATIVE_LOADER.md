# 原生模块 内置：已完成

## 最终成果（2026-12-08 实测）

```
--grab-key 实测（打包版 exe）：
  注入 ok=True  relocs 827/827  iat 100/100  entry_rc=1
  账号=<QQ>  (直连模式)
  DBKEY=<DBKEY>

功能实测：
  取密钥      0.10 秒   ✅ 返回 '<DBKEY>'
  群列表      0.24 秒   ✅ 174 个群，含名称/人数/上限
  群成员               ✅ 76 个 uid
  发消息               ✅ 服务端正确解析（假群返回"你已被移出该群"）
  踢人                 ✅ error_code=116（业务错误，格式正确）
  禁言                 ✅ error_code=116
  改名片               ✅ error_code=116
```

**不再需要 原生模块 服务、不需要它登录、不经过它的 HTTP 层。**
只借它 2 个 native 文件（`.node` 枚举进程 + `.dll` 真正的 hook）。

---

## 一、架构

```
本项目 (Python)
    │  ① 自写注入器（修 IAT + 调 DllMain）
    ├──────────────► QQ.exe
    │                  └─ native.dll 在内存里
    │                       └─ 建管道 \\.\pipe\mojo.{pid}.control
    │  ② 管道桥 (Node + libuv)
    └──────────────► 命名管道
                        └─ op=2 请求 → OIDB/trpc → 腾讯服务器
```

## 二、注入（`ntqq/injector.py`）

### 崩溃的真正原因

原生模块 的 `loadModuleManual` **手工映射不修 IAT**。
那 100 个 kernel32 函数的槽位里存的是 RVA（`0x397F0` 这类），
一调用就跳进数据区 → `0xC0000409`（`__fastfail`）。

**自己修 IAT 后 DllMain 正常返回 TRUE。**

### DLL 特征（很干净）

```
架构          PE32+ x64
导出表        无
TLS 回调      无
导入 DLL      只有 KERNEL32.dll（100 个函数）
CRT 符号      全无
LOADCONFIG    GuardFlags=0x0（无 CFG）
size_of_image 0x42000
重定位        827 条 DIR64
入口点        RVA 0x13098，标准 DllMain
```

### 注入步骤

1. `VirtualAllocEx` 分配 `size_of_image`
2. 写 PE 头 + 各节
3. 应用重定位（827 条）
4. **修复 IAT（100 个 kernel32 函数）** ← 关键
5. `CreateRemoteThread` 调 `entry(base, DLL_PROCESS_ATTACH, 0)`

## 三、管道协议（`tools/pipebridge.cjs`）

```
40 字节头 + cmd + msg + body
  [0:4]   magic    u32 = 827344977
  [4:6]   version  u16 = 1
  [6:8]   op       u16
  [8:12]  requestId u32
  [12:16] status   i32
  [16:20] flags    u32
  [20:24] cmdLen   u32 (≤4096)
  [24:28] msgLen   u32 (≤65536)
  [28:32] bodyLen  u32 (≤16MiB)
  [32:40] value0   u64
```

| op | 方向 | 含义 |
|---|---|---|
| 1 | 服务端→客户端 | hello（`value0`=pid，`msg`=管道名） |
| 2 | 客户端→服务端 | 请求（`cmd`=serviceCmd，`body`） |
| 3 | 服务端→客户端 | ACK |
| 4 | 服务端→客户端 | 回复（`body`=结果） |
| 7 | 服务端→客户端 | 登录通知（`value0`=uin，`flags&4`=LoggedIn） |

**握手方向：服务端主动推 hello，客户端只等，不要发。**

**⚠️ 管道只能连一次。** 断开后重连 `SEM_TIMEOUT(121)`，
必须 `unload + 重新注入`。

## 四、已实现的能力

### 1. 取密钥 —— `OidbSvcTrpcTcp.0xCDE_2`

```
内层 RequestDbKey:
  2: info { 1: db_salt }

db_salt = nt_msg.db 偏移 47:175（128 字节 ASCII）
```

实测 0.10 秒返回。

### 2. 群列表 —— `OidbSvcTrpcTcp.0xFE5_2` (4069/2)

```
内层:
  1: config {
       1: config1 { 字段 1..32 = true, 5001..5003 = true }
       2: config2 { 字段 1..8 = true }
       3: config3 { 字段 5, 6 = true }
     }

回复:
  2 (repeated): {
     3: groupUin
     4: groupInfo {
          1 { 2: uid }
          3: maxMembers
          4: members
          5: groupName
        }
  }
```

实测 174 个群，73 KB。

### 3. 群成员 —— `OidbSvcTrpcTcp.0xFE7_3` (4071/3)

```
内层:
  1: groupUin
  2: 5
  3: 2
  4: body { 字段 13,16,21,104,105,200,201 = true }
```

返回成员 uid 列表（名字字段待补，可用 `localprofile.py` 从本机库补全）。

### 4. 发消息 —— `MessageSvc.PbSendMsg`

```
SendMessageRequest:
  1  routingHead {
       2  grp { 1: groupCode }
     }
  2  contentHead { 1: msgType = 1 }
  3  messageBody {
       1  richText {
            2  elems (repeated) {
                 1  text { 1: str }
               }
          }
     }
  4  clientSequence
  5  random
  6  syncCookie (empty)
  8  via
  9  dataStatist
  14 multiSendSeq
```

实测：发往假群返回 `"发送失败，你已被移出该群，请重新加群。"`
→ 服务端正确解析了群号与内容，**协议结构确认正确**。

### 5. 踢人 —— `OidbSvcTrpcTcp.0x8A0_1` (2208/1)

```
OidbKickMember:
  1 groupUin (varint)
  3 targetUid (bytes)     ← uid，不是 QQ 号
  4 rejectAddRequest (varint)
  5 reason (bytes)
```

### 6. 禁言 —— `OidbSvcTrpcTcp.0x1253_1` (4691/1)

```
OidbMuteMember:
  1 groupUin
  2 type
  3 body { 1: targetUid, 2: duration(秒) }
```

### 7. 改群名片 —— `OidbSvcTrpcTcp.0x8FC_3` (2300/3)

```
OidbRenameMember:
  1 groupUin
  3 body { 1: targetUid, 8: targetName }
```

## 五、代码结构

| 文件 | 作用 |
|---|---|
| `ntqq/injector.py` | PE 解析 + 手工映射注入（修 IAT/重定位） |
| `ntqq/qqhook.py` | 定位 native 文件 + 枚举/卸载 |
| `ntqq/qqclient.py` | **高层客户端**（attach/取密钥/群列表/成员/发消息/管理） |
| `ntqq/oidb.py` | 105 个协议注册表 |
| `ntqq/remotecall.py` | 远程调用函数 |
| `tools/pipebridge.cjs` | 管道桥（NDJSON） |
| `docs/oidb_commands.json` | 协议清单 |

### QQClient API

```python
c = QQClient()
c.attach(reset=True)                    # 注入 + 连接
c.db_key(db_path)                       # 取密钥
c.group_list()                          # 实时群列表
c.group_members(group_uin)              # 群成员
c.send_group_msg(group_uin, "文本")      # 发消息
c.kick_member(group_uin, uid)           # 踢人
c.mute_member(group_uin, uid, 600)      # 禁言 600 秒
c.set_member_card(group_uin, uid, "新名片")
c.call(command, sub, inner_bytes)       # 任意 OIDB
c.call_raw(serviceCmd, body_bytes)      # 任意原始调用
c.close()
```

### Desktop（GUI 侧）

```
qq_attach / qq_status / qq_key
qq_group_list / qq_group_members
qq_send_group / qq_kick / qq_mute / qq_set_card
qq_call（任意 serviceCmd + hex body）
```

## 六、GUI 集成

`_automatic()` 的取密钥顺序：

1. **直连模式**（注入 + OIDB）→ 0.1 秒
2. 回退：Frida 内存扫描 → 40 秒

「数据源」页右侧有「**直连 QQ**」卡片：
- 检测 QQ 进程
- 「连接 QQ」按钮（注入 + 连接）
- 「在线工具」（任意 OIDB 调用面板）

## 七、踩过的坑

| 坑 | 症状 | 正确做法 |
|---|---|---|
| `process.dlopen` 反斜杠 | "module could not be found" | `.replace(/\\/g, "/")` |
| 辅助脚本 `.mjs` | `process.argv` 不兼容 | 用 `.cjs` |
| `CreateFileW` 返回值 | 误判成功 | 失败是 `0xFFFFFFFFFFFFFFFF` |
| Python 连命名管道 | 一律 `err=231 PIPE_BUSY` | 用 Node `net.createConnection` |
| 原生模块 的 loadModuleManual | 崩 QQ，0xC0000409 | 必须自己修 IAT |
| 客户端发 hello | 握手失败 | 服务端主动推，只等 |
| 空 body 发 OIDB | status=-2 | 必须带 db_salt + 包装 |
| 管道断开后重连 | `SEM_TIMEOUT 121` | unload + 重新注入 |
| 卸模块时不分 handle | 多个映射 | 用 addon 返回的 handle |
| `.mjs` 里用 `require` | ESM 报错 | 用 `.cjs` 或 import |

## 八、仍需 QQ 登录

这不是实现限制，是物理限制：

- 数据库密钥是**腾讯服务器按你的登录态算出来的**（OIDB 3294）
- 发消息、踢人、禁言要用**你的身份签名**
- 没有登录态，服务器不知道"你是谁"

原生模块 也只是中间商——它注入 DLL 借 QQ 的登录态。
我们做的完全一样，只是省掉了它那一层 HTTP 服务和 WebUI。

## 九、待改进

| 项 | 说明 |
|---|---|
| 群成员名字 | 接口只回 uid。可用 `localprofile.py`（本机 49,526 条昵称）补全 |
| 群详情 | 2189/0 返回 status=69，字段结构需再调 |
| 消息元素 | 目前只支持纯文本；图片/语音/文件要补 `Elem` 的其他分支 |
| 撤回消息 | 协议 `trpc.msg.msg_svc.MsgService.SsoGroupRecallMsg` 已定位 |
| 获取历史消息 | `trpc.msg.register_proxy.RegisterProxy.SsoGetGroupMsg` 已定位 |
