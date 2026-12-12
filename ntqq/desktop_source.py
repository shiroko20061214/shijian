"""Adapters for stable NTQQ snapshots and existing message exports."""
import base64
import ctypes
try:
    import ctypes.wintypes as wt
except Exception:                     # Linux 没有 wintypes
    wt = None
import datetime as dt
import json
try:
    import msvcrt
except ImportError:
    msvcrt = None
import os
import re
import sqlite3
import tempfile
from contextlib import ExitStack, closing
from pathlib import Path

from .desktop_store import TYPES, KIND, label_time
from .proto import iter_segments

MAGIC = b"SQLite format 3\x00"

class SourceBusy(ValueError):
    pass


def row_to_record(chatkind, peer, row):
    """
    把 group_msg_table / c2c_msg_table 的一行转成导出记录。

    row 布局（与 sql_records 的 SELECT 一致）：
        mid, seq, mt, sub, direction, uid, uin, ts, local_ts, body, attachment
    """
    (mid, seq, mt, sub, direction, uid, uin, ts, local_ts, body, attachment) = row

    parts = [s for _, s in iter_segments(body) if s] if isinstance(body, bytes) else []
    parts = [{k: v for k, v in part.items() if v is not None} for part in parts]
    text = "".join(
        s.get("text") or ("[" + TYPES.get(s.get("type"), "其他") + "]") for s in parts)
    typ = TYPES.get(mt, "其他")
    meta = {"msg_type": mt, "sub_type": sub, "direction": direction, "segments": parts}

    # 戳一戳：整条只有 type 8 的空段（腾讯用它承载 poke）。
    # 有文字的 type 8 是入群/撤回一类的系统提示，不标成 poke。
    if parts and all(p.get("type") == 8 for p in parts):
        if any((p.get("text") or "").strip() for p in parts):
            meta["event"] = "system"
        else:
            typ = "戳一戳"
            meta["event"] = "poke"

    # 引用回复：把引用结构提到顶层，调用方不用自己翻 segments。
    quote = next((p.get("quote") for p in parts if p.get("quote")), None)
    if quote:
        typ = "引用回复"
        meta["reply_to"] = {
            "sender_uid": quote.get("uid") or "",
            "text": quote.get("text") or "",
            "msg_type": quote.get("type"),
        }

    if typ in ("戳一戳", "引用回复") and text.strip() in ("", "[系统]", "[引用]"):
        text = "[" + typ + "]"
    if body and not parts and isinstance(body, bytes):
        meta["unparsed_body_base64"] = base64.b64encode(body).decode()
    if isinstance(attachment, bytes) and attachment:
        meta["extra_40900_base64"] = base64.b64encode(attachment).decode()
    if not ts and local_ts:
        meta["time_source"] = "client"

    when = ts or local_ts or 0
    return dict(
        kind=chatkind,
        peer=str(peer),
        msg_id=mid,
        seq=seq,
        sender_uid=uid,
        sender_uin=uin if uin not in (0, "0") else "",
        time=when,
        time_iso=label_time(when) if when else "",
        type_label=typ,
        text=text or ("[" + typ + "]"),
        extra=meta,
    )


def file_kind(path):
    if Path(path).suffix.lower() in (".jsonl", ".ndjson"):
        return "jsonl"
    with open(path, "rb") as f:
        head = f.read(1024)
    if head.startswith(MAGIC):
        return "sqlite"
    if b"QQ_NT DB" in head:
        return "ntqq"
    if Path(path).suffix.lower() == ".db" and len(head) == 1024:
        return "cipher"
    raise ValueError("请打开 NTQQ 消息数据库（.db）或聊天记录 JSONL。")


