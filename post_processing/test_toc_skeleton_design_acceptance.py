#!/usr/bin/env python3
"""R21 设计验收（前置断言, docs/weihai-toc-p2-toc-skeleton-materialize.md §4.4/§6.2）。

与 `_r21_inert_check.py` 的分工: inert check 钉「当前行为」(惰性 + 壳计数),
本文件钉「设计裁决过的目标」——用真实 weihai gold 在 R21-on 下重放。
实现修复前这些断言必须红; 以 strict xfail 挂起, 修好后 XPASS 会强制移除标记,
这就是「验收裁决实现」而不是「实现定义验收」。
"""

import json
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))

GOLD = os.path.join(os.path.dirname(__file__), "..", "gold", "weihai_shizhi_v1-r19", "input.json")
pytestmark = pytest.mark.skipif(not os.path.exists(GOLD), reason="gold capture not on disk")

R21 = {"tree": {"toc_skeleton_materialize": True}}
_BIAN = re.compile(r"^第[一二三四五六七八九十百]+编")
_ZHANG = re.compile(r"^第[一二三四五六七八九十百]+章")


def walk(node):
    yield node
    for c in node.get("children", []):
        yield from walk(c)


def find_parent(root, target, parent=None):
    if root is target:
        return parent
    for c in root.get("children", []):
        r = find_parent(c, target, root)
        if r is not None:
            return r
    return None


@pytest.fixture(scope="module")
def r21_tree():
    from get_json_tree.tree_build import build_tree_from_raw
    from toc_rules import use_pack

    with open(GOLD) as f:
        raw = json.load(f)
    with use_pack(R21):
        return build_tree_from_raw(raw)["tree"]


def shells(tree):
    return [n for n in walk(tree) if n.get("toc_skeleton")]


# 目标①(§1.3 契约): 壳 level = 父 + 1。真实树根 level=-1, 壳 level=0 即根+1 —— 已达成。
def test_shell_level_follows_parent(r21_tree):
    root_level = r21_tree.get("level", 0) if isinstance(r21_tree.get("level"), int) else 0
    for s in shells(r21_tree):
        assert s["level"] == root_level + 1, (s.get("title"), s["level"], root_level)


# 目标①(§4.3-5): location 取 TOC 序最先的 linked 正文页, 不得落在链尾。
@pytest.mark.xfail(strict=True, reason="R21 未达成: _first_anchor 取先序首个有页后代(实测 p716), 设计=子树内最早 linked 页")
def test_anchored_shell_takes_earliest_linked_page(r21_tree):
    for s in shells(r21_tree):
        if not s.get("location"):
            continue
        pages = [l.get("page") for n in walk(s) for l in n.get("location", []) if isinstance(l, dict)]
        pages = [p for p in pages if isinstance(p, int) and p > 0]
        assert s["location"][0]["page"] == min(pages), (s.get("title"), s["location"], min(pages))


# 目标②(§4.4 预期效果): 编1~11 挂回卷一下。
@pytest.mark.xfail(strict=True, reason="R21 未达成: re-home 搬的是章, 编1-11 原地未动 (设计: 编父=壳, 编随 TOC 父链归位)")
def test_body_bian_re_homed_under_shell(r21_tree):
    sh = shells(r21_tree)[0]
    bians = [n for n in walk(r21_tree) if _BIAN.match(str(n.get("title", ""))) and not n.get("toc_skeleton")
             and len(str(n.get("title", ""))) > 3]  # 带名题头, 非 TOC 裸编号行
    assert bians, "no named 编 nodes found"
    for b in bians:
        p = find_parent(r21_tree, b)
        assert p is sh, (str(b.get("title", ""))[:14], str((p or {}).get("title", ""))[:14])


# 目标③(§8 风险清单第1条的守卫): in-slice 章不得越过编直挂卷壳。
@pytest.mark.xfail(strict=True, reason="R21 未达成: 46 个 in-slice 章被从编子树吸到卷壳直下 (设计: 章的 TOC 链须经编, re-home 须校验中间类)")
def test_in_slice_zhang_never_direct_child_of_shell(r21_tree):
    for s in shells(r21_tree):
        for c in s.get("children", []):
            assert not _ZHANG.match(str(c.get("title", ""))), str(c.get("title", ""))[:20]
