#!/usr/bin/env python3
"""Unit tests for back-matter section TOC extraction (e.g. 条文说明).

A back-matter section (条文说明/附录) may carry its own TOC that duplicates the
main chapters at later pages.  inference.py extracts those entries separately
(toc_data["back_matter_toc_entries"]); align_toc_and_body must normalize their
pages with the main TOC's offset and store them in toc["back_matter_toc"]
WITHOUT polluting the main toc["entries"].
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from get_json_tree import align_toc_and_body, apply_back_matter_toc, rebalance_tree

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  {detail}")


# ── 1. back-matter TOC is stored separately, main TOC not polluted ──────
print("\n=== 1. back-matter TOC stored separately ===")
# Main chapter "1 总则" lives at PDF page 12 (printed page 1) -> offset 11.
# The 修订说明/条文说明 section starts at PDF page 104 and carries its own TOC
# whose "1 总则" points at printed page 97 (-> PDF 108).
tree = {
    "children": [
        {"type": "text", "title": "1 总则", "level": 1, "children": [],
         "location": [{"page": 12, "bbox": [0, 0, 100, 50]}], "block_index": [100]},
        {"type": "text", "title": "2 术语", "level": 1, "children": [],
         "location": [{"page": 13, "bbox": [0, 0, 100, 50]}], "block_index": [101]},
        {"type": "text", "title": "修订说明", "level": 1, "children": [],
         "location": [{"page": 104, "bbox": [0, 0, 100, 50]}], "block_index": [200]},
    ]
}
toc_data = {
    "entries": [
        {"title": "1 总则", "level": 1, "page": 1, "content_page": 1, "language": "zh"},
        {"title": "2 术语", "level": 1, "page": 2, "content_page": 2, "language": "zh"},
    ],
    "primary_language": "zh",
    "back_matter_toc_entries": [
        {"title": "1 总则", "level": 1, "page": 97, "content_page": 97, "language": "zh"},
        {"title": "2 术语", "level": 1, "page": 98, "content_page": 98, "language": "zh"},
    ],
}
result = align_toc_and_body(tree, toc_data)

# back_matter_toc_entries must be consumed (popped), not left dangling.
check("back_matter_toc_entries popped from toc_data",
      "back_matter_toc_entries" not in result,
      f"keys={list(result.keys())}")

# The back-matter TOC is stored under its own key.
check("back_matter_toc present", "back_matter_toc" in result,
      f"keys={list(result.keys())}")
bm = result.get("back_matter_toc", {})
check("back_matter_toc language is zh", bm.get("language") == "zh",
      f"got {bm.get('language')}")
bm_entries = bm.get("entries", [])
check("back_matter_toc has 2 entries", len(bm_entries) == 2,
      f"got {len(bm_entries)}")

# Pages normalized with the main TOC's offset (11): 97->108, 98->109.
pages = [e.get("page") for e in bm_entries]
check("back-matter pages normalized (97->108, 98->109)",
      pages == [108, 109], f"got {pages}")
# content_page (printed) preserved.
cpages = [e.get("content_page") for e in bm_entries]
check("back-matter content_page preserved (97, 98)", cpages == [97, 98],
      f"got {cpages}")

# The main TOC must NOT be polluted with the back-matter entries.
main_entries = result.get("entries", [])
main_pages = [e.get("page") for e in main_entries]
check("main TOC has no back-matter pages (108/109)",
      108 not in main_pages and 109 not in main_pages,
      f"main pages={main_pages}")
# Main entries keep their own (low) pages.
check("main TOC entries count unchanged (2)", len(main_entries) == 2,
      f"got {len(main_entries)}")


# ── 2. no back-matter TOC -> no back_matter_toc key ────────────────────
print("\n=== 2. no back-matter TOC -> no key ===")
toc_single = {
    "entries": [
        {"title": "1 总则", "level": 1, "page": 1, "content_page": 1, "language": "zh"},
    ],
    "primary_language": "zh",
}
res_single = align_toc_and_body(tree, toc_single)
check("no back_matter_toc when absent", "back_matter_toc" not in res_single,
      f"keys={list(res_single.keys())}")


# ── 3. apply_back_matter_toc links entries + corrects levels ─────────
print("\n=== 3. apply_back_matter_toc: link + level correction ===")
# 修订说明 (L1) -> sub-chapters (VLM gave L3, wrong).  Back-matter TOC has
# level-1 entries pointing at the sub-chapters.  After apply, entries carry
# node_ids/page_range/linked_body_* and sub-chapters are corrected to L2.
tree3 = {
    "type": "root", "level": 0, "children": [
        {"type": "text", "title": "1 总则", "level": 1, "node_id": "main1",
         "location": [{"page": 12, "bbox": [0, 0, 100, 50]}], "children": []},
        {"type": "text", "title": "修 订 说 明", "level": 1, "node_id": "rev",
         "location": [{"page": 104, "bbox": [0, 0, 100, 50]}], "children": [
            {"type": "text", "title": "1 总则", "level": 3, "node_id": "rev1",
             "location": [{"page": 108, "bbox": [0, 0, 100, 50]}], "children": []},
            {"type": "text", "title": "2 术语", "level": 3, "node_id": "rev2",
             "location": [{"page": 109, "bbox": [0, 0, 100, 50]}], "children": []},
        ]},
    ]
}
toc3 = {
    "entries": [
        {"title": "1 总则", "level": 1, "page": 12, "content_page": 1, "language": "zh"},
    ],
    "back_matter_toc": {
        "language": "zh",
        "entries": [
            {"title": "1 总 则", "level": 1, "page": 108, "content_page": 97, "language": "zh"},
            {"title": "2 术 语", "level": 1, "page": 109, "content_page": 98, "language": "zh"},
        ],
    },
}
tree3, toc3 = apply_back_matter_toc(tree3, toc3)
bm3 = toc3["back_matter_toc"]["entries"]
check("bm entry 1 linked to rev1", bm3[0].get("node_ids") == ["rev1"],
      f"got {bm3[0].get('node_ids')}")
check("bm entry 2 linked to rev2", bm3[1].get("node_ids") == ["rev2"],
      f"got {bm3[1].get('node_ids')}")
check("bm entry 1 page_range [108,108]", bm3[0].get("page_range") == [108, 108],
      f"got {bm3[0].get('page_range')}")
check("bm entry 1 linked_body_page 108", bm3[0].get("linked_body_page") == 108,
      f"got {bm3[0].get('linked_body_page')}")
check("bm entry 1 linked_score 1.0", bm3[0].get("linked_score") == 1.0,
      f"got {bm3[0].get('linked_score')}")
# Sub-chapter levels corrected: section L1 + bm_level 1 = L2.
rev3 = tree3["children"][1]
check("sub-chapter 1 corrected to L2", rev3["children"][0]["level"] == 2,
      f"got L{rev3['children'][0]['level']}")
check("sub-chapter 2 corrected to L2", rev3["children"][1]["level"] == 2,
      f"got L{rev3['children'][1]['level']}")


# ── 4. appendix entries (siblings of section) get folded under section ──
print("\n=== 4. apply_back_matter_toc: appendix folded under section ===")
# 附录 B is a sibling of 修订说明 (both L1 under root) but the back-matter TOC
# lists it as a level-1 entry.  After apply + rebalance it should be folded
# under 修订说明 as an L2 child.
tree4 = {
    "type": "root", "level": 0, "children": [
        {"type": "text", "title": "修 订 说 明", "level": 1, "node_id": "rev",
         "location": [{"page": 104, "bbox": [0, 0, 100, 50]}], "children": [
            {"type": "text", "title": "1 总则", "level": 2, "node_id": "rev1",
             "location": [{"page": 108, "bbox": [0, 0, 100, 50]}], "children": []},
        ]},
        {"type": "text", "title": "附录 B 换算系数", "level": 1, "node_id": "appB",
         "location": [{"page": 178, "bbox": [0, 0, 100, 50]}], "children": []},
    ]
}
toc4 = {
    "entries": [],
    "back_matter_toc": {
        "language": "zh",
        "entries": [
            {"title": "1 总 则", "level": 1, "page": 108, "content_page": 97, "language": "zh"},
            {"title": "附录 B 换算系数", "level": 1, "page": 178, "content_page": 167, "language": "zh"},
        ],
    },
}
tree4, toc4 = apply_back_matter_toc(tree4, toc4)
tree4 = rebalance_tree(tree4)
# Find 修订说明 and check 附录 B is now its child.
rev4 = None
for c in tree4["children"]:
    if c.get("title") == "修 订 说 明":
        rev4 = c
rev4_titles = [c.get("title") for c in (rev4.get("children") or [])]
check("附录 B folded under 修订说明", "附录 B 换算系数" in rev4_titles,
      f"children={rev4_titles}")
appB = next((c for c in rev4.get("children", []) if c.get("title") == "附录 B 换算系数"), None)
check("附录 B at L2 under section", appB is not None and appB["level"] == 2,
      f"got {appB.get('level') if appB else None}")
# The appendix entry is linked to the appB node.
bm4 = toc4["back_matter_toc"]["entries"]
appB_entry = next((e for e in bm4 if "附录 B" in e.get("title", "")), None)
check("附录 B entry linked to appB",
      appB_entry is not None and appB_entry.get("node_ids") == ["appB"],
      f"got {appB_entry.get('node_ids') if appB_entry else None}")


# ── 5. no back-matter TOC -> apply is a no-op ────────────────────────
print("\n=== 5. apply_back_matter_toc: no-op when absent ===")
tree5 = {
    "type": "root", "level": 0, "children": [
        {"type": "text", "title": "1 总则", "level": 1, "node_id": "main1",
         "location": [{"page": 12, "bbox": [0, 0, 100, 50]}], "children": []},
    ]
}
toc5 = {"entries": [{"title": "1 总则", "level": 1, "page": 12, "language": "zh"}]}
import copy
tree5_before = copy.deepcopy(tree5)
toc5_before = copy.deepcopy(toc5)
tree5, toc5 = apply_back_matter_toc(tree5, toc5)
check("tree unchanged when no back-matter TOC", tree5 == tree5_before)
check("toc unchanged when no back-matter TOC", toc5 == toc5_before)


# ── 6. promotion skips back-matter sections (numbering restarts at 1) ────
# Regression for Q/GDW 11651: the 编制说明 section's own sub-sections
# ("1 编制背景", "2 编制主要原则", ...) restart numbering at 1 and were
# promoted into the main TOC as spurious entries colliding with the real
# chapters.  When back_matter_start is provided, body nodes on/after that
# page must be excluded from promotion.
print("\n=== 6. promotion skips back-matter sections ===")
from get_json_tree import promote_body_to_toc


def _bn(title, page):
    return {"type": "text", "title": title, "level": 1, "content": title,
            "location": [{"page": page, "bbox": [0.1, 0.1, 0.9, 0.2]}],
            "block_index": [page], "children": []}


_bm_tree = {"type": "root", "title": "r", "level": -1, "children": [
    _bn("1 范围", 5), _bn("2 规范性引用文件", 5), _bn("4.1 验收对象", 6),
    _bn("1 编制背景", 52), _bn("2 编制主要原则", 52),
]}
_bm_toc = [
    {"title": "1 范围", "level": 1, "page": 5, "source": "original"},
    {"title": "2 规范性引用文件", "level": 1, "page": 5, "source": "original"},
    {"title": "4.1 验收对象", "level": 2, "page": 6, "source": "original"},
]
# With back_matter_start=52: back-matter sections must NOT be promoted
_bm_with = promote_body_to_toc(
    _bm_tree, [dict(e) for e in _bm_toc],
    {"page_types": {}, "layout_orientation": "horizontal", "back_matter_start": 52})
_bm_promoted = [e for e in _bm_with if e.get("source") in ("toc_supplement", "toc_extension", "body_promoted")]
check("back-matter sections not promoted (with back_matter_start)",
      not any("编制" in e.get("title", "") for e in _bm_promoted),
      [e.get("title") for e in _bm_promoted])
# Without back_matter_start: the same sections WOULD be promoted (test is meaningful)
_bm_without = promote_body_to_toc(
    _bm_tree, [dict(e) for e in _bm_toc],
    {"page_types": {}, "layout_orientation": "horizontal"})
_bm_promoted2 = [e for e in _bm_without if e.get("source") in ("toc_supplement", "toc_extension", "body_promoted")]
check("back-matter sections promoted when back_matter_start absent (control)",
      any("编制" in e.get("title", "") for e in _bm_promoted2),
      [e.get("title") for e in _bm_promoted2])


# ── 7. sub-sub-sections nest under the deepest numbered ancestor ───────
# Regression for Q/GDW 11651: "4.2.1" was promoted at L2 (flattened) instead
# of L3 because _find_parent_toc_entry picked the shallowest numbered ancestor
# ("4") over the specific one ("4.2") on a score tie, giving child_level = 2.
# The most specific (longest-numbering) ancestor must win so "4.2.1" nests
# under "4.2" at L3.
print("\n=== 7. sub-sub-sections nest under deepest ancestor ===")


def _bn7(title, page):
    return {"type": "text", "title": title, "level": 1, "content": title,
            "location": [{"page": page, "bbox": [0.1, 0.1, 0.9, 0.2]}],
            "block_index": [page], "children": []}


_p4_tree = {"type": "root", "title": "r", "level": -1, "children": [
    _bn7("4 验收", 6), _bn7("4.1 验收对象", 6), _bn7("4.2 验收方法", 6),
    _bn7("4.2.1 资料检查", 6), _bn7("4.2.2 现场检查", 6),
]}
_p4_toc = [
    {"title": "4 验收", "level": 1, "page": 6, "source": "original"},
    {"title": "4.1 验收对象", "level": 2, "page": 6, "source": "original"},
    {"title": "4.2 验收方法", "level": 2, "page": 6, "source": "original"},
]
_p4_merged = promote_body_to_toc(
    _p4_tree, [dict(e) for e in _p4_toc],
    {"page_types": {}, "layout_orientation": "horizontal"})
_p4_levels = {e["title"]: e.get("level") for e in _p4_merged}
check("4.2.1 promoted at L3 (under 4.2)", _p4_levels.get("4.2.1 资料检查") == 3,
      _p4_levels.get("4.2.1 资料检查"))
check("4.2.2 promoted at L3 (under 4.2)", _p4_levels.get("4.2.2 现场检查") == 3,
      _p4_levels.get("4.2.2 现场检查"))
check("4.1 unchanged at L2", _p4_levels.get("4.1 验收对象") == 2,
      _p4_levels.get("4.1 验收对象"))


# ── Summary ──────────────────────────────────────────────────────────
print(f"\n{'=' * 50}")
print(f"Back-matter TOC tests: {PASS} passed, {FAIL} failed")
print(f"{'=' * 50}")


def test_script_checks_passed():
    """The checks above run at import; surface any failure to pytest."""
    assert FAIL == 0, f"{FAIL} check(s) failed - see the printed output above"


if __name__ == "__main__":
    sys.exit(1 if FAIL else 0)
