#!/usr/bin/env python3
"""toc_standard: the quality standard's machine checks (docs/toc-standard.md).

Contract: docs/toc-standard.md §2 (invariants) and §4 (numbering typology).
The pins:
- classify_family / sequence_number are the explicit, deterministic pattern
  tables behind the typology; first match wins.
- validate_entries flags every hard invariant: sentinel titles, non-positive
  levels, duplicate node ids, and levels that skip (a tree reaching depth L
  uses every level 1..L).
- numbering monotonicity: restarts under a *new* parent are legal, repeats
  under the same parent are violations; the flat sequence mode restricts the
  check to unambiguous ordinal families and says so in ``mode``.
- all four gold cases pass the invariants and reproduce the calibrated
  metric baseline the standard is stated against.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from toc_eval.score import default_gold_dir
from toc_standard import (
    classify_family,
    level_report,
    numbering_report,
    sequence_number,
    validate_entries,
)

GOLD_CASES = {
    "shandong_nianjian2019-r17": {"titles": 856, "level_jump_violations": 3, "max_depth": 5, "l1_share": 0.2383},
    "weihai_shizhi_v1-r17": {"titles": 728, "level_jump_violations": 55, "max_depth": 12, "l1_share": 0.0069},
    "chubanxue_jichu-r17": {"titles": 817, "level_jump_violations": 2, "max_depth": 5, "l1_share": 0.0404},
    "chubanxue_jichu_jiaocheng-r17": {"titles": 528, "level_jump_violations": 0, "max_depth": 5, "l1_share": 0.0038},
}


def _gold_entries(case_id: str) -> list[dict]:
    path = default_gold_dir() / case_id / "expected.json"
    return json.loads(path.read_text(encoding="utf-8"))["entries"]


def test_classify_family_table() -> None:
    cases = [
        ("第一章 绪论", "zhang"),
        ("第 二 篇 学科体系", "part_pian"),
        ("第三十编", "bian"),
        ("第21节", "jie_x"),
        ("第四部分", "part_bu"),
        ("第 五 条", "tiao"),
        ("1949年10月", "year"),
        ("1949.10", "year"),
        ("1.2.3", "numeric"),
        ("3、主要内容", "num_dot"),
        ("一、概述", "cn_dun"),
        ("（一）概念界定", "cn_paren"),
        ("(1) 定义", "num_paren"),
        ("前言", "backmatter"),
        ("出版说明", "backmatter"),
        ("大事记", "named"),
        ("中国特色社会主义出版学的形成", "plain"),
    ]
    for title, want in cases:
        assert classify_family(title) == want, title


def test_sequence_number_forms() -> None:
    assert sequence_number("第三十编") == (30,)
    assert sequence_number("第二十一章") == (21,)
    assert sequence_number("（四）出版学是技术迭代之学") == (4,)
    assert sequence_number("六、主要进展") == (6,)
    assert sequence_number("1958年") == (1958,)
    assert sequence_number("1.2.3") == (1, 2, 3)
    assert sequence_number("绪论") is None
    assert sequence_number("前言") is None


def test_validate_entries_flags_hard_invariants() -> None:
    report = validate_entries([
        {"title": "第一章", "level": 1, "node_id": "a"},
        {"title": "Default Title", "level": 2, "node_id": "a"},
        {"title": "", "level": 4, "node_id": "b"},
        {"title": "跳级", "level": 0, "node_id": "c"},
    ])
    text = "\n".join(report["errors"])
    assert not report["ok"]
    assert "sentinel" in text or "empty" in text
    assert "node_id 'a' duplicated" in text
    assert "positive int" in text
    assert "levels not dense" in text  # level 3 missing while 4 used
    assert validate_entries([{"title": "第一章", "level": 1}])["ok"]
    assert validate_entries([])["ok"]


def test_numbering_report_same_parent_repeat_and_legal_restart() -> None:
    # Same reconstructed parent (第一/二节 under one chapter): a second
    # 第二节 repeats the ordinal the earlier entry asserted.
    flat = [
        {"title": "第一章", "level": 1},
        {"title": "第一节", "level": 2},
        {"title": "第二节", "level": 2},
        {"title": "第二节 补充", "level": 2},
    ]
    rep = numbering_report(flat)
    assert rep["mode"] == "flat"
    assert len(rep["violations"]) == 1
    assert rep["violations"][0]["index"] == 3

    # A restart under a new chapter is legal even at the same level.
    restart = [
        {"title": "第一章", "level": 1},
        {"title": "第一节", "level": 2},
        {"title": "第二章", "level": 1},
        {"title": "第一节", "level": 2},
    ]
    assert numbering_report(restart)["violations"] == []

    # Structure mode (true parents): every family checks, including the
    # restart-style ones; the level walk is not involved at all.
    struct = [
        {"title": "第一章", "level": 1, "parent_id": None, "node_id": "a"},
        {"title": "一、概述", "level": 2, "parent_id": "a", "node_id": "b"},
        {"title": "一、重复", "level": 2, "parent_id": "a", "node_id": "c"},
        {"title": "第二章", "level": 1, "parent_id": None, "node_id": "d"},
        {"title": "一、正常重启", "level": 2, "parent_id": "d", "node_id": "e"},
    ]
    rep = numbering_report(struct)
    assert rep["mode"] == "structure"
    assert [v["node_id"] for v in rep["violations"]] == ["c"]


def test_level_report_density() -> None:
    rep = level_report([{"level": 1}, {"level": 2}, {"level": 4}])
    assert rep["dense"] is False
    assert rep["dist"] == {1: 1, 2: 1, 4: 1}
    assert level_report([])["dense"] is True


def test_gold_cases_pass_the_standard_and_match_the_baseline() -> None:
    for case_id, want in GOLD_CASES.items():
        report = validate_entries(_gold_entries(case_id))
        assert report["ok"], (case_id, report["errors"])
        assert report["titles"] == want["titles"], case_id
        assert report["levels"]["dense"], case_id
        assert report["metrics"]["level_jump_violations"] == want["level_jump_violations"], case_id
        assert report["metrics"]["max_depth"] == want["max_depth"], case_id
        assert report["metrics"]["l1_share"] == want["l1_share"], case_id
        assert report["numbering"]["mode"] == "flat", case_id
