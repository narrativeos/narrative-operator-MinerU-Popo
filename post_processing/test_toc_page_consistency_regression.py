#!/usr/bin/env python3
"""Regression tests for TOC page-number consistency (T/CADPA standard).

Three defects are covered:

1. The unnumbered extraction path (前言/参考文献/附录 lines without a
   leading section prefix) created entries without a ``content_page``
   field, unlike the numbered path.

2. ``content_page`` had mixed coordinate systems: original entries carried
   the printed page (from the TOC) while promoted entries carried the PDF
   page.  ``_normalize_toc_pages`` now unifies it to the printed page for
   all entries (promoted entries get an offset-derived estimate).

3. ``page_range`` was computed as "next entry's page - 1", which truncated
   cross-page sections (section 6 starting on p5 with subsections 6.8/6.9
   on p6 got [5, 5] instead of [5, 6]).  Ranges now span to the last page
   any descendant reaches.
"""

import sys, os

sys.path.insert(0, os.path.dirname(__file__))

from page_type_detect import (
    PAGE_TYPE_TOC,
    extract_toc_entries_from_blocks,
)
from get_json_tree import (
    _normalize_toc_pages,
    _compute_page_ranges,
    _max_body_page,
)

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  PASS  {name}")
    else: FAIL += 1; print(f"  FAIL  {name}  {detail}")


# ── 1. content_page in the unnumbered extraction path ─────────
print("\nunnumbered extraction path carries content_page")

_blocks = [
    {"id": 1, "type": "text", "page": 7, "page_type": PAGE_TYPE_TOC,
     "content": "参考文献 …… 55\n附录A 交互示例 …… 56",
     "bbox": [0, 0, 100, 50], "level": -1},
]
_extracted = extract_toc_entries_from_blocks(_blocks)
check("unnumbered entries extracted", len(_extracted) >= 2,
      f"got {[e['title'] for e in _extracted]}")
check("every extracted entry has content_page",
      all("content_page" in e for e in _extracted),
      [e["title"] for e in _extracted if "content_page" not in e])
_by_title = {e["title"]: e for e in _extracted}
check("参考文献 content_page == 55 (printed page)",
      _by_title.get("参考文献", {}).get("content_page") == 55,
      _by_title.get("参考文献"))


# ── 2. content_page unified to printed page ───────────────────
print("\ncontent_page unified to printed page (offset 3)")

_entries = [
    # Original linked entries: printed page 1 -> PDF page 4 (offset 3).
    {"title": "1 范围", "level": 1, "page": 1, "content_page": 1,
     "source": "original", "linked_body_page": 4, "linked_score": 1.0},
    {"title": "2 规范性引用文件", "level": 1, "page": 1, "content_page": 1,
     "source": "original", "linked_body_page": 4, "linked_score": 1.0},
    {"title": "3 术语和定义", "level": 1, "page": 1, "content_page": 1,
     "source": "original", "linked_body_page": 4, "linked_score": 1.0},
    # Promoted entries: page/content_page initially both the PDF page.
    {"title": "3.1 科技图书", "level": 2, "page": 4, "content_page": 4,
     "source": "toc_supplement"},
    {"title": "8.2.1 元数据", "level": 3, "page": 8, "content_page": 8,
     "source": "toc_extension"},
]
_offset, _is_double = _normalize_toc_pages(_entries)
check("offset computed as 3", _offset == 3 and not _is_double,
      f"offset={_offset} double={_is_double}")
check("original entry keeps printed content_page",
      _entries[0]["page"] == 4 and _entries[0]["content_page"] == 1,
      f"page={_entries[0]['page']} cp={_entries[0]['content_page']}")
check("promoted 3.1 content_page 4 -> 1 (printed estimate)",
      _entries[3]["page"] == 4 and _entries[3]["content_page"] == 1,
      f"page={_entries[3]['page']} cp={_entries[3]['content_page']}")
