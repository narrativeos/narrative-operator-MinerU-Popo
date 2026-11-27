#!/usr/bin/env python3
"""R21 相互作用矩阵 (property test, 4 维 × 16 格).

维度: 切片 / TOC 双列 / 编号越档 / 缺编题头 —— R14→R17 与 R21 的 yank 类事故
都来自没踩过的格子。每格用同一套合成书跑 R21-on, 钉七条不变量:

  I1 非切片惰性(无 stash → 树逐字节不变)     I2 in-slice 章父永远是它的编
  I3 level 阶梯处处 = 父+1                 I4 锚定壳 location = 子树最早正文页
  I5 缺题头格不得在 in-slice 编下造壳        I6 同类同值不重复成壳; in-slice 章不落进外壳
  I7 切片格: 编按 TOC 父链挂进卷壳

合成树不能复现真实 weihai 的 re-home 拖拽(那需要全书 TOC 的真实块序),
真实事故面由 test_toc_skeleton_design_acceptance.py 钉。本矩阵防的是未来的回归。
"""

import copy
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))

from get_json_tree import materialize_toc_skeleton  # noqa: E402
from toc_rules import use_pack  # noqa: E402

R21 = {"tree": {"toc_skeleton_materialize": True}}

_NID = [0]


def node(title, page, level, children=None):
    _NID[0] += 1
    return {
        "type": "text", "title": title, "content": "", "level": level,
        "node_id": f"m{_NID[0]}",
        "location": [{"bbox": [0.1, 0.1, 0.9, 0.2], "page": page}] if page else [],
        "block_index": [], "block_ids": [], "children": children or [],
    }


def linked_entry(node_, bi):
    p = node_["location"][0]["page"]
    return {"title": node_["title"], "source": "original", "page": p, "content_page": p,
            "linked_score": 0.9, "linked_body_page": p, "node_ids": [node_["node_id"]],
            "block_index": bi}


def orig_entry(title, page, bi):
    return {"title": title, "source": "original", "page": page, "content_page": page,
            "block_index": bi}


def walk(n):
    yield n
    for c in n.get("children", []):
        yield from walk(c)


def find_parent(root, target, parent=None):
    if root is target:
        return parent
    for c in root.get("children", []):
        r = find_parent(c, target, root)
        if r is not None:
            return r
    return None


def book(slice_=True, dup=False, span=False, miss=False):
    """切片书合成: 卷一正文=编1(章a,b)+编2(章c); 全书 TOC + 卷内 TOC 按维度装配。"""
    _NID[0] = 0
    z1a = node("第一章 岩性", 6, 3)
    z1b = node("第二章 地层", 8, 3)
    bian1 = node("第一编 地质", 5, 2, [z1a, z1b])
    z2 = node("第一章 气候", 21, 3)
    bian2 = node("第二编 气候", 20, 2, [z2])
    root = {"type": "root", "title": "", "content": "", "level": 0, "node_id": "mroot",
            "location": [], "block_index": [], "block_ids": [],
            "children": [node("凡例", 2, 1), bian1, bian2]}

    entries = [orig_entry("第一卷", 0, 1),
               linked_entry(bian1, 2), linked_entry(z1a, 3), linked_entry(z1b, 4),
               linked_entry(bian2, 5), linked_entry(z2, 6)]
    entries.append(orig_entry("第一卷", 0, 20))                 # 卷内 TOC 重复的卷题头
    if not miss:
        entries.append(linked_entry(bian2, 21))                 # 卷内 TOC 的编题头
    entries.append(linked_entry(z2, 22))                        # 缺题头格: 直接挂在卷题头上下文后
    if dup:
        entries.append(linked_entry(bian1, 30))                 # 双列: 再列一遍编1/章a
        entries.append(linked_entry(z1a, 31))
    stash = []
    if slice_:
        if span:
            stash = [orig_entry("第二卷", 0, 40),
                     orig_entry("第十二编 农 业", 900, 41),
                     orig_entry("第一章 种植业", 901, 42)]
        else:
            stash = [orig_entry("第十三章 水产", 901, 42)]      # 无编题头声明的越界章行
    return root, {"entries": entries, "_skeleton_material": stash}


