"""R8 回归 + R10 转正: 序列级 TOC 排除(levels.sequence_excluded_patterns)。

契约: docs/toc-self-learning-loop.md §9—§10。

R7 的教训: ``linking.excluded_title_patterns`` 只守 TOC 对齐/promote,
对正文来源(正文标题直接成节点)的编年日期条目 removed=0;而在 linking 层
过滤后,日期又被 numbering 回退重新漏进 L1。序列级排除是唯一能把这些
条目移出结构序列的旋钮: 命中的标题降级为正文(同 negative-level 标题
机制),内容并入当前节点、不参与层级上下文。

R10 转正后默认包自带五条日期形态模式(实机两本逐节点钉住);
"空表基线"仍可经 override 回到 M1 行为。

钉死三件事:
1. 默认包(R10)命中的日期标题不再是结构节点,内容保留;
2. 空 override(patterns: [])== R8 之前的基线 —— 日期仍是结构节点;
3. 真标题(数字开头但非日历尾巴)不受影响。"""

import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from get_json_tree import build_tree_from_raw
from toc_eval.synthetics import _text, _title
from toc_rules import use_pack

# 与 §9 R8 回放包同一组日期形态(此处只留合成语料用到的三条)。
R8_PATTERNS = [
    r"^\d{1,2}\s*日",
    r"^\d{1,2}\s*月",
    r"^(?:\d\s*){2,4}$",
]
R8 = {"levels": {"sequence_excluded_patterns": R8_PATTERNS}}


def _raw() -> dict:
    """编年体正文: 一个"大事记"章,正文标题全部是日期条目。"""
    return {
        "blocks": [
            _title("大事记", 1, 0, level=1),
            _text("1978年，全省生产总值居全国前列。", 1, 1),
            _title("8 日", 1, 2, level=1),
            _text("当日内容甲。", 1, 3),
            _title("1 月 5 日", 1, 4, level=1),
            _text("当日内容乙。", 1, 5),
            _title("2 0 1 8", 2, 6, level=1),
            _text("年末综述。", 2, 7),
        ],
        "toc": {"ranges": [], "entries": []},
    }


def _dump(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)


def _titles(tree, out=None):
    """[(title, level)] of text-title nodes in document order."""
    if out is None:
        out = []
    if tree.get("type") == "text" and tree.get("title"):
        out.append((tree["title"], tree.get("level")))
    for child in tree.get("children", []):
        _titles(child, out)
    return out


# ── 1. 默认包(R10): 日期降级,内容保留 ────────────────────


def test_default_pack_demotes_date_nodes():
    out = build_tree_from_raw(copy.deepcopy(_raw()))
    titles = [t for t, _ in _titles(out["tree"])]
    assert "大事记" in titles
    assert "8 日" not in titles
    assert "1 月 5 日" not in titles
    assert "2 0 1 8" not in titles
    blob = _dump(out)
    for t in ("8 日", "1 月 5 日", "2 0 1 8"):
        assert t in blob  # 降级 ≠ 丢弃


# ── 2. 空 override == R8 之前的基线(日期仍是节点) ──────────────


def test_empty_override_restores_pre_r8_baseline():
    with use_pack({"levels": {"sequence_excluded_patterns": []}}):
        out = build_tree_from_raw(copy.deepcopy(_raw()))
    titles = [t for t, _ in _titles(out["tree"])]
    assert "大事记" in titles
    assert "8 日" in titles
    assert "1 月 5 日" in titles
    assert "2 0 1 8" in titles


# ── 3. override 打开: 日期降级,内容保留 ──────────────────────────────


def test_patterns_demote_dates_keep_content():
    with use_pack(R8):
        out = build_tree_from_raw(copy.deepcopy(_raw()))
    titles = [t for t, _ in _titles(out["tree"])]
    assert "大事记" in titles
    assert "8 日" not in titles
    assert "1 月 5 日" not in titles
    assert "2 0 1 8" not in titles
    # 降级 ≠ 丢弃: 日期字符串仍以正文形式留在产物里。
    blob = _dump(out)
    assert "8 日" in blob
    assert "1 月 5 日" in blob
    assert "2 0 1 8" in blob


def test_patterns_do_not_touch_real_headings():
    # 编年里混一个真标题: 数字开头但不是日历尾巴,不受影响。
    raw = _raw()
    raw["blocks"] += [
        _title("3 经济发展综述", 2, 8, level=1),
        _text("综述正文。", 2, 9),
    ]
    with use_pack(R8):
        out = build_tree_from_raw(copy.deepcopy(raw))
    titles = [t for t, _ in _titles(out["tree"])]
    assert "3 经济发展综述" in titles
