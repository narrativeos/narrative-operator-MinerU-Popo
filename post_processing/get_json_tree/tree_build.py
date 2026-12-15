"""tree build — split from get_json_tree.py (docs/refactor_giant_files.md)."""

import os
import json
import argparse
import re
from table_merge_utils import merge_cross_page_tables
from table_decompose import decompose_table_html, extract_table_grid, extract_table_toc
from page_type_detect import detect_layout_orientation, extract_toc_entries_from_blocks, _extract_clause_number, _make_clause_title, build_toc_level_model, resolve_toc_level, _is_top_level_section, _GENERIC_NUMBERING_RE, _token_matches_top_family
from extract_ordered_lists import extract_ordered_lists
from toc_rules import get_list, get_rule
from .back_matter import _clean_tree_noise, apply_back_matter_toc, rebalance_tree
from .clause_split import split_clauses_into_nodes
from .toc_line_split import (
    _lift_materialized_page_order,
    _lift_materialized_page_tie,
    _lift_materialized_tie_string,
    _wsn,
    materialize_toc_lines_in_tree,
)
from .node_ids import _lcs_ratio, _normalize_title, cp_init, finalize_node_ids
from .sibling_align import run_class_level_pipeline
from .toc_align import _build_toc_canonical_pages, _build_toc_level_map, align_toc_and_body
from .toc_skeleton import materialize_toc_skeleton
from .toc_linking import _repair_stranded_leaf_headings


# R46 bisect switch: augment the TOC level model with tree-only heading
# entries so chapter-family discovery sees body headings absent from the
# linked-TOC set (74324 章 1-18 starvation).
_R46_MODEL_HEADING_AUGMENT = True


special_types = ['table_footnote', 'table', 'chart', 'table_caption', 'image_footnote', 'image', 'image_caption', 'seal']


large_block_types = ['super', 'list', 'ref_block', 'equation_block', 'image_block']


supplement_types = ['page_title', 'page_number', 'page_footnote', 'header', 'aside_text', 'footer']


supplement_source_label_map = {
    'page_title': 'page_title',
    'page_number': 'page_number',
    'page_footnote': 'page_footnote',
    'header': 'header',
    'aside_text': 'aside_text',
    'footer': 'footer',
    'number': 'page_number',
    'footnote': 'page_footnote',
}


def _merge_adjacent_titles(elements: list[dict]) -> list[dict]:
    """Merge consecutive title blocks that are fragments of the same heading.

    OCR often splits headings like ``第1篇 液压技术基础`` into two
    blocks: ``第1篇`` and ``液压技术基础``.  When two adjacent elements
    are both ``type == "title"`` and the second one has no numbering
    prefix, they are merged into a single title element.

    Returns a new list (does not mutate the input).
    """
    result: list[dict] = []
    i = 0
    while i < len(elements):
        el = elements[i]

        # Check if this title should be merged with the next.
        if (
            el.get("type") == "title"
            and i + 1 < len(elements)
            and elements[i + 1].get("type") == "title"
        ):
            next_el = elements[i + 1]
            # Only merge when the second title has no numbering
            # (it's a continuation fragment, not a new heading).
            second_has_numbering = bool(
                re.match(
                    r"^(第[一二三四五六七八九十百千\d]+[篇章节部编卷]|\d+(?:\.\d+)+|\d+[\.、)．]|[1-9]\d?(?=[\s\u4e00-\u9fff]))",
                    next_el.get("content", ""),
                )
            )
            if not second_has_numbering:
                merged_content = el["content"] + " " + next_el["content"]
                merged = dict(el, content=merged_content)
                # Use the first title's bbox but extend to cover both
                if "bbox" in el and "bbox" in next_el:
                    merged["bbox"] = [
                        min(el["bbox"][0], next_el["bbox"][0]),
                        min(el["bbox"][1], next_el["bbox"][1]),
                        max(el["bbox"][2], next_el["bbox"][2]),
                        max(el["bbox"][3], next_el["bbox"][3]),
                    ]
                result.append(merged)
                i += 2  # Skip both
                continue

        result.append(el)
        i += 1

    return result


def _make_page_of_row(element):
    """Build a row_index -> page callable for a (possibly merged) table.

    Uses ``merged_row_offsets`` (row offset of each fragment in the merged
    content) aligned with ``merged_locations``.  Falls back to the element's
    single page when the table was not cross-page merged.
    """
    locations = element.get('merged_locations')
    offsets = element.get('merged_row_offsets')
    if not locations or not offsets or len(offsets) != len(locations):
        page = element.get('page')
        return lambda row_idx: page

    def page_of_row(row_idx):
        idx = 0
        for i, off in enumerate(offsets):
            if row_idx >= off:
                idx = i
            else:
                break
        return locations[idx].get('page')

    return page_of_row


