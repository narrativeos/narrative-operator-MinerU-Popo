#!/usr/bin/env python3
"""Unit tests for link_toc_to_body and related functions in get_json_tree.py."""

import sys, os, json, tempfile
sys.path.insert(0, os.path.dirname(__file__))

from get_json_tree import (
    _normalize_title,
    _lcs_ratio,
    _collect_body_titles,
    link_toc_to_body,
    correct_levels_by_toc,
    rebalance_tree,
    _correct_mislinked_chapters,
)

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  PASS  {name}")
    else: FAIL += 1; print(f"  FAIL  {name}  {detail}")

# ── _normalize_title ─────────────────────────────────────────
print("\n_normalize_title")
check("Remove spaces", _normalize_title("第 1 章  液压  理论") == "第1章液压理论")
check("Remove punctuation", _normalize_title("1.1.1, 流体力学；概述") == "111流体力学概述")
check("Preserve Chinese", _normalize_title("液压技术基础") == "液压技术基础")
check("Empty string", _normalize_title("") == "")

# ── _lcs_ratio ──────────────────────────────────────────────
print("\n_lcs_ratio")
check("Exact match", _lcs_ratio("abc", "abc") == 1.0)
check("No match", _lcs_ratio("abc", "xyz") == 0.0)
check("Partial match", _lcs_ratio("abc", "abx") == 2/3)
check("Empty strings", _lcs_ratio("", "abc") == 0.0)
check("Chinese exact", _lcs_ratio("液压技术", "液压技术") == 1.0)
check("Chinese partial", _lcs_ratio("液压技术基础", "液压理论") > 0.3)

# ── _collect_body_titles ────────────────────────────────────
print("\n_collect_body_titles")
tree = {
    "type": "root", "level": 0, "children": [
        {"type": "text", "title": "第1章 概述", "level": 4, "location": [{"page": 25, "bbox": [0,0,1,1]}], "block_ids": [1], "children": []},
        {"type": "text", "title": "", "level": -1, "location": [], "block_ids": [], "children": [
            {"type": "text", "title": "1.1 流体力学", "level": 5, "location": [{"page": 28, "bbox": [0,0,1,1]}], "block_ids": [2], "children": []},
        ]},
        {"type": "image", "title": "", "level": -1, "location": [{"page": 30}], "block_ids": [3], "children": []},
    ]
}
titles = _collect_body_titles(tree)
check("Title count", len(titles) == 2, f"got {len(titles)}")
check("First title", titles[0]["title"] == "第1章 概述" and titles[0]["page"] == 25)
check("Nested title", titles[1]["title"] == "1.1 流体力学" and titles[1]["page"] == 28)

# ── link_toc_to_body ────────────────────────────────────────
print("\nlink_toc_to_body")
toc_entries = [
    {"title": "第1章 概述", "level": 4, "page": 25},
    {"title": "1.1 流体力学", "level": 5, "page": 28},
    {"title": "第2章 不存在", "level": 4, "page": 50},
    {"title": "ab", "level": 5, "page": 0},  # too short, should be skipped
]
result = link_toc_to_body(tree, toc_entries)
check("Result count", len(result) == 4)
check("Exact match linked", result[0]["linked_body_title"] == "第1章 概述")
check("Exact match score", result[0]["linked_score"] >= 1.0)
check("Nested match linked", result[1]["linked_body_title"] == "1.1 流体力学")
check("No match", result[2]["linked_body_title"] is None)
check("Short skipped", result[3]["linked_body_title"] is None)  # too short

# Test with normalized matching (Chinese: 第1章 vs 第 1章)
tree2 = {
    "type": "root", "level": 0, "children": [
        {"type": "text", "title": "第 1章 液压理论与工作介质基础", "level": 1,
         "location": [{"page": 25}], "block_ids": [1], "children": []},
    ]
}
toc2 = [{"title": "第1章 液压理论与工作介质", "level": 4, "page": 25}]
result2 = link_toc_to_body(tree2, toc2)
check("Normalized match (spaces)", result2[0]["linked_body_title"] is not None,
      f"got {result2[0].get('linked_body_title')}")
check("Normalized score", result2[0].get("linked_score", 0) > 0.7,
      f"score={result2[0].get('linked_score')}")

# Empty tree
check("Empty tree", link_toc_to_body({"type": "root", "level": 0, "children": []}, toc_entries) == toc_entries)

