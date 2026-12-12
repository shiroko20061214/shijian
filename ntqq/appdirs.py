# -*- coding: utf-8 -*-
"""appdirs —— 跨平台用户数据目录。"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path


def app_dir(name: str = "Shijian") -> Path:
    """
    Windows: %LOCALAPPDATA%\\Shijian
    Linux/macOS: ${XDG_CONFIG_HOME:-~/.config}/shijian
    """
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
        return Path(base) / name
    base = os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")
    return Path(base) / name.lower()