def _subtable_locations(element, row_range):
    """Per-page location entries for a sub-table covering ``row_range``.

    For cross-page merged tables the range is clipped to each fragment
    (via ``merged_row_offsets``) so that every entry's ``row_range`` is
    relative to that fragment's own table HTML.
    """
    start, end = row_range
    locations = element.get('merged_locations')
    offsets = element.get('merged_row_offsets')
    if not locations or not offsets or len(offsets) != len(locations):
        locations = [{'bbox': element['bbox'], 'page': element['page']}]
        offsets = [0]
    result = []
    for i, loc in enumerate(locations):
        frag_start = offsets[i]
        frag_end = offsets[i + 1] if i + 1 < len(offsets) else float('inf')
        lo = max(start, frag_start)
        hi = min(end, frag_end)
        if lo < hi:
            result.append({
                'page': loc['page'],
                'bbox': loc['bbox'],
                'row_range': [lo - frag_start, hi - frag_start],
            })
    if not result:
        result = [{'page': locations[0]['page'], 'bbox': locations[0]['bbox'],
                   'row_range': [start, end]}]
    return result


def _salvage_glued_toc_listing_entries(elements: list[dict], toc_data: dict) -> None:
    """R25-C: recover TOC listing lines that glue 2-3 entries side by side.

    Front-TOC pages often print several entries on one physical line
    ('18. 3. 2 铂及铂合金板和带…… 917 18. 3. 3 铂及铂合金箔…… 918').  The
    inference-time extractor matches one TOC line per raw line, so the
    tail entries never reach ``toc_data`` and the line-materialize pass
    below can never anchor them.  Re-running the extraction (whose pass 1
    now splits glued lines) over the document's TOC pages yields the
    tails; append the wsn-novel ones as original entries.  Both ``page``
    and ``content_page`` carry the printed page so R24-B's offset frame
    still reaches the body page; no ``node_ids``, so materialize treats
    them as unlinked originals.  Runs over the full block list so the
    numbering-scheme discovery reproduces the frozen sibling levels.
    Shallow copies only: permanently stamping ``page_type`` on the shared
    blocks would activate the TOC-page skip in get_text_components and
    change tree construction itself.
    """
    if not get_rule("tree.toc_listing_salvage"):
        return
    entries = (toc_data or {}).get("entries")
    if not entries:
        return
    copies = [{**b, "page_type": b.get("mineru_page_type")} for b in elements]
    have = {_wsn(e.get("title", "")) for e in entries}
    for e in extract_toc_entries_from_blocks(copies):
        w = _wsn(e.get("title", ""))
        if not w or w in have:
            continue
        have.add(w)
        entries.append({
            "title": e["title"],
            "level": e.get("level", -1),
            "page": e.get("page", 0),
            "content_page": e.get("content_page", e.get("page", 0)),
        })


