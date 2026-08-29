import re
import ast
import unicodedata
from bs4 import BeautifulSoup


def full_to_half(text):
    if not text:
        return ""
    return unicodedata.normalize('NFKC', text)

def is_hyphen_at_line_end(line):
    return bool(re.search(r'[A-Za-z]+-\s*$', line))

def calculate_row_columns(row):
    cells = row.find_all(["td", "th"])
    column_count = 0
    for cell in cells:
        colspan = int(cell.get("colspan", 1))
        column_count += colspan
    return column_count

def calculate_visual_columns(row):
    cells = row.find_all(["td", "th"])
    return len(cells)

def calculate_table_total_columns(soup):
    rows = soup.find_all("tr")
    if not rows:
        return 0
    max_cols = 0
    occupied = {}
    for row_idx, row in enumerate(rows):
        col_idx = 0
        cells = row.find_all(["td", "th"])
        if row_idx not in occupied:
            occupied[row_idx] = {}
        for cell in cells:
            while col_idx in occupied[row_idx]:
                col_idx += 1
            colspan = int(cell.get("colspan", 1))
            rowspan = int(cell.get("rowspan", 1))
            for r in range(row_idx, row_idx + rowspan):
                if r not in occupied:
                    occupied[r] = {}
                for c in range(col_idx, col_idx + colspan):
                    occupied[r][c] = True
            col_idx += colspan
            max_cols = max(max_cols, col_idx)
    return max_cols

def detect_table_headers(soup1, soup2, max_header_rows=5):
    rows1 = soup1.find_all("tr")
    rows2 = soup2.find_all("tr")
    min_rows = min(len(rows1), len(rows2), max_header_rows)
    header_rows = 0
    headers_match = True
    header_texts = []
    for i in range(min_rows):
        cells1 = rows1[i].find_all(["td", "th"])
        cells2 = rows2[i].find_all(["td", "th"])
        structure_match = True
        if len(cells1) != len(cells2):
            structure_match = False
        else:
            for cell1, cell2 in zip(cells1, cells2):
                colspan1 = int(cell1.get("colspan", 1))
                rowspan1 = int(cell1.get("rowspan", 1))
                colspan2 = int(cell2.get("colspan", 1))
                rowspan2 = int(cell2.get("rowspan", 1))
                text1 = ''.join(full_to_half(cell1.get_text()).split())
                text2 = ''.join(full_to_half(cell2.get_text()).split())
                if colspan1 != colspan2 or rowspan1 != rowspan2 or text1 != text2:
                    structure_match = False
                    break
        if structure_match:
            header_rows += 1
            row_texts = [full_to_half(cell.get_text().strip()) for cell in cells1]
            header_texts.append(row_texts)
        else:
            headers_match = header_rows > 0
            break
    if header_rows == 0:
        headers_match = False
    return header_rows, headers_match, header_texts

def get_visual_last_row_cells_content_with_span_info(soup):
    rows = soup.find_all("tr")
    if not rows:
        return []
    total_cols = calculate_table_total_columns(soup)
    last_row_idx = len(rows) - 1
    occupied = {}
    for row_idx, row in enumerate(rows):
        col_idx = 0
        cells = row.find_all(["td", "th"])
        if row_idx not in occupied:
            occupied[row_idx] = {}
        for cell in cells:
            while col_idx in occupied[row_idx]:
                col_idx += 1
            colspan = int(cell.get("colspan", 1))
            rowspan = int(cell.get("rowspan", 1))
            for r in range(row_idx, row_idx + rowspan):
                if r not in occupied:
                    occupied[r] = {}
                for c in range(col_idx, col_idx + colspan):
                    occupied[r][c] = (cell, row_idx)
            col_idx += colspan
    final_result = []
    for curr_r_idx in range(last_row_idx, max(-1, last_row_idx - 5), -1):
        if curr_r_idx not in occupied:
            continue
        last_row_positions = occupied[curr_r_idx]
        if not last_row_positions:
            continue
        sorted_cols = sorted(last_row_positions.keys())
        seen_cells = set()
        current_row_data = []
        current_colspan_sum = 0
        for col_idx in sorted_cols:
            cell, origin_row_idx = last_row_positions[col_idx]
            cell_id = id(cell)
            if cell_id not in seen_cells:
                seen_cells.add(cell_id)
                colspan = int(cell.get("colspan", 1))
                rowspan = int(cell.get("rowspan", 1))
                text = cell.get_text(strip=True)
                current_colspan_sum += colspan
                span_parts = []
                if rowspan > 1:
                    span_parts.append("rowspan={}".format(rowspan))
                if colspan > 1:
                    span_parts.append("colspan={}".format(colspan))
                if span_parts:
                    current_row_data.append("{}, {}".format(','.join(span_parts), text))
                else:
                    current_row_data.append("{}".format(text))
        if current_row_data:
            final_result.append(current_row_data)
        cell_count = len(current_row_data)
        is_full_width_line = (cell_count == 1 and current_colspan_sum >= total_cols)
        if not is_full_width_line:
            break
    return final_result[::-1]

