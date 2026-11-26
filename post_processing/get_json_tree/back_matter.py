"""back matter — split from get_json_tree.py (docs/refactor_giant_files.md)."""

import re

from toc_rules import get_rule

from .node_ids import _normalize_title


# A node whose page is this far from its title's canonical body page is a
# back-matter duplicate.  The real chapter is always within a few pages of its
# canonical page (even when the entry was relinked to the first clause), while
# the 修订说明 duplicate sits 100+ pages later.
# Runtime consumers read ``alignment.back_matter_page_tolerance`` from the TOC
# rule pack (toc_rules); this constant stays for the import surface and is
# pinned equal to the default pack by post_processing/test_toc_rules.py.
_BACK_MATTER_PAGE_TOLERANCE = 10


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

    # 3b. levels.contiguous (docs/toc-standard.md §4 修订, 不变式 V6):
    # renumber every titled text node so its level equals its tree depth
    # (child = parent + 1) — 章L2→节L5 跳级不再作为合法形状保留。
    if get_rule("levels.contiguous"):
        _renumber_contiguous(tree)

    # 4. Document-order invariant (§2.9 F01): re-attaching must never
    #    reorder siblings — within every parent the text-title children
    #    keep the order of the original collection.  (Across parents the
    #    global DFS order may legitimately change when levels nest.)
    _assert_sibling_document_order(tree, ordered_text_nodes)

    return tree


def _renumber_contiguous(tree: dict) -> None:
    """Assign every titled text node ``level = 1 + parent depth``.

    In-place; non-text nodes keep their levels (they are reset/cleaned by
    their own stage). Root-level titled nodes become level 1.
    """

    def _walk(node: dict, depth: int) -> None:
        for child in node.get("children", []):
            if child.get("type") == "text" and child.get("title"):
                child["level"] = depth
                _walk(child, depth + 1)
            else:
                _walk(child, depth)

    _walk(tree, 1)


def _assert_sibling_document_order(tree: dict, ordered_text_nodes: list) -> None:
    """Fail loud when a re-attach reordered siblings (§2.9 F01).

    ``ordered_text_nodes`` is the document-order collection the stack
    rebuild consumed; every parent's text-title children must appear in
    that same relative order.
    """
    original_index = {id(node): i for i, node in enumerate(ordered_text_nodes)}

    def _walk(node: dict) -> None:
        last = -1
        for child in node.get("children", []):
            index = original_index.get(id(child))
            if index is not None:
                if index < last:
                    raise RuntimeError(
                        "rebalance_tree re-ordered siblings: document order "
                        "must never change, only levels "
                        "(docs/toc-self-learning-loop.md §2.9)")
                last = index
            _walk(child)

    _walk(tree)


def _node_first_page(node: dict):
    loc = node.get("location", [])
    return loc[0].get("page", 0) if loc else 0


def _node_last_page(node: dict):
    loc = node.get("location", [])
    return max((l.get("page", 0) for l in loc), default=0)


def _node_y0(node: dict):
    """Normalized top-edge (y0) of the node's first location, or None."""
    loc = node.get("location", [])
    if not loc:
        return None
    bbox = loc[0].get("bbox", [])
    return bbox[1] if len(bbox) >= 4 else None


def _merge_node_into(target: dict, source: dict) -> list:
    """Fold *source* into *target*: append content/locations/block ids.
    Returns *source*'s children so the caller can re-home them under
    *target* (kept separate because in the parent-child case *target*'s
    children list is the very list being filtered).  *source* itself is
    dropped by the caller.  No body text is lost — only the duplicate heading."""
    target["content"] = (target.get("content", "") or "") + (source.get("content", "") or "")
    target.setdefault("location", []).extend(source.get("location", []))
    target.setdefault("block_index", []).extend(source.get("block_index", []))
    tgt_bids = target.setdefault("block_ids", [])
    for bid in source.get("block_ids", []):
        if bid not in tgt_bids:
            tgt_bids.append(bid)
    return source.get("children", [])


def _is_running_header_dup(earlier: dict, later: dict) -> bool:
    """True when *later* is a running-header repeat of *earlier*: same
    normalized title, on the page right after earlier's last page, and
    positioned at the top of its page (y0 < 0.15).  Legitimate same-title
    sections (e.g. per-chapter 参考文献, per-machine 1.概述 in a multi-topic
    book) are spaced by several pages and/or mid-page, so they never match."""
    if earlier.get("type") != "text" or later.get("type") != "text":
        return False
    if earlier.get("title", "").strip() == "Default Title":
        return False
    norm = _normalize_title(earlier.get("title", ""))
    if not norm:
        return False
    if _normalize_title(later.get("title", "")) != norm:
        return False
    if _node_first_page(later) != _node_last_page(earlier) + 1:
        return False
    y0 = _node_y0(later)
    return y0 is not None and y0 < 0.15


