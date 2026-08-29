"""Decompose filled-form tables into typed sub-tables.

A filled-form table (填报型表单) physically combines several logical
sub-tables: a section-title row (full-width single cell such as
"3.绕组连同套管的直流电阻"), key-value segments (label|value pairs,
e.g. equipment parameters), and row-column data segments (a header row
plus record rows, e.g. measurement tables).

This module parses the table HTML, splits it at section-title rows,
classifies each segment, and emits normalized sub-table dicts that are
attached as typed children (``table_data`` / ``table_key_value``) of the
table node in the JSON tree.  The parent table node itself is never
modified — its ``content`` stays the layout-faithful HTML.

Section titles may be multi-level ("3." / "3.1" / "3.1.1"); the extracted
hierarchy is exposed as the table's *own* TOC via ``extract_table_toc``
(attached to the table node's ``toc`` field, independent of the
document-level TOC) and drives the sub-table ``depth`` used for level
assignment.

Sub-table kinds (v1):
  data      横表 / 明细表 (record table):  ``headers`` + ``rows``
  key_value 纵表 / 属性表 (EAV):           ``pairs``
  other     layout rows / plain text / unclassifiable: no child node is
            emitted; the parent table's ``content`` remains the sole
            representation.

Pure functions only — no I/O, no global state.  See
``docs/data_table_spec.md`` for the full schema.
"""

import re
import unicodedata

from bs4 import BeautifulSoup
from page_type_detect import (
    _extract_numbering,
    _discover_numbering_scheme,
)

# Section-title row: full-width single cell starting with "3." / "12、" etc.
SECTION_TITLE_RE = re.compile(r'^\d{1,2}[\.、]\s*\S')
# Multi-level dotted numbering: "3.1 高压侧" / "3.1.1 xxx".  No \b anchor:
# "1.6MVA" must still match (token "1.6") so the guard below can reject it.
MULTI_LEVEL_TITLE_RE = re.compile(r'^\d{1,2}(?:\.\d{1,2})+')
# Guard: a full-width text cell starting with a number (e.g. "1.6MVA以上
# 变压器...") must not be mistaken for a section title.  A multi-level
# title is accepted when the numbering is followed by whitespace or a CJK
# character (Chinese titles often have no space), or the whole title is
# short.
_TITLE_MAX_LEN = 30
_CJK_RE = re.compile(r'[\u4e00-\u9fff]')
# Parenthesized groups in header/key text, e.g. (Ω) / (kVA) / (%)
PAREN_RE = re.compile(r'[（(]([^（）()]+)[)）]')
# Strict numeric cell (avoids float() accepting "nan"/"inf")
_NUM_RE = re.compile(r'^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$')


def full_to_half(text):
    """Normalize full-width characters to half-width (NFKC)."""
    if not text:
        return ""
    return unicodedata.normalize('NFKC', text)


def _is_numeric(text):
    return bool(_NUM_RE.match(text.strip()))


def _visual_rows_with_span(soup):
    """Per-row visual cells (no span expansion): [{'text','colspan','rowspan'}]."""
    rows = []
    for row in soup.find_all('tr'):
        cells = []
        for c in row.find_all(['td', 'th']):
            cells.append({
                'text': full_to_half(c.get_text(strip=True)),
                'colspan': int(c.get('colspan', 1)),
                'rowspan': int(c.get('rowspan', 1)),
            })
        rows.append(cells)
    return rows


def _expand_grid(soup):
    """Occupancy-matrix expansion: rowspan forward-fill, colspan repeat.

    Returns a flat grid: grid[row][col] = cell text (full_to_half applied).
    Same algorithm as table_merge_utils.calculate_table_total_columns.
    """
    rows = soup.find_all('tr')
    occupied = {}
    for row_idx, row in enumerate(rows):
        col_idx = 0
        for cell in row.find_all(['td', 'th']):
            while col_idx in occupied.get(row_idx, {}):
                col_idx += 1
            colspan = int(cell.get('colspan', 1))
            rowspan = int(cell.get('rowspan', 1))
            text = full_to_half(cell.get_text(strip=True))
            for r in range(row_idx, row_idx + rowspan):
                for c in range(col_idx, col_idx + colspan):
                    occupied.setdefault(r, {})[c] = text
            col_idx += colspan
    n_cols = 0
    for r in occupied.values():
        if r:
            n_cols = max(n_cols, max(r.keys()) + 1)


    return [[occupied.get(r, {}).get(c, '') for c in range(n_cols)]
            for r in range(len(rows))]


