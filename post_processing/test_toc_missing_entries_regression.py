#!/usr/bin/env python3
"""Regression tests for missing TOC entries (T/CADPA standard document).

Three defects are covered:

1. 前言 (foreword) was lost through three compounding issues:
   a. link_toc_to_body skipped it (2-char unnumbered title < 4-char floor),
   b. the garbage cleaner then deleted the unlinked short entry,
   c. its roman-numeral page (II) made the next entry's page (1) look like a
      reversal outlier / low-confidence entry.

2. "3.2" (a bare numbered heading whose term name was lost in extraction)
   was dropped by the length rule in _is_excluded_title during promotion.

3. "8.2.4 样式及应用数据" was dropped by the per-page density limit
   (MAX_TOC_ENTRIES_PER_PAGE=3) even though it is a legitimate numbered
   subsection.
"""

import sys, os

sys.path.insert(0, os.path.dirname(__file__))

from get_json_tree import (
    link_toc_to_body,
    _is_garbage_toc_entry,
    _is_bare_numbered_heading,
    promote_body_to_toc,
)
from page_type_detect import (
    _page_system_of,
    _sanitize_page_numbers,
    _score_toc_entries,
)

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  PASS  {name}")
    else: FAIL += 1; print(f"  FAIL  {name}  {detail}")


def _tnode(nid, title, level, page, block_id):
    return {
        "type": "text", "title": title, "level": level,
        "location": [{"page": page, "bbox": [0.1, 0.1, 0.9, 0.2]}],
        "node_id": nid, "block_ids": [block_id], "children": [],
    }

def _tentry(title, level, page, block_id):
    return {
        "title": title, "origin": title, "level": level, "page": page,
        "content_page": page, "block_index": block_id, "source": "original",
        "linked_body_title": title, "linked_body_page": page,
        "linked_score": 1.0, "page_reliable": True, "numbering": None,
    }


# ── 1a. 前言 links by exact match despite being short ─────────
print("\nstructural heading linking (前言)")

_tree_fw = {"type": "root", "title": "T/CADPA", "children": [
    _tnode("f1", "前言", 1, 3, 5),
    _tnode("f2", "1 范围", 1, 4, 1),
]}
linked = link_toc_to_body(
    _tree_fw,
    [{"title": "前言", "level": 1, "page": 2, "source": "original"}],
)
check("前言 TOC entry links to 前言 body node",
      linked[0].get("linked_body_title") == "前言"
      and linked[0].get("linked_score", 0) >= 0.7,
      f"linked={linked[0].get('linked_body_title')} score={linked[0].get('linked_score')}")

# Unlinked short structural headings are never garbage.
check("unlinked 前言 is not garbage",
      _is_garbage_toc_entry({"title": "前言", "linked_score": None, "source": "original"}) is False)
check("unlinked 参考文献 is not garbage",
      _is_garbage_toc_entry({"title": "参考文献", "linked_score": None, "source": "original"}) is False)
# Non-structural short unlinked titles are still garbage.
check("unlinked short non-structural title still garbage",
      _is_garbage_toc_entry({"title": "某某", "linked_score": None, "source": "original"}) is True)


# ── 1b. Roman-numeral page system ─────────────────────────────
print("\nroman numeral page system")

check("前言 .... II detected as roman",
      _page_system_of("前言 .... II") == "roman",
      _page_system_of("前言 .... II"))
check("1 范围 .... 1 detected as arabic",
      _page_system_of("1 范围 .... 1") == "arabic")
check("10 互感器 …… (32) detected as arabic",
      _page_system_of("10 互感器 …… (32)") == "arabic")

