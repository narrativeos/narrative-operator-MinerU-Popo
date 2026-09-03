#!/usr/bin/env python3
"""Regression tests for TOC-guided heading level correction.

Covers the bug where flat GB-standard chapters (e.g. "3 基本规定") were
demoted one level below their true rank in the document tree, plus the
follow-on issues found while evaluating the corrected output:

1. Flat chapters anchored at their true TOC level (original bug).
2. Short numbered chapter titles ("1 总则", "2 术语") are no longer dropped
   by the 4-char minimum.
3. Back-matter duplicate chapter lists (修订说明 copies) are NOT promoted to
   top level by the title-based override.
4. Clause entries (X.0.Y) drive level correction so a clause heading sits one
   level below its chapter, not two.
5. Visual components (tables/images) no longer carry a bogus ``level`` that is
   really a parent block id.
"""

import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from get_json_tree import (
    _build_toc_level_map,
    _build_toc_canonical_pages,
    build_tree_from_raw,
)


def _mk(title, level, node_id=None, page=None):
    node = {"type": "text", "title": title, "level": level, "children": []}
    if node_id is not None:
        node["node_id"] = node_id
    if page is not None:
        node["location"] = [{"bbox": [0, 0, 1, 1], "page": page}]
    return node


# ── _build_toc_level_map: depth comes from the entry's own level ──────────
def test_flat_chapter_anchored_at_level_1():
    entries = [
        {"title": "3 基本规定", "level": 1, "linked_body_title": "3 基本规定", "linked_score": 1.0},
        {"title": "引用标准名录", "level": 1, "linked_body_title": "引用标准名录", "linked_score": 1.0},
    ]
    lm = _build_toc_level_map(entries)
    assert lm.get("3基本规定") == 1, f"got {lm.get('3基本规定')}"
    assert lm.get("引用标准名录") == 1, f"got {lm.get('引用标准名录')}"


def test_short_numbered_chapters_included():
    # "1总则" / "2术语" are 3 normalized chars; numbered titles get a 3-char
    # floor so they are no longer dropped.
    entries = [
        {"title": "1 总则", "level": 1, "linked_body_title": "1 总则", "linked_score": 1.0},
        {"title": "2 术语", "level": 1, "linked_body_title": "2 术语", "linked_score": 1.0},
    ]
    lm = _build_toc_level_map(entries)
    assert lm.get("1总则") == 1, f"got {lm.get('1总则')}"
    assert lm.get("2术语") == 1, f"got {lm.get('2术语')}"


def test_short_unnumbered_title_still_excluded():
    # Unnumbered titles keep the 4-char floor (avoids matching generic words).
    entries = [
        {"title": "概述", "level": 1, "linked_body_title": "概述", "linked_score": 1.0},
    ]
    lm = _build_toc_level_map(entries)
    assert "概述" not in lm, f"got {lm}"


def test_low_confidence_link_ignored():
    entries = [
        {"title": "3 基本规定", "level": 1, "linked_body_title": "3 基本规定", "linked_score": 0.5},
    ]
    lm = _build_toc_level_map(entries)
    assert "3基本规定" not in lm, f"got {lm}"


def test_invalid_level_falls_back_to_numbering_depth():
    entries = [
        {"title": "3 基本规定", "linked_body_title": "3 基本规定", "linked_score": 1.0},
        {"title": "引用标准名录", "level": 1, "linked_body_title": "引用标准名录", "linked_score": 1.0},
    ]
    lm = _build_toc_level_map(entries)
    assert isinstance(lm.get("3基本规定"), int), f"got {lm.get('3基本规定')}"


def test_clause_entry_included_by_own_title():
    # Clause entries (source='clause') have no linked_score / linked_body_title;
    # they are matched by their own title so their level (2) can correct the
    # clause heading node.
    entries = [
        {"title": "21 电除尘器", "level": 1, "linked_body_title": "21 电除尘器", "linked_score": 1.0},
        {"title": "21.0.6 空载升压试验", "level": 2, "source": "clause", "numbering": "21.0.6"},
    ]
    lm = _build_toc_level_map(entries)
    assert lm.get("2106空载升压试验") == 2, f"got {lm.get('2106空载升压试验')}"


# ── Fix 1: back-matter canonical page is the real body page ───────────────
# The end-to-end level correction (flat chapters, back-matter duplicates,
# clause headings) is now exercised by test_vlm_validation.py against
# vlm_validation.validate_title_levels, which replaced the removed
# correct_levels_by_toc.  Here we only pin the canonical-page map that the
# back-matter exclusion relies on.
def test_back_matter_canonical_page_is_real_body_page():
    # The canonical page for "3基本规定" is 15 (the real body page), not the
    # back-matter duplicate's page (110).
    entries = [
        {"title": "3 基本规定", "level": 1, "linked_body_title": "3 基本规定",
         "linked_score": 1.0, "linked_body_page": 15,
         "node_ids": ["real-3", "dup-3"]},
    ]
    canonical = _build_toc_canonical_pages(entries)
    assert canonical.get("3基本规定") == 15, f"canonical={canonical}"


# ── Fix 4: visual components carry a clean level, not a block id ──────────
def test_table_level_not_block_id():
    elements = [
        {"type": "title", "content": "3 基本规定", "level": 1,
         "bbox": [0.1, 0.1, 0.5, 0.2], "page": 1, "id": 0, "contd": -1, "image": -1},
        {"type": "text", "content": "正文内容", "bbox": [0.1, 0.2, 0.5, 0.3],
         "page": 1, "id": 1, "contd": -1, "image": -1},
        {"type": "table", "content": "<table></table>", "bbox": [0.1, 0.4, 0.5, 0.6],
         "page": 1, "id": 2, "image": 0},  # image=0 → parent block id (was the bug)
    ]
    result = build_tree_from_raw({"blocks": elements, "toc": {}})
    tree = result["tree"]

    def find_by_type(node, target_type):
        out = []
        if node.get("type") == target_type:
            out.append(node)
        for child in node.get("children", []):
            out.extend(find_by_type(child, target_type))
        return out

    tables = find_by_type(tree, "table")
    assert len(tables) == 1, f"expected 1 table, got {len(tables)}"
    # The level must be a clean sentinel (-1), not the parent block id (0).
    assert tables[0]["level"] == -1, f"table level={tables[0]['level']}"
