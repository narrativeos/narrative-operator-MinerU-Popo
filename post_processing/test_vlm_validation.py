#!/usr/bin/env python3
"""Unit tests for the rule-based VLM title-level validation framework.

Covers:
1. S1 ``extract_numbering_signal`` — dotted depth → level, flat with model.
2. S3 ``extract_pattern_signal`` — appendix, back-matter, standard-number demote.
3. S2 ``extract_toc_signal`` — TOC lookup, back-matter page tolerance.
4. ``fuse_signals`` — highest-confidence wins, no-signal fallback.
5. ``validate_title_levels`` — end-to-end tree walk with corrections.
6. ``write_correction_log_dicts`` — JSON output validity.
"""

import sys, os, json, tempfile
sys.path.insert(0, os.path.dirname(__file__))

from vlm_validation import (
    LevelSignal,
    LevelDecision,
    extract_numbering_signal,
    extract_toc_signal,
    extract_pattern_signal,
    fuse_signals,
    validate_title_levels,
    write_correction_log,
    write_correction_log_dicts,
    summarize_corrections,
    CONF_TOC,
    CONF_NUMBERING,
    CONF_PATTERN,
    CONF_CONSISTENCY,
    CONF_VLM,
)


# ── Helpers ────────────────────────────────────────────────────

def _mk(title, level, page=None, block_index=None):
    """Build a minimal text-title node for tree tests."""
    node = {"type": "text", "title": title, "level": level, "children": []}
    if page is not None:
        node["location"] = [{"bbox": [0, 0, 1, 1], "page": page}]
    if block_index is not None:
        node["block_index"] = [block_index]
    return node


def _mk_root(*children):
    """Build a root node with the given children."""
    return {"type": "text", "title": "", "level": -1, "children": list(children)}


# ── S1: extract_numbering_signal ───────────────────────────────

def test_numbering_dotted_depth_3():
    """'4.2.1 设备验收' → level 3 (dotted depth, no model needed)."""
    sig = extract_numbering_signal("4.2.1 设备验收", None)
    assert sig is not None, "expected a numbering signal"
    assert sig.source == "numbering"
    assert sig.level == 3, f"expected level 3, got {sig.level}"
    assert sig.confidence == CONF_NUMBERING
    assert "depth=3" in sig.detail


def test_numbering_dotted_depth_2():
    """'3.2 验收' → level 2."""
    sig = extract_numbering_signal("3.2 验收", None)
    assert sig is not None
    assert sig.level == 2, f"expected level 2, got {sig.level}"


def test_numbering_flat_with_model():
    """'1 总则' with a model that maps '1' → level 1."""
    model = {"top_family": "plain", "top": None, "scheme": {"1": 1, "1.1": 2, "1.1.1": 3}}
    sig = extract_numbering_signal("1 总则", model)
    assert sig is not None
    assert sig.level == 1, f"expected level 1, got {sig.level}"


def test_numbering_flat_without_model():
    """'1 总则' without a model → fallback gives level 2 (book-style)."""
    sig = extract_numbering_signal("1 总则", None)
    assert sig is not None
    assert sig.level == 2, f"expected level 2 (fallback), got {sig.level}"


def test_numbering_no_numbering():
    """'概述' has no numbering → no signal."""
    sig = extract_numbering_signal("概述", None)
    assert sig is None, f"expected None, got {sig}"


# ── S3: extract_pattern_signal ─────────────────────────────────

def test_pattern_appendix():
    """'附录 A' → level 1 (appendix)."""
    sig = extract_pattern_signal("附录 A")
    assert sig is not None
    assert sig.source == "pattern"
    assert sig.level == 1
    assert sig.confidence == CONF_PATTERN
    assert "appendix" in sig.detail


def test_pattern_appendix_no_space():
    """'附录B' → level 1 (appendix, no space)."""
    sig = extract_pattern_signal("附录B")
    assert sig is not None
    assert sig.level == 1


def test_pattern_back_matter():
    """'条文说明' → level 1 (back-matter)."""
    sig = extract_pattern_signal("条文说明")
    assert sig is not None
    assert sig.level == 1
    assert "back_matter" in sig.detail