def get_table_first_data_row_cells_with_span_info(table_soup, header_rows):
    if table_soup is None:
        return []
    rows = table_soup.find_all("tr")
    if not rows:
        return []
    total_cols = calculate_table_total_columns(table_soup)
    occupied = {}
    for row_idx, row in enumerate(rows):
        col_idx = 0
        cells = row.find_all(["td", "th"])
        if row_idx not in occupied:
            occupied[row_idx] = {}
        for cell in cells:
            while col_idx in occupied[row_idx]:
                col_idx += 1
            colspan = int(cell.get("colspan", 1))
            rowspan = int(cell.get("rowspan", 1))
            for r in range(row_idx, row_idx + rowspan):
                if r not in occupied:
                    occupied[r] = {}
                for c in range(col_idx, col_idx + colspan):
                    occupied[r][c] = (cell, row_idx)
            col_idx += colspan
    start_idx = header_rows if header_rows < len(rows) else len(rows) - 1
    final_result = []
    for curr_r_idx in range(start_idx, min(start_idx + 5, len(rows))):
        if curr_r_idx not in occupied:
            continue
        row_positions = occupied[curr_r_idx]
        if not row_positions:
            continue
        sorted_cols = sorted(row_positions.keys())
        seen_cells = set()
        current_row = []
        current_colspan_sum = 0
        for col_idx in sorted_cols:
            cell, origin_row_idx = row_positions[col_idx]
            cell_id = id(cell)
            if cell_id not in seen_cells:
                seen_cells.add(cell_id)
                colspan = int(cell.get("colspan", 1))
                rowspan = int(cell.get("rowspan", 1))
                current_colspan_sum += colspan
                text = full_to_half(cell.get_text(strip=True))
                span_parts = []
                if rowspan > 1:
                    span_parts.append("rowspan={}".format(rowspan))
                if colspan > 1:
                    span_parts.append("colspan={}".format(colspan))
                if span_parts:
                    current_row.append("{}, {}".format(','.join(span_parts), text))
                else:
                    current_row.append("{}".format(text))
        if current_row:
            final_result.append(current_row)
        cell_count = len(current_row)
        is_full_width_line = (cell_count == 1 and current_colspan_sum >= total_cols)
        if not is_full_width_line:
            break
    return final_result

def build_table_occupied_matrix(soup):
    rows = soup.find_all("tr")
    if not rows:
        return {}
    occupied = {}
    row_effective_cols = {}
    for row_idx, row in enumerate(rows):
        col_idx = 0
        cells = row.find_all(["td", "th"])
        if row_idx not in occupied:
            occupied[row_idx] = {}
        for cell in cells:
            while col_idx in occupied[row_idx]:
                col_idx += 1
            colspan = int(cell.get("colspan", 1))
            rowspan = int(cell.get("rowspan", 1))
            for r in range(row_idx, row_idx + rowspan):
                if r not in occupied:
                    occupied[r] = {}
                for c in range(col_idx, col_idx + colspan):
                    occupied[r][c] = True
            col_idx += colspan
        if occupied[row_idx]:
            row_effective_cols[row_idx] = max(occupied[row_idx].keys()) + 1
        else:
            row_effective_cols[row_idx] = 0
    return row_effective_cols

def calculate_row_effective_columns(soup, row_idx):
    row_effective_cols = build_table_occupied_matrix(soup)
    return row_effective_cols.get(row_idx, 0)

