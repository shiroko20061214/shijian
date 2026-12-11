# -*- coding: utf-8 -*-
"""
protobuf wire 解码与 40800 消息体解析

40800 是 repeated MsgContent（无 schema 文件），只需读固定几个字段号：
    45001  子消息 ID
    45002  内容类型
    45101  渲染文本   ← 正文
    45105  发送者 uid
    45411/45412  图片宽高
    47423  引用/嵌套

见 docs/SCHEMA.md
"""
from __future__ import annotations

from typing import Optional

from .const import (
    CONTENT_TYPE,
    FIELD_IMG_EMOJI,
    FIELD_IMG_HOST,
    FIELD_IMG_LOCAL_198,
    FIELD_IMG_LOCAL_720,
    FIELD_IMG_LOCAL_ORI,
    FIELD_IMG_MD5,
    FIELD_IMG_MD5B,
    FIELD_IMG_NAME,
    FIELD_IMG_URL_198,
    FIELD_IMG_URL_720,
    FIELD_IMG_URL_ORI,
    FIELD_MSG,
    FIELD_PIC_H,
    FIELD_PIC_W,
    FIELD_QUOTE,
    FIELD_SEG_ID,
    FIELD_SEG_SUB,
    FIELD_SEG_TEXT,
    FIELD_SEG_TYPE,
    FIELD_SEG_UID,
)

# wire type
WT_VARINT = 0
WT_64BIT = 1
WT_LEN = 2
WT_32BIT = 5


# ══════════════════════════════════════════════════════════════════
# 基础 wire 解码
# ══════════════════════════════════════════════════════════════════

def read_varint(buf: bytes, i: int):
    """读一个 varint，返回 (值, 新位置)；失败返回 (None, i)。"""
    shift = val = 0
    while i < len(buf):
        b = buf[i]
        i += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, i
        shift += 7
        if shift > 63:
            break
    return None, i


def wire(buf: bytes):
    """
    解析 protobuf wire 为 [(field_number, wire_type, value)]。

    value 类型：
        WT_VARINT → int
        WT_LEN    → bytes
        WT_32BIT  → 4 字节 bytes
        WT_64BIT  → 8 字节 bytes

    非法返回 None —— 这个返回值同时用来判断"该 bytes 能不能当子消息递归"。
    """
    out, i, n = [], 0, len(buf)
    while i < n:
        tag, i = read_varint(buf, i)
        if tag is None:
            return None
        field, wt = tag >> 3, tag & 7

        if wt == WT_VARINT:
            v, i = read_varint(buf, i)
            if v is None:
                return None
            out.append((field, wt, v))
        elif wt == WT_LEN:
            ln, i = read_varint(buf, i)
            if ln is None or i + ln > n:
                return None
            out.append((field, wt, buf[i:i + ln]))
            i += ln
        elif wt == WT_32BIT:
            if i + 4 > n:
                return None
            out.append((field, wt, buf[i:i + 4]))
            i += 4
        elif wt == WT_64BIT:
            if i + 8 > n:
                return None
            out.append((field, wt, buf[i:i + 8]))
            i += 8
        else:
            return None
    return out


def get_str(fields, field_no: int) -> Optional[str]:
    """从 wire 结果里取第一个指定字段号的 UTF-8 字符串。"""
    if not fields:
        return None
    for f, wt, v in fields:
        if f == field_no and wt == WT_LEN:
            try:
                s = v.decode("utf-8")
                return s if s.strip() else None
            except UnicodeDecodeError:
                return None
    return None


def get_int(fields, field_no: int, default=None):
    if not fields:
        return default
    for f, wt, v in fields:
        if f == field_no and wt == WT_VARINT:
            return v
    return default


# ══════════════════════════════════════════════════════════════════
# 40800 解析
# ══════════════════════════════════════════════════════════════════

