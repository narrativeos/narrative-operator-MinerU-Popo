#!/usr/bin/env python3
"""Regression tests for TOC entry ordering and magazine-section level guard.

Real-world case: 《科技图书内容对象交互应用要求》团体标准 (T/CADPA).

Two defects are covered:

1. ``assign_nodes_to_entries`` sorted by ``(is_promoted, page, level)``, which
   broke the TOC order whenever a section spanned pages (e.g. "7.4–7.7" on
   p7 were pushed after "8 规格及数据" on p7; "6.9" L1 came before "6.8" L2
   on the same page) and dumped all promoted entries at the end of the list
   (corrupting their page_range).  Entries must now sort by
   ``(page, numeric numbering)`` via ``_toc_sort_key`` so promoted entries
   interleave at their logical position.

2. ``_is_magazine_section_header`` misclassified the bilingual short title
   "6.9 AR 内容" (Chinese + "AR") as a magazine section header and forced it
   to L1, overriding the numbering-derived level (d:2 → L2).  Multi-level
   dotted numbering must never be treated as a magazine section header.
"""

import sys, os

sys.path.insert(0, os.path.dirname(__file__))

from get_json_tree import assign_nodes_to_entries, _toc_sort_key
from page_type_detect import (
    _is_magazine_section_header,
    _improve_magazine_toc_quality,
)

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  PASS  {name}")
    else: FAIL += 1; print(f"  FAIL  {name}  {detail}")


# ── 1. Magazine section header guard ─────────────────────────
print("\nmagazine section header guard (dotted numbering)")

# Context mimicking the T/CADPA TOC: "6.9 AR 内容" is bilingual + short and is
# followed by several page-numbered entries — under the old feature rules it
# scored 5 (bilingual 2 + short 1 + multiple subs 2) and was forced to L1.
_ctx_entries = [
    {"title": "6.7 知识图谱", "page": 5, "level": 2},
    {"title": "6.9 AR 内容", "page": 6, "level": 2, "level_source": "numbering"},
    {"title": "7 呈现与交互功能", "page": 6, "level": 1},
    {"title": "7.1 表格", "page": 6, "level": 2},
    {"title": "7.2 公式", "page": 6, "level": 2},
    {"title": "7.3 线条图", "page": 6, "level": 2},
]
_i69 = 1
check("6.9 AR 内容 is NOT a magazine section header",
      _is_magazine_section_header(
          _ctx_entries[_i69]["title"], _ctx_entries[_i69], _ctx_entries, _i69) is False)

_ctx2 = [
    {"title": "7.7 思维导图", "page": 7, "level": 2},
    {"title": "7.8 AR 内容", "page": 7, "level": 2, "level_source": "numbering"},
    {"title": "8 规格及数据", "page": 7, "level": 1},
    {"title": "8.1 技术规格", "page": 8, "level": 2},
]
check("7.8 AR 内容 is NOT a magazine section header",
      _is_magazine_section_header(_ctx2[1]["title"], _ctx2[1], _ctx2, 1) is False)

# Technical term with digits glued to letters: not section numbering, so the
# guard must not fire (magazine behavior preserved).
import re as _re
check("2.4GHz 天线设计 not matched by numbering guard",
      _re.match(r"\d+(?:\.\d+)+(?=[\s\u3000\u4e00-\u9fff]|$)", "2.4GHz 天线设计") is None)

# Positive control: a genuine magazine section header (unnumbered, bilingual,
# no page, followed by >= 2 page-numbered entries) is still detected.
_ctx4 = [
    {"title": "印象 Impression", "page": 0, "level": 1},
    {"title": "城市记忆", "page": 10, "level": 2},
    {"title": "老街故事", "page": 11, "level": 2},
    {"title": "寻味 Cuisine", "page": 0, "level": 1},
    {"title": "美食地图", "page": 20, "level": 2},
    {"title": "味觉旅行", "page": 21, "level": 2},
]
check("genuine magazine header 印象 Impression still detected",
      _is_magazine_section_header(_ctx4[0]["title"], _ctx4[0], _ctx4, 0) is True)

