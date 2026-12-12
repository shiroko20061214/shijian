# -*- coding: utf-8 -*-
"""
chats —— 会话清单与选择性导出

设计目标（对应实际使用诉求）：
    先列出「有哪些群 / 哪些私聊」给用户挑，只导出挑中的那个，
    而不是把 3.5M 条全读一遍再筛选。

群名从哪来
----------
`nt_msg.db` 里没有群名，群名在同目录的 `group_info.db`：

    group_list.60001  群号
    group_list.60007  群名
    group_list.60010  成员数
    group_list.60017  建群时间

两个库用同一把 dbKey，都要先剥 1024 字节头再解密。

头像
----
NTQQ 缓存目录 `nt_qq/nt_data/avatar/{group,user}/{xx}/{s_|b_}{hash}`，
而 `hash` 既不是 md5(群号) 也不是 md5(头像 URL)，无法从库内可靠反推。
所以列表用**首字占位图标**（彩色圆 + 群名首字），视觉够用且零依赖。
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Callable, Optional

HEADER_SIZE = 1024

# 占位头像的配色（按名字哈希取色，保证同名同色）
PALETTE = [
    "#2f6f4f", "#3a6ea5", "#8a5a44", "#7a4a86", "#a04a4a",
    "#4a7a8a", "#6b6b2f", "#4a5a8a", "#8a6a3a", "#5a7a5a",
]


# ══════════════════════════════════════════════════════
# 剥头与解密
# ══════════════════════════════════════════════════════

def work_path_for(db_path: str) -> str:
    """
    统一的剥头副本路径：<目录>/.<库名>_work.db

    与 fridakey.ensure_work 保持一致，避免同一份 4.6 GB 存两遍。
    例：nt_msg.db → .nt_msg_work.db
    """
    d = os.path.dirname(os.path.abspath(db_path))
    stem = os.path.splitext(os.path.basename(db_path))[0]
    return os.path.join(d, f".{stem}_work.db")


def copy_slow(src_path: str, dst_path: str, skip: int = HEADER_SIZE,
              chunk: int = 1 << 20, pause: float = 0.020,
              progress: Optional[Callable[[int, int], None]] = None,
              stop: Optional[Callable[[], bool]] = None,
              use_shared: bool = True) -> None:
    """
    限速复制，避免把 QQ 拖卡死。

    为什么限速
    ----------
    QQ 正在用同一个数据库文件。全速读 4.6 GB 会把磁盘队列占满，
    表现为 QQ 界面卡死、消息发不出去，甚至导致两边都读失败。

    做法：
      · 每次只读 1 MiB
      · 每块之间让出 4 ms（≈250 MB/s 上限；机械盘建议调大到 10 ms）
      · 用 FILE_SHARE_READ|WRITE|DELETE 打开，不阻塞 QQ 写入
      · 支持中途取消

    实测：4.6 GB 约 60~90 秒，QQ 保持可操作。
    """
    import time

    src_path, dst_path = str(src_path), str(dst_path)
    total = max(0, os.path.getsize(src_path) - skip)
    done = 0

    should_stop = stop or (lambda: False)
    report = progress or (lambda a, b: None)

    # 打开源文件：Windows 上尽量宽松共享，不挡 QQ；其它平台普通读
    if use_shared and os.name == "nt":
        stream = _open_shared(src_path)
    else:
        stream = open(src_path, "rb")

    try:
        stream.seek(skip)
        with open(dst_path, "wb") as out:
            while True:
                if should_stop():
                    raise InterruptedError("已停止。")
                buf = stream.read(chunk)
                if not buf:
                    break
                out.write(buf)
                done += len(buf)
                report(done, total)
                if pause > 0:
                    time.sleep(pause)          # 关键：给 QQ 留 IO 空档
    finally:
        try:
            stream.close()
        except OSError:
            pass


def _open_shared(path: str):
    """
    以 FILE_SHARE_READ|WRITE|DELETE 打开文件。

    这样即使 QQ 正持有该文件，也能读，且不阻塞它继续写。
    失败退回普通 open。
    """
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes as wt

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create = k32.CreateFileW
        create.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID,
                           wt.DWORD, wt.DWORD, wt.HANDLE]
        create.restype = wt.HANDLE

        GENERIC_READ = 0x80000000
        SHARE_ALL = 0x7                      # READ | WRITE | DELETE
        OPEN_EXISTING = 3
        FILE_ATTRIBUTE_NORMAL = 0x80
        SEQ_SCAN = 0x08000000                # 顺序扫描提示，减少争抢

        h = create(str(path), GENERIC_READ, SHARE_ALL, None,
                   OPEN_EXISTING, SEQ_SCAN | FILE_ATTRIBUTE_NORMAL, None)
        if h and h != ctypes.c_void_p(-1).value:
            fd = msvcrt.open_osfhandle(h, os.O_RDONLY | os.O_BINARY)
            return os.fdopen(fd, "rb", buffering=0)
    except Exception:                                         # noqa: BLE001
        pass
    return open(str(path), "rb")


def ensure_work(db_path: str, work_path: Optional[str] = None,
                verbose: bool = False,
                progress: Optional[Callable[[str], None]] = None,
                stop: Optional[Callable[[], bool]] = None,
                pause: float = 0.020) -> str:
    """
    生成剥头副本（含 WAL）。已存在且大小合理则复用。

    ⚠️ 首次复制 4.6 GB 会限速进行（约 60~90 秒），
       否则会把正在运行 QQ 的主进程拖到卡死。
    """
    say = progress or (lambda m: None)
    db_path = str(db_path)
    if work_path is None:
        work_path = work_path_for(db_path)

    src = Path(db_path)
    want = src.stat().st_size - HEADER_SIZE
    if want <= 0:
        raise ValueError(f"{db_path} 太小，不是 NTQQ 库")

    dst = Path(work_path)
    if dst.exists():
        have = dst.stat().st_size
        # 只要求主体大小对得上；WAL 变化不触发重建
        if have >= want * 0.99:
            # WAL 是小文件（几 MB），每次单独同步即可，
            # 绝不能因为 WAL 变了就重拷 4.6 GB 主库。
            src_wal = Path(str(src) + "-wal")
            dst_wal = Path(str(dst) + "-wal")
            if src_wal.exists():
                try:
                    shutil.copy2(src_wal, dst_wal)
                except OSError:
                    pass
            else:
                try:
                    if dst_wal.exists():
                        dst_wal.unlink()
                except OSError:
                    pass
            say("已复用本地缓存（无需再复制）")
            return str(dst)
        for p in (dst, Path(str(dst) + "-wal"), Path(str(dst) + "-shm")):
            try:
                if p.exists():
                    p.unlink()
            except OSError:
                pass

    # 限速复制（避免拖死 QQ）
    t0 = time.time()
    last = [0.0]

    say(f"首次使用需建立本地缓存（{want / 1024**3:.1f} GB，仅此一次，之后秒开）…")

    def report(done, total):
        now = time.time()
        if now - last[0] < 0.5:
            return
        last[0] = now
        pct = done / total * 100 if total else 0
        say(f"正在建立缓存（限速中，QQ 可正常使用）… "
            f"{done / 1024**2:.0f}/{total / 1024**2:.0f} MB  {pct:.0f}%")

    copy_slow(src, dst, skip=HEADER_SIZE, progress=report, stop=stop, pause=pause)
    say(f"缓存已建立（{time.time() - t0:.0f} 秒）。以后打开任何群都不再复制。")

    wal = Path(str(src) + "-wal")
    if wal.exists():
        try:
            shutil.copy2(wal, str(dst) + "-wal")
        except OSError:
            pass
    return str(dst)


def open_work(work_path: str, key: str):
    """以只读方式打开剥头副本。"""
    from sqlcipher3 import dbapi2 as sc

    conn = sc.connect(f"file:{work_path}?mode=ro", uri=True)
    conn.execute("PRAGMA cipher_page_size = 4096")
    conn.execute(f"PRAGMA key = '{key}'")
    conn.execute("PRAGMA kdf_iter = 4000")
    conn.execute("PRAGMA cipher_hmac_algorithm = HMAC_SHA1")
    conn.execute("PRAGMA cipher_kdf_algorithm = PBKDF2_HMAC_SHA512")
    conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
    return conn


def _safe(conn, sql, args=(), default=None):
    """
    容错查询。

    ⚠️ 必须捕获 Exception 而不是 sqlite3.DatabaseError ——
       sqlcipher3 的 DatabaseError 不是 sqlite3.DatabaseError 的子类，
       只捕获后者会让坏页异常直接冒出来。
    """
    try:
        return conn.execute(sql, args).fetchall()
    except Exception:                                         # noqa: BLE001
        return default


# ══════════════════════════════════════════════════════
# 群名
# ══════════════════════════════════════════════════════

def load_group_names(db_dir: str, key: str,
                     progress: Optional[Callable[[str], None]] = None
                     ) -> dict[int, dict]:
    """
    从 group_info.db 读群名。返回 {群号: {name, members, created}}。

    读不到就返回空 dict —— 上层退回显示群号，不阻断流程。
    """
    say = progress or (lambda m: None)
    path = os.path.join(db_dir, "group_info.db")
    if not os.path.exists(path):
        say("未找到 group_info.db，群名将显示为群号")
        return {}

    try:
        say("正在读取群资料…")
        work = ensure_work(path)
        conn = open_work(work, key)
    except Exception as e:                                    # noqa: BLE001
        say(f"群资料读取失败（{type(e).__name__}），群名将显示为群号")
        return {}

    out: dict[int, dict] = {}
    try:
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(group_list)")}
        if "60001" not in cols:
            return {}
        # ⚠️ 群人数的正确字段是 60006（当前成员数），不是 60010！
        #    实测 174 个群：60006 有 129 个与实时完全相等、39 个差 ≤2；
        #    而 60010 是"历史累计人数"（含已退群），174 个全错。
        #    60005 是成员上限。
        want = ("60001", "60007", "60006", "60005", "60010", "60017")
        sel = [c for c in want if c in cols]
        sql = "SELECT " + ",".join(f"[{c}]" for c in sel) + " FROM group_list"
        for row in _safe(conn, sql, default=[]) or []:
            rec = dict(zip(sel, row))
            gid = rec.get("60001")
            if not isinstance(gid, int) or gid <= 0:
                continue
            # 优先 60006；拿不到才退回 60010（并标记可能不准）
            cur = rec.get("60006")
            if not isinstance(cur, int) or cur < 0:
                cur = rec.get("60010") or 0
            cap = rec.get("60005")
            out[gid] = {
                "name": clean_name(rec.get("60007") or ""),
                "members": cur or 0,
                "max_members": cap if isinstance(cap, int) else 0,
                "created": rec.get("60017") or 0,
            }
    finally:
        conn.close()
    say(f"已读取 {len(out)} 个群资料")
    return out


# ══════════════════════════════════════════════════════
# 会话清单
# ══════════════════════════════════════════════════════

def clean_name(name: str) -> str:
    """
    清洗 QQ 群名里的富文本标记。

    QQ 支持群名彩色字，存储形式是 <$xxx>文字<$xxx>，
    例如 <$ÿĀ>BlueArchive<$ÿĀ>、<$ǿĀD>AAA交流群<$ǿĀD>。
    直接显示会很脏，这里把标记剥掉只留文字。
    """
    if not name:
        return ""
    s = re.sub(r"<\$[^>]{0,12}>", "", name)      # 去掉 <$...> 标记
    s = s.replace("\u200b", "").strip()
    return s or name.strip()


def _placeholder(name: str) -> tuple[str, str]:
    """占位头像：首字 + 背景色。"""
    ch = (name or "?").strip()[:1] or "?"
    h = int(hashlib.md5((name or "?").encode("utf-8")).hexdigest()[:6], 16)
    return ch, PALETTE[h % len(PALETTE)]


def list_conversations(nt_msg_work: str, key: str,
                       db_dir: Optional[str] = None,
                       progress: Optional[Callable[[str], None]] = None,
                       with_private: bool = True,
                       include_orphans: bool = False,
                       limit: int = 0) -> list[dict]:
    """
    列出可导出的群。

    性能要点：
      · **只读 group_info.db（26 MB），不碰 nt_msg.db（4.6 GB）**
        列群名不需要消息库，剥头 4.6 GB 会让用户干等半分钟。
      · 不预先统计每个群的消息数；选中后由 count_of() 按需算。
      · include_orphans=True 才去扫 nt_msg.db 找已退出的群（较慢）。
    """
    say = progress or (lambda m: None)
    if db_dir is None:
        db_dir = os.path.dirname(os.path.abspath(nt_msg_work))

    names = load_group_names(db_dir, key, say)

    out: list[dict] = []
    for gid, info in names.items():
        name = clean_name(info.get("name")) or f"群 {gid}"
        letter, color = _placeholder(name)
        members = info.get("members") or 0
        cap = info.get("max_members") or 0
        if members and cap:
            sub = f"{members}/{cap} 人"
        elif members:
            sub = f"{members} 人"
        else:
            sub = ""
        out.append({
            "kind": "group",
            "id": str(gid),
            "name": name,
            "sub": sub,
            "members": members,
            "max_members": cap,
            "count": None,
            "first": 0,
            "last": info.get("created") or 0,
            "letter": letter,
            "color": color,
        })

    # ── 可选：库里还有消息、但群资料已不记录（已退群/已解散）
    if include_orphans:
        known = {x["id"] for x in out}
        extra = _orphan_group_ids(nt_msg_work, key, known)
        for gid in extra:
            name = f"群 {gid}"
            letter, color = _placeholder(name)
            out.append({
                "kind": "group",
                "id": str(gid),
                "name": name,
                "sub": "已不在群列表",
                "count": None,
                "first": 0,
                "last": 0,
                "letter": letter,
                "color": color,
            })
        if extra:
            say(f"另有 {len(extra)} 个群不在群列表里（可能已退出），仍可导出")

    out.sort(key=lambda x: (x["sub"] == "已不在群列表", x["name"]))
    if limit:
        out = out[:limit]
    say(f"共 {len(out)} 个群")
    return out


def _orphan_group_ids(nt_msg_work: str, key: str, known: set) -> list[int]:
    """
    找出 group_msg_table 里有消息、但不在群资料里的群号。

    DISTINCT 全表扫描会撞坏页，所以用 rowid 游标分批采样容错。
    """
    try:
        conn = open_work(nt_msg_work, key)
    except Exception:                                         # noqa: BLE001
        return []

    found: list[int] = []
    try:
        last = 0
        batch = 20000
        for _ in range(400):            # 最多 800 万行
            try:
                rows = conn.execute(
                    "SELECT rowid,[40027] FROM group_msg_table "
                    "WHERE rowid>? ORDER BY rowid LIMIT ?", (last, batch)).fetchall()
            except Exception:                                 # noqa: BLE001
                if batch > 500:
                    batch //= 2
                    continue
                break
            if not rows:
                break
            for rid, gid in rows:
                last = rid
                if isinstance(gid, int) and gid > 0 and str(gid) not in known:
                    if gid not in found:
                        found.append(gid)
            if len(rows) < batch:
                break
    finally:
        conn.close()
    return found[:80]


def with_counts(items: list[dict], nt_msg_work: str, key: str,
                progress: Optional[Callable[[str], None]] = None
                ) -> list[dict]:
    """
    给列表补上消息数（可选，较慢：每个群一次 count 查询）。

    只统计传入的项；单群失败不影响其它。
    """
    say = progress or (lambda m: None)
    conn = open_work(nt_msg_work, key)
    try:
        todo = [x for x in items if x.get("count") is None]
        for i, x in enumerate(todo, 1):
            if i % 10 == 0 or i == len(todo):
                say(f"正在统计消息数… {i}/{len(todo)}")
            try:
                x["count"] = count_of(conn, x["kind"], x["id"])
            except Exception:                                 # noqa: BLE001
                x["count"] = 0
    finally:
        conn.close()
    return items


# ══════════════════════════════════════════════════════
# 选择性导出
# ══════════════════════════════════════════════════════

def count_of(conn, kind: str, cid: str) -> int:
    if kind == "group":
        r = _safe(conn, "SELECT count(*) FROM group_msg_table WHERE [40027]=?",
                  (int(cid),))
    else:
        r = _safe(conn, "SELECT count(*) FROM c2c_msg_table WHERE [40030]=?",
                  (int(cid),))
    return r[0][0] if r else 0


def iter_before(nt_msg_work: str, key: str, kind: str, cid: str,
                before_seq: int, count: int = 5000,
                progress: Optional[Callable[[str], None]] = None,
                stop: Optional[Callable[[], bool]] = None,
                conn=None):
    """
    取 seq 小于 before_seq 的最近 count 条（用于"继续加载更早的消息"）。

    返回按 seq 升序（时间正序），方便直接追加。
    坏行自动跳过。
    """
    say = progress or (lambda m: None)
    is_stop = stop or (lambda: False)

    from .desktop_source import row_to_record

    own = conn is None
    if own:
        conn = open_work(nt_msg_work, key)
    try:
        table, cond = (("group_msg_table", "[40027]") if kind == "group"
                       else ("c2c_msg_table", "[40030]"))
        cols = ("[40001],[40003],[40011],[40012],[40013],"
                "[40020],[40033],[40050],[40058],[40800],[40900]")
        cid_i = int(cid)

        say(f"正在加载更早的 {count} 条…")
        got: list = []
        last_seq = int(before_seq)
        skipped = 0
        cur = min(2000, count)

        while len(got) < count:
            if is_stop():
                raise InterruptedError("已停止。")
            sql = (f"SELECT {cols} FROM {table} "
                   f"WHERE {cond}=? AND [40003]<? "
                   f"ORDER BY [40003] DESC LIMIT ?")
            try:
                rows = conn.execute(sql, (cid_i, last_seq, cur)).fetchall()
            except Exception:                              # noqa: BLE001
                if cur > 1:
                    cur = max(1, cur // 4)
                    continue
                last_seq -= 1
                cur = 2000
                skipped += 1
                if skipped > 2000 or last_seq <= 0:
                    break
                continue

            if not rows:
                break
            got.extend(rows)
            last_seq = rows[-1][1]
            if len(rows) < cur:
                break
            cur = min(2000, max(1, count - len(got)))

        got = got[:count]
        say(f"已取到 {len(got)} 条" + (f"（跳过 {skipped} 条损坏数据）" if skipped else ""))
        for row in reversed(got):
            yield row_to_record(kind, cid, row)
    finally:
        if own:
            conn.close()


def iter_conversation(nt_msg_work: str, key: str, kind: str, cid: str,
                      progress: Optional[Callable[[str], None]] = None,
                      stop: Optional[Callable[[], bool]] = None,
                      conn=None, batch: int = 2000,
                      limit: Optional[int] = None):
    """
    迭代指定会话的消息（供界面加载或导出）。

    ⚠️ 排序必须走索引：
       用 `ORDER BY [40003]`（seq，索引 (40027,40003) 可用）。
       写成 `ORDER BY COALESCE(NULLIF([40050],0),...)` 会让 SQLite
       放弃索引、全表扫描 350 万行，必然撞上损坏页并报 malformed。

    ⚠️ 分批读取 + 退避：
       单批失败时缩小批次重试；仍失败就跳过这一段继续，
       保证坏页只影响局部、不中断整个会话。

    limit: 只取**最近** limit 条（界面预览用）。
           内部按 seq 倒序取，再反转成时间正序输出。
           导出时不传，走全量。
    """
    say = progress or (lambda m: None)
    is_stop = stop or (lambda: False)

    from .desktop_source import row_to_record

    own = conn is None
    if own:
        conn = open_work(nt_msg_work, key)
    try:
        table, cond = (("group_msg_table", "[40027]") if kind == "group"
                       else ("c2c_msg_table", "[40030]"))
        cols = ("[40001],[40003],[40011],[40012],[40013],"
                "[40020],[40033],[40050],[40058],[40800],[40900]")
        cid_i = int(cid)

        # ── 预览模式：只取最近 limit 条，秒开
        if limit:
            say(f"正在读取最近 {limit} 条…")
            got: list = []
            skipped = 0

            # 从真实的最大 seq 开始往下取（不能用 1<<62，那样 -1 仍落在同一行）
            try:
                mx = conn.execute(
                    f"SELECT max([40003]) FROM {table} WHERE {cond}=?", (cid_i,)
                ).fetchone()
                last_seq = int(mx[0]) + 1 if mx and mx[0] is not None else (1 << 62)
            except Exception:                              # noqa: BLE001
                last_seq = 1 << 62

            cur = min(batch, limit)

            while len(got) < limit:
                if is_stop():
                    raise InterruptedError("已停止。")
                sql = (f"SELECT {cols} FROM {table} "
                       f"WHERE {cond}=? AND [40003]<? "
                       f"ORDER BY [40003] DESC LIMIT ?")
                try:
                    rows = conn.execute(sql, (cid_i, last_seq, cur)).fetchall()
                except Exception:                          # noqa: BLE001
                    if cur > 1:
                        cur = max(1, cur // 4)
                        continue
                    # 单行也失败 → 该行数据损坏，跳过它继续往前
                    last_seq -= 1
                    cur = batch
                    skipped += 1
                    if skipped > 2000 or last_seq <= 0:
                        break
                    continue

                if not rows:
                    break

                got.extend(rows)
                last_seq = rows[-1][1]
                if len(rows) < cur:
                    break
                cur = min(batch, max(1, limit - len(got)))

            got = got[:limit]
            if skipped:
                say(f"已读取 {len(got)} 条（跳过 {skipped} 条损坏数据）")
            else:
                say(f"已读取 {len(got)} 条")
            for row in reversed(got):
                yield row_to_record(kind, cid, row)
            return

        # ── 全量模式
        total = count_of(conn, kind, cid)
        say(f"正在读取会话… 共 {total} 条")

        n = 0
        skipped = 0
        last_seq = -(1 << 62)
        cur_batch = batch

        while True:
            if is_stop():
                raise InterruptedError("已停止。")
            sql = (f"SELECT {cols} FROM {table} "
                   f"WHERE {cond}=? AND [40003]>? "
                   f"ORDER BY [40003] LIMIT ?")
            try:
                rows = conn.execute(sql, (cid_i, last_seq, cur_batch)).fetchall()
            except Exception:                             # noqa: BLE001
                # 撞坏页：缩小批次重试；最小到 1 条仍失败则跳过一段
                if cur_batch > 1:
                    cur_batch = max(1, cur_batch // 4)
                    say(f"数据块损坏，缩小批次至 {cur_batch} 重试…")
                    continue
                skipped += 1
                last_seq += 1
                cur_batch = batch
                if skipped > 200:
                    say(f"该会话有较多损坏数据，已跳过 {skipped} 段，继续读取其余部分…")
                continue

            if not rows:
                break

            for row in rows:
                n += 1
                if n % 3000 == 0:
                    say(f"正在读取会话… {n}/{total}")
                yield row_to_record(kind, cid, row)

            last_seq = rows[-1][1]          # 40003 = seq
            if len(rows) < cur_batch:
                break
            cur_batch = batch               # 恢复正常批次

        if skipped:
            say(f"读取完成，共 {n} 条（跳过 {skipped} 处损坏数据）")
        else:
            say(f"读取完成，共 {n} 条")
    finally:
        if own:
            conn.close()


def export_conversation(nt_msg_work: str, key: str, kind: str, cid: str,
                        out_path: str, fmt: str = "jsonl",
                        progress: Optional[Callable[[str], None]] = None,
                        stop: Optional[Callable[[], bool]] = None,
                        pictures=None, images_dir: Optional[str] = None,
                        prefs: Optional[dict] = None,
                        stats: Optional[dict] = None) -> int:
    """
    只导出指定的一个会话。

    fmt: 'jsonl' | 'csv' | 'txt'
    返回导出条数。

    pictures   : pictures.PictureIndex 实例；给了才会处理图片
    images_dir : 图片输出目录；给了才真的复制/下载
    prefs      : pictures.load_prefs() 的结果；控制是否联网
    stats      : 调用方传入的字典，实时回写 written / images；
                 取消时也保留已完成条数（文件是逐行写的，不会截成 0）
    """
    say = progress or (lambda m: None)
    is_stop = stop or (lambda: False)

    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)

    import base64
    import json as _json
    from . import pictures as _pictures

    budget = None
    if prefs:
        budget = [int(prefs.get("max_per_load") or 0) * 50]   # 导出可多下一些

    saved_imgs: dict[str, str] = {}
    pic_done = [0]                    # 已尝试联网下载的张数（喂进度条）
    pic_cap = [max(1, (budget[0] if budget and budget[0] else 50))]

    def picture_meta(rec):
        """处理一条记录里的图片，返回给导出用的列表。"""
        if pictures is None:
            return None
        segs = (rec.get("extra") or {}).get("segments") or []
        pics = [s for s in segs if s.get("type") == 2]
        if not pics:
            return None
        out = []
        for seg in pics:
            info = {
                "md5": seg.get("pic_md5") or "",
                "width": seg.get("pic_w"),
                "height": seg.get("pic_h"),
                "emoji": bool(seg.get("pic_emoji")),
                "state": "missing",
                "file": "",
            }
            src = pictures.resolve(seg)
            data = mime = None
            if src:
                data, mime = _pictures.read_image(src)
                info["state"] = "local"
            elif prefs and prefs.get("online"):
                # 联网取图很慢（每张 2~15 秒），这里报 i/n 让进度条动起来
                pic_done[0] += 1
                say(f"正在下载图片 {min(pic_done[0], pic_cap[0])} / "
                    f"{pic_cap[0]}（上限，每张 2~15 秒）")
                got = _pictures.download(
                    seg, timeout=int(prefs.get("timeout") or 15),
                    max_bytes=int(prefs.get("max_bytes") or 5 * 1024 * 1024))
                if got:
                    data, mime = got
                    info["state"] = "downloaded"
            if data and images_dir:
                md5 = info["md5"] or "unknown"
                if md5 in saved_imgs:
                    info["file"] = saved_imgs[md5]
                else:
                    ext = (".png" if "png" in (mime or "") else
                           ".gif" if "gif" in (mime or "") else
                           ".webp" if "webp" in (mime or "") else ".jpg")
                    name = md5 + ext
                    try:
                        os.makedirs(images_dir, exist_ok=True)
                        with open(os.path.join(images_dir, name), "wb") as fh:
                            fh.write(data)
                        info["file"] = name
                        saved_imgs[md5] = name
                    except OSError:
                        info["state"] = "save_failed"
            out.append(info)
        return out

    total = 0
    n = 0
    if fmt == "jsonl":
        with open(out_path, "w", encoding="utf-8") as f:
            for rec in iter_conversation(nt_msg_work, key, kind, cid, say, is_stop):
                pics = picture_meta(rec)
                if pics:
                    rec = dict(rec)
                    rec["pictures"] = pics
                f.write(_json.dumps(rec, ensure_ascii=False) + "\n")
                n += 1
                total = n
                if stats is not None:
                    stats["written"] = n
    elif fmt == "csv":
        import csv
        with open(out_path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["时间", "发送者", "类型", "内容", "图片"])
            for rec in iter_conversation(nt_msg_work, key, kind, cid, say, is_stop):
                pics = picture_meta(rec)
                names = ",".join(p["file"] for p in (pics or []) if p.get("file"))
                w.writerow([rec.get("time_iso") or "", rec.get("sender_uin") or "",
                            rec.get("type_label") or "", rec.get("text") or "", names])
                n += 1
                total = n
                if stats is not None:
                    stats["written"] = n
    else:
        with open(out_path, "w", encoding="utf-8") as f:
            for rec in iter_conversation(nt_msg_work, key, kind, cid, say, is_stop):
                pics = picture_meta(rec)
                extra = ""
                if pics:
                    names = [p["file"] for p in pics if p.get("file")]
                    if names:
                        extra = " [图片: " + ", ".join(names) + "]"
                f.write(f"[{rec.get('time_iso') or ''}] "
                        f"{rec.get('sender_uin') or ''}: {rec.get('text') or ''}{extra}\n")
                n += 1
                total = n
                if stats is not None:
                    stats["written"] = n

    if stats is not None:
        stats["images"] = len(saved_imgs)
        stats["downloads"] = pic_done[0]
    if saved_imgs:
        say(f"完成，共 {total} 条，图片 {len(saved_imgs)} 张")
    else:
        say(f"完成，共 {total} 条")
    return total


def count_conversation(nt_msg_work: str, key: str, kind: str, cid: str,
                       stop: Optional[Callable[[], bool]] = None) -> dict:
    """
    数一遍会话有多少消息、多少图片段（dry_run 用）。

    只走游标迭代，不建临时表；几千条秒级，十几万条要十几秒。
    """
    is_stop = stop or (lambda: False)
    messages = images = 0
    for rec in iter_conversation(nt_msg_work, key, kind, cid,
                                 None, is_stop):
        messages += 1
        for seg in (rec.get("extra") or {}).get("segments") or []:
            if seg.get("type") == 2:
                images += 1
    return {"messages": messages, "images": images}
