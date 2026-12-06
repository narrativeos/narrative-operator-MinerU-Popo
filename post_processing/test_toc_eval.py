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
from toc_eval.capture import approve_case, archive_case, list_cases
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
        "type": "root",
        "children": [
            {
                "type": "text",
                "title": "Default Title",
                "level": 1,
                "location": [{"page": 1}],
                "children": [],
            },
            {
                "type": "text",
                "title": "1 总则",
                "level": 1,
                "location": [{"page": 3}],
                "children": [
                    {"type": "text", "title": "", "level": -1, "children": []},
                    {
                        "type": "text",
                        "title": "1.1 范围",
                        "level": 2,
                        "location": [{"page": 4}],
                        "children": [],
                    },
                ],
            },
            {"type": "image", "title": "图1", "level": -1, "children": []},
        ],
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


def test_includable_unselected_reports_alignable_not_missing():
    """R44 design A: two equally optimal alignments exist (e0↔p1 or
    e1↔p0); the canonical backtrace walks one and skips the other.  The
    skipped entry is includable — some optimal alignment CAN take it —
    so it reports as alignable with its produced partner, never missing."""
    expected = [
        {"title": "1 A", "level": 1, "page": 3},
        {"title": "1 B", "level": 1, "page": 4},
    ]
    produced = [
        {"title": "1 B", "level": 1, "page": 4, "node_id": "nB"},
        {"title": "1 A", "level": 1, "page": 3, "node_id": "nA"},
    ]
    m = align_and_score(expected, produced)
    assert m["coverage"] == 0.5
    assert len(m["diff"]) == 1
    row = m["diff"][0]
    assert row["issue"] == "alignable"
    assert row["title"] == "1 B"
    assert row["produced_node_id"] == "nB"
    assert row["produced_page"] == 4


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
    neutral = evaluate_gold(
        gold,
        {
            "signals": {
                "pattern": {
                    "back_matter_titles": ["条文说明", "编制说明", "修订说明", "勘误表"]
                }
            }
        },
    )
    assert neutral["gate"]["passed"], neutral
    assert neutral["aggregate"]["regressions"] == []

    # R10 转正: the default pack runs the viterbi global path, and the
    # pattern-confidence probe alone no longer moves 条文说明. The probe also
    # switches inference back to pointwise — S3 above S2 then flips 条文说明
    # 2 -> 1 in ONE case only (raising toc confidence would also demote 总则
    # to S1 numbering, so the probe raises the pattern confidence instead —
    # S1/S2 stay put).
    flipped = evaluate_gold(
        gold,
        {
            "levels": {"inference": {"mode": "pointwise"}},
            "signals": {"confidence": {"pattern": 0.97}},
        },
    )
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
    assert source == {
        "origin": "capture",
        "doc_id": "doc-1",
        "captured_by": "toc_eval.capture",
    }

    manifest = json.loads((gold / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema"] == 1
    assert manifest["cases"] == [
        {"case_id": "bmp-1", "status": "candidate", "origin": "capture"}
    ]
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
    capture_case(
        input_path,
        "bmp-patch",
        gold,
        origin="promoted-agent-patch",
        expected_entries=patched,
    )
    expected = json.loads(
        (gold / "bmp-patch" / "expected.json").read_text(encoding="utf-8")
    )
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
    structure = json.loads(
        (gold / "bmp-patch" / "structure.json").read_text(encoding="utf-8")
    )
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


# ── archive lifecycle (docs/weihai-toc-gold-set-intake.md §4) ────────


def test_archive_case_marks_manifest_and_keeps_directory(tmp_path):
    import pytest

    gold = tmp_path / "gold"
    input_path = _write_case_input(tmp_path, "gb-standard")
    capture_case(input_path, "keep-1", gold)
    capture_case(input_path, "old-1", gold)
    approve_case("keep-1", gold)

    with pytest.raises(KeyError):
        archive_case("nope", gold)

    assert archive_case("old-1", gold) == {"case_id": "old-1", "status": "archived"}
    manifest = json.loads((gold / "manifest.json").read_text(encoding="utf-8"))
    assert {c["case_id"]: c["status"] for c in manifest["cases"]} == {
        "keep-1": "approved",
        "old-1": "archived",
    }
    assert (gold / "old-1").is_dir()  # 退役不删目录: revisions ledger stays


def test_archived_cases_are_skipped_by_the_gate(tmp_path):
    gold = tmp_path / "gold"
    input_path = _write_case_input(tmp_path, "gb-standard")
    capture_case(input_path, "keep-1", gold)
    capture_case(input_path, "old-1", gold)
    approve_case("keep-1", gold)
    archive_case("old-1", gold)

    report = evaluate_gold(gold)
    by_id = {c["case_id"]: c for c in report["cases"]}
    # skipped, never scored: no baseline/candidate payloads on the report
    assert by_id["old-1"] == {"case_id": "old-1", "status": "archived", "skipped": True}
    assert report["aggregate"]["approved_cases"] == 1
    assert report["gate"]["passed"]


def test_archived_case_with_vanished_directory_is_not_a_regression(tmp_path):
    import shutil

    gold = tmp_path / "gold"
    input_path = _write_case_input(tmp_path, "gb-standard")
    capture_case(input_path, "alive", gold)
    capture_case(input_path, "gone-archived", gold)
    approve_case("alive", gold)
    archive_case("gone-archived", gold)
    shutil.rmtree(gold / "gone-archived")

    report = evaluate_gold(gold)
    assert report["aggregate"]["regressions"] == []
    assert report["gate"]["passed"]


# ── R22 C1 gate semantics: coverage hard gate / level trend / sentinel ─


def _set_role(gold, case_id, role):
    manifest = json.loads((gold / "manifest.json").read_text(encoding="utf-8"))
    for case in manifest["cases"]:
        if case["case_id"] == case_id:
            case["role"] = role
    (gold / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def test_level_accuracy_is_no_longer_an_absolute_gate(tmp_path):
    """R22 C1: the 0.9 level_accuracy floor was structurally unreachable
    (level-taxonomy mismatch, not per-entry error). A case at level_accuracy
    0.5 with full coverage must PASS and stay visible as a trend metric."""
    input_path = _write_case_input(tmp_path, "back-matter-precedence")
    gold = tmp_path / "gold"
    patched = [
        {"title": "1 总则", "level": 1, "page": 1},
        {"title": "条文说明", "level": 1, "page": 2},  # the default pack tree says 2
    ]
    capture_case(input_path, "lvl-trend", gold, expected_entries=patched)
    approve_case("lvl-trend", gold)
    report = evaluate_gold(gold)
    assert report["gate"]["passed"], report
    cand = report["cases"][0]["candidate"]
    assert cand["level_accuracy"] == 0.5 and cand["coverage"] == 1.0
    assert report["aggregate"]["coverage"] == 1.0
    assert report["aggregate"]["level_accuracy"] == 0.5  # reported, never gates


def test_coverage_below_minimum_fails_the_gate(tmp_path):
    """The new hard gate: gold-role aggregate coverage < coverage_min fails
    even when every aligned entry is level-correct."""
    input_path = _write_case_input(tmp_path, "back-matter-precedence")
    gold = tmp_path / "gold"
    patched = [
        {"title": "1 总则", "level": 1, "page": 1},
        {"title": "条文说明", "level": 2, "page": 2},
        {"title": "附录Z 根本不存在的章节", "level": 1, "page": 9},
    ]
    capture_case(input_path, "cov-gap", gold, expected_entries=patched)
    approve_case("cov-gap", gold)
    report = evaluate_gold(gold)
    assert not report["gate"]["passed"]
    assert report["aggregate"]["coverage"] == round(2 / 3, 4)
    assert report["aggregate"]["level_accuracy"] == 1.0
    assert any("aggregate coverage" in r for r in report["gate"]["reasons"])


def test_sentinel_drift_is_reported_but_never_gates(tmp_path):
    """A sentinel-role case is the drift canary: its level drop shows in
    the report and in aggregate.sentinel_drift, but the gate stays green
    and aggregate.coverage is untouched by it."""
    gold = tmp_path / "gold"
    for name, case_id in (
        ("gb-standard", "gold-1"),
        ("back-matter-precedence", "sent-1"),
    ):
        input_path = _write_case_input(tmp_path, name)
        capture_case(input_path, case_id, gold, origin="curated")
        approve_case(case_id, gold)
    _set_role(gold, "sent-1", "sentinel")

    # The flip probe moves 条文说明 2 -> 1 in the sentinel case only.
    flipped = evaluate_gold(
        gold,
        {
            "levels": {"inference": {"mode": "pointwise"}},
            "signals": {"confidence": {"pattern": 0.97}},
        },
    )
    by_id = {c["case_id"]: c for c in flipped["cases"]}
    assert by_id["sent-1"]["regressed"] is True
    assert by_id["sent-1"]["role"] == "sentinel"
    assert by_id["gold-1"]["regressed"] is False
    assert flipped["aggregate"]["regressions"] == []
    assert flipped["aggregate"]["sentinel_drift"] == ["sent-1"]
    assert flipped["aggregate"]["coverage"] == 1.0
    # The drift is visible as a trend: gold 1.0 + sentinel 0.5 over 2 approved.
    assert flipped["aggregate"]["level_accuracy"] == 0.75
    assert flipped["gate"]["passed"], flipped


def _write_middle_defects(case_dir, defects, case_id):
    (case_dir / "middle_defects.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "case_id": case_id,
                "registered": "2026-12-06",
                "registered_by": "R44-E",
                "defects": defects,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def test_middle_defect_ledger_excludes_source_rows_but_metrics_stay_raw(tmp_path):
    """R44-E: a diff row registered against a raw-data defect (evidence in
    gold/<case>/middle_defects.json) leaves the report diff; coverage /
    level_accuracy keep counting it, so the gate still sees raw truth."""
    input_path = _write_case_input(tmp_path, "back-matter-precedence")
    gold = tmp_path / "gold"
    patched = [
        {"title": "1 总则", "level": 1, "page": 1},
        {"title": "条文说明", "level": 2, "page": 2},
        {"title": "附录Z 根本不存在的章节", "level": 1, "page": 9},
    ]
    capture_case(input_path, "ledger-1", gold, expected_entries=patched)
    approve_case("ledger-1", gold)
    _write_middle_defects(
        gold / "ledger-1",
        [
            {
                "id": "r44e-syn-1",
                "expected_title": "附录Z 根本不存在的章节",
                "expected_page": 9,
                "issue": "missing",
                "defect_type": "document",
                "disposition": "source_defect",
                "classification": "final",
                "produced_node_id": None,
                "evidence": [
                    {"source": "block", "index": 0, "page": 9, "text": "附录Z"}
                ],
                "note": "合成用例:登记后应从报告 diff 消失,metrics 保持 raw",
            }
        ],
        "ledger-1",
    )
    report = evaluate_gold(gold)
    case = report["cases"][0]
    cand = case["candidate"]
    assert cand["source_defects_excluded"] == 1
    assert "附录Z 根本不存在的章节" not in {d["title"] for d in cand["diff"]}
    # Metrics stay raw: the missing row still counts against coverage, and
    # the gate still fails on it (2/3 < 0.95) — the ledger moved no metric.
    assert cand["coverage"] < 1
    assert not report["gate"]["passed"]
    assert any("coverage" in r for r in report["gate"]["reasons"])
    assert report["aggregate"]["source_defects_excluded"] == 1


def test_middle_defect_ledger_rule_rows_stay_and_stale_entries_are_inert(tmp_path):
    """R44-E: only source_defect dispositions leave the diff; a rule_defect
    row matching a diff row stays, and a ledger entry with no matching diff
    row (stale registration) changes nothing."""
    input_path = _write_case_input(tmp_path, "back-matter-precedence")
    gold = tmp_path / "gold"
    patched = [
        {"title": "1 总则", "level": 1, "page": 1},
        {"title": "条文说明", "level": 2, "page": 2},
        {"title": "附录Z 根本不存在的章节", "level": 1, "page": 9},
    ]
    capture_case(input_path, "ledger-2", gold, expected_entries=patched)
    approve_case("ledger-2", gold)
    _write_middle_defects(
        gold / "ledger-2",
        [
            {
                "id": "r44e-syn-2",
                "expected_title": "附录Z 根本不存在的章节",
                "expected_page": 9,
                "issue": "missing",
                "defect_type": "rule",
                "disposition": "rule_defect",
                "classification": "final",
                "produced_node_id": None,
                "evidence": [],
                "note": "规则缺陷:即使匹配 diff 行也应留在输出里",
            },
            {
                "id": "r44e-syn-3",
                "expected_title": "不存在的陈旧条目",
                "expected_page": 99,
                "issue": "missing",
                "defect_type": "ocr",
                "disposition": "source_defect",
                "classification": "final",
                "produced_node_id": None,
                "evidence": [],
                "note": "陈旧登记:diff 中无对应行,应 inert",
            },
        ],
        "ledger-2",
    )
    report = evaluate_gold(gold)
    cand = report["cases"][0]["candidate"]
    assert cand["source_defects_excluded"] == 0
    assert "附录Z 根本不存在的章节" in {d["title"] for d in cand["diff"]}


def test_middle_defect_ledger_rejects_unknown_schema(tmp_path):
    input_path = _write_case_input(tmp_path, "gb-standard")
    gold = tmp_path / "gold"
    capture_case(input_path, "ledger-3", gold)
    approve_case("ledger-3", gold)
    (gold / "ledger-3" / "middle_defects.json").write_text(
        json.dumps({"schema": 2, "defects": []}), encoding="utf-8"
    )
    import pytest

    with pytest.raises(ValueError):
        evaluate_gold(gold)
