"""Regression coverage using generated archives only."""
import base64
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from ntqq import archive_profiles as profiles, desktop_store as store
from ntqq.archive_app import ArchiveReader
from ntqq.desktop_source import SourceBusy, copy_snapshot, json_records, sql_records

PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/l9sAAAAASUVORK5CYII="
NOOP = lambda *args: None


def message(mid, **kw):
    return dict(dict(kind="group",peer="90000",sender_uin="11001",time=100,
                     msg_id=str(mid),text="桥边 ＡＢＣ 100% _"),**kw)


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.index = self.root / "fixture.sjdb"

    def build(self, rows):
        store.build_index(self.index,rows,NOOP,NOOP)

    def rows(self, **filters):
        return store.page(self.index,filters)["items"]

    def test_profile_scopes(self):
        self.build([message(1,nickname="旧名",sender_uid="u_alice",extra={"account":"A"}),
                    message(2,time=200,extra={"account":"A","sender":{"card":"新名","nickname":"公用昵称","avatar_data":PNG}}),
                    message(3,extra={"account":"A"}),message(4,peer="90001",extra={"account":"A"}),
                    message(5,extra={"account":"B"}),message(6,extra={"account":"A"},sender_uin="",sender_uid="u_alice")])
        rows={r["msg_id"]:r for r in self.rows()}
        self.assertEqual([rows[str(i)]["nickname"] for i in range(1,7)],["旧名","新名","新名","公用昵称","","旧名"])
        self.assertEqual(rows["3"]["recorded_nickname"],"")
        self.assertEqual(rows["4"]["avatar_data"],PNG)
        self.assertEqual(rows["5"]["avatar_data"],"")
        self.assertEqual(rows["3"]["role_at_send"],"")

    def test_contacts_atomic_and_export(self):
        self.build([message(1),message(2,nickname="发言时名字"),message(3,peer="90001")])
        (self.root/"a.png").write_bytes(base64.b64decode(PNG.split(",")[1]))
        csvfile=self.root/"contacts.csv"
        csvfile.write_text("qq,nickname,avatar,group_id,card,group_name\n11001,联系人,a.png,,,\n11001,,,90000,群名片,\n,,a.png,90000,,读书群","utf-8-sig")
        with closing(sqlite3.connect(self.index)) as db, db:
            self.assertEqual(profiles.import_contacts(db,csvfile,NOOP),3)
        self.assertEqual([x["nickname"] for x in self.rows(conv="group:90000")],["发言时名字","群名片"])
        self.assertEqual(self.rows(conv="group:90001")[0]["nickname"],"联系人")
        for fmt in ("sjdb","jsonl","csv","txt","html"):
            dest=self.root/("export."+fmt)
            export=store.export_index if fmt=="sjdb" else lambda src,out,f,prog,check:store.export_file(src,out,fmt,f,prog,check)
            self.assertEqual(export(self.index,dest,{"sender":"群名片"},NOOP,NOOP),1)
            if fmt=="sjdb": self.assertEqual(store.describe_index(dest)["chats"][0]["avatar_data"],PNG)
            if fmt=="jsonl":
                p=self.root/"roundtrip.sjdb";store.build_index(p,json_records(dest,NOOP),NOOP,NOOP)
                row=store.page(p,{})["items"][0]
                self.assertEqual((row["nickname"],row["recorded_nickname"],row["avatar_data"]),("群名片","",PNG))
        bad=self.root/"bad.json"
        bad.write_text(json.dumps([{"qq":"11001","nickname":"不应提交"},{"qq":"11001","avatar":"../a.png"}]),"utf8")
        with self.assertRaises(ValueError), closing(sqlite3.connect(self.index)) as db, db:
            profiles.import_contacts(db,bad,NOOP)
        self.assertEqual(self.rows(conv="group:90001")[0]["nickname"],"联系人")

    def test_private_title_and_uid_contact(self):
        self.build([message(1,kind="private",peer="11001",sender_uid="u_friend",nickname="友人"),
                    message(2,peer="90001",sender_uid="u_friend"),
                    message(3,peer="90002",sender_uid="u_other",sender_uin="11002"),
                    message(4,peer="90003",sender_uid="u_other",sender_uin="")])
        self.assertEqual(next(c["title"] for c in store.describe_index(self.index)["chats"] if c["kind"]=="private"),"友人")
        f=self.root/"contacts.json"
        f.write_text(json.dumps([{"uid":"u_other","nickname":"UID联系人"}]),"utf8")
        with closing(sqlite3.connect(self.index)) as db,db:
            self.assertEqual(profiles.import_contacts(db,f,NOOP),1)
        self.assertEqual(len(self.rows(sender="UID联系")),2)
        self.assertEqual(len(self.rows(sender="u_other")),2)

    def test_search_and_pagination(self):
        self.build([message(i,nickname="Ａlice" if i%2 else "",text="桥东集合，带ＡＢＣ。100% _"+'"') for i in range(123)])
        for q in ("桥","集合","ＡＢＣ","100%","_",'"',"集合，带"):
            self.assertEqual(store.page(self.index,{"q":q})["total"],123,q)
        self.assertEqual(store.page(self.index,{"q":"ABC 桥东","match":"words","sender":"aLi"})["total"],123)
        self.assertEqual(store.page(self.index,{"q":"ABC 桥东"})["total"],0)
        self.assertEqual(store.page(self.index,{"sender":"1100"})["total"],0)
        for order in ("asc","desc"):
            cursor=None; ids=[]
            while True:
                p=store.page(self.index,{"order":order},cursor)
                ids.extend(int(r["msg_id"]) for r in p["items"]);cursor=p["next"]
                if not cursor:break
            self.assertEqual(ids, sorted(range(123),reverse=order=="desc"))
        with self.assertRaises(ValueError):store.page(self.index,{"start":"2024-02-01","end":"2024-01-01"})

    def test_incremental_search_and_failure_rollback(self):
        self.build([message(1,text="first")])
        store.append_index(self.index,[message(2,text="second")],NOOP,NOOP)
        self.assertEqual(len(self.rows(q="second")),1)
        with closing(sqlite3.connect(self.index)) as db,db:db.execute("DROP TABLE ft")
        with self.assertRaises(sqlite3.Error):store.append_index(self.index,[message(3)],NOOP,NOOP)
        self.assertEqual(len(self.rows()),2)
        self.assertEqual(store.describe_index(self.index)["messages"],2)

    def test_open_legacy_archive_never_modifies_original(self):
        self.build([message(1,nickname="过去"),message(2)])
        with closing(sqlite3.connect(self.index)) as db,db:
            db.execute("INSERT INTO ft(ft,rowid,search) SELECT 'delete',id,search FROM msg WHERE id=2")
            db.execute("DROP TABLE profiles");db.execute("DROP TABLE chat_images");db.execute("DROP INDEX ix_profile")
            db.execute("ALTER TABLE msg DROP COLUMN account");db.execute("ALTER TABLE msg DROP COLUMN ident")
        before=self.index.read_bytes()
        session=self.root/"work";session.mkdir();app=ArchiveReader(session)
        app._selection[str(self.index)]=self.index
        self.assertEqual(app.import_file(str(self.index))["messages"],2)
        self.assertEqual(app.messages({"sender":"过去","q":"ABC"},None)["total"],2)
        self.assertEqual(self.index.read_bytes(),before)

    def test_jsonl_nested_and_offline_sql(self):
        jf=self.root/"input.jsonl"
        jf.write_text(json.dumps(dict(message_type="group",group_id=12,message_id=8,self_id=111,
            sender=dict(user_id=22,nickname="名字"),message=[dict(type="text",data=dict(text="hello"))])),"utf8")
        self.build(json_records(jf,NOOP));row=self.rows()[0]
        self.assertEqual((row["text"],row["peer"],row["sender_uin"],row["nickname"]),("hello","12","22","名字"))
        src=self.root/"standalone.db"
        with closing(sqlite3.connect(src)) as db,db:
            db.execute('CREATE TABLE group_msg_table ("40027","40800",sendMemberName)')
            db.execute("INSERT INTO group_msg_table VALUES('123',NULL,'离线群名片')")
        records=list(sql_records(src,"",self.root,NOOP,NOOP))
        self.assertEqual((records[0]["peer"],records[0]["nickname"]),("123","离线群名片"))
        with src.open("r+b"), self.assertRaises(SourceBusy):
            copy_snapshot(src,self.root/"locked.db",0,NOOP,NOOP)


if __name__=="__main__":
    unittest.main()

