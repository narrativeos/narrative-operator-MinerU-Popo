#!/usr/bin/env python3
"""Regression tests for tree-noise cleanup (Phase 4).

Two noise patterns are covered:

1. 'Default Title' placeholder nodes — text that appeared before the first
   heading (a standard-number line, a repeated document title).  Short/empty
   ones are dropped (children re-parented); long ones are kept.

2. Running-header duplicates — the same heading repeated at the top of the
   following page (misclassified as a heading).  The later node is merged
   into the earlier one so no body text is lost.  Legitimate same-title
   sections (per-chapter 参考文献, per-machine 1.概述) are spaced by several
   pages and/or sit mid-page, so they must be preserved.
"""

import sys, os

sys.path.insert(0, os.path.dirname(__file__))

from get_json_tree import _clean_tree_noise, _is_running_header_dup
from toc_rules import use_pack

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  PASS  {name}")
    else: FAIL += 1; print(f"  FAIL  {name}  {detail}")


def node(title, page, y0=0.3, content="", level=1, children=None, ntype="text"):
    return {
        "type": ntype, "title": title, "content": content, "level": level,
        "location": [{"bbox": [0.1, y0, 0.9, y0 + 0.05], "page": page}],
        "block_index": [page], "block_ids": [], "children": children or [],
    }


def titles_at(node, depth=0, out=None):
    if out is None: out = []
    out.append((depth, node.get("title")))
    for c in node.get("children", []):
        titles_at(c, depth + 1, out)
    return out


# ── 1. 'Default Title' nodes ──────────────────────────────────
print("\n'Default Title' placeholder nodes")

# Short content (standard-number line) -> dropped, children re-parented.
_root = node("Doc", 1, children=[
    node("Default Title", 4, content="T/CADPA 003—2026", children=[
        node("1 范围", 4, level=1),
    ]),
    node("2 规范性引用文件", 4, level=1),
])
_clean_tree_noise(_root)
_t = [x[1] for x in titles_at(_root)]
check("short Default Title dropped", "Default Title" not in _t, _t)
check("its child 1 范围 re-parented to root", "1 范围" in _t, _t)
check("sibling 2 规范性引用文件 kept", "2 规范性引用文件" in _t, _t)

# Empty content -> dropped.
_root2 = node("Doc", 1, children=[
    node("Default Title", 4, content=""),
    node("1 范围", 4, level=1),
])
_clean_tree_noise(_root2)
_t2 = [x[1] for x in titles_at(_root2)]
check("empty Default Title dropped", "Default Title" not in _t2, _t2)

# Long content (real preface) -> kept.
_long = "前言：本标准规定了科技图书内容对象交互应用的要求，适用于各类科技图书。"
_root3 = node("Doc", 1, children=[
    node("Default Title", 4, content=_long),
    node("1 范围", 4, level=1),
])
_clean_tree_noise(_root3)
_t3 = [x[1] for x in titles_at(_root3)]
check("long Default Title (preface) kept", "Default Title" in _t3, _t3)


# ── 2. Running-header duplicates ──────────────────────────────
print("\nrunning-header duplicates")

# Sibling case: same title on contiguous pages, later at top of page.
_root = node("Doc", 1, children=[
    node("6 内容对象的要求", 5, y0=0.3, content="sec6 body p5", children=[
        node("6.1 一般要求", 5, level=2),
    ]),
    node("6 内容对象的要求", 6, y0=0.05, content="sec6 body p6", children=[
        node("6.8 思维导图", 6, level=2),
    ]),
    node("7 呈现与交互功能", 6, y0=0.4, level=1),
])
_clean_tree_noise(_root)
_t = [x[1] for x in titles_at(_root)]
check("sibling running header merged (one 6 left)",
      _t.count("6 内容对象的要求") == 1, _t)
check("7 呈现与交互功能 kept", "7 呈现与交互功能" in _t, _t)
_sec6 = _root["children"][0]
check("merged node keeps both pages' content",
      "sec6 body p5" in _sec6["content"] and "sec6 body p6" in _sec6["content"],
      _sec6["content"])
check("merged node keeps both pages' children",
      {c["title"] for c in _sec6["children"]} == {"6.1 一般要求", "6.8 思维导图"},
      [c["title"] for c in _sec6["children"]])
check("merged node spans pages 5-6",
      _sec6["location"][0]["page"] == 5 and _sec6["location"][-1]["page"] == 6,
      [l["page"] for l in _sec6["location"]])


# Child case: running header mis-leveled as a child of the same-titled parent.
_root2 = node("Doc", 1, children=[
    node("6 内容对象的要求", 5, y0=0.3, content="p5", children=[
        node("6.1 一般要求", 5, level=2),
        node("6 内容对象的要求", 6, y0=0.05, content="p6", level=2, children=[
            node("6.8 思维导图", 6, level=3),
        ]),
    ]),
])
_clean_tree_noise(_root2)
_sec6 = _root2["children"][0]
_t2 = [x[1] for x in titles_at(_sec6)]
check("child running header merged into parent",
      _t2.count("6 内容对象的要求") == 1, _t2)
check("child's child 6.8 re-homed under parent", "6.8 思维导图" in _t2, _t2)
check("child's content preserved", "p6" in _sec6["content"], _sec6["content"])

# 3-page running header (P, P+1, P+2) all merge into the first.
_root3 = node("Doc", 1, children=[
    node("8 规格及数据", 7, y0=0.3, content="p7"),
    node("8 规格及数据", 8, y0=0.05, content="p8"),
    node("8 规格及数据", 9, y0=0.05, content="p9"),
    node("9 封装与命名", 9, y0=0.4),
])
_clean_tree_noise(_root3)
_t3 = [x[1] for x in titles_at(_root3)]
check("3-page running header collapses to one node",
      _t3.count("8 规格及数据") == 1, _t3)
