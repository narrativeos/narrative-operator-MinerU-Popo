"""Gold-set scoring and regression gate for TOC rule changes.

Contract: docs/toc-self-learning-loop.md §2.3.

For every gold case the tree stage is replayed under a candidate rule pack
(:func:`toc_rules.use_pack`) and the resulting ``tree`` title sequence is
compared with the human-approved ``expected.json``:

- titles align by normalized-title LCS >= :data:`ALIGN_TITLE_LCS_MIN`
  (order-preserving, longest-common-subsequence DP);
- ``level_accuracy``          — share of aligned titles whose level matches;
- ``level_jump_violations``   — adjacent titles in reading order whose level
  jumps by more than one;
- ``coverage``                — share of expected titles found in the tree;
- ``eds``                     — 1 - level-sequence edit distance / max length.

Gate semantics (the ONLY channel through which a rule change may take
effect; R22 C1 decision, docs/toc-self-learning-loop.md §2.3):

* hard gate — aggregate ``coverage`` over approved ``gold``-role cases
  must stay at or above ``thresholds.coverage_min``;
* regression channel — candidate vs baseline **case by case**; an
  approved ``gold``-role case whose ``coverage`` OR ``level_accuracy``
  drops fails once regressions exceed ``thresholds.max_regressions``;
* ``level_accuracy``/``eds`` are trend metrics only: reported per case and
  in aggregate, never gated by an absolute floor. The produced level
  taxonomy is not pyramid-aligned with gold (jixie74324: expected L2-L5
  vs produced L1-L3), so absolute level accuracy is structurally capped
  near 0.35 and the retired ``level_accuracy_min: 0.9`` was permanently
  red (measured aggregate 0.824 at R22). A relative parent-edge metric is
  scheduled for R23;
* ``sentinel``-role cases (self-referential captures: expected == pipeline
  output) are scored and their per-case drift is reported under
  ``aggregate.sentinel_drift``, but they never enter the aggregate or
  fail the gate.

Scoring parameters here (alignment threshold) are deliberately NOT part of
the TOC rule pack: the yardstick must not move together with the thing it
measures.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from get_json_tree import _lcs_ratio, _normalize_title, build_tree_from_raw
from toc_rules import pack_info, use_pack
from toc_structure import id_level_diff

# Scoring-side title-alignment threshold. Independent of the TOC rule pack.
ALIGN_TITLE_LCS_MIN: float = 0.85

DEFAULT_MANIFEST: dict[str, Any] = {
    "schema": 1,
    "thresholds": {"coverage_min": 0.95, "max_regressions": 0},
    "cases": [],
}


def default_gold_dir() -> Path:
    """Repo-root ``gold/`` (this file lives at post_processing/toc_eval/)."""
    return Path(__file__).resolve().parents[2] / "gold"


# ── Case IO ───────────────────────────────────────────────────────────


def load_manifest(gold_dir: Path) -> dict[str, Any]:
    path = gold_dir / "manifest.json"
    if not path.exists():
        return json.loads(json.dumps(DEFAULT_MANIFEST))
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("schema") != 1:
        raise ValueError(f"unsupported gold manifest schema: {manifest.get('schema')}")
    return manifest


def save_manifest(gold_dir: Path, manifest: dict[str, Any]) -> None:
    gold_dir.mkdir(parents=True, exist_ok=True)
    (gold_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def load_case_input(case_dir: Path) -> dict[str, Any]:
    """Load a case input as ``{blocks, toc, ...}`` (never mutated)."""
    raw = json.loads((case_dir / "input.json").read_text(encoding="utf-8"))
    if isinstance(raw, list):
        raw = {"blocks": raw, "toc": {}}
    return raw


def load_case_expected(case_dir: Path) -> list[dict[str, Any]]:
    entries = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))
    if isinstance(entries, dict):
        entries = entries.get("entries", [])
    return entries


def load_middle_defects(case_dir: Path) -> list[dict[str, Any]]:
    """R44-E: optional per-case middle-layer defect ledger.

    ``gold/<case>/middle_defects.json`` registers diff rows attributable
    to raw OCR / document-data defects (evidence lives in the case
    input), so they stop being carried as rule defects in the final
    report. Absent file = empty ledger (the common case).
    """
    path = case_dir / "middle_defects.json"
    if not path.exists():
        return []
    doc = json.loads(path.read_text(encoding="utf-8"))
    if doc.get("schema") != 1:
        raise ValueError(f"unsupported middle_defects schema: {doc.get('schema')}")
    defects = doc.get("defects")
    if not isinstance(defects, list):
        raise ValueError("middle_defects 'defects' must be a list")
    for defect in defects:
        for field in ("id", "expected_title", "expected_page", "issue", "disposition"):
            if field not in defect or defect[field] in (None, ""):
                raise ValueError(
                    f"middle defect {defect.get('id')!r} missing {field!r}"
                )
    return defects


# ── Sequence extraction ───────────────────────────────────────────────


def extract_title_sequence(tree: dict[str, Any]) -> list[dict[str, Any]]:
    """Text-title nodes in tree order: {title, level, page, node_id}.

    Same filter as ``rebalance_tree``: ``type == "text"`` with a title,
    skipping the synthetic "Default Title" container headings. The
    deterministic ``node_id`` rides along so alignment (and the revision
    lineage in toc_structure) can speak in node identity; entries built
    without a tree (handcrafted expectations) simply carry None.
    """
    seq: list[dict[str, Any]] = []

    def _walk(node: dict[str, Any]) -> None:
        for child in node.get("children", []):
            if child.get("type") == "text" and child.get("title"):
                title = str(child["title"]).strip()
                if title and title != "Default Title":
                    page = None
                    for loc in child.get("location") or []:
                        if loc.get("page") is not None:
                            page = loc["page"]
                            break
                    if page is None:
                        page = child.get("page")
                    item = {"title": title, "level": child.get("level"), "page": page}
                    if child.get("node_id"):
                        item["node_id"] = child["node_id"]
                    seq.append(item)
            _walk(child)

    _walk(tree)
    return seq


# ── Comparison ────────────────────────────────────────────────────────


def _titles_match(a: str, b: str) -> bool:
    na, nb = _normalize_title(a), _normalize_title(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    return _lcs_ratio(na, nb) >= ALIGN_TITLE_LCS_MIN


def _entries_match(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Alignment predicate: node identity when both sides carry it.

    When both entries have a deterministic ``node_id`` the ids decide and
    decide alone — the same blocks re-levelled are the same node, and two
    nodes that merely share a title are not. Otherwise fall back to the
    title LCS match (handcrafted expectations and every corpus written
    before node ids carry none, so their behaviour is byte-for-byte the
    old one).
    """
    na, nb = a.get("node_id"), b.get("node_id")
    if na and nb:
        return na == nb
    return _titles_match(str(a.get("title") or ""), str(b.get("title") or ""))


