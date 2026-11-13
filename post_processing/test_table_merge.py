#!/usr/bin/env python3
"""Unit tests for the cross-page table merge pipeline.

Covers:
  - filter_table_merge_candidates (pre-filter) on the 5 Luokou pairs
  - merge_table_html (semantic merge) on the 4 mergeable Luokou pairs
  - extract_last_coordinates (model output parsing)
  - merge_cross_page_tables (3-table chain, cell_list propagation)

Regression fixtures: eval/table_merge_gt/luokou_pairs.py
Background: docs/table_merge_followup_training.md
"""

import sys, os
sys.path.insert(0, os.path.dirname(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "data_engine"))
sys.path.insert(0, os.path.join(REPO_ROOT, "eval", "table_merge_gt"))

from bs4 import BeautifulSoup

from table_merge_utils import merge_table_html, merge_cross_page_tables
from table_merge_filter import filter_table_merge_candidates
from table_utils import extract_last_coordinates, calculate_visual_columns
from luokou_pairs import PAIRS, make_blocks

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  PASS  {name}")
    else: FAIL += 1; print(f"  FAIL  {name}  {detail}")

def rows_of(html):
    return BeautifulSoup(html, "html.parser").find_all("tr")

# ── Pre-filter: 5 Luokou pairs ──────────────────────────────────
print("\nfilter_table_merge_candidates - Luokou pairs")

for pair in PAIRS:
    blocks = make_blocks(pair)
    can_merge, reason = filter_table_merge_candidates(blocks, 0, 1)
    expected = pair["expected"]["pre_filter"]
    check(
        f"{pair['name']} pre_filter == {expected}",
        can_merge == expected,
        f"got {can_merge}, reason: {reason}",
    )

# Regression guard for the tail-5 fix: p6->p7's LAST row alone (4 raw
# cells) does NOT match table2's first row (10 raw cells); only a tail
# row-group first row (10 raw cells) matches. Old last-row-only code
# would have rejected this pair.
soup1 = BeautifulSoup(PAIRS[4]["table1_html"], "html.parser")
soup2 = BeautifulSoup(PAIRS[4]["table2_html"], "html.parser")
check(
    "p6->p7 last row alone does not match table2 first row (old code would reject)",
    calculate_visual_columns(soup1.find_all("tr")[-1])
    != calculate_visual_columns(soup2.find_all("tr")[0]),
)

# ── merge_table_html: 4 mergeable pairs ─────────────────────────
print("\nmerge_table_html - Luokou pairs")

# p2->p3: column 0 "高压侧" rowspan continues across the page break.
# Merge semantics: text goes into table1's cell, table2's continuation
# cell is decomposed, and table1's rowspan is extended (3 + 2 = 5).
merged = merge_table_html(PAIRS[0]["table1_html"], PAIRS[0]["table2_html"], PAIRS[0]["expected"]["cell_list"])
rows = rows_of(merged)
check("p2->p3 merged row count == 5", len(rows) == 5, f"got {len(rows)}")
gaoyas = [c for c in rows[1].find_all(["td", "th"]) if c.get_text(strip=True) == "高压侧"]
check("p2->p3 高压侧 rowspan extended to 5",
      gaoyas and gaoyas[0].get("rowspan") == "5",
      f"got {gaoyas[0].get('rowspan') if gaoyas else 'missing'}")
check("p2->p3 continuation cell removed, row starts with 11",
      rows[3].find_all(["td", "th"])[0].get_text(strip=True) == "11")

# p3->p4: plain row boundary, all-zero cell_list, no cell merging
merged = merge_table_html(PAIRS[1]["table1_html"], PAIRS[1]["table2_html"], PAIRS[1]["expected"]["cell_list"])
rows = rows_of(merged)
# table2's header (9-col structure) does not match table1's (8-col),
# so it is appended as a data row: 3 + 3 = 6 rows
check("p3->p4 merged row count == 6", len(rows) == 6, f"got {len(rows)}")
check("p3->p4 both boundary values kept", "7" in merged and "8" in merged)

# p4->p5: "规程要求" big cell continues across the page break.
# Both cells merge into table1's last row; table2's first data row becomes
# fully empty and is skipped (not appended): 3 + 0 = 3 rows.
merged = merge_table_html(PAIRS[2]["table1_html"], PAIRS[2]["table2_html"], PAIRS[2]["expected"]["cell_list"])
rows = rows_of(merged)
check("p4->p5 merged row count == 3", len(rows) == 3, f"got {len(rows)}")
last_cells = rows[-1].find_all(["td", "th"])
check("p4->p5 last row has 2 cells", len(last_cells) == 2, f"got {len(last_cells)}")
check("p4->p5 规程要求 cell merged", last_cells[0].get_text(strip=True) == "规程要求")
check("p4->p5 long text concatenated",
      "1被测绕组" in last_cells[1].get_text() and "2换算至同一温度" in last_cells[1].get_text())