_sec8 = _root3["children"][0]
check("all three pages' content preserved",
      all(p in _sec8["content"] for p in ("p7", "p8", "p9")), _sec8["content"])


# ── 3. Legitimate duplicates must be preserved ────────────────
print("\nlegitimate same-title sections preserved")

# Per-chapter 参考文献: same title, far-apart pages.
_root = node("Doc", 1, children=[
    node("参 考 文 献", 208, y0=0.11, content="refs ch1"),
    node("参 考 文 献", 399, y0=0.41, content="refs ch2"),
])
_clean_tree_noise(_root)
check("far-apart 参考文献 both kept",
      len([x for x in titles_at(_root) if x[1] == "参 考 文 献"]) == 2,
      titles_at(_root))

# Per-machine 1.概述: same title, contiguous pages but later one MID-page.
_root2 = node("Doc", 1, children=[
    node("1.概述", 336, y0=0.84, content="machine A overview"),
    node("1.概述", 337, y0=0.50, content="machine B overview"),
])
_clean_tree_noise(_root2)
check("mid-page contiguous 1.概述 both kept",
      len([x for x in titles_at(_root2) if x[1] == "1.概述"]) == 2,
      titles_at(_root2))

# Different parents (per-machine sections under different chapters).
_root3 = node("Doc", 1, children=[
    node("4.5 塑料注射成型机", 327, children=[node("1.概述", 336, level=2)]),
    node("4.6 线型绞车", 340, children=[node("1.概述", 341, level=2)]),
])
_clean_tree_noise(_root3)
check("1.概述 under different chapters both kept",
      len([x for x in titles_at(_root3) if x[1] == "1.概述"]) == 2,
      titles_at(_root3))

# _is_running_header_dup unit checks.
_e = node("6 内容对象的要求", 5, y0=0.3)
check("dup: contiguous+top -> True",
      _is_running_header_dup(_e, node("6 内容对象的要求", 6, y0=0.05)))
check("dup: non-contiguous -> False",
      not _is_running_header_dup(_e, node("6 内容对象的要求", 8, y0=0.05)))
check("dup: mid-page -> False",
      not _is_running_header_dup(_e, node("6 内容对象的要求", 6, y0=0.5)))
check("dup: different title -> False",
      not _is_running_header_dup(_e, node("7 呈现与交互功能", 6, y0=0.05)))
check("dup: Default Title earlier -> False",
      not _is_running_header_dup(node("Default Title", 5), node("Default Title", 6, y0=0.05)))

# ── 3. R20-a numbered-heading fragment merge ──────────────────
print("\nR20-a numbered-heading fragments (tree.numbered_fragment_merge)")


def _frag_tree(a_page=302, b_page=304):
    return node("Doc", 1, children=[
        node("凡例", 100, level=1, children=[
            node("第三编", a_page, level=2),
            node("第三编 人 口", b_page, level=2, children=[
                node("第一章 自然变动", b_page + 2, level=3),
            ]),
        ]),
    ])


# Default (flag off): fragment untouched — both nodes stay.
_r = _frag_tree()
_clean_tree_noise(_r)
_t = [x[1] for x in titles_at(_r)]
check("default: bare fragment NOT merged", "第三编" in _t and "第三编 人 口" in _t, _t)

with use_pack({"tree": {"numbered_fragment_merge": True}}):
    _r = _frag_tree()
    _clean_tree_noise(_r)
    _t = [x[1] for x in titles_at(_r)]
    check("flag: bare fragment folded into named node", "第三编" not in _t, _t)
    check("named node and its subtree kept", "第三编 人 口" in _t and "第一章 自然变动" in _t, _t)
    _b = _r["children"][0]["children"][0]
    check("fragment location absorbed", 302 in [l["page"] for l in _b["location"]], _b["location"])

    # Fragment carrying attached non-text nodes re-homes them BEFORE the
    # named node's own children (document order: fragment's subtree first).
    _r = node("Doc", 1, children=[
        node("第二编", 216, level=1, children=[
            node("表1", 216, level=1, ntype="table"),
        ]),
        node("第二编 自然环境", 218, level=1, children=[
            node("第一章 地质", 218, level=2),
        ]),
    ])
    _clean_tree_noise(_r)
    _titles = [x[1] for x in titles_at(_r)]
    check("fragment children re-homed first",
          _titles[:4] == ["Doc", "第二编 自然环境", "表1", "第一章 地质"], _titles)

    # Descendant pair: bare heading OWNS the named node (编6 body pattern) → skip.
    _r = node("Doc", 1, children=[
        node("第六编", 516, level=1, children=[
            node("第六编 水 利", 518, level=2, children=[
                node("第一章 水源", 520, level=3),
            ]),
        ]),
    ])
    _clean_tree_noise(_r)
    _t = titles_at(_r)
    check("descendant pair skipped (structure untouched)",
          (1, "第六编") in _t and (2, "第六编 水 利") in _t and (3, "第一章 水源") in _t, _t)

    # Page-gap guard: fragment 2+ pages ahead → not merged.
    _r = _frag_tree(a_page=100, b_page=200)
    _clean_tree_noise(_r)
    _t = [x[1] for x in titles_at(_r)]
    check("far-apart pair NOT merged", "第三编" in _t and "第三编 人 口" in _t, _t)

    # Class guard: different numbering token → not merged.
    _r = node("Doc", 1, children=[
        node("第三编", 302, level=1),
        node("第七编 交通运输", 304, level=1),
    ])
    _clean_tree_noise(_r)
    _t = [x[1] for x in titles_at(_r)]
    check("different tokens NOT merged", "第三编" in _t and "第七编 交通运输" in _t, _t)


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
