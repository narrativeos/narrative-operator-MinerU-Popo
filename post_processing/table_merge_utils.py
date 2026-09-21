import json
from bs4 import BeautifulSoup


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


def calculate_row_columns(row):
    return sum(int(cell.get("colspan", 1)) for cell in row.find_all(["td", "th"]))


def calculate_visual_columns(row):
    return len(row.find_all(["td", "th"]))


def check_row_columns_match(row1, row2):
    cells1 = row1.find_all(["td", "th"])
    cells2 = row2.find_all(["td", "th"])
    if len(cells1) != len(cells2):
        return False
    for cell1, cell2 in zip(cells1, cells2):
        if int(cell1.get("colspan", 1)) != int(cell2.get("colspan", 1)):
            return False
    return True


def adjust_table_rows_colspan(rows, start_idx, end_idx,
                              reference_structure, reference_visual_cols,
                              target_cols, current_cols, reference_row):
    reference_row_copy = BeautifulSoup(str(reference_row), "html.parser").find(["tr"])

    for i in range(start_idx, end_idx):
        row = rows[i]
        cells = row.find_all(["td", "th"])
        if not cells:
            continue

        current_row_cols = calculate_row_columns(row)
        if current_row_cols >= target_cols:
            continue

        if calculate_visual_columns(row) == reference_visual_cols and check_row_columns_match(row, reference_row_copy):
            if len(cells) <= len(reference_structure):
                for j, cell in enumerate(cells):
                    if j < len(reference_structure) and reference_structure[j] > 1:
                        cell["colspan"] = str(reference_structure[j])
        else:
            last_cell = cells[-1]
            current_last_span = int(last_cell.get("colspan", 1))
            last_cell["colspan"] = str(current_last_span + (target_cols - current_cols))


def detect_table_headers(soup1, soup2, max_header_rows=5):
    rows1 = soup1.find_all("tr")
    rows2 = soup2.find_all("tr")
    min_rows = min(len(rows1), len(rows2), max_header_rows)
    header_rows = 0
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
                text1 = "".join(cell1.get_text().split())
                text2 = "".join(cell2.get_text().split())
                if colspan1 != colspan2 or rowspan1 != rowspan2 or text1 != text2:
                    structure_match = False
                    break
        if structure_match:
            header_rows += 1
            header_texts.append([cell.get_text(strip=True) for cell in cells1])
        else:
            break
    return header_rows, header_rows > 0, header_texts


def get_visual_last_row_cells(soup):
    rows = soup.find_all("tr")
    if not rows:
        return []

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

    if last_row_idx not in occupied or not occupied[last_row_idx]:
        return []

    sorted_cols = sorted(occupied[last_row_idx].keys())
    seen_cells = set()
    result = []
    for col_idx in sorted_cols:
        cell, origin_row_idx = occupied[last_row_idx][col_idx]
        cell_id = id(cell)
        if cell_id not in seen_cells:
            seen_cells.add(cell_id)
            result.append((cell, origin_row_idx))
    return result


def merge_row_cells_by_cell_list(visual_last_row_cells, first_data_row2, cell_list, total_rows1):
    cells2 = first_data_row2.find_all(["td", "th"])
    max_idx = min(len(visual_last_row_cells), len(cells2), len(cell_list))
    last_row_idx = total_rows1 - 1
    cells_to_remove = []

    for i in range(max_idx):
        if cell_list[i] != 1:
            continue

        c1, origin_row_idx = visual_last_row_cells[i]
        c2 = cells2[i]
        text1 = c1.get_text(" ", strip=True)
        text2 = c2.get_text(" ", strip=True)
        merged_text = "".join(part for part in [text1, text2] if part)

        for child in list(c1.contents):
            child.extract()
        if merged_text:
            c1.string = merged_text

        c2_rowspan = int(c2.get("rowspan", 1))
        if origin_row_idx < last_row_idx:
            current_rowspan = int(c1.get("rowspan", 1))
            c1["rowspan"] = str(current_rowspan + c2_rowspan)
            cells_to_remove.append(c2)
        elif c2_rowspan > 1:
            c1["rowspan"] = str(c2_rowspan)
            cells_to_remove.append(c2)
        else:
            for child in list(c2.contents):
                child.extract()

    for cell in cells_to_remove:
        cell.decompose()

    cells2_remaining = first_data_row2.find_all(["td", "th"])
    if len(cells2_remaining) == 0:
        return True
    if all(not c.get_text(strip=True) for c in cells2_remaining):
        return True
    return False


