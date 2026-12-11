"""Archive-local names and avatars. Contact files are opened only after selection."""
import base64
import csv
import json
import re
from pathlib import Path

MAX_IMAGE = 192 * 1024
DATA_URL = re.compile(r"^data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)$")
PROFILE_SQL = """CREATE TABLE IF NOT EXISTS profiles (
 account TEXT, scope TEXT, ident TEXT, name TEXT NOT NULL DEFAULT '', name_time INTEGER,
 image TEXT NOT NULL DEFAULT '', image_time INTEGER, PRIMARY KEY(account,scope,ident)) WITHOUT ROWID"""
UPSERT = """INSERT INTO profiles VALUES(?,?,?,?,?,?,?)
 ON CONFLICT(account,scope,ident) DO UPDATE SET
 name=CASE WHEN excluded.name<>'' AND excluded.name_time>=profiles.name_time THEN excluded.name ELSE profiles.name END,
 name_time=max(profiles.name_time,excluded.name_time),
 image=CASE WHEN excluded.image<>'' AND excluded.image_time>=profiles.image_time THEN excluded.image ELSE profiles.image END,
 image_time=max(profiles.image_time,excluded.image_time)"""


def clean(value):
    return str(value).strip() if isinstance(value,(str,int)) and not isinstance(value,bool) else ""


def identity(qq, uid):
    qq, uid = clean(qq), clean(uid)
    if qq and qq != "0":
        return "qq:" + qq
    return "uid:" + uid if uid else ""


def image_type(blob):
    if blob.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if blob.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if blob.startswith(b"RIFF") and blob[8:12] == b"WEBP":
        return "webp"
    return ""


def avatar_data(value):
    if not isinstance(value,str) or len(value) > MAX_IMAGE*4//3+48:
        return ""
    match = DATA_URL.fullmatch(value)
    if not match:
        return ""
    try:
        blob = base64.b64decode(match[2],validate=True)
    except ValueError:
        return ""
    return value if len(blob)<=MAX_IMAGE and image_type(blob)==match[1] else ""


def profile_row(account, scope, ident, name, image, stamp):
    return (account,scope,ident,name,stamp if name else -1,image,stamp if image else -1)


def from_message(row):
    """Return explicit message identity and archive-local evidence for absent fields."""
    extra = dict(row.get("extra") or {})
    sender = extra.get("sender") if isinstance(extra.get("sender"),dict) else {}
    account = clean(row.get("account") or extra.get("account") or extra.get("self_id"))
    if account:
        extra["account"] = account
    qq = clean(row.get("sender_uin"))
    if qq in ("","0"):
        qq = clean(sender.get("user_id") or extra.get("user_id"))
    uid = clean(row.get("sender_uid") or sender.get("uid") or extra.get("senderUid"))
    if uid == "0":
        uid=""
    if qq == "0":
        qq = ""
    ident = identity(qq,uid)
    raw = row.get("recorded_nickname",row.get("nickname"))
    recorded = clean(raw or extra.get("sender_name") or extra.get("sendMemberName") or
                     extra.get("sendNickName") or extra.get("senderNickName") or sender.get("card") or sender.get("nickname"))
    image = avatar_data(row.get("avatar_data") or extra.get("avatar_data") or sender.get("avatar_data")
                        or row.get("avatar") or extra.get("avatar"))
    if image:
        for k in ("avatar","avatar_data"):
            if extra.get(k)==image:
                extra.pop(k)
    kind, peer = row["kind"], str(row["peer"])
    conv = kind + ":" + peer
    title = clean(row.get("title"))
    pretty = title not in ("",peer,"私聊 "+peer,"QQ "+peer)
    local_name = recorded or clean(row.get("nickname")) or (title if kind=="private" and peer in (qq,uid) and pretty else "")
    stamp = int(row.get("time") or 0)
    evidence = []
    if ident and (local_name or image):
        evidence.append(profile_row(account,conv,ident,local_name,image,stamp))
    public_name = clean(sender.get("nickname") or extra.get("sendNickName"))
    if not public_name and kind=="private" and peer in (qq,uid):
        public_name=local_name
    if ident and (public_name or image):
        evidence.append(profile_row(account,"",ident,public_name,image,stamp))
    if qq and uid:
        evidence.extend((a,s,"uid:"+uid,n,t,p,it) for a,s,_,n,t,p,it in tuple(evidence))
    return account,ident,qq,uid,recorded,extra,evidence


def install(db):
    db.execute(PROFILE_SQL)
    db.execute("CREATE TABLE IF NOT EXISTS chat_images(conv TEXT PRIMARY KEY,image TEXT NOT NULL)")


def view(db):
    enhanced = bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='profiles'").fetchone())
    if enhanced:
        db.execute("""CREATE TEMP VIEW archive_messages AS
          SELECT m.*,coalesce(nullif(m.nick,''),nullif(p.name,''),g.name,'') AS shown_name,
            coalesce(nullif(p.image,''),g.image,'') AS avatar_data
          FROM main.msg m
          LEFT JOIN main.profiles p ON (p.account,p.scope,p.ident)=(m.account,m.conv,m.ident)
          LEFT JOIN main.profiles g ON (g.account,g.scope,g.ident)=(m.account,'',m.ident)""")
    else:
        db.execute("CREATE TEMP VIEW archive_messages AS SELECT m.*,m.nick AS shown_name,'' AS avatar_data FROM main.msg m")
    return enhanced