def locked_read(path, *, stable=False):
    """
    打开数据库文件用于复制。

    两级策略：
      ① share=FILE_SHARE_READ(1)  —— 严格模式，排除其它写者，保证拷到一致快照
      ② 失败则 share=READ|WRITE|DELETE(7) —— 宽松模式，QQ 正在运行时也能读

    跨文件复制必须传 stable=True，同时持有主库和预写日志的只读锁。
    """
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE]
    create.restype = wt.HANDLE

    GENERIC_READ = 0x80000000
    OPEN_EXISTING = 3
    FILE_ATTRIBUTE_NORMAL = 0x80
    SEQ_SCAN = 0x08000000
    INVALID = ctypes.c_void_p(-1).value

    for share, strict in (((1, True),) if stable else ((1, True), (7, False))):
        h = create(str(path), GENERIC_READ, share, None,
                   OPEN_EXISTING, SEQ_SCAN | FILE_ATTRIBUTE_NORMAL, None)
        if h != INVALID:
            stream = os.fdopen(msvcrt.open_osfhandle(h, os.O_RDONLY | os.O_BINARY), "rb")
            stream._ntqq_shared = not strict      # 供上层判断是否"边写边读"
            return stream
        err = ctypes.get_last_error()
        if strict and not stable and err in (32, 33):
            continue                              # 共享冲突 → 试宽松模式
        if err in (32, 33):
            raise SourceBusy(
                "QQ 正独占此库，无法读取。请从系统托盘完全退出 QQ 后重试，"
                "或选择已离线的数据库备份。")
        raise ctypes.WinError(err)

    raise SourceBusy("无法打开数据库文件。")


def copy_snapshot(source, target, skip, progress, stop):
    source, target = Path(source), Path(target)
    with ExitStack() as stack:
        primary = stack.enter_context(locked_read(source, stable=True))
        journal = Path(str(source) + "-journal")
        if journal.exists() and journal.stat().st_size:
            raise ValueError("数据库有待处理的回滚日志，请让 QQ 正常打开并退出后重试。")
        files = [(primary, target, skip)]
        wal = Path(str(source) + "-wal")
        if wal.is_file():
            files.append((stack.enter_context(locked_read(wal, stable=True)), Path(str(target) + "-wal"), 0))
        total = sum(os.fstat(f.fileno()).st_size - offset for f, _, offset in files)
        done = 0
        for src, name, offset in files:
            src.seek(offset)
            with name.open("xb") as dst:
                while True:
                    stop()
                    block = src.read(4 << 20)
                    if not block:
                        break
                    dst.write(block)
                    done += len(block)
                    progress(f"正在复制只读快照  {done / (1<<20):,.0f} / {total / (1<<20):,.0f} MiB")


def sql_records(path, password, temp_dir, progress, stop):
    kind = file_kind(path)
    with tempfile.TemporaryDirectory(prefix="snapshot-", dir=temp_dir) as folder:
        snap = Path(folder) / "snapshot.db"
        copy_snapshot(path, snap, 1024 if kind == "ntqq" else 0, progress, stop)
        if kind in ("ntqq", "cipher"):
            from sqlcipher3 import dbapi2 as cipher
            if not password:
                raise ValueError("此数据库需要对应账号的数据库密钥。")
            db = cipher.connect(snap.as_uri() + "?mode=ro", uri=True)
        else:
            db = sqlite3.connect(snap.as_uri() + "?mode=ro", uri=True)
        with closing(db):
            db.execute("PRAGMA trusted_schema=OFF")
            if kind in ("ntqq", "cipher"):
                from .cipher import _apply_pragmas
                _apply_pragmas(db, password)
            try:
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            except Exception as e:
                raise ValueError("无法打开快照。请核对数据库密钥、NTQQ 版本，以及备份是否完整。") from e
            found = False
            for table, chatkind, peer_col in (("group_msg_table", "group", "40027"), ("c2c_msg_table", "private", "40030")):
                if table not in tables:
                    continue
                found = True
                cols = {str(r[1]) for r in db.execute("PRAGMA table_info(" + table + ")")}
                if "40800" not in cols or not ({peer_col, "40021"} & cols):
                    raise ValueError(table + " 的结构与支持的 NTQQ 字段不符。")
                names = [peer_col, "40021","40001","40003","40011","40012","40013","40020","40033","40050","40058","40800","40900"]
                aliases = {name.casefold(): name for name in cols}
                nick_cols = ("sendMemberName", "sendNickName", "sender_name", "senderNickName", "nickname")
                names.extend(aliases.get(n.casefold(), n) for n in nick_cols)
                select = ",".join("[" + k + "]" if k in cols else "NULL" for k in names)
                for row in db.execute("SELECT " + select + " FROM " + table):
                    stop()
                    peer, fallback = row[:2]
                    ident = str(peer) if peer not in (None,"","0",0) else str(fallback or "")
                    record = row_to_record(chatkind if ident else "unknown",ident or ("未标识的" + KIND[chatkind]),row[2:13])
                    nick = next((n.strip() for n in row[13:] if isinstance(n,str) and n.strip()), "")
                    if nick:
                        record["nickname"] = nick
                    yield record
            if not found:
                raise ValueError("库中没有群聊或私聊消息表，请选择 nt_msg.db。")
            # 表在但没有任何消息行：多半选错了库，或这是已清空的备份
            empty = all(
                not db.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone()
                for t in ("group_msg_table", "c2c_msg_table") if t in tables)
            if empty:
                raise ValueError(
                    "这个库里没有任何聊天消息。\n\n"
                    "可能选错了文件，或这是一份已清空的备份。\n"
                    "请确认选择的是 nt_msg.db。")


