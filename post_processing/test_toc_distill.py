"""Corpus distillation of the retoc override ledger (toc_eval.distill, M3).

Pure-core tests: no database, no HTTP. The behavioural pins follow the
contract (docs/toc-self-learning-loop.md §2.7): latest record per
(doc, rule), EXACT-value winner counting, deterministic tie breaks,
support/conflict thresholds, and the read-only gold-evidence flag. The
distiller must never touch the filesystem or mutate the records.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from toc_eval import OverrideRecord, approved_gold_doc_ids, capture_case, distill
from toc_eval.capture import approve_case
from toc_eval.distill import EVIDENCE_DOCS_CAP, MAX_CONFLICT, MIN_SUPPORT
from toc_eval.synthetics import build_case
from toc_rules import default_pack


def _rec(doc, overrides, level_changes=1):
    return OverrideRecord(doc_id=doc, overrides=overrides, level_changes=level_changes)


# ── support and the latest-record rule ────────────────────────────────


def test_support_counts_distinct_docs_not_records():
    report = distill([
        _rec("a", {"alignment.max_toc_depth": 4}),
        _rec("b", {"alignment.max_toc_depth": 4}),
    ])
    cand = report["candidates"][0]
    assert cand["rule_id"] == "alignment.max_toc_depth"
    assert cand["support"] == 2
    assert cand["docs"] == ["a", "b"]
    assert report["ledger_size"] == 2 and report["docs"] == 2


def test_latest_record_per_doc_and_rule_wins():
    report = distill([
        _rec("a", {"alignment.max_toc_depth": 4}),
        _rec("a", {"alignment.max_toc_depth": 6}),  # a's final word
        _rec("b", {"alignment.max_toc_depth": 6}),
    ])
    cand = report["candidates"][0]
    assert cand["value"] == 6
    assert cand["support"] == 2
    assert cand["conflict_ratio"] == 0.0


def test_mean_level_changes_covers_supporters():
    report = distill([
        _rec("a", {"alignment.max_toc_depth": 4}, level_changes=2),
        _rec("b", {"alignment.max_toc_depth": 4}, level_changes=4),
        _rec("c", {"alignment.max_toc_depth": 9}, level_changes=100),
    ])
    cand = report["candidates"][0]
    assert cand["value"] == 4 and cand["support"] == 2
    assert cand["mean_level_changes"] == 3.0
    assert cand["conflict_ratio"] == 0.3333  # 1 - 2/3


# ── deterministic winners and tie breaks ──────────────────────────────


def test_majority_beats_minority_per_rule():
    report = distill([
        _rec("a", {"signals.confidence.pattern": 0.95}),
        _rec("b", {"signals.confidence.pattern": 0.95}),
        _rec("c", {"signals.confidence.pattern": 0.97}),
    ])
    cand = report["candidates"][0]
    assert cand["value"] == 0.95
    assert cand["support"] == 2


def test_int_tie_break_prefers_smaller_value():
    # 10 sorts before 9 as a JSON key; the numeric tie break must still win.
    report = distill([
        _rec("a", {"alignment.max_toc_depth": 10}),
        _rec("b", {"alignment.max_toc_depth": 9}),
    ])
    cand = report["candidates"][0]
    assert cand["value"] == 9


def test_enum_tie_break_prefers_schema_order():
    report = distill([
        _rec("a", {"levels.inference.mode": "viterbi"}),
        _rec("b", {"levels.inference.mode": "pointwise"}),
    ])
    cand = report["candidates"][0]
    assert cand["value"] == "pointwise"


def test_bool_tie_break_prefers_false():
    report = distill([
        _rec("a", {"signals.bookmarks.enabled": True}),
        _rec("b", {"signals.bookmarks.enabled": False}),
    ])
    cand = report["candidates"][0]
    assert cand["value"] is False


def test_string_value_tie_break_is_key_order():
    report = distill([
        _rec("a", {"signals.pattern.appendix_re": "^附录"}),
        _rec("b", {"signals.pattern.appendix_re": "^Appendix"}),
    ])
    cand = report["candidates"][0]
    assert cand["value"] == "^Appendix"  # ASCII sorts before CJK as a JSON key


def test_list_values_group_by_exact_content():
    report = distill([
        _rec("a", {"linking.garbage_keywords": ["page", "页"]}),
        _rec("b", {"linking.garbage_keywords": ["page", "页"]}),
        _rec("c", {"linking.garbage_keywords": ["页", "page"]}),  # order matters
    ])
    cand = report["candidates"][0]
    assert cand["value"] == ["page", "页"]
    assert cand["support"] == 2


# ── promotability ─────────────────────────────────────────────────────


def test_clears_thresholds_and_differs_from_default():
    report = distill([_rec(d, {"alignment.max_toc_depth": 4}) for d in ("a", "b", "c")])
    cand = report["candidates"][0]
    assert cand["value"] == 4 != default_pack()["alignment"]["max_toc_depth"]
    assert cand["promotable"] is True
    assert cand["notes"] == []


def test_value_already_in_default_pack_is_not_promotable():
    default_depth = default_pack()["alignment"]["max_toc_depth"]
    report = distill([_rec(d, {"alignment.max_toc_depth": default_depth}) for d in ("a", "b", "c")])
    cand = report["candidates"][0]
    assert cand["promotable"] is False
    assert any("default pack" in n for n in cand["notes"])


def test_below_min_support_is_not_promotable():
    report = distill([_rec(f"d{d}", {"alignment.max_toc_depth": 4}) for d in range(MIN_SUPPORT - 1)])
    cand = report["candidates"][0]
    assert cand["promotable"] is False
    assert any(f"< {MIN_SUPPORT}" in n for n in cand["notes"])


def test_conflict_above_ceiling_is_not_promotable():
    supporters = [f"s{i}" for i in range(MIN_SUPPORT)]
    others = [f"o{i}" for i in range(MIN_SUPPORT)]
    report = distill(
        [_rec(d, {"alignment.max_toc_depth": 4}) for d in supporters]
        + [_rec(d, {"alignment.max_toc_depth": 6}) for d in others]
    )
    cand = report["candidates"][0]
    assert cand["conflict_ratio"] == 0.5 > MAX_CONFLICT
    assert cand["promotable"] is False
    assert any("conflict" in n for n in cand["notes"])


# ── evidence caps, gold flag, ordering, purity ────────────────────────


def test_evidence_docs_are_capped():
    n = EVIDENCE_DOCS_CAP + 2
    report = distill([_rec(f"d{i:02d}", {"alignment.max_toc_depth": 4}) for i in range(n)])
    cand = report["candidates"][0]
    assert len(cand["docs"]) == EVIDENCE_DOCS_CAP
    assert cand["docs_truncated"] == 2
    assert cand["support"] == n


def test_gold_evidence_counts_approved_supporters():
    report = distill(
        [_rec(d, {"alignment.max_toc_depth": 4}) for d in ("a", "b", "c")],
        gold_doc_ids={"b"},
    )
    assert report["candidates"][0]["gold_evidence"] == 1


def test_candidates_sorted_by_support_then_rule_id():
    report = distill([
        _rec("a", {"levels.fallback_default_level": 2}),
        _rec("b", {"levels.fallback_default_level": 2}),
        _rec("c", {"alignment.max_toc_depth": 4}),
    ])
    ids = [(c["support"], c["rule_id"]) for c in report["candidates"]]
    assert ids == sorted(ids, key=lambda x: (-x[0], x[1]))


def test_distill_is_pure_and_shaped():
    report = distill([])
    assert report == {"schema": 1, "ledger_size": 0, "docs": 0, "candidates": []}
    # Empty overrides never become candidates.
    assert distill([_rec("a", {})]).get("candidates", []) == []


# ── approved gold doc ids ─────────────────────────────────────────────


def _capture(gold_dir, case, doc_id, approve=True):
    case_dir = gold_dir.parent / "inputs" / case
    case_dir.mkdir(parents=True, exist_ok=True)
    input_path = case_dir / "input.json"
    input_path.write_text(json.dumps(build_case(case), ensure_ascii=False), encoding="utf-8")
    capture_case(input_path, case, gold_dir, origin="curated", doc_id=doc_id)
    if approve:
        approve_case(case, gold_dir)


def test_approved_gold_doc_ids(tmp_path):
    gold = tmp_path / "gold"
    _capture(gold, "gb-standard", "doc-approved")
    _capture(gold, "back-matter-precedence", "doc-candidate", approve=False)
    assert approved_gold_doc_ids(gold) == {"doc-approved"}


def test_approved_gold_doc_ids_empty_dir(tmp_path):
    assert approved_gold_doc_ids(tmp_path / "no-such-gold") == set()