def contact_rows(path):
    if path.suffix.lower()==".csv":
        csv.field_size_limit(max(csv.field_size_limit(),MAX_IMAGE*4//3+64))
        with path.open(encoding="utf-8-sig", newline="") as f:
            yield from csv.DictReader(f)
        return
    with path.open(encoding="utf-8-sig") as f:
        obj=json.load(f)
    records = obj.get("data",obj.get("contacts")) if isinstance(obj,dict) else obj
    if not isinstance(records,list):
        raise ValueError("通讯录 JSON 应为联系人数组，或包含 data 数组。")
    yield from records


def contact_image(folder, value):
    if not value:
        return ""
    image = avatar_data(value)
    if image:
        return image
    if not isinstance(value,str) or ":" in value or value.startswith(("/", "\\")):
        raise ValueError("头像应为通讯录目录内的 PNG、JPEG 或 WebP 文件，或内嵌图片。")
    f=(folder/value).resolve()
    if not f.is_relative_to(folder) or f.suffix.lower() not in (".jpg",".jpeg",".png",".webp"):
        raise ValueError("头像文件须位于通讯录目录内。")
    with f.open("rb") as src:
        blob=src.read(MAX_IMAGE+1)
    fmt=image_type(blob)
    if len(blob)>MAX_IMAGE or not fmt:
        raise ValueError("头像格式不支持或超过 192 KiB。")
    return "data:image/"+fmt+";base64,"+base64.b64encode(blob).decode("ascii")


def import_contacts(db, path, stop):
    path=Path(path).resolve()
    accounts={r[0] for r in db.execute("SELECT DISTINCT account FROM msg")}
    def owns_chat(conv, account):
        owners=db.execute("SELECT DISTINCT account FROM msg WHERE conv=? LIMIT 2",(conv,)).fetchall()
        return len(owners)==1 and owners[0][0]==account

    matched=0
    for index,r in enumerate(contact_rows(path),1):
        stop()
        try:
            if not isinstance(r,dict):
                raise ValueError("需要一条联系人记录。")
            acct=clean(r.get("account") or r.get("self_id"))
            if not acct and len(accounts)==1:
                acct=next(iter(accounts))
            elif not acct and len(accounts)>1:
                raise ValueError("多账号档案需要在通讯录中指定 account。")
            if acct not in accounts:
                continue
            ident=identity(r.get("qq") or r.get("user_id") or r.get("uin"),r.get("uid"))
            group=clean(r.get("group_id"))
            scope="group:"+group if group else ""
            if group and not ident:
                if not owns_chat(scope,acct): continue
                title=clean(r.get("group_name") or r.get("title"))
                image=contact_image(path.parent,r.get("avatar_data") or r.get("avatar"))
                if title: db.execute("UPDATE chat SET title=? WHERE conv=?",(title,scope))
                if image: db.execute("INSERT OR REPLACE INTO chat_images VALUES(?,?)",(scope,image))
            else:
                if not ident: raise ValueError("缺少 qq、uid 或 group_id。")
                # A UID can appear on records which also carry a numeric QQ.
                # Match the source identifier, then update only identities witnessed for this owner.
                col="sender" if ident.startswith("qq:") else "uid"
                sql=f"SELECT DISTINCT ident,uid FROM msg WHERE account=? AND {col}=?"
                args=(acct,ident.split(":",1)[1])
                if scope:
                    sql+=" AND conv=?"
                    args+=(scope,)
                identities=set()
                for seen,uid in db.execute(sql,args):
                    identities.add(seen)
                    if uid: identities.add("uid:"+uid)
                if not identities: continue
                title=clean((r.get("card") if group else r.get("remark")) or r.get("nickname") or r.get("name"))
                image=contact_image(path.parent,r.get("avatar_data") or r.get("avatar"))
                if title or image:
                    db.executemany(UPSERT,(profile_row(acct,scope,key,title,image,2**62) for key in identities))
                if not group and ident.startswith("qq:") and owns_chat("private:"+ident[3:],acct):
                    peer=ident[3:]
                    if title: db.execute("UPDATE chat SET title=? WHERE conv=? AND title IN (?,?,?)",
                                         (title,"private:"+peer,peer,"QQ "+peer,"私聊 "+peer))
                    if image and db.execute("SELECT 1 FROM chat WHERE conv=?",("private:"+peer,)).fetchone():
                        db.execute("INSERT OR REPLACE INTO chat_images VALUES(?,?)",("private:"+peer,image))
            if title or image: matched+=1
        except (ValueError,TypeError,OSError,csv.Error) as exc:
            raise ValueError(f"通讯录第 {index} 条：{exc}") from exc
    if not matched:
        raise ValueError("通讯录中没有匹配当前档案的资料。请核对 QQ 号、群号和账号。")
    return matched