# End-to-end: _improve_magazine_toc_quality must not override the
# numbering-derived level of dotted entries.
_quality_entries = [
    {"title": "6.8 思维导图", "page": 6, "level": 2, "level_source": "numbering"},
    {"title": "6.9 AR 内容", "page": 6, "level": 2, "level_source": "numbering"},
    {"title": "7 呈现与交互功能", "page": 6, "level": 1, "level_source": "numbering"},
    {"title": "7.1 表格", "page": 6, "level": 2, "level_source": "numbering"},
    {"title": "7.2 公式", "page": 6, "level": 2, "level_source": "numbering"},
]
_improve_magazine_toc_quality(_quality_entries)
check("6.9 AR 内容 keeps L2 after magazine quality pass",
      _quality_entries[1]["level"] == 2
      and _quality_entries[1]["level_source"] == "numbering",
      f"level={_quality_entries[1]['level']} src={_quality_entries[1].get('level_source')}")
check("7 呈现与交互功能 keeps L1 after magazine quality pass",
      _quality_entries[2]["level"] == 1,
      f"level={_quality_entries[2]['level']}")


# ── 2. Entry ordering in assign_nodes_to_entries ─────────────
print("\nentry ordering (T/CADPA standard, pages span sections)")

def _entry(title, level, page, source="original"):
    return {
        "title": title, "origin": title, "level": level, "page": page,
        "content_page": page, "block_index": 13, "source": source,
        "linked_body_title": title, "linked_body_page": page,
        "linked_score": 1.0, "page_reliable": True,
    }

# Input deliberately shuffled: the sorter must restore document order.
_entries = [
    _entry("7.8 AR 内容", 2, 7),
    _entry("8 规格及数据", 1, 7),
    _entry("6.9 AR 内容", 2, 6),
    _entry("10 扩展原则", 1, 9),
    _entry("1 范围", 1, 4),
    _entry("8.2 数据", 2, 8),
    _entry("6.8 思维导图", 2, 6),
    _entry("9 封装与命名", 1, 8),
    _entry("2 规范性引用文件", 1, 4),
    _entry("7 呈现与交互功能", 1, 6),
    _entry("3 术语和定义", 1, 4),
    _entry("8.1 技术规格", 2, 8),
    _entry("6 内容对象的要求", 1, 5),
    _entry("9.3 命名", 2, 9),
    _entry("4 应用场景", 1, 4),
    _entry("7.1 表格", 2, 6),
    _entry("5 遴选原则", 1, 4),
    _entry("10.1 内容对象类型的扩展", 2, 9),
    _entry("6.1 一般要求", 2, 5),
    _entry("7.4 计算工具", 2, 7),
    _entry("6.2 表格", 2, 5),
    _entry("9.1 封装", 2, 8),
    _entry("6.3 公式", 2, 5),
    _entry("10.2 交互功能的扩展", 2, 9),
    _entry("7.2 公式", 2, 6),
    _entry("6.4 线条图", 2, 5),
    _entry("7.5 习题", 2, 7),
    _entry("6.5 计算工具", 2, 5),
    _entry("9.2 存储结构", 2, 8),
    _entry("7.3 线条图", 2, 6),
    _entry("6.6 习题", 2, 5),
    _entry("7.6 知识图谱", 2, 7),
    _entry("6.7 知识图谱", 2, 5),
    _entry("7.7 思维导图", 2, 7),
    _entry("参考文献", 1, 10),
    # Promoted (synthetic) entries — must interleave, not trail the list.
    _entry("3.1 科技图书 science book", 2, 4, source="toc_supplement"),
    _entry("3.3 交互 interaction", 2, 4, source="toc_supplement"),
    _entry("3.4 电子书 ebook", 2, 4, source="toc_supplement"),
    _entry("8.2.1 元数据", 3, 8, source="toc_extension"),
    _entry("8.2.2 页面数据", 3, 8, source="toc_extension"),
    _entry("8.2.3 图像数据", 3, 8, source="toc_extension"),
]

EXPECTED_ORDER = [
    "1 范围", "2 规范性引用文件", "3 术语和定义",
    "3.1 科技图书 science book", "3.3 交互 interaction", "3.4 电子书 ebook",
    "4 应用场景", "5 遴选原则",
    "6 内容对象的要求", "6.1 一般要求", "6.2 表格", "6.3 公式", "6.4 线条图",
    "6.5 计算工具", "6.6 习题", "6.7 知识图谱",
    "6.8 思维导图", "6.9 AR 内容",
    "7 呈现与交互功能", "7.1 表格", "7.2 公式", "7.3 线条图",
    "7.4 计算工具", "7.5 习题", "7.6 知识图谱", "7.7 思维导图", "7.8 AR 内容",
    "8 规格及数据", "8.1 技术规格", "8.2 数据",
    "8.2.1 元数据", "8.2.2 页面数据", "8.2.3 图像数据",
    "9 封装与命名", "9.1 封装", "9.2 存储结构", "9.3 命名",
    "10 扩展原则", "10.1 内容对象类型的扩展", "10.2 交互功能的扩展",
    "参考文献",
]