# ── Regression: back-matter duplicate chapter list (修订说明) ──
# Chinese standards repeat the full chapter list verbatim in the back matter.
# The real chapter (VLM level 0, early page) must win over the back-matter
# copy (level 2, later page) even though both are exact matches.  This was the
# root cause of all clause entries collapsing onto "1 总则": the real chapters
# were hidden by the old `level > 0` filter, so the linker picked the back-matter
# duplicates, producing a ~104 page offset that clamped every clause page to 1.
print("\nlink_toc_to_body: back-matter duplicate (regression)")
dup_tree = {
    "type": "root", "level": 0, "children": [
        # Real chapter: VLM labelled it level 0, early in the document
        {"type": "text", "title": "5 直流电机", "level": 0,
         "location": [{"page": 27}], "block_ids": [1], "children": []},
        {"type": "text", "title": "5.0.1 试验项目", "level": 3,
         "location": [{"page": 27}], "block_ids": [2], "children": []},
        # Back-matter duplicate chapter list (修订说明), later in the document
        {"type": "text", "title": "修 订 说 明", "level": 1,
         "location": [{"page": 104}], "block_ids": [3], "children": [
             {"type": "text", "title": "5 直流电机", "level": 2,
              "location": [{"page": 118}], "block_ids": [4], "children": []},
         ]},
    ]
}
dup_toc = [{"title": "5 直流电机", "level": 1, "page": 16}]
dup_result = link_toc_to_body(dup_tree, dup_toc)
check("Back-matter dup: links to real chapter (pg 27, not 118)",
      dup_result[0]["linked_body_page"] == 27,
      f"got {dup_result[0].get('linked_body_page')}")
check("Back-matter dup: exact score", dup_result[0]["linked_score"] == 1.0)

# Level-0 title nodes must be collected as link candidates.
dup_titles = _collect_body_titles(dup_tree)
check("Level-0 chapter is a candidate", dup_titles and any(t["level"] == 0 for t in dup_titles),
      f"levels={[t['level'] for t in dup_titles]}")

# ── _correct_mislinked_chapters ─────────────────────────────
print("\n_correct_mislinked_chapters")
# 套管 scenario: ch 15 linked to its back-matter duplicate (PDF 153) while its
# clauses sit at PDF 59.  ch 14 is correctly linked (heading PDF 57, first
# clause PDF 57) and must be left untouched.
# All linked_body_page values are now PDF pages (normalized by _normalize_toc_pages).
corr_entries = [
    {"source": "original", "level": 1, "numbering": "14 ", "title": "14 隔离开关",
     "linked_body_page": 57, "node_ids": ["n14"]},
    {"source": "clause", "level": 2, "numbering": "14.0.1", "linked_body_page": 57},
    {"source": "original", "level": 1, "numbering": "15 ", "title": "15 套 管",
     "linked_body_page": 153, "node_ids": ["n15_back"]},
    {"source": "clause", "level": 2, "numbering": "15.0.1", "linked_body_page": 59},
    {"source": "clause", "level": 2, "numbering": "15.0.2", "linked_body_page": 59},
]
_correct_mislinked_chapters(corr_entries, 11)
check("Mislinked ch relinked to first clause (153 -> 59)",
      corr_entries[2]["linked_body_page"] == 59,
      f"got {corr_entries[2].get('linked_body_page')}")
check("Mislinked ch page updated", corr_entries[2].get("page") == 59)
check("Mislinked ch node_ids cleared", corr_entries[2]["node_ids"] == [])
check("Mislinked ch flagged", corr_entries[2].get("toc_link_corrected") is True)
check("Correctly-linked ch untouched (57)",
      corr_entries[0]["linked_body_page"] == 57 and "toc_link_corrected" not in corr_entries[0])

# ── Numbering-assisted matching (word-order differences) ──────
# Source documents sometimes reorder words between the TOC and the body
# heading (e.g. TOC "4 验收流程及要求" vs body "4 验收要求及流程").  The raw
# LCS (0.625) is below the 0.70 threshold, so without numbering assistance the
# link breaks and the chapter's VLM level is never corrected.  With the same
# numeric numbering, the match must succeed and drive level correction.
print("\nnumbering-assisted matching (word-order differences)")
def _mk_text(title, level, page):
    return {"type": "text", "title": title, "level": level, "content": title,
            "location": [{"page": page, "bbox": [0.1, 0.1, 0.9, 0.2]}],
            "block_ids": [], "children": []}