def _is_section_title_row(cells, total_cols):
    """A section-title row is a single full-width cell matching ^\\d+[.、].

    Multi-level dotted numbering ("3.1 xxx") is accepted with a guard:
    the numbering must be followed by whitespace or a CJK character, or
    the whole title must be short — otherwise a full-width text cell that
    merely starts with a number (e.g. "1.6MVA以上变压器...") would be
    misdetected.
    """
    if len(cells) != 1:
        return False
    if cells[0]['colspan'] < total_cols:
        return False
    text = cells[0]['text']
    m = MULTI_LEVEL_TITLE_RE.match(text)
    if m:
        rest = text[m.end():]
        if rest[:1].isspace() or _CJK_RE.match(rest[:1]):
            return True
        return len(text) <= _TITLE_MAX_LEN
    return bool(SECTION_TITLE_RE.match(text))


def _title_depth(title):
    """Relative depth of a section title from its numbering.

    Dotted numbering: depth = number of components ("3" -> 1, "3.1" -> 2,
    "3.1.1" -> 3).  Non-dotted numbering (e.g. "一、") defaults to 1.
    """
    numbering, sig = _extract_numbering(title)
    if not numbering or not sig:
        return 1
    if sig.startswith('d:'):
        return int(sig[2:])
    return 1


def _split_segments(vrows, total_cols):
    """Split rows into segments at section-title rows.

    Returns [{'title': str, 'depth': int, 'rows': [abs_row_idx, ...]}].
    ``depth`` is the title's numbering depth (1 for "3.", 2 for "3.1");
    the leading segment without a title has depth 0.  Rows before the
    first title row form a segment with title ''.  A title row with no
    following rows is dropped.
    """
    segments = []
    current = {'title': '', 'depth': 0, 'rows': []}
    for i, cells in enumerate(vrows):
        if _is_section_title_row(cells, total_cols):
            if current['rows']:
                segments.append(current)
            title = cells[0]['text']
            current = {'title': title, 'depth': _title_depth(title), 'rows': []}
        else:
            current['rows'].append(i)
    if current['rows']:
        segments.append(current)
    _refine_segment_depths(segments)
    return segments


def _refine_segment_depths(segments):
    """Mixed numbering schemes: refine per-segment depth via
    ``_discover_numbering_scheme`` (same rule as the document-level TOC,
    depth by appearance order of the numbering structures).

    Only applied when the scheme is discoverable (>= 3 numbered titles
    spanning >= 2 structures); otherwise the plain dotted depth stands.
    """
    titled = [s for s in segments if s['title']]
    if len(titled) < 2:
        return
    scheme = _discover_numbering_scheme([s['title'] for s in titled])
    if not scheme:
        return
    for s in titled:
        numbering, _sig = _extract_numbering(s['title'])
        if numbering and numbering in scheme:
            s['depth'] = scheme[numbering]


def _count_header_rows(seg_grid):
    """Leading all-text rows (max 3) form the (possibly multi-row) header."""
    n = 0
    for i, row in enumerate(seg_grid[:3]):
        non_empty = [c for c in row if c.strip()]
        if non_empty and not any(_is_numeric(c) for c in non_empty):
            n = i + 1
        else:
            break
    return n


def _has_numeric_data(data_rows):
    return any(_is_numeric(c) for row in data_rows for c in row)


def _classify_key_value(seg_vrows):
    """key_value: every row has 1-4 visual cells, no rowspan, and at least
    one pair row (2 or 4 cells) whose first cell is a non-numeric label.

    Single-cell rows (full-width text such as "另附:...") are allowed and
    skipped during pairing.
    """
    if not seg_vrows:
        return False
    pair_rows = 0
    for cells in seg_vrows:
        if len(cells) not in (1, 2, 4):
            return False
        if any(c['rowspan'] > 1 for c in cells):
            return False
        if (len(cells) >= 2 and cells[0]['text'].strip()
                and not _is_numeric(cells[0]['text'])):
            pair_rows += 1
    return pair_rows >= 1