def test_pattern_standard_number_demote():
    """'Q/GDW 11651.1' → level -1 (demote to text)."""
    sig = extract_pattern_signal("Q/GDW 11651.1")
    assert sig is not None
    assert sig.source == "pattern"
    assert sig.level == -1, f"expected -1 (demote), got {sig.level}"
    assert "demote" in sig.detail


def test_pattern_normal_title():
    """'设备验收' → no pattern signal."""
    sig = extract_pattern_signal("设备验收")
    assert sig is None


def test_pattern_empty():
    """Empty string → no signal."""
    sig = extract_pattern_signal("")
    assert sig is None


# ── S2: extract_toc_signal ─────────────────────────────────────

def test_toc_signal_match():
    """Title in toc_level_map → signal at TOC level."""
    toc_map = {"3基本规定": 1, "3.1验收": 2}
    sig = extract_toc_signal("3 基本规定", toc_map, node_page=None, canonical_pages={})
    assert sig is not None
    assert sig.source == "toc"
    assert sig.level == 1
    assert sig.confidence == CONF_TOC


def test_toc_signal_no_match():
    """Title not in toc_level_map → no signal."""
    toc_map = {"3基本规定": 1}
    sig = extract_toc_signal("4 其他", toc_map, node_page=None, canonical_pages={})
    assert sig is None


def test_toc_signal_back_matter_page_tolerance():
    """Node page far from canonical page → no signal (back-matter duplicate)."""
    toc_map = {"3基本规定": 1}
    canonical = {"3基本规定": 10}
    sig = extract_toc_signal("3 基本规定", toc_map, node_page=50, canonical_pages=canonical)
    assert sig is None, "back-matter duplicate should not get a TOC signal"


def test_toc_signal_within_tolerance():
    """Node page close to canonical page → signal present."""
    toc_map = {"3基本规定": 1}
    canonical = {"3基本规定": 10}
    sig = extract_toc_signal("3 基本规定", toc_map, node_page=12, canonical_pages=canonical)
    assert sig is not None
    assert sig.level == 1


# ── fuse_signals ───────────────────────────────────────────────

def test_fuse_toc_overrides_numbering():
    """TOC (0.95) beats Numbering (0.90) when they conflict."""
    toc_sig = LevelSignal("toc", 1, CONF_TOC, "toc level 1")
    num_sig = LevelSignal("numbering", 3, CONF_NUMBERING, "depth=3")
    decision = fuse_signals([num_sig, toc_sig], vlm_level=2)
    assert decision.final_level == 1, f"TOC should win, got {decision.final_level}"
    assert decision.corrected is True
    assert "toc" in decision.reason


def test_fuse_numbering_overrides_pattern():
    """Numbering (0.90) beats Pattern (0.85) when they conflict."""
    num_sig = LevelSignal("numbering", 3, CONF_NUMBERING, "depth=3")
    pat_sig = LevelSignal("pattern", 1, CONF_PATTERN, "appendix")
    decision = fuse_signals([pat_sig, num_sig], vlm_level=2)
    assert decision.final_level == 3, f"Numbering should win, got {decision.final_level}"


def test_fuse_no_signals_keeps_vlm():
    """No signals → VLM level is kept unchanged."""
    decision = fuse_signals([], vlm_level=3)
    assert decision.final_level == 3
    assert decision.corrected is False
    assert "no signals" in decision.reason


def test_fuse_multi_signal_confirmed():
    """Two INDEPENDENT signals agreeing → 'confirmed by' in reason."""
    toc_sig = LevelSignal("toc", 2, CONF_TOC)
    pat_sig = LevelSignal("pattern", 2, CONF_PATTERN, "appendix")
    decision = fuse_signals([pat_sig, toc_sig], vlm_level=2)
    assert decision.final_level == 2
    assert decision.corrected is False
    assert "confirmed by" in decision.reason


