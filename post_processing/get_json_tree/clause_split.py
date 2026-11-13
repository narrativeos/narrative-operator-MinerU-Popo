"""clause split — split from get_json_tree.py (docs/refactor_giant_files.md)."""

import re
from page_type_detect import detect_layout_orientation, _extract_clause_number, _make_clause_title, build_toc_level_model, resolve_toc_level, _is_top_level_section, _GENERIC_NUMBERING_RE, _token_matches_top_family
from .node_ids import cp_init


# Separator tokens used to join body blocks inside a text node's ``content``.
_CLAUSE_SEG_SPLIT = re.compile(r"(<\|txt_split\|>|<\|txt_contd\|>)")


# A clause TOC entry's numbering looks like "3.0.1" (chapter 0 clause).
_CLAUSE_NUMBERING_RE = re.compile(r"^(\d{1,2})\.0\.(\d{1,2})$")


def _split_node_clauses(node: dict, clauses: list[dict]) -> int:
    """Split a text node's clause-level content into child nodes.

    The node's ``content`` is a run of body blocks joined by ``<|txt_split|>`` /
    ``<|txt_contd|>`` separators.  Each block that begins with a clause number
    (``X 0 Y``) starts a new clause.  This function carves those clauses out of
    the node and appends them as level+1 text children, so that e.g. the
    "3 基本规定" chapter node no longer swallows 3.0.1..3.0.14 in one blob.

    Titles and traceability (``block_id`` / ``page`` / ``bbox`` /
    ``block_id``) are taken from the matching TOC clause entry when
    available; otherwise the title is synthesized from the clause text.

    The node keeps only the preamble (text before the first clause) as its own
    content.  Existing non-clause children (tables, images, ...) are preserved
    after the new clause children.

    Returns the number of clause children created (0 when the node has fewer
    than two clause starts and is left untouched).
    """
    content = node.get("content", "")
    if not content:
        return 0

    # Split into (segment, separator) pairs, preserving the original separators
    # so each clause's content is byte-identical to the source slice.
    parts = _CLAUSE_SEG_SPLIT.split(content)
    segments = []
    separators = []
    for i in range(0, len(parts), 2):
        segments.append(parts[i])
        if i + 1 < len(parts):
            separators.append(parts[i + 1])

    # Detect clause starts: a segment whose leading tokens parse as X 0 Y.
    clause_starts = []  # list of (segment_index, (chapter, clause, num_tokens))
    for i, seg in enumerate(segments):
        cn = _extract_clause_number(seg)
        if cn:
            clause_starts.append((i, cn))
    if len(clause_starts) < 2:
        return 0

    # Index the linked TOC clause entries by (chapter, clause) for title lookup.
    toc_by_num: dict[tuple[int, int], dict] = {}
    for e in clauses:
        m = _CLAUSE_NUMBERING_RE.match(e.get("numbering") or "")
        if m:
            toc_by_num[(int(m.group(1)), int(m.group(2)))] = e

    parent_level = node.get("level", 1)
    new_children = []
    for idx, (seg_i, (ch, cl, num_tokens)) in enumerate(clause_starts):
        end_seg = clause_starts[idx + 1][0] if idx + 1 < len(clause_starts) else len(segments)

        # Reconstruct the clause content from its segment range.
        clause_content = segments[seg_i]
        for k in range(seg_i, end_seg - 1):
            clause_content += separators[k] + segments[k + 1]

        entry = toc_by_num.get((ch, cl))
        if entry:
            title = entry.get("title") or _make_clause_title(segments[seg_i], ch, cl, num_tokens)
            loc = entry.get("bbox")
            page = entry.get("page")
            block_index = entry.get("block_index")
            src_id = entry.get("block_id")
        else:
            title = _make_clause_title(segments[seg_i], ch, cl, num_tokens)
            loc = page = block_index = src_id = None

        child = cp_init(
            cp_type="text",
            title=title,
            content=clause_content,
            level=parent_level + 1,
            location=[{"bbox": loc, "page": page}] if loc else [],
            block_index=[block_index] if block_index is not None else [],
            block_ids=[src_id] if src_id else [],
        )
        child["children"] = []
        new_children.append(child)

    # Keep only the preamble (segments before the first clause) in the node.
    first_clause_seg = clause_starts[0][0]
    if first_clause_seg > 0:
        preamble = segments[0]
        for k in range(0, first_clause_seg - 1):
            preamble += separators[k] + segments[k + 1]
        node["content"] = preamble
    else:
        node["content"] = ""

    # Clause children come first; pre-existing children (tables, images, ...)
    # are preserved after them.
    node["children"] = new_children + node.get("children", [])
    return len(new_children)


def split_clauses_into_nodes(tree: dict, toc_data: dict) -> dict:
    """Split clause-level text (X.0.Y) out of body nodes into child nodes.

    Uses the TOC clause entries (``source == "clause"``, already linked to their
    owning tree node via ``node_ids`` by :func:`_link_clause_entries_to_tree`)
    to provide clean titles and traceability.  Content boundaries are detected
    by scanning each node's content segments for a leading clause number, which
    is robust to the block-id / segment-index mismatch that arises from the
    leading title block.

    A text node is split when its content contains at least two clause starts
    (detected by :func:`_extract_clause_number`), regardless of whether the TOC
    carries entries for them.  This covers both the main body chapters (whose
    clauses are listed in the TOC) and back-matter such as the 修订说明 section
    (whose clause references are not in the TOC).  Single-clause or clause-free
    nodes are left untouched.  The operation is idempotent: after a split the
    parent keeps only its preamble and each clause child holds a single leading
    clause number, so a second pass finds fewer than two clause starts and does
    nothing.

    Must run after ``align_toc_and_body`` (so clause entries carry ``node_ids``)
    and after ``rebalance_tree`` (so the structure is final), and before
    ``extract_ordered_lists`` (so ordered lists are extracted from the new
    clause nodes).

    Mutates ``tree`` in place and returns it.
    """
    entries = toc_data.get("entries", []) if toc_data else []

    # Map node_id -> list of linked clause entries (used for titles/traceability).
    node_clauses: dict[str, list[dict]] = {}
    for e in entries:
        if e.get("source") != "clause":
            continue
        for nid in e.get("node_ids", []):
            node_clauses.setdefault(nid, []).append(e)

    def walk(node: dict) -> None:
        if node.get("type") == "text" and node.get("content"):
            # _split_node_clauses returns 0 (no-op) when the content has fewer
            # than two clause starts, so it is safe to call for every text node.
            _split_node_clauses(node, node_clauses.get(node.get("node_id"), []))
        for child in node.get("children", []):
            walk(child)

    walk(tree)
    return tree