# p6->p7: row-group boundary, all-zero cell_list, no cell merging
merged = merge_table_html(PAIRS[4]["table1_html"], PAIRS[4]["table2_html"], PAIRS[4]["expected"]["cell_list"])
rows = rows_of(merged)
check("p6->p7 merged row count == 9", len(rows) == 9, f"got {len(rows)}")
check("p6->p7 09-10 / 10-11 kept", "09-10" in merged and "10-11" in merged)
first_cell = rows[7].find_all(["td", "th"])[0]
check("p6->p7 no text concatenation (all zeros)", first_cell.get_text(strip=True) == "09-10",
      f"got {first_cell.get_text(strip=True)!r}")

# ── extract_last_coordinates ────────────────────────────────────
print("\nextract_last_coordinates")

check("plain list", extract_last_coordinates("[1, 0, 0, 0, 0, 0, 0, 0]") == [1, 0, 0, 0, 0, 0, 0, 0])
all_zero = extract_last_coordinates("[0, 0, 0, 0, 0, 0]")
check("all-zero list parsed", all_zero == [0, 0, 0, 0, 0, 0])
check("all-zero list is truthy (merge proceeds)", bool(all_zero) is True)
check("empty list parsed", extract_last_coordinates("[]") == [])
check("empty list is falsy (rejection)", bool(extract_last_coordinates("[]")) is False)
check("embedded list", extract_last_coordinates("The answer is [1, 1].") == [1, 1])
check("no list -> None", extract_last_coordinates("no list here") is None)
check("malformed -> None", extract_last_coordinates("[1, 2,") is None)

# ── merge_cross_page_tables: 3-table chain ──────────────────────
print("\nmerge_cross_page_tables - 3-table chain")

CHAIN_A = """
<table>
<tr><th>甲</th><th>乙</th></tr>
<tr><td>x1</td><td>y1</td></tr>
</table>
"""
CHAIN_B = """
<table>
<tr><th>甲</th><th>乙</th></tr>
<tr><td>x2</td><td>y2</td></tr>
<tr><td>x3</td><td>y3</td></tr>
</table>
"""
CHAIN_C = """
<table>
<tr><th>甲</th><th>乙</th></tr>
<tr><td>x4</td><td>y4</td></tr>
</table>
"""
# Final state after inference processes pairs (A,B) then (B,C):
# B's table_merge/cell_list are overwritten by the (B,C) pair.
elements = [
    {"id": 1, "type": "table", "page": 2, "bbox": [0, 0, 10, 10],
     "content": CHAIN_A, "table_merge": 2, "cell_list": [1, 0]},
    {"id": 2, "type": "table", "page": 3, "bbox": [0, 0, 10, 10],
     "content": CHAIN_B, "table_merge": 3, "cell_list": [0, 1]},
    {"id": 3, "type": "table", "page": 4, "bbox": [0, 0, 10, 10],
     "content": CHAIN_C, "table_merge": 2, "cell_list": [0, 1]},
]
result = merge_cross_page_tables(elements)
check("chain collapses to 1 element", len(result) == 1, f"got {len(result)}")
if result:
    base = result[0]
    check("survivor is the first block", base["id"] == 1)
    check("merged_block_index == [1, 2, 3]", base.get("merged_block_index") == [1, 2, 3])
    check("3 merged locations", len(base.get("merged_locations", [])) == 3)
    rows = rows_of(base["content"])
    # A(2) + B(3-1 header) + C(2-1 header) = 5 rows
    check("chain merged row count == 5", len(rows) == 5, f"got {len(rows)}")
    check("pair (A,B) cell_list applied: x1x2", "x1x2" in base["content"])
    check("pair (B,C) cell_list applied: y3y4", "y3y4" in base["content"])

# ── is_c1a_candidate: C1a candidate mining heuristic ───────────
print("\nis_c1a_candidate - C1a mining heuristic")

from table_utils import is_c1a_candidate