check("promoted 8.2.1 content_page 8 -> 5 (printed estimate)",
      _entries[4]["page"] == 8 and _entries[4]["content_page"] == 5,
      f"page={_entries[4]['page']} cp={_entries[4]['content_page']}")
check("all content_pages on the same (printed) coordinate system",
      _entries[3]["content_page"] == _entries[0]["content_page"],
      f"original={_entries[0]['content_page']} promoted={_entries[3]['content_page']}")

# Zero-page promoted entries are left untouched.
_zero = [{"title": "X", "level": 2, "page": 0, "content_page": 0,
          "source": "body_promoted"}]
_normalize_toc_pages(_zero)
check("zero-page promoted entry keeps content_page 0",
      _zero[0]["content_page"] == 0, _zero[0])


# ── 3. page_range spans the subtree ───────────────────────────
print("\npage_range subtree span (cross-page sections)")

_ranges = [
    {"title": "1 范围", "level": 1, "page": 4},
    {"title": "6 内容对象的要求", "level": 1, "page": 5},
    {"title": "6.1 一般要求", "level": 2, "page": 5},
    {"title": "6.7 知识图谱", "level": 2, "page": 5},
    {"title": "6.8 思维导图", "level": 2, "page": 6},
    {"title": "6.9 AR 内容", "level": 2, "page": 6},
    {"title": "7 呈现与交互功能", "level": 1, "page": 6},
    {"title": "7.1 表格", "level": 2, "page": 6},
    {"title": "7.8 AR 内容", "level": 2, "page": 7},
    {"title": "8 规格及数据", "level": 1, "page": 7},
    {"title": "8.2 数据", "level": 2, "page": 8},
    {"title": "参考文献", "level": 1, "page": 10},
]
_compute_page_ranges(_ranges, last_page=10)
_r = {e["title"]: e["page_range"] for e in _ranges}

check("section 6 spans [5,6] (subsections 6.8/6.9 on p6)",
      _r["6 内容对象的要求"] == [5, 6], _r["6 内容对象的要求"])
check("section 7 spans [6,7] (subsection 7.8 on p7)",
      _r["7 呈现与交互功能"] == [6, 7], _r["7 呈现与交互功能"])
check("section 8 spans [7,8] (subsection 8.2 on p8)",
      _r["8 规格及数据"] == [7, 8], _r["8 规格及数据"])
check("leaf 6.8 stays [6,6]", _r["6.8 思维导图"] == [6, 6], _r["6.8 思维导图"])
check("leaf 1 范围 stays [4,4]", _r["1 范围"] == [4, 4], _r["1 范围"])
check("last entry 参考文献 extends to last body page [10,10]",
      _r["参考文献"] == [10, 10], _r["参考文献"])

# Nested span: a section's range includes its grandchildren's pages.
_nested = [
    {"title": "8 规格及数据", "level": 1, "page": 7},
    {"title": "8.2 数据", "level": 2, "page": 8},
    {"title": "8.2.1 元数据", "level": 3, "page": 9},
    {"title": "9 封装与命名", "level": 1, "page": 9},
]
_compute_page_ranges(_nested, last_page=9)
_nr = {e["title"]: e["page_range"] for e in _nested}
check("8.2 spans [8,9] via grandchild 8.2.1",
      _nr["8.2 数据"] == [8, 9], _nr["8.2 数据"])
check("8 spans [7,9] via grandchild 8.2.1",
      _nr["8 规格及数据"] == [7, 9], _nr["8 规格及数据"])

# _max_body_page helper.
_tree = {"type": "root", "title": "t", "children": [
    {"type": "text", "title": "a", "level": 1,
     "location": [{"page": 3, "bbox": [0, 0, 1, 1]}], "children": []},
    {"type": "text", "title": "b", "level": 1,
     "location": [{"page": 7, "bbox": [0, 0, 1, 1]}], "children": []},
]}
check("_max_body_page returns 7", _max_body_page(_tree) == 7,
      _max_body_page(_tree))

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
