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
    correct_levels_by_toc,
    rebalance_tree,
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


# ── End-to-end: flat chapters must not be demoted under a sibling ─────────
def test_flat_chapters_not_demoted():
    entries = [
        {"title": "1 总则", "level": 1, "linked_body_title": "1 总则", "linked_score": 1.0},
        {"title": "2 术语", "level": 1, "linked_body_title": "2 术语", "linked_score": 1.0},
        {"title": "3 基本规定", "level": 1, "linked_body_title": "3 基本规定", "linked_score": 1.0},
        {"title": "3.0.1 交流耐压试验", "level": 2, "linked_body_title": None, "linked_score": 1.0},
        {"title": "引用标准名录", "level": 1, "linked_body_title": "引用标准名录", "linked_score": 1.0},
    ]
    root = {"type": "root", "title": "", "level": 0, "children": [
        _mk("1 总则", 1),
        _mk("2 术语", 1),
        _mk("3 基本规定", 1),
        _mk("3.0.1 交流耐压试验", 2),
        _mk("引用标准名录", 1),
    ]}
    root = correct_levels_by_toc(root, entries)
    root = rebalance_tree(root)
    top_titles = [c["title"] for c in root["children"]]
    assert "3 基本规定" in top_titles, f"top={top_titles}"
    n3 = next((c for c in root["children"] if c["title"] == "3 基本规定"), None)
    assert n3 is not None and n3["level"] == 1, f"level={n3.get('level') if n3 else 'missing'}"
    assert any(c["title"] == "3.0.1 交流耐压试验" for c in n3.get("children", [])), \
        f"children={[c['title'] for c in (n3 or {}).get('children', [])]}"
    n2 = next((c for c in root["children"] if c["title"] == "2 术语"), None)
    assert n2 is not None and all(c["title"] != "3 基本规定" for c in n2.get("children", [])), \
        f"children={[c['title'] for c in (n2 or {}).get('children', [])]}"


# ── Fix 1: back-matter duplicate chapter lists must not be promoted ───────
def test_back_matter_duplicate_not_promoted():
    # Real chapter "3 基本规定" on page 15; a 修订说明 duplicate on page 110.
    # The TOC entry's real body page is 15.
    real = _mk("3 基本规定", 1, node_id="real-3", page=15)
    dup = _mk("3 基本规定", 3, node_id="dup-3", page=110)  # VLM gave it L3
    root = {"type": "root", "title": "", "level": 0, "children": [
        _mk("前言", 1, page=10),
        real,
        _mk("修订说明", 1, page=108),
        dup,
    ]}
    entries = [
        {"title": "3 基本规定", "level": 1, "linked_body_title": "3 基本规定",
         "linked_score": 1.0, "linked_body_page": 15,
         "node_ids": ["real-3", "dup-3"]},
    ]
    # The canonical page for "3基本规定" is 15 (the real body page).
    canonical = _build_toc_canonical_pages(entries)
    assert canonical.get("3基本规定") == 15, f"canonical={canonical}"

    root = correct_levels_by_toc(root, entries)
    by_id = {c["node_id"]: c for c in root["children"] if c.get("node_id")}
    assert by_id["real-3"]["level"] == 1, f"real level={by_id['real-3']['level']}"
    # The duplicate (page 110, far from canonical 15) keeps its VLM level (3).
    assert by_id["dup-3"]["level"] == 3, f"dup level={by_id['dup-3']['level']}"


def test_back_matter_dup_excluded_without_node_ids():
    # Chapters like "1 总则" / "18 电容器" have EMPTY node_ids, so a
    # node-id-based exclusion misses their back-matter duplicates. The
    # title+page exclusion must still catch the duplicate (same title, page
    # far from the canonical body page).
    real = _mk("1 总则", 1, node_id="real-1", page=12)
    dup = _mk("1 总则", 3, node_id="dup-1", page=108)  # VLM gave it L3
    root = {"type": "root", "title": "", "level": 0, "children": [
        real,
        _mk("修订说明", 1, page=106),
        dup,
    ]}
    entries = [
        {"title": "1 总则", "level": 1, "linked_body_title": "1 总则",
         "linked_score": 1.0, "linked_body_page": 12,
         "node_ids": []},  # empty! a node-id-based exclusion would miss the dup
    ]
    root = correct_levels_by_toc(root, entries)
    by_id = {c["node_id"]: c for c in root["children"] if c.get("node_id")}
    assert by_id["real-1"]["level"] == 1, f"real level={by_id['real-1']['level']}"
    # The duplicate (page 108, far from canonical 12) keeps its VLM level (3),
    # NOT promoted to L1.
    assert by_id["dup-1"]["level"] == 3, f"dup level={by_id['dup-1']['level']}"


def test_real_chapter_near_canonical_page_not_excluded():
    # A real chapter whose first page is a few pages away from the canonical
    # page (e.g. the entry was relinked to the first clause) must NOT be
    # excluded — the tolerance keeps it eligible for the override.
    real = _mk("3 基本规定", 2, node_id="real-3", page=16)  # canonical is 15
    root = {"type": "root", "title": "", "level": 0, "children": [real]}
    entries = [
        {"title": "3 基本规定", "level": 1, "linked_body_title": "3 基本规定",
         "linked_score": 1.0, "linked_body_page": 15, "node_ids": ["real-3"]},
    ]
    root = correct_levels_by_toc(root, entries)
    # Within tolerance (|16-15| <= 10) → still promoted to L1.
    assert real["level"] == 1, f"real level={real['level']}"


# ── Fix 3: clause heading sits one level below its chapter ────────────────
def test_clause_level_corrected():
    chapter = _mk("21 电除尘器", 1)
    clause = _mk("21.0.6 空载升压试验", 3)  # VLM wrongly gave it L3
    root = {"type": "root", "title": "", "level": 0, "children": [chapter]}
    chapter["children"].append(clause)
    entries = [
        {"title": "21 电除尘器", "level": 1, "linked_body_title": "21 电除尘器", "linked_score": 1.0},
        {"title": "21.0.6 空载升压试验", "level": 2, "source": "clause", "numbering": "21.0.6"},
    ]
    root = correct_levels_by_toc(root, entries)
    assert clause["level"] == 2, f"clause level={clause['level']}"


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