def invariants(tree, flags):
    sl, dup, span, miss = (flags[k] for k in ("slice", "dup", "span", "miss"))
    shells_ = [n for n in walk(tree) if n.get("toc_skeleton")]

    # I3 level 阶梯
    for n in walk(tree):
        p = find_parent(tree, n)
        if p is not None and p.get("type") != "root":
            assert n["level"] == p["level"] + 1, ("I3", str(n.get("title"))[:16], n["level"])
        if p is not None and p.get("type") == "root":
            assert n["level"] >= 1, ("I3 root children", str(n.get("title"))[:16])

    if not sl:
        return

    juan_shells = [s for s in shells_ if str(s.get("title")).startswith("第一卷")]
    bian1 = next(n for n in walk(tree) if n.get("title", "").startswith("第一编"))
    bian2 = next(n for n in walk(tree) if n.get("title", "").startswith("第二编"))

    # I7 编按 TOC 父链挂进卷壳
    assert find_parent(tree, bian1) in juan_shells and juan_shells, "I7 编1 未挂卷壳"
    assert find_parent(tree, bian2) in juan_shells, "I7 编2 未挂卷壳"

    # I2 in-slice 章父 = 它的编
    for z in [n for n in walk(tree) if str(n.get("title")).startswith("第一章 岩性")
              or str(n.get("title")).startswith("第二章 地层")
              or str(n.get("title")).startswith("第一章 气候")]:
        p = find_parent(tree, z)
        assert p in (bian1, bian2), ("I2", str(z.get("title"))[:14], str(p.get("title"))[:14])

    # I4 锚定壳 location
    for s in juan_shells:
        if s.get("location"):
            pages = [l["page"] for n in walk(s) for l in n.get("location", []) if l.get("page")]
            assert s["location"][0]["page"] == min(pages), ("I4", s["location"], min(pages))

    # I5 缺题头格: in-slice 编下只有 in-slice 章, 无壳
    if miss:
        for b in (bian1, bian2):
            assert not any(c.get("toc_skeleton") for c in b.get("children", [])), "I5"

    # I6 双列不重复成壳; in-slice 章不落进外编壳
    assert len(juan_shells) == 1, "I6 卷壳重复"
    if not span:
        assert len(shells_) == 1, ("无编题头声明的越界章行不得成壳", [s.get("title") for s in shells_])
    for s in [x for x in shells_ if str(x.get("title")).startswith("第十二编")]:
        assert all(not str(c.get("title")).startswith("第一章 岩性") for c in s.get("children", [])), "I6 内章入外壳"


_PARAMS = [
    pytest.param(sl, dp, sp, ms,
                 marks=(pytest.mark.xfail(strict=True, reason="R21 已知: 卷题头上下文中直挂的 in-slice 章被 re-home 吸进卷壳 (与真实 weihai 同一 bug, 设计 §4.4 守卫缺失)")
                        if sl and ms else ()),
                 )
    for sl in (True, False) for dp in (True, False)
    for sp in (True, False) for ms in (True, False)
]


@pytest.mark.parametrize("slice_,dup,span,miss", _PARAMS)
def test_r21_interaction_matrix(slice_, dup, span, miss):
    flags = {"slice": slice_, "dup": dup, "span": span, "miss": miss}
    tree, toc = book(slice_=slice_, dup=dup, span=span, miss=miss)
    before = json.dumps(tree, sort_keys=True, ensure_ascii=False)
    with use_pack(R21):
        materialize_toc_skeleton(tree, toc)
    assert "_skeleton_material" not in toc  # stash 被消费, 不外泄
    if not slice_:
        # I1 非切片惰性: 树逐字节不变且无壳
        assert json.dumps(tree, sort_keys=True, ensure_ascii=False) == before, "I1"
        assert not [n for n in walk(tree) if n.get("toc_skeleton")], "I1 shells"
    invariants(tree, flags)
