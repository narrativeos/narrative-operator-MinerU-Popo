#!/usr/bin/env python3
"""Regression tests: sentence-like "headings" must not be promoted into the TOC.

Defect (GBT+10228-2023): MinerU's layout model mislabels two body paragraphs
as ``title`` blocks:

    7.3 随变压器装箱的文件应包括：
    7.4 变压器在运输和贮存期间应防止受潮。

Both are full sentences (they end with the sentence punctuation ``：`` / ``。``),
not real section headings.  The ``toc_extension`` path then nested them under
"7 标志、包装、运输和贮存" as level-3 children, polluting the TOC.

Fix: ``_is_excluded_title`` now rejects any candidate whose title ends with
sentence-ending punctuation (。；：！？.!?;).  Real numbered subsections
(6.1 检验规则, 6.2 绕组电阻不平衡率测量, ...) must still be promoted.
"""

import sys, os

sys.path.insert(0, os.path.dirname(__file__))

from get_json_tree import (
    _is_excluded_title,
    promote_body_to_toc,
)

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  PASS  {name}")
    else: FAIL += 1; print(f"  FAIL  {name}  {detail}")


def _tnode(nid, title, level, page, block_id):
    return {
        "type": "text", "title": title, "level": level,
        "location": [{"page": page, "bbox": [0.1, 0.1, 0.9, 0.2]}],
        "node_id": nid, "block_index": [block_id], "children": [],
    }


def _tentry(title, level, page, block_id):
    return {
        "title": title, "origin": title, "level": level, "page": page,
        "content_page": page, "block_index": block_id, "source": "original",
        "linked_body_title": title, "linked_body_page": page,
        "linked_score": 1.0, "page_reliable": True, "numbering": None,
    }


# ── 1. _is_excluded_title: sentence-ending punctuation ─────────
print("\n_is_excluded_title - sentence-ending punctuation")

# The two GBT+10228 false positives.
check("'7.3 ...应包括：' (ends with ：) excluded",
      _is_excluded_title("7.3 随变压器装箱的文件应包括：") is True)
check("'7.4 ...应防止受潮。' (ends with 。) excluded",
      _is_excluded_title("7.4 变压器在运输和贮存期间应防止受潮。") is True)
# Other sentence-ending punctuation is rejected too.
check("ends with ； excluded", _is_excluded_title("6.5 试验项目如下；") is True)
check("ends with ！ excluded", _is_excluded_title("6.6 注意！") is True)
check("ends with ？ excluded", _is_excluded_title("6.7 为什么这样做？") is True)
check("ends with . excluded", _is_excluded_title("6.8 Do this.") is True)
check("ends with ! excluded", _is_excluded_title("6.9 Watch out!") is True)
check("ends with ? excluded", _is_excluded_title("6.10 Why?") is True)

# Real numbered subsections (short noun phrases) must NOT be excluded.
check("'6.1 检验规则' kept", _is_excluded_title("6.1 检验规则") is False)
check("'6.2 绕组电阻不平衡率测量' kept", _is_excluded_title("6.2 绕组电阻不平衡率测量") is False)
check("'6.3 绝缘电阻测量' kept", _is_excluded_title("6.3 绝缘电阻测量") is False)
check("'6.4 有载分接开关试验' kept", _is_excluded_title("6.4 有载分接开关试验") is False)
# A colon in the MIDDLE of a title is fine (only a trailing one is a sentence).
check("'附录A：试验方法' kept (colon mid-title)", _is_excluded_title("附录A：试验方法") is False)


# ── 2. End-to-end: promote_body_to_toc must drop sentence headings ──
print("\npromote_body_to_toc - sentence headings not promoted")

# GBT+10228 section 7: real parent + two sentence "headings".
_tree = {"type": "root", "title": "GB/T 10228", "children": [
    _tnode("b1", "7 标志、包装、运输和贮存", 1, 11, 90),
    _tnode("b2", "7.3 随变压器装箱的文件应包括：", 2, 11, 96),
    _tnode("b3", "7.4 变压器在运输和贮存期间应防止受潮。", 2, 11, 102),
]}
_toc = [
    _tentry("1 范围", 2, 4, 1),
    _tentry("2 规范性引用文件", 2, 4, 2),
    _tentry("3 术语和定义", 2, 4, 3),
    _tentry("4 性能参数", 2, 4, 4),
    _tentry("5 技术要求", 2, 10, 5),
    _tentry("6 检验规则及方法", 2, 10, 6),
    _tentry("7 标志、包装、运输和贮存", 2, 11, 90),
]
_promoted = promote_body_to_toc(_tree, _toc)
_titles = [e["title"] for e in _promoted]
check("sentence '7.3 ...应包括：' NOT promoted",
      "7.3 随变压器装箱的文件应包括：" not in _titles, _titles)
check("sentence '7.4 ...应防止受潮。' NOT promoted",
      "7.4 变压器在运输和贮存期间应防止受潮。" not in _titles, _titles)
# No toc_extension children should hang off section 7.
_ext7 = [e for e in _promoted
         if e.get("source") == "toc_extension" and e.get("parent_title") == "7 标志、包装、运输和贮存"]
check("no toc_extension children under section 7", _ext7 == [], _ext7)


# ── 3. Real numbered subsections are still promoted ────────────
print("\npromote_body_to_toc - real subsections still promoted")

_tree2 = {"type": "root", "title": "GB/T 10228", "children": [
    _tnode("c1", "6 检验规则及方法", 1, 10, 60),
    _tnode("c2", "6.1 检验规则", 2, 10, 61),
    _tnode("c3", "6.2 绕组电阻不平衡率测量", 2, 10, 62),
    _tnode("c4", "6.3 绝缘电阻测量", 2, 10, 63),
    _tnode("c5", "6.4 有载分接开关试验", 2, 10, 64),
]}
_toc2 = [
    _tentry("1 范围", 2, 4, 1),
    _tentry("2 规范性引用文件", 2, 4, 2),
    _tentry("3 术语和定义", 2, 4, 3),
    _tentry("4 性能参数", 2, 4, 4),
    _tentry("5 技术要求", 2, 10, 5),
    _tentry("6 检验规则及方法", 2, 10, 60),
]
_promoted2 = promote_body_to_toc(_tree2, _toc2)
_titles2 = [e["title"] for e in _promoted2]
check("all four 6.x real subsections promoted",
      all(t in _titles2 for t in
          ("6.1 检验规则", "6.2 绕组电阻不平衡率测量",
           "6.3 绝缘电阻测量", "6.4 有载分接开关试验")),
      _titles2)
_e61 = next((e for e in _promoted2 if e["title"] == "6.1 检验规则"), None)
check("6.1 nested under 6 检验规则及方法 at level 3",
      _e61 is not None and _e61["level"] == 3
      and _e61.get("parent_title") == "6 检验规则及方法",
      f"{_e61}")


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
