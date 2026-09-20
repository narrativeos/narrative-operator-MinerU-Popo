#!/usr/bin/env python3
"""Validate heuristic page type detection against ground truth.

Usage:
    cd /Users/futuremeng/github/narrativeos/narrative-operator-MinerU-Popo
    .venv/bin/python post_processing/validate_page_type_heuristic.py
"""

import json
import os
import sys
from pathlib import Path
from collections import defaultdict

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from post_processing.page_type_detect import (
    detect_toc_pages,
    detect_page_types,
    extract_toc_entries_from_blocks,
    PAGE_TYPE_TOC,
    PAGE_TYPE_COVER,
    PAGE_TYPE_COPYRIGHT,
    PAGE_TYPE_PREFACE,
    PAGE_TYPE_BODY,
    ALL_PAGE_TYPES,
)

# ── Load normalized blocks ────────────────────────────────────

NORMALIZED_PATH = os.path.expanduser(
    "~/.TraceView/978-7-111-74324-8_1-1_2/popo/popo_result.json"
)

# Ground truth: manually annotated page types
GROUND_TRUTH = {
    1:  PAGE_TYPE_COVER,
    2:  PAGE_TYPE_PREFACE,
    3:  PAGE_TYPE_PREFACE,
    4:  PAGE_TYPE_COVER,
    5:  PAGE_TYPE_COPYRIGHT,
    6:  PAGE_TYPE_PREFACE,
    7:  PAGE_TYPE_PREFACE,
    8:  PAGE_TYPE_PREFACE,
    9:  PAGE_TYPE_PREFACE,
    10: PAGE_TYPE_PREFACE,
    11: PAGE_TYPE_PREFACE,
    12: PAGE_TYPE_TOC,
    13: PAGE_TYPE_TOC,
    14: PAGE_TYPE_TOC,
    15: PAGE_TYPE_TOC,
    16: PAGE_TYPE_TOC,
    17: PAGE_TYPE_TOC,
    18: PAGE_TYPE_TOC,
    19: PAGE_TYPE_TOC,
    20: PAGE_TYPE_TOC,
    21: PAGE_TYPE_TOC,
    22: PAGE_TYPE_BODY,
    25: PAGE_TYPE_BODY,
    30: PAGE_TYPE_BODY,
    50: PAGE_TYPE_BODY,
    100: PAGE_TYPE_BODY,
}


def load_blocks_from_tree(json_path: str) -> list[dict]:
    """Extract flat block list from popo_result.json tree."""
    with open(json_path) as f:
        data = json.load(f)

    tree = data.get("result", {}).get("tree", data)
    blocks = []

    def walk(node):
        t = node.get("type", "?")
        title = node.get("title", "")
        content = node.get("content", "")
        level = node.get("level", -1)
        location = node.get("location", [])
        mineru_block_ids = node.get("block_index", [])

        page = 0
        bbox = [0, 0, 0, 0]
        if location:
            first_loc = location[0]
            page = first_loc.get("page", 0)
            bbox = first_loc.get("bbox", [0, 0, 0, 0])

        if title:
            blocks.append({
                "id": mineru_block_ids[0] if mineru_block_ids else -1,
                "type": "title",
                "content": title,
                "page": page,
                "bbox": bbox,
                "level": level,
            })

        if content and t == "text":
            blocks.append({
                "id": mineru_block_ids[0] if mineru_block_ids else -1,
                "type": "text",
                "content": content[:200],
                "page": page,
                "bbox": bbox,
                "level": level,
            })

        for child in node.get("children", []):
            walk(child)

    walk(tree)
    return blocks


def main():
    print(f"Loading: {NORMALIZED_PATH}")
    blocks = load_blocks_from_tree(NORMALIZED_PATH)
    print(f"Extracted {len(blocks)} blocks")

    # ── TOC detection ────────────────────────────────────────
    print("\n" + "=" * 60)
    print("TOC PAGE DETECTION")
    print("=" * 60)

    toc_ranges = detect_toc_pages(blocks)
    print(f"Detected {len(toc_ranges)} range(s):")
    for r in toc_ranges:
        print(f"  Pages {r.start_page}-{r.end_page} ({r.toc_type})")

    expected_start, expected_end = 12, 21
    toc_ok = any(r.start_page <= expected_start <= r.end_page and
                 r.start_page <= expected_end <= r.end_page for r in toc_ranges)
    print(f"TOC detection: {'✓ PASS' if toc_ok else '✗ FAIL'}")

    # ── Page type classification ─────────────────────────────
    print("\n" + "=" * 60)
    print("PAGE TYPE CLASSIFICATION")
    print("=" * 60)

    page_types = detect_page_types(blocks, toc_ranges)

    correct = 0
    total = 0
    errors = []
    per_class = defaultdict(lambda: {"correct": 0, "total": 0})

    for page, expected in sorted(GROUND_TRUTH.items()):
        if page not in page_types:
            continue
        predicted = page_types[page]
        total += 1
        per_class[expected]["total"] += 1
        if predicted == expected:
            correct += 1
            per_class[expected]["correct"] += 1
        else:
            errors.append((page, expected, predicted))

    print(f"Accuracy: {correct}/{total} = {correct/total:.1%}")
    for cat in ALL_PAGE_TYPES:
        pc = per_class[cat]
        if pc["total"] > 0:
            print(f"  {cat:<12}: {pc['correct']}/{pc['total']} = {pc['correct']/pc['total']:.1%}")

    if errors:
        print(f"\nErrors ({len(errors)}):")
        for page, expected, predicted in errors:
            print(f"  Page {page:>3d}: expected={expected:<12} got={predicted}")

    # ── TOC entry extraction ─────────────────────────────────
    print("\n" + "=" * 60)
    print("TOC ENTRY EXTRACTION")
    print("=" * 60)

    for block in blocks:
        block["page_type"] = page_types.get(block["page"], PAGE_TYPE_BODY)

    entries = extract_toc_entries_from_blocks(blocks)
    print(f"Extracted {len(entries)} entries")

    if entries:
        print("\nSample (first 10):")
        for e in entries[:10]:
            print(f"  L{e['level']} → p{e['page']:>4d}: {e['title'][:60]}")

        with_page = [e for e in entries if e["page"] > 0]
        print(f"\nEntries with page numbers: {len(with_page)}/{len(entries)}")

    # Save
    out = Path(__file__).resolve().parent.parent / "outputs" / "validation_heuristic.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump({
            "toc_ranges": [{"start": r.start_page, "end": r.end_page, "type": r.toc_type} for r in toc_ranges],
            "accuracy": correct / total if total > 0 else 0,
            "errors": [{"page": p, "expected": e, "predicted": g} for p, e, g in errors],
            "toc_entries": len(entries),
        }, f, ensure_ascii=False, indent=2)
    print(f"\nSaved: {out}")


if __name__ == "__main__":
    main()
