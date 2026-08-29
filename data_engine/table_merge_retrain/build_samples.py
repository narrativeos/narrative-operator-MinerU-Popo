#!/usr/bin/env python3
"""Build cross-page table-merge retraining samples (inference-aligned format).

This is the canonical retraining-data generator. It turns a *case fixture*
(a JSON file of boundary pairs with human-verified ground-truth labels) into
SFT samples whose prompt is BYTE-IDENTICAL to what the Popo model receives at
inference, and whose response is the annotation-standard-compliant bare list.

Why this matters (docs/table_merge_followup_training.md §4.5): the online
model works in a text-only markdown + bare-list format, NOT the legacy token
batch format. Training data must match the inference I/O exactly, so this
generator reuses the same prompt builder and row-data functions as
post_processing/inference.py (via data_engine/table_utils.py).

Usage:
    python data_engine/table_merge_retrain/build_samples.py \
        --fixture data_engine/table_merge_retrain/fixtures/luokou_real_tables.json \
        --out     data_engine/table_merge_retrain/samples/luokou_batch1.json

Output: a JSON array of samples (see build_table_merge_sample for schema).
"""
import argparse
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "data_engine"))

from bs4 import BeautifulSoup  # noqa: E402
from table_utils import (  # noqa: E402
    detect_table_headers,
    get_visual_last_row_cells_content_with_span_info,
    get_table_first_data_row_cells_with_span_info,
    calculate_table_total_columns,
    build_table_merge_prompt,
    build_table_merge_sample,
    count_visual_last_row_cells,
)


def build_prompt_for_pair(table1_html: str, table2_html: str,
                          caption1: str = "", caption2: str = ""):
    """Reproduce the exact inference prompt for one boundary pair.

    Mirrors post_processing/inference.py::filter_table_merge (lines that
    compute upper_row_ss / lower_row_ss / col_count) so the generated prompt
    matches inference byte-for-byte.
    """
    soup1 = BeautifulSoup(table1_html, "html.parser")
    soup2 = BeautifulSoup(table2_html, "html.parser")
    header_rows, _, _ = detect_table_headers(soup1, soup2)
    upper_row_ss = get_visual_last_row_cells_content_with_span_info(soup1)
    lower_row_ss = get_table_first_data_row_cells_with_span_info(soup2, header_rows)
    col_count1 = calculate_table_total_columns(soup1)
    col_count2 = calculate_table_total_columns(soup2)
    prompt = build_table_merge_prompt(
        upper_row_ss, lower_row_ss,
        caption1=caption1, caption2=caption2,
        col_count1=col_count1, col_count2=col_count2,
    )
    return prompt, col_count1, col_count2, soup1


def build_samples(fixture: dict) -> list:
    samples = []
    for pair in fixture["pairs"]:
        prompt, col1, col2, soup1 = build_prompt_for_pair(
            pair["table1_html"], pair["table2_html"],
        )
        cell_list = pair["expected"]["cell_list"]
        merge = pair["expected"]["merge"]
        meta = {
            "pair": pair["name"],
            "doc_id": pair.get("doc_id", fixture.get("doc_id")),
            "table1_id": pair.get("table1_id"),
            "table2_id": pair.get("table2_id"),
            "page1": pair.get("page1"),
            "page2": pair.get("page2"),
            "merge": merge,
            "cell_list": cell_list,
            "pre_filter": pair["expected"].get("pre_filter"),
            "col_count1": col1,
            "col_count2": col2,
            "visual_last_row_cells": count_visual_last_row_cells(soup1),
            "source": fixture.get("source"),
        }
        samples.append(build_table_merge_sample(
            prompt, cell_list,
            category=pair.get("category"),
            doc_id=pair.get("doc_id", fixture.get("doc_id")),
            meta=meta,
        ))
    return samples


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", required=True, help="Case fixture JSON path")
    parser.add_argument("--out", required=True, help="Output samples JSON path")
    args = parser.parse_args()

    fixture = json.loads(Path(args.fixture).read_text(encoding="utf-8"))
    samples = build_samples(fixture)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(samples, ensure_ascii=False, indent=2), encoding="utf-8",
    )

    # Summary
    from collections import Counter
    cat = Counter(s.get("category") for s in samples)
    merge = Counter(s["meta"]["merge"] for s in samples)
    print(f"wrote {out_path} with {len(samples)} samples")
    print(f"  by category: {dict(cat)}")
    print(f"  by merge:    {dict(merge)}")
    for s in samples:
        m = s["meta"]
        resp = s["conversations"][1]["value"]
        print(f"  {m['pair']:<8} cat={s.get('category')} merge={m['merge']} "
              f"resp={resp}")


if __name__ == "__main__":
    main()