def align_and_score(
    expected: list[dict[str, Any]],
    produced: list[dict[str, Any]],
) -> dict[str, Any]:
    """Align sequences and compute the four gold metrics + title diff.

    R44 design A: ``missing`` is path-invariant — an entry reports as
    missing only when NO LCS-optimal alignment can take it, and an
    includable entry the canonical backtrace walked past reports as
    ``alignable`` with its produced partner.  Coverage / level_accuracy /
    matched_pairs stay the canonical alignment's: the gate never moves.
    """
    e_len, p_len = len(expected), len(produced)

    # Match matrix once: the predicate (node identity or title LCS) is the
    # expensive half, and the forward DP, the backtrace and the
    # includability scan below all read the same cells.
    match = [[_entries_match(e, p) for p in produced] for e in expected]

    # Order-preserving LCS DP on the match predicate (prefix tables).
    dp = [[0] * (p_len + 1) for _ in range(e_len + 1)]
    for i in range(1, e_len + 1):
        for j in range(1, p_len + 1):
            if match[i - 1][j - 1]:
                dp[i][j] = dp[i - 1][j - 1] + 1
            else:
                dp[i][j] = max(dp[i - 1][j], dp[i][j - 1])
    total = dp[e_len][p_len]

    # Backward LCS on suffixes: dpB[i][j] = LCS(expected[i:], produced[j:]).
    dpB = [[0] * (p_len + 1) for _ in range(e_len + 1)]
    for i in range(e_len - 1, -1, -1):
        for j in range(p_len - 1, -1, -1):
            if match[i][j]:
                dpB[i][j] = dpB[i + 1][j + 1] + 1
            else:
                dpB[i][j] = max(dpB[i + 1][j], dpB[i][j + 1])

    matched_pairs: list[tuple[int, int]] = []
    i, j = e_len, p_len
    while i > 0 and j > 0:
        if match[i - 1][j - 1]:
            matched_pairs.append((i - 1, j - 1))
            i -= 1
            j -= 1
        elif dp[i - 1][j] >= dp[i][j - 1]:
            i -= 1
        else:
            j -= 1
    matched_pairs.reverse()

    aligned = len(matched_pairs)
    correct = sum(
        1
        for ei, pj in matched_pairs
        if expected[ei].get("level") == produced[pj].get("level")
    )
    level_accuracy = correct / aligned if aligned else 0.0
    coverage = aligned / e_len if e_len else 1.0

    jump_violations = sum(
        1
        for k in range(1, p_len)
        if isinstance(produced[k].get("level"), int)
        and isinstance(produced[k - 1].get("level"), int)
        and produced[k]["level"] > produced[k - 1]["level"] + 1
    )

    e_levels = [str(x.get("level")) for x in expected]
    p_levels = [str(x.get("level")) for x in produced]
    dist = _levenshtein(e_levels, p_levels)
    denom = max(e_len, p_len)
    eds = 1.0 - (dist / denom) if denom else 1.0

    diff: list[dict[str, Any]] = []
    matched_e = {ei for ei, _ in matched_pairs}
    for ei, exp in enumerate(expected):
        if ei not in matched_e:
            # includable = some LCS-optimal alignment takes this pair:
            # prefix through it + 1 + suffix after it still sums to the
            # optimum.  First such partner wins the report (an entry with
            # several partners is the historical swap class, _r44 §2.2).
            partner = next(
                (
                    pj
                    for pj in range(p_len)
                    if match[ei][pj] and dp[ei][pj] + 1 + dpB[ei + 1][pj + 1] == total
                ),
                None,
            )
            if partner is None:
                diff.append(
                    {
                        "title": exp.get("title"),
                        "page": exp.get("page"),
                        "expected_level": exp.get("level"),
                        "produced_level": None,
                        "issue": "missing",
                    }
                )
            else:
                diff.append(
                    {
                        "title": exp.get("title"),
                        "page": exp.get("page"),
                        "expected_level": exp.get("level"),
                        "produced_level": produced[partner].get("level"),
                        "produced_page": produced[partner].get("page"),
                        "produced_node_id": produced[partner].get("node_id"),
                        "issue": "alignable",
                    }
                )
        else:
            pj = next(p for e, p in matched_pairs if e == ei)
            if expected[ei].get("level") != produced[pj].get("level"):
                diff.append(
                    {
                        "title": expected[ei].get("title"),
                        "page": expected[ei].get("page"),
                        "expected_level": expected[ei].get("level"),
                        "produced_level": produced[pj].get("level"),
                        "issue": "level_mismatch",
                    }
                )

    return {
        "expected_titles": e_len,
        "produced_titles": p_len,
        "level_accuracy": round(level_accuracy, 4),
        "level_jump_violations": jump_violations,
        "coverage": round(coverage, 4),
        "eds": round(eds, 4),
        "diff": diff,
    }


