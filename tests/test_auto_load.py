# -*- coding: utf-8 -*-
"""回归测试：微信/QQ 自动恢复索引、持久化缓存与 MCP 读取权限控制。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ntqq import appsettings, desktop_store
from ntqq.desktop_app import Desktop
from ntqq.mcp_server import McpServer
from ntqq.wechat4_core import WeChat4Core


def _seed_index(index_path: Path, conv: str = "private:wxid_peer", title: str = "小明") -> None:
    rows = [
        {
            "conv": conv,
            "kind": "private",
            "peer": conv.split(":", 1)[1],
            "title": title,
            "time": 1700000000,
            "sender_uin": "wxid_peer",
            "sender_uid": "wxid_peer",
            "nickname": title,
            "role_at_send": "",
            "type_label": "文本",
            "text": "你好，自动恢复测试",
            "msg_id": "m1",
            "seq": "1",
            "extra": {},
        }
    ]
    desktop_store.build_index(index_path, rows, lambda _s: None, lambda: None, fast=False)


class AutoLoadTests(unittest.TestCase):
    def test_wechat_resume_and_account_mismatch_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            acc_a = root / "acc_a" / "db_storage"
            acc_b = root / "acc_b" / "db_storage"
            acc_a.mkdir(parents=True)
            acc_b.mkdir(parents=True)

            core = WeChat4Core(workdir=root / "wx_cache")
            _seed_index(core._index)
            core._save_meta(str(acc_a.resolve()), "acc_a", "微信 acc_a")

            # 1) 不传 db_dir：秒开恢复并还原 _opened_db_dir
            r = core.resume(sync=False)
            self.assertTrue(r["resumed"])
            self.assertEqual(r["account"], "acc_a")
            self.assertEqual(r["messages"], 1)
            self.assertEqual(core._opened_db_dir, str(acc_a.resolve()))

            # 2) 传入其他账号 db_dir：必须拒绝，防止串号
            r_bad = core.resume(db_dir=str(acc_b), sync=False)
            self.assertFalse(r_bad["resumed"])
            self.assertEqual(r_bad["reason"], "account_mismatch")

            # 3) open_smart(mode="auto") 命中缓存时不触发全量 open()
            with mock.patch.object(core, "open", side_effect=AssertionError("should not full open")), \
                 mock.patch.object(core, "sync_incremental", return_value={"updated": False, "added": 0}):
                r_smart = core.open_smart(str(acc_a), mode="auto")
            self.assertTrue(r_smart["resumed"])
            self.assertEqual(r_smart["mode"], "incremental")

    def test_qq_persistent_index_resumes_across_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            qq_persist = root / "qq_persist"

            # 模拟第一次运行：写入索引 + meta
            d1 = Desktop(root / "run1", qq_persist_dir=qq_persist)
            _seed_index(d1._index, conv="group:123456", title="测试群")
            d1._save_qq_meta("QQ 测试账号", "/fake/nt_msg.db")

            # 模拟重启后的第二次运行（全新的临时目录，但共享 qq_persist）
            d2 = Desktop(root / "run2", qq_persist_dir=qq_persist)
            res = d2.qq_resume()
            self.assertTrue(res["resumed"])
            self.assertEqual(res["messages"], 1)
            self.assertEqual(res["source"], "QQ 测试账号")
            self.assertEqual(res["source_path"], "/fake/nt_msg.db")

    def test_mcp_auto_read_permission_toggles(self):
        class _FakeSvc:
            def __init__(self):
                self.wx_resumed = 0
                self.qq_resumed = 0
                self._opened = {}

            def wx_resume(self, db_dir="", sync=True):
                self.wx_resumed += 1
                return {"resumed": True, "sync": {"updated": False, "added": 0}}

            def qq_resume(self):
                self.qq_resumed += 1
                return {"resumed": False}

        srv = McpServer()
        fake = _FakeSvc()
        srv._svc = fake

        # 关闭自动读取权限时，绝不触发自动恢复
        with mock.patch.object(appsettings, "get", return_value={
            "allow_auto_wechat": False,
            "allow_auto_qq": False,
        }):
            srv._try_wx_sync()
            srv._ensure_qq_ready()
        self.assertEqual(fake.wx_resumed, 0)
        self.assertEqual(fake.qq_resumed, 0)

        # 开启自动读取权限时，自动触发恢复
        with mock.patch.object(appsettings, "get", return_value={
            "allow_auto_wechat": True,
            "allow_auto_qq": True,
        }):
            srv._try_wx_sync()
            srv._ensure_qq_ready()
        self.assertEqual(fake.wx_resumed, 1)
        self.assertEqual(fake.qq_resumed, 1)


if __name__ == "__main__":
    unittest.main()
