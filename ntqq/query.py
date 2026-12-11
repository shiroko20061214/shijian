# -*- coding: utf-8 -*-
"""
查询与导出

关键约束（详见 docs/PITFALLS.md）：
  - 查群必须 `WHERE [40027] = ?`（有索引）；用 [40021] 会全表扫描并撞坏页
  - 大库必有坏页 → rowid 游标 + 批次退避
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from typing import Iterator, Optional

from .const import GROUP_COLS, GROUP_ID_COL, MSG_TYPE, PEER_UIN_COL
from .proto import iter_segments, render

_COLS = ",".join(GROUP_COLS)


def _ts2iso(ts) -> str:
    if not ts:
        return ""
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
    except (OSError, ValueError):
        return ""


# ══════════════════════════════════════════════════════════════════
# 行处理
# ══════════════════════════════════════════════════════════════════

def row_to_dict(row: tuple) -> dict:
    """
    (40001, 40003, 40011, 40012, 40013, 40020, 40033, 40050, 40800) → dict
    """
    mid, seq, mt, sub, direction, uid, uin, ts, body = row
    segs = [s for _, s in iter_segments(body)]
    return {
        "msg_id": mid,
        "seq": seq,
        "time": ts,
        "time_iso": _ts2iso(ts),
        "time_missing": not bool(ts),
        "msg_type": mt,
        "sub_type": sub,
        "direction": direction,
        "sender_uid": uid,
        "sender_uin": uin,
        "text": render(body),
        "segments": [
            {k: v for k, v in s.items() if v is not None and k != "seg_id"}
            for s in segs
        ],
    }


# ══════════════════════════════════════════════════════════════════
# 迭代器（容坏页）
# ══════════════════════════════════════════════════════════════════

def iter_group_messages(conn, group_id: int, batch: int = 5000,
                        start_rowid: int = 0, verbose: bool = False) -> Iterator[tuple]:
    """
    按 [40027]（群号，有索引）分页读取群消息。

    rowid 游标单调前进；遇到 DatabaseError 缩小批次重试，最小到 1 行；
    1 行也读不出就跳过该 rowid 继续（单行损坏不中断整体）。
    """
    last = start_rowid
    while True:
        try:
            rows = conn.execute(
                f"SELECT rowid,{_COLS} FROM group_msg_table "
                f"WHERE {GROUP_ID_COL}=? AND rowid>? ORDER BY rowid LIMIT ?",
                (group_id, last, batch),
            ).fetchall()
        except sqlite3.DatabaseError as e:
            if batch > 1:
                if verbose:
                    print(f"[!] 批次 {batch} 出错({e})，缩至 {max(1, batch // 5)}", flush=True)
                batch = max(1, batch // 5)
                continue
            raise RuntimeError(f"无法继续读取群消息，最后成功的 rowid={last}") from e

        if not rows:
            break
        for r in rows:
            last = r[0]
            yield r[1:]
        if len(rows) < batch:
            break


def iter_c2c_messages(conn, peer_uin: Optional[int] = None, batch: int = 2000,
                      start_rowid: int = 0, verbose: bool = False,
                      include_peer: bool = False) -> Iterator[tuple]:
    """
    私聊消息。

    ⚠️ c2c_msg_table 没有 [40027]；会话对象在 [40030]（QQ 号）。
    该列可能无索引 → 全表 rowid 游标，靠批次退避容坏页。
    见 docs/TODO.md #1
    """
    last = start_rowid
    columns = _COLS + ("," + PEER_UIN_COL if include_peer else "")
    while True:
        try:
            if peer_uin is None:
                rows = conn.execute(
                    f"SELECT rowid,{columns} FROM c2c_msg_table "
                    f"WHERE rowid>? ORDER BY rowid LIMIT ?",
                    (last, batch),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"SELECT rowid,{columns} FROM c2c_msg_table "
                    f"WHERE rowid>? AND {PEER_UIN_COL}=? ORDER BY rowid LIMIT ?",
                    (last, peer_uin, batch),
                ).fetchall()
        except sqlite3.DatabaseError as e:
            if batch > 1:
                if verbose:
                    print(f"[!] 批次 {batch} 出错({e})，缩小重试", flush=True)
                batch = max(1, batch // 5)
                continue
            raise RuntimeError(f"无法继续读取私聊，最后成功的 rowid={last}") from e

        if not rows:
            break
        for r in rows:
            last = r[0]
            yield r[1:]
        if len(rows) < batch:
            break


# ══════════════════════════════════════════════════════════════════
# 导出
# ══════════════════════════════════════════════════════════════════

def _ensure_dir(path: str) -> str:
    d = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(d, exist_ok=True)
    return path


def export_group(conn, group_id: int, out_jsonl: str,
                 verbose: bool = True, limit: Optional[int] = None) -> tuple:
    """导出整群为 JSONL，返回 (总条数, 有文本条数)。"""
    _ensure_dir(out_jsonl)
    n = n_text = 0
    t0 = time.time()
    with open(out_jsonl, "w", encoding="utf-8") as f:
        for row in iter_group_messages(conn, group_id, verbose=verbose):
            rec = row_to_dict(row)
            rec.update(kind="group", peer=str(group_id))
            if rec["text"]:
                n_text += 1
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n += 1
            if verbose and n % 20000 == 0:
                print(f"  {n} 条 {time.time() - t0:.0f}s", flush=True)
            if limit and n >= limit:
                break
    if verbose:
        print(f"[+] 导出 {n} 条（含文本 {n_text}）→ {out_jsonl}  {time.time() - t0:.0f}s",
              flush=True)
    return n, n_text


def export_user(conn, group_id: int, uin: int, out_txt: str, out_jsonl: str,
                verbose: bool = True) -> int:
    """导出某人在某群的全部发言（TXT 可读 + JSONL 结构化）。"""
    _ensure_dir(out_txt)
    _ensure_dir(out_jsonl)
    rows = conn.execute(
        f"SELECT {_COLS} FROM group_msg_table "
        f"WHERE {GROUP_ID_COL}=? AND [40033]=? ORDER BY [40050],[40003]",
        (group_id, uin),
    ).fetchall()

    with open(out_txt, "w", encoding="utf-8") as tf, \
            open(out_jsonl, "w", encoding="utf-8") as jf:
        tf.write(f"群 {group_id} · 用户 {uin} · 共 {len(rows)} 条\n")
        tf.write("=" * 70 + "\n\n")
        for row in rows:
            rec = row_to_dict(row)
            rec.update(kind="group", peer=str(group_id))
            label = rec["text"] or MSG_TYPE.get(rec["msg_type"], "[其他]")
            tf.write(f"[{rec['time_iso'] or '(无时间)'}] {label}\n")
            jf.write(json.dumps(rec, ensure_ascii=False) + "\n")
    if verbose:
        print(f"[+] {len(rows)} 条 → {out_txt} / {out_jsonl}", flush=True)
    return len(rows)


def export_c2c(conn, peer_uin: Optional[int], out_jsonl: str,
               verbose: bool = True) -> int:
    """导出私聊。peer_uin=None 时为全部私聊。见 TODO #1。"""
    _ensure_dir(out_jsonl)
    n = 0
    with open(out_jsonl, "w", encoding="utf-8") as f:
        for row in iter_c2c_messages(conn, peer_uin, verbose=verbose, include_peer=True):
            rec = row_to_dict(row[:-1])
            rec.update(kind="private" if row[-1] else "unknown", peer=str(row[-1] or "未标识私聊"))
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n += 1
    if verbose:
        print(f"[+] 私聊 {n} 条 → {out_jsonl}", flush=True)
    return n