def _levenshtein(a: list[str], b: list[str]) -> int:
    if not a:
        return len(b)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


# ── Run one case / the whole gold set ─────────────────────────────────


def replay_case(
    case_dir: Path, overrides: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Rebuild the tree stage for one case under the given pack (fresh input)."""
    with use_pack(overrides):
        output = build_tree_from_raw(load_case_input(case_dir))
    return output


def apply_middle_defect_ledger(
    result: dict[str, Any], defects: list[dict[str, Any]]
) -> int:
    """R44-E: move ledger-registered source defects out of the visible diff.

    A diff row matches a ledger entry on ``(str(title), str(page),
    str(issue))`` — all three fields ride on the row from expected.json,
    so the key is exact and unique. Rows whose entry disposition is
    ``source_defect`` leave ``diff``; the ledger file itself stays the
    explicit list (middle layer), the report keeps only the count.
    Metrics stay RAW: coverage / level_accuracy keep counting the
    excluded rows, so the gate never moves because the ledger moved.
    Entries with no remaining diff row (fixed since registration, or
    never matching) are inert.
    """
    if not defects:
        return 0
    keys = {
        (str(d["expected_title"]), str(d["expected_page"]), str(d["issue"]))
        for d in defects
        if d.get("disposition") == "source_defect"
    }
    if not keys:
        return 0
    diff = result.get("diff") or []
    kept = [
        row
        for row in diff
        if (str(row.get("title")), str(row.get("page")), str(row.get("issue")))
        not in keys
    ]
    excluded = len(diff) - len(kept)
    if excluded:
        result["diff"] = kept
    return excluded


def score_case(
    case_dir: Path, overrides: dict[str, Any] | None = None
) -> dict[str, Any]:
    expected = load_case_expected(case_dir)
    output = replay_case(case_dir, overrides)
    produced = extract_title_sequence(output["tree"])
    result = align_and_score(expected, produced)
    # R44-E: source-defect ledger — rows registered against raw OCR /
    # document-data defects leave the visible diff; metrics stay raw so
    # the gate never moves because the ledger moved.
    result["source_defects_excluded"] = apply_middle_defect_ledger(
        result, load_middle_defects(case_dir)
    )
    # M4-B: the same comparison in node identity, on the same precondition
    # the scorer's id alignment has (M4-A): both sides carry ids. A patch
    # case whose expected entries predate ids gets None, not a diff that
    # claims every node is new or gone.
    both_ids = bool(expected) and all(e.get("node_id") for e in expected)
    result["node_diff"] = id_level_diff(expected, produced) if both_ids else None
    result["vlm_decisions"] = len(output.get("vlm_decisions") or [])
    return result


def evaluate_gold(
    gold_dir: Path | None = None,
    overrides: dict[str, Any] | None = None,
    baseline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Score the whole gold set and apply the anti-regression gate.

    *overrides* is the candidate pack (None = current default); *baseline*
    is the pack to compare against (None = default). Only ``approved``
    cases count toward the gate; ``candidate`` cases are informational;
    ``archived`` cases are retired and skipped entirely (directory kept,
    not scored; docs/weihai-toc-gold-set-intake.md §4). The manifest
    ``role`` separates ``gold`` (default: aggregates + regression channel)
    from ``sentinel`` (self-referential captures: drift reported under
    ``aggregate.sentinel_drift``, never gates; R22 C1,
    docs/toc-self-learning-loop.md §2.3).
    """
    gold_dir = Path(gold_dir) if gold_dir else default_gold_dir()
    manifest = load_manifest(gold_dir)
    thresholds = manifest.get("thresholds", DEFAULT_MANIFEST["thresholds"])
    cov_min = thresholds.get("coverage_min", 0.95)
    max_regressions = thresholds.get("max_regressions", 0)

    case_reports: list[dict[str, Any]] = []
    regressions: list[str] = []
    sentinel_drift: list[str] = []
    coverages: list[float] = []
    accs: list[float] = []
    excluded_total = 0

    for case_meta in manifest.get("cases", []):
        case_id = case_meta.get("case_id")
        status = case_meta.get("status", "candidate")
        role = case_meta.get("role", "gold")
        if status == "archived":
            case_reports.append({"case_id": case_id, "status": status, "skipped": True})
            continue
        case_dir = gold_dir / case_id
        if not case_dir.is_dir():
            case_reports.append(
                {"case_id": case_id, "role": role, "error": "case directory missing"}
            )
            (regressions if role == "gold" else sentinel_drift).append(case_id)
            continue

        cand = score_case(case_dir, overrides)
        excluded_total += int(cand.get("source_defects_excluded") or 0)
        base = (
            score_case(case_dir, baseline)
            if baseline is not None or overrides is not None
            else cand
        )
        regressed = status == "approved" and (
            cand["coverage"] < base["coverage"] - 1e-9
            or cand["level_accuracy"] < base["level_accuracy"] - 1e-9
        )
        if regressed:
            (regressions if role == "gold" else sentinel_drift).append(case_id)
        if status == "approved":
            accs.append(cand["level_accuracy"])
            if role == "gold":
                coverages.append(cand["coverage"])

        case_reports.append(
            {
                "case_id": case_id,
                "status": status,
                "role": role,
                "baseline": base,
                "candidate": cand,
                "regressed": regressed,
            }
        )

    aggregate_coverage = sum(coverages) / len(coverages) if coverages else 0.0
    aggregate_accuracy = sum(accs) / len(accs) if accs else 0.0
    reasons: list[str] = []
    if not coverages:
        reasons.append("no approved gold-role cases in gold set")
    if aggregate_coverage < cov_min:
        reasons.append(f"aggregate coverage {aggregate_coverage:.4f} < {cov_min}")
    if len(regressions) > max_regressions:
        reasons.append(
            f"{len(regressions)} regressed case(s) > max_regressions {max_regressions}"
            + (f": {', '.join(regressions)}" if regressions else "")
        )

    with use_pack(overrides):
        from toc_rules import active_pack

        cand_info = pack_info(active_pack())
    with use_pack(baseline):
        from toc_rules import active_pack

        base_info = pack_info(active_pack())

    return {
        "schema": 1,
        "gate": {"passed": not reasons, "reasons": reasons},
        "rule_pack": {"candidate": cand_info, "baseline": base_info},
        "thresholds": {"coverage_min": cov_min, "max_regressions": max_regressions},
        "aggregate": {
            "approved_cases": len(accs),
            "gold_cases": len(coverages),
            "coverage": round(aggregate_coverage, 4),
            "level_accuracy": round(aggregate_accuracy, 4),
            "source_defects_excluded": excluded_total,
            "regressions": regressions,
            "sentinel_drift": sentinel_drift,
        },
        "cases": case_reports,
    }
