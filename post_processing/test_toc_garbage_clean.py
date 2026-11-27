#!/usr/bin/env python3
"""Unit tests for TOC garbage cleaning functions in get_json_tree.py."""

import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from get_json_tree import (
    _is_garbage_toc_entry,
    _clean_garbage_toc_entries,
)

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  PASS  {name}")
    else: FAIL += 1; print(f"  FAIL  {name}  {detail}")

# ── _is_garbage_toc_entry - Rule 1: Title too long (>25 chars) ──
print("\n_is_garbage_toc_entry - Rule 1: Title too long (>25 chars) and unlinked")

entry_long = {
    "title": "老字号的世纪坚守 纯白空间，体验黑珍珠餐厅的留白美学主管",
    "level": 2, "page": 76, "source": "original", "linked_score": None,
}
check("Long unlinked title removed", _is_garbage_toc_entry(entry_long) == True)

entry_long_linked = dict(entry_long, linked_score=0.95)
check("Long linked title kept", _is_garbage_toc_entry(entry_long_linked) == False)

entry_normal = {
    "title": "270° 纯白空间，体验黑珍珠餐厅的留白美学",
    "level": 2, "page": 36, "source": "original", "linked_score": None,
}
check("Normal unlinked title kept", _is_garbage_toc_entry(entry_normal) == False)

# ── Rule 2: Garbage keywords (header/footer) ───────────────────
print("\n_is_garbage_toc_entry - Rule 2: Garbage keywords")

entry_zhuguan = {
    "title": "主管：中国国家铁路集团有限公司",
    "level": 2, "page": 76, "source": "original", "linked_score": None,
}
check("'主管' keyword removed", _is_garbage_toc_entry(entry_zhuguan) == True)

entry_zhuban = {
    "title": "主办：中国铁路文学艺术工作者联合会",
    "level": 2, "page": 76, "source": "original", "linked_score": None,
}
check("'主办' keyword removed", _is_garbage_toc_entry(entry_zhuban) == True)

entry_youxian = {
    "title": "中国国家铁路集团有限公司",
    "level": 2, "page": 76, "source": "original", "linked_score": None,
}
check("'有限公司' keyword removed", _is_garbage_toc_entry(entry_youxian) == True)

# Long title with keyword should be removed by Rule 1 (>25 chars and unlinked)
entry_long_keyword = {
    "title": "关于中国国家铁路集团有限公司的改革与发展战略研究报告",
    "level": 2, "page": 50, "source": "original", "linked_score": None,
}
check("Long title with keyword removed by Rule 1", _is_garbage_toc_entry(entry_long_keyword) == True)

# Keyword but linked should be kept
entry_keyword_linked = dict(entry_zhuguan, linked_score=0.85)
check("Keyword title with link kept", _is_garbage_toc_entry(entry_keyword_linked) == False)

# ── Numbered structural entries are never garbage ───────────────
# Regression: 出版学基础 lost 第二章/第六章/第十章/第十三章 because they
# contain 出版/编辑 AND failed to link to body, so the keyword rules
# deleted them. Numbered 第X章/篇/节/部 and X.X entries must be kept
# even when unlinked, regardless of content-word keywords.
print("\n_is_garbage_toc_entry - Numbered structural entries never garbage")

ch_2 = {"title": "第二章 出版学基本原理", "level": 1, "page": 32, "source": "original", "linked_score": None}
check("Unlinked 第二章 (含'出版') kept", _is_garbage_toc_entry(ch_2) == False)

ch_6 = {"title": "第六章 出版人", "level": 1, "page": 163, "source": "original", "linked_score": None}
check("Unlinked 第六章 (含'出版') kept", _is_garbage_toc_entry(ch_6) == False)

ch_10 = {"title": "第十章 编辑", "level": 1, "page": 255, "source": "original", "linked_score": None}
check("Unlinked 第十章 (含'编辑') kept", _is_garbage_toc_entry(ch_10) == False)

