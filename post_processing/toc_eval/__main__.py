"""CLI: python -m toc_eval {capture|approve|list|score} [options]

Examples (run with ``post_processing`` importable, e.g. from repo root::

    python -m toc_eval capture --input outputs/inferred/DOC.json --case-id doc-2026-11
    python -m toc_eval approve --case-id doc-2026-11
    python -m toc_eval archive --case-id doc-2026-11
    python -m toc_eval score --overrides '{"alignment":{"linked_score_min":0.9}}' --report report.json

``score`` prints the gate report JSON to stdout and (with --report) also
writes it to disk; exit code 1 means the gate FAILED, so CI and agents can
branch without parsing JSON.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Allow `python post_processing/toc_eval/__main__.py` as well as -m.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from toc_eval.capture import archive_case, approve_case, capture_case, list_cases
from toc_eval.score import default_gold_dir, evaluate_gold


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="toc_eval")
    parser.add_argument("--gold-dir", type=Path, default=None)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_cap = sub.add_parser("capture", help="snapshot an inference product as a candidate gold case")
    p_cap.add_argument("--input", required=True, type=Path)
    p_cap.add_argument("--case-id", required=True)
    p_cap.add_argument("--origin", default="capture")
    p_cap.add_argument("--doc-id", default="")

    p_appr = sub.add_parser("approve", help="mark a captured case approved (human step)")
    p_appr.add_argument("--case-id", required=True)

    p_arch = sub.add_parser("archive", help="retire a case: excluded from gate/scoring, directory kept")
    p_arch.add_argument("--case-id", required=True)

    sub.add_parser("list", help="list gold cases")

    p_score = sub.add_parser("score", help="score the gold set under a candidate rule pack")
    p_score.add_argument("--overrides", default=None, help="JSON object of rule-pack overrides")
    p_score.add_argument("--baseline", default=None, help="JSON object for the baseline pack")
    p_score.add_argument("--report", type=Path, default=None)

    args = parser.parse_args(argv)
    gold_dir = args.gold_dir or default_gold_dir()

    if args.cmd == "capture":
        result = capture_case(args.input, args.case_id, gold_dir, args.origin, args.doc_id)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "approve":
        result = approve_case(args.case_id, gold_dir)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "archive":
        result = archive_case(args.case_id, gold_dir)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "list":
        print(json.dumps(list_cases(gold_dir), ensure_ascii=False, indent=2))
        return 0

    overrides = json.loads(args.overrides) if args.overrides else None
    baseline = json.loads(args.baseline) if args.baseline else None
    report = evaluate_gold(gold_dir, overrides, baseline)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(text, encoding="utf-8")
    print(text)
    return 0 if report["gate"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
