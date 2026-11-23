#!/usr/bin/env python3
"""Pin the TOC rule pack to the code it externalizes (M1 core gate).

Two directions of drift are checked:

1. **Pack == code constants.**  Every legacy module constant that stays in
   the import surface must equal the default-pack value at the registered
   rule id (test_pack_equals_code_constants / test_pack_equals_original_literals).
2. **Pack == original literals.**  Values that no longer exist as constants
   are pinned to their pre-extraction literal values so a silent edit of
   default.yaml fails here before it skews any gold metric.

Also covers pack mechanics: call-time reads, scoped overrides, deep-merge
semantics, and override validation.
"""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))

import vlm_validation
from get_json_tree import back_matter, toc_linking
from page_type_detect import toc_levels
from toc_rules import (
    RULE_SCHEMA,
    active_pack,
    default_pack,
    deep_merge,
    get_flags,
    get_list,
    get_regex,
    get_rule,
    get_set,
    pack_fingerprint,
    pack_info,
    use_pack,
    validate_overrides,
)

# ── 1. Pack == code constants ─────────────────────────────────────────


def test_confidence_constants_match_pack():
    assert vlm_validation.CONF_TOC == get_rule("signals.confidence.toc")
    assert vlm_validation.CONF_NUMBERING == get_rule("signals.confidence.numbering")
    assert vlm_validation.CONF_PATTERN == get_rule("signals.confidence.pattern")
    assert vlm_validation.CONF_CONSISTENCY == get_rule("signals.confidence.consistency")
    assert vlm_validation.CONF_VLM == get_rule("signals.confidence.vlm")


def test_back_matter_tolerance_constant_matches_pack():
    assert back_matter._BACK_MATTER_PAGE_TOLERANCE == get_rule(
        "alignment.back_matter_page_tolerance"
    )


def test_linking_constants_match_pack():
    assert toc_linking.EXCLUDED_TITLE_PATTERNS == get_list("linking.excluded_title_patterns")
    assert toc_linking._GARBAGE_KEYWORDS == get_list("linking.garbage_keywords")
    assert toc_linking._STRUCTURAL_HEADINGS == get_set("linking.structural_headings")


def test_sequence_exclusion_defaults_and_validation():
    # R10 转正: 默认携带 5 条日期/序号排除正则; regex_list 合法, 非法正则拒绝。
    assert get_list("levels.sequence_excluded_patterns") == [
        r"^\d{1,2}\s*日",
        r"^\d{1,2}\s*月",
        r"^(?:\d\s*){2,4}$",
        r"^(?:\d\s*){2,4}\s*年\s*[，,]",
        r"^(?:\d\s*){2,4}\s*年\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日(?:\s*至\s*\d{1,2}\s*日)?)?\s*(?:$|[，。；])",
    ]
    assert validate_overrides({
        "levels": {"sequence_excluded_patterns": [r"^\d{1,2}\s*日"]},
    }) == []
    assert validate_overrides({"levels": {"sequence_excluded_patterns": ["[unclosed"]}})


def test_max_toc_depth_constant_matches_pack():
    assert toc_linking.MAX_TOC_DEPTH == get_rule("alignment.max_toc_depth")


def test_top_level_regex_constant_matches_pack():
    assert toc_levels.TOP_LEVEL_UNNUMBERED_RE.pattern == get_rule(
        "levels.top_level_unnumbered_re"
    )
    assert toc_levels.TOP_LEVEL_UNNUMBERED_RE.flags & re.IGNORECASE == get_flags(
        "levels.top_level_unnumbered_flags"
    )


# ── 2. Pack == original literals (no constant left in code) ───────────


def test_pattern_signal_literals_pinned():
    assert get_rule("signals.confidence.demote") == 0.90
    assert get_rule("signals.pattern.appendix_re") == r"附\s*录\s*[A-Z0-9]"
    assert get_list("signals.pattern.back_matter_titles") == ["条文说明", "编制说明", "修订说明"]
    assert get_rule("signals.pattern.standard_number_re") == r"^[A-Z]{1,6}[/\s]*[A-Z]{0,6}\s*\d+(\.\d+)?$"


def test_alignment_literals_pinned():
    assert get_rule("alignment.linked_score_min") == 0.85
    assert get_rule("alignment.lcs_threshold") == 0.70
    assert get_rule("alignment.numbering_assist_floor") == 0.50
    assert get_rule("alignment.numbering_assist_score") == 0.90


def test_fallback_table_pinned():
    # Order matters: the two search entries run before the match entries.
    assert get_list("levels.fallback_depth_table") == [
        {"mode": "search", "pattern": r"第[一二三四五六七八九十百千\d]+篇", "level": 1},
        {"mode": "search", "pattern": r"第[一二三四五六七八九十百千\d]+章", "level": 2},
        {"mode": "match", "pattern": r"\d+\.\d+\.\d+", "level": 4},
        {"mode": "match", "pattern": r"\d+\.\d+", "level": 3},
        {"mode": "match", "pattern": r"\d+[.\)、．]", "level": 2},
        {"mode": "match", "pattern": r"[一二三四五六七八九十]+[、．]", "level": 2},
        {"mode": "match", "pattern": r"\d+", "level": 2},
    ]
    assert get_rule("levels.fallback_default_level") == 1


