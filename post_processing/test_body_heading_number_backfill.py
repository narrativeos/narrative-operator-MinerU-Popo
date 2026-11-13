#!/usr/bin/env python3
"""Regression tests for body-heading numbering backfill
(_backfill_body_heading_numbers).

MinerU's layout analysis sometimes misclassifies a chapter number sitting at
the page edge (e.g. the "10" of "10 绝缘管型母线") as a page number and
discards it, so the body heading node ends up unnumbered while the
separately extracted TOC page keeps the full "10 绝缘管型母线".  When a TOC
entry is reliably linked to the body heading (substring match,
linked_score >= 0.95) and the TOC title is exactly "numbering + body
title", the number is written back into the body node.

Run:  python3 test_body_heading_number_backfill.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import get_json_tree as gjt

passed = 0
failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS  {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}  {detail}")


def make_node(title, page, node_id="n0"):
    return {
        "type": "text", "title": title, "level": 1,
        "location": [{"page": page, "bbox": [0.1, 0.1, 0.9, 0.2]}],
        "block_ids": [1], "node_id": node_id, "children": [],
    }


def make_tree(nodes):
    return {
        "type": "root", "title": "测试文档", "level": -1,
        "doc_metadata": {"title": "测试文档"},
        "children": nodes,
    }


def make_entry(title, linked_body_title, linked_score, linked_body_page=None):
    return {
        "title": title, "level": 1, "page": linked_body_page or 0,
        "source": "original",
        "linked_body_title": linked_body_title,
        "linked_body_page": linked_body_page,
        "linked_score": linked_score,
    }


# ── 1. Basic backfill: TOC "10 绝缘管型母线" vs body "绝缘管型母线" ──
print("\n1. Lost chapter number is written back into the body heading")
node = make_node("绝缘管型母线", 30)
tree = make_tree([node])
entry = make_entry("10 绝缘管型母线", "绝缘管型母线", 0.95, 30)
n = gjt._backfill_body_heading_numbers(tree, [entry])
check("one node repaired", n == 1, repr(n))
check("body node title repaired", node["title"] == "10 绝缘管型母线",
      repr(node["title"]))
check("linked_body_title updated", entry["linked_body_title"] == "10 绝缘管型母线",
      repr(entry["linked_body_title"]))

# ── 2. Subsection numbering (dotted) ──
print("\n2. Dotted subsection numbering is backfilled too")
node = make_node("油浸式电力变压器（电抗器）", 7)
tree = make_tree([node])
entry = make_entry("6.1 油浸式电力变压器（电抗器）", "油浸式电力变压器（电抗器）",
                   0.95, 7)
gjt._backfill_body_heading_numbers(tree, [entry])
check("6.1 backfilled", node["title"] == "6.1 油浸式电力变压器（电抗器）",
      repr(node["title"]))

# ── 3. No backfill when the body title already carries the number ──
print("\n3. Exact-match link (body already numbered) → untouched")
node = make_node("10 绝缘管型母线", 30)
tree = make_tree([node])
entry = make_entry("10 绝缘管型母线", "10 绝缘管型母线", 1.0, 30)
n = gjt._backfill_body_heading_numbers(tree, [entry])
check("no repair", n == 0, repr(n))
check("title unchanged", node["title"] == "10 绝缘管型母线", repr(node["title"]))

# ── 4. No backfill on a number MISMATCH (body has its own number) ──
print("\n4. Number mismatch (TOC 10 vs body 11) → untouched")
node = make_node("11 绝缘管型母线", 30)
tree = make_tree([node])
entry = make_entry("10 绝缘管型母线", "11 绝缘管型母线", 0.95, 30)
n = gjt._backfill_body_heading_numbers(tree, [entry])
check("no repair", n == 0, repr(n))
check("title unchanged", node["title"] == "11 绝缘管型母线", repr(node["title"]))

# ── 5. No backfill when the TOC title has no numbering ──
print("\n5. Unnumbered TOC title → untouched")
node = make_node("绝缘管型母线", 30)
tree = make_tree([node])
entry = make_entry("绝缘管型母线", "绝缘管型母线", 1.0, 30)
n = gjt._backfill_body_heading_numbers(tree, [entry])
check("no repair", n == 0, repr(n))

# ── 6. No backfill when the remainder is not exactly the body title ──
print("\n6. TOC title longer than number + body title → untouched")
node = make_node("绝缘管型母线", 30)
tree = make_tree([node])
entry = make_entry("10 绝缘管型母线的试验", "绝缘管型母线", 0.95, 30)
n = gjt._backfill_body_heading_numbers(tree, [entry])
check("no repair", n == 0, repr(n))
check("title unchanged", node["title"] == "绝缘管型母线", repr(node["title"]))

# ── 7. No backfill below the reliability threshold ──
print("\n7. Low linked_score (0.90) → untouched")
node = make_node("绝缘管型母线", 30)
tree = make_tree([node])
entry = make_entry("10 绝缘管型母线", "绝缘管型母线", 0.90, 30)
n = gjt._backfill_body_heading_numbers(tree, [entry])
check("no repair", n == 0, repr(n))

# ── 8. Back-matter duplicate: repair the real chapter, not the copy ──
print("\n8. Duplicate body title → the linked page is repaired")
real = make_node("绝缘管型母线", 30, "real")
dup = make_node("绝缘管型母线", 55, "dup")  # 条文说明 duplicate
tree = make_tree([real, dup])
entry = make_entry("10 绝缘管型母线", "绝缘管型母线", 0.95, 30)
gjt._backfill_body_heading_numbers(tree, [entry])
check("real chapter repaired", real["title"] == "10 绝缘管型母线",
      repr(real["title"]))
check("back-matter copy untouched", dup["title"] == "绝缘管型母线",
      repr(dup["title"]))

# ── 9. Integration: align_toc_and_body end-to-end ──
print("\n9. align_toc_and_body: body heading repaired, level map consistent")
# Body: "9 套管" (p28), "绝缘管型母线" (p30, number lost), "11 二次回路" (p30)
tree = make_tree([
    make_node("9 套管", 28, "n9"),
    make_node("绝缘管型母线", 30, "n10"),
    make_node("11 二次回路", 30, "n11"),
])
toc_data = {"entries": [], "page_types": {}}
for i, (title, pp) in enumerate([("9 套管", 28), ("10 绝缘管型母线", 30),
                                 ("11 二次回路", 30)]):
    toc_data["entries"].append({
        "title": title, "origin": f"{title} …… {pp}",
        "level": 1, "page": pp, "content_page": pp,
        "block_index": 100 + i, "numbering": None, "numbering_type": None,
        "language": "zh", "page_reliable": True,
        "level_source": "numbering", "confidence": 0.95, "reliable": True,
        "source": "original",
    })
toc_data = gjt.align_toc_and_body(tree, toc_data, {})
n10 = tree["children"][1]
check("body node title repaired", n10["title"] == "10 绝缘管型母线",
      repr(n10["title"]))
e10 = next(e for e in toc_data["entries"] if e["title"].startswith("10"))
check("linked_body_title updated",
      e10.get("linked_body_title") == "10 绝缘管型母线",
      repr(e10.get("linked_body_title")))
# The level map must key on the REPAIRED title so level correction still hits.
level_map = gjt._build_toc_level_map(toc_data["entries"])
check("level map keys on repaired title",
      level_map.get(gjt._normalize_title("10 绝缘管型母线")) == 1,
      repr(level_map))
check("other chapters untouched",
      tree["children"][0]["title"] == "9 套管"
      and tree["children"][2]["title"] == "11 二次回路",
      repr([c["title"] for c in tree["children"]]))

# ── Summary ──────────────────────────────────────────────────────
print("\n" + "=" * 50)
print(f"  {passed} passed, {failed} failed, {passed + failed} total")


def test_script_checks_passed():
    """The checks above run at import; surface any failure to pytest."""
    assert failed == 0, f"{failed} check(s) failed - see the printed output above"


if __name__ == "__main__":
    if failed:
        sys.exit(1)
    print("  All body-heading backfill tests passed ✓")
