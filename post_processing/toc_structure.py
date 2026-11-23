"""toc_structure.py — TOC metadata standard structure: structure + revision sidecars.

Contract: docs/toc-metadata-schema.md §3–§4 (M4-A). Two sidecar documents sit
beside the tree artifact and give the TOC the two properties the self-learning
loop needs as *data*, not as behaviour:

- ``<doc_id>.structure.json`` (``popo.structure``) — the TOC tree as the
  document's spine: every title node carries its stable ``node_id`` (the same
  deterministic id ``get_json_tree.node_ids.finalize_node_ids`` stamps into
  the tree, uuid5 over the node's final block-id set), its parent link and
  its anchors back to the inference evidence (A1: decisions reference
  evidence, never copy it).
- ``<doc_id>.revisions.json`` (``popo.revisions``) — the append-only lineage
  (A4): one entry per recorded structural decision (the baseline run plus
  every retoc), each with the rule-pack fingerprint, the flattened overrides,
  the node-id-aligned level diff and the structural metrics.

Content-addressed ids mean a level change or a reparent keeps ids stable
(same blocks), so ``id_level_diff`` speaks in node identity, not title
matching; a rename stays the same id and surfaces as a title change.

Pure functions only: no import-time side effects, no pack access (the caller
passes ``rule_pack`` info and reads the pack itself), stdlib only.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

SCHEMA_STRUCTURE = "popo.structure"
SCHEMA_REVISIONS = "popo.revisions"
SCHEMA_VERSION = "1.0"

__all__ = [
    "SCHEMA_REVISIONS",
    "SCHEMA_STRUCTURE",
    "SCHEMA_VERSION",
    "append_revision",
    "build_structure",
    "derive_page_ranges",
    "id_level_diff",
    "init_revisions",
    "node_id_for_page",
    "page_attribution",
    "load_revisions",
    "structure_filename",
    "structure_metrics",
    "revisions_filename",
    "validate_structure",
    "write_json",
]


def structure_filename(doc_id: str) -> str:
    """Sidecar name beside the tree artifact: ``<doc_id>.structure.json``."""
    return f"{doc_id}.structure.json"


def revisions_filename(doc_id: str) -> str:
    """Sidecar name beside the tree artifact: ``<doc_id>.revisions.json``."""
    return f"{doc_id}.revisions.json"


def write_json(path: Path, doc: dict[str, Any]) -> None:
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")


# ── L1: the structure spine ───────────────────────────────────────────


def _title_node(node: dict[str, Any]) -> bool:
    """Same filter as ``toc_eval.score.extract_title_sequence``."""
    if node.get("type") != "text":
        return False
    title = str(node.get("title") or "").strip()
    return bool(title) and title != "Default Title"


def _first_page(node: dict[str, Any]) -> Optional[int]:
    for loc in node.get("location") or []:
        if loc.get("page") is not None:
            return loc["page"]
    return node.get("page")


def build_structure(
    doc_id: str,
    tree: dict[str, Any],
    toc: dict[str, Any] | None,
    head: int,
) -> dict[str, Any]:
    """The ``popo.structure`` document for one tree/toc pair.

    Title nodes are walked in document order; ``parent_id`` is the nearest
    title-node ancestor. When a TOC entry lists the node in its
    ``node_ids`` (assign_nodes_to_entries / clause linking), its pre-clean
    line rides along under ``anchors.toc_entry`` — the decision's evidence,
    per A1.
    """
    entry_by_node: dict[str, dict[str, Any]] = {}
    for entry in (toc or {}).get("entries") or []:
        for nid in entry.get("node_ids") or []:
            entry_by_node.setdefault(str(nid), entry)

    nodes: list[dict[str, Any]] = []

    def _walk(node: dict[str, Any], parent_id: Optional[str]) -> None:
        for child in node.get("children", []):
            current_parent = parent_id
            if _title_node(child) and child.get("node_id"):
                anchors: dict[str, Any] = {
                    "page": _first_page(child),
                    "block_ids": [str(b) for b in child.get("block_ids") or []],
                }
                entry = entry_by_node.get(str(child["node_id"]))
                if entry is not None:
                    toc_entry = {
                        k: entry[k]
                        for k in ("origin", "page_system", "page")
                        if entry.get(k) is not None
                    }
                    if toc_entry:
                        anchors["toc_entry"] = toc_entry
                nodes.append({
                    "node_id": str(child["node_id"]),
                    "title": str(child["title"]).strip(),
                    "level": child.get("level"),
                    "parent_id": current_parent,
                    "anchors": anchors,
                })
                current_parent = str(child["node_id"])
            _walk(child, current_parent)

    _walk(tree if isinstance(tree, dict) else {}, None)
    return {
        "schema": SCHEMA_STRUCTURE,
        "schema_version": SCHEMA_VERSION,
        "doc_id": doc_id,
        "head": head,
        "nodes": nodes,
        "extensions": {},
    }


def validate_structure(doc: dict[str, Any]) -> list[str]:
    """Structural validation of a ``popo.structure`` document; [] == valid."""
    errors: list[str] = []
    if doc.get("schema") != SCHEMA_STRUCTURE:
        errors.append(f"schema must be {SCHEMA_STRUCTURE!r}")
    if doc.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION!r}")
    if not isinstance(doc.get("doc_id"), str):
        errors.append("doc_id must be a string")
    if not isinstance(doc.get("head"), int) or doc["head"] < 0:
        errors.append("head must be a non-negative int")
    seen: set[str] = set()
    if not isinstance(doc.get("nodes"), list):
        errors.append("nodes must be a list")
        return errors
    for i, node in enumerate(doc["nodes"]):
        if not isinstance(node, dict):
            errors.append(f"nodes[{i}] must be an object")
            continue
        nid = node.get("node_id")
        if not isinstance(nid, str) or not nid:
            errors.append(f"nodes[{i}].node_id must be a non-empty string")
        elif nid in seen:
            errors.append(f"nodes[{i}].node_id {nid!r} duplicated")
        else:
            seen.add(nid)
        if not isinstance(node.get("title"), str) or not node["title"]:
            errors.append(f"nodes[{i}].title must be a non-empty string")
        if not isinstance(node.get("level"), int):
            errors.append(f"nodes[{i}].level must be an int")
        parent = node.get("parent_id")
        if parent is not None and parent not in seen:
            # Parent links reference nodes; forward references would let a
            # cycle hide from the walk that produced them.
            errors.append(f"nodes[{i}].parent_id {parent!r} not a preceding node")
    return errors


# ── L2: page → node attribution (derived, never stored) ───────────────


def _structure_page(node: dict[str, Any]) -> Optional[int]:
    page = (node.get("anchors") or {}).get("page")
    return page if isinstance(page, int) else None


def derive_page_ranges(structure: dict[str, Any]) -> list[dict[str, Any]]:
    """Reading-order coverage of every titled node (docs §L2, M4-B).

    A node covers its own title page up to the page before the first node
    that follows it in document order and is NOT its descendant; the last
    span in the document stays open (``end is None``). Ranges can only
    overlap across an ancestor/descendant pair — a sibling ends where the
    next node begins — so sequence order alone resolves the deepest
    covering node in :func:`page_attribution`.
    """
    nodes = structure.get("nodes") or []
    idx: dict[str, int] = {}
    for i, node in enumerate(nodes):
        nid = node.get("node_id")
        if isinstance(nid, str) and nid:
            idx.setdefault(nid, i)
    child_at: list[list[int]] = [[] for _ in nodes]
    for j, node in enumerate(nodes):
        parent = node.get("parent_id")
        if parent is not None and parent in idx:
            child_at[idx[parent]].append(j)
    # Subtree spans: parents precede children (validate_structure pins
    # this), so one reverse pass pushes every span end up the parent chain.
    span_end = [i + 1 for i in range(len(nodes))]
    for i in reversed(range(len(nodes))):
        for c in child_at[i]:
            span_end[i] = max(span_end[i], span_end[c])
    # next_page[i]: the first page at index i or later in the sequence.
    next_page: list[Optional[int]] = [None] * (len(nodes) + 1)
    for i in reversed(range(len(nodes))):
        page = _structure_page(nodes[i])
        next_page[i] = page if page is not None else next_page[i + 1]
    out: list[dict[str, Any]] = []
    for i, node in enumerate(nodes):
        start = _structure_page(node)
        if start is None:
            continue
        nxt = next_page[span_end[i]]
        out.append({
            "node_id": str(node.get("node_id")),
            "title": node.get("title"),
            "level": node.get("level"),
            "start": start,
            "end": None if nxt is None else nxt - 1,
        })
    return out


def page_attribution(structure: dict[str, Any]) -> dict[int, str]:
    """page → owning node_id: the L2 derivation the standard pins.

    A descendant starts after its ancestor in document order and therefore
    overwrites it — the deepest covering node wins by sequence order alone.
    An open end is clamped to the highest page the spine itself observed:
    the spine claims no page it never saw.
    """
    ranges = derive_page_ranges(structure)
    if not ranges:
        return {}
    hi = max(r["start"] for r in ranges)
    attribution: dict[int, str] = {}
    for r in ranges:
        end = r["end"] if r["end"] is not None else hi
        for page in range(r["start"], end + 1):
            attribution[page] = r["node_id"]
    return attribution


def node_id_for_page(structure: dict[str, Any], page: int) -> Optional[str]:
    """The node owning one page. Per-query helper: callers that walk pages
    build :func:`page_attribution` once instead of calling this per page."""
    return page_attribution(structure).get(page)


# ── L4: the revision lineage ──────────────────────────────────────────


def init_revisions(doc_id: str) -> dict[str, Any]:
    return {
        "schema": SCHEMA_REVISIONS,
        "schema_version": SCHEMA_VERSION,
        "doc_id": doc_id,
        "revisions": [],
        "extensions": {},
    }


def load_revisions(path: Path, doc_id: str) -> dict[str, Any]:
    """Read a revisions ledger; a missing file initializes one.

    A present-but-invalid file raises rather than silently restarting the
    numbering — a lineage ledger that quietly forgets its history is worse
    than a loud failure (A4).
    """
    if not path.exists():
        return init_revisions(doc_id)
    doc = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(doc, dict)
        or doc.get("schema") != SCHEMA_REVISIONS
        or doc.get("doc_id") != doc_id
        or not isinstance(doc.get("revisions"), list)
    ):
        raise ValueError(f"invalid revisions ledger at {path} (doc_id mismatch or corrupt)")
    return doc


def append_revision(
    revisions: dict[str, Any],
    *,
    source: str,
    rule_pack: dict[str, Any],
    overrides: dict[str, Any],
    level_diff: list[dict[str, Any]],
    metrics: dict[str, Any],
    at: str | None = None,
) -> dict[str, Any]:
    """Append one revision in place and return it (A4: append-only).

    *source* is ``baseline`` (the original processing run) | ``user`` |
    ``agent`` (a retoc replay, attributed by the caller). *overrides* is the
    flattened rule_id→value form used by the distillation ledger, so a
    revision and a ledger row describe the same decision in the same shape.
    """
    rev = {
        "rev": len(revisions["revisions"]) + 1,
        "at": at or datetime.now(timezone.utc).isoformat(),
        "source": source,
        "rule_pack": rule_pack,
        "overrides": overrides,
        "level_diff": level_diff,
        "metrics": metrics,
    }
    revisions["revisions"].append(rev)
    return rev


# ── Node-id alignment and structural metrics ──────────────────────────


def _identity(item: dict[str, Any]) -> Optional[tuple[str, str]]:
    """Alignment identity: the node_id, falling back to the exact title."""
    nid = item.get("node_id")
    if nid:
        return ("id", str(nid))
    title = str(item.get("title") or "").strip()
    return ("title", title) if title else None


def id_level_diff(
    old_seq: list[dict[str, Any]],
    new_seq: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Level changes between two title sequences aligned by node id (A2).

    ``extract_title_sequence`` carries each node's ``node_id``; aligning by
    it means a level change or reparent never re-identifies the node, and
    the diff — unlike the title-based response diff — is safe to persist
    into a revision.
    """
    old_by: dict[tuple[str, str], dict[str, Any]] = {}
    for item in old_seq:
        key = _identity(item)
        if key is not None:
            old_by.setdefault(key, item)

    diff: list[dict[str, Any]] = []
    for item in new_seq:
        key = _identity(item)
        if key is None:
            continue
        old = old_by.pop(key, None)
        if old is None:
            diff.append({
                "node_id": item.get("node_id"),
                "title": item.get("title"),
                "old": None,
                "new": item.get("level"),
                "reason": "new node under this pack",
            })
        elif old.get("level") != item.get("level"):
            diff.append({
                "node_id": item.get("node_id"),
                "title": item.get("title"),
                "old": old.get("level"),
                "new": item.get("level"),
                "reason": "level changed",
            })
    for item in old_by.values():
        diff.append({
            "node_id": item.get("node_id"),
            "title": item.get("title"),
            "old": item.get("level"),
            "new": None,
            "reason": "no longer in the tree under this pack",
        })
    return diff


def structure_metrics(seq: list[dict[str, Any]]) -> dict[str, Any]:
    """Structural metrics of a title sequence (docs §3 L4).

    ``level_jump_violations`` mirrors the scorer's adjacency semantics so a
    revision metric and a gold report count the same thing; ``l1_share`` and
    ``max_depth`` are the flattening / runaway-depth sentinels the quality
    standard proposed. ``noise_rate`` needs the gold expected set and lives
    with the scorer, not here.
    """
    jump = 0
    for k in range(1, len(seq)):
        prev, cur = seq[k - 1].get("level"), seq[k].get("level")
        if isinstance(prev, int) and isinstance(cur, int) and cur > prev + 1:
            jump += 1
    levels = [s["level"] for s in seq if isinstance(s.get("level"), int)]
    return {
        "level_jump_violations": jump,
        "l1_share": round(sum(1 for x in levels if x == 1) / len(levels), 4) if levels else 0.0,
        "max_depth": max(levels, default=0),
    }
