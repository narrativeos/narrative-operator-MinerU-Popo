#!/usr/bin/env python3
"""Render a markdown.md for an existing popo_result.json artifact.

The pipeline writes ``markdown.md`` next to the tree JSON while it builds the
tree (``api/services/tree_builder.py``).  Artifacts produced before that - or
one that was hand-edited by the backfill scripts (``split_clauses.py``,
``backfill_back_matter_toc.py``) - have no Markdown, or a stale one.  This
script re-renders it from the tree that is already in the file, so the
document's structure is exactly the one the restructuring produced: a node's
``level`` decides the heading, not whatever heading level the OCR's own
Markdown happened to use.

The rendering is the one the API serves for ``output_format=markdown``
(``api/services/markdown_builder.py``), so file and endpoint never disagree.

Usage:
    python3 scripts/export_markdown.py <project_dir> [--output PATH]
    python3 scripts/export_markdown.py <path/to/popo_result.json> [--stdout]
    python3 scripts/export_markdown.py <path/to/tree.json> [--dry-run]

where <project_dir> is a TraceView project directory containing
``popo/popo_result.json``.  Without ``--output`` the file is written next to
the result JSON.  The operation is idempotent: it always rewrites the file
from the tree, never appends.
"""

import argparse
import json
import os
import sys

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from api.services.markdown_builder import (  # noqa: E402
    MARKDOWN_FILENAME,
    extract_tree,
    tree_to_markdown,
    write_markdown_file,
)


def _resolve_result_path(arg: str) -> str:
    """Accept a project dir (containing popo/popo_result.json), a directory
    holding the result JSON, or a direct path to a result/tree JSON file."""
    if not os.path.isdir(arg):
        return arg
    for candidate in (
        os.path.join(arg, "popo", "popo_result.json"),
        os.path.join(arg, "popo_result.json"),
    ):
        if os.path.exists(candidate):
            return candidate
    return os.path.join(arg, "popo", "popo_result.json")


def _count_nodes(node: dict) -> int:
    total = 1
    for child in node.get("children", []) or []:
        total += _count_nodes(child)
    return total


def _count_headings(node: dict, level_range=range(1, 7)) -> int:
    count = 0
    if node.get("type") == "text":
        try:
            level = int(node.get("level", -1))
        except (TypeError, ValueError):
            level = -1
        title = (node.get("title") or "").strip()
        if level in level_range and title and title != "Default Title":
            count += 1
    for child in node.get("children", []) or []:
        count += _count_headings(child, level_range)
    return count


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Render markdown.md from the tree in an existing popo_result.json."
    )
    parser.add_argument("target", help="Project dir, or path to popo_result.json / tree JSON")
    parser.add_argument("--output", default=None,
                        help=f"Write to this path instead of <result dir>/{MARKDOWN_FILENAME}")
    parser.add_argument("--stdout", action="store_true",
                        help="Print the Markdown instead of writing a file")
    parser.add_argument("--dry-run", action="store_true",
                        help="Report what would be written without writing it")
    args = parser.parse_args()

    result_path = _resolve_result_path(args.target)
    if not os.path.exists(result_path):
        raise FileNotFoundError(f"result JSON not found: {result_path}")

    with open(result_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    tree = extract_tree(data)
    if not isinstance(tree, dict):
        raise ValueError(f"No document tree found in {result_path}")

    markdown = tree_to_markdown(tree)
    if args.stdout:
        sys.stdout.write(markdown)
        return

    out_path = args.output or os.path.join(os.path.dirname(result_path), MARKDOWN_FILENAME)
    print(f"Source : {result_path}")
    print(f"Nodes  : {_count_nodes(tree)}")
    print(f"Headings: {_count_headings(tree)}")
    print(f"Bytes  : {len(markdown.encode('utf-8'))}")
    if args.dry_run:
        print(f"Would write: {out_path}")
        return

    write_markdown_file(tree, out_path)
    print(f"Wrote: {out_path}")


if __name__ == "__main__":
    main()
