"""Single-document TOC replay service (retoc).

Contract: docs/toc-self-learning-loop.md §2.4 and docs/toc-metadata-schema.md
(M4-A: every replay also appends the document's revision lineage sidecar).

The tree stage is a pure rule replayer: it consumes the elements JSON the
inference stage persisted under the task's work dir and rebuilds tree/toc
from it deterministically, so a rule change needs only this replay — no
VLM, no OCR, no full re-process. The replay runs inside a
``toc_rules.use_pack`` context (exactly like toc_eval does for the gold
gate), which is what makes a per-run override reach every signal and
threshold.

Errors are :class:`RetocError` carrying the HTTP status api.main maps:
unknown task 404; not-completed / expired inference product 409; invalid
override 400.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from api.services.queue import (
    get_task_result,
    get_task_status,
    record_retoc_override,
    save_task_result,
)


class RetocError(Exception):
    """retoc failure with the HTTP status its endpoint should map to."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


# ── Helpers ───────────────────────────────────────────────────────────


def _add_post_processing_path() -> None:
    """Make the tree stage importable (same lazy pattern as tree_builder)."""
    repo_root = Path(__file__).resolve().parents[2]
    post_processing_dir = repo_root / "post_processing"
    if str(post_processing_dir) not in sys.path:
        sys.path.insert(0, str(post_processing_dir))


def _load_raw(path: Path) -> Any:
    """Read the inference product, tolerating a stale trailing byte tail."""
    from api.services.infer import _load_json_tolerant

    return _load_json_tolerant(path)


def _norm(title: Any) -> str:
    from get_json_tree import _normalize_title

    return _normalize_title(str(title or ""))


