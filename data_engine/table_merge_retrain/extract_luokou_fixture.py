#!/usr/bin/env python3
"""Extract the REAL post-split table HTML for the 5 Luokou pairs into a fixture.

The fixture is the single source of truth for the Luokou retraining batch:
it pairs each boundary (table1_html, table2_html) with its human-verified
ground-truth label (merge / cell_list / category).

Source of the HTML: the E2E-normalized blocks (post block-splitting), i.e. the
exact HTML the Popo model saw during the verified 2026-08-29 E2E run.
Source of the labels: eval/table_merge_gt/luokou_pairs.py (annotation-standard
compliant; see docs/table_merge_followup_training.md §3.2).

Run:  python data_engine/table_merge_retrain/extract_luokou_fixture.py <normalized.json>
"""
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "eval" / "table_merge_gt"))
from luokou_pairs import PAIRS  # noqa: E402

# Map each GT pair name -> (page1, page2). The pair is (page1 last table,
# page2 first table) in the normalized blocks.
PAIR_PAGES = {
    "p2->p3": (2, 3),
    "p3->p4": (3, 4),
    "p4->p5": (4, 5),
    "p5->p6": (5, 6),
    "p6->p7": (6, 7),
}


def main(normalized_path: str) -> None:
    data = json.loads(Path(normalized_path).read_text(encoding="utf-8"))
    pages = data["pages"]

    def tables_on(page: int):
        return [b for b in pages[str(page)] if b["type"] == "table"]

    gt_by_name = {p["name"]: p for p in PAIRS}
    out_pairs = []
    for name, (p1, p2) in PAIR_PAGES.items():
        t1 = tables_on(p1)[-1]
        t2 = tables_on(p2)[0]
        gt = gt_by_name[name]
        out_pairs.append({
            "name": name,
            "doc_id": data.get("doc_id", "洛口主变试验报告"),
            "page1": p1,
            "page2": p2,
            "table1_id": t1["id"],
            "table2_id": t2["id"],
            "table1_html": t1["content"],
            "table2_html": t2["content"],
            # Ground-truth label (annotation-standard compliant)
            "expected": {
                "merge": 1 if gt["expected"]["merge"] else 0,
                "cell_list": gt["expected"]["cell_list"],
                "pre_filter": gt["expected"]["pre_filter"],
            },
            "category": gt.get("category"),
        })

    fixture = {
        "doc_id": data.get("doc_id", "洛口主变试验报告"),
        "source": "luokou_e2e_normalized_2026-08-29 (post block-splitting)",
        "note": (
            "Real post-split table HTML from the verified E2E run, paired with "
            "human-verified ground-truth labels from eval/table_merge_gt/"
            "luokou_pairs.py. cell_list follows the annotation standard "
            "(docs/table_merge_followup_training.md §3.2)."
        ),
        "pairs": out_pairs,
    }

    out_path = Path(__file__).resolve().parent / "fixtures" / "luokou_real_tables.json"
    out_path.write_text(json.dumps(fixture, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {out_path} with {len(out_pairs)} pairs")
    for p in out_pairs:
        print(f"  {p['name']}: {p['table1_id']} -> {p['table2_id']} "
              f"merge={p['expected']['merge']} cell_list={p['expected']['cell_list']}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(1)
    main(sys.argv[1])
