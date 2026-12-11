import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import Mock

from ntqq import desktop_ui
from ntqq.archive_app import ArchiveReader, UI


class PageStructure(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.reader = None

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if "id" in attrs:
            self.ids.append(attrs["id"])
        if tag == "html":
            self.reader = attrs.get("data-reader")


class DesktopUITest(unittest.TestCase):
    def test_both_editions_have_distinct_ids_and_no_demo(self):
        for archive in (False, True):
            with self.subTest(archive=archive):
                page = PageStructure()
                html = desktop_ui.render(UI, archive=archive)
                self.assertTrue(html.startswith("<!doctype html>"))
                self.assertNotIn("\ufeff",html)
                page.feed(html)
                self.assertEqual(page.reader, "archive" if archive else None)
                self.assertEqual(len(page.ids),len(set(page.ids)))
                for required in ("logToggle","logContent","readerEmpty","resume","displayTools"):
                    self.assertIn(required,page.ids)
                self.assertNotIn("demo",page.ids)
        self.assertFalse(hasattr(ArchiveReader,"sample"))

    def test_native_log_save_can_be_cancelled(self):
        window = Mock()
        window.create_file_dialog.return_value = None
        self.assertFalse(desktop_ui.save_log(window,"日志"))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"日志.txt"
            window.create_file_dialog.return_value = (str(path),)
            self.assertTrue(desktop_ui.save_log(window,"第一行\n第二行"))
            self.assertEqual(path.read_text("utf-8-sig"),"第一行\n第二行")
            window.create_file_dialog.return_value = str(path.with_suffix(".sjdb"))
            with self.assertRaises(ValueError):
                desktop_ui.save_log(window,"其他内容")
            self.assertEqual(list(path.parent.iterdir()),[path])

