#!/usr/bin/env python3
"""Unit tests for same-type sibling level alignment (docs §2.8).

Pointwise/viterbi infer levels per point, so two titles of the same
numbering class (both 第X章, both 1.1-style, …) can drift onto different
levels.  align_sibling_levels collapses such drift deterministically:
majority level per class, ties broken by reading order.
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from get_json_tree import align_sibling_levels
from toc_rules import use_pack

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


def node(title, level, blocks=None, children=None):
    return {
        "type": "text",
        "title": title,
        "level": level,
        "block_index": blocks if blocks is not None else [],
        "children": children or [],
    }


def make_tree(*nodes):
    return {"children": list(nodes)}


def levels(tree):
    out = []

    def _walk(n):
        for c in n.get("children", []):
            if c.get("type") == "text":
                out.append((c["title"], c["level"]))
            _walk(c)
    _walk(tree)
    return out


# ── 1. chapter class converges onto the majority level ───────────────────
print("\n=== 1. 第X章 majority convergence ===")
tree = make_tree(
    node("第一章 总论", 2, [10]),
    node("第二章 正文", 1, [50]),
    node("第三章 附录", 1, [90]),
)
tree, decisions = align_sibling_levels(tree)
check("all chapters on majority L1",
      levels(tree) == [("第一章 总论", 1), ("第二章 正文", 1), ("第三章 附录", 1)],
      levels(tree))
check("one decision recorded", len(decisions) == 1, decisions)
d = decisions[0] if decisions else None
check("decision fields",
      d is not None
      and d.block_index == 10
      and d.vlm_level == 2 and d.final_level == 1
      and d.corrected and d.reason == "sibling align (c:章)"
      and d.signals[0].source == "sibling"
      and d.signals[0].confidence == 1.0
      and d.signals[0].detail == "class=c:章 majority 2/3",
      d)

# ── 2. d:2 (1.1-style) class converges ───────────────────────────────────
print("\n=== 2. dotted class majority ===")
tree = make_tree(
    node("1.1 范围", 2, [1]),
    node("1.2 引用", 2, [5]),
    node("2.1 术语", 3, [9]),
)
tree, decisions = align_sibling_levels(tree)
check("d:2 converges onto L2",
      levels(tree) == [("1.1 范围", 2), ("1.2 引用", 2), ("2.1 术语", 2)],
      levels(tree))
check("one decision for 2.1",
      len(decisions) == 1 and decisions[0].block_index == 9
      and decisions[0].reason == "sibling align (d:2)",
      decisions)

# ── 3. tie → level of the first member in reading order ──────────────────
print("\n=== 3. tie broken by reading order ===")
tree = make_tree(
    node("第一章 甲", 2, [1]),
    node("第二章 乙", 1, [2]),
)
tree, decisions = align_sibling_levels(tree)
check("tie → first member's level (L2)",
      levels(tree) == [("第一章 甲", 2), ("第二章 乙", 2)], levels(tree))
check("tie moves the later member",
      len(decisions) == 1 and decisions[0].vlm_level == 1
      and decisions[0].final_level == 2, decisions)

# ── 4. no drift → no-op, no decisions ────────────────────────────────────
print("\n=== 4. no drift is a no-op ===")
tree = make_tree(
    node("第一章 甲", 1, [1]),
    node("第二章 乙", 1, [2]),
    node("1.1 范围", 2, [3]),
    node("1.2 引用", 2, [4]),
)
tree, decisions = align_sibling_levels(tree)
check("levels untouched",
      levels(tree) == [("第一章 甲", 1), ("第二章 乙", 1),
                       ("1.1 范围", 2), ("1.2 引用", 2)], levels(tree))
check("no decisions", decisions == [], decisions)

# ── 5. pack override rolls the pass back ─────────────────────────────────
print("\n=== 5. levels.sibling_align=false rollback switch ===")
tree = make_tree(node("第一章 甲", 2, [1]), node("第二章 乙", 1, [2]))
with use_pack({"levels": {"sibling_align": False}}):
    tree, decisions = align_sibling_levels(tree)
check("disabled → no-op",
      levels(tree) == [("第一章 甲", 2), ("第二章 乙", 1)] and decisions == [],
      (levels(tree), decisions))

# ── 6. demoted / unnumbered / level<=0 nodes never participate ───────────
print("\n=== 6. non-participating nodes ===")
tree = make_tree(
    node("", 2, [1]),                      # demoted body chunk
    node("第一章 甲", 2, [2]),
    node("第二章 乙", 2, [3]),             # already consistent
    node("绪论", 1, [4]),                  # unnumbered, own no-class
    node("第一章 附注", 1, [5], children=[node("无题节点", 3, [6])]),
)
tree, decisions = align_sibling_levels(tree)
check("demoted node level untouched", tree["children"][0]["level"] == 2)
check("consistent class untouched",
      tree["children"][1]["level"] == 2 and tree["children"][2]["level"] == 2)
check("unnumbered untouched", tree["children"][3]["level"] == 1)
check("nested untitled child untouched",
      tree["children"][4]["children"][0]["level"] == 3)
check("c:章 class (第一章 甲/附注, dups) → majority L2",
      tree["children"][4]["level"] == 2 and len(decisions) == 1
      and decisions[0].reason == "sibling align (c:章)",
      (levels(tree), decisions))

# ── 7. 编/卷 class (aligner-local extension of the shared signature) ─────
print("\n=== 7. 第X编 class ===")
tree = make_tree(
    node("第一编 通史", 1, [1]),
    node("第二编 专史", 2, [2]),
    node("第三编 人物", 2, [3]),
)
tree, decisions = align_sibling_levels(tree)
check("c:编 converges onto L2",
      levels(tree) == [("第一编 通史", 2), ("第二编 专史", 2), ("第三编 人物", 2)],
      levels(tree))
check("one decision with class=c:编",
      len(decisions) == 1
      and decisions[0].signals[0].detail == "class=c:编 majority 2/3",
      decisions)

# ── 8. separate classes align independently ──────────────────────────────
print("\n=== 8. independent classes ===")
tree = make_tree(
    node("第一章 甲", 1, [1]),
    node("第二章 乙", 2, [2]),
    node("1.1 范围", 3, [3]),
    node("1.2 引用", 4, [4]),
)
tree, decisions = align_sibling_levels(tree)
check("c:章 and d:2 aligned separately",
      levels(tree) == [("第一章 甲", 1), ("第二章 乙", 1),
                       ("1.1 范围", 3), ("1.2 引用", 3)], levels(tree))
check("two decisions, one per class",
      len(decisions) == 2
      and {d.reason for d in decisions} == {"sibling align (c:章)",
                                            "sibling align (d:2)"},
      decisions)

# ── pytest wrapper ───────────────────────────────────────────────────────
def test_script_checks_passed():
    assert FAIL == 0, f"{FAIL} check(s) failed (see script output)"


if __name__ == "__main__":
    print(f"\n{PASS} passed, {FAIL} failed")
    sys.exit(1 if FAIL else 0)