# Clean 10-col grid, all rowspans consumed within table1, table2 first row
# opens a new row group (rowspan=4) — the C1a pattern (Luokou p6->p7).
C1A_TABLE1 = """
<table>
<tr><th>分接位置</th><th>项目</th><th>A相</th><th>B相</th><th>C相</th><th>分接位置</th><th>项目</th><th>A相</th><th>B相</th><th>C相</th></tr>
<tr><td rowspan="4">07-08</td><td>过渡时间/ms</td><td>76.1</td><td>75.2</td><td>76.3</td><td rowspan="4">08-09</td><td>过渡时间/ms</td><td>76.2</td><td>75.1</td><td>76.4</td></tr>
<tr><td>过渡同期/ms</td><td>1.1</td><td>1.2</td><td>1.3</td><td>过渡同期/ms</td><td>1.4</td><td>1.5</td><td>1.6</td></tr>
<tr><td>过渡同期/ms</td><td>1.1</td><td>1.2</td><td>1.3</td><td>过渡同期/ms</td><td>1.4</td><td>1.5</td><td>1.6</td></tr>
<tr><td colspan="2">过渡同期/ms</td><td colspan="2">1.2</td><td colspan="2">过渡同期/ms</td><td colspan="2">1.4</td></tr>
</table>
"""
C1A_TABLE2 = """
<table>
<tr><td rowspan="4">09-10</td><td>过渡时间/ms</td><td>76.9</td><td>75.5</td><td>76.8</td><td rowspan="4">10-11</td><td>过渡时间/ms</td><td>76.8</td><td>75.4</td><td>76.9</td></tr>
<tr><td>过渡同期/ms</td><td>1.3</td><td>1.4</td><td>1.5</td><td>过渡同期/ms</td><td>1.6</td><td>1.7</td><td>1.8</td></tr>
</table>
"""
soup_a1 = BeautifulSoup(C1A_TABLE1, "html.parser")
soup_a2 = BeautifulSoup(C1A_TABLE2, "html.parser")
check("C1a pattern is a candidate", is_c1a_candidate(soup_a1, soup_a2) is True)

# C2 (p2->p3): table1 has an unconsumed rowspan (高压侧) — not C1a
soup_c2_1 = BeautifulSoup(PAIRS[0]["table1_html"], "html.parser")
soup_c2_2 = BeautifulSoup(PAIRS[0]["table2_html"], "html.parser")
check("C2 (unconsumed rowspan) not a candidate", is_c1a_candidate(soup_c2_1, soup_c2_2) is False)

# C1b (p3->p4): plain row boundary, table2 first row has no rowspan — not C1a
soup_c1b_1 = BeautifulSoup(PAIRS[1]["table1_html"], "html.parser")
soup_c1b_2 = BeautifulSoup(PAIRS[1]["table2_html"], "html.parser")
check("C1b (no new row group) not a candidate", is_c1a_candidate(soup_c1b_1, soup_c1b_2) is False)

# C3c (p5->p6): different tables, title-row start, grid mismatch — not C1a
soup_c3_1 = BeautifulSoup(PAIRS[3]["table1_html"], "html.parser")
soup_c3_2 = BeautifulSoup(PAIRS[3]["table2_html"], "html.parser")
check("C3c (different tables) not a candidate", is_c1a_candidate(soup_c3_1, soup_c3_2) is False)

# ── Post-merge validation (safety net) ─────────────────────────
print("\n_validate_merged_html - safety net")

from table_merge_utils import _validate_merged_html

ok, _ = _validate_merged_html(
    "<table><tr><td>a</td></tr><tr><td>b</td></tr></table>",
    "<table><tr><td>a</td></tr></table>",
)
check("passes when no rows lost", ok is True)
ok, reason = _validate_merged_html(
    "<table><tr><td>a</td></tr></table>",
    "<table><tr><td>a</td></tr><tr><td>b</td></tr></table>",
)
check("fails when table1 rows lost", ok is False and "lost" in reason, f"reason: {reason}")

# ── c1a_fallback_cell_list: rule-level fallback for C1a misjudgment ──
print("\nc1a_fallback_cell_list - C1a rule fallback")

from table_utils import c1a_fallback_cell_list, count_visual_last_row_cells

# Visual last-row cell count: rowspan-extended cells included.
# C1A_TABLE1 last row: 07-08 (rowspan ext) + 2x colspan cells + 08-09
# (rowspan ext) + 2x colspan cells = 6 visual cells.
check("count_visual_last_row_cells C1a table1 == 6",
      count_visual_last_row_cells(soup_a1) == 6,
      f"got {count_visual_last_row_cells(soup_a1)}")
check("count_visual_last_row_cells empty table == 0",
      count_visual_last_row_cells(BeautifulSoup("<table></table>", "html.parser")) == 0)
check("count_visual_last_row_cells plain table == last row cells",
      count_visual_last_row_cells(BeautifulSoup(
          "<table><tr><td>a</td><td>b</td></tr><tr><td>c</td><td>d</td></tr></table>",
          "html.parser")) == 2)

# C1a pattern (Luokou p6->p7 shape): model rejected -> fallback returns
# all-zero cell_list, length = visual last-row cells = 6, matching the
# ground-truth cell_list length in the regression fixture.
fb = c1a_fallback_cell_list(soup_a1, soup_a2)
check("C1a fallback returns all-zero list", fb == [0, 0, 0, 0, 0, 0], f"got {fb}")
check("C1a fallback length matches GT cell_list length",
      fb is not None and len(fb) == len(PAIRS[4]["expected"]["cell_list"]),
      f"fb len {len(fb) if fb else None} vs GT {len(PAIRS[4]['expected']['cell_list'])}")