def _occupied_cells(soup):
    """Occupancy matrix: occupied[(row, col)] = (cell_tag, origin_row_idx)."""
    rows = soup.find_all('tr')
    occupied = {}
    row_cols = {}
    for row_idx, row in enumerate(rows):
        col_idx = 0
        for cell in row.find_all(['td', 'th']):
            while col_idx in row_cols.get(row_idx, {}):
                col_idx += 1
            colspan = int(cell.get('colspan', 1))
            rowspan = int(cell.get('rowspan', 1))
            for r in range(row_idx, row_idx + rowspan):
                for c in range(col_idx, col_idx + colspan):
                    occupied[(r, c)] = (cell, row_idx)
                    row_cols.setdefault(r, {})[c] = True
            col_idx += colspan
    return occupied


def _logical_columns(occupied, last_header_row, n_cols, header_rows):
    """Logical columns from the last header row's occupied cells.

    Consecutive physical columns occupied by the same cell form one logical
    column (this absorbs MinerU's colspan padding, whose width is
    inconsistent across rows — e.g. the same column is colspan=2 in some
    rows and colspan=1 in others).

    name  = the cell text in the last header row
    group = distinct cell texts in the header rows above, joined with '/'
    span  = (first, last_exclusive) physical column range

    ``header_rows`` are the absolute row indices of the header rows.
    """
    cols = []
    c = 0
    while c < n_cols:
        entry = occupied.get((last_header_row, c))
        if entry is None:
            cols.append({'name': None, 'group': None, 'unit': None,
                         'span': (c, c + 1)})
            c += 1
            continue
        cell, origin = entry
        e = c + 1
        while e < n_cols:
            upper = occupied.get((last_header_row, e))
            if upper is None or upper[0] is not cell:
                break
            e += 1
        name = full_to_half(cell.get_text(strip=True))
        group_parts = []
        try:
            origin_pos = header_rows.index(origin)
        except ValueError:
            origin_pos = len(header_rows) - 1
        for pos in range(origin_pos - 1, -1, -1):
            upper_cell, _ = occupied.get((header_rows[pos], c), (None, None))
            if upper_cell is None or upper_cell is cell:
                continue
            t = full_to_half(upper_cell.get_text(strip=True))
            if t and (not group_parts or group_parts[-1] != t):
                group_parts.append(t)
        group_parts.reverse()
        cols.append({
            'name': name,
            'group': '/'.join(group_parts) if group_parts else None,
            'unit': _extract_unit(name),
            'span': (c, e),
        })
        c = e
    return _dedup_names(cols)


def _row_has_numeric(grid_row):
    return any(_is_numeric(c) for c in grid_row)


def _extract_unit(text):
    """First parenthesized group without digits, e.g. 额定容量(kVA) -> kVA.

    Skips numeric annotations such as 出厂值(Ω)(18.1°C) -> Ω (the
    temperature group contains digits and is ignored).
    """
    for m in PAREN_RE.finditer(text):
        inner = m.group(1).strip()
        if inner and not _NUM_RE.match(inner):
            return inner
    return None


def _parse_value(raw):
    """{'raw': original, 'value': int/float/str/None}."""
    t = full_to_half(raw).strip()
    out = {'raw': raw}
    if not t:
        out['value'] = None
        return out
    if _NUM_RE.match(t):
        f = float(t)
        out['value'] = int(f) if '.' not in t and 'e' not in t.lower() else f
    else:
        out['value'] = t
    return out


def _row_logical_cells(occupied, abs_row, n_cols):
    """This row's logical cells in physical order: [(value, phys_start)].

    Consecutive physical columns occupied by the same cell — whether a
    visual cell of this row or a rowspan fill from above — form one logical
    cell.
    """
    cells = []
    c = 0
    while c < n_cols:
        entry = occupied.get((abs_row, c))
        if entry is None:
            c += 1
            continue
        cell, _origin = entry
        cells.append((full_to_half(cell.get_text(strip=True)), c))
        e = c + 1
        while e < n_cols:
            nxt = occupied.get((abs_row, e))
            if nxt is None or nxt[0] is not cell:
                break
            e += 1
        c = e
    return cells


