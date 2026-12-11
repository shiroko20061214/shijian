# -*- coding: utf-8 -*-
"""
ntqq-toolkit 常量定义

全部数值来自实测，勿随意修改：
  - NTQQ_HEADER_SIZE / SALT_OFFSET / SALT_LEN：由文件字节直接验证
  - CIPHER_*：由 selftest 自建库 + 真实库交叉验证
"""

# ─── 文件结构 ────────────────────────────────────────────
NTQQ_HEADER_SIZE = 1024          # NTQQ 自定义头长度，之后才是 SQLCipher 数据
SALT_OFFSET = 47                 # dbSalt 起始偏移（0x2F）
SALT_LEN = 128                   # dbSalt 长度（hex 字符数）

MAGIC_REAL = b"QQ_NT DB"         # 真正的格式标识（在 0x20 附近）
MAGIC_FAKE = b"SQLite header 3"  # 伪装头，不要用它判断

# ─── SQLCipher 4 参数（顺序敏感）────────────────────────
CIPHER_PAGE_SIZE = 4096
CIPHER_KDF_ITER = 4000
CIPHER_HMAC = "HMAC_SHA1"
CIPHER_KDF = "PBKDF2_HMAC_SHA512"

# ─── 列名（SQL 中必须加方括号）──────────────────────────
# 群表与私聊表共用的大部分列
GROUP_COLS = [
    "[40001]",   # 0 消息 ID
    "[40003]",   # 1 会话内序号（分页排序用）
    "[40011]",   # 2 外层消息类型
    "[40012]",   # 3 子类型
    "[40013]",   # 4 方向 / 发送方标志
    "[40020]",   # 5 发送者 NT UID
    "[40033]",   # 6 发送者 QQ 号
    "[40050]",   # 7 服务端时间戳（Unix 秒）
    "[40800]",   # 8 消息体 protobuf
]

GROUP_ID_COL = "[40027]"         # 群号（INTEGER，有索引）★ 查群必须用它
GROUP_ID_COL_STR = "[40021]"     # 群号（TEXT，无索引）⚠️ 不要用它查
PEER_UIN_COL = "[40030]"         # 会话对象 QQ 号（私聊用）

# ─── 40800 内部字段号 ───────────────────────────────────
FIELD_MSG      = 40800   # message.40800 = repeated MsgContent
FIELD_SEG_ID   = 45001   # 子消息 ID
FIELD_SEG_TYPE = 45002   # 内容类型
FIELD_SEG_TEXT = 45101   # 渲染文本 ★ 正文
FIELD_SEG_SUB  = 45102   # 文本子类型
FIELD_SEG_UID  = 45105   # 发送者 UID
FIELD_PIC_W    = 45411   # 图片宽
FIELD_PIC_H    = 45412   # 图片高
FIELD_QUOTE    = 47423   # 引用 / 嵌套消息

# ── 图片段（45002 == 2）实测字段 ──────────────────────────
FIELD_IMG_NAME = 45402   # 原始文件名，如 'xxx.png'
FIELD_IMG_MD5B = 45406   # MD5（16 字节二进制）
FIELD_IMG_SHA1 = 45408   # SHA1（20 字节）
FIELD_IMG_MD5  = 45424   # MD5 大写 hex（32 字符）★ 直接可用
FIELD_IMG_EMOJI = 45815  # 存在即表示动画表情

# 图片下载信息（45802~45814 实测）
FIELD_IMG_URL_198 = 45802  # '/download?appid=1407&fileid=...&spec=198'
FIELD_IMG_URL_720 = 45803  # 同上，spec=720
FIELD_IMG_URL_ORI = 45804  # 同上，spec=0（原图）
FIELD_IMG_HOST     = 45816  # 'multimedia.nt.qq.com.cn'
FIELD_IMG_LOCAL_720 = 45812  # 本地绝对路径（表情在 Emoji\emoji-recv）
FIELD_IMG_LOCAL_198 = 45813  # '::NTOSFull::F:\...' 带前缀
FIELD_IMG_LOCAL_ORI = 45814  # 同上

# 内层内容类型 → 标签
CONTENT_TYPE = {
    1: "[文本]", 2: "[图片]", 3: "[文件]", 4: "[语音]", 5: "[视频]",
    6: "[表情]", 7: "[引用]", 8: "[系统]", 9: "[卡片]", 11: "[其他]", 17: "[其他]",
}

# 外层消息类型（[40011]）→ 标签，实测分布见 docs/SCHEMA.md
MSG_TYPE = {
    1: "[文本]", 2: "[图片]", 3: "[文件]", 4: "[语音]", 5: "[视频]",
    6: "[表情]", 7: "[引用]", 8: "[系统]", 9: "[卡片]", 11: "[其他]", 17: "[其他]",
}

# 时间戳可回退的列（按优先级）
TIME_COLS = ["[40050]", "[40058]"]
