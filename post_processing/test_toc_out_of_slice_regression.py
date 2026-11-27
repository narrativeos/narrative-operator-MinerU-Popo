#!/usr/bin/env python3
"""Regression tests for out-of-slice TOC entry filtering (B).

When a PDF slice of a multi-volume work keeps the *whole book*'s contents
page (威海市志·卷一: the slice covers physical pages 4-827 while its TOC
lists printed pages up to 3212), the entries belonging to the other
volumes can never link to a body node.  They pollute offset/level
correction and promotion signals, and end up in the final TOC as
unlinkable ghosts.

``_filter_out_of_slice_entries`` (running right after
``_normalize_toc_pages`` inside ``align_toc_and_body``) drops only
*unlinked* ``source='original'`` entries whose offset-normalized ``page``
AND raw ``content_page`` are BOTH outside the tree's physical page range
(± 10 pages).  Linked entries, promoted entries and entries with unknown
page numbers are never touched.  The tree's page range is exposed as
``toc_data["metadata"]["slice_page_range"]``.
"""

import sys, os

sys.path.insert(0, os.path.dirname(__file__))

from get_json_tree import (
    _filter_out_of_slice_entries,
    _tree_page_range,
    align_toc_and_body,
)

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  PASS  {name}")
    else: FAIL += 1; print(f"  FAIL  {name}  {detail}")


def make_tree(pages):
    """Root with one child heading per given physical page."""
    return {
        "type": "root", "title": "测试文档", "level": -1,
        "doc_metadata": {"title": "测试文档"},
        "children": [
            {"type": "text", "title": f"第{i}章 章节{i}", "level": 1,
             "location": [{"page": p, "bbox": [0.1, 0.1, 0.9, 0.2]}],
             "block_index": [100 + i], "node_id": f"n{i}", "children": []}
            for i, p in enumerate(pages)
        ],
    }


# ── 1. _tree_page_range ───────────────────────────────────────
print("\n_tree_page_range")

_tree = make_tree([120, 140, 160])
check("range from location pages", _tree_page_range(_tree) == (120, 160),
      _tree_page_range(_tree))
check("tree without locations -> None",
      _tree_page_range({"type": "root", "children": [
          {"type": "text", "title": "x", "children": []}]}) is None)


# ── 2. _filter_out_of_slice_entries unit matrix ───────────────
print("\nfilter matrix (tree pages 120-160, margin 10 -> keep [110,170])")

_entries = [
    # Linked (score>=0.7 + linked_body_page): never touched, even if page
    # were out of range (mislinks belong to _correct_mislinked_chapters).
    {"title": "linked ok", "source": "original", "page": 130,
     "content_page": 110, "linked_score": 0.9, "linked_body_page": 130},
    {"title": "linked mislink", "source": "original", "page": 400,
     "content_page": 380, "linked_score": 0.9, "linked_body_page": 400},
    # Unlinked original inside the slice: keep.
    {"title": "unlinked in slice", "source": "original", "page": 150,
     "content_page": 130},
    # Unlinked original outside on both axes: remove.
    {"title": "out both", "source": "original", "page": 420,
     "content_page": 400},
    # Only one axis outside (wrong global offset or wrong raw page): keep.
    {"title": "offset wrong", "source": "original", "page": 420,
     "content_page": 150},
    {"title": "raw wrong", "source": "original", "page": 150,
     "content_page": 400},
    # Unknown page numbers: cannot judge, keep.
    {"title": "no page at all", "source": "original"},
    {"title": "zero page", "source": "original", "page": 0, "content_page": 0},
    # Promoted/supplement entries are body-derived: never touched.
    {"title": "promoted far", "source": "toc_supplement", "page": 400,
     "content_page": 400},
]
kept, removed, rng, _re = _filter_out_of_slice_entries(_tree, _entries)
kept_titles = [e["title"] for e in kept]
check("page range returned", rng == (120, 160), rng)
check("exactly one removal", removed == 1, f"removed={removed} kept={kept_titles}")
check("only 'out both' removed", kept_titles == [
    "linked ok", "linked mislink", "unlinked in slice", "offset wrong",
    "raw wrong", "no page at all", "zero page", "promoted far"], kept_titles)

# No page info anywhere in the tree -> filter is a no-op.
_k2, r2, rng2, _re2 = _filter_out_of_slice_entries({"type": "root", "children": []}, _entries)
check("no tree range -> no removals", r2 == 0 and rng2 is None, f"{r2} {rng2}")


# ── 3. End-to-end: whole-book TOC in a single-volume slice ────
print("\nalign_toc_and_body: whole-book TOC entries outside the slice dropped")
# Body sits on physical pages 120-160; printed page = pdf page - 20.
_tree3 = {
    "type": "root", "title": "威海市志 卷一", "level": -1,
    "doc_metadata": {"title": "威海市志 卷一"},
    "children": [
        {"type": "text", "title": "第一章 综述", "level": 1,
         "location": [{"page": 120, "bbox": [0.1, 0.1, 0.9, 0.2]}],
         "block_index": [100], "node_id": "n0", "children": []},
        {"type": "text", "title": "第二章 建置建置", "level": 1,
         "location": [{"page": 140, "bbox": [0.1, 0.1, 0.9, 0.2]}],
         "block_index": [101], "node_id": "n1", "children": []},
        {"type": "text", "title": "第三章 自然环境", "level": 1,
         "location": [{"page": 160, "bbox": [0.1, 0.1, 0.9, 0.2]}],
         "block_index": [102], "node_id": "n2", "children": []},
    ],
}

