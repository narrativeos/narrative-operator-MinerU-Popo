#!/usr/bin/env python3
"""Unit tests for link_toc_to_body and related functions in get_json_tree.py."""

import sys, os, json, tempfile
sys.path.insert(0, os.path.dirname(__file__))

from get_json_tree import (
    _normalize_title,
    _lcs_ratio,
    _collect_body_titles,
    link_toc_to_body,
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

# ── Summary ──────────────────────────────────────────────────
print(f"\n{'='*50}")
print(f"  {PASS} passed, {FAIL} failed, {PASS+FAIL} total")
if FAIL > 0:
    print(f"  FAILURES: {FAIL}")
    sys.exit(1)
