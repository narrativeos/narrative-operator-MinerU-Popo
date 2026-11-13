#!/usr/bin/env python3
"""Unit tests for the table decomposition layer (table_decompose.py).

Covers:
  - grid expansion (rowspan forward-fill, colspan repeat)
  - section-title splitting and per-segment classification on all 16
    Luokou report tables (fixtures/luokou_tables.json)
  - value parsing (int/float/str/None) and unit extraction
  - multi-row headers (group), over-wide header splitting, missing
    middle columns, structurally-different rows routed to key_value
  - row-level page tracing via merged_row_offsets
  - merge_cross_page_tables emitting merged_row_offsets
  - multi-level section titles ("3." / "3.1" / "3.1.1"), the table-level
    TOC (extract_table_toc) and depth-based sub-table levels
  - the full column-oriented grid (extract_table_grid): merged-cell
    expansion, row kinds, kv fallback columns, page annotation, and
    grid data rows == table_data sub-table rows on all 16 Luokou tables
  - end-to-end integration through build_tree_from_raw

Run:  python3 post_processing/test_table_decompose.py
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "data_engine"))

from bs4 import BeautifulSoup

from table_decompose import (
    decompose_table_html,
    extract_table_grid,
    extract_table_toc,
    _expand_grid,
    _split_segments,
    _visual_rows_with_span,
    _parse_value,
    _extract_unit,
)
from table_merge_utils import merge_cross_page_tables
from get_json_tree import build_tree_from_raw

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "luokou_tables.json")
TABLES = json.load(open(FIXTURES))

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


def subs_of(idx):
    return decompose_table_html(TABLES[idx]["content"])


def data_sub(idx):
    out = [s for s in subs_of(idx) if s["kind"] == "data"]
    return out[0] if out else None


def kv_subs(idx):
    return [s for s in subs_of(idx) if s["kind"] == "key_value"]


# ── Grid expansion ──────────────────────────────────────────────
print("\ngrid expansion")

t3 = TABLES[3]  # [8, 10] section 3: 59 rows, rowspan 高压侧/分接/三相误差
soup3 = BeautifulSoup(t3["content"], "html.parser")
grid3 = _expand_grid(soup3)
check("section 3 grid has 59 rows", len(grid3) == 59, f"got {len(grid3)}")
check("section 3 grid has 8 cols", all(len(r) == 8 for r in grid3))
check("rowspan fill: 绕组=高压侧 on row 4", grid3[4][0] == "高压侧",
      f"got {grid3[4][0]!r}")
check("rowspan fill: 分接=1 on row 4", grid3[4][1] == "1", f"got {grid3[4][1]!r}")
check("rowspan fill: 三相误差=0.88 on row 4", grid3[4][7] == "0.88",
      f"got {grid3[4][7]!r}")
check("colspan repeat: title row uniform",
      len(set(grid3[0])) == 1 and grid3[0][0].startswith("3."))

# ── Section-title splitting ─────────────────────────────────────
print("\nsection-title splitting")

for i, t in enumerate(TABLES):
    soup = BeautifulSoup(t["content"], "html.parser")
    vrows = _visual_rows_with_span(soup)
    total_cols = max(sum(c["colspan"] for c in r) for r in vrows)
    segs = _split_segments(vrows, total_cols)
    has_title = t["block_index"] != [5]  # only [5] lacks a section-title row
    check(f"block {t['block_index']} single segment", len(segs) == 1,
          f"got {len(segs)}")
    if has_title:
        check(f"block {t['block_index']} title extracted",
              segs[0]["title"][0].isdigit()
              and len(segs[0]["rows"]) == len(vrows) - 1,
              f"title={segs[0]['title']!r} rows={len(segs[0]['rows'])}")

# ── Classification on all 16 Luokou tables ──────────────────────
print("\nclassification - all 16 Luokou tables")

# (idx, expected data rows, expected data cols, expected kv pair count)
EXPECTED = [
    (0, None, None, 1),    # [5]  设备名称
    (1, None, None, 12),   # [6]  1.设备参数
    (2, None, None, 0),    # [7]  2.试验依据 (text only)
    (3, 54, 8, 4),         # [8,10]  3.直流电阻
    (4, 17, 5, 5),         # [11,13] 4.电压比
    (5, 4, 6, 4),          # [14]  5.绝缘电阻
    (6, 8, 5, 4),          # [15,17] 6.本体tanδ
    (7, 2, 5, 4),          # [18]  7.交流耐压
    (8, 11, 5, 6),         # [19]  8.感应耐压
    (9, 3, 2, 1),          # [20]  9.铁心绝缘
    (10, 8, 8, 5),          # [22]  10.套管tanδ (嵌套限值表拆出, 见 nested 段)
    (11, 16, 10, 33),      # [23,25] 11.有载调压
    (12, None, None, 1),   # [26]  12.气体继电器
    (13, None, None, 1),   # [27]  13.压力释放器
    (14, None, None, 1),   # [28]  14.油中溶解气体
    (15, None, None, 3),   # [29]  15.试验结论
]
for idx, exp_rows, exp_cols, exp_kv in EXPECTED:
    t = TABLES[idx]
    d = data_sub(idx)
    kvs = kv_subs(idx)
    if exp_rows is None:
        check(f"block {t['block_index']} no data sub-table", d is None)
    else:
        check(f"block {t['block_index']} data rows == {exp_rows}",
              d is not None and len(d["rows"]) == exp_rows,
              f"got {len(d['rows']) if d else None}")
        check(f"block {t['block_index']} data cols == {exp_cols}",
              d is not None and len(d["headers"]) == exp_cols,
              f"got {len(d['headers']) if d else None}")
    check(f"block {t['block_index']} kv pairs == {exp_kv}",
          sum(len(k["pairs"]) for k in kvs) == exp_kv,
          f"got {sum(len(k['pairs']) for k in kvs)}")


# ── Value parsing and units ─────────────────────────────────────
print("\nvalue parsing and units")

check("int value", _parse_value("50000")["value"] == 50000)
check("float value", _parse_value("0.3523")["value"] == 0.3523)
check("negative int", _parse_value("-12")["value"] == -12)
check("string value", _parse_value("SZ20-50000/110")["value"] == "SZ20-50000/110")
check("empty value is None", _parse_value("")["value"] is None)
check("raw preserved", _parse_value("０.５")["raw"] == "０.５")
check("full-width normalized", _parse_value("０.５")["value"] == 0.5)
check("unit kVA", _extract_unit("额定容量(kVA)") == "kVA")
check("unit Ω with temp annotation", _extract_unit("出厂值(Ω)(18.1°C)") == "Ω")
check("unit %", _extract_unit("变化误差(%)") == "%")
check("no unit", _extract_unit("分接开关位置") is None)

kv6 = kv_subs(1)[0]
cap = [p for p in kv6["pairs"] if p["key"] == "额定容量(kVA)"][0]
check("设备参数 额定容量 value == 50000", cap["value"]["value"] == 50000)
check("设备参数 额定容量 unit == kVA", cap["value"].get("unit") == "kVA")

d3 = data_sub(3)
h3 = {h["name"]: h for h in d3["headers"]}
check("header unit Ω", h3["出厂值(Ω)(18.1°C)"]["unit"] == "Ω")
check("header unit %", h3["变化误差(%)"]["unit"] == "%")
r0 = d3["rows"][0]
check("row0 绕组 == 高压侧", r0["cells"]["绕组"]["value"] == "高压侧")
check("row0 实测值 == 0.3523", r0["cells"]["实测值(Ω)"]["value"] == 0.3523)
check("row0 实测值 unit Ω", r0["cells"]["实测值(Ω)"].get("unit") == "Ω")
check("row0 分接 == 1 (int)", r0["cells"]["分接开关位置"]["value"] == 1)

# ── Multi-row header, header split, missing columns ────────────
print("\nheader structures")

d4 = data_sub(4)  # [11,13] section 4: 2-row header with 高压/低压 group
h4 = {h["name"]: h for h in d4["headers"]}
check("section 4 has 5 logical columns", len(d4["headers"]) == 5)
check("额定变比 group == 高压/低压", h4["额定变比"]["group"] == "高压/低压")
check("AB/ab误差(%) group == 高压/低压",
      h4["AB/ab误差(%)"]["group"] == "高压/低压")
check("分接开关位置 no group", h4["分接开关位置"]["group"] is None)
check("section 4 row0 values",
      d4["rows"][0]["cells"]["额定变比"]["value"] == 11.524
      and d4["rows"][0]["cells"]["CA/ca误差(%)"]["value"] == 0.15)
check("section 4 last tap == 17",
      d4["rows"][-1]["cells"]["分接开关位置"]["value"] == 17)

d22 = data_sub(10)  # [22] section 10: 相别/项目 header split
names22 = [h["name"] for h in d22["headers"]]
check("section 10 相别/项目 split into 相别+项目",
      names22[:2] == ["相别", "项目"], f"got {names22[:2]}")
mp = [r for r in d22["rows"]
      if r["cells"].get("项目", {}).get("value") == "末屏对地"]
check("section 10 has 4 末屏对地 rows", len(mp) == 4, f"got {len(mp)}")
if mp:
    check("末屏对地 绝缘电阻 == 5.6",
          mp[0]["cells"]["绝缘电阻(GΩ)"]["value"] == 5.6,
          f"got {mp[0]['cells']['绝缘电阻(GΩ)']['value']!r}")
    check("末屏对地 tanδ出厂 empty",
          mp[0]["cells"]["tanδ(%)出厂值"]["value"] is None)

lv = [r for r in d3["rows"]
      if str(r["cells"].get("绕组", {}).get("value") or "").startswith("低压")]
check("section 3 has 3 低压侧 rows", len(lv) == 3, f"got {len(lv)}")
if lv:
    check("低压侧 row 分接 missing -> None",
          lv[0]["cells"]["分接开关位置"]["value"] is None)
    check("低压侧 row 相别 == a-b", lv[0]["cells"]["相别"]["value"] == "a-b")
    check("低压侧 row 实测值 == 0.00589",
          lv[0]["cells"]["实测值(Ω)"]["value"] == 0.00589)

d11 = data_sub(11)  # [23,25] section 11: side-by-side halves
check("section 11 has 10 logical columns", len(d11["headers"]) == 10)
check("section 11 rowspan fill 分接位置",
      d11["rows"][1]["cells"]["分接位置"]["value"] == "01-02")
check("section 11 last row values",
      d11["rows"][-1]["cells"]["A相"]["value"] == 2.52
      and d11["rows"][-1]["cells"]["分接位置_5"]["value"] == "16-17")
kv11 = kv_subs(11)[0]
check("section 11 起跳同期 routed to kv",
      any(p["key"] == "起跳同期/ms" for p in kv11["pairs"]))
check("section 11 规程要求 routed to kv",
      any(p["key"] == "规程要求" for p in kv11["pairs"]))


# ── Row-level page tracing ──────────────────────────────────────
print("\nrow-level page tracing")

# Synthetic: rows < 30 on page 2, rows >= 30 on page 3
page_of_row = lambda r: 2 if r < 30 else 3
subs = decompose_table_html(t3["content"], page_of_row=page_of_row)
d = [s for s in subs if s["kind"] == "data"][0]
pages = {r["row_index"]: r["page"] for r in d["rows"]}
check("data row pages annotated", all("page" in r for r in d["rows"]))
check("row 2 on page 2", pages[2] == 2)
check("row 29 on page 2", pages[29] == 2)
check("row 30 on page 3", pages[30] == 3)
check("row 55 on page 3", pages[55] == 3)
kv = [s for s in subs if s["kind"] == "key_value"][0]
check("kv pair pages annotated", all("page" in p for p in kv["pairs"]))
check("kv 规程要求 on page 3",
      [p for p in kv["pairs"] if p["key"] == "规程要求"][0]["page"] == 3)

# ── merge_cross_page_tables: merged_row_offsets ─────────────────
print("\nmerge_cross_page_tables - merged_row_offsets")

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
elements = [
    {"id": 1, "type": "table", "page": 2, "bbox": [0, 0, 10, 10],
     "content": CHAIN_A, "table_merge": 2, "cell_list": [1, 0]},
    {"id": 2, "type": "table", "page": 3, "bbox": [0, 0, 10, 10],
     "content": CHAIN_B, "table_merge": 3, "cell_list": [0, 1]},
    {"id": 3, "type": "table", "page": 4, "bbox": [0, 0, 10, 10],
     "content": CHAIN_C, "table_merge": 2, "cell_list": [0, 1]},
]
result = merge_cross_page_tables(elements)
base = result[0]
offsets = base.get("merged_row_offsets")
merged_rows = len(BeautifulSoup(base["content"], "html.parser").find_all("tr"))
check("merged element has merged_row_offsets", offsets is not None)
check("offsets aligned with merged_block_index",
      offsets is not None and len(offsets) == len(base["merged_block_index"]))
check("offsets[0] == 0", offsets is not None and offsets[0] == 0)
check("offsets strictly increasing",
      offsets is not None and offsets == sorted(set(offsets)))
check("offsets within merged content",
      offsets is not None and all(0 <= o < merged_rows for o in offsets),
      f"offsets={offsets} rows={merged_rows}")
# A(2) + B(3-1 header) + C(2-1 header) = 5 rows.  B's first data row is
# merged into A's tail row (x1x2) -> B starts at row 1; C's first data row
# is merged into the new tail row (y3y4) -> C starts at row 3.
check("fragment B starts at row 1 (merged tail)",
      offsets is not None and offsets[1] == 1, f"got {offsets}")
check("fragment C starts at row 3 (merged tail)",
      offsets is not None and offsets[2] == 3, f"got {offsets}")

# ── End-to-end integration through build_tree_from_raw ──────────
print("\nbuild_tree_from_raw integration")

elements = [
    {"type": "text", "content": "测试文本", "page": 1, "id": 0,
     "bbox": [0, 0, 50, 50], "image": 0, "block_id": "mineru-0",
     "contd": -1},
    {"type": "table", "content": t3["content"], "page": 2, "id": 8,
     "bbox": [0, 0, 100, 100], "image": 2, "block_id": "mineru-8",
     "contd": -1,
     "merged_locations": [{"bbox": [0, 0, 100, 50], "page": 2},
                          {"bbox": [0, 0, 100, 50], "page": 3}],
     "merged_block_index": [8, 10],
     "merged_row_offsets": [0, 30],
     "merged_block_ids": ["mineru-8", "mineru-10"]},
]
tree = build_tree_from_raw({"blocks": elements, "toc": {}})["tree"]


def find_node(node, ntype):
    if node.get("type") == ntype:
        return node
    for ch in node.get("children", []):
        found = find_node(ch, ntype)
        if found:
            return found
    return None


tnode = find_node(tree, "table")
check("table node in tree", tnode is not None)
check("parent content unchanged", tnode["content"] == t3["content"])
child_types = [c["type"] for c in tnode["children"]]
check("table_data child present", "table_data" in child_types)
check("table_key_value child present", "table_key_value" in child_types)
dnode = find_node(tnode, "table_data")
check("child inherits block_index", dnode["block_index"] == [8, 10])
check("child inherits block_ids",
      dnode["block_ids"] == ["mineru-8", "mineru-10"])
check("child has 54 rows", len(dnode["rows"]) == 54)
row_pages = {r["row_index"]: r["page"] for r in dnode["rows"]}
check("child row 2 on page 2", row_pages[2] == 2)
check("child row 31 on page 3", row_pages[31] == 3)
loc_pages = {loc["page"]: loc["row_range"] for loc in dnode["location"]}
check("location covers page 2 rows [2,30)",
      loc_pages.get(2) == [2, 30], f"got {loc_pages}")
check("location covers page 3 rows [0,26)",
      loc_pages.get(3) == [0, 26], f"got {loc_pages}")

check("table node has grid", "grid" in tnode)
tgrid = tnode["grid"]
check("grid rows == 59", len(tgrid["rows"]) == 59,
      f"got {len(tgrid['rows'])}")
check("grid columns == 8", len(tgrid["columns"]) == 8,
      f"got {len(tgrid['columns'])}")
gdata = [r for r in tgrid["rows"] if r["kind"] == "data"]
check("grid data rows == child rows",
      len(gdata) == len(dnode["rows"])
      and all(a["cells"] == b["cells"] for a, b in zip(gdata, dnode["rows"])))
gpages = {r["row_index"]: r["page"] for r in tgrid["rows"]}
check("grid row 2 on page 2", gpages[2] == 2)
check("grid row 31 on page 3", gpages[31] == 3)

# ── Multi-level section titles and table-level TOC ─────────────
print("\nmulti-level section titles and table-level TOC")

MULTI_HTML = """<table>
<tr><td colspan="4">3.绕组连同套管的直流电阻</td></tr>
<tr><td>项目</td><td>数值</td><td>单位</td><td>备注</td></tr>
<tr><td>A相</td><td>1.2</td><td>Ω</td><td></td></tr>
<tr><td>B相</td><td>1.3</td><td>Ω</td><td></td></tr>
<tr><td colspan="4">3.1 高压侧</td></tr>
<tr><td>项目</td><td>数值</td><td>单位</td><td>备注</td></tr>
<tr><td>A相</td><td>2.1</td><td>Ω</td><td></td></tr>
<tr><td>B相</td><td>2.2</td><td>Ω</td><td></td></tr>
<tr><td colspan="4">3.2 低压侧</td></tr>
<tr><td>项目</td><td>数值</td><td>单位</td><td>备注</td></tr>
<tr><td>A相</td><td>0.5</td><td>Ω</td><td></td></tr>
<tr><td>B相</td><td>0.6</td><td>Ω</td><td></td></tr>
</table>"""

toc = extract_table_toc(MULTI_HTML)
check("multi: 3 toc entries", len(toc) == 3, f"got {len(toc)}")
check("multi: entry titles",
      [e["title"] for e in toc] == ["3.绕组连同套管的直流电阻",
                                    "3.1 高压侧", "3.2 低压侧"],
      f"got {[e['title'] for e in toc]}")
check("multi: entry levels 1/2/2",
      [e["level"] for e in toc] == [1, 2, 2], f"got {[e['level'] for e in toc]}")
check("multi: entry numbering",
      [e["numbering"] for e in toc] == ["3.", "3.1", "3.2"],
      f"got {[e['numbering'] for e in toc]}")
check("multi: entry row_range",
      [e["row_range"] for e in toc] == [[1, 4], [5, 8], [9, 12]],
      f"got {[e['row_range'] for e in toc]}")
check("multi: entry source=table",
      all(e["source"] == "table" for e in toc))

subs = decompose_table_html(MULTI_HTML)
check("multi: 3 data sub-tables",
      len(subs) == 3 and all(s["kind"] == "data" for s in subs),
      f"got {[(s['kind'], s['title']) for s in subs]}")
check("multi: sub-table depths 1/2/2",
      [s["depth"] for s in subs] == [1, 2, 2], f"got {[s['depth'] for s in subs]}")
check("multi: sub-table row_ranges disjoint, cover data rows",
      [s["row_range"] for s in subs] == [[2, 4], [6, 8], [10, 12]],
      f"got {[s['row_range'] for s in subs]}")

toc_p = extract_table_toc(MULTI_HTML, page_of_row=lambda r: 2 if r < 6 else 3)
check("multi: toc page annotation",
      [e["page"] for e in toc_p] == [2, 2, 3], f"got {[e['page'] for e in toc_p]}")

# three-level numbering
THREE_HTML = """<table>
<tr><td colspan="3">3.1.1 分接位置</td></tr>
<tr><td>分接</td><td>数值</td><td>单位</td></tr>
<tr><td>1</td><td>1.1</td><td>Ω</td></tr>
</table>"""
toc3 = extract_table_toc(THREE_HTML)
check("three-level: numbering 3.1.1 level 3",
      len(toc3) == 1 and toc3[0]["numbering"] == "3.1.1"
      and toc3[0]["level"] == 3, f"got {toc3}")
subs3 = decompose_table_html(THREE_HTML)
check("three-level: sub-table depth 3",
      len(subs3) == 1 and subs3[0]["depth"] == 3, f"got {subs3}")

# level-2-only table: min_depth=2 -> sub-table level stays parent+1
L2_HTML = """<table>
<tr><td colspan="3">10.1 高压侧</td></tr>
<tr><td>项目</td><td>数值</td><td>单位</td></tr>
<tr><td>A相</td><td>1.1</td><td>Ω</td></tr>
<tr><td colspan="3">10.2 低压侧</td></tr>
<tr><td>项目</td><td>数值</td><td>单位</td></tr>
<tr><td>A相</td><td>0.5</td><td>Ω</td></tr>
</table>"""
toc2 = extract_table_toc(L2_HTML)
check("level-2-only: levels [2, 2]",
      [e["level"] for e in toc2] == [2, 2], f"got {[e['level'] for e in toc2]}")
subs2 = decompose_table_html(L2_HTML)
check("level-2-only: sub-table depths [2, 2]",
      [s["depth"] for s in subs2] == [2, 2], f"got {[s['depth'] for s in subs2]}")

# false positive: long full-width text starting with a decimal
FP_HTML = """<table>
<tr><td colspan="2">1.6MVA以上变压器,各相绕组电阻值应与出厂同温度下数值一致</td></tr>
<tr><td>项目</td><td>数值</td></tr>
<tr><td>A相</td><td>1.2</td></tr>
</table>"""
check("false positive: no toc entry", extract_table_toc(FP_HTML) == [])
subs_fp = decompose_table_html(FP_HTML)
check("false positive: single untitled segment",
      len(subs_fp) == 1 and subs_fp[0]["title"] == ""
      and subs_fp[0]["depth"] == 0,
      f"got {[(s['title'], s['depth']) for s in subs_fp]}")

# Luokou regression: single-level titles keep level 1 / depth 1
for i, t in enumerate(TABLES):
    toc_i = extract_table_toc(t["content"])
    subs_i = decompose_table_html(t["content"])
    if t["block_index"] != [5]:
        check(f"luokou {t['block_index']}: 1 toc entry level 1",
              len(toc_i) == 1 and toc_i[0]["level"] == 1, f"got {toc_i}")
    else:
        check(f"luokou {t['block_index']}: no toc entry", toc_i == [])
    check(f"luokou {t['block_index']}: sub-table depths unchanged",
          all(s["depth"] in (0, 1) for s in subs_i),
          f"got {[s['depth'] for s in subs_i]}")

# end-to-end: table node carries toc; sub-table levels follow depth
elements = [
    {"type": "text", "content": "测试文本", "page": 1, "id": 0,
     "bbox": [0, 0, 50, 50], "image": 0, "block_id": "mineru-0",
     "contd": -1},
    {"type": "table", "content": MULTI_HTML, "page": 2, "id": 8,
     "bbox": [0, 0, 100, 100], "image": 2, "block_id": "mineru-8",
     "contd": -1},
]
tree = build_tree_from_raw({"blocks": elements, "toc": {}})["tree"]
tnode = find_node(tree, "table")
check("e2e: table node has toc", tnode.get("toc") is not None)
check("e2e: toc levels 1/2/2",
      [e["level"] for e in tnode["toc"]] == [1, 2, 2],
      f"got {[e['level'] for e in tnode['toc']]}")


def find_all(node, ntype, out=None):
    if out is None:
        out = []
    if node.get("type") == ntype:
        out.append(node)
    for ch in node.get("children", []):
        find_all(ch, ntype, out)
    return out


dnodes = find_all(tnode, "table_data")
check("e2e: 3 table_data children", len(dnodes) == 3, f"got {len(dnodes)}")
check("e2e: sub-table levels parent+1 / parent+2",
      [d["level"] for d in dnodes] == [3, 4, 4],
      f"got {[d['level'] for d in dnodes]}")

# level-2-only table: sub-table level stays parent+1
elements2 = [
    {"type": "text", "content": "测试文本", "page": 1, "id": 0,
     "bbox": [0, 0, 50, 50], "image": 0, "block_id": "mineru-0",
     "contd": -1},
    {"type": "table", "content": L2_HTML, "page": 2, "id": 8,
     "bbox": [0, 0, 100, 100], "image": 2, "block_id": "mineru-8",
     "contd": -1},
]
tree2 = build_tree_from_raw({"blocks": elements2, "toc": {}})["tree"]
tnode2 = find_node(tree2, "table")
dnodes2 = find_all(tnode2, "table_data")
check("e2e level-2-only: sub-table levels parent+1",
      [d["level"] for d in dnodes2] == [3, 3],
      f"got {[d['level'] for d in dnodes2]}")

# ── Embedded (nested) table extraction ──────────────────────────
print("\nembedded (nested) table extraction")

# Luokou [22] section 10: the 规程要求 block embeds a tanδ limit grid
# (电压等级 × 绝缘类型).  It must be carved out as its own data sub-table
# instead of being flattened into kv pairs.
subs22 = subs_of(10)
datas22 = [s for s in subs22 if s["kind"] == "data"]
check("nested: block [22] has 2 data sub-tables", len(datas22) == 2,
      f"got {len(datas22)}")
nested22 = datas22[1]
check("nested: main data unchanged (8 rows x 8 cols)",
      len(datas22[0]["rows"]) == 8 and len(datas22[0]["headers"]) == 8)
check("nested: headers from embedded header row",
      [h["name"] for h in nested22["headers"]] ==
      ["电压等级(kV)", "20~35", "66~110", "220~500"],
      f"got {[h['name'] for h in nested22['headers']]}")
check("nested: 7 data rows", len(nested22["rows"]) == 7,
      f"got {len(nested22['rows'])}")
check("nested: row_range [11, 19)", nested22["row_range"] == [11, 19],
      f"got {nested22['row_range']}")
r0 = nested22["rows"][0]
check("nested: row0 油浸纸 20~35 == 0.007",
      r0["cells"]["电压等级(kV)"]["value"] == "油浸纸"
      and r0["cells"]["20~35"]["value"] == 0.007,
      f"got {r0['cells']}")
check("nested: row0 220~500 == 0.005",
      r0["cells"]["220~500"]["value"] == 0.005)
kvs22 = kv_subs(10)
kv_keys22 = [p["key"] for p in kvs22[0]["pairs"]]
check("nested: kv keeps 5 legitimate pairs",
      kv_keys22 == ["规程要求", "其他", "试验环境", "试验人员", "试验日期"],
      f"got {kv_keys22}")
check("nested: kv row_range spans carved rows",
      kvs22[0]["row_range"] == [10, 23], f"got {kvs22[0]['row_range']}")
check("nested: no fake pairs from embedded grid",
      all(k not in kv_keys22
          for k in ("66~110", "0.007", "油浸纸", "电压等级(kV)")))

# Synthetic: nested grid inside a data segment
NESTED_HTML = """<table>
<tr><td colspan="5">5.试验项目</td></tr>
<tr><td>项目</td><td>数值</td><td>单位</td><td>结果</td><td>备注</td></tr>
<tr><td>试验A</td><td>1.0</td><td>V</td><td>合格</td><td></td></tr>
<tr><td colspan="2">规程要求</td><td colspan="3">1)数值不应大于下表:</td></tr>
<tr><td>类别</td><td>一级</td><td>二级</td><td colspan="2">三级</td></tr>
<tr><td>甲类</td><td>0.1</td><td>0.2</td><td colspan="2">0.3</td></tr>
<tr><td>乙类</td><td>0.4</td><td>0.5</td><td colspan="2">0.6</td></tr>
<tr><td colspan="5">2)其他要求</td></tr>
</table>"""
subs_n = decompose_table_html(NESTED_HTML)
datas_n = [s for s in subs_n if s["kind"] == "data"]
kvs_n = [s for s in subs_n if s["kind"] == "key_value"]
check("synthetic: main + nested data sub-tables",
      len(datas_n) == 2 and len(datas_n[0]["rows"]) == 1,
      f"got {[(s['kind'], s['row_range']) for s in subs_n]}")
check("synthetic: nested headers",
      [h["name"] for h in datas_n[1]["headers"]] ==
      ["类别", "一级", "二级", "三级"])
check("synthetic: nested rows",
      [(r["cells"]["类别"]["value"], r["cells"]["三级"]["value"])
       for r in datas_n[1]["rows"]] == [("甲类", 0.3), ("乙类", 0.6)])
check("synthetic: kv keeps intro pair only",
      len(kvs_n) == 1 and [p["key"] for p in kvs_n[0]["pairs"]] == ["规程要求"],
      f"got {kvs_n}")

# False positive: 4-cell kv rows [key, val, key, val] are NOT a table
KV4_HTML = """<table>
<tr><td colspan="4">1.设备参数</td></tr>
<tr><td>额定容量</td><td>50000</td><td>额定电压</td><td>110</td></tr>
<tr><td>频率</td><td>50</td><td>相数</td><td>3</td></tr>
<tr><td>重量</td><td>120</td><td>高度</td><td>2500</td></tr>
</table>"""
subs_k4 = decompose_table_html(KV4_HTML)
check("kv 4-cell rows: no data sub-table",
      len(subs_k4) == 1 and subs_k4[0]["kind"] == "key_value",
      f"got {[(s['kind'], s['row_range']) for s in subs_k4]}")
check("kv 4-cell rows: 6 pairs",
      len(subs_k4[0]["pairs"]) == 6, f"got {len(subs_k4[0]['pairs'])}")

# Short run (2 rows) is not a table
SHORT_HTML = """<table>
<tr><td colspan="5">1.参数</td></tr>
<tr><td>项目</td><td>数值</td><td>单位</td><td>结果</td><td>备注</td></tr>
<tr><td>试验A</td><td>1.0</td><td>V</td><td>合格</td><td></td></tr>
<tr><td>类别</td><td>一级</td><td>二级</td><td colspan="2">三级</td></tr>
<tr><td>甲类</td><td>0.1</td><td>0.2</td><td colspan="2">0.3</td></tr>
</table>"""
subs_s = decompose_table_html(SHORT_HTML)
datas_s = [s for s in subs_s if s["kind"] == "data"]
kvs_s = [s for s in subs_s if s["kind"] == "key_value"]
check("short run: only the main data sub-table",
      len(datas_s) == 1 and len(datas_s[0]["rows"]) == 1,
      f"got {[(s['kind'], s['row_range']) for s in subs_s]}")
check("short run: 2-row grid stays kv (4 pairs)",
      len(kvs_s) == 1 and len(kvs_s[0]["pairs"]) == 4,
      f"got {kvs_s}")

# Nested grid inside a pure key-value segment (n_header == 0): the kv row
# above the grid must not be swallowed as its header.
NESTED_KV_HTML = """<table>
<tr><td colspan="4">1.规程要求</td></tr>
<tr><td>要求1</td><td>0.5</td><td>要求2</td><td>1.0</td></tr>
<tr><td>类别</td><td>一级</td><td>二级</td><td>三级</td></tr>
<tr><td>甲类</td><td>0.1</td><td>0.2</td><td>0.3</td></tr>
<tr><td>乙类</td><td>0.4</td><td>0.5</td><td>0.6</td></tr>
</table>"""
subs_nk = decompose_table_html(NESTED_KV_HTML)
datas_nk = [s for s in subs_nk if s["kind"] == "data"]
kvs_nk = [s for s in subs_nk if s["kind"] == "key_value"]
check("kv-segment nested: data sub-table carved out",
      len(datas_nk) == 1 and len(datas_nk[0]["rows"]) == 2
      and datas_nk[0]["row_range"] == [2, 5],
      f"got {[(s['kind'], s['row_range']) for s in subs_nk]}")
check("kv-segment nested: kv keeps row-1 pairs",
      len(kvs_nk) == 1
      and [p["key"] for p in kvs_nk[0]["pairs"]] == ["要求1", "要求2"],
      f"got {kvs_nk}")

# ── Full table grid (extract_table_grid) ────────────────────────
print("\nfull table grid (extract_table_grid)")

GRID_HTML = """<table>
<tr><td colspan="3">1.测试表</td></tr>
<tr><td>项目</td><td>数值(Ω)</td><td>备注</td></tr>
<tr><td rowspan="2">A相</td><td>1.2</td><td>ok</td></tr>
<tr><td>1.3</td><td>ok2</td></tr>
<tr><td>试验人员</td><td colspan="2">张三</td></tr>
</table>"""
g = extract_table_grid(GRID_HTML)
check("grid columns from header",
      [c["name"] for c in g["columns"]] == ["项目", "数值(Ω)", "备注"],
      f"got {[c['name'] for c in g['columns']]}")
check("grid column unit", g["columns"][1]["unit"] == "Ω")
check("grid has all 5 rows", len(g["rows"]) == 5, f"got {len(g['rows'])}")
check("grid row kinds",
      [r["kind"] for r in g["rows"]] == ["title", "header", "data", "data",
                                         "label"],
      f"got {[r['kind'] for r in g['rows']]}")
check("grid title row", g["rows"][0]["cells"]["项目"]["value"] == "1.测试表")
check("grid rowspan fill: A相 on row 3",
      g["rows"][3]["cells"]["项目"]["value"] == "A相",
      f"got {g['rows'][3]['cells']}")
check("grid data value typed + unit",
      g["rows"][2]["cells"]["数值(Ω)"]
      == {"raw": "1.2", "value": 1.2, "unit": "Ω"},
      f"got {g['rows'][2]['cells']['数值(Ω)']}")
check("grid label row colspan cell",
      g["rows"][4]["cells"]["数值(Ω)"]["value"] == "张三",
      f"got {g['rows'][4]['cells']}")

gp = extract_table_grid(GRID_HTML, page_of_row=lambda r: 1 if r < 3 else 2)
check("grid page annotation",
      [r["page"] for r in gp["rows"]] == [1, 1, 1, 2, 2])
check("grid no page without callback",
      all("page" not in r for r in g["rows"]))

# kv-only table: no data segment -> col_<i> fallback columns
KV_GRID_HTML = """<table>
<tr><td colspan="2">2.参数</td></tr>
<tr><td>容量(kVA)</td><td>50000</td></tr>
<tr><td>型号</td><td>ABC-110</td></tr>
</table>"""
gk = extract_table_grid(KV_GRID_HTML)
check("kv grid fallback columns",
      [c["name"] for c in gk["columns"]] == ["col_0", "col_1"],
      f"got {[c['name'] for c in gk['columns']]}")
check("kv grid kinds",
      [r["kind"] for r in gk["rows"]] == ["title", "label", "label"],
      f"got {[r['kind'] for r in gk['rows']]}")
check("kv grid value typed",
      gk["rows"][1]["cells"]["col_1"] == {"raw": "50000", "value": 50000})

# Luokou regression: grid covers every row; data rows == sub-table rows
for idx, t in enumerate(TABLES):
    g = extract_table_grid(t["content"])
    n_tr = len(BeautifulSoup(t["content"], "html.parser").find_all("tr"))
    check(f"block {t['block_index']} grid rows == tr count ({n_tr})",
          len(g["rows"]) == n_tr, f"got {len(g['rows'])}")
    d = data_sub(idx)
    gdata = [r for r in g["rows"] if r["kind"] == "data"]
    if d is None:
        check(f"block {t['block_index']} grid has no data rows", not gdata)
    else:
        check(f"block {t['block_index']} grid data rows == sub-table rows",
              [r["row_index"] for r in gdata]
              == [r["row_index"] for r in d["rows"]]
              and all(a["cells"] == b["cells"]
                      for a, b in zip(gdata, d["rows"])))
    n_title = sum(1 for r in g["rows"] if r["kind"] == "title")
    exp_title = 0 if t["block_index"] == [5] else 1
    check(f"block {t['block_index']} grid title rows == {exp_title}",
          n_title == exp_title, f"got {n_title}")

# ── Edge cases ──────────────────────────────────────────────────
print("\nedge cases")

check("empty html -> no sub-tables", decompose_table_html("") == [])
check("whitespace html -> no sub-tables", decompose_table_html("  ") == [])
check("empty table -> no sub-tables",
      decompose_table_html("<table></table>") == [])
check("non-table html -> no sub-tables",
      decompose_table_html("<p>hello</p>") == [])
a = decompose_table_html(t3["content"])
b = decompose_table_html(t3["content"])
check("idempotent", a == b)
check("empty html -> empty grid",
      extract_table_grid("") == {"columns": [], "rows": []})
check("whitespace html -> empty grid",
      extract_table_grid("  ") == {"columns": [], "rows": []})
check("empty table -> empty grid",
      extract_table_grid("<table></table>") == {"columns": [], "rows": []})
ga = extract_table_grid(t3["content"])
gb = extract_table_grid(t3["content"])
check("grid idempotent", ga == gb)

# ── Summary ─────────────────────────────────────────────────────
print(f"\n{'=' * 50}\n{PASS} passed, {FAIL} failed")


def test_script_checks_passed():
    """The checks above run at import; surface any failure to pytest."""
    assert FAIL == 0, f"{FAIL} check(s) failed - see the printed output above"


if __name__ == "__main__":
    sys.exit(1 if FAIL else 0)
