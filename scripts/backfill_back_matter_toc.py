#!/usr/bin/env python3
"""Offline backfill of the back-matter section TOC (e.g. 条文说明) for existing
popo_result.json artifacts.

.. deprecated::
    Re-extracts the back-matter TOC from legacy MinerU ``content_list.json``.
    MinerU 4.x outputs have no content_list.json (middle_json.json only), so
    this script does NOT apply to 4.x artifacts.  Kept for backfilling
    pre-4.x artifacts only.

Documents produced before the back-matter TOC extraction was added to the
pipeline dropped the sub-TOC that a back-matter section (条文说明/附录) carries
(e.g. GB50150's PDF pages 106-107, listing chapters 1-26 + appendices B/D/F).
This script re-extracts that TOC from the MinerU content_list.json and stores it
in ``toc["back_matter_toc"]`` — mirroring what the pipeline now does — without
re-running inference.

The sub-TOC pages are identified from ``toc["ranges"]`` (the ``brief_toc`` range
that appears well after the main TOC).  Entry page numbers are normalized to PDF
pages using the offset already recorded in ``toc["metadata"]["page_offset_k"]``
(the back-matter section shares the document's content pagination).

The operation is idempotent: re-running it overwrites ``toc["back_matter_toc"]``
with the same entries.

Usage:
    python3 scripts/backfill_back_matter_toc.py <project_dir> [--dry-run] [--output PATH]
    python3 scripts/backfill_back_matter_toc.py <path/to/popo_result.json> [--dry-run]

where <project_dir> is a TraceView project directory containing
``popo/popo_result.json`` (and the MinerU ``*_content_list.json``).
"""

import argparse
import glob
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "post_processing"))

from page_type_detect import extract_toc_entries_from_blocks, PAGE_TYPE_TOC  # noqa: E402
from get_json_tree import apply_back_matter_toc, rebalance_tree  # noqa: E402


def _resolve_result_path(arg: str) -> str:
    """Accept either a project dir (containing popo/popo_result.json) or a
    direct path to a popo_result.json file."""
    if os.path.isdir(arg):
        return os.path.join(arg, "popo", "popo_result.json")
    return arg


def _find_content_list(project_dir: str) -> str | None:
    """Locate the MinerU ``*_content_list.json`` under the project dir."""
    candidates = glob.glob(
        os.path.join(project_dir, "**", "*_content_list.json"), recursive=True
    )
    if not candidates:
        return None
    # Prefer hybrid_auto, then shortest path (closest to the project root).
    candidates.sort(key=lambda p: (0 if "hybrid_auto" in p else 1, len(p)))
    return candidates[0]


def _content_list_to_blocks(cl_data: list[dict]) -> list[dict]:
    """Convert content_list.json entries to block dicts (page is 1-based)."""
    blocks = []
    for i, item in enumerate(cl_data):
        if not isinstance(item, dict):
            continue
        blocks.append({
            "id": i,
            "type": item.get("type", "text"),
            "content": item.get("text", ""),
            "page": item.get("page_idx", 0) + 1,
            "bbox": item.get("bbox", [0, 0, 0, 0]),
            "page_type": item.get("page_type", "body"),
        })
    return blocks


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Backfill the back-matter section TOC into an existing popo_result.json."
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

    # The content_list lives under the project dir (a sibling of popo/).
    project_dir = (
        os.path.dirname(os.path.dirname(result_path))
        if os.path.basename(os.path.dirname(result_path)) == "popo"
        else os.path.dirname(result_path)
    )
    cl_path = _find_content_list(project_dir)
    if not cl_path:
        raise FileNotFoundError(f"No *_content_list.json found under {project_dir}")

    with open(result_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    result = data.get("result", data)
    toc = result.get("toc")
    if not isinstance(toc, dict):
        raise ValueError(f"No toc found in {result_path}")

    # Identify the sub-TOC pages (brief_toc ranges after the main TOC).
    ranges = toc.get("ranges", [])
    sub_ranges = [r for r in ranges[1:] if r.get("type") == "brief_toc"]
    if not sub_ranges:
        print("No back-matter (brief_toc) range found; nothing to do.")
        return
    sub_pages = {
        pg for r in sub_ranges for pg in range(r["start"], r["end"] + 1)
    }

    # Extract the sub-TOC entries from the content_list blocks.
    with open(cl_path, "r", encoding="utf-8") as f:
        cl_data = json.load(f)
    blocks = _content_list_to_blocks(cl_data)
    sub_blocks = [
        b for b in blocks
        if b["page"] in sub_pages and b["page_type"] == PAGE_TYPE_TOC
    ]
    if not sub_blocks:
        print(f"No toc blocks on sub-TOC pages {sorted(sub_pages)}; nothing to do.")
        return
    entries = extract_toc_entries_from_blocks(sub_blocks)

    # Normalize pages to PDF pages using the recorded offset.
    offset = toc.get("metadata", {}).get("page_offset_k", 0) or 0
    is_double = toc.get("metadata", {}).get("is_double_page", False)
    for e in entries:
        cp = e.get("content_page", e.get("page", 0)) or 0
        e["content_page"] = cp
        if cp > 0:
            e["page"] = max(1, (cp - offset) // 2) if is_double else max(1, cp + offset)
        else:
            e["page"] = 0

    lang_counts: dict[str, int] = {}
    for e in entries:
        lang = e.get("language", "unknown")
        lang_counts[lang] = lang_counts.get(lang, 0) + 1
    language = max(lang_counts, key=lang_counts.get) if lang_counts else "zh"

    toc["back_matter_toc"] = {"language": language, "entries": entries}

    # Drive the back-matter section's tree from this TOC (link entries to the
    # sub-chapter nodes + correct their levels), mirroring the pipeline.
    tree = result.get("tree")
    if isinstance(tree, dict):
        tree, toc = apply_back_matter_toc(tree, toc)
        tree = rebalance_tree(tree)
        result["tree"] = tree
        linked = sum(1 for e in entries if e.get("node_ids"))
        print(f"Tree driven   : {linked}/{len(entries)} back-matter entries linked")

    print(f"Sub-TOC pages : {sorted(sub_pages)}")
    print(f"Offset        : {offset} (double_page={is_double})")
    print(f"Entries       : {len(entries)} (language={language})")
    for e in entries:
        print(f"  L{e.get('level')} page={e.get('page')} "
              f"content_page={e.get('content_page')} :: {e.get('title')!r}")

    if args.dry_run:
        print("Dry run: no file written.")
        return

    out_path = args.output or result_path
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"Wrote: {out_path}")


if __name__ == "__main__":
    main()