def test_fuse_toc_numbering_agreement_not_confirmed():
    """toc + numbering agreeing is NOT independent confirmation.

    A TOC entry's level is usually derived from the same numbering
    heuristics, so counting it as 'confirmed by' would inflate the
    VLM-accuracy metric.
    """
    toc_sig = LevelSignal("toc", 2, CONF_TOC)
    num_sig = LevelSignal("numbering", 2, CONF_NUMBERING, "depth=2")
    decision = fuse_signals([num_sig, toc_sig], vlm_level=2)
    assert decision.final_level == 2
    assert decision.corrected is False
    assert "confirmed by" not in decision.reason


def test_validate_demotes_standard_number():
    """A bare standard-number title node is demoted to plain text."""
    node = _mk("Q/GDW 11651.1", level=1, page=2)
    node["content"] = "本文件规定了…"
    tree = _mk_root(node)
    tree, decisions = validate_title_levels(tree, {}, {}, None)
    assert len(decisions) == 1
    d = decisions[0]
    assert d.final_level == -1
    assert d.corrected is True
    # The node must no longer be a title node; its heading text is kept.
    demoted = tree["children"][0]
    assert demoted["title"] == ""
    assert demoted["level"] == -1
    assert demoted["content"].startswith("Q/GDW 11651.1")
    assert "本文件规定了…" in demoted["content"]


def test_fuse_vlm_level_matches_best():
    """VLM level matches the winning signal → not corrected."""
    num_sig = LevelSignal("numbering", 3, CONF_NUMBERING, "depth=3")
    decision = fuse_signals([num_sig], vlm_level=3)
    assert decision.final_level == 3
    assert decision.corrected is False


# ── validate_title_levels (end-to-end) ─────────────────────────

def test_validate_corrects_dotted_level():
    """A node with VLM level 1 but title '4.2.1 X' should be corrected to 3."""
    tree = _mk_root(
        _mk("4.2.1 设备验收", level=1, page=5, block_index=100),
    )
    tree, decisions = validate_title_levels(tree, {}, {}, None)
    assert len(decisions) == 1
    d = decisions[0]
    assert d.vlm_level == 1
    assert d.final_level == 3, f"expected 3, got {d.final_level}"
    assert d.corrected is True
    assert d.block_index == 100
    assert d.title == "4.2.1 设备验收"
    assert tree["children"][0]["level"] == 3


def test_validate_keeps_correct_vlm():
    """A node with VLM level 3 and title '4.2.1 X' → no correction."""
    tree = _mk_root(
        _mk("4.2.1 设备验收", level=3, page=5, block_index=100),
    )
    tree, decisions = validate_title_levels(tree, {}, {}, None)
    assert len(decisions) == 1
    assert decisions[0].corrected is False
    assert decisions[0].final_level == 3


def test_validate_appendix_pattern():
    """'附录 A' with VLM level 2 → corrected to 1 by pattern signal."""
    tree = _mk_root(
        _mk("附录 A", level=2, page=20, block_index=200),
    )
    tree, decisions = validate_title_levels(tree, {}, {}, None)
    assert len(decisions) == 1
    assert decisions[0].final_level == 1
    assert decisions[0].corrected is True
    assert tree["children"][0]["level"] == 1


def test_validate_toc_signal_overrides():
    """TOC signal (0.95) overrides numbering when they conflict."""
    tree = _mk_root(
        _mk("1 总则", level=2, page=5, block_index=100),
    )
    toc_map = {"1总则": 1}
    canonical = {"1总则": 5}
    tree, decisions = validate_title_levels(tree, toc_map, canonical, None)
    assert len(decisions) == 1
    d = decisions[0]
    assert d.final_level == 1, f"TOC should give level 1, got {d.final_level}"
    assert d.corrected is True


def test_validate_nested_tree():
    """Nested tree: parent and child both get validated."""
    child = _mk("4.2.1 设备验收", level=1, page=5, block_index=101)
    parent = _mk("4 设备", level=1, page=4, block_index=100)
    parent["children"] = [child]
    tree = _mk_root(parent)
    tree, decisions = validate_title_levels(tree, {}, {}, None)
    assert len(decisions) == 2
    parent_d = [d for d in decisions if d.block_index == 100][0]
    assert parent_d.final_level == 2, f"parent expected 2, got {parent_d.final_level}"
    child_d = [d for d in decisions if d.block_index == 101][0]
    assert child_d.final_level == 3, f"child expected 3, got {child_d.final_level}"


