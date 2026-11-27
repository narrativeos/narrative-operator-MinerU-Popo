#!/usr/bin/env python3
"""R21 inertness on the non-slice gold cases + weihai product invariants.

The three whole-book cases must stay byte-identical with
tree.toc_skeleton_materialize on vs off (they are not slice books: the
slice filter never removes anything, so R21 never fires).  weihai IS a
slice book: R21 fires there and the tree changes by design — this check
pins the design invariants (exactly one materialized shell, it is 卷一 —
this book's own position — with no foreign shells and no extra 章 shells).
"""
import json
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(__file__))
from get_json_tree.tree_build import build_tree_from_raw
from toc_rules import use_pack

GOLD = "../gold"
CASES = ["chubanxue_jichu-r19", "chubanxue_jichu_jiaocheng-r19", "shandong_nianjian2019-r19"]
R21 = {"tree": {"toc_skeleton_materialize": True}}


def norm(t):
    return json.dumps(t, sort_keys=True, ensure_ascii=False)


def build(case, pack):
    raw = json.load(open(os.path.join(GOLD, case, "input.json")))
    with use_pack(pack):
        return build_tree_from_raw(raw)


def walk(node):
    yield node
    for c in node.get("children", []):
        yield from walk(c)


def class_count(t):
    c = Counter()
    for n in walk(t):
        ti = str(n.get("title", ""))
        for cls in ("编", "章", "节", "卷"):
            if ti.startswith("第") and cls in ti[:5]:
                c[cls] += 1
                break
    return c


ok = True
for case in CASES:
    a = build(case, {})
    b = build(case, R21)
    same_tree = norm(a["tree"]) == norm(b["tree"])
    same_toc = norm(a["toc"]) == norm(b["toc"])
    print(f"{case}: tree {'IDENTICAL' if same_tree else 'DIFFERS'} / "
          f"toc {'IDENTICAL' if same_toc else 'DIFFERS'}")
    ok = ok and same_tree and same_toc

raw = json.load(open(os.path.join(GOLD, "weihai_shizhi_v1-r19", "input.json")))
with use_pack(R21):
    t = build_tree_from_raw(raw)["tree"]
shells = [n for n in walk(t) if n.get("toc_skeleton")]
shell_titles = sorted({str(n.get("title")) for n in shells})
counts = dict(class_count(t))
print(f"weihai R21: shells={shell_titles} counts={counts}")
invariants = (
    shell_titles == ["第一卷"]
    and len(shells) == 1
    and shells[0].get("location")
    and counts.get("章") == 58
    and counts.get("编") == 21
)
print("weihai invariants:", "PASS" if invariants else "FAIL")
print("RESULT:", "PASS" if ok and invariants else "FAIL")
sys.exit(0 if ok and invariants else 1)