# R20-a: a bare numbered heading fragment — the whole title is exactly a
# 「第X编/卷/篇/章/节」token (a per-编 contents-page header misclassified as a
# body heading), e.g. 「第三编」 sitting 2 pages before its 「第三编 人口」.
_BARE_NUMBERED_RE = re.compile(r"^第([一二三四五六七八九十百千零〇\d]+)([卷编篇章节])\s*$")


def _merge_numbered_fragments(tree: dict) -> None:
    """R20-a: fold each bare numbered heading fragment into its named sibling.

    In document (DFS) order, when a text node A's whole title is a bare
    numbered token 「第X〈cls〉」 and the next text node B's title starts with
    the *same* token followed by a name, and B starts at most 2 pages after
    A's last page, A is the 编内目录页 header fragment of B: merge A into B
    (B stays the target — it owns the children) and re-home A's children
    under B *before* B's own children, preserving document order.

    Pairs where B lives inside A's subtree are SKIPPED: there A is the real
    body heading (its subtree is the whole 编) and B is the 编内目录页 title —
    folding A into B would make B its own child.  Mutates *tree*."""
    flat: list[dict] = []

    def _walk(node: dict) -> None:
        for child in node.get("children", []):
            if child.get("type") == "text":
                flat.append(child)
            _walk(child)

    _walk(tree)

    def _in_subtree(root: dict, node: dict) -> bool:
        for c in root.get("children") or []:
            if c is node or _in_subtree(c, node):
                return True
        return False

    merged_ids = set()
    for i in range(len(flat) - 1):
        a = flat[i]
        if id(a) in merged_ids:
            continue
        m = _BARE_NUMBERED_RE.match((a.get("title") or "").strip())
        if not m:
            continue
        b = flat[i + 1]
        token = f"第{m.group(1)}{m.group(2)}"
        title_b = (b.get("title") or "").strip()
        if not title_b.startswith(token) or title_b == token:
            continue
        if _node_first_page(b) > _node_last_page(a) + 2:
            continue
        if _in_subtree(a, b):
            continue  # A is the real body heading, B its own 目录页 — skip
        rehom = _merge_node_into(b, a)
        if rehom:
            b["children"] = rehom + list(b.get("children", []))
        merged_ids.add(id(a))
    if not merged_ids:
        return

    def _prune(node: dict) -> None:
        children = node.get("children", [])
        children[:] = [c for c in children if id(c) not in merged_ids]
        for child in children:
            _prune(child)

    _prune(tree)


def _clean_tree_noise(tree: dict) -> dict:
    """Remove tree noise: placeholder 'Default Title' nodes and running-header
    duplicate headings.  Two conservative rules (never drop real content):

    1. 'Default Title' nodes — text that appeared before the first heading
       (a standard-number line, a repeated document title).  Dropped when the
       content is empty or short (< 20 normalized chars); children are
       re-parented in place.  Long content is kept (it may be a real preface
       or an entire title-less document).

    2. Running-header duplicates — the same heading repeated at the top of
       the following page (a running header misclassified as a heading).
       Detected via _is_running_header_dup for (a) an immediate sibling and
       (b) a child of the same-titled parent (mis-leveled header).  The later
       node is merged into the earlier one, so its body text is preserved.

    Mutates and returns *tree*.
    """
    # ── Pass 1: drop 'Default Title' nodes with empty/short content ──
    def _drop_default_titles(children: list) -> None:
        kept = []
        for node in children:
            if (node.get("type") == "text"
                    and node.get("title", "").strip() == "Default Title"
                    and len(_normalize_title(node.get("content", ""))) < 20):
                kept.extend(node.get("children", []))  # re-parent children
            else:
                kept.append(node)
        children[:] = kept

    def _walk_drop(node: dict) -> None:
        children = node.get("children", [])
        if children:
            _drop_default_titles(children)
            for child in children:
                _walk_drop(child)

    _walk_drop(tree)

    # ── Pass 2: merge running-header duplicates ──
    def _walk_merge(node: dict) -> None:
        children = node.get("children", [])
        if not children:
            return
        # (a) child repeating the parent's title (mis-leveled running header).
        #     The re-homed grandchildren are appended AFTER the kept children
        #     so they stay under the parent (not lost to the list reset).
        if node.get("type") == "text":
            to_merge_ids = {id(c) for c in children if _is_running_header_dup(node, c)}
            if to_merge_ids:
                kept = []
                rehom = []
                for c in children:
                    if id(c) in to_merge_ids:
                        rehom.extend(_merge_node_into(node, c))
                    else:
                        kept.append(c)
                children[:] = kept + rehom
        # (b) immediate-sibling repeats: fold the later sibling into the
        #     earlier one and re-home its children under the earlier sibling.
        i = 0
        while i + 1 < len(children):
            if _is_running_header_dup(children[i], children[i + 1]):
                rehom = _merge_node_into(children[i], children[i + 1])
                children[i].setdefault("children", []).extend(rehom)
                children.pop(i + 1)
                # do not advance i: the earlier node may merge with the next
            else:
                i += 1
        for child in children:
            _walk_merge(child)

    _walk_merge(tree)

    # ── Pass 3 (R20-a): merge bare-numbered heading fragments into named nodes ──
    if get_rule("tree.numbered_fragment_merge"):
        _merge_numbered_fragments(tree)
    return tree