def build_tree_from_raw(raw_data):
    """Build a document tree from in-memory inference output.

    This is the core logic shared by both the CLI (construct_json_tree)
    and API (tree_builder.py) paths.  It takes the raw inference output
    dict and returns the complete tree + TOC structure without touching
    the filesystem.

    Args:
        raw_data: Inference output dict, either:
                  - {"blocks": [...], "toc": {...}, "metadata": {...}}  (new)
                  - [...]  flat block list  (legacy)

    Returns:
        {"tree": <nested dict>, "toc": {"ranges": [...], "entries": [...], ...}}
    """
    # Handle new format {"blocks": [...], "toc": {...}} vs old flat list
    if isinstance(raw_data, dict) and "blocks" in raw_data:
        elements = raw_data["blocks"]
        toc_data = raw_data.get("toc", {})
    else:
        elements = raw_data
        toc_data = {}

    for element in elements:
        source_label = element.get('source_label')
        if element.get('type') == 'text' and source_label in supplement_source_label_map:
            element['type'] = supplement_source_label_map[source_label]

    # ── Exclude the document's own title if it leaked into the body ──
    # The full document title sometimes reappears as a running subtitle on the
    # first body page and is misclassified as a heading by the VLM, creating a
    # spurious top-level node.  Drop title blocks that closely match the
    # resolved document title.  Done BEFORE _merge_adjacent_titles so we never
    # delete a merged "doc-title + chapter" block (the chapter would be lost).
    if isinstance(raw_data, dict):
        doc_title = (raw_data.get("metadata") or {}).get("title", "")
        norm_doc = _normalize_title(doc_title) if doc_title else ""
        if len(norm_doc) >= 6:
            elements = [
                e for e in elements
                if not (
                    e.get("type") == "title"
                    and _lcs_ratio(_normalize_title(e.get("content", "")), norm_doc) >= 0.85
                )
            ]

    elements = merge_cross_page_tables(elements)
    
    # ── Merge adjacent title fragments ────────────────────────
    # OCR frequently splits a single heading across multiple
    # blocks: "第1篇" + "液压技术基础".  When two consecutive
    # title blocks appear without intervening body content they
    # are almost certainly fragments of the same heading.
    elements = _merge_adjacent_titles(elements)

    # ── Sequence-level TOC exclusion (levels.sequence_excluded_patterns) ──
    # The only knob that can remove BODY-derived headings from the tree:
    # linking-stage exclusion rules guard only TOC alignment/promotion, so
    # chronology date headings ("8 日", spaced years) otherwise stay in the
    # structure sequence.  Off by default (empty list ⇒ zero behavior
    # change); when overridden, matching titles are demoted to plain text —
    # the same mechanism get_text_components uses for negative-level titles
    # — so their content flows into the surrounding node and they never
    # enter the level context either (docs/toc-self-learning-loop.md §9).
    seq_excluded = get_list("levels.sequence_excluded_patterns")
    if seq_excluded:
        for element in elements:
            if element["type"] == "title":
                text = (element.get("content") or "").strip()
                if text and any(re.search(p, text) for p in seq_excluded):
                    element["type"] = "text"
                    element.setdefault("contd", -1)

    # ── Detect layout orientation (horizontal vs vertical) ────
    # Used to filter vertical calligraphy/OCR noise from TOC promotion
    layout_result = detect_layout_orientation(elements)
    toc_metadata = {
        "layout_orientation": layout_result.get("orientation", "horizontal"),
        "layout_vertical_ratio": layout_result.get("vertical_ratio", 0.0),
    }
    
    def get_text_components(elements):
        text_components = []
        contd_list = []
        cur_text_title = "Default Title"
        cur_text_cp = cp_init(cp_type="text", title = cur_text_title, level=1)

        for element in elements:
            # Skip TOC page blocks - they are handled separately by extract_toc_entries_from_blocks
            if element.get("page_type") == "toc":
                continue
            # Skip copyright page blocks - they are handled separately by extract_copyright_metadata
            if element.get("page_type") == "copyright":
                continue
            # Skip cover / half-title front matter.  Their content (the standard
            # number, the full document title) is metadata, not body text.
            # Including it leaks the standard number as a spurious "Default
            # Title" node and the full title as a fake top-level heading.
            if element.get("page_type") in ("cover", "half_title"):
                continue
            if element["type"] == "title" and element["level"] < 0:
                element["type"] = "text"

            if element["type"] == "title":
                cur_text_title = element['content']
                if cur_text_cp['title'] != "Default Title" or cur_text_cp['content'] != "":
                    text_components.append(cur_text_cp)
                src_block_id = element.get('block_id')
                src_block_ids_list = [src_block_id] if src_block_id else []
                cur_text_cp = cp_init(cp_type="text", title = cur_text_title, level = element['level'],
                    location = [{'bbox':element['bbox'], 'page':element['page']}],
                    block_index = [element['id']],
                    block_ids = src_block_ids_list)

            elif element["type"] not in special_types + large_block_types + supplement_types:
                if element['contd'] >= 0:
                    contd_list.append(element['contd'])
                contd_label = '<|txt_contd|>' if element['id'] in contd_list else '<|txt_split|>'
                cur_text_cp['content'] = cur_text_cp['content'] + contd_label + element['content'] if cur_text_cp['content'] else element['content']
                cur_text_cp['location'].append({'bbox':element['bbox'], 'page':element['page']})
                cur_text_cp['block_index'].append(element['id'])
                # Collect the MinerU block id for traceability
                src_id = element.get('block_id')
                if src_id and src_id not in cur_text_cp['block_ids']:
                    cur_text_cp['block_ids'].append(src_id)

        text_components.append(cur_text_cp)

        return text_components
    
    def construct_by_level(text_components):
        # Initialize the root and stack
        root = cp_init(cp_type="root", level=0)
        root['children'] = []
        stack = [{'node': root, 'level': 0}]
        
        # Traverse in reading order
        for cp in text_components:

            cp['children'] = []
            level = cp['level'] if cp['level']> 0 else 100
            
            # Pop until a higher level (small number)
            while stack[-1]["level"] >= level:
                stack.pop()
            parent = stack[-1]["node"]
        
            # Link to the parent
            parent["children"].append(cp)
            
            # Push
            stack.append({"node": cp, "level": level})
        
        return root

    text_tree = construct_by_level(get_text_components(elements))

    # ── Clean tree noise (placeholder titles, running-header duplicates) ──
    # Runs right after the text tree is built, BEFORE special elements are
    # attached: merged nodes keep all their block_index, so table/image/
    # footnote attachment (get_node_by_id) still resolves to the correct
    # (merged) node.
    text_tree = _clean_tree_noise(text_tree)

    def add_special_elements(text_tree, elements):
        visual_components = []
        # Track which footnote/caption block ids have been linked to a parent
        linked_block_ids = set()
        for element in elements:
            # Skip TOC, copyright, and cover/half-title front-matter blocks
            if element.get("page_type") in ("toc", "copyright", "cover", "half_title"):
                continue
            if element['type'] in ['table', 'chart', 'image', 'seal', 'image_block']:
                locations = element.get('merged_locations', [{'bbox':element['bbox'], 'page':element['page']}])
                block_index = element.get('merged_block_index', [element['id']])
                # Collect MinerU block ids for traceability (support both single and merged blocks)
                block_ids = element.get('merged_block_ids', [])
                if not block_ids:
                    src_id = element.get('block_id')
                    if src_id:
                        block_ids = [src_id]
                visual_component = cp_init(cp_type=element['type'], content = element['content'], level = element['image'],
                    location = locations, block_index = block_index, block_ids = block_ids)
                visual_component['children'] = []
                # Preserve image file path when available
                if element.get('img_path'):
                    visual_component['img_path'] = element['img_path']
                
                for elem in elements:
                    if elem['image'] == element['id']:
                        linked_block_ids.add(elem['id'])
                        # Create independent child node for caption/footnote
                        elem_src = elem.get('block_id')
                        elem_src_ids = [elem_src] if elem_src else []
                        child_cp = cp_init(
                            cp_type=elem['type'],
                            content=elem['content'],
                            level=elem.get('level', -1),
                            location=[{'bbox': elem['bbox'], 'page': elem['page']}],
                            block_index=[elem['id']],
                            block_ids=elem_src_ids,
                        )
                        if 'caption' in elem['type']:
                            child_cp['title'] = elem['content']
                        if 'footnote' in elem['type']:
                            child_cp['metadata'] = elem['content']
                        if elem.get('img_path'):
                            child_cp['img_path'] = elem['img_path']
                        child_cp['children'] = []
                        visual_component['children'].append(child_cp)

                # Title the table/image node from its linked caption when the
                # node has no title of its own.  MinerU stores the caption in
                # a separate field (table_caption), leaving the body block
                # untitled — without this the table node shows an empty title.
                if not visual_component.get('title'):
                    for child in visual_component['children']:
                        if 'caption' in child.get('type', '') and child.get('content'):
                            visual_component['title'] = child['content']
                            break
                # Fallback: reader-populated caption field (upstream MinerU
                # visual metadata) when no linked caption child exists.
                if not visual_component.get('title') and element.get('caption'):
                    visual_component['title'] = element['caption']
                # Decompose filled-form tables into typed sub-tables
                # (table_data / table_key_value children).  Purely additive:
                # the parent node's content (layout-faithful HTML) is untouched.
                if element['type'] == 'table':
                    page_of_row = _make_page_of_row(element)
                    content = element.get('content', '')
                    # Table-level TOC: the section hierarchy inside this
                    # table.  It is attached to the table node and stays
                    # independent of the document-level TOC (never merged).
                    table_toc = extract_table_toc(content, page_of_row=page_of_row)
                    visual_component['toc'] = table_toc
                    # Full column-oriented grid of the whole table (every
                    # row, merged cells expanded) — a directly computable
                    # representation alongside the layout-faithful HTML.
                    # Purely additive: content and sub-tables untouched.
                    visual_component['grid'] = extract_table_grid(
                        content, page_of_row=page_of_row)
                    # Sub-table level = parent + 1 + (depth - min_depth);
                    # min_depth normalizes tables whose numbering starts at
                    # a deeper level (e.g. only "10.1" / "10.2").
                    min_depth = min((e['level'] for e in table_toc), default=1)
                    for sub in decompose_table_html(
                            content, page_of_row=page_of_row):
                        if sub['depth']:
                            sub_level = (element.get('image', 0) + 1
                                         + (sub['depth'] - min_depth))
                        else:
                            sub_level = element.get('image', 0) + 1
                        sub_cp = cp_init(
                            cp_type='table_data' if sub['kind'] == 'data'
                            else 'table_key_value',
                            title=sub['title'],
                            level=sub_level,
                            location=_subtable_locations(element, sub['row_range']),
                            block_index=block_index,
                            block_ids=block_ids,
                        )
                        sub_cp['children'] = []
                        if sub['kind'] == 'data':
                            sub_cp['headers'] = sub['headers']
                            sub_cp['rows'] = sub['rows']
                        else:
                            sub_cp['pairs'] = sub['pairs']
                        visual_component['children'].append(sub_cp)
                visual_components.append(visual_component)

        # Handle orphan footnote/caption blocks that were not linked to any parent image/table
        for element in elements:
            if element['type'] in ['image_footnote', 'table_footnote', 'image_caption', 'table_caption']:
                if element['id'] in linked_block_ids:
                    continue  # Already linked to a parent, skip
                # Create as a standalone visual component
                src_id = element.get('block_id')
                src_ids = [src_id] if src_id else []
                orphan_component = cp_init(
                    cp_type=element['type'],
                    content=element['content'],
                    level=element.get('image', -1),
                    location=[{'bbox': element['bbox'], 'page': element['page']}],
                    block_index=[element['id']],
                    block_ids=src_ids,
                )
                if 'caption' in element['type']:
                    orphan_component['title'] = element['content']
                if 'footnote' in element['type']:
                    orphan_component['metadata'] = element['content']
                if element.get('img_path'):
                    orphan_component['img_path'] = element['img_path']
                orphan_component['children'] = []
                visual_components.append(orphan_component)

        # Collect components that should be nested under a parent
        # Use a set of ids (hashable) to track which components to remove
        to_remove_ids = set()
        for visual_component in visual_components:
            for v_cp in visual_components:
                if visual_component is v_cp:
                    continue
                if visual_component['level'] in v_cp['block_index']:
                    v_cp['children'].append(visual_component)
                    to_remove_ids.add(id(visual_component))
                    break  # Each component can only have one parent

        # Safely remove nested components from the top-level list
        visual_components = [vc for vc in visual_components if id(vc) not in to_remove_ids]
        
        def get_node_by_id(root, idx):
            if idx in root['block_index']:
                return root
            for children in root['children']:
                check_child = get_node_by_id(children, idx)
                if check_child != None:
                    return check_child
            return None

        def find_former_title(elements, idx):
            former_title = 0
            for element in elements:
                if element['type'] == 'title' and element['id'] < idx and element['id'] > former_title:
                    former_title = element['id']
            return former_title


        for visual_component in visual_components:
            
            idx = visual_component['level'] if visual_component['level'] >= 0 else find_former_title(elements, min(visual_component['block_index']))
            tree_node = get_node_by_id(text_tree, idx)
            # If no parent found (e.g., no titles in document or before this component),
            # attach to root as a fallback
            if tree_node is None:
                tree_node = text_tree
            if tree_node:
                tree_node['children'].append(visual_component)

        # The visual components' `level` field was (ab)used as the parent block
        # id for the linking above; it is meaningless as a hierarchy level in
        # the output (e.g. a table showing level=98).  Now that linking is done,
        # reset every non-text node's level to -1 so the output is clean.
        # EXCEPTION: table sub-tables (table_data / table_key_value) carry a
        # meaningful level (parent + 1 + (depth - min_depth)) assigned by the
        # table-decompose step above, so they must NOT be reset.
        _SUBTABLE_TYPES = ("table_data", "table_key_value")
        def _reset_visual_levels(node):
            if node.get("type") != "text" and node.get("type") not in _SUBTABLE_TYPES:
                node["level"] = -1
            for child in node.get("children", []):
                _reset_visual_levels(child)
        _reset_visual_levels(text_tree)

        return text_tree

    add_special_elements(text_tree, elements)


    def add_supplement(text_tree, elements):
        supplements: list[dict] = []
        exist = []
        # R13: when the pack excludes page furniture from the tree, the
        # nodes are still exported in the result-level supplements list
        # (content/location/block_ids preserved) but no longer pollute the
        # tree with 'Page N - x' placeholder titles.
        in_tree = get_rule("tree.supplement_nodes_in_tree")
        for element in elements:
            if element['type'] in supplement_types:
                title = f"Page {element['page']} - {element['type']}"
                cnt = 0
                while title in exist:
                    cnt += 1
                    title = f"Page {element['page']} - {element['type']} - {cnt}"
                exist.append(title)
                src_block_id = element.get('block_id')
                src_block_ids_list = [src_block_id] if src_block_id else []
                supp_component = cp_init(cp_type=element['type'], title = title, metadata = element['content'], content = element['content'],
                    location = [{'bbox':element['bbox'], 'page':element['page']}],
                    block_index = [element['id']],
                    block_ids = src_block_ids_list)
                supplements.append(supp_component)
                if in_tree:
                    text_tree['children'].append(supp_component)
        return supplements

    supplements = add_supplement(text_tree, elements)

    # ── Set root title from resolved metadata ──────────────────
    doc_metadata = raw_data.get("metadata", {}) if isinstance(raw_data, dict) else {}
    if doc_metadata:
        resolved_title = doc_metadata.get("title", "")
        if resolved_title and not text_tree.get("title"):
            text_tree["title"] = resolved_title
        # Attach full metadata to root (in addition to the title field)
        text_tree["doc_metadata"] = doc_metadata

    # ── Finalize deterministic node ids ─────────────────────────
    # Text nodes accumulated blocks after cp_init, so recompute every
    # node_id from its final block_ids before TOC alignment references them.
    finalize_node_ids(text_tree)

    # ── TOC-Body Alignment (3-stage: link → promote → assign) ──
    toc_entries = toc_data.get("entries", [])
    vlm_decisions: list = []
    if toc_entries:
        toc_data = align_toc_and_body(text_tree, toc_data, toc_metadata)
        linked_entries = toc_data.get("entries", [])

        # ── TOC-Guided Level Correction (signal fusion framework) ──
        # Cross-validate the VLM's draft levels against rule-based signals
        # (S1 numbering depth / S2 TOC / S3 text pattern / S4 consistency),
        # remediate anomalies, and record every decision for VLM-accuracy
        # measurement.  Replaces the old correct_levels_by_toc (a strict
        # superset: it also applies numbering-depth and text-pattern signals).
        from vlm_validation import validate_title_levels
        toc_level_map = _build_toc_level_map(linked_entries)
        toc_canonical_pages = _build_toc_canonical_pages(linked_entries)
        # R45 ③: JSON-source cases (74324) carry no toc metadata page_types;
        # derive a page→mineru_page_type map from raw blocks instead so the
        # chapter-rank preface exclusion can fire.
        _ptypes = (toc_metadata or {}).get("page_types")
        if not _ptypes and isinstance(raw_data, dict):
            _pt_map: dict[str, str] = {}
            for _b in (raw_data.get("blocks") or []):
                _pg, _pt = _b.get("page"), _b.get("mineru_page_type")
                if _pg and _pt and str(_pg) not in _pt_map:
                    _pt_map[str(_pg)] = _pt
            _ptypes = _pt_map or None
        toc_model = build_toc_level_model(linked_entries, page_types=_ptypes)
        # R46: augment the level model with tree-only heading entries.
        # linked_entries covers the linked TOC only; body headings absent
        # from it (74324: all 18 章 headings — the linked set carries just
        # 4 polluted 篇 summary listings + 1 fused 章) starve the
        # chapter-family detection, leaving scheme_top rank {章:1,篇:2}
        # inverted.  Appending the tree's own headings (normalized-title
        # dedup against the linked set, document order preserved) gives the
        # discovery the full evidence set.  Gate: only when the base
        # detection did NOT already confirm a chapter family top — books
        # whose 编/章/节 hierarchy is confirmed keep ① behaviour
        # (weihai: top=chapter already; augmenting its tree headings added
        # junk scheme tokens and regressed 7 rows).
        if _R46_MODEL_HEADING_AUGMENT:
            _base_top_fam = (toc_model.get("top") or {}).get("family")
            if _base_top_fam != "chapter":
                _seen_titles = {_normalize_title(e.get("title", ""))
                                for e in linked_entries if isinstance(e, dict)}
                _aug: list[dict] = []

                def _walk_heads(_n: dict) -> None:
                    if _n.get("type") == "text" and _n.get("title"):
                        _nt = _normalize_title(_n["title"])
                        if _nt and _nt not in _seen_titles:
                            _seen_titles.add(_nt)
                            _loc = _n.get("location") or []
                            _aug.append({"title": _n["title"],
                                         "page": (_loc[0].get("page") if _loc else 0) or 0})
                    for _c in _n.get("children", []):
                        _walk_heads(_c)

                _walk_heads(text_tree)
                if _aug:
                    toc_model = build_toc_level_model(
                        linked_entries + _aug, page_types=_ptypes)
        # S6 data source: PDF outline persisted by the inference stage into
        # the elements JSON (empty for JSON-source / pre-M2 documents).
        bookmarks = raw_data.get("bookmarks") if isinstance(raw_data, dict) else None
        if get_rule("levels.inference.mode") == "viterbi":
            # M2 global path inference (toc-self-learning-loop §2.5); the
            # default pack keeps the M1 pointwise fusion above.
            from vlm_viterbi import infer_levels_viterbi
            text_tree, vlm_decisions = infer_levels_viterbi(
                text_tree, toc_level_map, toc_canonical_pages, toc_model,
                bookmarks=bookmarks)
        else:
            text_tree, vlm_decisions = validate_title_levels(
                text_tree, toc_level_map, toc_canonical_pages, toc_model,
                bookmarks=bookmarks)
        # Drive the back-matter section (修订说明 / 条文说明) from its own
        # TOC: link its entries to the sub-chapter nodes and correct their
        # levels, so the section is structured consistently with the main
        # body.  No-op when there is no back-matter TOC.
        text_tree, toc_data = apply_back_matter_toc(text_tree, toc_data)
        # ── Type-first class level pipeline (S01 → R01 → O01 → O02) ─
        # Collapse per-point drift inside every class (S01; the TOC level
        # map doubles as the class anchor when levels.sibling_anchor is
        # on), rank the distinct classes strictly (R01), reconcile
        # numbering-vs-document order at the level only (O01), and record
        # 第X sequence gaps (O02).  New stages are default-off; with them
        # off this is the §2.8 align pass
        # (docs/toc-self-learning-loop.md §2.9).  Nodes are never moved —
        # the rebalance below re-nests in document order and asserts the
        # per-parent sibling order (§2.9 F01).
        text_tree, align_decisions = run_class_level_pipeline(
            text_tree, level_anchor=toc_level_map, toc_entries=linked_entries)
        vlm_decisions.extend(align_decisions)
        text_tree = rebalance_tree(text_tree)
    else:
        # No TOC at all — try to build one from body
        toc_data = align_toc_and_body(text_tree, toc_data, toc_metadata)
        if get_rule("levels.inference.mode") == "viterbi":
            # Without a TOC the global pass still helps with S1/S3/S5(+S6/S7)
            # and the nesting transitions; the default pack never runs it
            # here, exactly as before M2.  The tree was already nested by the
            # draft levels, so the rewritten levels need a rebalance (the TOC
            # branch rebalances below its validation for the same reason).
            from vlm_viterbi import infer_levels_viterbi
            bookmarks = raw_data.get("bookmarks") if isinstance(raw_data, dict) else None
            text_tree, vlm_decisions = infer_levels_viterbi(
                text_tree, {}, {}, None, bookmarks=bookmarks)
            text_tree = rebalance_tree(text_tree)
        text_tree, toc_data = apply_back_matter_toc(text_tree, toc_data)
        # Same pipeline as the TOC branch, without the TOC anchor.  Re-nest
        # unconditionally (§2.9 F01 construct-time re-nest): when no stage
        # moved a node this is an identity rebuild (same stack algorithm as
        # construct_by_level), and it also re-nests the level corrections
        # apply_back_matter_toc made above, which change levels in place
        # without re-nesting.
        text_tree, align_decisions = run_class_level_pipeline(text_tree)
        text_tree = rebalance_tree(text_tree)
        vlm_decisions.extend(align_decisions)

    # ── R21 TOC skeleton materialize (tree.toc_skeleton_materialize) ──
    # Slice books: materialize the whole-book TOC skeleton (卷/编 shells of
    # the other slices, re-anchored by TOC parent links) into the tree.
    # Runs after the LAST rebalance (document-order re-nesting would
    # otherwise undo it) and before the second finalize assigns node ids.
    text_tree = materialize_toc_skeleton(text_tree, toc_data)

    # ── R23 TOC line materialize (tree.toc_line_text_split) ───────
    # In-slice P3: unlinked entries whose line the body prints verbatim
    # materialize at that line's position (level: TOC level, dotted depth
    # floors it).
    # Runs after the final align so the gate is the aligner's own
    # linked-state verdict, and before the second finalize assigns ids
    # to the nodes created here.
    # ── R25-C TOC listing salvage (tree.toc_listing_salvage) ──────
    # Glued listing lines lost their tail entries in the frozen TOC;
    # recover them right before the materialize pass that anchors them.
    _salvage_glued_toc_listing_entries(elements, toc_data)

    # R30-A: the special-block scan (tree.toc_materialize_special_sites)
    # wants the build's original in-place block list: the local
    # ``elements`` was rebound by the type filter and
    # merge_cross_page_tables above, while the prototype
    # (_r30/proto_a.py) counted hits on raw blocks after the build's
    # in-place edits, which is exactly what this list still is here.
    text_tree = materialize_toc_lines_in_tree(
        text_tree,
        toc_data,
        special_blocks=(raw_data["blocks"]
                        if isinstance(raw_data, dict) and "blocks" in raw_data
                        else raw_data),
    )

    # ── R51 ④ stranded-leaf heading repair ─────────────────────────
    # Fully-titled leaf headings stranded in wrong subtrees with wrong
    # levels (77552 第 3/11/15/19 章 rows, 4.1.2) — re-home them.  Runs
    # AFTER every materialize pass: 77552's stranded leaves only enter
    # the tree via materialize_toc_lines_in_tree, so an in-align call
    # never sees them (bisect probe _r51/probe77552_pipeline.log).
    # Guards: clean short 第 N 章 rows, numbered leaves with a text tail
    # and heading-like (≤40 char) content — keeps 74324's author-tail
    # junk chapter rows and shandong's numeric paragraph fragments out.
    _repair_stranded_leaf_headings(text_tree)

    # ── Split clause-level text (X.0.Y) into child nodes ─────────
    # Uses the TOC clause entries (linked via node_ids) to carve numbered
    # paragraphs out of chapter/body text nodes into their own nodes.
    # Runs after level correction/rebalance and before ordered-list extraction.
    split_clauses_into_nodes(text_tree, toc_data)

    # Extract ordered lists from leaf text nodes (purely additive)
    extract_ordered_lists(text_tree)

    # ── Re-finalize node ids after post-alignment mutations ──────
    # clause_split / extract_ordered_lists add nodes after the finalize
    # above; children created there inherit their parent's block ids, so
    # their creation-time ids collide with it.  A second finalize resolves
    # every collision against the FINAL tree so each node carries a unique
    # id (docs/toc-standard.md invariant V2); already-unique ids are
    # recomputed to the same value.  TOC entries that referenced ids the
    # re-hash changed ride along via the returned remap.
    remap = finalize_node_ids(text_tree)
    for entry in (toc_data or {}).get("entries", []):
        if entry.get("node_ids"):
            entry["node_ids"] = [remap.get(str(n), str(n)) for n in entry["node_ids"]]

    # R31-A: materialized page-order fix ACROSS children lists
    # (tree.toc_materialize_page_lift).  Runs on the FINISHED tree, like the
    # ablation (_r31/proto_b.py mode c scored build output): after
    # clause_split / ordered lists / re-finalize no later pass can splice a
    # fresh part back across a page boundary.
    if get_rule("tree.toc_materialize_page_lift"):
        _lift_materialized_page_order(text_tree)

    # R32-B: same-page ties the TOC's own row order contradicts
    # (tree.toc_materialize_page_tie).  Runs right after R31-A: its input
    # already holds the page order, and the tie landing is page-first so
    # nothing here can re-create an R31-A page drop.
    if get_rule("tree.toc_materialize_page_tie"):
        _lift_materialized_page_tie(text_tree, (toc_data or {}).get("entries") or [])

    # R35-A: string-tie backfill in page-equal runs (tree.toc_materialize_
    # tie_string).  Runs on the finished tree right after R32-B: the tiekey
    # order it restores is a within-run property, and both landing shapes
    # (page-first parent-list slot, head-of-member) are page-pinned so no
    # R31-A page drop is re-created.
    if get_rule("tree.toc_materialize_tie_string"):
        _lift_materialized_tie_string(text_tree)

    # Build output: always wrap with tree+toc for consistency
    output = {
        "tree": text_tree,
        "toc": toc_data if toc_data else {"ranges": [], "entries": [], "page_types": {}},
        # ── Supplement double-write ───────────────────────────
        # Header / footer / page-number / footnote nodes are page furniture,
        # not body content.  They stay under tree children for backward
        # compatibility, but are ALSO exposed here as a flat list so
        # downstream consumers (Markdown exporters, knowledge-platform
        # pushes) can skip them without walking the root's children.
        # The entries are the very same node objects, serialized twice.
        "supplements": supplements,
    }
    # VLM level-validation decisions (for VLM-accuracy measurement).  Stored
    # as plain dicts so the output stays JSON-serializable; the CLI writes
    # them to vlm_corrections.json and the API can surface them too.
    if vlm_decisions:
        from dataclasses import asdict
        output["vlm_decisions"] = [asdict(d) for d in vlm_decisions]

    # ── Pass through reference entries ────────────────────────
    if isinstance(raw_data, dict) and "reference" in raw_data:
        output["reference"] = raw_data["reference"]

    return output