def test_validate_no_titles():
    """Tree with no text-title nodes → empty decisions."""
    tree = _mk_root(
        {"type": "table", "title": "", "level": -1, "children": []},
    )
    tree, decisions = validate_title_levels(tree, {}, {}, None)
    assert decisions == []


# ── write_correction_log_dicts ─────────────────────────────────

def test_write_correction_log_dicts_valid_json():
    """Output is valid JSON with expected structure."""
    decisions = [
        {
            "block_index": 1, "title": "4.2.1 设备验收",
            "vlm_level": 1, "final_level": 3,
            "signals": [{"source": "numbering", "level": 3, "confidence": 0.9, "detail": "depth=3"}],
            "corrected": True, "reason": "numbering (confidence 0.90) [depth=3]",
        },
        {
            "block_index": 2, "title": "概述",
            "vlm_level": 2, "final_level": 2,
            "signals": [], "corrected": False, "reason": "no signals (kept VLM level)",
        },
    ]
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        path = f.name
    try:
        write_correction_log_dicts(decisions, path)
        with open(path, "r", encoding="utf-8") as f:
            log = json.load(f)
        assert log["total_titles"] == 2
        assert log["corrected"] == 1
        assert log["correction_rate"] == 0.5
        assert len(log["decisions"]) == 2
        assert log["decisions"][0]["title"] == "4.2.1 设备验收"
    finally:
        os.unlink(path)


def test_write_correction_log_dicts_empty():
    """Empty decisions list → no file written (no error)."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        path = f.name
    try:
        write_correction_log_dicts([], path)
        if os.path.exists(path):
            with open(path) as f:
                content = f.read()
            assert content == "" or content is None
    finally:
        if os.path.exists(path):
            os.unlink(path)


# ── write_correction_log (dataclass version) ───────────────────

def test_write_correction_log_dataclass():
    """write_correction_log with LevelDecision dataclasses produces valid JSON."""
    decisions = [
        LevelDecision(
            block_index=1, title="4.2.1 设备验收",
            vlm_level=1, final_level=3,
            signals=[LevelSignal("numbering", 3, 0.9, "depth=3")],
            corrected=True, reason="numbering",
        ),
    ]
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        path = f.name
    try:
        write_correction_log(decisions, path)
        with open(path, "r", encoding="utf-8") as f:
            log = json.load(f)
        assert log["total_titles"] == 1
        assert log["corrected"] == 1
        assert log["decisions"][0]["title"] == "4.2.1 设备验收"
        assert log["decisions"][0]["signals"][0]["source"] == "numbering"
    finally:
        os.unlink(path)


# ── summarize_corrections ──────────────────────────────────────

def test_summarize_corrections():
    """Summary aggregates by signal source."""
    decisions = [
        LevelDecision(1, "A", 1, 3, [LevelSignal("numbering", 3, 0.9)], True, "numbering"),
        LevelDecision(2, "B", 2, 1, [LevelSignal("pattern", 1, 0.85)], True, "pattern"),
        LevelDecision(3, "C", 2, 2, [], False, "no signals"),
    ]
    summary = summarize_corrections(decisions)
    assert summary["total_titles"] == 3
    assert summary["corrected"] == 2
    assert summary["by_signal"]["numbering"] == 1
    assert summary["by_signal"]["pattern"] == 1


def test_summarize_corrections_empty():
    """Empty decisions → zero summary."""
    summary = summarize_corrections([])
    assert summary["total_titles"] == 0
    assert summary["corrected"] == 0
    assert summary["by_signal"] == {}


# ── Run all tests ──────────────────────────────────────────────

if __name__ == "__main__":
    import traceback
    passed = failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                passed += 1
                print(f"  PASS  {name}")
            except Exception:
                failed += 1
                print(f"  FAIL  {name}")
                traceback.print_exc()
    print(f"\n{passed} passed, {failed} failed, {passed + failed} total")
    sys.exit(1 if failed else 0)
