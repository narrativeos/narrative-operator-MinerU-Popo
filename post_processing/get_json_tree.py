import os
import json
import argparse
import re
import difflib
from table_merge_utils import merge_cross_page_tables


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

def cp_init(cp_type="",title="",metadata="",content="",level=-1,location=None,block_ids=None,source_block_ids=None):
    # Create a component
    cp = {
        'type': cp_type,
        'title': title,
        'metadata': metadata,
        'content': content,
        'level': level,
        'location': [] if not location else location,
        'block_ids': [] if not block_ids else block_ids,
        'source_block_ids': [] if source_block_ids is None else source_block_ids,
    }
    return cp


def _normalize_title(title: str) -> str:
    """Normalize title for fuzzy matching: remove spaces, punctuation, common prefixes."""
    t = title.strip()
    t = re.sub(r'\s+', '', t)
    t = re.sub(r'[……\.·,，、。；;：:（）()【】\[\]]', '', t)
    return t


def _lcs_ratio(a: str, b: str) -> float:
    """Longest Common Subsequence ratio between two strings."""
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def _toc_numbering_depth(title: str) -> int:
    """Derive 1-based heading depth from title numbering pattern.

    Unlike _infer_level_from_title() which returns fixed level values (3-7),
    this returns the logical nesting depth starting from 1 for use in
    tree hierarchy construction.

    "第1篇 基础" → 1  (top-level part)
    "第1章 概述" → 2  (chapter under part, or top-level in books without 篇)
    "1.1 背景"   → 3  (section under chapter)
    "1.1.1 定义" → 4  (subsection)
    "一、绪论"   → 2  (Chinese numbered heading)
    "附录A"      → 2  (appendix)
    "参考文献"    → 2  (references)
    "1. 概述"    → 2  (basic numbered)
    "概述"       → 1  (unnamed, default)
    """
    # 篇 is the highest level in Chinese technical books
    if re.search(r"第[一二三四五六七八九十百千\d]+篇", title):
        return 1
    # 章 is typically depth 2 (under 篇) or depth 1 (without 篇)
    if re.search(r"第[一二三四五六七八九十百千\d]+章", title):
        return 2
    # ── Numbered sections: ORDER MATTERS ──────────────────────
    # Patterns must be checked from most-specific (most dots) to
    # least-specific.  "1.1.1" matches all three; "1.1" matches
    # the last two; "1." matches only the last.
    # X.X.X → depth 4 (detailed subsection)
    if re.match(r"\d+\.\d+\.\d+", title):
        return 4
    # X.X → depth 3 (section)
    if re.match(r"\d+\.\d+", title):
        return 3
    # X. or X) or X、 → depth 2 or 3, conservative: 2
    if re.match(r"\d+[\.\)、．]", title):
        return 2
    # Chinese numbered: 一、 二、 etc.
    if re.match(r"[一二三四五六七八九十]+[、．]", title):
        return 2
    # 附录 / 参考文献 / 索引 etc. → depth 1 (top-level sections)
    if re.match(r"(附录|参考文献|索引|后记|序言|前言)", title):
        return 2
    # Plain number prefix → depth 2 (moderate confidence)
    if re.match(r"\d+", title):
        return 2
    return 1  # default: unnumbered top-level heading


def _collect_body_titles(tree: dict) -> list[dict]:
    """Collect all body title nodes from the tree with their page info."""
    titles = []

    def walk(node):
        if node.get("type") == "text" and node.get("title"):
            level = node.get("level", -1)
            if level > 0:
                # Get the first page from location
                loc = node.get("location", [])
                page = loc[0].get("page", 0) if loc else 0
                titles.append({
                    "title": node["title"],
                    "level": level,
                    "page": page,
                    "block_ids": node.get("block_ids", []),
                })
        for child in node.get("children", []):
            walk(child)

    walk(tree)
    return titles