# Non-C1a pairs: fallback must NOT fire (no override of model rejection).
check("C2 (p2->p3) fallback is None", c1a_fallback_cell_list(soup_c2_1, soup_c2_2) is None)
check("C1b (p3->p4) fallback is None", c1a_fallback_cell_list(soup_c1b_1, soup_c1b_2) is None)
check("C3c (p5->p6) fallback is None", c1a_fallback_cell_list(soup_c3_1, soup_c3_2) is None)

# Fallback cell_list must be safe for the merge pipeline: all zeros mean
# pure row concatenation (merge_row_cells_by_cell_list skips every column).
merged_fb = merge_table_html(C1A_TABLE1, C1A_TABLE2, fb)
rows_fb = rows_of(merged_fb)
check("C1a fallback merge keeps all rows (1+2 header-free concat)",
      len(rows_fb) == len(BeautifulSoup(C1A_TABLE1, "html.parser").find_all("tr"))
      + len(BeautifulSoup(C1A_TABLE2, "html.parser").find_all("tr")),
      f"got {len(rows_fb)}")
check("C1a fallback merge has no text concatenation",
      rows_fb[5].find_all(["td", "th"])[0].get_text(strip=True) == "09-10",
      f"got {rows_fb[5].find_all(['td', 'th'])[0].get_text(strip=True)!r}")

# ── Defensive image-anchor cleanup (upstream PR #10 backport) ────
# A table whose ``image`` anchor points at itself or at a table
# caption/footnote must have the anchor reset to -1, otherwise the
# tree builder nests the table under its own caption (cycle → both
# components dropped from the output).
def _anchor_block(id, type, page=1, image=-1, **kw):
    b = {"id": id, "type": type, "page": page, "image": image,
         "bbox": [0, 0, 1, 1], "content": "", "table_merge": -1}
    b.update(kw)
    return b

# 1) self-referencing anchor
els = [_anchor_block(1, "table", image=1)]
out = merge_cross_page_tables(els)
check("self-referencing table image anchor reset to -1",
      out[0]["image"] == -1, f"got {out[0]['image']}")

# 2) anchor pointing at its own caption
els = [_anchor_block(1, "table", image=2),
       _anchor_block(2, "table_caption", image=1, content="表 1 示例")]
out = merge_cross_page_tables(els)
by_id = {e["id"]: e for e in out}
check("table anchored to its caption reset to -1",
      by_id[1]["image"] == -1, f"got {by_id[1]['image']}")
check("caption still points at the table (kept)",
      by_id[2]["image"] == 1, f"got {by_id[2]['image']}")

# 3) anchor pointing at a footnote
els = [_anchor_block(1, "table", image=2),
       _anchor_block(2, "table_footnote", image=1, content="注：…")]
out = merge_cross_page_tables(els)
by_id = {e["id"]: e for e in out}
check("table anchored to its footnote reset to -1",
      by_id[1]["image"] == -1, f"got {by_id[1]['image']}")

# 4) legitimate anchor (heading) untouched
els = [_anchor_block(1, "title", content="第三章"),
       _anchor_block(2, "table", image=1)]
out = merge_cross_page_tables(els)
by_id = {e["id"]: e for e in out}
check("legitimate table anchor (heading) preserved",
      by_id[2]["image"] == 1, f"got {by_id[2]['image']}")

# 5) merged chain: survivor's caption anchor also cleaned
els = [_anchor_block(1, "table", page=1, image=4,
                     content="<table><tr><td>a</td></tr></table>"),
       _anchor_block(2, "table", page=2, image=4, table_merge=1,
                     content="<table><tr><td>b</td></tr></table>"),
       _anchor_block(3, "table_caption", page=1, image=1, content="表 1"),
       _anchor_block(4, "table_footnote", page=1, image=1, content="注")]
out = merge_cross_page_tables(els)
by_id = {e["id"]: e for e in out}
check("merged table anchored to footnote reset to -1",
      by_id[1]["image"] == -1, f"got {by_id[1]['image']}")
check("caption link redirected to survivor",
      by_id[3]["image"] == 1, f"got {by_id[3]['image']}")

# ── Summary ─────────────────────────────────────────────────────
print("\n" + "=" * 50)
print(f"  {PASS} passed, {FAIL} failed, {PASS + FAIL} total")


def test_script_checks_passed():
    """The checks above run at import; surface any failure to pytest."""
    assert FAIL == 0, f"{FAIL} check(s) failed - see the printed output above"


if __name__ == "__main__":
    if FAIL:
        print(f"  FAILURES: {FAIL}")
        sys.exit(1)
    print("  All tests passed! ✓")
