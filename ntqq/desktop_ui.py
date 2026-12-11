"""Shared desktop interface and native diagnostic-log save dialog."""
import os
import tempfile
from pathlib import Path

import webview


def render(ui, archive=False):
    template = (ui / "index.html").read_text("utf-8-sig")
    if archive:
        template = template.replace('<html lang="zh-CN">','<html lang="zh-CN" data-reader="archive">')
    vendor = ui / "vendor"
    sprites = []
    for path in sorted(vendor.glob("*.svg")):
        body = path.read_text("utf-8-sig").split(">", 1)[1].rsplit("</svg>", 1)[0]
        sprites.append(f'<symbol id="i-{path.stem}" viewBox="0 0 16 16">{body}</symbol>')
    design = "\n".join((ui / name).read_text("utf-8-sig") for name in ("style.css","log.css","settings.css"))
    script = "\n".join((ui / name).read_text("utf-8-sig") for name in ("log.js","app.js","settings.js"))
    return (template.replace("/*BOOTSTRAP*/",(vendor / "bootstrap.min.css").read_text("utf-8-sig"))
            .replace("/*DESIGN*/",design).replace("<!--SPRITES-->","".join(sprites))
            .replace("/*APP*/",script))


def save_log(window, text):
    if not isinstance(text,str):
        raise ValueError("日志内容无效。")
    selected = window.create_file_dialog(webview.FileDialog.SAVE, save_filename="拾笺运行日志.txt",
                                         file_types=("文本文件 (*.txt)",))
    if not selected:
        return False
    path = Path(selected if isinstance(selected,str) else selected[0])
    if path.suffix.lower() != ".txt":
        raise ValueError("请选择 .txt 文件。")
    fd, tmp = tempfile.mkstemp(prefix=".shijian-log-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig") as stream:
            stream.write(text)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return True