ch_13 = {"title": "第十三章 大众出版", "level": 1, "page": 327, "source": "original", "linked_score": None}
check("Unlinked 第十三章 (含'出版') kept", _is_garbage_toc_entry(ch_13) == False)

# Long numbered chapter title (>25 chars) unlinked — still a real chapter
ch_long = {"title": "第三节 中国书籍文化史上的编撰编辑活动及重要书籍文化成果", "level": 2, "page": 444, "source": "original", "linked_score": None}
check("Long unlinked numbered 节 kept", _is_garbage_toc_entry(ch_long) == False)

# Dotted numbered entry containing a keyword, unlinked — kept
sec_dotted = {"title": "1.2 出版物的编辑加工", "level": 3, "page": 45, "source": "original", "linked_score": None}
check("Unlinked dotted 1.2 (含'编辑') kept", _is_garbage_toc_entry(sec_dotted) == False)

# But a NON-numbered garbage line with the same keywords is still removed
garbage_chuban = {"title": "出版：高等教育出版社", "level": 2, "page": 2, "source": "original", "linked_score": None}
check("Non-numbered '出版：xxx' still removed", _is_garbage_toc_entry(garbage_chuban) == True)

# ── R24-C: dotted numbering with whitespace after the dots ─────
# Extraction writes '16.2 锡锭' as '16. 2 锡锭'; the strict 'x.y' exemption
# missed it and the short-title floor in rule 3 deleted the entry
# (77552: 锡锭/铅锭/钒/铕/铥/铥 gone plus two long rule-1 频率元件 titles;
# _r24/diag_garbage.py).
print("\n_is_garbage_toc_entry - R24-C spaced-dot numbering is structural")

for _title in ("16. 2 锡锭", "17. 6 铅锭", "19. 9. 1 钒", "20. 6 铕",
               "20. 12 铥", "20. 14 镥"):
    _e = {"title": _title, "level": 3, "page": 90, "source": "original", "linked_score": None}
    check(f"Short spaced-dot entry {_title} kept", _is_garbage_toc_entry(_e) == False)

for _title in ("21. 3. 6 频率元件用恒弹性合金 3J53 和3J58",
               "21. 3. 7 频率元件用恒弹性合金 3J60冷拉丝"):
    _e = {"title": _title, "level": 4, "page": 1058, "source": "original", "linked_score": None}
    check(f"Long spaced-dot entry kept: {_title[:12]}…", _is_garbage_toc_entry(_e) == False)

_e = {"title": "16 2 锡锭", "level": 3, "page": 90, "source": "original", "linked_score": None}
check("Space-form numbering '16 2 锡锭' kept", _is_garbage_toc_entry(_e) == False)

_e = {"title": "16.2 锡锭", "level": 3, "page": 90, "source": "original", "linked_score": None}
check("Strict dotted '16.2 锡锭' still kept", _is_garbage_toc_entry(_e) == False)

_e = {"title": "体系", "level": 5, "page": 35, "source": "original", "linked_score": None}
check("Bare '体系' still garbage", _is_garbage_toc_entry(_e) == True)

_e = {"title": "16. 责任编辑", "level": 5, "page": 35, "source": "original", "linked_score": None}
check("Spaced dot before a garbage keyword still removed", _is_garbage_toc_entry(_e) == True)

# ── Rule 3: Title too short (<6 meaningful chars) ──────────────
print("\n_is_garbage_toc_entry - Rule 3: Title too short")

entry_short = {
    "title": "OK",
    "level": 5, "page": 10, "source": "original", "linked_score": None,
}
check("Short unlinked title removed", _is_garbage_toc_entry(entry_short) == True)

entry_short_linked = dict(entry_short, linked_score=0.9)
check("Short linked title kept", _is_garbage_toc_entry(entry_short_linked) == False)

entry_normal2 = {
    "title": "液压技术基础",
    "level": 4, "page": 25, "source": "original", "linked_score": None,
}
check("Normal title kept", _is_garbage_toc_entry(entry_normal2) == False)

