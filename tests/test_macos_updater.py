# -*- coding: utf-8 -*-
"""回归测试：macOS 应用内更新的架构唯一匹配、强制校验、版本绑定与替换回滚。"""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ntqq import updater

_SHA_ARM64 = "a" * 64
_SHA_X64 = "b" * 64


class MacOSUpdaterTests(unittest.TestCase):
    def test_default_repo_is_upstream(self):
        self.assertEqual(updater.DEFAULT_REPO, "shiroko20061214/shijian")

    def test_dual_arch_order_independence_and_uniqueness(self):
        arm = {"name": "Shijian-macOS-arm64.dmg", "browser_download_url": "https://example/arm64.dmg", "size": 100}
        x64 = {"name": "Shijian-macOS-x86_64.dmg", "browser_download_url": "https://example/x64.dmg", "size": 100}
        sha = {"name": "SHA256SUMS-macos.txt", "browser_download_url": "https://example/SHA256SUMS-macos.txt"}

        # 无论列表顺序如何，arm64 与 x86_64 各自唯一匹配
        p1 = updater.select_release_assets([x64, arm, sha], arch="arm64")
        p2 = updater.select_release_assets([arm, x64, sha], arch="arm64")
        self.assertEqual(p1["dmg_asset"]["name"], "Shijian-macOS-arm64.dmg")
        self.assertEqual(p2["dmg_asset"]["name"], "Shijian-macOS-arm64.dmg")
        self.assertEqual(p1["error"], "")

        p3 = updater.select_release_assets([arm, x64, sha], arch="x86_64")
        self.assertEqual(p3["dmg_asset"]["name"], "Shijian-macOS-x86_64.dmg")
        self.assertEqual(p3["error"], "")

        # 重复同架构资产必须拒绝
        dup = {"name": "Shijian-v2-arm64.dmg", "browser_download_url": "https://example/dup.dmg"}
        p_dup = updater.select_release_assets([arm, dup, sha], arch="arm64")
        self.assertIsNone(p_dup["dmg_asset"])
        self.assertIn("无法唯一匹配", p_dup["error"])

    def test_missing_sha_manifest_or_missing_entry_disables_install(self):
        arm = {"name": "Shijian-macOS-arm64.dmg", "browser_download_url": "https://example/arm64.dmg", "size": 100}
        sha = {"name": "SHA256SUMS-macos.txt", "browser_download_url": "https://example/SHA256SUMS-macos.txt"}

        # 缺少校验清单
        rel_no_sha = {"tag_name": "v2.0.0", "assets": [arm], "body": "", "html_url": "https://example/r"}
        with mock.patch.object(updater, "_http_get_json", return_value=rel_no_sha), \
             mock.patch.object(updater, "_current_app_bundle", return_value=Path("/Applications/Shijian.app")), \
             mock.patch.object(updater, "current_version", return_value="1.2.0"):
            info = updater.check_update(arch="arm64")
        self.assertFalse(info["can_self_replace"])
        self.assertIn("SHA-256", info["incompatible_reason"])

        # 清单里没有该文件条目
        rel_with_sha = {"tag_name": "v2.0.0", "assets": [arm, sha], "body": "", "html_url": "https://example/r"}
        with mock.patch.object(updater, "_http_get_json", return_value=rel_with_sha), \
             mock.patch.object(updater, "_http_get_text", return_value=f"{_SHA_X64}  Shijian-macOS-x86_64.dmg\n"), \
             mock.patch.object(updater, "_current_app_bundle", return_value=Path("/Applications/Shijian.app")), \
             mock.patch.object(updater, "current_version", return_value="1.2.0"):
            info2 = updater.check_update(arch="arm64")
        self.assertFalse(info2["can_self_replace"])
        self.assertEqual(info2["expected_sha256"], "")
        self.assertIn("未找到", info2["incompatible_reason"])

    def test_apply_update_rejects_release_drift_after_confirmation(self):
        arm = {"name": "Shijian-macOS-arm64.dmg", "browser_download_url": "https://example/arm64.dmg", "size": 100}
        sha = {"name": "SHA256SUMS-macos.txt", "browser_download_url": "https://example/SHA256SUMS-macos.txt"}
        rel = {"tag_name": "v2.1.0", "assets": [arm, sha], "body": "", "html_url": "https://example/r"}

        with mock.patch.object(updater.sys, "platform", "darwin"), \
             mock.patch.object(updater, "_http_get_json", return_value=rel), \
             mock.patch.object(updater, "_http_get_text", return_value=f"{_SHA_ARM64}  Shijian-macOS-arm64.dmg\n"), \
             mock.patch.object(updater, "_current_app_bundle", return_value=Path("/Applications/Shijian.app")), \
             mock.patch.object(updater, "current_version", return_value="1.2.0"):
            with self.assertRaisesRegex(ValueError, "发行记录已变化"):
                updater.apply_update(
                    expected_tag="v2.0.0",
                    expected_dmg_name="Shijian-macOS-arm64.dmg",
                    expected_sha256=_SHA_ARM64,
                )

    def test_transactional_replace_wait_copy_interrupt_and_launch_failure_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "Shijian.app"
            new_app = root / "new" / "Shijian.app"
            (app / "Contents").mkdir(parents=True)
            (app / "Contents" / "ver.txt").write_text("old-1.2.0", "utf-8")
            (new_app / "Contents").mkdir(parents=True)
            (new_app / "Contents" / "ver.txt").write_text("new-2.0.0", "utf-8")

            # 1) 旧进程未退出超时 -> 必须中止，不动原应用
            r_wait = updater.transactional_replace(
                app, new_app, old_pid=99999,
                wait_timeout=0.05, poll_interval=0.01,
                pid_alive_fn=lambda _p: True,
            )
            self.assertFalse(r_wait["ok"])
            self.assertEqual(r_wait["stage"], "wait_exit")
            self.assertEqual((app / "Contents" / "ver.txt").read_text("utf-8"), "old-1.2.0")

            # 2) 复制中断 -> 自动回滚到旧版
            def _broken_copy(_src: Path, dst: Path) -> None:
                (dst / "Contents").mkdir(parents=True, exist_ok=True)
                (dst / "Contents" / "ver.txt").write_text("partial", "utf-8")
                raise OSError("disk full")

            r_copy = updater.transactional_replace(
                app, new_app, old_pid=99999,
                pid_alive_fn=lambda _p: False,
                copy_fn=_broken_copy,
            )
            self.assertFalse(r_copy["ok"])
            self.assertTrue(r_copy["rolled_back"])
            self.assertEqual(r_copy["stage"], "copy")
            self.assertEqual((app / "Contents" / "ver.txt").read_text("utf-8"), "old-1.2.0")

            # 3) 启动失败 -> 移除新版并回滚到旧版
            r_launch = updater.transactional_replace(
                app, new_app, old_pid=99999,
                pid_alive_fn=lambda _p: False,
                copy_fn=lambda s, d: shutil.copytree(s, d),
                launch_fn=lambda _t: False,
            )
            self.assertFalse(r_launch["ok"])
            self.assertTrue(r_launch["rolled_back"])
            self.assertEqual(r_launch["stage"], "launch")
            self.assertEqual((app / "Contents" / "ver.txt").read_text("utf-8"), "old-1.2.0")

            # 4) 复制与启动均成功 -> 替换成功并清理备份
            r_ok = updater.transactional_replace(
                app, new_app, old_pid=99999,
                pid_alive_fn=lambda _p: False,
                copy_fn=lambda s, d: shutil.copytree(s, d),
                launch_fn=lambda _t: True,
            )
            self.assertTrue(r_ok["ok"])
            self.assertFalse(r_ok["rolled_back"])
            self.assertEqual((app / "Contents" / "ver.txt").read_text("utf-8"), "new-2.0.0")
            self.assertFalse((root / ".Shijian.app.rollback.bak").exists())


if __name__ == "__main__":
    unittest.main()