def construct_json_tree(input_file, output_dir, txt_dir):
    """File-based entry point for CLI (build_tree.sh).

    Reads inference output from *input_file*, builds the tree via
    :func:`build_tree_from_raw`, and writes the result to *output_dir*
    plus a text preview to *txt_dir*.
    """
    with open(input_file, 'r', encoding='utf-8') as f:
        raw_data = json.load(f)

    output = build_tree_from_raw(raw_data)

    with open(os.path.join(output_dir, os.path.basename(input_file)), 'w', encoding='utf-8') as f:
        json.dump(output, f, ensure_ascii=False, indent=4)

    # ── VLM level-correction log (for VLM-accuracy measurement) ──
    # The decisions are plain dicts (see build_tree_from_raw).  Write them to
    # a dedicated log so VLM level errors can be audited and fed back into
    # VLM training.
    vlm_decisions = output.get("vlm_decisions")
    if vlm_decisions:
        from vlm_validation import write_correction_log_dicts
        correction_log_path = os.path.join(output_dir, "vlm_corrections.json")
        write_correction_log_dicts(vlm_decisions, correction_log_path)

    # ── Text preview ─────────────────────────────────────────
    def traverse_tree(node, depth=0, lines_list=None):
        if lines_list is None:
            lines_list = []
        indent = ' ' * (depth * 4)
        title = node.get('title', 'N/A')
        data = node.get('content', '')
        if not data:
            data = ""
        data_preview = data[:30] + ('...' if len(data) > 30 else '')
        line = f"{indent}{title}|{data_preview}"
        lines_list.append(line)
        children = node.get('children', [])
        for child in children:
            traverse_tree(child, depth + 1, lines_list)
        return lines_list

    tree_lines = traverse_tree(output["tree"])
    txt_file = os.path.join(txt_dir, os.path.basename(input_file)[:-4] + "txt")
    with open(txt_file, 'w', encoding='utf-8') as f:
        for line in tree_lines:
            f.write(line + '\n')


def parse_args():
    parser = argparse.ArgumentParser(description="Build JSON trees from post-processing inference outputs.")
    parser.add_argument("--input-dir", required=True, help="Directory containing inference output JSON files.")
    parser.add_argument("--output-dir", required=True, help="Directory used to store complete JSON trees.")
    parser.add_argument("--txt-dir", required=True, help="Directory used to store text tree previews.")
    return parser.parse_args()


def main():
    args = parse_args()
    os.makedirs(args.output_dir, exist_ok=True)
    os.makedirs(args.txt_dir, exist_ok=True)
    for file in sorted(os.listdir(args.input_dir)):
        if not file.endswith(".json"):
            continue
        input_file = os.path.join(args.input_dir, file)
        construct_json_tree(input_file, args.output_dir, args.txt_dir)


if __name__ == "__main__":
    main()
