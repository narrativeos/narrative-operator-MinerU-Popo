#!/usr/bin/env python3
"""Unit tests for page_type_detect.py — TOC detection and entry extraction."""

import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from page_type_detect import (
    _count_toc_lines,
    _is_valid_toc_entry,
    _infer_level_from_title,
    _extract_target_page,
    _clean_toc_title,
    _is_toc_title_line,
    _is_new_toc_line,
    _roman_to_int,
    _validate_toc_levels,
    detect_toc_pages,
    detect_page_types,
    extract_toc_entries_from_blocks,
    PAGE_TYPE_TOC,
    PAGE_TYPE_COVER,
    PAGE_TYPE_COPYRIGHT,
    PAGE_TYPE_PREFACE,
    PAGE_TYPE_BODY,
)

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  PASS  {name}")
    else: FAIL += 1; print(f"  FAIL  {name}  {detail}")

# ── _count_toc_lines ──────────────────────────────────────────
print("\n_count_toc_lines")
check("Chinese TOC line", _count_toc_lines("第1章 概述 …… 25") == 1)
check("English TOC line", _count_toc_lines("Chapter 1 Introduction ..... 25") >= 1)
check("Multi-line block", _count_toc_lines("第1章 …… 3\n1.1 概述 …… 5") == 2)
check("Non-TOC text", _count_toc_lines("This is normal text") == 0)
check("Empty string", _count_toc_lines("") == 0)

# ── _is_valid_toc_entry ──────────────────────────────────────
print("\n_is_valid_toc_entry")
check("Normal entry", _is_valid_toc_entry("第1章 液压理论"))
check("Short entry rejected", not _is_valid_toc_entry("1.1"))
check("Number-only rejected", not _is_valid_toc_entry("393 8"))
check("Chinese entry", _is_valid_toc_entry("液压技术基础"))
check("English entry", _is_valid_toc_entry("Introduction to Hydraulics"))
check("Section number only", not _is_valid_toc_entry("3.2"))

# ── _infer_level_from_title ──────────────────────────────────
print("\n_infer_level_from_title")
check("篇", _infer_level_from_title("第1篇 液压技术基础") == 1)
check("章", _infer_level_from_title("第1章 液压理论") == 2)
check("节 X.X", _infer_level_from_title("1.1 流体力学") == 3)
check("小节 X.X.X", _infer_level_from_title("1.1.1 静力学") == 4)
check("编号 X.", _infer_level_from_title("1. 概述") == 2)
check("无编号", _infer_level_from_title("液压技术基础") == 1)

# ── _extract_target_page ─────────────────────────────────────
print("\n_extract_target_page")
check("Arabic page", _extract_target_page("第1章 概述 …… 25") == 25)
check("Roman page", _extract_target_page("Preface ..... VII") == 7)
check("No page", _extract_target_page("第1篇 液压技术基础") is None)
check("Multi-digit", _extract_target_page("第58章 …… 1126") == 1126)

# ── _clean_toc_title ────────────────────────────────────────
print("\n_clean_toc_title")
check("Remove page suffix", _clean_toc_title("第1章 概述 …… 25") == "第1章 概述")
check("Remove trailing dots", _clean_toc_title("1.1 流体力学 …… ") == "1.1 流体力学")
check("No change needed", _clean_toc_title("第1篇 液压技术基础") == "第1篇 液压技术基础")

# ── _is_toc_title_line ──────────────────────────────────────
print("\n_is_toc_title_line")
check("第X章", _is_toc_title_line("第1章 液压理论"))
check("X.X", _is_toc_title_line("1.1 流体力学"))
check("X.X.X", _is_toc_title_line("1.1.1 静力学"))
check("Not a title", not _is_toc_title_line("液压理论"))
check("Chinese ordinal 一、", _is_toc_title_line("一、出版的内涵"))
check("Chinese ordinal 十二．", _is_toc_title_line("十二．出版管理"))
check("Chinese ordinal bare", not _is_toc_title_line("一、"))
check("Paren ordinal （一）", _is_toc_title_line("（一）出版的属性"))
check("Paren ordinal bare", not _is_toc_title_line("（一）"))
check("Paren ordinal density", _count_toc_lines("（一）出版的属性 …… 16") == 1)
check("Chinese ordinal new-line", _is_new_toc_line("一、出版的内涵 …… 13"))
check("Chinese ordinal density", _count_toc_lines("一、出版的内涵 …… 13") == 1)