def link_toc_to_body(tree: dict, toc_entries: list[dict]) -> list[dict]:
    """Link TOC entries to body chapter nodes via text similarity.

    Pure text matching approach — no VLM needed.
    - Level schemes differ between middle.json and TOC inference, so we don't filter by level.
    - Page numbers are used as a confidence boost (prefer closer pages), not a hard filter.
    - Normalized LCS ratio is the primary matching metric.

    Args:
        tree: The document tree (root node with children).
        toc_entries: List of TOC entries from extract_toc_entries_from_blocks.

    Returns:
        Updated toc_entries with "linked_body_title", "linked_body_page", "linked_score".
    """
    body_titles = _collect_body_titles(tree)
    if not body_titles:
        return toc_entries

    LCS_THRESHOLD = 0.70

    result = []
    for entry in toc_entries:
        entry_title = entry.get("title", "")
        norm_entry = _normalize_title(entry_title)

        # Skip entries that are too short (likely garbage)
        if len(norm_entry) < 4:
            result.append(dict(entry, linked_body_title=None, linked_body_page=None, linked_score=None))
            continue

        entry_page = entry.get("page", 0)

        best_score = 0.0
        best_match = None

        for bt in body_titles:
            norm_body = _normalize_title(bt["title"])
            if len(norm_body) < 4:
                continue

            # Fast path: exact match after normalization
            if norm_entry == norm_body:
                score = 1.0
            # Substring match (for truncated TOC entries)
            elif len(norm_entry) >= 6 and (norm_entry in norm_body or norm_body in norm_entry):
                score = 0.95
            else:
                score = _lcs_ratio(norm_entry, norm_body)

            # Page proximity bonus: prefer matches on nearby pages
            if entry_page > 0 and bt["page"] > 0:
                page_dist = abs(bt["page"] - entry_page)
                if page_dist <= 3:
                    score += 0.02  # Small bonus for page proximity
                elif page_dist <= 10:
                    score += 0.01

            if score > best_score:
                best_score = score
                best_match = bt

        linked_entry = dict(entry)
        if best_match and best_score >= LCS_THRESHOLD:
            linked_entry["linked_body_title"] = best_match["title"]
            linked_entry["linked_body_page"] = best_match["page"]
            linked_entry["linked_score"] = round(best_score, 3)
        else:
            linked_entry["linked_body_title"] = None
            linked_entry["linked_body_page"] = None
            linked_entry["linked_score"] = None

        result.append(linked_entry)

    return result


def _build_toc_level_map(
    linked_toc_entries: list[dict],
    threshold: float = 0.85,
) -> dict[str, int]:
    """Build a mapping from normalized body title to TOC-inferred depth.

    Only entries with linked_score >= threshold are used to avoid
    polluting the level map with uncertain matches.

    Args:
        linked_toc_entries: TOC entries after link_toc_to_body().
        threshold: Minimum linked_score for a link to be considered reliable.

    Returns:
        Dict mapping normalized body title → 1-based toc depth.
    """
    level_map: dict[str, int] = {}
    for entry in linked_toc_entries:
        score = entry.get("linked_score")
        if score is None or score < threshold:
            continue
        body_title = entry.get("linked_body_title")
        if not body_title:
            continue
        toc_title = entry.get("title", "")
        depth = _toc_numbering_depth(toc_title)
        norm_key = _normalize_title(body_title)
        if norm_key and len(norm_key) >= 4:
            level_map[norm_key] = depth

    # Normalize: shift all depths so the minimum starts at 1.
    # _toc_numbering_depth returns chapter as depth 2 (assuming a 篇 above),
    # but many books have no 篇, so chapters should be depth 1.
    if level_map:
        min_depth = min(level_map.values())
        if min_depth > 1:
            shift = min_depth - 1
            level_map = {k: v - shift for k, v in level_map.items()}

    return level_map


def correct_levels_by_toc(tree: dict, linked_toc_entries: list[dict]) -> dict:
    """Correct body title levels using TOC-inferred hierarchy.

    Walks the tree DFS and overrides node levels where a reliable TOC link
    exists. Unlinked nodes get levels adjusted relative to their nearest
    linked ancestor (preserving the VLM's relative ordering).

    This is a no-op when there are no reliable TOC-body links.

    Args:
        tree: The document tree (root node).
        linked_toc_entries: TOC entries after link_toc_to_body().

    Returns:
        The same tree with corrected levels (mutated in-place).
    """
    level_map = _build_toc_level_map(linked_toc_entries)
    if not level_map:
        return tree  # No reliable TOC links → skip entirely

    def walk(node: dict, inherited_toc_depth: int, inherited_vlm_level: int):
        """Recursively correct levels with ancestor context.

        inherited_toc_depth: TOC depth of nearest linked ancestor (0=none).
        inherited_vlm_level: VLM level of nearest linked ancestor (0=none).
        """
        if node.get("type") == "text" and node.get("title"):
            vlm_level = node.get("level", -1)
            norm_title = _normalize_title(node.get("title", ""))
            toc_depth = level_map.get(norm_title)

            if toc_depth is not None:
                # Direct TOC match → hard override
                node["level"] = toc_depth
                inherited_toc_depth = toc_depth
                inherited_vlm_level = vlm_level if vlm_level > 0 else toc_depth
            elif inherited_toc_depth > 0 and vlm_level > 0:
                # No direct match but has a linked ancestor → preserve
                # the VLM's relative offset from that ancestor
                delta = vlm_level - inherited_vlm_level
                corrected = inherited_toc_depth + max(delta, 1)
                node["level"] = max(corrected, inherited_toc_depth + 1)
            # else: no linked ancestor in this branch → keep VLM level

        for child in node.get("children", []):
            walk(child, inherited_toc_depth, inherited_vlm_level)

    walk(tree, 0, 0)
    return tree


