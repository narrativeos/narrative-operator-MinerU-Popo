#!/usr/bin/env python3
"""Gold-set scoring, capture round-trip, and gate behaviour (toc_eval).

The synthetic corpus (toc_eval.synthetics) doubles as the behavioural pin:
- gb-standard: levels are pinned by S2; a neutral override must score 1.0
  with zero regressions.
- back-matter-precedence: S2 (0.95) beats S3 (0.85) for 条文说明 under the
  default pack; raising signals.confidence.pattern above the TOC confidence
  must flip ONLY the back matter (总则 has no pattern signal) and register
  as a REGRESSION that fails the gate.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from toc_eval import align_and_score, capture_case, evaluate_gold, score_case
from toc_eval.capture import approve_case, list_cases
from toc_eval.score import extract_title_sequence
from toc_eval.synthetics import build_case


def _write_case_input(tmp_path, name):
    case_dir = tmp_path / "inputs" / name
    case_dir.mkdir(parents=True, exist_ok=True)
    input_path = case_dir / "input.json"
    input_path.write_text(
        json.dumps(build_case(name), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return input_path


# ── replay + metrics ──────────────────────────────────────────────────


def test_extract_title_sequence_skips_default_title(tmp_path):
    tree = {
        "type": "root", "children": [
            {"type": "text", "title": "Default Title", "level": 1,
             "location": [{"page": 1}], "children": []},
            {"type": "text", "title": "1 总则", "level": 1,
             "location": [{"page": 3}], "children": [
                 {"type": "text", "title": "", "level": -1, "children": []},
                 {"type": "text", "title": "1.1 范围", "level": 2,
                  "location": [{"page": 4}], "children": []},
             ]},
            {"type": "image", "title": "图1", "level": -1, "children": []},
        ]
    }
    assert extract_title_sequence(tree) == [
        {"title": "1 总则", "level": 1, "page": 3},
        {"title": "1.1 范围", "level": 2, "page": 4},
    ]


def test_align_and_score_metrics():
    expected = [
        {"title": "1 总则", "level": 1, "page": 3},
        {"title": "2 术语和定义说明", "level": 1, "page": 4},
        {"title": "3 技术要求", "level": 1, "page": 5},
    ]
    produced = [
        {"title": "1 总则", "level": 1, "page": 3},
        # Near-match (normalized 6 vs 8 chars; SequenceMatcher ratio
        # 12/14 ≈ 0.857 ≥ 0.85) so alignment itself is not the failure;
        # level 3 vs 1 is.
        {"title": "2 术语和定义", "level": 3, "page": 4},
    ]
    m = align_and_score(expected, produced)
    assert m["expected_titles"] == 3 and m["produced_titles"] == 2
    assert m["coverage"] == round(2 / 3, 4)
    assert m["level_accuracy"] == 0.5
    assert m["level_jump_violations"] == 1  # 1 -> 3 is an upward jump of 2
    issues = {d["issue"] for d in m["diff"]}
    assert issues == {"missing", "level_mismatch"}


def test_jump_violations_only_count_upward_jumps():
    produced = [
        {"title": "a", "level": 1},
        {"title": "b", "level": 3},  # jump of 2 -> violation
        {"title": "c", "level": 1},  # downward: fine
        {"title": "d", "level": 2},
    ]
    m = align_and_score([], produced)
    assert m["level_jump_violations"] == 1
    assert m["coverage"] == 1.0  # empty expected: nothing to cover


def test_gb_standard_replays_with_full_accuracy(tmp_path):
    input_path = _write_case_input(tmp_path, "gb-standard")
    gold = tmp_path / "gold"
    capture_case(input_path, "gb-standard", gold, origin="curated")
    approve_case("gb-standard", gold)
    report = evaluate_gold(gold)
    assert report["gate"]["passed"], report
    case = report["cases"][0]
    assert case["candidate"]["level_accuracy"] == 1.0
    assert case["candidate"]["coverage"] == 1.0
    assert case["candidate"]["expected_titles"] == 7
    assert not case["regressed"]


def test_confidence_flip_detected_as_regression(tmp_path):
    gold = tmp_path / "gold"
    for name in ("gb-standard", "back-matter-precedence"):
        input_path = _write_case_input(tmp_path, name)
        capture_case(input_path, name, gold, origin="curated")
        approve_case(name, gold)

    # A neutral override: same tree, zero regressions, gate passes.
    neutral = evaluate_gold(gold, {"signals": {"pattern": {
        "back_matter_titles": ["条文说明", "编制说明", "修订说明", "勘误表"]}}})
    assert neutral["gate"]["passed"], neutral
    assert neutral["aggregate"]["regressions"] == []

    # R10 转正: the default pack runs the viterbi global path, and the
    # pattern-confidence probe alone no longer moves 条文说明. The probe also
    # switches inference back to pointwise — S3 above S2 then flips 条文说明
    # 2 -> 1 in ONE case only (raising toc confidence would also demote 总则
    # to S1 numbering, so the probe raises the pattern confidence instead —
    # S1/S2 stay put).
    flipped = evaluate_gold(gold, {"levels": {"inference": {"mode": "pointwise"}},
                                   "signals": {"confidence": {"pattern": 0.97}}})
    assert not flipped["gate"]["passed"]
    assert flipped["aggregate"]["regressions"] == ["back-matter-precedence"]
    by_id = {c["case_id"]: c for c in flipped["cases"]}
    assert by_id["back-matter-precedence"]["candidate"]["level_accuracy"] == 0.5
    assert by_id["gb-standard"]["candidate"]["level_accuracy"] == 1.0
    assert not by_id["gb-standard"]["regressed"]


def test_invalid_override_fails_loudly(tmp_path):
    input_path = _write_case_input(tmp_path, "gb-standard")
    gold = tmp_path / "gold"
    capture_case(input_path, "gb-standard", gold, origin="curated")
    import pytest
    with pytest.raises(ValueError):
        evaluate_gold(gold, {"alignment": {"made_up_rule": 1}})


# ── capture round-trip / manifest ─────────────────────────────────────


def test_capture_approve_roundtrip(tmp_path):
    input_path = _write_case_input(tmp_path, "back-matter-precedence")
    gold = tmp_path / "gold"
    result = capture_case(input_path, "bmp-1", gold, origin="capture", doc_id="doc-1")
    assert result["expected_titles"] == 2

    case_dir = gold / "bmp-1"
    assert (case_dir / "input.json").exists()
    assert (case_dir / "expected.json").exists()
    # M4-B: the case carries the same sidecars a processed task does.
    structure = json.loads((case_dir / "structure.json").read_text(encoding="utf-8"))
    revisions = json.loads((case_dir / "revisions.json").read_text(encoding="utf-8"))
    assert structure["schema"] == "popo.structure" and structure["doc_id"] == "doc-1"
    assert structure["head"] == 1 and len(structure["nodes"]) == 2
    assert all(n["node_id"] for n in structure["nodes"])
    rev = revisions["revisions"][0]
    assert revisions["schema"] == "popo.revisions" and len(revisions["revisions"]) == 1
    assert rev["rev"] == 1 and rev["source"] == "baseline" and rev["overrides"] == {}
    assert rev["level_diff"] == []  # a baseline captures, it compares nothing
    assert rev["rule_pack"]["fingerprint"] and "numbering" in rev["metrics"]
    # Default pack vs its own capture: the node view sees nothing to change.
    assert score_case(case_dir)["node_diff"] == []
    source = json.loads((case_dir / "source.json").read_text(encoding="utf-8"))
    assert source == {"origin": "capture", "doc_id": "doc-1",
                      "captured_by": "toc_eval.capture"}

    manifest = json.loads((gold / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema"] == 1
    assert manifest["cases"] == [{"case_id": "bmp-1", "status": "candidate",
                                  "origin": "capture"}]
    assert list_cases(gold) == manifest["cases"]

    approve_case("bmp-1", gold)
    manifest = json.loads((gold / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["cases"][0]["status"] == "approved"

    import pytest
    with pytest.raises(ValueError):
        capture_case(input_path, "bmp-1", gold)  # duplicate case id


def test_capture_with_agent_expected_entries(tmp_path):
    """Promoted agent patch: expected comes from the patch, not a replay."""
    input_path = _write_case_input(tmp_path, "back-matter-precedence")
    gold = tmp_path / "gold"
    patched = [
        {"title": "1 总则", "level": 1, "page": 1},
        {"title": "条文说明", "level": 1, "page": 2},  # the human-fixed level
    ]
    capture_case(input_path, "bmp-patch", gold, origin="promoted-agent-patch",
                 expected_entries=patched)
    expected = json.loads((gold / "bmp-patch" / "expected.json").read_text(encoding="utf-8"))
    assert expected["entries"] == patched
    # Under the default pack the tree says 条文说明=2 -> this case scores 0.5
    # until a rule change makes the gold reachable: the flywheel in numbers.
    metrics = score_case(gold / "bmp-patch")
    assert metrics["level_accuracy"] == 0.5
    # The patched expectations carry no node ids: the node view abstains
    # rather than inventing a diff against the replay's ids.
    assert metrics["node_diff"] is None
    # ...while the captured spine still stands: it is the pipeline product,
    # the patch lives only in expected.json.
    structure = json.loads((gold / "bmp-patch" / "structure.json").read_text(encoding="utf-8"))
    assert structure["doc_id"] == "bmp-patch"  # spine_id falls back to the case id


def test_missing_case_directory_counts_as_regression(tmp_path):
    gold = tmp_path / "gold"
    input_path = _write_case_input(tmp_path, "gb-standard")
    capture_case(input_path, "gone", gold, origin="curated")
    approve_case("gone", gold)
    import shutil
    shutil.rmtree(gold / "gone")
    report = evaluate_gold(gold)
    assert not report["gate"]["passed"]
    assert "gone" in report["aggregate"]["regressions"]