# ══════════════════════════════════════════════════════════════════
# 元信息
# ══════════════════════════════════════════════════════════════════

def list_tables(conn, verbose: bool = True) -> list:
    """列出所有表及行数（损坏表行数为 -1）。"""
    out = []
    names = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()]
    for name in names:
        try:
            cnt = conn.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]
        except sqlite3.DatabaseError:
            cnt = -1
        out.append((name, cnt))
        if verbose:
            print(f"  {name:40} {cnt if cnt >= 0 else 'ERR'}", flush=True)
    return out


def list_groups(conn, verbose: bool = True) -> list:
    """列出 group_msg_table 里出现过的群号及条数（走 40027 索引）。"""
    try:
        rows = conn.execute(
            f"SELECT {GROUP_ID_COL}, count(*) FROM group_msg_table "
            f"GROUP BY {GROUP_ID_COL} ORDER BY count(*) DESC").fetchall()
    except sqlite3.DatabaseError:
        rows = []
    if verbose:
        for gid, cnt in rows:
            print(f"  群 {gid}: {cnt} 条", flush=True)
    return rows


def group_time_range(conn, group_id: int):
    """某个群的时间范围（走索引）。"""
    try:
        return conn.execute(
            f"SELECT min([40050]), max([40050]), count(*) FROM group_msg_table "
            f"WHERE {GROUP_ID_COL}=?", (group_id,)).fetchone()
    except sqlite3.DatabaseError:
        return None