# ── _roman_to_int ────────────────────────────────────────────
print("\n_roman_to_int")
check("VII", _roman_to_int("VII") == 7)
check("X", _roman_to_int("X") == 10)
check("XXXIV", _roman_to_int("XXXIV") == 34)
check("Invalid", _roman_to_int("ABC") is None)

# ── detect_toc_pages ─────────────────────────────────────────
print("\ndetect_toc_pages")
# Chinese TOC
chinese_toc = [
    {"id": 0, "type": "text", "content": "第1章 液压理论 …… 25", "page": 1, "bbox": [0,0,1,1]},
    {"id": 1, "type": "text", "content": "1.1 流体力学 …… 30", "page": 1, "bbox": [0,0,1,1]},
    {"id": 2, "type": "text", "content": "1.2 介质基础 …… 35", "page": 1, "bbox": [0,0,1,1]},
    {"id": 3, "type": "text", "content": "第2章 控制回路 …… 64", "page": 2, "bbox": [0,0,1,1]},
    {"id": 4, "type": "text", "content": "2.1 压力控制 …… 68", "page": 2, "bbox": [0,0,1,1]},
    {"id": 5, "type": "text", "content": "2.2 流量控制 …… 72", "page": 2, "bbox": [0,0,1,1]},
]
ranges = detect_toc_pages(chinese_toc)
check("Chinese TOC detected", len(ranges) >= 1, f"got {len(ranges)}")

# English TOC — add more entries for density
english_toc = [
    {"id": 0, "type": "text", "content": "Chapter 1 Introduction ......... 25", "page": 1, "bbox": [0,0,1,1]},
    {"id": 1, "type": "text", "content": "1.1 Overview ............... 28", "page": 1, "bbox": [0,0,1,1]},
    {"id": 2, "type": "text", "content": "1.2 Background ............ 32", "page": 1, "bbox": [0,0,1,1]},
    {"id": 3, "type": "text", "content": "Chapter 2 Methods ........... 50", "page": 2, "bbox": [0,0,1,1]},
    {"id": 4, "type": "text", "content": "2.1 Approach .............. 52", "page": 2, "bbox": [0,0,1,1]},
    {"id": 5, "type": "text", "content": "2.2 Results ............... 55", "page": 2, "bbox": [0,0,1,1]},
]
ranges_en = detect_toc_pages(english_toc)
check("English TOC detected", len(ranges_en) >= 1, f"got {len(ranges_en)}")

# No TOC
no_toc = [
    {"id": 0, "type": "text", "content": "Normal paragraph text", "page": 1, "bbox": [0,0,1,1]},
]
check("No TOC in plain text", detect_toc_pages(no_toc) == [])
check("Empty input", detect_toc_pages([]) == [])

# ── detect_page_types ──────────────────────────────────────
print("\ndetect_page_types")
# Test with explicit TOC range to verify body_start logic
simple_blocks = [
    {"id": 0, "type": "title", "content": "Cover Title", "page": 1, "bbox": [0.3, 0.3, 0.7, 0.4], "level": 1},
    {"id": 1, "type": "text", "content": "ISBN 978-7-111 data 图书在版编目", "page": 2, "bbox": [0,0,1,1], "level": -1},
    {"id": 2, "type": "text", "content": "第1章 概述 …… 25", "page": 3, "bbox": [0,0,1,1], "level": -1},
    {"id": 3, "type": "text", "content": "Normal body text", "page": 5, "bbox": [0,0,1,1], "level": -1},
]
# Provide TOC range: pages 3-4 are TOC
from page_type_detect import TocRange
types = detect_page_types(simple_blocks, [TocRange(start_page=3, end_page=4)])
check("Copyright with ISBN", types.get(2) == PAGE_TYPE_COPYRIGHT, f"got {types.get(2)}")
check("Body after TOC", types.get(5) == PAGE_TYPE_BODY, f"got {types.get(5)}")