def _align_row(cells, logical_cols):
    """Align a row's logical cells to the logical columns.

    Returns a list of L values (None for missing columns) or None when the
    row cannot be aligned:

    - len(cells) == L: map by order (robust to MinerU's left/right cell
      shifts within the grid).
    - len(cells) < L: map by physical position (cell start -> the column
      span containing it, nearest span otherwise).  The mapping must be
      injective and *anchored*: the first cell lands in column 0 and the
      last cell in column L-1.  This accepts rows with missing middle
      columns (e.g. 低压侧 rows without a 分接 column) while rejecting
      foreign rows such as embedded limit tables.
    - len(cells) > L: not alignable.
    """
    L = len(logical_cols)
    if len(cells) == L:
        return [v for v, _s in cells]
    if len(cells) > L:
        return None
    target = []
    for _v, start in cells:
        col = None
        for k, lc in enumerate(logical_cols):
            s, e = lc['span']
            if s <= start < e:
                col = k
                break
        if col is None:
            col = min(range(L),
                      key=lambda k: abs(logical_cols[k]['span'][0] - start))
        target.append(col)
    if len(set(target)) != len(target):
        return None
    if target[0] != 0 or target[-1] != L - 1:
        return None
    result = [None] * L
    for (v, _s), k in zip(cells, target):
        result[k] = v
    return result


def _dedup_names(cols):
    """Guarantee unique column names (unnamed get col_<index>)."""
    seen = set()
    for idx, h in enumerate(cols):
        if not h['name']:
            h['name'] = 'col_{}'.format(idx)
        if h['name'] in seen:
            h['name'] = '{}_{}'.format(h['name'], idx)
        seen.add(h['name'])
    return cols


def _split_overwide_columns(logical_cols, data_cells):
    """Split header spans that the data rows subdivide.

    When some data row has more cells than the logical column count L, a
    header cell covers several real sub-columns (e.g. 相别/项目 with
    colspan=3 over 相别 + 项目).  Repeatedly split the span containing the
    most frequent interior cell start until no row exceeds L.  A header
    name containing '/' is split into sub-names (相别/项目 -> 相别, 项目).
    """
    from collections import Counter
    if not data_cells:
        return logical_cols
    while True:
        L = len(logical_cols)
        max_count = max(len(cells) for cells in data_cells)
        if max_count <= L:
            break
        # Only over-long rows can witness a split; foreign rows (e.g. an
        # embedded limit table) must not pollute the split position.
        start_freq = Counter(
            s for cells in data_cells if len(cells) > L for _v, s in cells)
        best = None  # (freq, span_idx, split_col)
        for k, lc in enumerate(logical_cols):
            s, e = lc['span']
            for c in range(s + 1, e):
                f = start_freq.get(c, 0)
                if f > 0 and (best is None or f > best[0]):
                    best = (f, k, c)
        if best is None:
            break
        _f, k, c = best
        lc = logical_cols[k]
        s, e = lc['span']
        name = lc['name'] or ''
        sub = name.split('/')
        left_name = sub[0] if len(sub) >= 2 and sub[0] else name
        right_name = sub[1] if len(sub) >= 2 and sub[1] else name
        logical_cols[k:k + 1] = [
            {'name': left_name, 'group': lc['group'],
             'unit': _extract_unit(left_name), 'span': (s, c)},
            {'name': right_name, 'group': lc['group'],
             'unit': _extract_unit(right_name), 'span': (c, e)},
        ]
    return _dedup_names(logical_cols)