def is_c1a_candidate(soup1, soup2, header_rows2=0, grid_tolerance=5):
    """Heuristic for C1a (row-group boundary split) candidate mining.

    A pair is a C1a candidate when:
      (1) table1 has no cross-page cells: every rowspan is fully consumed
          within table1;
      (2) table2's first data row starts a new row group: it contains a
          cell with rowspan > 1;
      (3) the boundary rows belong to the same grid: the effective column
          counts of table1's last row and table2's first data row differ by
          at most grid_tolerance (MinerU cross-page colspans are irregular,
          so compare grid widths, not visual cell counts; the tolerance is
          deliberately loose because this is a candidate filter, not a
          decision — candidates still go through LLM + human review);
      (4) table2's first data row is not a continuation row: an empty cell
          aligned with a non-empty cell of table1's last row indicates a C2
          rowspan continuation (e.g. Luokou p2->p3 高压侧), not a C1a
          row-group boundary.

    Candidates still need strong-LLM pre-annotation + human review before
    becoming training samples (see docs/table_merge_followup_training.md §4.3).
    """
    rows1 = soup1.find_all("tr")
    if not rows1:
        return False
    # (1) no unconsumed rowspan in table1
    for r, row in enumerate(rows1):
        for cell in row.find_all(["td", "th"]):
            if r + int(cell.get("rowspan", 1) or 1) > len(rows1):
                return False
    rows2 = soup2.find_all("tr")
    if not rows2 or header_rows2 >= len(rows2):
        return False
    first_row2 = rows2[header_rows2]
    cells2 = first_row2.find_all(["td", "th"])
    # (2) first data row of table2 opens a new row group
    if not any(int(c.get("rowspan", 1) or 1) > 1 for c in cells2):
        return False
    # (3) boundary rows share the same grid width (within tolerance)
    eff1 = calculate_row_effective_columns(soup1, len(rows1) - 1)
    eff2 = calculate_row_effective_columns(soup2, header_rows2)
    if abs(eff1 - eff2) > grid_tolerance:
        return False
    # (4) no empty continuation cell aligned with a non-empty last-row cell
    cells1 = rows1[-1].find_all(["td", "th"])
    for c1, c2 in zip(cells1, cells2):
        if not c2.get_text(strip=True) and c1.get_text(strip=True):
            return False
    return True

def count_visual_last_row_cells(soup):
    """Number of visual cells in the last row of the table.

    Counts distinct cells occupying the last row, including cells extended
    into it by rowspan. Matches the annotation spec: the cell_list length
    equals the number of visual cells in table1's last row
    (docs/table_merge_followup_training.md §3.2).
    """
    rows = soup.find_all("tr")
    if not rows:
        return 0
    last_row_idx = len(rows) - 1
    occupied = {}
    for row_idx, row in enumerate(rows):
        col_idx = 0
        for cell in row.find_all(["td", "th"]):
            while col_idx in occupied.get(row_idx, {}):
                col_idx += 1
            colspan = int(cell.get("colspan", 1) or 1)
            rowspan = int(cell.get("rowspan", 1) or 1)
            for r in range(row_idx, row_idx + rowspan):
                if r not in occupied:
                    occupied[r] = {}
                for c in range(col_idx, col_idx + colspan):
                    occupied[r][c] = id(cell)
            col_idx += colspan
    return len(set(occupied.get(last_row_idx, {}).values()))

def c1a_fallback_cell_list(soup1, soup2, header_rows2=0, grid_tolerance=5):
    """All-zero cell_list for a strong C1a candidate pair, else None.

    Rule-level fallback for the known C1a misjudgment pattern (Luokou
    p6->p7): when the model rejects a pair that is structurally a row-group
    boundary split (no cell cut across the page break), the all-zero merge
    is safe — pure row concatenation, no cell text concatenation, no rowspan
    extension.

    Returns a list of 0s whose length equals the number of visual cells in
    table1's last row (annotation spec, docs/table_merge_followup_training.md
    §3.2), or None when the pair is not a strong C1a candidate
    (see is_c1a_candidate).
    """
    if not is_c1a_candidate(soup1, soup2, header_rows2, grid_tolerance):
        return None
    n = count_visual_last_row_cells(soup1)
    if n <= 0:
        return None
    return [0] * n


# ============================================================
# Table-merge prompt / response — SINGLE SOURCE OF TRUTH
#
# These two functions are the canonical definition of the table-merge
# task I/O. BOTH inference (post_processing/inference.py) and retraining
# data generation (data_engine/table_merge_retrain/build_samples.py) must
# call these, so that training and inference prompts are byte-identical.
# Do not duplicate the template elsewhere.
#
# Background: docs/table_merge_followup_training.md §4.5 (the online model
# works in this text-only markdown + bare-list format, NOT the legacy
# token batch format).
# ============================================================