# ch3(L1) wrongly contains ch4(L2, VLM mislabel) — the Q/GDW 11651 failure mode
_nw_tree = {"type": "root", "title": "Q/GDW 11651.1", "level": -1, "children": [
    _mk_text("3 术语和定义", 1, 6),
    _mk_text("5 验收工作记录", 1, 8),
]}
_nw_tree["children"][0]["children"] = [
    _mk_text("3.1", 2, 6), _mk_text("3.2", 2, 6),
    _mk_text("4 验收要求及流程", 2, 6),
]
_nw_tree["children"][0]["children"][2]["children"] = [
    _mk_text("4.1 验收对象", 2, 6), _mk_text("4.2 验收方法", 2, 6),
]
_nw_toc = [
    {"title": "3 术语和定义", "level": 1, "page": 6, "source": "original"},
    {"title": "4 验收流程及要求", "level": 1, "page": 6, "source": "original"},
    {"title": "4.1 验收对象", "level": 2, "page": 6, "source": "original"},
    {"title": "5 验收工作记录", "level": 1, "page": 8, "source": "original"},
]
_nw_linked = link_toc_to_body(_nw_tree, _nw_toc)
_nw_e4 = [e for e in _nw_linked if e["title"] == "4 验收流程及要求"][0]
check("word-order: ch4 links to body", _nw_e4.get("linked_body_title") == "4 验收要求及流程",
      _nw_e4.get("linked_body_title"))
check("word-order: link score drives level correction (>=0.85)",
      (_nw_e4.get("linked_score") or 0) >= 0.85, _nw_e4.get("linked_score"))
correct_levels_by_toc(_nw_tree, _nw_linked)
rebalance_tree(_nw_tree)
def _find(n, t):
    if (n.get("title") or "") == t: return n
    for c in n.get("children", []):
        r = _find(c, t)
        if r: return r
    return None
_nw_ch4 = _find(_nw_tree, "4 验收要求及流程")
check("word-order: ch4 level corrected to 1", _nw_ch4.get("level") == 1, _nw_ch4.get("level"))
check("word-order: ch4 promoted to top level",
      "4 验收要求及流程" in [c.get("title") for c in _nw_tree["children"]],
      [c.get("title") for c in _nw_tree["children"]])
# Negative: same numbering but very different text must NOT link
_nw_neg = {"type": "root", "title": "r", "level": -1,
           "children": [_mk_text("4 主要工作过程", 1, 52)]}
_nw_neg_linked = link_toc_to_body(_nw_neg, [
    {"title": "4 验收流程及要求", "level": 1, "page": 6, "source": "original"}])
check("word-order: different text with same number not linked",
      _nw_neg_linked[0].get("linked_body_title") is None,
      _nw_neg_linked[0].get("linked_body_title"))

# ── TOC sort key: document order within a page ──────────────────
# Regression for Q/GDW 11651: same-page entries were sorted by (page, level),
# which placed the level-1 "5 验收工作记录" before the level-2 "4.8/4.9/4.10"
# even though they appear later in the document.  Numbered entries must sort
# by their numeric numbering; unnumbered entries (appendices) follow.
print("\ntoc sort key (document order within a page)")
from get_json_tree import _toc_sort_key
_p6 = [
    {"title": "5 验收工作记录", "level": 1, "page": 8},
    {"title": "4.8 验收记录", "level": 2, "page": 8},
    {"title": "4.9 验收结论", "level": 2, "page": 8},
    {"title": "4.10 验收资料", "level": 2, "page": 8},
    {"title": "3 术语和定义", "level": 1, "page": 6},
    {"title": "附录A 设备清单", "level": 1, "page": 8},
]
_p6.sort(key=_toc_sort_key)
_p6_order = [e["title"] for e in _p6]
check("same-page numbered entries in numeric order",
      _p6_order == ["3 术语和定义", "4.8 验收记录", "4.9 验收结论",
                    "4.10 验收资料", "5 验收工作记录", "附录A 设备清单"],
      _p6_order)
check("4.10 sorts after 4.9 (numeric, not lexicographic)",
      _p6_order.index("4.10 验收资料") > _p6_order.index("4.9 验收结论"),
      _p6_order)
check("unnumbered appendix follows numbered on same page",
      _p6_order.index("附录A 设备清单") > _p6_order.index("5 验收工作记录"),
      _p6_order)

# ── Summary ──────────────────────────────────────────────────
print(f"\n{'='*50}")
print(f"  {PASS} passed, {FAIL} failed, {PASS+FAIL} total")
if FAIL > 0:
    print(f"  FAILURES: {FAIL}")
    sys.exit(1)