def _build_data_segment(title, occupied, seg_grid, seg_vrows, row_idxs,
                        n_header, page_of_row):
    """Split a data segment into sub-tables.

    A data row is a *record row* when it contains at least one numeric cell
    and its logical cells can be aligned to the logical columns (see
    ``_align_row``).  Rows that cannot be aligned — structurally different
    rows appended to measurement tables (e.g. 起跳同期/过渡同期 summary
    rows, 规程要求/试验环境/试验人员 label rows, embedded limit tables) —
    form a separate ``key_value`` sub-table.

    Returns a list of 0-2 sub-table dicts.
    """
    last_header_abs = row_idxs[n_header - 1]
    header_abs = row_idxs[:n_header]
    n_cols = max(c for (r, c) in occupied if r == last_header_abs) + 1
    logical_cols = _logical_columns(occupied, last_header_abs, n_cols, header_abs)
    data_start = n_header
    data_cells = [_row_logical_cells(occupied, row_idxs[i], n_cols)
                  for i in range(data_start, len(seg_grid))]
    logical_cols = _split_overwide_columns(logical_cols, data_cells)
    record_idx = []
    record_vals = []
    label_idx = []
    for i, cells in enumerate(data_cells):
        vals = _align_row(cells, logical_cols)
        if _row_has_numeric(seg_grid[data_start + i]) and vals is not None:
            record_idx.append(data_start + i)
            record_vals.append(vals)
        else:
            label_idx.append(data_start + i)
    out = []
    if record_idx:
        out.append(_build_data_subtable(
            title, logical_cols, row_idxs, record_idx, record_vals, page_of_row))
    if label_idx:
        kv = _build_label_pairs_subtable(
            title, seg_vrows, row_idxs, label_idx, page_of_row)
        if kv:
            out.append(kv)
    return out


def _build_data_subtable(title, logical_cols, row_idxs, record_idx,
                         record_vals, page_of_row):
    """Build the ``data`` sub-table from record rows.

    ``record_vals[i]`` holds the i-th record row's logical cell values in
    physical order; value k maps to logical column k.
    """
    rows = []
    for i, vals in zip(record_idx, record_vals):
        abs_idx = row_idxs[i]
        cells = {}
        for lc, val in zip(logical_cols, vals):
            parsed = _parse_value(val)
            if lc['unit'] and isinstance(parsed['value'], (int, float)):
                parsed['unit'] = lc['unit']
            cells[lc['name']] = parsed
        entry = {'row_index': abs_idx, 'cells': cells}
        if page_of_row:
            entry['page'] = page_of_row(abs_idx)
        rows.append(entry)
    return {
        'kind': 'data',
        'title': title,
        'row_range': [row_idxs[record_idx[0]], row_idxs[record_idx[-1]] + 1],
        'headers': [{'index': i, 'name': lc['name'], 'group': lc['group'],
                     'unit': lc['unit']} for i, lc in enumerate(logical_cols)],
        'rows': rows,
    }


def _build_label_pairs_subtable(title, seg_vrows, row_idxs, label_idx,
                                page_of_row):
    """Build a ``key_value`` sub-table from non-numeric label rows.

    Visual cells are paired left-to-right: (c0, c1), (c2, c3), ...
    Single-cell rows (full-width text) are skipped.
    """
    pairs = []
    for i in label_idx:
        abs_idx = row_idxs[i]
        cells = seg_vrows[i]
        if len(cells) < 2:
            continue
        for j in range(0, len(cells) - 1, 2):
            key = cells[j]['text'].strip()
            if not key:
                continue
            parsed = _parse_value(cells[j + 1]['text'])
            unit = _extract_unit(key)
            if unit and isinstance(parsed['value'], (int, float)):
                parsed['unit'] = unit
            entry = {'key': key, 'value': parsed, 'row_index': abs_idx}
            if page_of_row:
                entry['page'] = page_of_row(abs_idx)
            pairs.append(entry)
    if not pairs:
        return None
    return {
        'kind': 'key_value',
        'title': title,
        'row_range': [row_idxs[label_idx[0]], row_idxs[label_idx[-1]] + 1],
        'pairs': pairs,
    }