def _validate_merged_html(merged_html, previous_html):
    """Post-merge sanity check.

    The merge must never lose rows from table1: if the LLM misjudged two
    different tables as one, the worst structural outcome is a corrupted
    grid (data preserved), but a merge that drops table1 rows is strictly
    worse than keeping table1 intact. Returns (ok, reason).
    """
    merged_rows = len(BeautifulSoup(merged_html, "html.parser").find_all("tr"))
    previous_rows = len(BeautifulSoup(previous_html, "html.parser").find_all("tr"))
    if merged_rows < previous_rows:
        return False, "merged table lost {} row(s) from table1".format(previous_rows - merged_rows)
    return True, ""


def merge_table_html(previous_html, current_html, cell_list):
    """Merge two cross-page table HTML fragments using Magic-PDF style semantic merge."""
    soup1 = BeautifulSoup(previous_html, "html.parser")
    soup2 = BeautifulSoup(current_html, "html.parser")

    rows1 = soup1.find_all("tr")
    rows2 = soup2.find_all("tr")
    if not rows1 or not rows2:
        return previous_html

    tbody1 = soup1.find("tbody") or soup1.find("table")
    tbody2 = soup2.find("tbody") or soup2.find("table")
    if not tbody1 or not tbody2:
        return previous_html

    header_count, _, _ = detect_table_headers(soup1, soup2)
    last_row1 = rows1[-1]
    first_data_row2 = rows2[header_count] if header_count < len(rows2) else None
    skip_first_data_row = False

    if rows1 and rows2 and header_count < len(rows2):
        visual_last_row_cells = get_visual_last_row_cells(soup1)
        table_cols1 = calculate_table_total_columns(soup1)
        table_cols2 = calculate_table_total_columns(soup2)

        # NOTE: reference_row must be the same row that reference_structure /
        # reference_visual_cols are derived from, otherwise rows matching one
        # pattern get the other pattern's colspans applied (breaking the grid).
        if table_cols1 >= table_cols2 and first_data_row2 is not None:
            reference_structure = [int(cell.get("colspan", 1)) for cell in last_row1.find_all(["td", "th"])]
            reference_visual_cols = calculate_visual_columns(last_row1)
            adjust_table_rows_colspan(
                rows2, header_count, len(rows2),
                reference_structure, reference_visual_cols,
                table_cols1, table_cols2, last_row1
            )
        elif first_data_row2 is not None:
            reference_structure = [int(cell.get("colspan", 1)) for cell in first_data_row2.find_all(["td", "th"])]
            reference_visual_cols = calculate_visual_columns(first_data_row2)
            adjust_table_rows_colspan(
                rows1, 0, len(rows1),
                reference_structure, reference_visual_cols,
                table_cols2, table_cols1, first_data_row2
            )

        if first_data_row2 is not None and isinstance(cell_list, list):
            skip_first_data_row = merge_row_cells_by_cell_list(
                visual_last_row_cells,
                first_data_row2,
                cell_list,
                len(rows1),
            )

    start_idx = header_count + 1 if skip_first_data_row else header_count
    for row in rows2[start_idx:]:
        row.extract()
        tbody1.append(row)

    merged_html = str(soup1)
    ok, reason = _validate_merged_html(merged_html, previous_html)
    if not ok:
        print(f"[table_merge] post-merge validation failed ({reason}); falling back to table1 only")
        return previous_html
    return merged_html


def _collect_block_ids(*elements):
    """Collect block_id(s) from elements, deduplicated, order preserved."""
    merged_src_ids = []
    for element in elements:
        for src_field in ("block_id", "block_ids"):
            val = element.get(src_field)
            if isinstance(val, list):
                merged_src_ids.extend(val)
            elif val:
                merged_src_ids.append(val)
    return list(dict.fromkeys(merged_src_ids))


def _row_text(html, row_idx):
    """Text of the row at ``row_idx`` (0-based), or '' when out of range."""
    rows = BeautifulSoup(html, "html.parser").find_all("tr")
    if row_idx < 0 or row_idx >= len(rows):
        return ""
    return rows[row_idx].get_text(" ", strip=True)


