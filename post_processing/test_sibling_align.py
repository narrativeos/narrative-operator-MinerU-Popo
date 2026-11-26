#!/usr/bin/env python3
"""Unit tests for the type-first class level pipeline (docs §2.8 / §2.9).

Pointwise/viterbi infer levels per point, so two titles of the same
numbering class (both 第X章, both 1.1-style, …) can drift onto different
levels.  The pipeline fixes this by TYPE FIRST: S01 converges same-class
siblings (optionally anchored on the TOC level map), R01 ranks different
classes onto strictly different levels, O01 reconciles numbering-vs-document
order at the level only, O02 records 第X sequence gaps.  Node positions are
never moved; rebalance_tree asserts the per-parent sibling order (F01).
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from get_json_tree import (
    _normalize_title,
    align_sibling_levels,
    assign_class_rank_levels,
    gap_fill_class_sequences,
    rebalance_tree,
    run_class_level_pipeline,
    validate_class_sequence,
)
from get_json_tree.back_matter import _assert_sibling_document_order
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
with use_pack({"levels": {"sibling_align": True}}):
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
      and d.signals[0].source == "converge"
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
with use_pack({"levels": {"sibling_align": True}}):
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
with use_pack({"levels": {"sibling_align": True}}):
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
with use_pack({"levels": {"sibling_align": True}}):
    tree, decisions = align_sibling_levels(tree)
check("levels untouched",
      levels(tree) == [("第一章 甲", 1), ("第二章 乙", 1),
                       ("1.1 范围", 2), ("1.2 引用", 2)], levels(tree))
check("no decisions", decisions == [], decisions)

# ── 5. pack override rolls the pass back ───────────────────────────────────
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
with use_pack({"levels": {"sibling_align": True}}):
    tree, decisions = align_sibling_levels(tree)
check("demoted node level untouched", tree["children"][0]["level"] == 2)
check("consistent class untouched",
      tree["children"][1]["level"] == 2 and tree["children"][2]["level"] == 2)
check("unnumbered untouched", tree["children"][3]["level"] == 1)
check("nested untitled child untouched",
      tree["children"][4]["children"][0]["level"] == 3)
# R18: the duplicate 第一章 (sequence 1,2,1 in doc order) contradicts the
# ordering authority, so the whole c:章 group yields nothing — the 附注
# level fix is the seq stage's (O01) job, not S01's convergence.
check("c:章 class (第一章 甲/附注, dups) → R18 skips the incoherent class",
      tree["children"][4]["level"] == 1 and decisions == [],
      (levels(tree), decisions))

# ── 7. 编/卷 class (aligner-local extension of the shared signature) ─────
print("\n=== 7. 第X编 class ===")
tree = make_tree(
    node("第一编 通史", 1, [1]),
    node("第二编 专史", 2, [2]),
    node("第三编 人物", 2, [3]),
)
with use_pack({"levels": {"sibling_align": True}}):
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
with use_pack({"levels": {"sibling_align": True}}):
    tree, decisions = align_sibling_levels(tree)
check("c:章 and d:2 aligned separately",
      levels(tree) == [("第一章 甲", 1), ("第二章 乙", 1),
                       ("1.1 范围", 3), ("1.2 引用", 3)], levels(tree))
check("two decisions, one per class",
      len(decisions) == 2
      and {d.reason for d in decisions} == {"sibling align (c:章)",
                                            "sibling align (d:2)"},
      decisions)

# ── 9. S01 anchor priority (levels.sibling_anchor) ────────────────────
print("\n=== 9. S01 TOC-anchor priority ===")
anchor = {_normalize_title("第一章 甲"): 2}
tree = make_tree(
    node("第一章 甲", 1, [1]),
    node("第二章 乙", 1, [2]),
    node("第三章 丙", 2, [3]),
)
with use_pack({"levels": {"sibling_align": True, "sibling_anchor": True}}):
    tree, decisions = align_sibling_levels(tree, level_anchor=anchor)
check("anchor majority beats body majority → all L2",
      levels(tree) == [("第一章 甲", 2), ("第二章 乙", 2), ("第三章 丙", 2)],
      levels(tree))
check("anchor decision detail",
      len(decisions) == 2
      and decisions[0].signals[0].source == "converge"
      and decisions[0].signals[0].detail == "class=c:章 anchor=toc 1/3"
      and decisions[0].reason == "sibling align (c:章)", decisions)
tree = make_tree(
    node("第一章 甲", 1, [1]),
    node("第二章 乙", 1, [2]),
    node("第三章 丙", 2, [3]),
)
with use_pack({"levels": {"sibling_align": True}}):
    tree, decisions = align_sibling_levels(tree, level_anchor=anchor)
check("anchor gate off → body majority (status quo)",
      levels(tree) == [("第一章 甲", 1), ("第二章 乙", 1), ("第三章 丙", 1)]
      and decisions[0].signals[0].detail == "class=c:章 majority 2/3",
      (levels(tree), decisions))

# ── 10. R01 inter-class rank (levels.class_rank) ───────────────────
print("\n=== 10. R01 class rank ===")
tree = make_tree(
    node("第一章 甲", 1, [1]),
    node("1.1 范围", 1, [2]),
    node("1.2 引用", 1, [3]),
)
with use_pack({"levels": {"class_rank": True}}):
    tree, decisions = assign_class_rank_levels(tree)
check("same estimate → later class pushed deeper (c:章 L1, d:2 L2)",
      levels(tree) == [("第一章 甲", 1), ("1.1 范围", 2), ("1.2 引用", 2)],
      levels(tree))
check("rank decision fields",
      len(decisions) == 2
      and {d.reason for d in decisions} == {"class rank (d:2)"}
      and decisions[0].signals[0].source == "rank"
      and decisions[0].signals[0].detail == "class=d:2 estimate=1 assigned=2",
      decisions)
check("class_rank off (default) → no-op",
      assign_class_rank_levels(make_tree(node("第一章 甲", 1, [1]), node("1.1 甲", 1, [2])))[1] == [])
tree = make_tree(node("第一章 甲", 1, [1]), node("1.1 范围", 1, [2]))
with use_pack({"levels": {"class_rank": True}}):
    tree, decisions = assign_class_rank_levels(tree, level_anchor={_normalize_title("1.1 范围"): 3})
check("anchor estimate drives rank",
      levels(tree) == [("第一章 甲", 1), ("1.1 范围", 3)], levels(tree))

# ── 11. O01 sequence check (levels only, never positions) ────────────
print("\n=== 11. O01 sequence check ===")
tree = make_tree(
    node("第一章 甲", 1, [1]),
    node("第三章 丙", 1, [2]),
    node("第二章 乙", 2, [3]),
)
pos_before = [id(n) for n in tree["children"]]
with use_pack({"levels": {"seq_level": True}}):
    tree, decisions = validate_class_sequence(tree)
check("inverted 第二章 converged onto class level L1",
      levels(tree) == [("第一章 甲", 1), ("第三章 丙", 1), ("第二章 乙", 1)],
      levels(tree))
check("positions untouched (document order preserved)",
      [id(n) for n in tree["children"]] == pos_before)
check("seq decision recorded",
      len(decisions) == 1 and decisions[0].signals[0].source == "seq"
      and decisions[0].corrected
      and decisions[0].reason == "sequence check (c:章)", decisions)
tree = make_tree(
    node("第一章 甲", 1, [1]),
    node("第三章 丙", 1, [2]),
    node("第二章 乙", 1, [3]),
)
with use_pack({"levels": {"seq_level": True}}):
    tree, decisions = validate_class_sequence(tree)
check("inversion at target level → corrected=false", len(decisions) == 1
      and not decisions[0].corrected
      and decisions[0].signals[0].source == "seq", decisions)
tree, decisions = validate_class_sequence(
    make_tree(node("第一章 甲", 1, [1]), node("第三章 丙", 1, [2]), node("第二章 乙", 2, [3])))
check("seq_level off (default) → no-op",
      decisions == [] and levels(tree)[-1] == ("第二章 乙", 2), decisions)

# ── 12. O02 sequence gaps (detect only) ────────────────────────────
print("\n=== 12. O02 sequence gaps ===")
tree = make_tree(node("第一章 甲", 1, [1]), node("第四章 丁", 1, [4]))
with use_pack({"levels": {"gap_fill": True}}):
    tree, decisions = gap_fill_class_sequences(tree)
check("two gaps recorded, tree untouched",
      levels(tree) == [("第一章 甲", 1), ("第四章 丁", 1)]
      and len(decisions) == 2
      and all(d.signals[0].source == "gap" and not d.corrected for d in decisions)
      and decisions[0].signals[0].detail == "missing c:章 #2: no evidence in TOC or body",
      decisions)
with use_pack({"levels": {"gap_fill": True}}):
    tree, decisions = gap_fill_class_sequences(
        tree, toc_entries=[{"title": "第二章 乙"}, {"title": "3 附录"}])
check("TOC evidence annotated",
      len(decisions) == 2
      and decisions[0].signals[0].detail == "missing c:章 #2: in TOC but no body node"
      and decisions[1].signals[0].detail == "missing c:章 #3: no evidence in TOC or body",
      decisions)
tree, decisions = gap_fill_class_sequences(
    make_tree(node("1.1 甲", 2, [1]), node("2.1 乙", 2, [2])))
check("gap_fill off (default) → no-op", decisions == [], decisions)
tree, decisions = gap_fill_class_sequences(
    make_tree(node("第一章 甲", 1, [1]), node("第六十章 乙", 1, [2])))
check("pathological span skipped", decisions == [], decisions)

# ── 13. pipeline with new gates off == the §2.8 pass ─────────────────
print("\n=== 13. pipeline default-off == §2.8 status quo ===")
tree = make_tree(node("第一章 甲", 2, [1]), node("第二章 乙", 1, [2]))
with use_pack({"levels": {"sibling_align": True}}):
    tree, decisions = run_class_level_pipeline(tree, level_anchor={}, toc_entries=[])
check("only the S01 convergence fires",
      levels(tree) == [("第一章 甲", 2), ("第二章 乙", 2)]
      and len(decisions) == 1
      and decisions[0].signals[0].source == "converge", decisions)

# ── 14. F01 document-order invariant ───────────────────────────────
print("\n=== 14. F01 document-order assertion ===")
a, b = node("第一章 甲", 1, [1]), node("第二章 乙", 1, [2])
try:
    _assert_sibling_document_order(make_tree(b, a), [a, b])
    raised = False
except RuntimeError:
    raised = True
check("re-ordered siblings → RuntimeError", raised)
tree = make_tree(
    node("第一章 甲", 1, [1]),
    node("1.1 范围", 2, [2]),
    node("第二章 乙", 1, [3]),
)
rebalanced = rebalance_tree(tree)
check("normal rebalance keeps per-parent sibling order",
      [c["title"] for c in rebalanced["children"]] == ["第一章 甲", "第二章 乙"]
      and [c["title"] for c in rebalanced["children"][0]["children"]] == ["1.1 范围"],
      rebalanced)

# ── 15. R16 instance-scoped classes: parallel instances never merge ────
print("\n=== 15. instance-scoped S01 (convergence inside one instance) ===")
# 志书重复子树: 节 under 编 share the chain (c:编) and align together;
# 节 inside a typed 表 title (n:1) form their own class and never flatten
# with the running-text 节 — the context is the ancestor-type chain.
tree = make_tree(
    node("第一编 通史", 1, [1], children=[
        node("第一节 甲", 2, [2]),
        node("第二节 乙", 2, [3]),
    ]),
    node("第二编 专史", 1, [4], children=[
        node("2007 年机构设置表", 5, [5], children=[
            node("第一节 丙", 7, [6]),
            node("第二节 丁", 8, [7]),
        ]),
    ]),
)
with use_pack({"levels": {"sibling_align": True}}):
    tree, decisions = align_sibling_levels(tree)
check("in-table 节 never flatten with running-text 节",
      [c["level"] for c in tree["children"][0]["children"]] == [2, 2]
      and [c["level"] for c in tree["children"][1]["children"][0]["children"]] == [7, 7],
      levels(tree))
check("scoped detail carries the ancestor chain",
      len(decisions) == 1
      and decisions[0].signals[0].detail == "class=c:节 majority 1/2 scope=c:编>n:1",
      decisions)
check("positions untouched", [c["title"] for c in tree["children"]] == ["第一编 通史", "第二编 专史"],
      levels(tree))
# convergence inside ONE instance: siblings under the same 章 converge;
# the same-position sibling 1.x under a DIFFERENT 章 instance is a separate
# class and must not be pulled (the R13 textbook "同构异深" case).
tree = make_tree(
    node("第一章 甲", 1, [1], children=[node("1.1 乙", 2, [2]), node("1.2 丁", 3, [4])]),
    node("第二章 丙", 1, [3], children=[node("1.3 戊", 5, [6])]),
)
with use_pack({"levels": {"sibling_align": True}}):
    tree, decisions = align_sibling_levels(tree)
check("in-instance siblings converge; parallel instance untouched",
      tree["children"][0]["children"][0]["level"] == 2
      and tree["children"][0]["children"][1]["level"] == 2
      and tree["children"][1]["children"][0]["level"] == 5
      and len(decisions) == 1
      and decisions[0].signals[0].detail == "class=d:2 majority 1/2 scope=c:章",
      (levels(tree), decisions))
# an UNTYPED container is its own instance too: its children never merge
# with root-level members of the same class (no merging, so no root-level
# tie behaviour to pin here — the §1-§14 root cases stay verbatim).
tree = make_tree(
    node("绪论", 1, [1], children=[node("第一章 甲", 3, [2])]),
    node("第二章 乙", 1, [3]),
)
with use_pack({"levels": {"sibling_align": True}}):
    tree, decisions = align_sibling_levels(tree)
check("untyped container counts as an instance → no merge, no decisions",
      tree["children"][0]["children"][0]["level"] == 3
      and tree["children"][1]["level"] == 1
      and decisions == [],
      (levels(tree), decisions))
# O01 win: 节 numbering restarting per 编 instance restarts the inversion
# scan too — no corrected=false noise across parallel instances (the R15
# signature-chain scope flagged the second 编's 第一节 as an inversion).
tree = make_tree(
    node("第一编 甲", 1, [1], children=[node("第一节 乙", 5, [2]), node("第二节 丙", 5, [3])]),
    node("第二编 丁", 1, [4], children=[node("第一节 戊", 5, [5])]),
)
with use_pack({"levels": {"seq_level": True}}):
    tree, decisions = validate_class_sequence(tree)
check("numbering restart per instance → no inversion noise", decisions == [], decisions)

# ── 16. R15 class exclusion (levels.class_excluded_patterns) ───────────
print("\n=== 16. class exclusion ===")
# "2007 年…设置表" lands in the same n:1 class as stray fragment titles;
# excluding the 表 titles keeps them at their depth while the real 期刊类
# converges without them — the nodes stay in the tree, only membership goes.
tree = make_tree(
    node("3 期刊发表论著目录", 2, [1]),
    node("2007 年机构设置表", 8, [2]),
    node("5 获奖情况", 2, [3]),
)
with use_pack({"levels": {"sibling_align": True, "class_excluded_patterns": [r"^\d{4}\s*年.*表$"]}}):
    tree, decisions = align_sibling_levels(tree)
check("excluded title keeps its level, class converges without it",
      tree["children"][1]["level"] == 8
      and tree["children"][0]["level"] == 2 and tree["children"][2]["level"] == 2
      and len(decisions) == 0,
      (levels(tree), decisions))
with use_pack({"levels": {"sibling_align": True}}):
    tree, decisions = align_sibling_levels(tree)
# R18: with the guard this group (values 3, 2007, 5) is non-monotonic in
# document order, so the default pack already skips it — nothing to exclude
check("default (empty patterns) → R18 guard skips the incoherent group",
      tree["children"][1]["level"] == 8 and len(decisions) == 0,
      (levels(tree), decisions))
# exclusion removes membership only: an excluded node's signature still
# identifies the context, so its children scope like any typed ancestor.
tree = make_tree(
    node("2007 年机构设置表", 5, [1], children=[
        node("一、甲", 5, [2]),
        node("二、乙", 7, [3]),
    ]),
)
with use_pack({"levels": {"sibling_align": True, "class_excluded_patterns": [r"^\d{4}\s*年.*表$"]}}):
    tree, decisions = align_sibling_levels(tree)
check("excluded parent still counts in the scope chain",
      tree["children"][0]["children"][0]["level"] == 5
      and tree["children"][0]["children"][1]["level"] == 5
      and decisions[0].signals[0].detail.endswith(" scope=n:1"),
      (levels(tree), decisions))

# ── 17. R18 sequence-coherence guard ───────────────────────────────────
print("\n=== 17. R18 guard: incoherent group yields nothing ===")
# 山东年鉴-style root-level n:1 group: a body-text fragment starting with a
# numeral joins the 期刊类 by name shape; the group's own sequence
# (7, 3, 2018) is non-monotonic in document order, so the ordering
# authority contradicts itself and S01 must not move ANY member
# (pre-R18 the 3/2018 pair flattened onto level 1).
tree = make_tree(
    node("7 家期刊发表论著", 1, [1]),
    node("3 专利授权情况", 5, [2]),
    node("2018 年初获奖统计", 5, [3]),
)
with use_pack({"levels": {"sibling_align": True}}):
    tree, decisions = align_sibling_levels(tree)
check("non-monotonic class sequence → group skipped, no decisions",
      [c["level"] for c in tree["children"]] == [1, 5, 5] and decisions == [],
      (levels(tree), decisions))
# the monotonic side is already pinned in §15: a coherent d:2 group under a
# 章 still converges with its verbatim detail string, guard notwithstanding.

# ── pytest wrapper ───────────────────────────────────────────────────────
def test_script_checks_passed():
    assert FAIL == 0, f"{FAIL} check(s) failed (see script output)"


if __name__ == "__main__":
    print(f"\n{PASS} passed, {FAIL} failed")
    sys.exit(1 if FAIL else 0)