def rebalance_tree(tree: dict) -> dict:
    """Rebalance text-node hierarchy after level correction.

    Detaches all text-title nodes from the tree, then rebuilds parent-child
    relationships using the same stack-based algorithm as construct_by_level.
    Non-text nodes (tables, images, captions, supplements) are preserved
    under their original text-node parents.

    This ensures that after TOC level correction, every child text node has
    a strictly greater level than its parent.

    Args:
        tree: The document tree (mutated in-place).

    Returns:
        The rebalanced tree.
    """
    # 1. Collect text nodes in DFS reading order
    ordered_text_nodes: list[dict] = []

    def _collect_text_nodes(node: dict):
        for child in node.get("children", []):
            if child.get("type") == "text" and child.get("title"):
                ordered_text_nodes.append(child)
            _collect_text_nodes(child)

    _collect_text_nodes(tree)
    if not ordered_text_nodes:
        return tree

    # 2. Detach all text-title nodes from the tree (keep their non-text children)
    def _detach_text_nodes(node: dict):
        if "children" in node:
            node["children"] = [
                c for c in node["children"]
                if c.get("type") != "text" or not c.get("title")
            ]
            for child in node["children"]:
                _detach_text_nodes(child)

    _detach_text_nodes(tree)

    # 2b. Strip old text-title children from each collected node so the
    #     rebuild does not create duplicates.  Non-text children (tables,
    #     images, captions, etc.) are preserved under their original parent.
    for node in ordered_text_nodes:
        node["children"] = [
            c for c in node.get("children", [])
            if c.get("type") != "text" or not c.get("title")
        ]

    # 3. Rebuild text-node hierarchy via stack algorithm
    stack: list[dict] = [{"node": tree, "level": 0}]
    for node in ordered_text_nodes:
        level = node.get("level", -1)
        if level <= 0:
            level = 100  # sentinel: treat missing level as very deep

        while stack[-1]["level"] >= level:
            stack.pop()

        parent = stack[-1]["node"]
        parent.setdefault("children", []).append(node)
        stack.append({"node": node, "level": level})

    return tree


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
                    r"^(第[一二三四五六七八九十百千\d]+[篇章节部]|\d+(?:\.\d+)+|\d+[\.\)、．])",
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
    elements = merge_cross_page_tables(elements)
    
    # ── Merge adjacent title fragments ────────────────────────
    # OCR frequently splits a single heading across multiple
    # blocks: "第1篇" + "液压技术基础".  When two consecutive
    # title blocks appear without intervening body content they
    # are almost certainly fragments of the same heading.
    elements = _merge_adjacent_titles(elements)
    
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
            if element["type"] == "title" and element["level"] < 0:
                element["type"] = "text"

            if element["type"] == "title":
                cur_text_title = element['content']
                if cur_text_cp['title'] != "Default Title" or cur_text_cp['content'] != "":
                    text_components.append(cur_text_cp)
                src_block_id = element.get('source_block_id')
                src_block_ids_list = [src_block_id] if src_block_id else []
                cur_text_cp = cp_init(cp_type="text", title = cur_text_title, level = element['level'],
                    location = [{'bbox':element['bbox'], 'page':element['page']}],
                    block_ids = [element['id']],
                    source_block_ids = src_block_ids_list)

            elif element["type"] not in special_types + large_block_types + supplement_types:
                if element['contd'] >= 0:
                    contd_list.append(element['contd'])
                contd_label = '<|txt_contd|>' if element['id'] in contd_list else '<|txt_split|>'
                cur_text_cp['content'] = cur_text_cp['content'] + contd_label + element['content'] if cur_text_cp['content'] else element['content']
                cur_text_cp['location'].append({'bbox':element['bbox'], 'page':element['page']})
                cur_text_cp['block_ids'].append(element['id'])
                # Collect source_block_id for traceability
                src_id = element.get('source_block_id')
                if src_id and src_id not in cur_text_cp['source_block_ids']:
                    cur_text_cp['source_block_ids'].append(src_id)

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
    def add_special_elements(text_tree, elements):
        visual_components = []
        # Track which footnote/caption block ids have been linked to a parent
        linked_block_ids = set()
        for element in elements:
            # Skip TOC and copyright page blocks
            if element.get("page_type") in ("toc", "copyright"):
                continue
            if element['type'] in ['table', 'chart', 'image', 'seal', 'image_block']:
                locations = element.get('merged_locations', [{'bbox':element['bbox'], 'page':element['page']}])
                block_ids = element.get('merged_block_ids', [element['id']])
                # Collect source_block_ids for traceability (support both single and merged blocks)
                src_ids = element.get('merged_source_block_ids', [])
                if not src_ids:
                    src_id = element.get('source_block_id')
                    if src_id:
                        src_ids = [src_id]
                visual_component = cp_init(cp_type=element['type'], content = element['content'], level = element['image'],
                    location = locations, block_ids = block_ids, source_block_ids = src_ids)
                visual_component['children'] = []
                # Preserve image file path when available
                if element.get('img_path'):
                    visual_component['img_path'] = element['img_path']
                
                for elem in elements:
                    if elem['image'] == element['id']:
                        linked_block_ids.add(elem['id'])
                        # Create independent child node for caption/footnote
                        elem_src = elem.get('source_block_id')
                        elem_src_ids = [elem_src] if elem_src else []
                        child_cp = cp_init(
                            cp_type=elem['type'],
                            content=elem['content'],
                            level=elem.get('level', -1),
                            location=[{'bbox': elem['bbox'], 'page': elem['page']}],
                            block_ids=[elem['id']],
                            source_block_ids=elem_src_ids,
                        )
                        if 'caption' in elem['type']:
                            child_cp['title'] = elem['content']
                        if 'footnote' in elem['type']:
                            child_cp['metadata'] = elem['content']
                        if elem.get('img_path'):
                            child_cp['img_path'] = elem['img_path']
                        child_cp['children'] = []
                        visual_component['children'].append(child_cp)
                visual_components.append(visual_component)

        # Handle orphan footnote/caption blocks that were not linked to any parent image/table
        for element in elements:
            if element['type'] in ['image_footnote', 'table_footnote', 'image_caption', 'table_caption']:
                if element['id'] in linked_block_ids:
                    continue  # Already linked to a parent, skip
                # Create as a standalone visual component
                src_id = element.get('source_block_id')
                src_ids = [src_id] if src_id else []
                orphan_component = cp_init(
                    cp_type=element['type'],
                    content=element['content'],
                    level=element.get('image', -1),
                    location=[{'bbox': element['bbox'], 'page': element['page']}],
                    block_ids=[element['id']],
                    source_block_ids=src_ids,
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
                if visual_component['level'] in v_cp['block_ids']:
                    v_cp['children'].append(visual_component)
                    to_remove_ids.add(id(visual_component))
                    break  # Each component can only have one parent

        # Safely remove nested components from the top-level list
        visual_components = [vc for vc in visual_components if id(vc) not in to_remove_ids]
        
        def get_node_by_id(root, idx):
            if idx in root['block_ids']:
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
            
            idx = visual_component['level'] if visual_component['level'] >= 0 else find_former_title(elements, min(visual_component['block_ids']))
            tree_node = get_node_by_id(text_tree, idx)
            # If no parent found (e.g., no titles in document or before this component),
            # attach to root as a fallback
            if tree_node is None:
                tree_node = text_tree
            if tree_node:
                tree_node['children'].append(visual_component)

        return text_tree

    add_special_elements(text_tree, elements)


    def add_supplement(text_tree, elements):
        exist = []
        for element in elements:
            if element['type'] in supplement_types:
                title = f"Page {element['page']} - {element['type']}"
                cnt = 0
                while title in exist:
                    cnt += 1
                    title = f"Page {element['page']} - {element['type']} - {cnt}"
                exist.append(title)
                src_block_id = element.get('source_block_id')
                src_block_ids_list = [src_block_id] if src_block_id else []
                supp_component = cp_init(cp_type=element['type'], title = title, metadata = element['content'], content = element['content'],
                    location = [{'bbox':element['bbox'], 'page':element['page']}],
                    block_ids = [element['id']],
                    source_block_ids = src_block_ids_list)
                text_tree['children'].append(supp_component)

    add_supplement(text_tree, elements)

    # ── Set root title from resolved metadata ──────────────────
    doc_metadata = raw_data.get("metadata", {}) if isinstance(raw_data, dict) else {}
    if doc_metadata:
        resolved_title = doc_metadata.get("title", "")
        if resolved_title and not text_tree.get("title"):
            text_tree["title"] = resolved_title
        # Attach full metadata to root (in addition to the title field)
        text_tree["doc_metadata"] = doc_metadata

    # ── TOC-Body Linking ─────────────────────────────────────
    toc_entries = toc_data.get("entries", [])
    if toc_entries:
        linked_entries = link_toc_to_body(text_tree, toc_entries)
        toc_data["entries"] = linked_entries

        # ── TOC-Guided Level Correction ──────────────────────
        # Use TOC numbering hierarchy to correct VLM-assigned heading
        # levels, then rebalance the tree. Both are no-ops when there
        # are no reliable TOC-body links.
        text_tree = correct_levels_by_toc(text_tree, linked_entries)
        text_tree = rebalance_tree(text_tree)

    # Build output: always wrap with tree+toc for consistency
    output = {
        "tree": text_tree,
        "toc": toc_data if toc_data else {"ranges": [], "entries": [], "page_types": {}},
    }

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