# ── extract_toc_entries_from_blocks ─────────────────────────
print("\nextract_toc_entries_from_blocks")
toc_blocks = [
    {"id": 0, "type": "text", "content": "第1章 液压理论 …… 25\n1.1 流体力学 …… 30\n1.2 介质 …… 35", "page": 1, "bbox": [0,0,1,1], "page_type": PAGE_TYPE_TOC, "level": -1},
    {"id": 1, "type": "text", "content": "垃圾 碎片", "page": 1, "bbox": [0,0,1,1], "page_type": PAGE_TYPE_TOC, "level": -1},
]
entries = extract_toc_entries_from_blocks(toc_blocks)
check("Correct entry count", len(entries) >= 2, f"got {len(entries)}")
check("First entry title", entries[0]["title"] == "第1章 液压理论")
check("First entry page", entries[0]["page"] == 25)
check("Garbage filtered", all(len(e["title"]) >= 4 for e in entries))

# R25-C: front-TOC listing pages glue 2-3 entries on one physical line;
# the extractor must emit every tail entry, not just the first match.
glue_blocks = [
    {"id": 0, "type": "text",
     "content": "18. 3. 2 铂及铂合金板和带………………… 917 18. 3. 3 铂及铂合金箔……………………… 918",
     "page": 11, "bbox": [0, 0, 1, 1], "page_type": PAGE_TYPE_TOC, "level": -1},
    {"id": 1, "type": "text",
     "content": "12. 5 镁及镁合金板带材……………………… 789 12. 5. 1 镁及镁合金板……………………… 789 12. 5. 2 镁及镁合金带……………………… 789",
     "page": 10, "bbox": [0, 0, 1, 1], "page_type": PAGE_TYPE_TOC, "level": -1},
]
glue_entries = extract_toc_entries_from_blocks(glue_blocks)
_gt = [e["title"] for e in glue_entries]
check("Glued 2-entry line emits tail", any(t.replace(" ", "").startswith("18.3.3") for t in _gt),
      f"got {_gt}")
check("Glued 3-entry line emits both tails",
      any(t.replace(" ", "").startswith("12.5.1") for t in _gt)
      and any(t.replace(" ", "").startswith("12.5.2") for t in _gt),
      f"got {_gt}")
check("Glued entries carry their printed page",
      all(e["page"] in (789, 917, 918) for e in glue_entries), f"got {_gt}")
# A single-entry line must return byte-identically to the pre-split extractor.
single_entries = extract_toc_entries_from_blocks([glue_blocks[0] | {
    "content": "18. 3. 2 铂及铂合金板和带………………… 917"}])
check("Single-entry line unchanged", len(single_entries) == 1
      and single_entries[0]["title"].replace(" ", "").startswith("18.3.2"),
      f"got {single_entries}")

# 章/节/一、 book TOC: the Chinese-ordinal third level must survive extraction
cn_toc_blocks = [
    {"id": 0, "type": "text",
     "content": "第一章 出版与出版学知识体系 …… 12\n第一节 出版的内涵、属性与功能 …… 12\n一、出版的内涵 …… 13\n二、出版的属性 …… 15",
     "page": 1, "bbox": [0, 0, 1, 1], "page_type": PAGE_TYPE_TOC, "level": -1},
]
cn_entries = extract_toc_entries_from_blocks(cn_toc_blocks)
check("Chinese ordinal entries kept", len(cn_entries) == 4, f"got {len(cn_entries)}")
check("Chinese ordinal title", any(e["title"] == "一、出版的内涵" for e in cn_entries),
      f"got {[e['title'] for e in cn_entries]}")
