#!/usr/bin/env python3
"""Offline split of clause-level text (X.0.Y) into child nodes for existing
popo_result.json artifacts.

Documents produced before :func:`get_json_tree.split_clauses_into_nodes` was
added to the pipeline keep all of a chapter's numbered paragraphs (e.g.
3.0.1..3.0.14) inside the chapter node's ``content``.  This script applies the
same splitting logic to an already-persisted result so the clauses become their
own child nodes, without re-running inference.

The split relies on the TOC clause entries (``source == "clause"``) that are
already linked to their owning tree node via ``node_ids``.  After splitting,
``extract_ordered_lists`` is re-run so the new clause nodes carry their own
``ordered_lists``.

The operation is idempotent: running it twice does not double-split.

Usage:
    python3 scripts/split_clauses.py <project_dir> [--dry-run] [--output PATH]
    python3 scripts/split_clauses.py <path/to/popo_result.json> [--dry-run]

where <project_dir> is a TraceView project directory containing
``popo/popo_result.json``.
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "post_processing"))

from get_json_tree import split_clauses_into_nodes  # noqa: E402
from extract_ordered_lists import extract_ordered_lists  # noqa: E402


def _resolve_result_path(arg: str) -> str:
    """Accept either a project dir (containing popo/popo_result.json) or a
    direct path to a popo_result.json file."""
    if os.path.isdir(arg):
        return os.path.join(arg, "popo", "popo_result.json")
    return arg


def _count_nodes(node: dict) -> int:
    total = 1
    for child in node.get("children", []) or []:
        total += _count_nodes(child)
    return total


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Split clause-level text into child nodes in an existing popo_result.json."
    )
    parser.add_argument("target", help="Project dir or path to popo_result.json")
    parser.add_argument("--dry-run", action="store_true",
                        help="Report what would change without writing the file")
    parser.add_argument("--output", default=None,
                        help="Write to this path instead of overwriting in place")
    args = parser.parse_args()

    result_path = _resolve_result_path(args.target)
    if not os.path.exists(result_path):
        raise FileNotFoundError(f"popo_result.json not found: {result_path}")

    with open(result_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    result = data.get("result", data)
    tree = result.get("tree")
    toc = result.get("toc")
    if not isinstance(tree, dict):
        raise ValueError(f"No tree found in {result_path}")

    before = _count_nodes(tree)

    # Apply the split, then refresh ordered_lists on the new clause nodes.
    split_clauses_into_nodes(tree, toc or {})
    extract_ordered_lists(tree)

    after = _count_nodes(tree)
    print(f"Nodes before: {before}")
    print(f"Nodes after : {after}")
    print(f"Clause nodes created: {after - before}")

    if args.dry_run:
        print("Dry run: no file written.")
        return

    out_path = args.output or result_path
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"Wrote: {out_path}")


if __name__ == "__main__":
    main()