# ── 3. Runtime behaviour under the default pack ───────────────────────


def test_default_pack_metadata():
    pack = default_pack()
    assert pack["schema_version"] == 1
    assert pack["pack"] == "default"
    assert active_pack() is pack


def test_call_time_reads_match_constant_behaviour():
    assert toc_levels._is_top_level_section("前言")
    assert toc_levels._is_top_level_section("附 录 A")
    assert toc_levels._is_top_level_section("References")
    assert not toc_levels._is_top_level_section("3.1 一般规定")
    assert toc_levels._toc_level_fallback("第三章 验收") == 2
    assert toc_levels._toc_level_fallback("1.2.3 细则") == 4
    assert toc_levels._toc_level_fallback("无编号标题") == 1

    sig = vlm_validation.extract_pattern_signal("附录B 试验方法")
    assert sig is not None and sig.level == 1 and sig.source == "pattern"
    sig = vlm_validation.extract_pattern_signal("条文说明")
    assert sig is not None and sig.detail == "back_matter"
    sig = vlm_validation.extract_pattern_signal("Q/GDW 11651.1")
    assert sig is not None and sig.level == -1
    # Demote confidence must follow the pack value, not a literal.
    assert sig.confidence == get_rule("signals.confidence.demote")


def test_override_affects_call_time_reads():
    assert get_rule("alignment.max_toc_depth") == 5
    with use_pack({"alignment": {"max_toc_depth": 3}}):
        assert get_rule("alignment.max_toc_depth") == 3
        assert get_rule("alignment.linked_score_min") == 0.85  # untouched
    assert get_rule("alignment.max_toc_depth") == 5


def test_override_changes_pattern_signal_behaviour():
    with use_pack({"signals": {"pattern": {"back_matter_titles": ["勘误表"]}}}):
        assert vlm_validation.extract_pattern_signal("条文说明") is None
        sig = vlm_validation.extract_pattern_signal("勘误表")
        assert sig is not None and sig.detail == "back_matter"
    assert vlm_validation.extract_pattern_signal("条文说明") is not None


def test_use_pack_nests_correctly():
    with use_pack({"alignment": {"lcs_threshold": 0.6}}):
        with use_pack({"alignment": {"lcs_threshold": 0.9}}):
            assert get_rule("alignment.lcs_threshold") == 0.9
        assert get_rule("alignment.lcs_threshold") == 0.6


# ── 4. Merge / fingerprint / info ─────────────────────────────────────


def test_deep_merge_replaces_lists_whole():
    base = {"a": {"b": [1, 2, 3], "c": 4}}
    merged = deep_merge(base, {"a": {"b": [9]}})
    assert merged["a"]["b"] == [9]
    assert merged["a"]["c"] == 4
    assert base["a"]["b"] == [1, 2, 3]  # input untouched


def test_pack_fingerprint_stable_and_sensitive():
    f1 = pack_fingerprint(default_pack())
    f2 = pack_fingerprint(deep_merge(default_pack(), {"alignment": {"max_toc_depth": 5}}))
    assert f1 == f2  # same effective value only via equal content? no — merge yields identical dict
    f3 = pack_fingerprint(deep_merge(default_pack(), {"alignment": {"max_toc_depth": 4}}))
    assert f1 != f3
    info = pack_info(default_pack())
    assert info["pack"] == "default"
    assert info["schema_version"] == 1
    assert info["fingerprint"] == f1


# ── 5. Override validation ────────────────────────────────────────────


def test_validate_overrides_accepts_valid():
    assert validate_overrides({}) == []
    assert validate_overrides({
        "alignment": {"max_toc_depth": 4},
        "signals": {"confidence": {"vlm": 0.75}},
        "linking": {"garbage_keywords": ["主管"]},
    }) == []


def test_validate_overrides_rejects_unknown_id():
    errors = validate_overrides({"alignment": {"made_up_rule": 1}})
    assert errors and "unknown rule id" in errors[0]


def test_validate_overrides_rejects_bad_values():
    assert validate_overrides({"alignment": {"linked_score_min": 1.5}})
    assert validate_overrides({"alignment": {"max_toc_depth": 0}})
    assert validate_overrides({"signals": {"pattern": {"appendix_re": "[unclosed"}}})
    # Empty *membership* lists are valid (disables the keyword rule entirely);
    # back_matter_titles pins min_items=1 instead.
    assert validate_overrides({"signals": {"pattern": {"back_matter_titles": []}}})
    assert validate_overrides({"linking": {"garbage_keywords": "主管"}})
    assert validate_overrides({"levels": {"fallback_depth_table": [
        {"mode": "prefix", "pattern": r"\d+", "level": 2},
    ]}})


def test_every_schema_rule_id_resolves_at_call_time():
    # A schema id with no pack value would only fail at the first build that
    # reads it; this test fails immediately at the drift source instead.
    for rule_id in RULE_SCHEMA:
        value = get_rule(rule_id)
        assert value is not None, rule_id
        spec = RULE_SCHEMA[rule_id]
        assert not validate_overrides(_nest(rule_id, value)), rule_id


def _nest(dotpath: str, value: object) -> dict:
    parts = dotpath.split(".")
    node: dict = {parts[-1]: value}
    for part in reversed(parts[:-1]):
        node = {part: node}
    return node