def filename_chat(path):
    name = Path(path).stem
    m = re.fullmatch(r"(?:group|user)_(\d+)(?:_\d+)?", name, re.I)
    if m:
        return "group", m[1]
    m = re.fullmatch(r"c2c_(\d+)", name, re.I)
    if m:
        return "private", m[1]
    return "unknown", name


def json_records(path, stop):
    kind_hint, peer_hint = filename_chat(path)
    known = {"kind","peer","title","time","time_iso","text","msg_id","seq","sender_uin","sender_uid","nickname",
             "recorded_nickname","avatar_data","role_at_send","type_label","extra"}
    with open(path, encoding="utf-8-sig") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            stop()
            try:
                r = json.loads(line)
                if not isinstance(r, dict) or not {"text","msg_id","segments","message","raw_message","message_id"} & r.keys():
                    raise ValueError("缺少消息字段")
                msg_kind = r.get("message_type")
                kind = r.get("kind") or ("group" if r.get("group_id") else "private" if r.get("peer_uin") else msg_kind if msg_kind in ("private","group") else kind_hint)
                if kind not in KIND:
                    raise ValueError("会话类型无法识别")
                partner = r.get("user_id") if kind=="private" else None
                if partner and str(partner)==str(r.get("self_id")):
                    partner=r.get("target_id")
                peer = str(r.get("peer") or r.get("group_id") or r.get("peer_uin") or partner or peer_hint)
                meta = dict(r.get("extra") or {})
                meta.update({k:v for k,v in r.items() if k not in known})
                stamp = int(r.get("time") or 0)
                if not stamp and r.get("time_iso"):
                    stamp = int(dt.datetime.fromisoformat(r["time_iso"]).timestamp())
                typ = str(r.get("type_label") or TYPES.get(r.get("msg_type"), "其他"))
                body = r.get("text")
                if body is None:
                    body = r.get("message",r.get("raw_message",r.get("segments")))
                    if isinstance(body,list):
                        rendered=[]
                        for s in body:
                            if not isinstance(s,dict): continue
                            data=s.get("data") if isinstance(s.get("data"),dict) else s
                            rendered.append(str(data["text"]) if "text" in data else "["+str(s.get("type") or typ)+"]")
                        body="".join(rendered)
                yield dict(kind=kind, peer=peer, title=str(r.get("title") or r.get("group_name") or ""), time=stamp,
                           text=str(body) if body is not None else "[" + typ + "]", msg_id=r.get("msg_id",r.get("message_id")), seq=r.get("seq",r.get("message_seq")),
                           sender_uin=r.get("sender_uin"), sender_uid=r.get("sender_uid"), nickname=r.get("nickname"),
                           recorded_nickname=r.get("recorded_nickname",r.get("nickname")), avatar_data=r.get("avatar_data"),
                           role_at_send=r.get("role_at_send"), type_label=typ, extra=meta)
            except (ValueError, TypeError, OverflowError, OSError) as e:
                raise ValueError(f"JSONL 第 {number} 行无法读取：{e}") from e