check("Chinese ordinal page", any(e["title"] == "二、出版的属性" and e["page"] == 15
                                  for e in cn_entries))

# 章/节/一、/（一） four-level TOC: the parenthesized Chinese ordinal must be
# kept and ranked below the bare 一、 style by the numbering-scheme discovery.
cn4_blocks = [
    {"id": 0, "type": "text",
     "content": ("第一章 出版与出版学知识体系 …… 12\n第一节 出版的内涵、属性与功能 …… 12\n"
                 "一、出版的内涵 …… 13\n（一）内涵的界定 …… 13\n（二）内涵的演进 …… 14\n"
                 "二、出版的属性 …… 15\n（一）商品属性 …… 15"),
     "page": 1, "bbox": [0, 0, 1, 1], "page_type": PAGE_TYPE_TOC, "level": -1},
]
cn4_entries = extract_toc_entries_from_blocks(cn4_blocks)
check("Paren ordinal entries kept", len(cn4_entries) == 7, f"got {len(cn4_entries)}")
_lv = {e["title"]: e["level"] for e in cn4_entries}
check("Paren ordinal page", _lv.get("（一）内涵的界定") is not None
      and any(e["title"] == "（二）内涵的演进" and e["page"] == 14 for e in cn4_entries))
check("Paren ordinal below cnnum",
      _lv.get("（一）内涵的界定", 0) > _lv.get("一、出版的内涵", 99) > 0,
      f"got {[(e['title'], e['level']) for e in cn4_entries]}")

# R2: a bare numbered 卷/编 header ("第一卷", page=0) is a numbered section
# title, not a location sub-header — its level must come from the numbering
# model, never from the location heuristic (威海市志卷题头误标 is_location).
r2_blocks = [
    {"id": 0, "type": "title", "content": "第一卷", "page": 1, "bbox": [0, 0, 1, 1], "page_type": PAGE_TYPE_TOC, "level": -1},
    {"id": 1, "type": "text", "content": "第一章 建置区划 …… 12", "page": 1, "bbox": [0, 0, 1, 1], "page_type": PAGE_TYPE_TOC, "level": -1},
]
r2_entries = extract_toc_entries_from_blocks(r2_blocks)
_juan_e = next((e for e in r2_entries if e["title"] == "第一卷"), None)
check("Numbered 卷 header never location", _juan_e is not None
      and not _juan_e.get("is_location")
      and _juan_e.get("level_source") != "location_subheader",
      f"got {_juan_e}")
# Unit level: city names stay locations, numbered headers never are.
from page_type_detect.toc_entries import _is_location_subheader
_self = {"title": "北京", "page": 0}
_follow = [_self, {"title": "第一章 建置区划", "page": 12}]
check("R2 rejects numbered section headers",
      not _is_location_subheader("第一卷", {"page": 0}, _follow, 0)
      and not _is_location_subheader("第三编", {"page": 0}, _follow, 0))
check("Bare city name still location",
      _is_location_subheader("北京", _self, _follow, 0))

# ── _validate_toc_levels (回归检验) ─────────────────────────
print("\n_validate_toc_levels")

# L1: level=1 标题过长且非双语 → 升级为 level=2（实际上是文章）
entries_l1 = [
    {"title": "印象 Impression", "level": 1, "page": 10},
    {"title": "京沪高铁，让旅客出行更美好，连接两座城市", "level": 1, "page": 10},  # 长标题非双语(21字)
    {"title": "铁路客票，便民惠旅新升级", "level": 2, "page": 12},
]
_validate_toc_levels(entries_l1)
check("L1 长标题非双语升级", entries_l1[1]["level"] == 2, f"got {entries_l1[1]['level']}")
check("L1 双语短标题保持", entries_l1[0]["level"] == 1, f"got {entries_l1[0]['level']}")