def orig(title, printed):
    return {"title": title, "origin": f"{title} …… {printed}", "level": 1,
            "page": printed, "content_page": printed, "block_index": 100,
            "numbering": None, "numbering_type": None, "language": "zh",
            "page_reliable": True, "level_source": "numbering",
            "confidence": 0.95, "reliable": True, "source": "original"}

_toc3 = {"entries": [
    orig("第一章 综述", 100),
    orig("第二章 建置建置", 120),
    orig("第三章 自然环境", 140),
    # In-slice but body heading missed by the extractor: must survive.
    orig("第四章 没抽到的章", 130),
    # Other volumes of the whole-book TOC: pages ~1000/1100 printed,
    # normalized far beyond the slice's 170 -> dropped.
    orig("第十一章 港口建设", 1000),
    orig("第十二章 海域使用权", 1100),
], "page_types": {}}
_toc3 = align_toc_and_body(_tree3, _toc3, {})
_titles3 = [e["title"] for e in _toc3["entries"]]
check("in-slice entries kept", all(t in _titles3 for t in [
    "第一章 综述", "第二章 建置建置", "第三章 自然环境", "第四章 没抽到的章"]),
    _titles3)
check("out-of-slice entries dropped", not any(t in _titles3 for t in [
    "第十一章 港口建设", "第十二章 海域使用权"]), _titles3)
check("metadata exposes slice range",
      _toc3["metadata"]["slice_page_range"] == [120, 160],
      _toc3["metadata"].get("slice_page_range"))


# ── 4. End-to-end: offset-0 document, far entry still dropped ──
print("\nalign_toc_and_body: offset 0, page 300 entry dropped (tree 10-50)")
_tree4 = make_tree([12, 30, 50])
for i, c in enumerate(_tree4["children"]):
    c["title"] = f"{i + 1} 章节{i + 1}"
_toc4 = {"entries": [
    {"title": "1 章节1", "level": 1, "page": 12, "content_page": 12,
     "source": "original"},
    {"title": "2 章节2", "level": 1, "page": 30, "content_page": 30,
     "source": "original"},
    {"title": "3 章节3", "level": 1, "page": 50, "content_page": 50,
     "source": "original"},
    {"title": "9 远处章节", "level": 1, "page": 300, "content_page": 300,
     "source": "original"},
], "page_types": {}}
_toc4 = align_toc_and_body(_tree4, _toc4, {})
_titles4 = [e["title"] for e in _toc4["entries"]]
check("far entry dropped", "9 远处章节" not in _titles4, _titles4)
check("near entries kept", all(t in _titles4 for t in ["1 章节1", "2 章节2", "3 章节3"]),
      _titles4)
check("metadata slice range [12,50]",
      _toc4["metadata"]["slice_page_range"] == [12, 50],
      _toc4["metadata"].get("slice_page_range"))

# ── 5. R20-b numbering-class out-of-slice (page<=0 blind spot) ──
print("\nR20-b alignment.out_of_slice_numbering (unlinked page<=0 entries)")

from toc_rules import use_pack


def _r20_entries():
    return [
        # Linked 编1-3: define the in-slice span 1..3, never touched.
        {"title": "第一编 建置", "source": "original", "page": 130,
         "linked_score": 0.9, "linked_body_page": 130},
        {"title": "第二编 环境", "source": "original", "page": 140,
         "linked_score": 0.9, "linked_body_page": 140},
        {"title": "第三编 人口", "source": "original", "page": 150,
         "linked_score": 0.9, "linked_body_page": 150},
        # Unlinked, page undecidable: class 编 span 1..3 decides.
        {"title": "第四编 城乡建设", "source": "original", "page": 0},
        {"title": "第十二编 开发区", "source": "original", "page": 0},
        {"title": "第二编 环境重出", "source": "original", "page": 0},
        # Class 卷 has no linked member in this slice → cannot judge, keep.
        {"title": "第一卷", "source": "original", "page": 0},
        # Classless → keep.
        {"title": "前言", "source": "original", "page": 0},
        # Page decides (out of slice): dropped by the original rule either way.
        {"title": "第九编 外贸", "source": "original", "page": 4000},
    ]


def _run5():
    _t5 = make_tree([120, 160])
    kept, removed, _rng, _re5 = _filter_out_of_slice_entries(_t5, _r20_entries())
    return {e["title"] for e in kept}, removed


_kept, _removed = _run5()
check("default: p<=0 编 entries all kept (old behavior)",
      {"第四编 城乡建设", "第十二编 开发区", "第二编 环境重出"} <= _kept
      and _removed == 1, (_kept, _removed))

with use_pack({"alignment": {"out_of_slice_numbering": True}}):
    _kept, _removed = _run5()
    check("flag: class-out-of-range 编 dropped",
          "第四编 城乡建设" not in _kept and "第十二编 开发区" not in _kept, _kept)
    check("flag: in-range 编 re-issue kept", "第二编 环境重出" in _kept, _kept)
    check("flag: 卷 class without linked member untouched", "第一卷" in _kept, _kept)
    check("flag: classless kept, page-out-of-slice still dropped",
          "前言" in _kept and "第九编 外贸" not in _kept and _removed == 3, (_kept, _removed))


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