def build_table_merge_prompt(upper_row_ss, lower_row_ss,
                             caption1="", caption2="",
                             col_count1=0, col_count2=0):
    """Build the cross-page table-merge prompt (text-only, single pair).

    This is the exact prompt the Popo model receives at inference
    (post_processing/inference.py::add_table_merge delegates here). The
    boundary row data (``upper_row_ss`` / ``lower_row_ss``) is produced by
    :func:`get_visual_last_row_cells_content_with_span_info` and
    :func:`get_table_first_data_row_cells_with_span_info`.
    """
    return f"""
## Table 1 (Previous Page - Last Table)

**Caption:** {caption1}
**Column Count:** {col_count1}
**Last Row(s) Data:**
{upper_row_ss}

---

## Table 2 (Current Page - First Table)

**Caption:** {caption2}
**Column Count:** {col_count2}
**First Data Row(s):**
{lower_row_ss}

## Judgment Rules
- The column counts above may be unreliable (upstream blocks can be polluted); judge by the boundary row structure (last row of Table 1 vs first data row of Table 2).
- If the boundary row structures clearly do not match and there is no continuous numbering, output [].
- If the first data row of Table 2 is a header row or a full-width section title, the two fragments are different tables; output [].
- If the two fragments are the same table split exactly at a row or row-group boundary (no cell is cut across the page break), output a list of all 0s. An all-zero list means MERGE, not rejection.
- Output a list whose length equals the number of visual cells in the last row of Table 1 (including cells extended by rowspan). Use 1 for cells that must be semantically merged (hyphenation, split phrase/number, rowspan continuation), 0 for independent row contents.
"""


def format_cell_list_response(cell_list):
    """Format a ground-truth cell_list as the model's expected bare-list output.

    Matches the online model's output convention exactly:
      - merge, non-empty  -> "[1, 0, 0, 0]"  (comma + space separated)
      - reject / no merge -> "[]"
    """
    if not cell_list:
        return "[]"
    return "[" + ", ".join(str(int(x)) for x in cell_list) + "]"


def build_table_merge_sample(prompt, cell_list, category=None, doc_id=None, meta=None):
    """Build one text-only SFT sample for the table-merge task.

    Schema (LLaMA-Factory-style ``conversations``, no image — the task is
    text-only at inference, see §4.5)::

        {
          "conversations": [
            {"from": "human", "value": <prompt>},
            {"from": "gpt",   "value": "[0, 0, 0]"}
          ],
          "type": "table_merge",
          "category": "C1a",          # optional
          "doc_id":   "...",          # optional
          "meta":     {...}           # optional (pair, merge, cell_list, ...)
        }
    """
    item = {
        "conversations": [
            {"from": "human", "value": prompt},
            {"from": "gpt", "value": format_cell_list_response(cell_list)},
        ],
        "type": "table_merge",
    }
    if category is not None:
        item["category"] = category
    if doc_id is not None:
        item["doc_id"] = doc_id
    if meta:
        item["meta"] = meta
    return item


def detect_table_headers_visual(soup1, soup2, max_header_rows=5):
    rows1 = soup1.find_all("tr")
    rows2 = soup2.find_all("tr")
    min_rows = min(len(rows1), len(rows2), max_header_rows)
    effective_cols1 = build_table_occupied_matrix(soup1)
    effective_cols2 = build_table_occupied_matrix(soup2)
    header_rows = 0
    headers_match = True
    header_texts = []
    for i in range(min_rows):
        cells1 = rows1[i].find_all(["td", "th"])
        cells2 = rows2[i].find_all(["td", "th"])
        texts1 = [''.join(full_to_half(cell.get_text()).split()) for cell in cells1]
        texts2 = [''.join(full_to_half(cell.get_text()).split()) for cell in cells2]
        effective_cols_match = effective_cols1.get(i, 0) == effective_cols2.get(i, 0)
        if texts1 == texts2 and effective_cols_match:
            header_rows += 1
            row_texts = [full_to_half(cell.get_text().strip()) for cell in cells1]
            header_texts.append(row_texts)
        else:
            headers_match = header_rows > 0
            break
    if header_rows == 0:
        headers_match = False
    return header_rows, headers_match, header_texts

def extract_last_coordinates(response_text):
    ed = response_text.rfind(']')
    if ed == -1:
        return None
    balance = 0
    st = -1
    for i in range(ed, -1, -1):
        char = response_text[i]
        if char == ']':
            balance += 1
        elif char == '[':
            balance -= 1
        if balance == 0:
            st = i
            break
    if st != -1:
        target_str = response_text[st : ed + 1]
        try:
            result = ast.literal_eval(target_str)
            return result
        except Exception as e:
            print("extract_last_coordinates parse error: {}".format(e))
            return None
    return None