def iter_segments(body: Optional[bytes]):
    """
    逐个产出 40800 里的 MsgContent 段，每段是 (fields, 段内字段字典)。

    段字典可能包含（存在才有）：
        seg_id / type / text / sub / uid / pic_w / pic_h / quote
    """
    if not body:
        return
    top = wire(body)
    if not top:
        return
    for f, wt, v in top:
        if f != FIELD_MSG or wt != WT_LEN:
            continue
        sub = wire(v)
        if not sub:
            continue
        seg = {
            "seg_id": get_int(sub, FIELD_SEG_ID),
            "type": get_int(sub, FIELD_SEG_TYPE),
            "text": get_str(sub, FIELD_SEG_TEXT),
            "sub": get_int(sub, FIELD_SEG_SUB),
            "uid": get_str(sub, FIELD_SEG_UID),
            "pic_w": get_int(sub, FIELD_PIC_W),
            "pic_h": get_int(sub, FIELD_PIC_H),
        }
        # 图片段（45002 == 2）：取 MD5 以便找本地缓存文件
        if seg.get("type") == 2:
            md5 = get_str(sub, FIELD_IMG_MD5)
            if md5:
                seg["pic_md5"] = md5.lower()
            else:
                raw = None
                for ff, wwt, vv in sub:
                    if ff == FIELD_IMG_MD5B and wwt == WT_LEN and len(vv) == 16:
                        raw = vv
                        break
                if raw:
                    seg["pic_md5"] = raw.hex()
            name = get_str(sub, FIELD_IMG_NAME)
            if name:
                seg["pic_name"] = name
            # 动画表情标记
            if get_str(sub, FIELD_IMG_EMOJI):
                seg["pic_emoji"] = True
            # 联网下载信息
            host = get_str(sub, FIELD_IMG_HOST)
            if host:
                seg["pic_host"] = host
            urls = {}
            for key, fno in (("198", FIELD_IMG_URL_198),
                             ("720", FIELD_IMG_URL_720),
                             ("0", FIELD_IMG_URL_ORI)):
                u = get_str(sub, fno)
                if u and u.startswith("/"):
                    urls[key] = u
            if urls and host:
                # 拼成完整 URL，按清晰度从高到低
                seg["pic_urls"] = {k: f"https://{host}{u}"
                                   for k, u in urls.items()}
            # 本地绝对路径（表情在 Emoji\emoji-recv，普通图在 Pic）
            for key, fno, prefix in (("720", FIELD_IMG_LOCAL_720, ""),
                                     ("198", FIELD_IMG_LOCAL_198, "::NTOSFull::"),
                                     ("0", FIELD_IMG_LOCAL_ORI, "::NTOSFull::")):
                p = get_str(sub, fno)
                if p:
                    if prefix and p.startswith(prefix):
                        p = p[len(prefix):]
                    if p and (p[1:3] == ":\\" or p.startswith("\\\\")):
                        seg.setdefault("pic_local", {})[key] = p
        # 引用/嵌套
        for ff, wwt, vv in sub:
            if ff == FIELD_QUOTE and wwt == WT_LEN:
                inner = wire(vv)
                if inner:
                    q = {
                        "type": get_int(inner, FIELD_SEG_TYPE),
                        "text": get_str(inner, FIELD_SEG_TEXT),
                        "uid": get_str(inner, FIELD_SEG_UID),
                    }
                    if q.get("text") or q.get("uid"):
                        seg["quote"] = {k: x for k, x in q.items() if x}
                break
        yield sub, seg


def parse_body(body: Optional[bytes]):
    """
    解析 40800 → (segments, kinds)

        segments  [(内容类型码, 文本)]
        kinds     {内容类型码}
    """
    segs, kinds = [], set()
    for _, seg in iter_segments(body):
        tcode = seg.get("type")
        if tcode is not None:
            kinds.add(tcode)
        if seg.get("text"):
            segs.append((tcode, seg["text"]))
    return segs, kinds


def render(body: Optional[bytes]) -> str:
    """只取正文，多段直接拼接（段内文本已自带占位符如 [图片]）。"""
    segs, _ = parse_body(body)
    return "".join(t for _, t in segs)


def render_labeled(body: Optional[bytes]) -> str:
    """
    带类型标注的渲染：文本原样，其余用占位符。
    与 render() 的区别是即使 45101 缺失也能给出可读标签。
    """
    parts = []
    for _, seg in iter_segments(body):
        tcode, text = seg.get("type"), seg.get("text")
        if text:
            parts.append(text)
        elif tcode in CONTENT_TYPE:
            parts.append(CONTENT_TYPE[tcode])
    return "".join(parts)


def extract_quote(body: Optional[bytes]) -> Optional[dict]:
    """取第一个引用段。"""
    for _, seg in iter_segments(body):
        if seg.get("quote"):
            return seg["quote"]
    return None


def dump_tree(body: Optional[bytes], max_depth: int = 4, max_items: int = 60):
    """
    调试用：把 40800 的字段树打印成文本（替代交互式 hexdump）。
    未知字段按出现顺序列出，便于反推语义。
    """
    lines = []

    def walk(buf: bytes, depth: int, path: str):
        if depth > max_depth or len(lines) >= max_items:
            return
        fields = wire(buf)
        if not fields:
            lines.append("  " * depth + f"{path} <不可解析 {len(buf)}B>")
            return
        for f, wt, v in fields:
            p = f"{path}.{f}"
            if wt == WT_LEN:
                sub = wire(v)
                if sub and len(v) <= 1500 and any(x[1] == WT_LEN for x in sub):
                    lines.append("  " * depth + f"{p} ({len(v)}B) ->")
                    walk(v, depth + 1, p)
                else:
                    try:
                        s = v.decode("utf-8")
                        printable = all(c.isprintable() or c in "\r\n\t" for c in s)
                    except UnicodeDecodeError:
                        printable = False
                    shown = ("TXT:" + s[:80]) if printable else v[:20].hex()
                    lines.append("  " * depth + f"{p} ({len(v)}B) {shown}")
            else:
                lines.append("  " * depth + f"{p} wt{wt} {v}")
            if len(lines) >= max_items:
                return

    walk(body, 0, "")
    return "\n".join(lines)