def merge_cross_page_tables(elements):
    """Merge cross-page table chains into single elements.

    Table blocks linked via ``table_merge`` (set by the merge-detection
    stage) are merged transitively: a chain of tables where each page's
    table continues on the next page collapses into one element whose
    content is the sequentially merged HTML. Merging proceeds left-to-
    right in document order so that each pair's ``cell_list`` (cross-page
    rowspan coordinates) is applied between the correct two fragments.
    """
    id_to_element = {element["id"]: element for element in elements if "id" in element}
    index_of = {id(element): idx for idx, element in enumerate(elements)}

    # Build undirected merge links between table elements
    links = {}
    for element in elements:
        if element.get("type") != "table":
            continue
        partner = id_to_element.get(element.get("table_merge", -1))
        if partner is None or partner.get("type") != "table":
            continue
        a, b = sorted((element["id"], partner["id"]))
        links.setdefault(a, set()).add(b)
        links.setdefault(b, set()).add(a)

    # Connected components (each one is a cross-page merge chain)
    visited = set()
    consumed_ids = set()
    for start_id in sorted(links):
        if start_id in visited:
            continue
        component = []
        stack = [start_id]
        while stack:
            current = stack.pop()
            if current in visited:
                continue
            visited.add(current)
            component.append(id_to_element[current])
            stack.extend(links[current] - visited)
        if len(component) < 2:
            continue

        # Merge left-to-right in document order (page, then original position)
        component.sort(key=lambda e: (e.get("page", 0), index_of[id(e)]))
        base = component[0]
        base["merged_locations"] = [{"bbox": base["bbox"], "page": base["page"]}]
        base["merged_block_index"] = [base["id"]]
        # Row offset of each fragment in the merged content: fragment i's
        # rows start at merged_row_offsets[i].  Used for row-level page
        # tracing (e.g. table sub-table decomposition).
        base["merged_row_offsets"] = [0]
        src_id_elements = [base]

        # The cell_list for pair (tail, other) is stored on the earlier block
        # of the pair (inference writes it to both sides, but a middle block's
        # value is overwritten by its *next* pair), so track the chain tail.
        tail = base
        for other in component[1:]:
            cell_list = tail.get("cell_list") or other.get("cell_list") or []
            prev_content = base.get("content", "")
            prev_rows = len(BeautifulSoup(prev_content, "html.parser").find_all("tr"))
            prev_tail_text = _row_text(prev_content, prev_rows - 1)
            base["content"] = merge_table_html(
                prev_content, other.get("content", ""), cell_list
            )
            tail = other
            base["merged_locations"].append({"bbox": other["bbox"], "page": other["page"]})
            base["merged_block_index"].append(other["id"])
            # Fragment start row: when other's first data row was merged
            # into the previous tail row (its text changed), the fragment's
            # content begins at that tail row; otherwise its rows start
            # right after it.
            if prev_rows and _row_text(base["content"], prev_rows - 1) != prev_tail_text:
                base["merged_row_offsets"].append(prev_rows - 1)
            else:
                base["merged_row_offsets"].append(prev_rows)
            src_id_elements.append(other)
            consumed_ids.add(other["id"])

            # Point any image/caption links at the consumed block to the survivor
            for element in elements:
                if element.get("image") == other["id"]:
                    element["image"] = base["id"]

        # Merge MinerU block ids for full traceability
        merged_src_ids = _collect_block_ids(*src_id_elements)
        if merged_src_ids:
            base["merged_block_ids"] = merged_src_ids

    # Defensive anchor cleanup (backported from upstream PR #10): a table's
    # ``image`` anchor must never point at itself or at a table
    # caption/footnote.  Such anchors (VLM mis-assignment) would make the
    # tree builder nest the table under its own caption — a cycle that
    # drops both components from the output.
    for element in elements:
        if element.get("type") != "table" or element.get("id") in consumed_ids:
            continue
        anchor_id = element.get("image", -1)
        if anchor_id == element["id"]:
            element["image"] = -1
            continue
        anchor = id_to_element.get(anchor_id)
        if anchor is not None and anchor.get("type") in ("table_caption", "table_footnote"):
            element["image"] = -1

    return [element for element in elements if element.get("id") not in consumed_ids]