def _build_key_value_subtable(title, seg_vrows, first_row_idx, page_of_row):
    pairs = []
    for i, cells in enumerate(seg_vrows):
        if len(cells) < 2:
            continue
        abs_idx = first_row_idx + i
        for j in range(0, len(cells) - 1, 2):
            key = cells[j]['text'].strip()
            if not key:
                continue
            parsed = _parse_value(cells[j + 1]['text'])
            unit = _extract_unit(key)
            if unit and isinstance(parsed['value'], (int, float)):
                parsed['unit'] = unit
            entry = {'key': key, 'value': parsed, 'row_index': abs_idx}
            if page_of_row:
                entry['page'] = page_of_row(abs_idx)
            pairs.append(entry)
    return {
        'kind': 'key_value',
        'title': title,
        'row_range': [first_row_idx, first_row_idx + len(seg_vrows)],
        'pairs': pairs,
    }


def decompose_table_html(html, page_of_row=None):
    """Decompose a filled-form table HTML into typed sub-tables.

    Args:
        html: table HTML (the table node's ``content``).
        page_of_row: optional callable abs_row_index -> page number, used
            to annotate rows/pairs with their page (cross-page merged
            tables).  When None, no page annotation is added.

    Returns:
        List of sub-table dicts (may be empty):
          data:      {'kind','title','depth','row_range','headers','rows'}
          key_value: {'kind','title','depth','row_range','pairs'}
        ``row_range`` is [start, end) in absolute table row indices.
        ``depth`` is the owning section title's numbering depth
        (1 for "3.", 2 for "3.1"); 0 when the segment has no title.
    """
    if not html or not html.strip():
        return []
    soup = BeautifulSoup(html, 'html.parser')
    vrows = _visual_rows_with_span(soup)
    if not vrows:
        return []
    total_cols = max((sum(c['colspan'] for c in row) for row in vrows), default=0)
    grid = _expand_grid(soup)
    occupied = _occupied_cells(soup)
    subtables = []
    for seg in _split_segments(vrows, total_cols):
        row_idxs = seg['rows']
        seg_grid = [grid[i] for i in row_idxs]
        seg_vrows = [vrows[i] for i in row_idxs]
        n_header = _count_header_rows(seg_grid)
        subs = []
        if (n_header >= 1 and len(seg_grid) > n_header
                and _has_numeric_data(seg_grid[n_header:])):
            subs = _build_data_segment(
                seg['title'], occupied, seg_grid, seg_vrows, row_idxs,
                n_header, page_of_row)
        elif _classify_key_value(seg_vrows):
            subs = [_build_key_value_subtable(
                seg['title'], seg_vrows, row_idxs[0], page_of_row)]
        # else: layout/text/unclassifiable — no child node
        for sub in subs:
            sub['depth'] = seg['depth']
        subtables.extend(subs)
    return subtables


def extract_table_toc(html, page_of_row=None):
    """Extract the table-level TOC (section-title rows) from a table HTML.

    This is the table's *own* TOC: it describes the section structure
    inside this table and is attached to the table node (``toc`` field).
    It is independent of the document-level TOC and is never merged into
    it, even when the two happen to describe the same sections.

    Args:
        html: table HTML (the table node's ``content``).
        page_of_row: optional callable abs_row_index -> page number.

    Returns:
        List of entries (may be empty):
          {'title', 'numbering', 'level', 'row_range', 'source'}
        plus 'page' when page_of_row is given.
        ``level`` is the title's numbering depth (1 for "3.", 2 for
        "3.1"); ``row_range`` is [start, end) of the segment's data rows
        in absolute table row indices; ``source`` is always 'table'.
    """
    if not html or not html.strip():
        return []
    soup = BeautifulSoup(html, 'html.parser')
    vrows = _visual_rows_with_span(soup)
    if not vrows:
        return []
    total_cols = max((sum(c['colspan'] for c in row) for row in vrows), default=0)
    entries = []
    for seg in _split_segments(vrows, total_cols):
        if not seg['title']:
            continue
        numbering, _sig = _extract_numbering(seg['title'])
        entry = {
            'title': seg['title'],
            'numbering': numbering,
            'level': seg['depth'],
            'row_range': [seg['rows'][0], seg['rows'][-1] + 1],
            'source': 'table',
        }
        if page_of_row:
            entry['page'] = page_of_row(seg['rows'][0])
        entries.append(entry)
    return entries