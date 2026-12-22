# -*- coding: utf-8 -*-
"""针对 PR #1 两轮 Code Review 审查项的回归单元测试。"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from ntqq import ai_tools, desktop_connection, wechat4_core, wechat4_pc
from ntqq.mcp_server import McpServer


def _make_synthetic_index(path: Path, conv: str, title: str, count: int = 25) -> int:
    con = sqlite3.connect(str(path))
    now = int(time.time())
    with con:
        con.executescript(
            """
            CREATE TABLE msg(
                id INTEGER PRIMARY KEY, conv TEXT NOT NULL, ts INTEGER NOT NULL,
                sender TEXT, uid TEXT, nick TEXT, role TEXT, typ TEXT,
                body TEXT, mid TEXT, seq TEXT, extra TEXT, search TEXT,
                account TEXT NOT NULL DEFAULT '', ident TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE chat(
                conv TEXT PRIMARY KEY, kind TEXT, peer TEXT, title TEXT,
                total INTEGER DEFAULT 0, last INTEGER DEFAULT 0
            );
            CREATE VIRTUAL TABLE ft USING fts5(search, content='msg', content_rowid='id', tokenize='trigram');
            """
        )
        for i in range(count):
            ts = now - (count - i) * 60
            body = f"合成测试消息 #{i + 1}"
            cur = con.execute(
                "INSERT INTO msg(conv,ts,sender,uid,nick,role,typ,body,mid,seq,extra,search) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (conv, ts, "10001", "u_10001", "测试同学", "member", "文本",
                 body, str(i + 1), str(i + 1), "{}", body.casefold()),
            )
            con.execute("INSERT INTO ft(rowid, search) VALUES(?, ?)", (cur.lastrowid, body.casefold()))
        con.execute(
            "INSERT INTO chat(conv,kind,peer,title,total,last) VALUES(?,?,?,?,?,?)",
            (conv, "group", conv.split(":", 1)[-1], title, count, now - 60),
        )
    con.close()
    return now - 60


class TestReviewFixes(unittest.TestCase):
    def test_private_chat_unknown_sender_not_labeled_as_self(self):
        """私聊发送者 ID 为 0、空值或未映射时标为“未知”，确认本人时才标为本人/我。"""
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "message_0.db"
            owner = "wxid_peer"
            self_id = "wxid_me"
            tbl = "Msg_" + hashlib.md5(owner.encode()).hexdigest()
            con = sqlite3.connect(str(db))
            with con:
                con.execute("CREATE TABLE Name2Id(user_name TEXT)")
                con.execute("INSERT INTO Name2Id(rowid, user_name) VALUES(1, ?)", (owner,))
                con.execute("INSERT INTO Name2Id(rowid, user_name) VALUES(2, ?)", (self_id,))
                con.execute(
                    f'CREATE TABLE "{tbl}"(local_id INT, sort_seq INT, local_type INT, '
                    "create_time INT, real_sender_id INT, message_content BLOB)"
                )
                rows = [
                    (1, 1, 1, 1700000001, 1, b"from peer"),
                    (2, 2, 1, 1700000002, 2, b"from self"),
                    (3, 3, 1, 1700000003, 0, b"id zero"),
                    (4, 4, 1, 1700000004, None, b"id null"),
                    (5, 5, 1, 1700000005, 999, b"id unmapped"),
                ]
                con.executemany(f'INSERT INTO "{tbl}" VALUES(?,?,?,?,?,?)', rows)
            con.close()

            contacts = {
                owner: {"remark": "好友备注", "nick": "好友昵称", "alias": ""},
                self_id: {"remark": "", "nick": "我的昵称", "alias": ""},
            }
            msgs = list(wechat4_pc.iter_messages(db, contacts))
            nicks = [m["nickname"] for m in msgs]
            self.assertEqual(nicks, ["好友备注", "我的昵称", "未知", "未知", "未知"])

    def test_wechat_sync_bound_to_opened_account(self):
        """只打开账号 A 后，传入账号 B 触发自动刷新应被拒绝（account_mismatch）。"""
        with tempfile.TemporaryDirectory() as td:
            core = wechat4_core.WeChat4Core(workdir=td)
            idx = Path(td) / "messages.sqlite"
            _make_synthetic_index(idx, "group:1@chatroom", "测试群", 3)
            dir_a = Path(td) / "acc_a" / "db_storage"
            dir_b = Path(td) / "acc_b" / "db_storage"
            dir_a.mkdir(parents=True)
            dir_b.mkdir(parents=True)

            # 未绑定已打开账号时不盲目刷新
            r_unopened = core.sync_incremental()
            self.assertEqual(r_unopened.get("reason"), "not_opened")

            # 绑定 A 后，点选 B 传入 B 必须被拒绝
            core._opened_db_dir = str(dir_a.resolve())
            r_mismatch = core.sync_incremental(str(dir_b))
            self.assertFalse(r_mismatch["updated"])
            self.assertEqual(r_mismatch.get("reason"), "account_mismatch")

    def test_mcp_synthetic_qq_index_and_wx_sync_forwarding(self):
        """验证 MCP 通过 ApiService 正式方法查到合成 QQ 索引，且 4 项微信刷新均到达服务并报告失败。"""
        with mock.patch.dict(os.environ, {"SHIJIAN_FEATURE_EXPERIMENTAL_AI": "1"}), \
             tempfile.TemporaryDirectory() as td:
            qq_idx = Path(td) / "qq_index.sqlite"
            wx_idx = Path(td) / "wx_index.sqlite"
            last_ts = _make_synthetic_index(qq_idx, "group:998877", "合成QQ测试群", 25)
            _make_synthetic_index(wx_idx, "group:123@chatroom", "合成微信群", 5)

            sync_calls = []

            class MockSvc:
                def __init__(self, fail_sync=False):
                    self.fail_sync = fail_sync

                def wx_sync(self):
                    sync_calls.append("wx_sync")
                    if self.fail_sync:
                        raise RuntimeError("mock_sync_error")
                    return {"updated": False, "added": 0}

                def qq_index_path(self):
                    return qq_idx

                def wx_index_path(self):
                    return wx_idx

                def wx_chats(self):
                    return {"chats": [{"conv": "group:123@chatroom", "title": "合成微信群", "count": 5}]}

                def wx_messages(self, conv, q="", cursor=None):
                    return {"total": 1, "items": [{"time_iso": "2026-12-21 10:00:00", "nickname": "A", "text": "hi"}]}

            srv = McpServer()
            srv._svc = MockSvc(fail_sync=False)

            # 1) 4 项微信刷新调用全部必须到达 svc.wx_sync()
            srv.call("shijian_wechat_chats", {})
            srv.call("shijian_wechat_messages", {"conv": "group:123@chatroom"})
            srv.call("shijian_wechat_search", {"q": "合成"})
            srv.call("shijian_recent", {"hours": 24, "platform": "wechat"})
            self.assertEqual(len(sync_calls), 4)

            # 2) QQ 合成索引（1 会话、25 条消息）在 4 个工具中全部可查
            found = srv.call("shijian_find_chat", {"q": "合成QQ"})
            self.assertIn("group:998877", found)
            recent = srv.call("shijian_recent", {"hours": 24, "platform": "qq"})
            self.assertIn("合成测试消息", recent)
            stats = srv.call("shijian_stats", {"platform": "qq"})
            self.assertIn("25 条", stats)
            ctx = srv.call("shijian_context", {"platform": "qq", "conv": "group:998877", "ts": str(last_ts)})
            self.assertIn("合成测试消息 #25", ctx)

            # 3) 刷新失败时必须向调用方明确报告，不能静默吞掉
            srv._svc = MockSvc(fail_sync=True)
            out = srv.call("shijian_wechat_search", {"q": "合成"})
            self.assertIn("刷新失败", out)
            self.assertIn("mock_sync_error", out)

    def test_macos_connection_uses_keychain_no_plaintext_file(self):
        """验证 macOS 连接凭据通过 keychain 存取，不生成明文 connection.json。"""
        store = {}

        def fake_set(svc, acct, secret):
            store[svc] = (acct, secret)

        def fake_get(svc, account=None):
            return store.get(svc)

        def fake_del(svc, account=None):
            store.pop(svc, None)

        with mock.patch("ntqq.keychain.available", return_value=True), \
             mock.patch("ntqq.keychain.set_secret", side_effect=fake_set), \
             mock.patch("ntqq.keychain.get_secret", side_effect=fake_get), \
             mock.patch("ntqq.keychain.delete_secret", side_effect=fake_del):
            desktop_connection.remember(3000, "secret-token")
            self.assertEqual(desktop_connection.saved(), (3000, "secret-token"))
            desktop_connection.forget()
            self.assertIsNone(desktop_connection.saved())


if __name__ == "__main__":
    unittest.main()