# L2: level=1 标题长度远超同level中位数 → 升级为 level=2
entries_l2 = [
    {"title": "专题 Feature", "level": 1, "page": 22},       # 11字
    {"title": "畅游 Journey", "level": 1, "page": 48},       # 11字
    {"title": "风物Items", "level": 1, "page": 88},          # 8字
    {"title": "这是一个非常长的栏目标题远超正常长度", "level": 1, "page": 50},  # 20字
    {"title": "文章一", "level": 2, "page": 22},
]
_validate_toc_levels(entries_l2)
check("L2 超长标题升级", entries_l2[3]["level"] == 2, f"got {entries_l2[3]['level']}")
check("L2 正常标题保持", entries_l2[0]["level"] == 1, f"got {entries_l2[0]['level']}")

# L3: level=2 双语短标题且有≥2子条目 → 降级为 level=1（实际上是栏目）
entries_l3 = [
    {"title": "印象 Impression", "level": 2, "page": 10},  # 双语短标题
    {"title": "京沪高铁", "level": 2, "page": 10},
    {"title": "铁路客票", "level": 2, "page": 12},
    {"title": "专题 Feature", "level": 2, "page": 22},  # 双语短标题
    {"title": "北京老舍", "level": 2, "page": 22},
    {"title": "曲阜文脉", "level": 2, "page": 25},
]
_validate_toc_levels(entries_l3)
check("L3 双语短标题降级", entries_l3[0]["level"] == 1, f"got {entries_l3[0]['level']}")
check("L3 第二个双语标题降级", entries_l3[3]["level"] == 1, f"got {entries_l3[3]['level']}")
check("L3 普通文章保持", entries_l3[1]["level"] == 2, f"got {entries_l3[1]['level']}")

# L4: 连续3+个 level=1（异常密集的栏目）→ 升级中间项为 level=2
entries_l4 = [
    {"title": "A", "level": 1, "page": 0},
    {"title": "B", "level": 1, "page": 0},
    {"title": "C", "level": 1, "page": 0},
    {"title": "D", "level": 1, "page": 0},
    {"title": "文章", "level": 2, "page": 10},
]
_validate_toc_levels(entries_l4)
check("L4 保留第一个", entries_l4[0]["level"] == 1, f"got {entries_l4[0]['level']}")
check("L4 升级中间项", entries_l4[1]["level"] == 2, f"got {entries_l4[1]['level']}")
check("L4 升级中间项", entries_l4[2]["level"] == 2, f"got {entries_l4[2]['level']}")
check("L4 保留最后一个", entries_l4[3]["level"] == 1, f"got {entries_l4[3]['level']}")

# L5: level=1 孤立（无子条目）→ 升级为 level=2（实际上是文章）
entries_l5 = [
    {"title": "孤立栏目", "level": 1, "page": 10},  # 后面无子条目
    {"title": "正常栏目 Feature", "level": 1, "page": 20},  # 双语+有子条目
    {"title": "文章一", "level": 2, "page": 20},
    {"title": "文章二", "level": 2, "page": 22},
]
_validate_toc_levels(entries_l5)
check("L5 孤立非双语升级", entries_l5[0]["level"] == 2, f"got {entries_l5[0]['level']}")
check("L5 有子条目保持", entries_l5[1]["level"] == 1, f"got {entries_l5[1]['level']}")

# 空输入
_validate_toc_levels([])
check("空输入不报错", True)


# ── Summary ──────────────────────────────────────────────────
print(f"\n{'='*50}")
print(f"  {PASS} passed, {FAIL} failed, {PASS+FAIL} total")


def test_script_checks_passed():
    """The checks above run at import; surface any failure to pytest."""
    assert FAIL == 0, f"{FAIL} check(s) failed - see the printed output above"


if __name__ == "__main__":
    if FAIL > 0:
        print(f"  FAILURES: {FAIL}")
        sys.exit(1)
