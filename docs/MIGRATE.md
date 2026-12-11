# 迁移：把别处导出的记录带进拾笺

拾笺不绑定任何导出格式。已有的聊天记录有三种进法：

| 来源 | 做法 | 说明 |
|---|---|---|
| 本机加密库 | 直接「打开记录文件」选 `nt_msg.db` | 取密钥后自动建索引 |
| JSONL / NDJSON | 直接打开 | 一行一条消息，字段见下表 |
| CSV / TXT / HTML | 先转成 JSONL | 见下方转换示例 |
| 拾笺档案 `.sjdb` | 直接打开 | 保留全文索引，秒开 |

## 字段映射

最少需要这几个字段，其余可缺：

| 拾笺字段 | 含义 | 示例 |
|---|---|---|
| `kind` | `group` / `private` | `group` |
| `peer` | 群号或对方 QQ | `"123456789"` |
| `time` | Unix 秒 | `1700000000` |
| `text` | 正文 | `"晚上好"` |
| `sender_uin` | 发送者 QQ | `"10001"` |
| `sender_uid` | 发送者 UID（可空） | `"u_xxx"` |
| `nickname` | 当时昵称（可空） | `"甲"` |
| `msg_id` / `seq` | 消息 ID / 序号（可空） | `"1"` |
| `type_label` | 类型名（可空） | `"文本"` |

## 从「JSON 数组」转 JSONL

别的工具常导出一个大数组，拾笺吃的是逐行 JSON：

```python
import json
from pathlib import Path

src = json.loads(Path("export.json").read_text("utf-8"))
rows = src if isinstance(src, list) else src.get("messages", [])

with Path("export.jsonl").open("w", encoding="utf-8") as f:
    for m in rows:
        f.write(json.dumps({
            "kind": "group",
            "peer": str(m.get("group_id") or m.get("peer") or ""),
            "time": int(m.get("time") or m.get("timestamp") or 0),
            "text": m.get("content") or m.get("text") or "",
            "sender_uin": str(m.get("sender_id") or m.get("sender_uin") or ""),
            "sender_uid": m.get("sender_uid") or "",
            "nickname": m.get("sender_name") or m.get("nickname") or "",
            "msg_id": str(m.get("message_id") or ""),
            "seq": str(m.get("seq") or ""),
            "type_label": m.get("type") or "文本",
        }, ensure_ascii=False) + "\n")
```

然后用拾笺打开 `export.jsonl`，等索引建完即可搜索、导出、给 API/MCP 用。

## 图片

JSONL 里如果带图片，建议把图片放在记录文件同级的 `images/` 目录，消息里写文件名：

```json
{"kind":"group","peer":"123","time":1700000000,"text":"[图片]",
 "extra":{"segments":[{"type":2,"pic_md5":"<32位md5>"}]}}
```

拾笺会按 MD5 去本机 QQ 缓存里找；找不到就显示占位，可在设置里开启联网取图。

## 大数据量

- 十万级：JSONL 直接打开即可，索引约 20~40 秒
- 百万级：建议先按会话拆分成多个文件，再逐个打开导出

迁移不影响原文件，拾笺只在临时目录建索引。
