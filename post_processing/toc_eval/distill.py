"""Corpus distillation: the retoc override ledger -> rule-pack candidates.

Contract: docs/toc-self-learning-loop.md §2.7.

The distiller is a READ-ONLY proposal machine. It never writes the rule
pack and never promotes anything: it aggregates the per-document
overrides users and the built-in agent actually adopted (the retoc
ledger written by ``api.services.queue.record_retoc_override``), reports
support, conflicts and gold evidence for every recurring change, and
hands the candidate list to a human — whose code review stays the only
promotion path (§3/§4 write-domain guarantees).

Aggregation is deliberately deterministic: per (document, rule) the
LATEST ledger record wins, then winners are counted by EXACT value — no
tolerance bands, no weighted medians — so the same ledger always distills
to the same candidates. Ties between equally supported values break
toward the smaller number for int/number rules, the earlier schema entry
for enums, and the first document (id order) otherwise.

The support/conflict thresholds below are distiller-side policy, NOT
rule-pack data: changing them changes what gets *proposed*, never what a
replay does (the same separation as ``score.py``'s alignment threshold).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from toc_rules import RULE_SCHEMA, default_pack

from .capture import list_cases
from .score import default_gold_dir

MIN_SUPPORT: int = 3           # distinct documents before a value is promotable
MAX_CONFLICT: float = 0.4      # share of documents preferring other values
EVIDENCE_DOCS_CAP: int = 10    # documents listed per candidate


@dataclass
class OverrideRecord:
    """One ledger row as the distiller sees it: flattened overrides only."""

    doc_id: str
    overrides: dict[str, Any]
    level_changes: int = 0


def _default_value(rule_id: str) -> Any:
    """The default pack's value for a dotted rule id (None if unknown)."""
    node: Any = default_pack()
    for part in rule_id.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _value_key(value: Any) -> str:
    """Canonical key for exact-value grouping (JSON-identical values merge)."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def _break_tie(rule_id: str, a: Any, key_a: str, b: Any, key_b: str) -> Any:
    """Deterministic winner between equally supported values."""
    if isinstance(a, (int, float)) and not isinstance(a, bool) and \
            isinstance(b, (int, float)) and not isinstance(b, bool):
        return a if float(a) <= float(b) else b
    spec = RULE_SCHEMA.get(rule_id) or {}
    if spec.get("type") == "enum":
        values = spec.get("values", [])
        rank_a = values.index(a) if a in values else len(values)
        rank_b = values.index(b) if b in values else len(values)
        return a if rank_a <= rank_b else b
    return a if key_a <= key_b else b


def distill(
    records: list[OverrideRecord],
    gold_doc_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Aggregate the override ledger into ranked, gate-checkable candidates.

    Pure: no filesystem or database access (the endpoint gathers the
    records and the gold doc ids). A candidate reports the winning value
    per rule, how many distinct documents adopted it, how strongly the
    documents that touched the rule disagreed, the mean level-change count
    of the adopting records, how many supporters are already gold cases,
    and whether the value clears :data:`MIN_SUPPORT` /
    :data:`MAX_CONFLICT` and differs from the default pack.
    """
    gold_doc_ids = gold_doc_ids or set()

    # Latest record per (doc, rule) — a document's final word on each rule.
    latest: dict[tuple[str, str], tuple[Any, int]] = {}
    docs_seen: set[str] = set()
    for record in records:
        docs_seen.add(record.doc_id)
        for rule_id, value in record.overrides.items():
            latest[(record.doc_id, rule_id)] = (value, record.level_changes)

    rule_ids = sorted({rule_id for _, rule_id in latest})
    candidates: list[dict[str, Any]] = []
    for rule_id in rule_ids:
        per_doc: dict[str, tuple[Any, int]] = {
            doc_id: value for (doc_id, rid), value in latest.items() if rid == rule_id
        }
        groups: dict[str, list[tuple[str, tuple[Any, int]]]] = {}
        for doc_id, entry in per_doc.items():
            groups.setdefault(_value_key(entry[0]), []).append((doc_id, entry))

        best_key = ""
        best: list[tuple[str, tuple[Any, int]]] = []
        for key in sorted(groups):
            group = groups[key]
            if len(group) > len(best):
                best_key, best = key, group
            elif best and len(group) == len(best):
                winner = _break_tie(rule_id, group[0][1][0], key, best[0][1][0], best_key)
                if _value_key(winner) == key:
                    best_key, best = key, group

        winner_value = best[0][1][0]
        support = len(best)
        total = len(per_doc)
        conflict_ratio = 1.0 - support / total if total else 0.0
        mean_level_changes = sum(entry[1] for _, entry in best) / support if support else 0.0
        supporters = sorted(doc_id for doc_id, _ in best)

        default_value = _default_value(rule_id)
        already_default = _value_key(winner_value) == _value_key(default_value)
        promotable = support >= MIN_SUPPORT and conflict_ratio <= MAX_CONFLICT and not already_default

        notes: list[str] = []
        if already_default:
            notes.append("value already matches the default pack")
        if support < MIN_SUPPORT:
            notes.append(f"support {support} < {MIN_SUPPORT} documents")
        if conflict_ratio > MAX_CONFLICT:
            notes.append(f"conflict ratio {conflict_ratio:.2f} > {MAX_CONFLICT}")

        candidates.append({
            "rule_id": rule_id,
            "value": winner_value,
            "support": support,
            "docs": supporters[:EVIDENCE_DOCS_CAP],
            "docs_truncated": max(0, len(supporters) - EVIDENCE_DOCS_CAP),
            "total_docs": total,
            "conflict_ratio": round(conflict_ratio, 4),
            "mean_level_changes": round(mean_level_changes, 2),
            "gold_evidence": sum(1 for doc_id in supporters if doc_id in gold_doc_ids),
            "default_value": default_value,
            "promotable": promotable,
            "notes": notes,
        })

    candidates.sort(key=lambda c: (-c["support"], c["rule_id"]))
    return {
        "schema": 1,
        "ledger_size": len(records),
        "docs": len(docs_seen),
        "candidates": candidates,
    }


def approved_gold_doc_ids(gold_dir: Path | None = None) -> set[str]:
    """doc_ids covered by ``approved`` gold cases (empty when unreadable).

    A gold case's ``source.json`` records the document it came from; the
    distiller uses it to flag candidates whose supporting documents are
    already protected by the gold corpus.
    """
    gold_dir = Path(gold_dir) if gold_dir else default_gold_dir()
    doc_ids: set[str] = set()
    for case in list_cases(gold_dir):
        if case.get("status") != "approved":
            continue
        source = gold_dir / str(case.get("case_id", "")) / "source.json"
        try:
            data = json.loads(source.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        doc_id = str(data.get("doc_id") or "").strip()
        if doc_id:
            doc_ids.add(doc_id)
    return doc_ids