# Minimal body tree: one text node per heading, on its PDF page.
_children = []
for _i, _e in enumerate(_entries):
    _children.append({
        "type": "text", "title": _e["title"], "level": _e["level"],
        "location": [{"page": _e["page"], "bbox": [0.1, 0.1, 0.9, 0.2]}],
        "node_id": f"node-{_i}", "children": [],
    })
_tree = {"type": "root", "title": "T/CADPA XXXX—XXXX", "children": _children}

sorted_entries, _orphans = assign_nodes_to_entries(_tree, _entries)
_actual_order = [e["title"] for e in sorted_entries]

check("final order matches the original TOC order",
      _actual_order == EXPECTED_ORDER,
      f"got {_actual_order}")

# Targeted regression checks (the exact inversions seen in the wild).
def _idx(t):
    return _actual_order.index(t)

check("6.8 before 6.9 (same page, numeric order)",
      _idx("6.8 思维导图") < _idx("6.9 AR 内容"), _actual_order)
check("7.8 before 8 (same page, numeric order)",
      _idx("7.8 AR 内容") < _idx("8 规格及数据"), _actual_order)
check("7.4–7.7 before 8 (cross-page section span)",
      _idx("7.7 思维导图") < _idx("8 规格及数据"), _actual_order)
check("8.1/8.2 before 9 (cross-page section span)",
      _idx("8.2 数据") < _idx("9 封装与命名"), _actual_order)
check("9.3 before 10 (cross-page section span)",
      _idx("9.3 命名") < _idx("10 扩展原则"), _actual_order)
check("promoted 3.1 interleaved between 3 and 4",
      _idx("3 术语和定义") < _idx("3.1 科技图书 science book") < _idx("4 应用场景"),
      _actual_order)
check("promoted 8.2.1 interleaved between 8.2 and 9",
      _idx("8.2 数据") < _idx("8.2.1 元数据") < _idx("9 封装与命名"),
      _actual_order)
check("promoted entries no longer trail the list",
      _actual_order[-1] == "参考文献", _actual_order[-3:])

# page_range sanity: promoted entries must not span to unrelated trailing
# entries (old behavior gave 3.4 → [4,7] and 8.2.3 → [8,10]).
_by_title = {e["title"]: e for e in sorted_entries}
check("3.4 电子书 ebook page_range [4,4]",
      _by_title["3.4 电子书 ebook"]["page_range"] == [4, 4],
      _by_title["3.4 电子书 ebook"]["page_range"])
check("8.2.3 图像数据 page_range [8,8]",
      _by_title["8.2.3 图像数据"]["page_range"] == [8, 8],
      _by_title["8.2.3 图像数据"]["page_range"])
check("参考文献 page_range ends at last body page",
      _by_title["参考文献"]["page_range"] == [10, 10],
      _by_title["参考文献"]["page_range"])

# Node assignment still works.  Note the pre-existing algorithm behavior: the
# first entry on a page absorbs the page's other heading nodes as orphans, so
# later same-page entries may end up with empty node_ids.  We assert that
# (a) every heading node is consumed by some entry (none lost to global
# orphans) and (b) the first entry of a page keeps its own heading node.
_total_assigned = sum(len(e.get("node_ids", [])) + len(e.get("orphan_node_ids", []))
                      for e in sorted_entries)
check("all heading nodes consumed (no global orphans)",
      _orphans == [] and _total_assigned == len(_entries),
      f"orphans={_orphans} assigned={_total_assigned}/{len(_entries)}")
check("1 范围 keeps its own heading node",
      any(nid == "node-4" for nid in _by_title["1 范围"].get("node_ids", [])),
      _by_title["1 范围"].get("node_ids"))
check("参考文献 keeps its own heading node",
      any(nid == "node-34" for nid in _by_title["参考文献"].get("node_ids", [])),
      _by_title["参考文献"].get("node_ids"))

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
