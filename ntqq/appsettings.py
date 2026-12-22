# -*- coding: utf-8 -*-
r"""
appsettings —— 统一的设置真值（界面 / HTTP API / MCP 共用同一份）

为什么要单独一层
----------------
原来只有图片设置落在磁盘上，其他开关都是前端的临时变量。
结果是：界面里改了，API 看不到；API 改了，界面不知道。

这里把所有设置收敛成四大组，读和写都走同一组函数：

    pictures   聊天图片      （复用 pictures.prefs，文件 picture_prefs.json）
    api        本地 HTTP API （端口、是否随程序启动）
    view       阅读器外观    （在线头像、头像尺寸）
    app        杂项          （是否提示过提权）

文件：%LOCALAPPDATA%\Shijian\settings.json
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from . import pictures

DEFAULTS = {
    "api": {"enabled": False, "port": 8737},
    "view": {"online_avatars": True, "avatar_size": 100},
    "app": {
        "elevate_hint": True,
        "auto_load_wechat": True,
        "auto_load_qq": True,
    },
    "mcp": {
        "allow_auto_wechat": True,
        "allow_auto_qq": True,
    },
}


def app_dir() -> Path:
    from .appdirs import app_dir as _app_dir
    return _app_dir()


def path() -> Path:
    return app_dir() / "settings.json"


def _load() -> dict:
    try:
        raw = json.loads(path().read_text("utf-8"))
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    out = {}
    for group, defaults in DEFAULTS.items():
        merged = dict(defaults)
        got = raw.get(group)
        if isinstance(got, dict):
            merged.update({k: v for k, v in got.items() if v is not None})
        out[group] = merged
    # legacy: 早期版本把 api 相关写在 api.json 里，这里只做读取兜底，
    # 不回写，避免和 api.token_path() 抢同一份文件。
    try:
        legacy = json.loads((app_dir() / "api.json").read_text("utf-8"))
        if isinstance(legacy, dict) and legacy.get("port"):
            out["api"]["port"] = int(legacy["port"])
            if legacy.get("enabled"):
                out["api"]["enabled"] = True
    except (OSError, ValueError):
        pass
    return out


def _save(data: dict) -> dict:
    app_dir().mkdir(parents=True, exist_ok=True)
    tmp = path().with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    os.replace(tmp, path())
    return data


def settings_all() -> dict:
    """四组设置一起返回。API/MCP 一次就能拿全。"""
    data = _load()
    data["pictures"] = pictures.load_prefs()
    data["paths"] = {
        "settings": str(path()),
        "pictures": str(pictures.prefs_path()),
        "app": str(app_dir()),
    }
    return data


def save(patch: dict, strict: bool = True) -> dict:
    """
    写设置。patch 形如 {"view": {"online_avatars": false}}。

    strict=True 时未知键直接报错（避免 API 调用方以为改成功了）。
    """
    if not isinstance(patch, dict):
        raise ValueError("设置内容应为对象。")
    unknown = [k for k in patch if k not in DEFAULTS and k != "pictures"]
    if unknown and strict:
        raise ValueError("未知设置组：" + "、".join(unknown))

    if "pictures" in patch:
        pictures.save_prefs(patch["pictures"] or {})

    data = _load()
    changed = False
    for group in DEFAULTS:
        got = patch.get(group)
        if not isinstance(got, dict):
            continue
        known = DEFAULTS[group]
        for key, value in got.items():
            if key not in known and strict:
                raise ValueError(f"未知设置项：{group}.{key}")
            if key in known:
                data[group][key] = value
                changed = True
    if changed:
        _save(data)
    return settings_all()


def get(group: str, default=None):
    return _load().get(group, default)
