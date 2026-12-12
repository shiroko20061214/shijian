# -*- coding: utf-8 -*-
"""LinuxCore 的回归测试（在任意平台可跑，不碰 QQ）。"""
import tempfile
import unittest
from pathlib import Path

from ntqq import api as apimod
from ntqq.linux_core import LinuxCore

ROW = {
    "conv": "group:1", "kind": "group", "peer": "1", "title": "测试群",
    "time": 1700000000, "sender_uin": "10001", "sender_uid": "u1",
    "nickname": "甲", "type": "text", "type_label": "文本",
    "text": "hello world", "msg_id": "1", "seq": "1",
}


class LinuxCoreTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="shijian-linux-"))
        self.core = LinuxCore(str(self.home))
        rows = [dict(ROW, msg_id=str(i), seq=str(i), time=1700000000 + i)
                for i in range(1, 21)]
        info = self.core._import(iter(rows), "测试群", None, fast=True)
        self.assertEqual(info["messages"], 20)

    def tearDown(self):
        self.core._shutdown()

    def test_messages_limit(self):
        svc = apimod.ApiService()
        svc._desktop = self.core
        svc._opened = {"path": "x", "conv": "group:1", "title": "测试群",
                       "chats": [], "types": [], "messages": 20}
        r = svc.messages(conv="group:1", limit=5, images="none")
        self.assertEqual(len(r["items"]), 5)
        self.assertEqual(r["limit_applied"], 5)

    def test_search_and_export(self):
        svc = apimod.ApiService()
        svc._desktop = self.core
        svc._opened = {"path": "x", "conv": "group:1", "title": "测试群",
                       "chats": [], "types": [], "messages": 20}
        r = svc.messages(conv="group:1", q="hello", limit=5, images="none")
        self.assertTrue(r["items"])
        out = self.home / "x.jsonl"
        res = svc.export("group:1", "jsonl", str(out))
        self.assertEqual(res["count"], 20)
        self.assertTrue(out.is_file())

    def test_job_and_cancel(self):
        with self.core._job("测试"):
            self.core._set_status("已读取 3 / 10 条")
            self.assertEqual(self.core.job()["pct"], 30.0)
        self.core.cancel()
        self.assertTrue(self.core.job()["cancelling"])


if __name__ == "__main__":
    unittest.main()
