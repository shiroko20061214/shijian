# -*- coding: utf-8 -*-
"""
05 — 发言统计（示例分析）

    python examples/05_analyze.py out/user_<GROUP_ID>_<TARGET_UID>.jsonl

输出：条数、时间分布、长度、高频词、@ 对象、脏话率。
"""
import json
import re
import sys
from collections import Counter
from pathlib import Path

PATH = sys.argv[1] if len(sys.argv) > 1 else "out/user_<GROUP_ID>_<TARGET_UID>.jsonl"

recs = []
with open(PATH, encoding="utf-8") as f:
    for line in f:
        line = line.strip()
        if line:
            recs.append(json.loads(line))

texts = [r["text"] for r in recs if r.get("text")]
print(f"总条数 {len(recs)}   含文本 {len(texts)}")

# ── 时间分布
hours = Counter()
months = Counter()
for r in recs:
    iso = r.get("time_iso") or ""
    if len(iso) >= 13:
        months[iso[:7]] += 1
        try:
            hours[int(iso[11:13])] += 1
        except ValueError:
            pass

print("\n月度")
for m in sorted(months):
    print(f"  {m} {months[m]:5d}  {'#' * int(months[m] / max(1, max(months.values())) * 40)}")

print("\n小时分布")
for h in range(24):
    n = hours.get(h, 0)
    if n:
        print(f"  {h:02d}:00 {n:4d}  {'#' * int(n / max(1, max(hours.values())) * 40)}")

late = sum(hours.get(h, 0) for h in range(0, 6))
print(f"\n凌晨 0-6 点占比  {late}/{len(recs)} = {late / max(1, len(recs)) * 100:.1f}%")

# ── 长度
lens = sorted(len(t) for t in texts)
if lens:
    print(f"\n长度  中位 {lens[len(lens) // 2]}  均值 {sum(lens) / len(lens):.1f}  最长 {lens[-1]}")

# ── @ 对象
at = Counter()
for t in texts:
    for m in re.finditer(r"@([^\s@,，。:：]{1,20})", t):
        at[m.group(1)] += 1
print("\n@ 对象 top 15")
for name, c in at.most_common(15):
    print(f"  {c:4d}  @{name}")

# ── 脏话率
PROF = ["操你妈", "你妈", "他妈", "傻逼", "傻屌", "脑残", "尼玛", "草", "卧槽", "我操"]
hit = sum(1 for t in texts if any(p in t for p in PROF))
print(f"\n含脏话  {hit}/{len(texts)} = {hit / max(1, len(texts)) * 100:.1f}%")

# ── 高频短语
cnt = Counter()
for t in texts:
    for m in re.finditer(r"[\u4e00-\u9fff]{2,6}", t):
        cnt[m.group()] += 1
print("\n高频片段 top 20")
for w, c in cnt.most_common(20):
    print(f"  {c:4d}  {w}")
