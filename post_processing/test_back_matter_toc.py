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

from get_json_tree import align_toc_and_body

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
         "location": [{"page": 12, "bbox": [0, 0, 100, 50]}], "block_ids": [100]},
        {"type": "text", "title": "2 术语", "level": 1, "children": [],
         "location": [{"page": 13, "bbox": [0, 0, 100, 50]}], "block_ids": [101]},
        {"type": "text", "title": "修订说明", "level": 1, "children": [],
         "location": [{"page": 104, "bbox": [0, 0, 100, 50]}], "block_ids": [200]},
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


# ── Summary ──────────────────────────────────────────────────────────
print(f"\n{'=' * 50}")
print(f"Back-matter TOC tests: {PASS} passed, {FAIL} failed")
print(f"{'=' * 50}")
sys.exit(1 if FAIL else 0)
