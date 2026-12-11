import hashlib
import io
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ntqq import runtime_setup as setup


class RuntimeSetupTest(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        data=io.BytesIO()
        with zipfile.ZipFile(data,'w') as z:
            z.writestr('dist/node.exe',b'synthetic test fixture')
            z.writestr('metadata/info.txt',b'outside runtime payload')
        self.data=data.getvalue()
        self.package=setup.Package("Node.js","1.2.3","https://example.invalid/bundle",
            hashlib.sha256(self.data).hexdigest(),len(self.data),"dist/","node.exe")
        catalog=patch.dict(setup.PACKAGES,{"node":self.package},clear=True)
        catalog.start()
        self.addCleanup(catalog.stop)

    def manager(self,fetch):
        return setup.RuntimeManager(self.root,fetch)

    def test_verified_install_publishes_once(self):
        calls=[]
        def fetch(url,timeout):
            calls.append(url);return io.BytesIO(self.data)
        manager=self.manager(fetch)
        with patch.object(setup.subprocess,"run",return_value=SimpleNamespace(stdout="v1.2.3",returncode=0)):
            manager.start("node");manager._thread.join(5)
            self.assertTrue(manager.start("node")["node"]["ready"])
        self.assertEqual(calls,[self.package.url])
        self.assertFalse((manager._folder("node")/"metadata").exists())

    def test_publish_retries_transient_windows_file_lock(self):
        manager=self.manager(lambda *a,**kw:io.BytesIO(self.data))
        attempts=[]
        rename=Path.rename
        def publish(src,dest):
            attempts.append(dest)
            if len(attempts)==1:
                locked=PermissionError("busy")
                locked.winerror=5
                raise locked
            return rename(src,dest)
        with patch.object(Path,"rename",publish), patch.object(setup.time,"sleep"), patch.object(
                setup.subprocess,"run",return_value=SimpleNamespace(stdout="v1.2.3",returncode=0)):
            manager.start("node");manager._thread.join(5)
        self.assertEqual(len(attempts),2)
        self.assertTrue(manager.status()["node"]["ready"])

    def test_digest_failure_exposes_retry_without_partial_install(self):
        manager=self.manager(lambda *a,**kw:io.BytesIO(self.data[::-1]))
        manager.start("node");manager._thread.join(5)
        row=manager.status()["node"]
        self.assertFalse(row["ready"])
        self.assertFalse(row["busy"])
        self.assertIn("校验失败",row["error"])
        self.assertFalse(manager._folder("node").exists())

    def test_cancel_and_duplicate_click(self):
        entered,release=threading.Event(),threading.Event()
        def fetch(*a,**kw):
            entered.set();release.wait(4);return io.BytesIO(self.data)
        manager=self.manager(fetch)
        manager.start("node")
        self.assertTrue(entered.wait(2))
        with self.assertRaises(ValueError):manager.start("node")
        manager.cancel();release.set();manager._thread.join(5)
        self.assertEqual(manager.status()["node"]["phase"],"已取消")
        self.assertFalse(manager._folder("node").exists())

