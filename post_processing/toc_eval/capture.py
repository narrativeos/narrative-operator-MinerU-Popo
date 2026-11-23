"""Gold-case capture: snapshot a tree-stage replay as a candidate case.

Contract: docs/toc-self-learning-loop.md §2.2 flywheel:

1. ``capture_case`` stores ONE replay of ``build_tree_from_raw`` under the
   DEFAULT pack as a ``candidate`` case (input.json = the inference product
   verbatim; expected.json = current output sequence, pending human
   confirmation; source.json = provenance).
2. A human reviews ``expected.json`` and approves the case
   (:func:`approve_case` or editing the manifest) — only approved cases
   gate rule changes.
3. A TraceView agent-adopted TOC patch becomes a case the same way: the
   client re-posts the task's ``inferred_path`` product with
   ``origin="promoted-agent-patch"`` and the *patched* tree as expected.

``capture_case`` accepts ``expected_entries`` for that third path, so the
captured expected sequence does not have to be the pipeline output.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .score import (
    DEFAULT_MANIFEST,
    default_gold_dir,
    extract_title_sequence,
    load_manifest,
    save_manifest,
)
from toc_rules import use_pack
from get_json_tree import build_tree_from_raw


def capture_case(
    input_path: Path,
    case_id: str,
    gold_dir: Path | None = None,
    origin: str = "capture",
    doc_id: str = "",
    status: str = "candidate",
    expected_entries: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Create ``gold/<case_id>/`` from an inference-output JSON file.

    ``input.json`` is the raw file content (verbatim, before any in-memory
    mutation by the build); ``expected.json`` is either *expected_entries*
    (agent-adopted patch) or the default-pack replay's title sequence.
    """
    gold_dir = Path(gold_dir) if gold_dir else default_gold_dir()
    input_path = Path(input_path)
    if not case_id:
        raise ValueError("case_id is required")

    raw_text = input_path.read_text(encoding="utf-8")
    raw = json.loads(raw_text)

    if expected_entries is None:
        build_input = json.loads(raw_text)
        if isinstance(build_input, list):
            build_input = {"blocks": build_input, "toc": {}}
        with use_pack(None):
            output = build_tree_from_raw(build_input)
        expected_entries = extract_title_sequence(output["tree"])

    case_dir = gold_dir / case_id
    if case_dir.exists():
        raise ValueError(f"gold case already exists: {case_dir}")
    case_dir.mkdir(parents=True)

    (case_dir / "input.json").write_text(raw_text, encoding="utf-8")
    (case_dir / "expected.json").write_text(
        json.dumps({"entries": expected_entries}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (case_dir / "source.json").write_text(
        json.dumps(
            {"origin": origin, "doc_id": doc_id, "captured_by": "toc_eval.capture"},
            ensure_ascii=False, indent=2,
        ) + "\n",
        encoding="utf-8",
    )

    manifest = load_manifest(gold_dir)
    manifest["cases"] = [c for c in manifest.get("cases", []) if c.get("case_id") != case_id]
    manifest["cases"].append({"case_id": case_id, "status": status, "origin": origin})
    save_manifest(gold_dir, manifest)
    return {"case_id": case_id, "case_dir": str(case_dir), "status": status,
            "expected_titles": len(expected_entries)}


def approve_case(case_id: str, gold_dir: Path | None = None) -> dict[str, Any]:
    """Flip a captured case to ``approved`` (human confirmation step)."""
    gold_dir = Path(gold_dir) if gold_dir else default_gold_dir()
    manifest = load_manifest(gold_dir)
    for case in manifest.get("cases", []):
        if case.get("case_id") == case_id:
            case["status"] = "approved"
            save_manifest(gold_dir, manifest)
            return {"case_id": case_id, "status": "approved"}
    raise KeyError(f"unknown gold case: {case_id}")


def list_cases(gold_dir: Path | None = None) -> list[dict[str, Any]]:
    gold_dir = Path(gold_dir) if gold_dir else default_gold_dir()
    manifest = load_manifest(gold_dir)
    cases = manifest.get("cases", [])
    if not cases and not (gold_dir / "manifest.json").exists():
        return []
    return cases