# ── Only clean 'original' source ───────────────────────────────
print("\n_is_garbage_toc_entry - Only clean 'original' source")

entry_promoted = {
    "title": "OK",
    "level": 5, "page": 10, "source": "body_promoted", "linked_score": None,
}
check("Promoted entry NOT cleaned", _is_garbage_toc_entry(entry_promoted) == False)

entry_supplement = {
    "title": "主管：某某公司",
    "level": 2, "page": 76, "source": "toc_supplement", "linked_score": None,
}
check("Supplement entry NOT cleaned", _is_garbage_toc_entry(entry_supplement) == False)

# ── _clean_garbage_toc_entries - Batch cleaning ────────────────
print("\n_clean_garbage_toc_entries - Batch cleaning")

entries = [
    {"title": "第1章 概述", "level": 4, "page": 25, "source": "original", "linked_score": 0.95},
    {"title": "主管：中国国家铁路集团有限公司", "level": 2, "page": 76, "source": "original", "linked_score": None},
    {"title": "1.1 流体力学", "level": 5, "page": 28, "source": "original", "linked_score": 0.9},
    {"title": "主办：中国铁路文学艺术工作者联合会", "level": 2, "page": 76, "source": "original", "linked_score": None},
    {"title": "第2章 理论", "level": 4, "page": 50, "source": "original", "linked_score": None},
    {"title": "OK", "level": 5, "page": 10, "source": "original", "linked_score": None},
    {"title": "270° 纯白空间", "level": 2, "page": 36, "source": "body_promoted", "linked_score": None},
]

cleaned = _clean_garbage_toc_entries(entries)
# Should keep: 第1章 概述 (linked), 1.1 流体力学 (linked), 第2章 理论 (numbered, 6 chars), 270° 纯白空间 (promoted)
# Should remove: 主管 (keyword+short), 主办 (keyword+short), OK (short), long keyword title (Rule 1)
check("Cleaned count", len(cleaned) == 4, f"got {len(cleaned)}")
check("Kept linked entry", any(e["title"] == "第1章 概述" for e in cleaned))
check("Kept normal entry", any(e["title"] == "第2章 理论" for e in cleaned))
check("Kept promoted entry", any(e["title"] == "270° 纯白空间" for e in cleaned))
check("Removed 主管", not any("主管" in e["title"] for e in cleaned))
check("Removed 主办", not any("主办" in e["title"] for e in cleaned))
check("Removed OK", not any(e["title"] == "OK" for e in cleaned))

# ── Real-world scenario from ejij_7 ────────────────────────────
print("\nReal-world scenario from ejij_7 (page 76 garbage)")

ejij_entries = [
    {"title": "羊城餐桌十二时辰", "level": 2, "page": 76, "source": "original", "linked_score": 0.95},
    {"title": "老字号的世纪坚守 纯白空间，体验黑珍珠餐厅的留白美学主管", "level": 2, "page": 76, "source": "original", "linked_score": None},
    {"title": "中国国家铁路集团有限公司", "level": 2, "page": 76, "source": "original", "linked_score": None},
]

ejij_cleaned = _clean_garbage_toc_entries(ejij_entries)
check("ejij_7: Kept valid entry", any(e["title"] == "羊城餐桌十二时辰" for e in ejij_cleaned))
check("ejij_7: Removed merged garbage", not any("老字号的世纪坚守 纯白空间" in e["title"] for e in ejij_cleaned))
check("ejij_7: Removed company name", not any("中国国家铁路集团有限公司" in e["title"] for e in ejij_cleaned))
check("ejij_7: Final count", len(ejij_cleaned) == 1, f"got {len(ejij_cleaned)}")

# ── Year-table-row run rule (威海市志卷一 regression) ────────────
print("\nYear-table-row run rule: bare-year entries with dense pages")

def _year_entries(specs):
    return [
        {"title": t, "level": 4, "page": p, "source": "original", "linked_score": None}
        for t, p in specs
    ]

