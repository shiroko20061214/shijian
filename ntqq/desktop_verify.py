"""Deterministic packaged smoke test. All inputs are synthetic, in an isolated directory."""
import json
import tempfile
from pathlib import Path
from contextlib import closing
from sqlcipher3 import dbapi2 as sc

from .cipher import _apply_pragmas
from .desktop_source import json_records, sql_records
from . import desktop_store as store


def varint(n):
    out = bytearray()
    while n >= 128:
        out.append((n & 127) | 128)
        n >>= 7
    return bytes(out) + bytes([n])


def bytes_field(k, data):
    return varint(k * 8 + 2) + varint(len(data)) + data


def run_checks():
    noop = lambda *args: None
    with tempfile.TemporaryDirectory(prefix="shijian-verify-") as folder:
        root = Path(folder)
        head = bytearray(1024)
        head[32:40] = b"QQ_NT DB"
        key = "test'only-123456"
        with closing(sc.connect(str(root/"encrypted.db"))) as db:
            _apply_pragmas(db,key)
            text = '桥边的 <script> & "茶" 100%_'
            packet = bytes_field(40800, varint(45002*8) + varint(1) + bytes_field(45101,text.encode()))
            for table,peer in (("group_msg_table","40027"),("c2c_msg_table","40030")):
                db.execute("CREATE TABLE "+table+"(["+peer+"], [40001], [40003], [40011], [40033], [40050], [40058], [40800])")
                db.execute("INSERT INTO "+table+" VALUES (?,?,?,?,?,?,?,?)",
                           (12345,9223372036854775800,5,1,54321,0,1731046200,packet))
            db.commit()
        incoming = root/"消息 库.db"
        incoming.write_bytes(head + (root/"encrypted.db").read_bytes())
        idx = root/"index"
        records = sql_records(incoming,key,root,noop,noop)
        info = store.build_index(idx,records,noop,noop)
        assert info == {"messages":2,"chats":2}
        both = store.page(idx, {"q":'边的 <SCRIPT>',"sender":"54321"})
        assert both["total"]==2 and all(x["msg_id"]=="9223372036854775800" for x in both["items"])
        assert store.page(idx,{"q":"100%_","conv":"private:12345"})["total"]==1
        assert store.page(idx,{"q":'茶'})["total"]==2 and store.page(idx,{"q":"%x"})["total"]==0
        for fmt in ("jsonl","txt","csv","html"):
            assert store.export_file(idx,root/("out."+fmt),fmt,{"order":"asc"},noop,noop)==2
        assert "&lt;script&gt;" in (root/"out.html").read_text("utf-8")
        imported=list(json_records(root/"out.jsonl",noop))
        assert {r["kind"] for r in imported}=={"group","private"}
        assert all(r["extra"]["time_source"]=="client" and r["role_at_send"]=="" for r in imported)
        try:
            list(sql_records(incoming,"wrong",root,noop,noop))
        except ValueError:
            pass
        else:
            raise AssertionError("Incorrect key accepted")
        for size, filters in ((2,{}), (1,{"conv":"private:12345"})):
            dest = root / f"archive-{size}.sjdb"
            assert store.export_index(idx,dest,filters,noop,noop) == size
            assert store.describe_index(dest)["messages"] == size
            assert store.page(dest,{"q":"边的 <SCRIPT>"})["total"] == size
        assert not list(root.glob("snapshot-*"))

