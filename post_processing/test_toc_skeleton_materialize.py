#!/usr/bin/env python3
"""Regression tests for R21 TOC skeleton materialization.

Slice books carry a whole-book TOC; the tree must show the TOC skeleton:
卷 shells above the slice's own 编 nodes, foreign-slice 编/章 as empty
shells, and TOC-anchored re-homing of drifted 编 subtrees.  TOC document
order comes from the extraction's block_index (the order TOC lines were
read in), which is the only sequence that survives the page-number blind
spots (卷 heading lines carry no page number at all).
Contract: levels come from the parent (+1), never from the numbering type.
"""

import sys, os

sys.path.insert(0, os.path.dirname(__file__))

from get_json_tree import materialize_toc_skeleton, _filter_out_of_slice_entries
from toc_rules import use_pack

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  PASS  {name}")
    else: FAIL += 1; print(f"  FAIL  {name}  {detail}")


_NID = [0]
def node(title, page, level=1, children=None, ntype="text"):
    _NID[0] += 1
    return {
        "type": ntype, "title": title, "content": "", "level": level,
        "node_id": f"n{_NID[0]}",
        "location": [{"bbox": [0.1, 0.1, 0.9, 0.2], "page": page}] if page else [],
        "block_index": [], "block_ids": [], "children": children or [],
    }


def titles_at(node, depth=0, out=None):
    if out is None: out = []
    out.append((depth, node.get("title", "")))
    for c in node.get("children", []):
        titles_at(c, depth + 1, out)
    return out


def find(node, title):
    if node.get("title") == title:
        return node
    for c in node.get("children", []):
        r = find(c, title)
        if r is not None:
            return r
    return None


def linked_entry(bnode, page, bi):
    return {
        "title": bnode["title"], "source": "original", "page": page,
        "content_page": page, "linked_score": 0.9, "linked_body_page": page,
        "node_ids": [bnode["node_id"]], "block_index": bi,
    }


def orig_entry(title, page, bi, **extra):
    e = {"title": title, "source": "original", "page": page,
         "content_page": page, "block_index": bi}
    e.update(extra)
    return e


def slice_tree():
    """卷一 slice: 凡例 + 编1..编4, with 编4 drifted deep inside 编3."""
    bian1 = node("第一编 地质", 5, level=2, children=[node("第一章 岩性", 6, level=3)])
    bian2 = node("第二编 气候", 20, level=2)
    bian4 = node("第四编 水文", 45, level=4, children=[node("第一章 河流", 46, level=5)])
    bian3 = node("第三编 土壤", 40, level=2, children=[bian4])
    root = {"type": "root", "level": 0, "title": "威海市志", "children": [
        node("凡例", 2, level=1), bian1, bian2, bian3,
    ]}
    return root, bian1, bian2, bian3, bian4


def slice_toc(bian1, bian2, bian3, bian4):
    """Whole-book TOC entries in TOC line order (block_index)."""
    return {
        "entries": [
            # 卷 headings carry no page number (material path B).
            orig_entry("第一卷", 0, 1),
            linked_entry(bian1, 5, 2),
            linked_entry(find(bian1, "第一章 岩性"), 6, 3),
            linked_entry(bian2, 20, 4),
            linked_entry(bian3, 40, 5),
            linked_entry(bian4, 45, 6),
            linked_entry(find(bian4, "第一章 河流"), 46, 7),
            # In-slice unlinked WITH a page: missing body heading (P3) —
            # must never become a skeleton.
            orig_entry("第五章 缺失", 50, 8),
            orig_entry("第二卷", 0, 9),
        ],
        "_skeleton_material": [
            # Foreign-slice material removed by the slice filter.
            orig_entry("第十二编 农 业", 900, 10),
            orig_entry("第一章 种植业", 901, 11),
        ],
    }


# ── 1. Switch off: inert, stash consumed silently ──────────────
print("\nR21 switch-off inertness")
_tree, b1, b2, b3, b4 = slice_tree()
_toc = slice_toc(b1, b2, b3, b4)
materialize_toc_skeleton(_tree, _toc)
check("off: tree untouched", [t for _, t in titles_at(_tree)][:2] == ["威海市志", "凡例"],
      titles_at(_tree))
check("off: no stash leak into output", "_skeleton_material" not in _toc, list(_toc))

