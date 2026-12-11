# -*- coding: utf-8 -*-
"""
oidb —— OIDB 协议注册表

105 个协议类（76 个 command 编号）。
每个协议是「数字 command + subCommand」，不需要字符串 cmd 表。

提取方式
--------
每个协议编译成：

    var FetchGroupDetail;
    (function(_FetchGroupDetail) {
        _FetchGroupDetail.command = 2189;
        _FetchGroupDetail.subCommand = 0;
        _FetchGroupDetail.serialize = (_ctx, p) => ({...});
        _FetchGroupDetail.deserialize = (_ctx, b) => ({...});
    })(FetchGroupDetail || (FetchGroupDetail = {}));

命令号是 QQ 的 OIDB 服务号。完整清单见 docs/oidb_commands.json。

常用命令
--------
    3294/2    RequestDbKey          取数据库密钥
    4069/2    FetchGroupList        群列表
    4071/3    FetchGroupMemberListPage  群成员（分页）
    2189/0    FetchGroupDetail      群详情（名称/人数/创建时间）
    4065/2    FetchUserProfile      用户资料（昵称/头像/签名）
    2202/15   SetGroupName          改群名
    2208/1    KickMember            踢人
    4691/1    MuteMember            禁言
    2300/3    SetMemberCard         改群名片
    4246/1    SetAdmin              设/撤管理员
    4247/1    LeaveGroup            退群
    2202/0    MuteAll               全员禁言
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

_DOC = Path(__file__).resolve().parent.parent / "docs" / "oidb_commands.json"

# 内置一份精简表（文件缺失时兜底）
_FALLBACK = [
    {"name": "RequestDbKey", "command": 3294, "sub": 2},
    {"name": "FetchGroupList", "command": 4069, "sub": 2},
    {"name": "FetchGroupMemberListPage", "command": 4071, "sub": 3},
    {"name": "FetchGroupDetail", "command": 2189, "sub": 0},
    {"name": "FetchUserProfile", "command": 4065, "sub": 2},
    {"name": "FetchUserProfileByUid", "command": 4065, "sub": 2},
    {"name": "FetchFriendListPage", "command": 4052, "sub": 1},
    {"name": "SetGroupName", "command": 2202, "sub": 15},
    {"name": "SetMemberCard", "command": 2300, "sub": 3},
    {"name": "SetSpecialTitle", "command": 2300, "sub": 2},
    {"name": "KickMember", "command": 2208, "sub": 1},
    {"name": "KickMembers", "command": 2208, "sub": 1},
    {"name": "MuteMember", "command": 4691, "sub": 1},
    {"name": "MuteAll", "command": 2202, "sub": 0},
    {"name": "SetAdmin", "command": 4246, "sub": 1},
    {"name": "LeaveGroup", "command": 4247, "sub": 1},
    {"name": "SendPoke", "command": 3795, "sub": 1},
    {"name": "SendLike", "command": 2021, "sub": 104},
    {"name": "SetSelfLongNick", "command": 4394, "sub": 2},
    {"name": "SetProfile", "command": 4394, "sub": 2},
]


def _load() -> list[dict]:
    try:
        if _DOC.is_file():
            data = json.loads(_DOC.read_text("utf-8"))
            if isinstance(data, list) and data:
                return data
    except (OSError, ValueError):
        pass
    return _FALLBACK


COMMANDS: list[dict] = _load()

# 索引：名字 → 命令
BY_NAME: dict[str, dict] = {c["name"]: c for c in COMMANDS}

# 索引：(command, sub) → 名字列表
BY_CODE: dict[tuple[int, Optional[int]], list[str]] = {}
for _c in COMMANDS:
    BY_CODE.setdefault((_c["command"], _c["sub"]), []).append(_c["name"])


def get(name: str) -> Optional[dict]:
    """按协议类名查命令号。"""
    return BY_NAME.get(name)


def code(name: str) -> Optional[tuple[int, Optional[int]]]:
    """返回 (command, sub)。"""
    c = BY_NAME.get(name)
    return (c["command"], c["sub"]) if c else None


def names_for(command: int, sub: Optional[int] = None) -> list[str]:
    return BY_CODE.get((command, sub), [])


def search(keyword: str) -> list[dict]:
    """按关键字模糊查协议。"""
    k = keyword.casefold()
    return [c for c in COMMANDS if k in c["name"].casefold()]


def dump(kind: str = "text") -> str:
    if kind == "json":
        return json.dumps(COMMANDS, ensure_ascii=False, indent=2)
    lines = [f"{'command':>8}  {'sub':>5}  name", "-" * 62]
    for c in sorted(COMMANDS, key=lambda x: (x["command"],
                                             x["sub"] if x["sub"] is not None else -1)):
        sub = "-" if c["sub"] is None else str(c["sub"])
        lines.append(f"{c['command']:>8}  {sub:>5}  {c['name']}")
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        pass

    if len(sys.argv) > 1:
        kw = sys.argv[1]
        hits = search(kw)
        if hits:
            for h in hits:
                sub = "-" if h["sub"] is None else h["sub"]
                print(f"  {h['command']:>8}  {sub:>5}  {h['name']}")
        else:
            print(f"没找到包含 {kw!r} 的协议")
    else:
        print(f"共 {len(COMMANDS)} 个协议类")
        print(dump())