# A roman→arabic boundary must not zero the first arabic page.
_san = _sanitize_page_numbers([
    {"title": "前言", "page": 2, "page_system": "roman"},
    {"title": "1 范围", "page": 1, "page_system": "arabic"},
    {"title": "2 规范性引用文件", "page": 1, "page_system": "arabic"},
    {"title": "3 术语和定义", "page": 4, "page_system": "arabic"},
])
check("1 范围 keeps page 1 after roman 前言 (no reversal zeroing)",
      _san[1]["page"] == 1 and _san[1].get("page_reliable", True) is True,
      f"page={_san[1]['page']} reliable={_san[1].get('page_reliable')}")

# Confidence: the page_order signal is skipped at the boundary, so "1 范围"
# scores (numbering 1.0 + continuity 0.3 + title 1.0)/3 = 0.767 instead of
# the old (1.0 + 0.3 + 0.0 + 1.0)/4 = 0.575.
_scored = [
    {"title": "前言", "page": 2, "page_system": "roman", "numbering": None},
    {"title": "1 范围", "page": 1, "page_system": "arabic", "numbering": "1"},
]
_score_toc_entries(_scored)
check("1 范围 confidence >= 0.75 at roman/arabic boundary",
      _scored[1]["confidence"] >= 0.75,
      f"conf={_scored[1]['confidence']}")

# Within one system, a real reversal is still penalized.
_scored2 = [
    {"title": "1 范围", "page": 10, "page_system": "arabic", "numbering": "1"},
    {"title": "2 规范性引用文件", "page": 3, "page_system": "arabic", "numbering": "2"},
]
_score_toc_entries(_scored2)
check("same-system page drop still penalized",
      _scored2[1]["confidence"] < 0.75,
      f"conf={_scored2[1]['confidence']}")


# ── 2. Bare numbered heading ("3.2") ─────────────────────────
print("\nbare numbered heading promotion (3.2)")

_bn32 = {"title": "3.2", "level": 2, "page": 4, "block_ids": [16], "bbox": None}
_toc3 = [{"title": "3.1 科技图书 science book", "level": 2, "page": 4, "source": "toc_supplement"}]

check("3.2 with known sibling 3.1 is a bare numbered heading",
      _is_bare_numbered_heading(_bn32, _toc3, []) is True)
check("3.2 with no known siblings is NOT",
      _is_bare_numbered_heading(_bn32, [], []) is False)
check("3.2 术语 (has descriptor) is NOT bare",
      _is_bare_numbered_heading(
          {"title": "3.2 术语", "level": 2, "page": 4, "block_ids": [16], "bbox": None},
          _toc3, []) is False)
check("bare single-level 10 is NOT (too risky)",
      _is_bare_numbered_heading(
          {"title": "10", "level": 1, "page": 9, "block_ids": [30], "bbox": None},
          [{"title": "9 封装与命名", "level": 1, "page": 8}], []) is False)
check("8.2.4 with known sibling 8.2.3 is a bare numbered heading",
      _is_bare_numbered_heading(
          {"title": "8.2.4", "level": 3, "page": 8, "block_ids": [40], "bbox": None},
          [], [{"title": "8.2.3 图像数据", "level": 3, "page": 8, "source": "toc_extension"}]) is True)


# End-to-end: promote_body_to_toc must promote 3.2 alongside 3.1/3.3/3.4.
_tree3 = {"type": "root", "title": "T/CADPA", "children": [
    _tnode("n1", "1 范围", 1, 4, 1),
    _tnode("n2", "2 规范性引用文件", 1, 4, 2),
    _tnode("n3", "3 术语和定义", 1, 4, 3),
    _tnode("n4", "3.1 科技图书 science book", 2, 4, 15),
    _tnode("n5", "3.2", 2, 4, 16),
    _tnode("n6", "3.3 交互 interaction", 2, 4, 17),
    _tnode("n7", "3.4 电子书 ebook", 2, 4, 18),
    _tnode("n8", "4 应用场景", 1, 4, 8),
    _tnode("n9", "5 遴选原则", 1, 4, 9),
    _tnode("n10", "6 内容对象的要求", 1, 5, 10),
    _tnode("n11", "6.1 一般要求", 2, 5, 11),
]}
_toc3_full = [
    _tentry("1 范围", 1, 4, 1),
    _tentry("2 规范性引用文件", 1, 4, 2),
    _tentry("3 术语和定义", 1, 4, 3),
    _tentry("4 应用场景", 1, 4, 8),
    _tentry("5 遴选原则", 1, 4, 9),
    _tentry("6 内容对象的要求", 1, 5, 10),
    _tentry("6.1 一般要求", 2, 5, 11),
]
_promoted3 = promote_body_to_toc(_tree3, _toc3_full)
_promoted3_titles = [e["title"] for e in _promoted3]
check("3.2 promoted alongside 3.1/3.3/3.4",
      "3.2" in _promoted3_titles, _promoted3_titles)