with use_pack({"tree": {"toc_skeleton_materialize": True}}):
    # ── 2. No stash (not a slice book): inert under the flag ──
    print("\nR21 non-slice inertness under flag")
    _tree, b1, b2, b3, b4 = slice_tree()
    _toc = slice_toc(b1, b2, b3, b4)
    _toc.pop("_skeleton_material")
    materialize_toc_skeleton(_tree, _toc)
    check("no material -> no 卷 shell", find(_tree, "第一卷") is None)

    # ── 3. Materialization: 卷 shells + re-home + level ladder ──
    print("\nR21 materialization (slice book)")
    _tree, b1, b2, b3, b4 = slice_tree()
    _toc = slice_toc(b1, b2, b3, b4)
    materialize_toc_skeleton(_tree, _toc)

    j1 = find(_tree, "第一卷")
    check("卷一 skeleton exists", j1 is not None)
    check("卷一 level = root+1", j1 and j1["level"] == 1, j1 and j1["level"])
    check("卷一 anchored at first linked page", j1 and j1["location"] == [{"page": 5}],
          j1 and j1["location"])
    check("卷一 placed after 凡例 by page", [c["title"] for c in _tree["children"]][:2] ==
          ["凡例", "第一卷"], [c["title"] for c in _tree["children"]])
    check("编1..编4 re-homed under 卷一 in TOC order",
          [c["title"] for c in j1["children"]] == ["第一编 地质", "第二编 气候", "第三编 土壤", "第四编 水文"],
          [c["title"] for c in j1["children"]])
    check("编 levels all 卷+1 (drifted 编4 lifted)",
          [c["level"] for c in j1["children"]] == [2, 2, 2, 2], [c["level"] for c in j1["children"]])
    check("编4 subtree shifted down", find(_tree, "第一章 河流")["level"] == 3,
          find(_tree, "第一章 河流")["level"])
    check("correctly nested 编1 章 untouched", find(_tree, "第一章 岩性")["level"] == 3,
          find(_tree, "第一章 岩性")["level"])
    check("编4 detached from 编3", find(b3, "第四编 水文") is None)

    j2 = find(_tree, "第二卷")
    check("卷二 shell at root tail", j2 in _tree["children"] and j2 is _tree["children"][-1],
          [c["title"] for c in _tree["children"]])
    check("卷二 shell has no location", j2["location"] == [], j2["location"])
    b12 = find(_tree, "第十二编 农 业")
    check("编12 shell under 卷二", b12 in j2["children"])
    check("编12 level = 卷二+1 (type sets no level)", b12["level"] == 2, b12["level"])
    z12 = find(_tree, "第一章 种植业")
    check("material 章 under 编12 at level 3", z12 is not None and z12["level"] == 3 and z12 in b12["children"],
          z12["level"] if z12 else None)
    check("skeleton nodes marked", j1.get("toc_skeleton") and b12.get("toc_skeleton"))

    # P3 boundary: in-slice unlinked entry WITH a page is NOT fabricated.
    check("missing in-slice heading NOT materialized", find(_tree, "第五章 缺失") is None)
    check("stash consumed", "_skeleton_material" not in _toc)

    # ── 4. Intra-volume TOC: header re-anchors, duplicates place once ──
    print("\nR21 intra-volume TOC duplicate listings")
    _tree, b1, b2, b3, b4 = slice_tree()
    _toc = slice_toc(b1, b2, b3, b4)
    _toc["entries"].append(orig_entry("第一卷", 81, 12))        # in-volume TOC header line
    _toc["entries"].append(linked_entry(b1, 5, 13))             # 编1 listed again below it
    materialize_toc_skeleton(_tree, _toc)
    j1 = find(_tree, "第一卷")
    check("no duplicate 卷 nodes", [c["title"] for c in _tree["children"]].count("第一卷") == 1,
          [c["title"] for c in _tree["children"]])
    check("编1 appears once under 卷一",
          [c["title"] for c in j1["children"]].count("第一编 地质") == 1,
          [c["title"] for c in j1["children"]])
    check("编1 children intact", [c["title"] for c in j1["children"][0]["children"]] == ["第一章 岩性"],
          j1["children"][0]["children"])


# ── 5. Filter hands the removed entries out as material ────────
print("\nR21 slice filter returns removed material")
_ftree = node("Doc", 1, children=[node("x", 140, level=1)])
_fentries = [
    {"title": "linked", "source": "original", "page": 140, "content_page": 140,
     "linked_score": 0.9, "linked_body_page": 140},
    {"title": "far out", "source": "original", "page": 4000, "content_page": 4000},
]
_k, _r, _rng, _re = _filter_out_of_slice_entries(_ftree, _fentries)
check("filter returns removed entries as 4th value", _r == 1 and len(_re) == 1 and
      _re[0]["title"] == "far out", (_r, [e["title"] for e in _re]))


def test_script_checks_passed():
    assert FAIL == 0, f"{FAIL} checks failed (see output)"