# 7 consecutive bare years on pages 157-160 (delta <= 1): one table's rows.
dense = _year_entries([
    ("1949 年", 157), ("1951 年", 158), ("1952 年", 158), ("1953 年", 159),
    ("1954 年", 159), ("1955 年", 160), ("1956 年", 160),
])
dense_cleaned = _clean_garbage_toc_entries(dense)
check("dense year run (7 entries) removed", len(dense_cleaned) == 0, f"got {len(dense_cleaned)}")

# Same years but only 3 in a row: too short to judge, keep (chronology-safe).
short = _clean_garbage_toc_entries(dense[:3])
check("short year run (3) kept", len(short) == 3, f"got {len(short)}")

# 6 consecutive years but pages progress by 30 (大事记-style chronology): keep.
sparse = _year_entries([
    ("1949 年", 100), ("1950 年", 130), ("1951 年", 160), ("1952 年", 190),
    ("1953 年", 220), ("1954 年", 250),
])
sparse_cleaned = _clean_garbage_toc_entries(sparse)
check("sparse year run kept (chronology)", len(sparse_cleaned) == 6, f"got {len(sparse_cleaned)}")

# Linked year entries (verified against body) break candidate runs.
linked = _year_entries([
    ("1949 年", 157), ("1951 年", 158), ("1952 年", 158), ("1953 年", 159),
    ("1954 年", 159), ("1955 年", 160), ("1956 年", 160),
])
for e in linked:
    e["linked_score"] = 0.9
linked_cleaned = _clean_garbage_toc_entries(linked)
check("linked year entries kept", len(linked_cleaned) == 7, f"got {len(linked_cleaned)}")

# Year-range table captions interleaved with bare years extend the run
# (real 威海市志 shape: years with 一览表情形表 captions between them).
mixed = _year_entries([
    ("1951 年", 158), ("1952 年", 158),
    ("1953—1955 年威海市区公房租金标准一览表", 159),
    ("1956 年", 160), ("1957 年", 160),
]) + _year_entries([("1958 年", 160)])
mixed_cleaned = _clean_garbage_toc_entries(mixed)
check("caption-interleaved year run removed", len(mixed_cleaned) == 0, f"got {len(mixed_cleaned)}")

# A real chapter title between year rows breaks the run; the chapter is kept.
broken = _year_entries([("1949 年", 157), ("1950 年", 157), ("1951 年", 158)]) + [
    {"title": "第三节 城市雕塑", "level": 2, "page": 158, "source": "original", "linked_score": None},
] + _year_entries([("1952 年", 159), ("1953 年", 159), ("1954 年", 160)])
broken_cleaned = _clean_garbage_toc_entries(broken)
check("chapter title between year rows kept", any(e["title"] == "第三节 城市雕塑" for e in broken_cleaned))
check("short year fragments on both sides kept", len(broken_cleaned) == 7, f"got {len(broken_cleaned)}")

# Promoted (non-original) year entries are not candidates.
promoted = _year_entries([
    ("1949 年", 157), ("1951 年", 158), ("1952 年", 158), ("1953 年", 159),
    ("1954 年", 159), ("1955 年", 160),
])
for e in promoted:
    e["source"] = "body_promoted"
promoted_cleaned = _clean_garbage_toc_entries(promoted)
check("promoted year entries not touched by run rule", len(promoted_cleaned) == 6, f"got {len(promoted_cleaned)}")

# ── Summary ────────────────────────────────────────────────────
print(f"\n{'='*50}")
print(f"  {PASS} passed, {FAIL} failed, {PASS+FAIL} total")


def test_script_checks_passed():
    """The checks above run at import; surface any failure to pytest."""
    assert FAIL == 0, f"{FAIL} check(s) failed - see the printed output above"


if __name__ == "__main__":
    if FAIL > 0:
        print(f"  FAILURES: {FAIL}")
        sys.exit(1)
    else:
        print("  All tests passed! ✓")