check("3.1/3.3/3.4 still promoted",
      all(t in _promoted3_titles for t in
          ("3.1 科技图书 science book", "3.3 交互 interaction", "3.4 电子书 ebook")),
      _promoted3_titles)
_e32 = next((e for e in _promoted3 if e["title"] == "3.2"), None)
check("3.2 promoted at level 2",
      _e32 is not None and _e32["level"] == 2,
      f"{_e32}")


# ── 3. Density limit must not cut numbered subsections ───────
print("\ndensity limit exemption (8.2.1–8.2.4 on one page)")

_tree8 = {"type": "root", "title": "T/CADPA", "children": [
    _tnode("m1", "8 规格及数据", 1, 7, 30),
    _tnode("m2", "8.1 技术规格", 2, 8, 31),
    _tnode("m3", "8.2 数据", 2, 8, 32),
    _tnode("m4", "8.2.1 元数据", 3, 8, 33),
    _tnode("m5", "8.2.2 页面数据", 3, 8, 34),
    _tnode("m6", "8.2.3 图像数据", 3, 8, 35),
    _tnode("m7", "8.2.4 样式及应用数据", 3, 8, 36),
    _tnode("m8", "9 封装与命名", 1, 8, 37),
]}
_toc8 = [
    _tentry("8 规格及数据", 1, 7, 30),
    _tentry("8.1 技术规格", 2, 8, 31),
    _tentry("8.2 数据", 2, 8, 32),
    _tentry("9 封装与命名", 1, 8, 37),
]
_promoted8 = promote_body_to_toc(_tree8, _toc8)
_promoted8_titles = [e["title"] for e in _promoted8]
check("all four 8.2.x subsections promoted (density limit exempt)",
      all(t in _promoted8_titles for t in
          ("8.2.1 元数据", "8.2.2 页面数据", "8.2.3 图像数据", "8.2.4 样式及应用数据")),
      _promoted8_titles)
_e824 = next((e for e in _promoted8 if e["title"] == "8.2.4 样式及应用数据"), None)
check("8.2.4 nested under 8.2 数据 at level 3",
      _e824 is not None and _e824["level"] == 3
      and _e824.get("parent_title") == "8.2 数据",
      f"{_e824}")

# Unnumbered candidates are still capped by the density limit.
_tree_d = {"type": "root", "title": "T/CADPA", "children": [
    _tnode("d1", "8 规格及数据", 1, 7, 30),
    _tnode("d2", "8.2 数据", 2, 8, 32),
    _tnode("d3", "元数据说明", 3, 8, 33),
    _tnode("d4", "页面数据说明", 3, 8, 34),
    _tnode("d5", "图像数据说明", 3, 8, 35),
    _tnode("d6", "样式数据说明", 3, 8, 36),
]}
_promoted_d = promote_body_to_toc(_tree_d, _toc8)
_promoted_d_titles = [e["title"] for e in _promoted_d]
check("unnumbered candidates still capped at 3 per page",
      sum(1 for t in _promoted_d_titles if t.endswith("说明")) <= 3,
      _promoted_d_titles)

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