def _find_parent_node(root: dict, target: dict):
    """Return the parent of *target* within *root*, or None if not found."""
    def _walk(node: dict):
        for child in node.get("children", []):
            if child is target:
                return node
            found = _walk(child)
            if found is not None:
                return found
        return None
    return _walk(root)


def apply_back_matter_toc(tree: dict, toc_data: dict) -> tuple[dict, dict]:
    """Drive the back-matter section's tree from its own TOC.

    The back-matter section (e.g. 修订说明 / 条文说明) carries a secondary
    table of contents (``toc.back_matter_toc``) whose entries mirror the
    document's chapters but point at the section's sub-chapter nodes.  This
    function makes that section structurally consistent with the main body:

    1. Links each back-matter TOC entry to the sub-chapter node it points to
       (``node_ids`` / ``page_range`` / ``linked_body_*``), so the entries
       carry the same traceability as the main TOC entries.
    2. Corrects the sub-chapter node levels from the back-matter TOC:
       ``tree_level = section_level + back_matter_toc_level``.

    Both steps are no-ops when there is no back-matter TOC.  Mutates *tree*
    and *toc_data* in-place and returns them.
    """
    back_matter_entries = (toc_data.get("back_matter_toc") or {}).get("entries", [])
    if not back_matter_entries:
        return tree, toc_data

    # Collect all titled text nodes with their first page.
    all_text_nodes: list[dict] = []

    def _walk(node: dict):
        if node.get("type") == "text" and node.get("title"):
            loc = node.get("location") or []
            page = loc[0].get("page", 0) if loc else 0
            all_text_nodes.append({
                "node": node,
                "node_id": node.get("node_id", ""),
                "title": node["title"],
                "page": page,
            })
        for child in node.get("children", []):
            _walk(child)

    _walk(tree)

    bm_pages = [e.get("page", 0) for e in back_matter_entries if e.get("page", 0) > 0]
    if not bm_pages:
        return tree, toc_data
    bm_min_page = min(bm_pages)
    bm_max_node_page = max(
        (n["page"] for n in all_text_nodes if n["page"] >= bm_min_page),
        default=bm_pages[-1],
    )

    def _title_match(a: str, b: str) -> bool:
        na, nb = _normalize_title(a), _normalize_title(b)
        if not na or not nb:
            return False
        return na == nb or na in nb or nb in na

    sorted_entries = sorted(back_matter_entries, key=lambda e: e.get("page", 0))

    # page_range: from this entry's page to just before the next (last entry
    # extends to the end of the back-matter section).
    for i, entry in enumerate(sorted_entries):
        start = entry.get("page", 0)
        end = (sorted_entries[i + 1].get("page", 0) - 1
               if i + 1 < len(sorted_entries) else bm_max_node_page)
        if end < start:
            end = start
        entry["page_range"] = [start, end]

    # Link each entry to its sub-chapter node (page + title).
    linked: list[tuple[dict, dict]] = []
    for entry in sorted_entries:
        p = entry.get("page", 0)
        best = None
        # Primary: exact page + title match.
        for n in all_text_nodes:
            if (n["page"] == p and n["page"] >= bm_min_page
                    and _title_match(n["title"], entry.get("title", ""))):
                best = n
                break
        # Fallback: nearest page (within 2) + title match.
        if best is None:
            for n in sorted(all_text_nodes, key=lambda x: abs(x["page"] - p)):
                if abs(n["page"] - p) > 2 or n["page"] < bm_min_page:
                    break
                if _title_match(n["title"], entry.get("title", "")):
                    best = n
                    break
        if best is not None:
            entry["node_ids"] = [best["node_id"]]
            entry["linked_body_title"] = best["title"]
            entry["linked_body_page"] = best["page"]
            entry["linked_score"] = 1.0
            linked.append((entry, best["node"]))
        else:
            entry["node_ids"] = []
            entry["linked_body_title"] = None
            entry["linked_body_page"] = None
            entry["linked_score"] = 0.0

    # Correct sub-chapter levels: tree_level = section_level + bm_level.
    if linked:
        section_node = _find_parent_node(tree, linked[0][1])
        section_level = section_node.get("level", 0) if section_node else 0
        for entry, node in linked:
            bm_level = entry.get("level", 1) or 1
            node["level"] = section_level + bm_level

    return tree, toc_data