def _title_sequence(tree: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Text-title nodes of a stored tree in document order."""
    from toc_eval.score import extract_title_sequence

    if not tree:
        return []
    return extract_title_sequence(tree if isinstance(tree, dict) else {"children": []})


def _level_diff(
    old_seq: List[Dict[str, Any]],
    new_seq: List[Dict[str, Any]],
    decisions: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Title-level changes between the stored tree and the replayed tree.

    Shape per docs/toc-self-learning-loop.md §2.4:
    ``{block_index, title, old, new, reason}``; the decision's own reason
    rides along whenever the replay recorded one for the title, so every
    change is attributable to a rule/signal.
    """
    old_levels: Dict[str, Optional[int]] = {}
    for item in old_seq:
        old_levels.setdefault(_norm(item["title"]), item.get("level"))
    new_norms = {_norm(item["title"]) for item in new_seq}
    by_title = {_norm(d.get("title", "")): d for d in decisions}

    diff: List[Dict[str, Any]] = []
    for item in new_seq:
        norm = _norm(item["title"])
        old = old_levels.get(norm)
        if old is None or old != item.get("level"):
            decision = by_title.get(norm)
            diff.append({
                "block_index": decision.get("block_index") if decision else None,
                "title": item["title"],
                "old": old,
                "new": item.get("level"),
                "reason": decision.get("reason") if decision
                else ("new title under this pack" if old is None else "level changed"),
            })
    for item in old_seq:
        if _norm(item["title"]) not in new_norms:
            diff.append({
                "block_index": None,
                "title": item["title"],
                "old": item.get("level"),
                "new": None,
                "reason": "no longer in the tree under this pack",
            })
    return diff


def _replay_artifacts(result: Dict[str, Any], output: Dict[str, Any], doc_id: str) -> None:
    """Refresh the on-disk tree JSON + Markdown in place, where they exist.

    retoc never creates artifacts the original run never wrote; the DB
    result stays the authoritative copy. The EPUB is not re-rendered in
    M1 — callers see the flag in the returned ``artifacts`` dict and the
    ``retoc_note`` on the result.
    """
    info = {"tree_json": False, "markdown": False}
    md_path_str = str(result.get("markdown_path") or "")
    if not md_path_str:
        return info
    md_path = Path(md_path_str)
    tree_dir = md_path.parent
    if not md_path.name or not tree_dir.is_dir():
        return info
    if doc_id:
        tree_json = tree_dir / f"{doc_id}.json"
        if tree_json.exists():
            tree_json.write_text(json.dumps(output, ensure_ascii=False, indent=4), encoding="utf-8")
            info["tree_json"] = True
    if md_path.exists():
        from api.services.markdown_builder import MARKDOWN_FILENAME, write_markdown_file

        write_markdown_file(output["tree"], tree_dir / MARKDOWN_FILENAME)
        info["markdown"] = True
    return info


def _artifact_dir(result: Dict[str, Any]) -> Optional[Path]:
    """The artifact directory beside which tree outputs live, when it exists."""
    md_path_str = str(result.get("markdown_path") or "")
    if not md_path_str:
        return None
    md_path = Path(md_path_str)
    if not md_path.name or not md_path.parent.is_dir():
        return None
    return md_path.parent


def _chunk_records_dir(inferred: str, doc_id: str) -> "Path | None":
    """Locate a task's per-chunk raw records beside its inference product.

    ``inference.main()`` writes records under ``<inferred dir>/raw/`` with
    the stem it gave the JSON itself, so the product's own stem is the
    primary candidate; the task's doc_id stem is the fallback for products
    resolved only by ``resolve_inference_output``'s alt naming. A vanished
    dir (work-dir TTL) just means there is nothing to annotate.
    """
    if not inferred:
        return None
    for stem in (str(Path(inferred).stem), str(doc_id or "")):
        if stem:
            cand = Path(inferred).parent / "raw" / stem
            if cand.is_dir():
                return cand
    return None


def _record_sidecars(
    result: Dict[str, Any],
    output: Dict[str, Any],
    info: Dict[str, Any],
    flat_overrides: Dict[str, Any],
    doc_id: str,
    source: str,
    old_seq: List[Dict[str, Any]],
    new_seq: List[Dict[str, Any]],
    inferred: str = "",
) -> Dict[str, Any]:
    """Append this replay to the document's revision lineage (M4-A sidecars).

    docs/toc-metadata-schema.md: the structure file is rebuilt from the
    replayed tree, and one revision is appended for the replay regardless of
    whether it changed anything (A4 append-only; the ledger is truthful).
    Both files live beside the tree artifacts; when the artifact directory
    is gone (work-dir TTL) the revision still rides in the response so the
    caller can archive it, with the flags saying nothing was persisted.
    A sidecar failure never fails the replay — the DB result stays the
    authoritative copy, exactly as for the tree/markdown artifacts.
    """
    from toc_structure import (
        append_revision,
        build_structure,
        id_level_diff,
        init_revisions,
        load_revisions,
        revisions_filename,
        structure_filename,
        structure_metrics,
        write_json,
    )
    from toc_standard import numbering_report

    tree_dir = _artifact_dir(result)
    rev_doc = (
        load_revisions(tree_dir / revisions_filename(doc_id), doc_id)
        if tree_dir is not None
        else init_revisions(doc_id)
    )
    rev = append_revision(
        rev_doc,
        source=source,
        rule_pack=info,
        overrides=flat_overrides,
        level_diff=id_level_diff(old_seq, new_seq),
        # The standard's numbering report rides into the lineage with the
        # structural metrics (toc-standard §6, M4-B): a rev's shape
        # observations live next to its level diff, not in a second place.
        metrics={**structure_metrics(new_seq), "numbering": numbering_report(new_seq)},
    )
    flags: Dict[str, Any] = {"structure": False, "revisions": False, "chunks_annotated": 0}
    if tree_dir is not None:
        structure = build_structure(doc_id, output["tree"], output.get("toc"), head=rev["rev"])
        write_json(tree_dir / structure_filename(doc_id), structure)
        write_json(tree_dir / revisions_filename(doc_id), rev_doc)
        flags = {"structure": True, "revisions": True, "chunks_annotated": 0}
        # L3 hookup: the chunk records of THIS task gain the node_ids they
        # cover. The replay axis (task+prompt hash) is untouched; only the
        # structural address is added. A failure here must not fail the
        # replay or the lineage, so it degrades to a zero flag.
        records_dir = _chunk_records_dir(inferred, doc_id)
        if records_dir is not None:
            try:
                from chunk_record import annotate_chunk_records

                flags["chunks_annotated"] = annotate_chunk_records(str(records_dir), structure)
            except Exception as exc:  # noqa: BLE001 - annotation is a convenience, not a gate
                print(f"  [retoc] chunk node annotation skipped: {exc}")
    return {**flags, "revision": rev}


# ── The one entry point ───────────────────────────────────────────────


def retoc_task(
    task_id: str,
    overrides: Optional[Dict[str, Any]] = None,
    rule_pack: Optional[str] = None,
    source: str = "user",
) -> Dict[str, Any]:
    """Replay the tree stage for one completed task and update its result.

    *overrides* is the candidate pack override tree (validated against
    ``toc_rules.RULE_SCHEMA`` before anything runs). *rule_pack* is the
    named-pack slot of the contract; only the default pack exists so far,
    so anything else fails with 400 instead of silently ignoring it.
    *source* attributes the appended revision (``user`` | ``agent``).

    Returns ``{task_id, doc_id, tree, toc, level_diff, rule_pack,
    artifacts}`` per the contract — since M4-A the artifacts dict also
    carries the sidecar flags and the appended ``revision``; raising
    :class:`RetocError`.
    """
    if rule_pack not in (None, "", "default"):
        raise RetocError(
            400,
            f"unknown rule pack {rule_pack!r} (only 'default' exists; named packs are not implemented)",
        )

    task = get_task_status(task_id)
    if task is None:
        raise RetocError(404, f"unknown task: {task_id}")
    if task.get("status") != "completed":
        raise RetocError(409, f"task {task_id} is not completed (status={task.get('status')!r})")

    stored = get_task_result(task_id)
    if not stored:
        raise RetocError(409, f"task {task_id} has no stored result to replay")

    _add_post_processing_path()
    from get_json_tree import build_tree_from_raw
    from toc_rules import active_pack, flatten_overrides, pack_info, use_pack, validate_overrides

    errors = validate_overrides(overrides or {})
    if errors:
        raise RetocError(400, "invalid TOC rule overrides: " + "; ".join(errors))

    inferred = str(task.get("inferred_path") or "").strip()
    if not inferred:
        raise RetocError(
            409,
            "task has no stored inference product "
            "(processed before retoc existed; re-process the document to enable retoc)",
        )
    input_path = Path(inferred)
    if not input_path.exists():
        raise RetocError(
            409,
            f"inference product no longer readable ({input_path.name}): the work dir's TTL has passed",
        )

    raw_data = _load_raw(input_path)
    with use_pack(overrides):
        output = build_tree_from_raw(raw_data)
        info = pack_info(active_pack())

    new_seq = _title_sequence(output.get("tree"))
    old_seq = _title_sequence(stored.get("tree"))
    diff = _level_diff(old_seq, new_seq, output.get("vlm_decisions") or [])

    result: Dict[str, Any] = dict(stored)
    result["tree"] = output["tree"]
    result["toc"] = output.get("toc") or stored.get("toc") or {"ranges": [], "entries": [], "page_types": {}}
    result["supplements"] = output.get("supplements", stored.get("supplements", []))
    metadata = raw_data.get("metadata") if isinstance(raw_data, dict) else None
    result["metadata"] = metadata or stored.get("metadata") or {}
    result["rule_pack"] = info
    result["retoc_at"] = datetime.now(timezone.utc).isoformat()
    if diff:
        result["retoc_note"] = (
            f"{len(diff)} level change(s); the EPUB artifact was not re-rendered"
            if result.get("epub_path")
            else f"{len(diff)} level change(s)"
        )
    doc_id = str(task.get("doc_id") or result.get("doc_id") or "")
    artifacts = _replay_artifacts(result, output, doc_id)
    flat_overrides = flatten_overrides(overrides)
    try:
        artifacts.update(_record_sidecars(
            result, output, info, flat_overrides, doc_id, source, old_seq, new_seq, inferred
        ))
    except Exception as exc:  # noqa: BLE001 - a lineage failure must not fail the replay
        print(f"  [retoc] toc structure sidecar skipped: {exc}")
    save_task_result(task_id, result)

    # Distillation ledger (§2.7): a replay that actually adopted rule
    # overrides is recorded (flattened, with the pack fingerprint and the
    # level-change count) as read-only input for the corpus distiller.
    if flat_overrides:
        record_retoc_override(task_id, doc_id, flat_overrides, info["fingerprint"], len(diff))

    return {
        "task_id": task_id,
        "doc_id": doc_id,
        "tree": output["tree"],
        "toc": result["toc"],
        "level_diff": diff,
        "rule_pack": info,
        "artifacts": artifacts,
    }


def read_lineage(task_id: str, kind: str) -> Dict[str, Any]:
    """Read one stored TOC lineage sidecar of a completed task (M4-C).

    Same resolution chain as a replay: task -> stored result -> artifact dir.
    Strictly read-only: a missing sidecar answers 409 rather than
    initializing one — a GET must never mutate the ledger, and tasks
    processed before M4-A genuinely have no lineage to show.
    """
    if kind not in ("structure", "revisions"):
        raise RetocError(400, f"unknown sidecar kind {kind!r}")
    task = get_task_status(task_id)
    if task is None:
        raise RetocError(404, f"unknown task: {task_id}")
    stored = get_task_result(task_id)
    if not stored:
        raise RetocError(409, f"task {task_id} has no stored result")
    doc_id = str(task.get("doc_id") or stored.get("doc_id") or "")
    if not doc_id:
        raise RetocError(409, f"task {task_id} has no doc_id to name a sidecar")
    tree_dir = _artifact_dir(dict(stored))
    if tree_dir is None:
        raise RetocError(409, "artifact directory is gone (work-dir TTL); re-process the document")

    _add_post_processing_path()
    if kind == "revisions":
        from toc_structure import load_revisions, revisions_filename

        path = tree_dir / revisions_filename(doc_id)
        if not path.exists():
            raise RetocError(
                409,
                "no revision lineage yet (processed before M4-A; run a retoc once to open the ledger)",
            )
        try:
            return load_revisions(path, doc_id)
        except (ValueError, json.JSONDecodeError) as exc:
            raise RetocError(500, f"invalid revisions ledger: {exc}") from exc

    from toc_structure import structure_filename, validate_structure

    path = tree_dir / structure_filename(doc_id)
    if not path.exists():
        raise RetocError(
            409,
            "no structure sidecar yet (processed before M4-A; run a retoc once to open the ledger)",
        )
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RetocError(500, f"invalid structure sidecar: {exc}") from exc
    errors = validate_structure(doc) if isinstance(doc, dict) else ["not a JSON object"]
    if errors:
        raise RetocError(500, f"invalid structure sidecar: {errors[0]}")
    return doc
