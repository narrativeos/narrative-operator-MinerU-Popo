#!/usr/bin/env python3
"""Regression tests for the cross-page table-merge RETRAINING DATA STANDARD.

Locks in the invariants from docs/table_merge_retrain_plan.md §2:
  - prompt consistency: inference add_table_merge == data-gen
    build_table_merge_prompt (single source of truth)
  - response format: bare list "[a, b, c]" / "[]"
  - sample schema: text-only conversations, no image
  - batch1 quality checks (§2.5): length / parseability / category-label /
    HTML validity / prompt reproducibility

Run:  python data_engine/table_merge_retrain/test_retrain_data.py
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO))  # for `api` (imported transitively by inference)
sys.path.insert(0, str(REPO / "data_engine"))
sys.path.insert(0, str(REPO / "post_processing"))

from bs4 import BeautifulSoup  # noqa: E402
from table_utils import (  # noqa: E402
    build_table_merge_prompt,
    format_cell_list_response,
    build_table_merge_sample,
    count_visual_last_row_cells,
    extract_last_coordinates,
    detect_table_headers,
    get_visual_last_row_cells_content_with_span_info,
    get_table_first_data_row_cells_with_span_info,
    calculate_table_total_columns,
)
from inference import add_table_merge  # noqa: E402  (safe: no model load at import)

PASS = 0
FAIL = 0


def check(name, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


# ── 1. Prompt consistency: inference == data-gen ─────────────────
print("\n[1] prompt consistency (add_table_merge == build_table_merge_prompt)")
cases = [
    (["a", "b"], ["c"], "", "", 4, 3),
    (["rowspan=4, 07-08", "colspan=2, x"], ["rowspan=4, 09-10", "y"],
     "cap1", "cap2", 14, 10),
    ([], [], "", "", 0, 0),
]
for i, args in enumerate(cases):
    a = add_table_merge(*args)
    b = build_table_merge_prompt(*args)
    check(f"case{i} identical", a == b, f"\n    add={a!r}\n    build={b!r}")

# ── 2. Response format ───────────────────────────────────────────
print("\n[2] format_cell_list_response")
check("non-empty -> '[1, 0, 0, 0]'",
      format_cell_list_response([1, 0, 0, 0]) == "[1, 0, 0, 0]")
check("all-zero -> '[0, 0, 0]'",
      format_cell_list_response([0, 0, 0]) == "[0, 0, 0]")
check("empty -> '[]'", format_cell_list_response([]) == "[]")
check("None -> '[]'", format_cell_list_response(None) == "[]")
check("int coercion", format_cell_list_response([1.0, 0.0]) == "[1, 0]")

# ── 3. Sample schema ─────────────────────────────────────────────
print("\n[3] build_table_merge_sample schema")
s = build_table_merge_sample("PROMPT", [0, 0, 1], category="C1c",
                             doc_id="doc", meta={"pair": "p1->p2"})
check("conversations length 2", len(s["conversations"]) == 2)
check("human value == prompt", s["conversations"][0]["value"] == "PROMPT")
check("gpt value == '[0, 0, 1]'", s["conversations"][1]["value"] == "[0, 0, 1]")
check("type == table_merge", s["type"] == "table_merge")
check("category set", s.get("category") == "C1c")
check("doc_id set", s.get("doc_id") == "doc")
check("meta set", s.get("meta", {}).get("pair") == "p1->p2")
check("NO image field (text-only)", "image" not in s)
s2 = build_table_merge_sample("P", [])
check("reject -> gpt '[]'", s2["conversations"][1]["value"] == "[]")
check("optional fields omitted when None",
      "category" not in s2 and "doc_id" not in s2 and "meta" not in s2)

# ── 4. Batch1 quality checks (§2.5) ──────────────────────────────
print("\n[4] luokou_batch1.json quality checks")
batch_path = HERE / "samples" / "luokou_batch1.json"
fixture_path = HERE / "fixtures" / "luokou_real_tables.json"
check("batch1 exists", batch_path.exists())
check("fixture exists", fixture_path.exists())

samples = json.loads(batch_path.read_text(encoding="utf-8"))
fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
check("batch1 has 5 samples", len(samples) == 5, f"got {len(samples)}")

fx_by_name = {p["name"]: p for p in fixture["pairs"]}
C1A = {"C1a"}
C3 = {"C3a", "C3b", "C3c"}

for s in samples:
    name = s["meta"]["pair"]
    fx = fx_by_name[name]
    soup1 = BeautifulSoup(fx["table1_html"], "html.parser")
    soup2 = BeautifulSoup(fx["table2_html"], "html.parser")
    cell_list = s["meta"]["cell_list"]
    merge = s["meta"]["merge"]
    resp = s["conversations"][1]["value"]
    cat = s.get("category")

    # 4.1 HTML validity
    check(f"{name}: table1 has <tr>", len(soup1.find_all("tr")) >= 1)
    check(f"{name}: table2 has <tr>", len(soup2.find_all("tr")) >= 1)

    # 4.2 length consistency
    if merge == 1:
        n = count_visual_last_row_cells(soup1)
        check(f"{name}: len(cell_list)==visual_last_row({n})",
              len(cell_list) == n, f"len={len(cell_list)}")
    else:
        check(f"{name}: reject -> cell_list==[]", cell_list == [])

    # 4.3 parseability (response round-trips through the inference parser)
    check(f"{name}: extract_last_coordinates(resp)==cell_list",
          extract_last_coordinates(resp) == cell_list,
          f"resp={resp!r} parsed={extract_last_coordinates(resp)!r}")

    # 4.4 category-label self-consistency
    if cat in C1A:
        check(f"{name}: C1a -> all zero",
              merge == 1 and all(x == 0 for x in cell_list))
    if cat in C3:
        check(f"{name}: C3 -> merge=0 & []", merge == 0 and cell_list == [])

    # 4.5 prompt reproducibility (sample prompt == recomputed from fixture HTML)
    header_rows, _, _ = detect_table_headers(soup1, soup2)
    upper = get_visual_last_row_cells_content_with_span_info(soup1)
    lower = get_table_first_data_row_cells_with_span_info(soup2, header_rows)
    recomputed = build_table_merge_prompt(
        upper, lower, caption1="", caption2="",
        col_count1=calculate_table_total_columns(soup1),
        col_count2=calculate_table_total_columns(soup2),
    )
    check(f"{name}: prompt reproducible from fixture HTML",
          s["conversations"][0]["value"] == recomputed)

# ── 5. Category coverage sanity ──────────────────────────────────
print("\n[5] batch1 category coverage")
from collections import Counter  # noqa: E402
cats = Counter(s.get("category") for s in samples)
check("has a C1a positive", cats.get("C1a", 0) >= 1, f"cats={dict(cats)}")
check("has a negative (C3*)", sum(cats.get(c, 0) for c in C3) >= 1,
      f"cats={dict(cats)}")

print("\n" + "=" * 50)
print(f"  {PASS} passed, {FAIL} failed, {PASS + FAIL} total")
if FAIL == 0:
    print("  All retrain-data-standard tests passed! ✓")
else:
    sys.exit(1)

