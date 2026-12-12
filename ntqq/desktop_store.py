"""Local, replace-on-success archive index, literal search and streaming exports."""
import csv
import datetime as dt
import html
import json
import os
import re
import sqlite3
import tempfile
import unicodedata
from contextlib import closing
from pathlib import Path
from . import archive_profiles as prof

PAGE = 60
ARCHIVE_ID = 0x534A5151
ROLE = {"owner": "群主", "admin": "管理员", "member": "成员"}
KIND = {"group": "群聊", "private": "私聊", "unknown": "未分类"}
TYPES = {1: "文本", 2: "图片", 3: "文件", 4: "语音", 5: "视频", 6: "表情", 7: "引用", 8: "系统", 9: "卡片"}


def norm(value):
    return unicodedata.normalize("NFKC", str(value or "")).casefold()


def compact(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def label_time(ts):
    if ts:
        try:
            return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
        except (ValueError, OSError, OverflowError):
            pass
    return ""


def readonly(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA trusted_schema=OFF")
    db.create_function("fold",1,norm,deterministic=True)
    prof.view(db)
    return db


def copy_archive(path, staging, progress, stop):
    """Back up a selected archive into a private working database before any edits."""
    with closing(readonly(path)) as src, closing(sqlite3.connect(staging)) as dest:
        if (src.execute("PRAGMA application_id").fetchone()[0] != ARCHIVE_ID or
                src.execute("PRAGMA user_version").fetchone()[0] != 1):
            raise ValueError("无法识别此拾笺档案或版本。")

        def copied(status, remaining, total):
            stop()
            if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise ValueError("档案正在使用，请稍后重试。")
            progress(f"正在读取档案  {total - remaining:,} / {total:,} 页")

        src.backup(dest, pages=512, progress=copied)
        dest.execute("PRAGMA trusted_schema=OFF")
        with dest:
            dest.execute("BEGIN IMMEDIATE")
            upgrade_profiles(dest, stop)


def _insert_rows(db, rows, progress, stop):
    chats, types, batch, profiles, images = {}, set(), [], {}, {}
    n = 0
    private_titles = {}
    insert = """INSERT INTO msg(conv,ts,sender,uid,nick,role,typ,body,mid,seq,extra,search,account,ident)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""
    def flush():
        db.executemany(insert,batch)
        db.executemany(prof.UPSERT,profiles.values())
        db.executemany("INSERT OR REPLACE INTO chat_images VALUES(?,?)",images.items())
        batch.clear()
        profiles.clear()
        images.clear()
    for r in rows:
        stop()
        kind, peer = r["kind"], str(r["peer"])
        conv = kind + ":" + peer
        title = r.get("title") or (KIND[kind] + " " + peer)
        ts = int(r.get("time") or 0)
        if not label_time(ts): ts = 0
        meta = chats.setdefault(conv,[conv,kind,peer,title,0,0])
        if r.get("title"): meta[3] = title
        meta[4] += 1
        meta[5] = max(meta[5],ts)
        account,identity,qq,uid,nick,extra,evidence = prof.from_message(r)
        if kind=="private" and peer in (qq,uid) and nick:
            previous=private_titles.get(conv)
            if previous is None or ts>=previous[0]:
                private_titles[conv]=(ts,nick)
        for p in evidence:
            key=p[:3]
            old=profiles.get(key)
            if old:
                name,nt = (p[3],p[4]) if p[4]>=old[4] else (old[3],old[4])
                image,it = (p[5],p[6]) if p[6]>=old[6] else (old[5],old[6])
                p=(*key,name,nt,image,it)
            profiles[key]=p
        chat_image=prof.avatar_data(r.get("chat_avatar_data") or extra.get("chat_avatar_data"))
        if not chat_image and kind=="private" and peer in (qq,uid) and evidence:
            chat_image=evidence[0][5]
        if chat_image: images[conv]=chat_image
        role=r.get("role_at_send") if kind=="group" else ""
        mid,seq=(str(r[k]) if r.get(k) is not None else "" for k in ("msg_id","seq"))
        typ=r.get("type_label") or "其他"
        types.add(typ)
        body=str(r.get("text") or "")
        batch.append((conv,ts,qq,uid,nick,role if role in ROLE else "",typ,body,mid,seq,compact(extra),norm(body),account,identity))
        n+=1
        if len(batch)==1000:
            stop()                    # 每批检查一次取消
            flush()
            progress(f"已读取 {n:,} 条消息")
    flush()
    for conv,(_,nick) in private_titles.items():
        entry=chats[conv]
        if entry[3] in (entry[2],"私聊 "+entry[2],"QQ "+entry[2]):
            entry[3]=nick
    db.executemany("""INSERT INTO chat VALUES(?,?,?,?,?,?) ON CONFLICT(conv) DO UPDATE SET
      total=total+excluded.total,last=max(last,excluded.last),
      title=CASE WHEN chat.title IN (chat.peer,'群聊 '||chat.peer,'私聊 '||chat.peer) THEN excluded.title ELSE chat.title END""",chats.values())
    db.executemany("INSERT OR IGNORE INTO message_type VALUES(?)",((t,) for t in types))
    return {"messages":n,"chats":len(chats)}


def _cancellable(db,stop):
    def check():
        try:
            stop()
            return 0
        except InterruptedError:
            return 1
    db.set_progress_handler(check,10000)


def build_index(path, rows, progress, stop, fast=False):
    """
    fast=True 时跳过全文索引重建和 ANALYZE。

    ⚠️ fts5 trigram 分词对中文很慢：1.8 万条要 10~20 秒。
       打开单个会话时没必要等它——搜索可以先用 instr 扫，
       全文索引交给 build_fts() 在后台补。
    """
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=OFF")  # Private staging file only.
        db.execute("PRAGMA synchronous=OFF")
        db.execute("PRAGMA cache_size=-16384")
        db.execute(f"PRAGMA application_id={ARCHIVE_ID}")
        db.execute("PRAGMA user_version=1")
        db.executescript("""
          CREATE TABLE msg(id INTEGER PRIMARY KEY, conv TEXT NOT NULL, ts INTEGER NOT NULL, sender TEXT,
            uid TEXT,nick TEXT,role TEXT,typ TEXT,body TEXT,mid TEXT,seq TEXT,extra TEXT,search TEXT,
            account TEXT NOT NULL DEFAULT '',ident TEXT NOT NULL DEFAULT '');
          CREATE TABLE chat(conv TEXT PRIMARY KEY,kind TEXT,peer TEXT,title TEXT,total INTEGER DEFAULT 0,last INTEGER DEFAULT 0);
          CREATE TABLE message_type(name TEXT PRIMARY KEY);
          CREATE VIRTUAL TABLE ft USING fts5(search,content='msg',content_rowid='id',tokenize='trigram');
        """)
        prof.install(db)
        _cancellable(db,stop)
        try:
            info=_insert_rows(db,rows,progress,stop)
            if not info["messages"]:
                # 选错了文件（如 group_info.db）或库是空的
                raise ValueError(
                    "这个文件里没有可读取的聊天消息。\n\n"
                    "请选择 nt_msg.db（消息库），"
                    "而不是 group_info.db（群资料）或 profile_info.db（昵称库）。")
            progress(f"正在为 {info['messages']:,} 条消息建立索引")
            # ⚠️ CREATE INDEX / fts5 rebuild / ANALYZE 都在 C 层执行，
            #    progress_handler 拦不住。所以逐个提交，并在每步之间检查取消。
            stop()
            db.commit()
            steps = ["CREATE INDEX ix_chat_time ON msg(conv,ts,id)",
                     "CREATE INDEX ix_time ON msg(ts,id)"]
            if not fast:
                steps += ["CREATE INDEX ix_sender ON msg(sender,conv,ts)",
                          "CREATE INDEX ix_uid ON msg(uid)",
                          "CREATE INDEX ix_profile ON msg(account,ident,conv)",
                          "INSERT INTO ft(ft) VALUES('rebuild')",
                          "ANALYZE"]
            for i, sql in enumerate(steps, 1):
                stop()
                if "ft(ft)" in sql:
                    label = "全文索引"
                elif sql.startswith("CREATE INDEX"):
                    label = sql.split()[2]
                else:
                    label = sql.split()[0]
                progress(f"正在建立索引 {i}/{len(steps)}：{label}")
                db.execute(sql)
                db.commit()
                stop()
            db.commit()
        except sqlite3.OperationalError:
            stop()
            raise
    return info


def append_index(path, rows, progress, stop):
    with closing(sqlite3.connect(path)) as db:
        _cancellable(db,stop)
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")
                last=db.execute("SELECT coalesce(max(id),0) FROM msg").fetchone()[0]
                if not db.execute("SELECT 1 FROM sqlite_master WHERE name='profiles'").fetchone():
                    upgrade_profiles(db,stop)
                info=_insert_rows(db,rows,progress,stop)
                db.execute("INSERT INTO ft(rowid,search) SELECT id,search FROM msg WHERE id>?",(last,))
                stop()
        except sqlite3.OperationalError:
            stop()
            raise
    return {"messages":info["messages"]}


def upgrade_profiles(db, stop):
    """Upgrade a private copy of a 1.x archive; keep row IDs and its FTS index."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='profiles'").fetchone():
        return
    prof.install(db)
    db.execute("ALTER TABLE msg ADD COLUMN account TEXT NOT NULL DEFAULT ''")
    db.execute("ALTER TABLE msg ADD COLUMN ident TEXT NOT NULL DEFAULT ''")
    _cancellable(db,stop)
    cursor=0
    while True:
        stop()
        block=db.execute("""SELECT m.id,c.kind,c.peer,c.title,m.ts,m.sender,m.uid,m.nick,m.extra FROM msg m
                            JOIN chat c USING(conv) WHERE m.id>? ORDER BY m.id LIMIT 1000""",(cursor,)).fetchall()
        if not block: break
        updates,observed=[],[]
        for i,kind,peer,title,ts,qq,uid,nick,extra in block:
            src=dict(kind=kind,peer=peer,title=title,time=ts,sender_uin=qq,sender_uid=uid,nickname=nick,extra=json.loads(extra))
            account,identity,qq,uid,nick,_,evidence=prof.from_message(src)
            updates.append((account,identity,qq,uid,nick,i))
            observed.extend(evidence)
        db.executemany("UPDATE msg SET account=?,ident=?,sender=?,uid=?,nick=? WHERE id=?",updates)
        db.executemany(prof.UPSERT,observed)
        cursor=block[-1][0]
    db.execute("CREATE INDEX ix_profile ON msg(account,ident,conv)")
    # Older releases could commit appended messages without their FTS entries.
    try:
        db.execute("INSERT INTO ft(ft,rank) VALUES('integrity-check',1)")
    except sqlite3.DatabaseError as exc:
        if (getattr(exc,"sqlite_errorcode",0) & 255) != sqlite3.SQLITE_CORRUPT:
            raise
        db.execute("INSERT INTO ft(ft) VALUES('rebuild')")
    stop()


def describe_index(path):
    with closing(readonly(path)) as db:
        if (db.execute("PRAGMA application_id").fetchone()[0] != ARCHIVE_ID or
                db.execute("PRAGMA user_version").fetchone()[0] != 1):
            raise ValueError("无法识别此拾笺索引档案或版本。")
        chats = [dict(r) for r in db.execute("SELECT conv,kind,peer,title,total,last FROM chat ORDER BY last DESC,conv")]
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_images'").fetchone():
            pics=dict(db.execute("SELECT conv,image FROM chat_images"))
            for c in chats:
                if c["conv"] in pics: c["avatar_data"]=pics[c["conv"]]
        types = [r[0] for r in db.execute("SELECT name FROM message_type ORDER BY name")]
        return {"chats":chats, "types":types, "messages":sum(c["total"] for c in chats)}


def export_index(index, destination, filters, progress, stop):
    destination = Path(destination)
    fd, name = tempfile.mkstemp(dir=destination.parent, prefix=".qq-archive-", suffix=".part")
    os.close(fd)
    try:
        with closing(readonly(index)) as db:
            parts, _ = query_parts(filters)
            if parts:
                rows = (record(r) for r in sql_rows(db, filters))
                count = build_index(name, rows, progress, stop)["messages"]
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='chat_images'").fetchone():
                    with closing(sqlite3.connect(name)) as out:
                        out.executemany("""INSERT OR REPLACE INTO chat_images SELECT ?,?
                                          WHERE EXISTS(SELECT 1 FROM chat WHERE conv=?)""",
                                        ((c,p,c) for c,p in db.execute("SELECT conv,image FROM chat_images")))
                        out.commit()
            else:
                count = db.execute("SELECT coalesce(sum(total),0) FROM chat").fetchone()[0]
                def copied(status, remaining, total):
                    stop()
                    progress(f"正在保存索引档案  {total - remaining:,} / {total:,} 页")
                with closing(sqlite3.connect(name)) as dest:
                    db.backup(dest, pages=512, progress=copied)
        stop()
        os.replace(name, destination)
        return count
    finally:
        Path(name).unlink(missing_ok=True)


def build_fts(path, progress=None):
    """
    补建 fast 模式跳过的东西（后台调用）。

    顺序：次要索引 → 全文索引 → ANALYZE。
    跑完后搜索走 fts5，速度快一个量级。
    """
    say = progress or (lambda m: None)
    say("正在补建索引…")
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("PRAGMA synchronous=OFF")
        for sql in ("CREATE INDEX IF NOT EXISTS ix_sender ON msg(sender,conv,ts)",
                    "CREATE INDEX IF NOT EXISTS ix_uid ON msg(uid)",
                    "CREATE INDEX IF NOT EXISTS ix_profile ON msg(account,ident,conv)"):
            db.execute(sql)
            db.commit()
        say("正在补建全文索引…")
        db.execute("INSERT INTO ft(ft) VALUES('rebuild')")
        db.commit()
        db.execute("ANALYZE")
        db.commit()
    say("索引已全部就绪")


def query_parts(f):
    parts, args = [], []
    if f.get("conv"):
        parts.append("m.conv=?")
        args.append(f["conv"])
    if f.get("convs"):
        parts.append("m.conv IN (" + ",".join("?" for _ in f["convs"]) + ")")
        args.extend(f["convs"])
    sender=(f.get("sender") or "").strip()
    if sender:
        if sender.isdecimal() or sender.startswith("u_"):
            parts.append("(m.sender=? OR m.uid=?)")
            args.extend([sender,sender])
        else:
            parts.append("(m.uid=? OR instr(fold(m.shown_name),?)>0)")
            args.extend([sender,norm(sender)])
    for key, col in (("role", "role"), ("type", "typ")):
        if f.get(key):
            if key == "role":
                parts.append("m.conv GLOB 'group:*'")
            parts.append("m." + col + "=?")
            args.append("" if key == "role" and f[key] == "unknown" else f[key])
    for key, op, extra in (("start", ">=", 0), ("end", "<", 1)):
        if f.get(key):
            day = dt.date.fromisoformat(f[key]) + dt.timedelta(days=extra)
            parts.append("m.ts" + op + "? AND m.ts<>0")
            args.append(int(dt.datetime.combine(day, dt.time()).timestamp()))
    if f.get("start") and f.get("end") and f["start"] > f["end"]:
        raise ValueError("开始日期晚于结束日期。")
    q = norm(f.get("q", "").strip())
    terms=list(dict.fromkeys(q.split())) if f.get("match")=="words" else ([q] if q else [])
    # fts 就绪走全文索引（快一个量级）；没就绪走 instr 兜底。
    # 两者不能 OR 混用——OR 会让 SQLite 放弃索引改全表扫。
    use_fts = bool(f.get("_fts_ready"))
    for q in terms:
        if use_fts and len(q) >= 3 and "\x00" not in q:
            parts.append("m.id IN (SELECT rowid FROM ft WHERE ft MATCH ?)")
            args.append('"' + q.replace('"', '""') + '"')
        else:
            parts.append("instr(m.search,?)>0")
            args.append(q)
    return parts, args


def sql_rows(db, f, cursor=None, limit=None):
    parts, args = query_parts(f)
    desc = f.get("order") != "asc"
    if cursor:
        parts.append("(m.ts,m.id)" + ("<" if desc else ">") + "(?,?)")
        args.extend([int(cursor[0]), int(cursor[1])])
    direction = " DESC" if desc else " ASC"
    where = (" WHERE " + " AND ".join(parts)) if parts else ""
    sql = ("SELECT m.id,m.conv,m.ts,m.sender,m.uid,m.nick,m.shown_name,m.avatar_data,m.role,m.typ,m.body,m.mid,m.seq,m.extra,"
           "c.kind,c.peer,c.title FROM archive_messages m JOIN chat c ON c.conv=m.conv" + where +
           " ORDER BY m.ts" + direction + ",m.id" + direction)
    if limit:
        sql += " LIMIT ?"
        args.append(limit)
    return db.execute(sql, args)


def record(r):
    return dict(kind=r["kind"], peer=r["peer"], title=r["title"], time=r["ts"],
                time_iso=label_time(r["ts"]), sender_uin=r["sender"], sender_uid=r["uid"],
                nickname=r["shown_name"], recorded_nickname=r["nick"], avatar_data=r["avatar_data"],
                role_at_send=r["role"], type_label=r["typ"], text=r["body"],
                msg_id=r["mid"], seq=r["seq"], extra=json.loads(r["extra"]))


def page(path, filters, cursor=None, stop=None, limit=None):
    with closing(readonly(path)) as db:
        if stop: _cancellable(db,stop)
        # 检测全文索引是否已就绪（fast 模式可能还在后台建）
        filters = dict(filters or {})
        size = max(1, min(int(limit or PAGE), PAGE))
        if filters.get("q"):
            try:
                filters["_fts_ready"] = bool(
                    db.execute("SELECT 1 FROM ft_idx LIMIT 1").fetchone())
            except Exception:                             # noqa: BLE001
                filters["_fts_ready"] = False
        rows = list(sql_rows(db, filters, cursor, size + 1))
        total = None
        if not cursor:
            parts, args = query_parts(filters)
            source = "archive_messages" if any("shown_name" in p for p in parts) else "msg"
            total = db.execute("SELECT count(*) FROM "+source+" m"+(" WHERE "+" AND ".join(parts) if parts else ""), args).fetchone()[0]
        items=[record(r) for r in rows[:size]]
        return {"items": items,
                "total": total,
                "next": [rows[size-1]["ts"], rows[size-1]["id"]] if len(rows) > size else None}


def safe_cell(s):
    s = str(s)
    return "'" + s if re.match(r"^\s*[=+\-@＝＋－＠]|^[\t\r\n]", s) else s


def export_file(index, dest, fmt, filters, progress, stop):
    dest = Path(dest)
    if fmt not in ("txt", "jsonl", "csv", "html"):
        raise ValueError("不支持的导出格式。")
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".qq-export-", suffix=".part")
    n = 0
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig" if fmt == "csv" else "utf-8", newline="") as out, closing(readonly(index)) as db:
            if fmt == "csv":
                writer = csv.writer(out)
                writer.writerow(["会话类型","会话标识","会话名称","本地时间","Unix 时间","发送者 QQ","发送者 UID","昵称","发送时身份","消息类型","消息 ID","序号","正文"])
            if fmt == "html":
                out.write('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>QQ 聊天记录</title><style>body{font:16px/1.6 system-ui;background:#f5f7f5;color:#203932;max-width:880px;margin:2em auto;padding:1em}article{background:white;border-radius:14px;padding:1em;margin:.6em 0;border:1px solid #d6e5df}small{color:#47655d}p{white-space:pre-wrap;overflow-wrap:anywhere}</style><h1>QQ 聊天记录</h1>')
            for row in sql_rows(db, filters):
                stop()
                r = record(row)
                role = "不适用" if r["kind"] == "private" else ROLE.get(r["role_at_send"], "未记录")
                when = r["time_iso"] or "时间未记录"
                who = (r["nickname"] + " " + (r["sender_uin"] or r["sender_uid"] or "发送者未记录")).strip()
                head = f"{when} · {r['title']} · {who} · {role} · {r['type_label']}"
                if fmt == "jsonl":
                    out.write(compact(r) + "\n")
                elif fmt == "txt":
                    out.write(head + "\n" + r["text"] + "\n\n")
                elif fmt == "csv":
                    writer.writerow([safe_cell(v) for v in (KIND[r["kind"]],r["peer"],r["title"],when,r["time"],
                        r["sender_uin"],r["sender_uid"],r["nickname"],role,r["type_label"],r["msg_id"],r["seq"],r["text"])])
                else:
                    out.write("<article><small>" + html.escape(head) + "</small><p>" + html.escape(r["text"]) + "</p></article>\n")
                n += 1
                if n % 1000 == 0:
                    progress(f"已写出 {n:,} 条消息")
            if fmt == "html":
                out.write("</html>")
        stop()
        os.replace(tmp, dest)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return n

