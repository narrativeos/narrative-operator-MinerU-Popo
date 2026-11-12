import os
import json
import argparse
import re
import difflib
import uuid
from collections import Counter
from table_merge_utils import merge_cross_page_tables
from table_decompose import (
    decompose_table_html,
    extract_table_grid,
    extract_table_toc,
)
from page_type_detect import (
    detect_layout_orientation,
    _extract_clause_number,
    _make_clause_title,
    build_toc_level_model,
    resolve_toc_level,
    _is_top_level_section,
    _GENERIC_NUMBERING_RE,
    _token_matches_top_family,
)
from extract_ordered_lists import extract_ordered_lists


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

# Deterministic node-id namespace: node_id = uuid5(NODE_ID_NAMESPACE, ...) so
# the same set of MinerU blocks always yields the same node id.
NODE_ID_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://narrativeos.dev/popo/node")


def compute_node_id(node_type: str, block_ids, title: str = "", page: int = 0) -> str:
    """Deterministic node id: uuid5 over the node's MinerU block ids.

    The hash input is the sorted, de-duplicated block_id set, so the id is
    independent of the order blocks were accumulated in.  The type prefix
    keeps nodes that share one block set (a table and its decomposed
    sub-tables inherit the parent's block ids) from colliding.  Nodes
    without any block id (root, synthetic nodes) fall back to a
    type|title|page hash so they stay deterministic as well.
    """
    ids = sorted({str(b) for b in (block_ids or []) if str(b)})
    if ids:
        return str(uuid.uuid5(NODE_ID_NAMESPACE, f"{node_type}:{','.join(ids)}"))
    return str(uuid.uuid5(NODE_ID_NAMESPACE, f"{node_type}:|{title}:|{page}"))


def finalize_node_ids(tree: dict) -> None:
    """Recompute every node's node_id from its final block_ids, in place.

    Text nodes accumulate blocks after cp_init, so the id computed at
    creation time can be stale.  Runs once the tree is fully assembled
    (before TOC alignment, which references node_ids).  Colliding ids
    (e.g. several sub-tables inheriting the same parent block ids) are
    disambiguated with a deterministic ``#k`` re-hash in document order.
    """
    used: dict[str, int] = {}

    def _walk(node: dict) -> None:
        loc = node.get("location") or []
        page = loc[0].get("page", 0) if loc else 0
        base = compute_node_id(node.get("type", ""), node.get("block_ids", []),
                               node.get("title", ""), page)
        if base in used:
            used[base] += 1
            node["node_id"] = str(uuid.uuid5(NODE_ID_NAMESPACE, f"{base}#{used[base]}"))
        else:
            used[base] = 0
            node["node_id"] = base
        for child in node.get("children", []):
            _walk(child)

    _walk(tree)


def cp_init(cp_type="",title="",metadata="",content="",level=-1,location=None,block_index=None,block_ids=None):
    # Create a component
    location = [] if not location else location
    cp = {
        'type': cp_type,
        'title': title,
        'metadata': metadata,
        'content': content,
        'level': level,
        'location': location,
        'block_index': [] if not block_index else block_index,
        'block_ids': [] if not block_ids else block_ids,
    }
    page = location[0].get('page', 0) if location else 0
    cp['node_id'] = compute_node_id(cp_type, cp['block_ids'], title, page)
    return cp


def _strip_latex(t: str) -> str:
    """Strip LaTeX markup so a body title matches its plain-text TOC counterpart.

    Body titles often carry LaTeX (``\\mathrm { S F _ { 6 } }``, ``$SF_6$``,
    ``\\text{...}``) while TOC titles are plain text (``SF6``).  Without this,
    the normalized titles diverge and fuzzy matching fails.  Normal titles
    (no backslash / brace / dollar / underscore) pass through unchanged.
    """
    t = re.sub(r'\\[A-Za-z]+', '', t)  # \mathrm, \text, \%, ...
    t = t.replace('$', '')             # math-mode delimiters
    t = re.sub(r'[{}]', '', t)         # braces
    t = t.replace('_', '')             # subscript markers
    return t


def _normalize_title(title: str) -> str:
    """Normalize title for fuzzy matching: remove spaces, punctuation, common prefixes."""
    t = title.strip()
    # Strip HTML/LaTeX markup tags (<sup>, <sub>, ...) — body titles often
    # carry them while TOC titles don't, which breaks substring/LCS matching.
    t = re.sub(r'<[^>]+>', '', t)
    t = _strip_latex(t)
    t = re.sub(r'\s+', '', t)
    t = re.sub(r'[……\.·,，、。；;：:（）()【】\[\]]', '', t)
    return t


def _lcs_ratio(a: str, b: str) -> float:
    """Longest Common Subsequence ratio between two strings."""
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


# ─── Source type helpers ───

def is_promoted_source(source: str) -> bool:
    """Check if a source is a promoted/synthetic TOC source (not original TOC)."""
    return source in ('body_promoted', 'toc_supplement', 'toc_extension')


# ─── Title filtering helpers ───

# 不应提升为 TOC 的标题模式（纯规则，不依赖特定内容）
EXCLUDED_TITLE_PATTERNS = [
    r'^\.{3,}$',  # 纯省略号 "..."
    r'^[……]{2,}$',  # 纯中文省略号 "……"
    r'^[A-Za-z]{1,4}$',  # 纯短英文 "OK"、"BRUNCH"
    r'^\d{1,3}$',  # 纯数字 "1"、"42"
    r'^[#\*]+$',  # 纯符号 "#*"
    r'^[A-Za-z\d]{1,4}$',  # 短英文+数字 "A1"、"X2"
]


def _is_vertical_block(bbox: list) -> bool:
    """判断块是否为竖排（高 > 宽）。

    Args:
        bbox: [x1, y1, x2, y2] 任意坐标系。

    Returns:
        True if the block is taller than it is wide (vertical text).
    """
    if len(bbox) < 4:
        return False
    w = abs(bbox[2] - bbox[0])
    h = abs(bbox[3] - bbox[1])
    return h > w


def _is_excluded_title(title: str, bbox: list = None, layout_orientation: str = 'horizontal') -> bool:
    """Check if a title should be excluded from TOC promotion using pure rules.
    
    Returns True if the title should NOT be promoted.
    All rules are content-agnostic (no specific keywords).
    """
    stripped = title.strip()
    
    # Rule 1: Empty or whitespace only
    if not stripped:
        return True
    
    # Rule 2: Pattern-based exclusions
    for pattern in EXCLUDED_TITLE_PATTERNS:
        if re.search(pattern, stripped):
            return True
    
    # Rule 3: Too short - count meaningful characters
    # Chinese chars, letters, digits are meaningful; punctuation/spaces are not
    meaningful_chars = len([c for c in stripped if c.isalnum() or '\u4e00' <= c <= '\u9fff'])
    if meaningful_chars < 4:
        return True
    
    # Rule 4: Title is mostly punctuation/symbols (< 50% meaningful)
    total_chars = len(stripped)
    if total_chars > 0 and meaningful_chars / total_chars < 0.5:
        return True
    
    # Rule 5: Title ends with common non-content suffixes (generic pattern)
    # e.g. "XXX包"、"XXX券"、"XXX卡" - single char suffix that suggests ads
    if len(stripped) <= 6 and stripped[-1] in ('包', '券', '卡', '册', '本'):
        # Only exclude if the title is very short and ends with these chars
        # Longer titles like "手工微缩模型：指尖上的微观绮梦" should pass
        if meaningful_chars <= 4:
            return True
    
    # Rule 6: 横排文档中，排除竖排块（书法、诗词等被误标为 title 的内容）
    if layout_orientation == 'horizontal' and bbox and _is_vertical_block(bbox):
        return True

    # Rule 7: Title ends with sentence-ending punctuation (。；：！？.!?;).
    # A real section heading is a short noun phrase; a "heading" that ends with
    # sentence punctuation is a body paragraph misclassified as a title by the
    # layout model (e.g. "7.3 随变压器装箱的文件应包括：" / "7.4 变压器在运输和
    # 贮存期间应防止受潮。").  Such nodes must not be promoted into the TOC.
    # (stripped is guaranteed non-empty by Rule 1 above.)
    if stripped[-1] in '。；：！？.!?;':
        return True

    return False


# ─── Page density helpers ───

MAX_TOC_ENTRIES_PER_PAGE = 3  # Max TOC entries allowed on same page


def _count_entries_on_page(page: int, promoted: list) -> int:
    """Count how many promoted entries are on the same page."""
    return sum(1 for e in promoted if e.get("page", 0) == page)


# ─── TOC Garbage Cleaning ───

# Keywords that indicate header/footer/metadata rather than real TOC content
_GARBAGE_KEYWORDS = [
    '主管', '主办', '协办', '出版', '发行', '印刷', '编辑',
    '责任编辑', '责任美编', '责任校对', '封面设计',
    '广告经营许可证', '邮发代号', '定价',
    '集团', '有限公司', '股份有限公司', '出版社',
]

# Canonical front/back-matter headings: short but unambiguous.  They are
# allowed to link by exact match below the 4-char floor (link_toc_to_body)
# and are exempt from the garbage cleaner's short-title rule.  Without this,
# "前言" (2 normalized chars) is never linked and then deleted as garbage.
# Compared against _normalize_title(...).lower().
_STRUCTURAL_HEADINGS = {
    "概述", "前言", "序言", "foreword", "preface", "后记", "跋",
    "索引", "index", "附录", "appendix", "参考文献", "references",
    "致谢", "acknowledgments", "术语", "缩略语", "符号",
    "编制说明", "条文说明", "修订说明",
}


def _is_garbage_toc_entry(entry: dict) -> bool:
    """Check if a TOC entry is garbage (header/footer/metadata incorrectly extracted).
    
    Returns True if the entry should be removed.
    
    Detection rules:
    1. Entry has no body link AND title is too long (>50 chars) - likely merged garbage
    2. Entry has no body link AND title contains garbage keywords (header/footer)
    3. Entry has no body link AND title is too short (<6 meaningful chars) - likely noise
    """
    title = entry.get("title", "")
    linked_score = entry.get("linked_score")
    source = entry.get("source", "")
    
    # Only clean original TOC entries, not promoted ones
    if source != "original":
        return False
    
    # If the entry is successfully linked to body, keep it
    if linked_score is not None and linked_score >= 0.7:
        return False

    # Numbered structural entries (第X章/篇/节/部, X.X.Y) are real TOC
    # entries, never garbage — keep them even when unlinked or when the
    # title contains content words like 出版/编辑/印刷/发行. A publishing
    # textbook has 出版 in nearly every chapter title, so the keyword rules
    # below would otherwise systematically delete unlinked chapters.
    # Garbage header/footer lines (e.g. "责任编辑：xxx", "出版：某某出版社",
    # "主管：xxx") never start with these structural numbering patterns.
    if re.match(r'(第[一二三四五六七八九十百千\d]+[篇章节部]|\d+(?:\.\d+)+)', title):
        return False

    # Canonical front/back-matter headings (前言/参考文献/附录...) are real TOC
    # entries even when short and unlinked — never garbage.
    if _normalize_title(title).lower() in _STRUCTURAL_HEADINGS:
        return False

    # Rule 1: Title is too long (>25 chars) and unlinked - likely merged garbage
    if len(title) > 25 and (linked_score is None or linked_score < 0.7):
        return True
    
    # Rule 2: Title contains garbage keywords (header/footer/metadata)
    # Only remove if the title is short AND mostly consists of the keyword
    # This avoids removing legitimate long titles that happen to contain keywords
    for keyword in _GARBAGE_KEYWORDS:
        if keyword in title:
            # For short keywords (<=2 chars), use stricter length check
            # For long keywords (>=4 chars), use ratio check
            if len(keyword) <= 2:
                # Short keywords like "主管", "主办" - remove if title is very short
                if len(title) <= 18:
                    return True
            else:
                # Long keywords like "集团有限公司" - use ratio check
                keyword_ratio = len(keyword) / len(title) if len(title) > 0 else 0
                if (len(title) <= 20 and keyword_ratio > 0.3) or len(title) <= 12:
                    return True
    
    # Rule 3: Title is too short (<6 meaningful chars) and unlinked - likely noise
    # BUT keep numbered chapter titles (e.g., 第2章 理论, 1.1 概述)
    if linked_score is None:
        meaningful = len([c for c in title if c.isalnum() or '\u4e00' <= c <= '\u9fff'])
        if meaningful < 6:
            # Check if it's a numbered chapter title pattern.
            # Includes bare "N Title" (e.g. "1 总则") — top-level chapters in
            # flat TOCs have no dot separator and can be very short.
            is_numbered = bool(re.match(r'(第[一二三四五六七八九十百千\d]+[篇章节部]|[1-9]\.\d+|\d+\s+\S)', title))
            if not is_numbered:
                return True
    
    return False


def _clean_garbage_toc_entries(entries: list[dict]) -> list[dict]:
    """Remove garbage TOC entries (header/footer/metadata incorrectly extracted).
    
    Args:
        entries: TOC entries after link_toc_to_body.
    
    Returns:
        Filtered list with garbage entries removed.
    """
    cleaned = []
    removed_count = 0
    for entry in entries:
        if _is_garbage_toc_entry(entry):
            removed_count += 1
        else:
            cleaned.append(entry)
    
    if removed_count > 0:
        print(f"[TOC Clean] Removed {removed_count} garbage entries")
    
    return cleaned


# ─── Unified numbering parsing ───

def _parse_numbering(title: str) -> tuple[str, int]:
    """Parse title numbering. Returns (numbering_string, level_count).

    Level count is the number of components in the numbering:
        "1.1.2 X"   → ("1.1.2", 3)
        "1.1 X"     → ("1.1",   2)
        "1. X"      → ("1",     1)
        "第1章 X"   → ("1",     1)
        "第1篇 X"   → ("1",     1)
        "X"         → ("",      0)
    """
    normalized = _normalize_numbering(title)
    match = re.match(r'(\d+(?:\.\d+)*)', normalized)
    if not match:
        return ('', 0)
    numbering = match.group(1)
    level = len(numbering.split('.'))
    return (numbering, level)


def _toc_numbering_depth(title: str, model: dict | None = None) -> int:
    """Derive 1-based heading depth for a body title, anchored to the model.

    Thin wrapper over page_type_detect.resolve_toc_level() so the
    body-promotion path uses the SAME top-down level model as the
    TOC-extraction path (single source of truth).  *model* is the dict from
    build_toc_level_model(); when None the per-title book-style fallback is
    used.

    Canonical front/back matter is always level 1; the confirmed top-level
    numbering family is level 1; dotted "N.N" is level 2, "N.N.N" level 3,
    etc.  This makes flat "N title" GB-standard chapters anchor at level 1
    and keeps the part/chapter/section hierarchy consistent with the
    TOC-extraction path.
    """
    return resolve_toc_level(title, model)


def _normalize_numbering(title: str) -> str:
    """Normalize title numbering by removing spaces between numbers and dots.
    
    Handles cases like "1. 1 X" → "1.1 X" and "1. 1. 2 X" → "1.1.2 X"
    which are common in MinerU extraction results.
    """
    # Remove spaces between digit, dot, and digit: "1. 1" → "1.1"
    normalized = re.sub(r'(\d+)\.\s+(\d+)', r'\1.\2', title)
    # Handle multiple levels: "1. 1. 2" → "1.1.2"
    normalized = re.sub(r'(\d+\.\d+)\.\s+(\d+)', r'\1.\2', normalized)
    return normalized


def _is_subsection(title_a: str, title_b: str) -> bool:
    """Check if title_a is a subsection of title_b.
    
    For example:
    - "1.1 X" is subsection of "1. X"
    - "1.1.1 X" is subsection of "1.1 X"
    - "2.1 X" is NOT subsection of "1. X"
    """
    num_a, _ = _parse_numbering(title_a)
    num_b, _ = _parse_numbering(title_b)
    
    if not num_a or not num_b:
        return False
    
    # title_a is subsection of title_b if num_a starts with num_b + "."
    return num_a.startswith(num_b + ".")


def _matches_top_family(title: str, model: dict | None = None) -> bool:
    """Whether a title carries the document's confirmed top-level style.

    Uses the model's top family (and, for the chapter family, the confirmed
    篇/章/节 rank) so only true top-level chapters match — 节 is a sub-level
    and does not.  Reuses page_type_detect._token_matches_top_family so the
    body-promotion path and the TOC-extraction path agree.
    """
    if not model or not model.get("top_family"):
        return False
    m = _GENERIC_NUMBERING_RE.match((title or "").strip())
    if not m:
        return False
    return _token_matches_top_family(m.group(), model["top_family"], model.get("top"))


def _toc_promotion_score(bn: dict, promoted_list: list, all_body_nodes: list,
                         model: dict | None = None) -> int:
    """Calculate promotion score for a body node to become a TOC entry.

    Higher score means more likely to be promoted.
    Score >= 3: promote as TOC entry
    Score < 3: skip (likely a subsection or content)

    Evidence types:
    - Title pattern strength (第X篇 > 第X章 > deeper numbering)
    - Top-level scheme match (when the document's numbering family is known)
    - Page gap from previous promoted entry
    - Same-page clustering (negative score)
    - Subsection detection (negative score)

    *model* is the top-down level model from build_toc_level_model(); the
    title depth is resolved through it so promotion scoring uses the same
    anchoring as the TOC-extraction path.
    """
    score = 0
    title = bn.get("title", "")
    level = _toc_numbering_depth(title, model)
    page = bn.get("page", 0)

    # Evidence 1: Title pattern strength (deeper numbering = weaker top signal)
    if re.search(r"第[一二三四五六七八九十百千\d]+篇", title):
        score += 4  # Strongest signal: main part
    elif re.search(r"第[一二三四五六七八九十百千\d]+章", title):
        score += 3  # Strong signal: chapter
    elif level == 4:  # deep subsection (X.X.X in book-style fallback)
        score += 2
    elif level == 3:  # mid-level section (X.X.X anchored / X.X fallback)
        score += 1
    elif level == 2:  # section (X.X anchored / X. fallback)
        score += 0  # Weak signal
    else:
        score += 0  # top-level (handled by Evidence 1b) or no numbering

    # Evidence 1b: matches the document's confirmed top-level numbering
    # style (e.g. flat "N 标题" GB-standard chapters) — strongest signal.
    if model and _matches_top_family(title, model):
        score += 4
    
    # Evidence 2: Page gap from previous promoted entry
    if promoted_list and page > 0:
        prev_page = promoted_list[-1].get("page", 0)
        page_gap = page - prev_page
        if page_gap >= 10:
            score += 1  # Large gap suggests new chapter
        elif page_gap >= 5:
            score += 0  # Medium gap
        elif page_gap >= 2:
            score += 0  # Small gap, neutral
        else:
            score -= 1  # Same page or very close, likely subsection
    
    # Evidence 3: Same-page clustering (negative)
    if promoted_list:
        same_page_count = sum(1 for p in promoted_list[-5:] if p.get("page", 0) == page)
        if same_page_count >= 2:
            score -= 3  # Too many entries on same page, likely subsections
    
    # Evidence 4: Subsection detection (strong negative)
    if promoted_list:
        prev_title = promoted_list[-1].get("title", "")
        if _is_subsection(title, prev_title):
            score -= 5  # Strong signal: this is a subsection, not a new TOC entry
    
    # Evidence 5: Early page bonus (book title, preface, etc.)
    if page <= 5 and not promoted_list:
        score += 4  # First few pages are likely book metadata
    elif page <= 8 and not promoted_list:
        score += 3  # Early pages, likely important sections
    
    return score


def _collect_body_titles(tree: dict) -> list[dict]:
    """Collect all body title nodes from the tree with their page info."""
    titles = []

    def walk(node):
        if node.get("type") == "text" and node.get("title"):
            level = node.get("level", -1)
            # Include level-0 title nodes.  The VLM sometimes labels real
            # chapter headings with level 0; the old `level > 0` filter made
            # those chapters invisible to the linker, which then matched the
            # duplicate chapter list in the back matter (修订说明/条文说明)
            # instead of the real chapter.  (Level < 0 nodes are synthetic
            # containers without a real heading and stay excluded.)
            if level >= 0:
                # Get the first page from location
                loc = node.get("location", [])
                page = loc[0].get("page", 0) if loc else 0
                bbox = loc[0].get("bbox") if loc else None
                titles.append({
                    "title": node["title"],
                    "level": level,
                    "page": page,
                    "block_index": node.get("block_index", []),
                    "bbox": bbox,
                })
        for child in node.get("children", []):
            walk(child)

    walk(tree)
    return titles


def link_toc_to_body(tree: dict, toc_entries: list[dict]) -> list[dict]:
    """Link TOC entries to body chapter nodes via text similarity.

    Pure text matching approach — no VLM needed.
    - Level schemes differ between middle.json and TOC inference, so we don't filter by level.
    - Normalized exact / substring / LCS similarity is the matching metric.
    - When a title is repeated verbatim (e.g. the chapter list duplicated in
      the 修订说明 / 条文说明 back matter), the earliest occurrence in reading
      order wins, so a chapter links to its real heading, not the back-matter
      copy.  Page numbers are NOT used to score matches: the TOC page is the
      printed page while the body node page is the PDF page (different
      coordinate systems, offset by the document's front-matter depth).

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
    # Numbering-assisted matching (applied in the loop below): when two titles
    # share the SAME non-empty numeric numbering (e.g. "4", "4.1"), the number
    # is the strongest identity signal.  Source documents sometimes reorder
    # words between the TOC and the body heading (e.g. TOC "4 验收流程及要求"
    # vs body "4 验收要求及流程"), which drops the raw LCS below LCS_THRESHOLD
    # and breaks the link — leaving the chapter's VLM level uncorrected and the
    # chapter nested under the wrong parent.  Accept such a match at a lower
    # floor.  The score must stay >= _build_toc_level_map's 0.85 threshold so
    # the corrected level actually propagates, and < 0.95/1.0 so genuine
    # substring/exact matches still win.
    _NUMBERING_ASSIST_FLOOR = 0.50
    _NUMBERING_ASSIST_SCORE = 0.90

    result = []
    for entry in toc_entries:
        entry_title = entry.get("title", "")
        norm_entry = _normalize_title(entry_title)
        entry_numbering, _ = _parse_numbering(entry_title)

        # Skip entries that are too short (likely garbage).
        # Exception 1: short entries with a numeric prefix (e.g. "1 总则" →
        # "1总则", 3 chars) are real top-level chapter titles — linking them
        # lets the garbage cleaner keep them via linked_score.
        # Exception 2: canonical front/back-matter headings (前言/参考文献/
        # 附录...) are short but unambiguous — an exact match against a body
        # node is safe.  Without this, "前言" (2 chars) is never linked and
        # the garbage cleaner then deletes it.
        has_numbering = bool(re.match(r"\d", entry_title.strip()))
        is_structural = norm_entry.lower() in _STRUCTURAL_HEADINGS
        if len(norm_entry) < 4 and not has_numbering and not is_structural:
            result.append(dict(entry, linked_body_title=None, linked_body_page=None, linked_score=None))
            continue

        best_score = 0.0
        best_match = None
        # Earliest (in document/reading order) exact match.  Chinese standards
        # repeat the full chapter list verbatim in the back matter (修订说明 /
        # 条文说明).  When both the real chapter and that duplicate are exact
        # matches, the real chapter always precedes the back-matter copy in the
        # document, so we prefer the earliest exact match to avoid linking a
        # chapter to its back-matter duplicate.
        exact_match = None

        for bt in body_titles:
            norm_body = _normalize_title(bt["title"])
            # Short body titles with a numeric prefix (e.g. "1总则", 3 chars)
            # are real chapter headings — keep them as match candidates.
            # Canonical structural headings (前言/参考文献...) are kept too,
            # so the short TOC entries above can exact-match them.
            if (len(norm_body) < 4 and not re.match(r"\d", bt["title"].strip())
                    and norm_body.lower() not in _STRUCTURAL_HEADINGS):
                continue

            # Fast path: exact match after normalization
            if norm_entry == norm_body:
                score = 1.0
                if exact_match is None:
                    exact_match = bt  # body_titles is walked in reading order
            # Substring match (for truncated TOC entries)
            elif len(norm_entry) >= 6 and (norm_entry in norm_body or norm_body in norm_entry):
                score = 0.95
            else:
                score = _lcs_ratio(norm_entry, norm_body)
                # Numbering-assisted match: same numeric numbering + a
                # reasonably similar remainder (word-order differences survive
                # the LCS floor) → treat as the same section.
                if (
                    score < LCS_THRESHOLD
                    and entry_numbering
                    and entry_numbering == _extract_numbering(bt["title"])
                    and score >= _NUMBERING_ASSIST_FLOOR
                ):
                    score = _NUMBERING_ASSIST_SCORE

            # NOTE: no page-proximity bonus here.  The TOC entry page is the
            # *printed* page while bt["page"] is the *PDF* page; they differ by
            # the document's page offset, so comparing them directly would
            # reward the wrong node.  Text similarity + document order is
            # sufficient and coordinate-system safe.

            if score > best_score:
                best_score = score
                best_match = bt

        # Prefer the earliest exact match over a later back-matter duplicate.
        if exact_match is not None:
            best_match = exact_match
            best_score = 1.0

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


def _backfill_body_heading_numbers(tree: dict, toc_entries: list[dict]) -> int:
    """Write chapter numbering back into body headings that lost it in extraction.

    MinerU's layout analysis sometimes misclassifies a chapter number sitting
    at the page edge (e.g. the "10" of "10 绝缘管型母线" at the top-left of a
    page) as a page number and discards it, so the body heading node ends up
    unnumbered while the separately extracted TOC page keeps the full
    "10 绝缘管型母线".  Tree-rendered outlines then show the chapter without
    its number.

    When a TOC entry is reliably linked to a body heading (substring match,
    linked_score >= 0.95) and the TOC title is exactly "numbering + body
    title" (the body title carries no numbering of its own), the TOC title is
    written back into the body node and the entry's linked_body_title is
    updated so the level-correction lookup (normalized body title → depth)
    stays consistent with the repaired node.

    Returns the number of repaired body nodes.
    """
    repaired = 0
    for entry in toc_entries:
        if (entry.get("linked_score") or 0) < 0.95:
            continue
        body_title = entry.get("linked_body_title")
        entry_title = entry.get("title", "")
        if not body_title or not entry_title:
            continue
        # The TOC title must carry a numbering the body title lacks.  If the
        # body title has its OWN numbering, the difference is a number
        # MISMATCH, not a lost number — leave it alone.
        if not _parse_numbering(entry_title)[0]:
            continue
        if _parse_numbering(body_title)[0]:
            continue
        # The TOC title must be exactly "numbering + body title": strip the
        # numbering prefix and compare the remainder against the body title.
        m = re.match(r'\s*\d+(?:\s*\.\s*\d+)*\s*\.?\s*', entry_title)
        if not m:
            continue
        if _normalize_title(entry_title[m.end():]) != _normalize_title(body_title):
            continue
        # Find the linked body node in reading order; prefer the linked page
        # so a back-matter duplicate is never repaired instead of the real
        # chapter.
        target_norm = _normalize_title(body_title)
        target_page = entry.get("linked_body_page")
        matches: list[tuple[int, dict]] = []

        def walk(node):
            if node.get("type") == "text" and node.get("title"):
                if _normalize_title(node["title"]) == target_norm:
                    loc = node.get("location", [])
                    page = loc[0].get("page", 0) if loc else 0
                    matches.append((page, node))
            for child in node.get("children", []):
                walk(child)

        walk(tree)
        if not matches:
            continue
        node = matches[0][1]
        if target_page:
            for page, cand in matches:
                if page == target_page:
                    node = cand
                    break
        node["title"] = entry_title
        entry["linked_body_title"] = entry_title
        repaired += 1
    return repaired


def _extract_numbering(title: str) -> str:
    """Extract numbering prefix from title.
    
    Returns normalized numbering like '1.1.2' or empty string if no numbering.
    """
    numbering, _ = _parse_numbering(title)
    return numbering


def _check_numbering_conflict(bn: dict, toc_entries: list, target_level: int) -> bool:
    """Check if a body node's numbering conflicts with existing TOC entries at the same level.
    
    Returns True if there IS a conflict (should NOT be added at this level).
    """
    bn_numbering, _ = _parse_numbering(bn['title'])
    if not bn_numbering:
        return False  # No numbering means no numbering conflict
    
    for entry in toc_entries:
        if entry.get('level') != target_level:
            continue
        if is_promoted_source(entry.get('source', '')):
            continue  # Skip previously promoted entries
        
        entry_numbering, _ = _parse_numbering(entry.get('title', ''))
        if not entry_numbering:
            continue
        
        # Conflict if exact same numbering at same level
        if bn_numbering == entry_numbering:
            return True
        
        # Conflict if body node is a subsection of existing entry (should be extension, not supplement)
        if bn_numbering.startswith(entry_numbering + '.'):
            return True
    
    return False


def _matches_existing_level_pattern(bn: dict, toc_entries: list, target_level: int) -> bool:
    """Check if a body node matches the pattern of entries at a given TOC level.
    
    Uses both numbering depth and title pattern similarity.
    """
    # Check if numbering depth matches the target level
    _, bn_level = _parse_numbering(bn['title'])
    
    # Get the typical level for entries at this level
    level_values = []
    for entry in toc_entries:
        if entry.get('level') == target_level and not is_promoted_source(entry.get('source', '')):
            _, lvl = _parse_numbering(entry.get('title', ''))
            level_values.append(lvl)
    
    if level_values:
        avg_level = sum(level_values) / len(level_values)
        # Allow ±1 level difference
        if abs(bn_level - avg_level) <= 1:
            return True
    
    # If no numbering pattern match, check title length similarity
    bn_title_len = len(_normalize_title(bn['title']))
    level_lengths = []
    for entry in toc_entries:
        if entry.get('level') == target_level and not is_promoted_source(entry.get('source', '')):
            title_len = len(_normalize_title(entry.get('title', '')))
            if title_len >= 4:
                level_lengths.append(title_len)
    
    if level_lengths:
        avg_len = sum(level_lengths) / len(level_lengths)
        # Allow 50% variance in title length
        if abs(bn_title_len - avg_len) <= avg_len * 0.5:
            return True
    
    return False


def _find_parent_toc_entry(bn: dict, toc_entries: list) -> dict:
    """Find the parent TOC entry for a body node.
    
    Uses a clear priority order:
    1. Numbering prefix match (highest priority)
    2. Page range match (medium priority)
    3. Title similarity match (lowest priority)
    
    Returns the TOC entry that this body node should be a child of,
    or None if no parent found.
    """
    bn_page = bn.get('page', 0)
    bn_title = bn['title']
    bn_numbering, _ = _parse_numbering(bn_title)
    
    best_parent = None
    best_score = 0
    
    for entry in toc_entries:
        score = 0
        
        # Priority 1: Numbering prefix match (highest confidence)
        entry_numbering, _ = _parse_numbering(entry.get('title', ''))
        if entry_numbering and bn_numbering.startswith(entry_numbering + '.'):
            # Strongest signal: this is a direct subsection.  Weight by the
            # length of the matched numbering so the MOST specific (deepest)
            # ancestor wins — "4.2.1" must nest under "4.2", not the shallow
            # "4".  Without this, the first (shallowest) tie wins and the
            # sub-sub-section is flattened one level too high.
            score += 10 + len(entry_numbering)
        
        # Priority 2: Page range match (medium confidence)
        page_range = entry.get('page_range', [0, 0])
        if page_range[0] <= bn_page <= page_range[1]:
            score += 5
        
        # Priority 3: Title similarity match (lowest confidence)
        if _lcs_ratio(_normalize_title(bn_title), _normalize_title(entry.get('title', ''))) >= 0.85:
            score += 2
        
        if score > best_score:
            best_score = score
            best_parent = entry
    
    # Only return parent if score is significant
    if best_score >= 5 and best_parent:
        return best_parent
    return None


def _get_max_existing_level(toc_entries: list) -> int:
    """Get the maximum level in existing TOC entries (excluding promoted ones)."""
    max_level = 0
    for entry in toc_entries:
        if not is_promoted_source(entry.get('source', '')):
            level = entry.get('level', 0)
            if level > max_level:
                max_level = level
    return max_level


MAX_TOC_DEPTH = 5  # Maximum total depth for TOC




def _is_bare_numbered_heading(bn: dict, toc_entries: list, promoted: list) -> bool:
    """Whether a body node is a bare numbered heading ("3.2") whose numbering
    is contiguous with already-known siblings ("3.1" / "3.3").

    MinerU sometimes loses the term name of a two-column term-definition
    heading, leaving only the number in the node title.  A bare number with a
    known adjacent sibling is a real heading, not garbage — the length rule
    in _is_excluded_title would otherwise drop it from promotion.
    """
    numbering, level = _parse_numbering(bn["title"])
    if not numbering or level < 2:
        return False
    # Title must be (almost) just the number: no CJK/alpha descriptor left.
    remainder = re.sub(r"^\d+(?:\.\d+)*\s*[\.、．)）]?\s*", "", bn["title"].strip())
    if re.search(r"[\u4e00-\u9fffA-Za-z]", remainder):
        return False
    # Contiguity: an adjacent sibling must be covered by the TOC or already
    # promoted (e.g. "3.1" or "3.3" for "3.2").
    parts = numbering.split(".")
    if int(parts[-1]) <= 1:
        return False
    prev_numbering = ".".join(parts[:-1] + [str(int(parts[-1]) - 1)])
    next_numbering = ".".join(parts[:-1] + [str(int(parts[-1]) + 1)])
    known = set()
    for e in list(toc_entries) + list(promoted):
        kn, _ = _parse_numbering(e.get("title", ""))
        if kn:
            known.add(kn)
    return prev_numbering in known or next_numbering in known


def _try_supplement_or_extend(bn, toc_entries, promoted, existing_levels, max_existing_level, body_nodes, skip_exclusion: bool = False):
    """Try to supplement at existing level or extend as child."""
    # Exclude non-content titles (skipped for bare numbered headings with
    # contiguous siblings — see _is_bare_numbered_heading).
    if not skip_exclusion and _is_excluded_title(bn["title"], bbox=bn.get("bbox")):
        return None
    
    for target_level in sorted(existing_levels, reverse=True):
        bn_numbering, bn_level = _parse_numbering(bn["title"])
        if bn_numbering:
            if not _check_numbering_conflict(bn, toc_entries + promoted, target_level):
                # Check if numbering level matches the target level pattern
                level_values = []
                for entry in toc_entries:
                    if entry.get("level") == target_level and not is_promoted_source(entry.get("source", '')):
                        _, lvl = _parse_numbering(entry.get("title", ""))
                        level_values.append(lvl)
                if level_values:
                    avg_level = sum(level_values) / len(level_values)
                    if abs(bn_level - avg_level) <= 1:
                        # When the numbering is deeper than the target level
                        # (e.g. "4.2.1" matched against the L2 "4.x" pattern),
                        # use the numbering depth so sub-sub-sections get their
                        # own level instead of being flattened into the parent
                        # level.  Capped at MAX_TOC_DEPTH.
                        level = (min(bn_level, MAX_TOC_DEPTH)
                                 if bn_level > target_level else target_level)
                        return dict(title=bn["title"], origin=bn["title"],
                            level=level, page=bn["page"],
                            content_page=bn["page"],
                            block_index=bn["block_index"][0] if bn["block_index"] else 0,
                            numbering=bn_numbering, numbering_type="supplement",
                            page_reliable=True, level_source="toc_supplement",
                            confidence=0.8, reliable=True, source="toc_supplement",
                            linked_body_title=bn["title"], linked_body_page=bn["page"],
                            linked_score=1.0, supplement_type="numbering")
        else:
            if _matches_existing_level_pattern(bn, toc_entries, target_level):
                score = _toc_promotion_score(bn, promoted, body_nodes)
                if score >= 2:
                    return dict(title=bn["title"], origin=bn["title"],
                        level=target_level, page=bn["page"],
                        content_page=bn["page"],
                        block_index=bn["block_index"][0] if bn["block_index"] else 0,
                        numbering=None, numbering_type=None, page_reliable=True,
                        level_source="toc_supplement", confidence=min(1.0, score/5.0),
                        reliable=score >= 3, source="toc_supplement",
                        linked_body_title=bn["title"], linked_body_page=bn["page"],
                        linked_score=1.0, supplement_type="title_pattern")
    
    # Extension: find parent and add as child
    all_entries = toc_entries + promoted
    parent_entry = _find_parent_toc_entry(bn, all_entries)
    if parent_entry:
        child_level = parent_entry.get("level", 0) + 1
        if child_level <= MAX_TOC_DEPTH:
            # Limit children per parent to 10
            parent_block_index = parent_entry.get("block_index")
            children_count = sum(1 for e in promoted if e.get("parent_block_index") == parent_block_index)
            if children_count < 10:
                return dict(title=bn["title"], origin=bn["title"],
                    level=child_level, page=bn["page"],
                    content_page=bn["page"],
                    block_index=bn["block_index"][0] if bn["block_index"] else 0,
                    numbering=_extract_numbering(bn["title"]), numbering_type=None,
                    page_reliable=True, level_source="toc_extension", confidence=0.7,
                    reliable=True, source="toc_extension", linked_body_title=bn["title"],
                    linked_body_page=bn["page"], linked_score=1.0,
                    parent_block_index=parent_block_index, parent_title=parent_entry.get("title"))
    return None


def _toc_sort_key(entry: dict):
    """Sort key for TOC entries: document reading order within a page.

    Numbered entries sort by their numeric numbering (so on one page
    4.8 < 4.9 < 4.10 < 5), NOT by level (which would wrongly place the
    level-1 "5" before the level-2 "4.8" when they share a page).  Unnumbered
    entries (e.g. appendices) sort by level and come after the numbered
    entries on the same page.  The page is always the primary key, so entries
    on different pages are unaffected.

    Entries flagged ``numbering_invalid`` by ``_align_toc_order`` (a leading
    digit that is title content, not a section number, e.g. "35 kV...") sort
    as unnumbered so the bogus number cannot distort the within-page order.
    """
    page = entry.get("page", 0)
    if entry.get("numbering_invalid"):
        return (page, 1, (entry.get("level", 0),))
    numbering = _extract_numbering(entry.get("title", ""))
    if numbering:
        try:
            parts = tuple(int(p) for p in numbering.split("."))
        except ValueError:
            parts = ()
        if parts:
            return (page, 0, parts)
    return (page, 1, (entry.get("level", 0),))


def _max_body_page(tree: dict) -> int:
    """Maximum PDF page among the tree's text nodes (0 when none)."""
    best = 0

    def walk(node):
        nonlocal best
        if node.get("type") == "text":
            loc = node.get("location", [])
            if loc:
                best = max(best, loc[0].get("page", 0))
        for child in node.get("children", []):
            walk(child)

    walk(tree)
    return best


def _compute_page_ranges(entries: list[dict], last_page: int = 0) -> None:
    """Compute page_range for each entry in document order.

    A section spans from its own page to the last page any of its
    descendants reaches: subsections may continue on later pages than the
    section heading itself (e.g. "6 内容对象" starts on p5 but 6.8/6.9 are
    on p6, so the section spans [5, 6]).  The old "next entry's page - 1"
    rule truncated such cross-page sections at the next entry's start page.
    Ranges may overlap when two sections share a page — that is honest, both
    have content there.  The final entry extends to the document's last body
    page.

    Mutates *entries* in place.  Entries must already be sorted in document
    order (by _toc_sort_key) with `page` normalized to PDF pages.
    """
    n = len(entries)
    ends = [0] * n
    for i in range(n - 1, -1, -1):
        e = entries[i]
        start = e.get("page", 0)
        level = e.get("level", 0)
        end = start
        # Descendants: the following entries until the next one at the same
        # or higher level.  ends[j] already includes j's own descendants, so
        # the max over the window covers the whole subtree.
        for j in range(i + 1, n):
            if entries[j].get("level", 0) <= level:
                break
            end = max(end, ends[j])
        if i == n - 1:
            end = max(end, last_page)
        if end < start:
            end = start
        ends[i] = end
        e["page_range"] = [start, end]


def promote_body_to_toc(tree: dict, toc_entries: list[dict], toc_metadata: dict = None) -> list[dict]:
    """Promote body nodes that have no TOC match into synthetic TOC entries.

    Only promotes body nodes whose title is not already covered by an
    existing TOC entry with a reliable link (linked_score >= 0.7).
    
    When there are no original TOC entries, only promote level 1-2 nodes
    to avoid creating too many synthetic entries.
    """
    layout_orientation = (toc_metadata or {}).get("layout_orientation", "horizontal")
    page_types = (toc_metadata or {}).get("page_types", {})
    # First page of the back-matter section (e.g. 编制说明 / 条文说明).  Body
    # nodes on/after this page belong to the back matter, whose own numbering
    # (1, 2, 3...) conflicts with the main body's chapters and would leak into
    # the main TOC as spurious entries.  None when the document has no
    # back-matter section.
    back_matter_start = (toc_metadata or {}).get("back_matter_start")
    # Pages that should never produce TOC entries (cover, copyright, etc.)
    _NON_CONTENT_PAGE_TYPES = {"cover", "copyright", "announcement"}
    body_nodes = _collect_body_titles(tree)
    if not body_nodes:
        return toc_entries

    # Build a set of normalized titles already reliably covered by TOC
    covered_norms: set[str] = set()
    for entry in toc_entries:
        lt = entry.get("linked_body_title")
        if lt and entry.get("linked_score", 0) >= 0.7:
            covered_norms.add(_normalize_title(lt))
        # Also cover the TOC title itself
        covered_norms.add(_normalize_title(entry.get("title", "")))

    has_original_toc = len(toc_entries) > 0

    # Get existing TOC levels for supplement logic
    existing_levels = set()
    for entry in toc_entries:
        if not is_promoted_source(entry.get("source", "")):
            existing_levels.add(entry.get("level", 0))
    existing_levels.discard(0)

    max_existing_level = _get_max_existing_level(toc_entries)

    # Build the document's top-down level model from the original TOC
    # (top-down anchoring).  Promoted body headings then get depths and
    # promotion scores relative to the SAME model the TOC-extraction path
    # used, so the two agree (e.g. flat "N 标题" GB-standard chapters anchor
    # at level 1, and 篇/章/节 keep their confirmed sub-hierarchy).
    model: dict | None = None
    original_entries = [
        e for e in toc_entries
        if not is_promoted_source(e.get("source", ""))
    ]
    if len(original_entries) >= 3:
        model = build_toc_level_model(original_entries)

    # When no original TOC, use evidence-based scoring to build TOC from body
    # When has original TOC, only promote truly unmatched body nodes
    promoted: list[dict] = []

    # The document's own main title sometimes reappears as a heading on the
    # first body page (a running subtitle).  It is the document title, not a
    # section, and must not be promoted into the TOC.  The element-level filter
    # in build_tree_from_raw only catches blocks already typed "title"; the
    # body re-statement is often typed "text" there, so we also guard here.
    doc_title_norm = _normalize_title(
        (tree.get("doc_metadata") or {}).get("title", "")
    ) if isinstance(tree, dict) else ""

    for bn in body_nodes:
        norm = _normalize_title(bn["title"])
        if norm in covered_norms or len(norm) < 2:
            continue
        if bn["title"].strip() == "Default Title":
            continue
        # Skip the document's own main title (running subtitle on the first
        # body page) — it is not a section and would become a spurious TOC
        # entry wedged between chapters.
        if doc_title_norm and len(doc_title_norm) >= 6 and _lcs_ratio(norm, doc_title_norm) >= 0.85:
            continue

        # Skip body nodes on non-content pages (cover, copyright)
        if str(bn["page"]) in page_types and page_types[str(bn["page"])] in _NON_CONTENT_PAGE_TYPES:
            continue
        # Skip body nodes in the back-matter region (e.g. 编制说明's own
        # sections "1 编制背景", "2 编制主要原则", ...).  Their numbering
        # restarts at 1 and would be promoted into the main TOC as spurious
        # top-level/sub entries that collide with the real chapters.
        if back_matter_start is not None and bn["page"] >= back_matter_start:
            continue
        # Exclude non-content titles using pure rules.  Bare numbered headings
        # with contiguous siblings ("3.2" between "3.1" and "3.3") are real
        # headings whose term name was lost in extraction — exempt them.
        bare_numbered = _is_bare_numbered_heading(bn, toc_entries, promoted)
        if not bare_numbered and _is_excluded_title(bn["title"], bbox=bn.get("bbox"), layout_orientation=layout_orientation):
            continue
        # Page density limit: skip if too many entries already on this page.
        # Numbered candidates (dotted "N.N[.N]") are legitimate subsections —
        # a dense page of real subsections (8.2.1–8.2.4) must not be cut off
        # at the limit; the limit exists to cap unnumbered (heuristic)
        # promotions, which are the garbage-prone kind.
        bn_numbering, _ = _parse_numbering(bn["title"])
        if (not bn_numbering
                and _count_entries_on_page(bn["page"], promoted) >= MAX_TOC_ENTRIES_PER_PAGE):
            continue
        # Check fuzzy match against covered norms to avoid duplicates
        fuzzy_covered = False
        for cn in covered_norms:
            if len(cn) >= 4 and _lcs_ratio(norm, cn) >= 0.85:
                fuzzy_covered = True
                break
        # Also check against already promoted titles to avoid duplicates
        if not fuzzy_covered:
            for p in promoted:
                pn = _normalize_title(p.get("title", ""))
                if len(pn) >= 4 and _lcs_ratio(norm, pn) >= 0.85:
                    fuzzy_covered = True
                    break
        if fuzzy_covered:
            continue
        if has_original_toc and existing_levels:
            result = _try_supplement_or_extend(bn, toc_entries, promoted, existing_levels, max_existing_level, body_nodes,
                                               skip_exclusion=bare_numbered)
            if result:
                promoted.append(result)
                continue
        else:
            score = _toc_promotion_score(bn, promoted, body_nodes, model)
            if score < 3:
                continue
            level = _toc_numbering_depth(bn["title"], model)
            if level <= 0:
                level = 2
            promoted.append({
            "title": bn["title"],
            "origin": bn["title"],  # raw body heading text for text retrieval
            "level": level,
            "page": bn["page"],
            "content_page": bn["page"],  # PDF 页码（提升条目无印刷页码）
            "block_index": bn["block_index"][0] if bn["block_index"] else 0,
            "numbering": None,
            "numbering_type": None,
            "page_reliable": True,
            "level_source": "body_promoted",
            "confidence": min(1.0, score / 5.0),
            "reliable": score >= 3,
            "source": "body_promoted",
            "linked_body_title": bn["title"],
            "linked_body_page": bn["page"],
            "linked_score": 1.0,
        })

    merged = list(toc_entries) + promoted
    merged.sort(key=_toc_sort_key)
    return merged


def _normalize_toc_pages(entries: list[dict]) -> tuple[int, bool]:
    """统一 TOC 页码到 PDF 页码基准。

    两阶段处理：
    1. 从可靠链接的原始 TOC 条目计算 offset：
       - 双页杂志: 检测 toc_page ≈ 2 * pdf_page 模式，使用公式 pdf_page = (toc_page - k) // 2
       - 单页文档: offset = median(linked_body_page - content_page)
    2. 为所有条目分配最终 page (PDF 页码)：
       - 已链接条目 (linked_score >= 0.7): page = linked_body_page
       - 未链接原始条目: page = content_page + offset (或双页公式)
       - 提升/条款条目: page = content_page (已是 PDF 页码)
    3. 统一 content_page 语义为印刷页码：
       - 原始条目: 保持 TOC 中显示的印刷页码
       - 提升条目: 用 offset 从 PDF 页码反推印刷页码估计值

    Args:
        entries: TOC 条目列表（已包含 linked_body_page 和 content_page）。

    Returns:
        (page_offset, is_double_page): 计算得到的 offset 和是否双页杂志。
    """
    # ── Phase 1: 检测双页杂志并计算 offset ──
    # 收集可靠链接的原始 TOC 条目的 (content_page, linked_body_page) 对
    reliable_pairs: list[tuple[int, int]] = []
    for e in entries:
        if is_promoted_source(e.get("source", "")):
            continue
        score = e.get("linked_score") or 0
        cp = e.get("content_page", e.get("page", 0)) or 0
        lbp = e.get("linked_body_page")
        if score >= 0.7 and lbp is not None and lbp > 0 and cp > 0:
            reliable_pairs.append((cp, lbp))

    page_offset = 0
    is_double_page = False

    if reliable_pairs:
        # 检测双页模式: 如果多数条目满足 content_page ≈ 2 * linked_body_page
        double_page_votes = 0
        for cp, lbp in reliable_pairs:
            if cp >= 2 * lbp - 2 and cp <= 2 * lbp + 2:
                double_page_votes += 1
        is_double_page = double_page_votes > len(reliable_pairs) * 0.6

        if is_double_page:
            # 双页公式: toc_page = 2 * pdf_page + k => pdf_page = (toc_page - k) // 2
            k_values = [cp - 2 * lbp for cp, lbp in reliable_pairs]
            if k_values:
                offset_counter = Counter(k_values)
                page_offset = offset_counter.most_common(1)[0][0]
        else:
            # 单页文档: offset = median(linked_body_page - content_page)
            offsets = [lbp - cp for cp, lbp in reliable_pairs]
            offsets.sort()
            page_offset = offsets[len(offsets) // 2]

    # ── Phase 2: 为所有条目分配最终 page (PDF 页码) ──
    for e in entries:
        source = e.get("source", "")
        cp = e.get("content_page", e.get("page", 0)) or 0
        lbp = e.get("linked_body_page")
        score = e.get("linked_score") or 0

        if is_promoted_source(source):
            # 提升/补充/扩展条目: page 已是 PDF 页码
            e["page"] = cp
        elif lbp is not None and lbp > 0 and score >= 0.7:
            # 已可靠链接: 直接使用正文匹配到的 PDF 页码
            e["page"] = lbp
        elif cp > 0:
            # 未链接原始条目: 用 offset 估算 PDF 页码
            if is_double_page:
                e["page"] = max(1, (cp - page_offset) // 2)
            else:
                e["page"] = max(1, cp + page_offset)
        else:
            e["page"] = 0

    # ── Phase 3: 统一 content_page 语义为印刷页码 ──
    # 原始条目: content_page 已是印刷页码（TOC 中显示的值），保持不变。
    # 提升/补充/扩展条目: content_page 初始为正文节点 PDF 页码（它们不在
    # TOC 中，没有真实印刷页码），用 offset 反推印刷页码估计值，使所有条目
    # 的 content_page 处于同一坐标系（消费者可统一按"文档印刷页"使用）。
    for e in entries:
        if not is_promoted_source(e.get("source", "")):
            continue
        pg = e.get("page", 0)
        if pg <= 0:
            continue
        if is_double_page:
            # 双页公式: toc_page = 2 * pdf_page + k
            e["content_page"] = max(1, 2 * pg + page_offset)
        else:
            # 单页: pdf_page = toc_page + offset
            e["content_page"] = max(1, pg - page_offset)

    return page_offset, is_double_page


def assign_nodes_to_entries(tree: dict, toc_entries: list[dict]) -> tuple[list[dict], list[dict]]:
    """Assign body node_ids to each TOC entry based on page_range matching.

    Expects all entries to have `page` already normalized to PDF page
    (done by `_normalize_toc_pages` before this function is called).
    """
    all_text_nodes: list[dict] = []

    def _walk(node: dict):
        if node.get("type") == "text" and node.get("title"):
            loc = node.get("location", [])
            page = loc[0].get("page", 0) if loc else 0
            all_text_nodes.append({
                "node_id": node.get("node_id", ""),
                "title": node["title"],
                "page": page,
            })
        for child in node.get("children", []):
            _walk(child)

    _walk(tree)

    # Precompute normalized titles once (used by the length filters and the
    # title matcher below).
    for n in all_text_nodes:
        n["norm"] = _normalize_title(n["title"])

    # Nodes eligible for page-range (orphan) assignment: titles long enough to
    # be unambiguous by page proximity.
    meaningful = [n for n in all_text_nodes
                  if n["title"].strip() != "Default Title"
                  and len(n["norm"]) >= 4]
    # Nodes eligible for TITLE matching: a lower floor (>= 2) so short numbered
    # chapter titles ("1总则", "2术语" — 3 normalized chars) can still be linked
    # by their unambiguous exact/substring title match.  The page-range orphan
    # path above keeps the >= 4 floor to avoid grabbing generic short words.
    title_nodes = [n for n in all_text_nodes
                   if n["title"].strip() != "Default Title"
                   and len(n["norm"]) >= 2]

    def _fuzzy_match(norm_body: str, norm_linked: str) -> bool:
        if not norm_linked or not norm_body:
            return False
        if norm_body in norm_linked or norm_linked in norm_body:
            return True
        return _lcs_ratio(norm_body, norm_linked) >= 0.85

    # Sort in document order: PDF page first, then numeric numbering within a
    # page.  The old (is_promoted, page, level) key broke the TOC order in two
    # ways: (1) `level` as the within-page key placed a level-1 entry before
    # the level-2 subsections that precede it in the document (e.g. "6.9"
    # before "6.8" when both share a page); (2) `is_promoted` as the primary
    # key dumped every synthetic entry at the end of the list, which also
    # corrupted their page_range (they spanned to unrelated trailing entries).
    # _toc_sort_key interleaves promoted entries at their logical position
    # (3.1–3.4 between "3" and "4", 8.2.1–8.2.4 between "8.2" and "9") and is
    # the same key the promote/clause stages use, so all stages agree.
    sorted_entries = sorted(toc_entries, key=_toc_sort_key)

    # Compute page_range using PDF pages (already normalized): each section
    # spans to the last page its descendants reach (cross-page sections like
    # "6 内容对象" p5 → 6.8/6.9 p6 must span [5, 6], not [5, 5]).
    _compute_page_ranges(sorted_entries, _max_body_page(tree))

    assigned_node_ids: set[str] = set()
    orphan_nodes: list[dict] = []

    for entry in sorted_entries:
        node_ids: list[str] = []
        orphan_node_ids: list[str] = []
        linked_title = entry.get("linked_body_title")
        norm_linked = _normalize_title(linked_title) if linked_title else ""
        p_start, p_end = entry.get("page_range", [0, 0])

        # Title-match in 4 tiers, most precise first, stopping at the first
        # tier that yields a node:
        #   1. exact match within the page range
        #   2. exact match anywhere
        #   3. fuzzy (substring/LCS) match within the page range
        #   4. fuzzy match anywhere
        # Exact matches take priority over fuzzy so a chapter links to its own
        # heading rather than a clause whose title merely contains the chapter
        # title (e.g. "10互感器" ⊂ "10.0.10 互感器误差…").  In-range takes
        # priority over anywhere so the real body node wins over a same-titled
        # back-matter duplicate (e.g. "3 基本规定" body @p15 vs 条文说明 @p110).
        if norm_linked:
            tiers = (
                (lambda n: n["norm"] == norm_linked, True),
                (lambda n: n["norm"] == norm_linked, False),
                (lambda n: _fuzzy_match(n["norm"], norm_linked), True),
                (lambda n: _fuzzy_match(n["norm"], norm_linked), False),
            )
            for match_fn, in_range_only in tiers:
                if node_ids:
                    break
                for n in title_nodes:
                    nid = n["node_id"]
                    if nid in assigned_node_ids:
                        continue
                    if in_range_only and not (p_start <= n["page"] <= p_end):
                        continue
                    if match_fn(n):
                        node_ids.append(nid)
                        assigned_node_ids.add(nid)

        # Orphan: meaningful (>= 4 char) nodes within the page range that were
        # not title-matched above.
        for n in meaningful:
            nid = n["node_id"]
            if nid in assigned_node_ids:
                continue
            if p_start <= n["page"] <= p_end:
                orphan_node_ids.append(nid)
                assigned_node_ids.add(nid)

        entry["node_ids"] = node_ids
        entry["orphan_node_ids"] = orphan_node_ids

    for n in meaningful:
        if n["node_id"] not in assigned_node_ids:
            orphan_nodes.append({
                "node_id": n["node_id"],
                "title": n["title"],
                "page": n["page"],
                "reason": "no_toc_match_and_outside_all_page_ranges",
            })

    return sorted_entries, orphan_nodes

def _compute_page_offset(entries: list[dict]) -> int:
    """Compute the offset between body (PDF) pages and TOC (printed) pages.

    For reliably linked entries, offset = linked_body_page - page.  Returns
    the median offset (0 when no reliable links exist).  Used to convert
    clause entries' PDF pages to the printed page numbering of the TOC.
    """
    offsets = []
    for e in entries:
        body_page = e.get("linked_body_page", 0) or 0
        toc_page = e.get("page", 0) or 0
        if body_page > 0 and toc_page > 0 and e.get("linked_score", 0) >= 0.7:
            offsets.append(body_page - toc_page)
    if not offsets:
        return 0
    offsets.sort()
    return offsets[len(offsets) // 2]


def _correct_mislinked_chapters(entries: list[dict], page_offset: int) -> None:
    """Relink level-1 chapters that point far past their own clauses.

    A chapter heading precedes (or coincides with) its first clause.  When the
    only exact title match for a chapter is its back-matter duplicate (修订说明 /
    条文说明), the linker points the chapter at that later copy, so its
    ``linked_body_page`` ends up far AFTER its clauses' pages.  Detect that
    anomaly and relink the chapter to its first clause's page.

    All pages are now on the PDF basis (normalized by ``_normalize_toc_pages``).
    Mutates ``entries`` in place.
    """
    # chapter number -> earliest first-clause PDF page
    first_clause_pdf: dict[str, int] = {}
    for e in entries:
        if e.get("source") != "clause":
            continue
        m = re.match(r"^(\d{1,2})\.0\.\d{1,2}$", e.get("numbering") or "")
        lbp = e.get("linked_body_page")
        if not m or lbp is None:
            continue
        chap = m.group(1)
        # linked_body_page is already PDF page (no conversion needed)
        if lbp < first_clause_pdf.get(chap, 10**9):
            first_clause_pdf[chap] = lbp

    for e in entries:
        if e.get("source") != "original" or e.get("level") != 1:
            continue
        chap = (e.get("numbering") or "").strip().split(".")[0].strip()
        ch_lbp = e.get("linked_body_page")
        cl_lbp = first_clause_pdf.get(chap)
        if not chap or ch_lbp is None or cl_lbp is None:
            continue
        # Chapter points far past its first clause -> matched a back-matter dup.
        if ch_lbp > cl_lbp + 10:
            e["linked_body_page"] = cl_lbp
            e["page"] = cl_lbp  # also update the normalized page
            e["linked_body_title"] = e.get("title")
            e["node_ids"] = []          # old ids pointed at the back-matter dup
            e["toc_link_corrected"] = True


def _link_clause_entries_to_tree(
    tree: dict, all_entries: list[dict], page_offset: int,
) -> None:
    """Attach tree-node traceability to clause (X.0.Y) TOC entries.

    Clause entries are merged into the final TOC *after*
    ``assign_nodes_to_entries`` has run, so they never receive ``node_ids``.
    This pass resolves each clause to the tree node containing its first
    block, completing the traceability chain
    (toc entry -> block -> tree node -> source blocks):

    1. Primary: match the clause's ``block_id`` (MinerU UUID) against
       tree nodes' ``block_ids``.
    2. Fallback: match by (PDF page, clause number) against the leading
       clause number of node content segments (handles UUID mismatches
       between content_list and middle.json).

    Also fills ``page_range`` (PDF-page space, consistent with the final
    ``page`` field): from the clause's page up to the page before the next
    same-chapter clause (or the next chapter for the last clause).

    Mutates the clause entries (found in ``all_entries`` by source) in place.
    """
    nodes: list[dict] = []

    def _walk(node: dict):
        loc = node.get("location") or []
        page = loc[0].get("page", 0) if loc else 0
        nodes.append({
            "node_id": node.get("node_id", ""),
            "block_index": node.get("block_index", []),
            "block_ids": node.get("block_ids", []),
            "page": page,
            "content": str(node.get("content", "")),
        })
        for child in node.get("children", []):
            _walk(child)

    _walk(tree)

    # MinerU UUID -> tree node (first node claiming the UUID wins).
    uuid_map: dict[str, dict] = {}
    for n in nodes:
        for sid in n["block_ids"]:
            uuid_map.setdefault(sid, n)

    # Fallback index: (pdf_page, (chapter, clause)) -> node, built from the
    # leading clause number of each content segment.
    clause_node_map: dict[tuple[int, tuple[int, int]], dict] = {}
    for n in nodes:
        if not n["content"]:
            continue
        for seg in n["content"].split("<|txt_split|>"):
            cn = _extract_clause_number(seg)
            if cn:
                clause_node_map.setdefault((n["page"], (cn[0], cn[1])), n)

    for i, ce in enumerate(all_entries):
        if ce.get("source") != "clause":
            continue
        node = None
        sid = ce.get("block_id")
        if sid:
            node = uuid_map.get(sid)
        if node is None:
            m = re.match(r"^(\d{1,2})\.0\.(\d{1,2})$", ce.get("numbering") or "")
            if m:
                # page is already PDF page (normalized by _normalize_toc_pages)
                pdf_page = ce.get("page", 0)
                node = clause_node_map.get(
                    (pdf_page, (int(m.group(1)), int(m.group(2))))
                )
        if node is not None:
            ce["node_ids"] = [node["node_id"]]
            ce["body_block_ids"] = list(node["block_index"])
        else:
            ce["node_ids"] = []
            ce["body_block_ids"] = []
        ce.setdefault("orphan_node_ids", [])

        # page_range: up to the page before the next same-chapter clause, or
        # the next chapter for the last clause of the chapter.
        start = ce.get("page", 0)
        end = start
        m = re.match(r"^(\d{1,2})\.0\.(\d{1,2})$", ce.get("numbering") or "")
        ch = int(m.group(1)) if m else None
        for e in all_entries[i + 1:]:
            ep = e.get("page", 0)
            em = re.match(r"^(\d{1,2})\.0\.(\d{1,2})$", e.get("numbering") or "")
            if em and ch is not None and int(em.group(1)) == ch:
                end = max(start, ep - 1)
                break
            if e.get("level", 0) == 1 and ep > start:
                end = max(start, ep - 1)
                break
        ce["page_range"] = [start, end]


# An anchor entry whose page deviates from its canonical-order neighbors by
# more than this margin is treated as mislinked (points at a later duplicate)
# and demoted to an estimated page.
_ALIGN_PAGE_OUTLIER_MARGIN = 5


def _align_page_anchor(entry: dict) -> bool:
    """Whether an entry's page is a trusted anchor.

    Promoted/clause entries carry the body node's own PDF page; original
    entries reliably linked to the body (linked_score >= 0.7) carry the
    linked node's page.  Both are ground truth.  Unlinked original entries
    carry an offset estimate (printed page + global offset) and yield to
    anchors when they conflict with the surrounding sequence.
    """
    src = entry.get("source", "")
    if is_promoted_source(src) or src == "clause":
        return True
    return (entry.get("linked_score") or 0) >= 0.7


def _align_num_tuple(entry: dict):
    """Numbering as a comparable tuple, or None when unnumbered."""
    s = (entry.get("numbering") or "").strip()
    if not s:
        return None
    try:
        return tuple(int(p) for p in s.split("."))
    except ValueError:
        return None


def _align_toc_order(entries: list[dict]) -> list[dict]:
    """Final consistency pass: align numbering and page numbers.

    Enforces the invariant that the emitted TOC is self-consistent: in the
    final order, numbering is in logical sequence AND pages are
    non-decreasing, and the two agree (an entry's position is consistent
    with both its numbering and its page).  Both signals use preceding/
    following context:

    1. Numbering context — the numbering field is re-synced from the title
       (single source of truth), then validated against the numbered
       neighbors: a number that goes backward in the sequence and fits
       nowhere (e.g. "1.5" between "2.2" and "2.3"), or a top-level number
       that breaks a dense chapter sequence with a digit-leading title
       (e.g. "35 kV..." read as chapter "35" after chapter 20), is a
       misrecognized content digit → cleared (``numbering_invalid``).

    2. Page context — entries are ordered canonically (numbered entries by
       numbering tuple, unnumbered entries positioned by page with their
       relative order preserved), then pages are made non-decreasing in that
       order: trusted anchors (body-linked / promoted / clause pages) are
       kept; an anchor whose page is an outlier vs both neighbors is demoted
       (mislinked to a later duplicate); unanchored pages are clamped into
       [prev, next] and marked ``page_estimated``.  Entries with no page
       inherit the nearest neighbor's.

    Entries whose page changes lose their node_ids (stale after the move).
    Returns the entries in canonical order; the caller re-sorts with
    ``_toc_sort_key`` (now consistent with both signals) and recomputes
    page_range.
    """
    n = len(entries)
    if n < 2:
        return entries

    # ── 0. Re-sync the numbering field from the title ──
    for e in entries:
        e["numbering"] = _extract_numbering(e.get("title", "")) or None

    nums = [_align_num_tuple(e) for e in entries]
    invalid = [False] * n

    # ── 1a. Numbering sequence validation (backward violations) ──
    # In document order the numbering tuple is non-decreasing.  A number that
    # goes backward vs its nearest numbered predecessor either fits the value
    # sequence of the other numbered entries (an order problem the canonical
    # sort below fixes) or fits nowhere (a misrecognized number → clear it,
    # unless its page says the entry itself is misplaced).
    for i in range(n):
        if nums[i] is None:
            continue
        pi = None
        for j in range(i - 1, -1, -1):
            if nums[j] is not None and not invalid[j]:
                pi = j
                break
        if pi is None or nums[i] >= nums[pi]:
            continue
        # Does nums[i] fit the value sequence of the other numbered entries
        # (between two consecutive values, or a duplicate)?
        others = sorted(nums[j] for j in range(n)
                        if j != i and nums[j] is not None and not invalid[j])
        fits = any(nums[i] == o for o in others) or \
            any(a < nums[i] < b for a, b in zip(others, others[1:]))
        if fits:
            continue  # legitimate number, misplaced in the list → sort fixes it
        # Doesn't fit the value sequence.  A page outlier vs the current
        # neighbors means the entry is misplaced (its page says it belongs
        # elsewhere) → keep the numbering; otherwise the number itself is a
        # misrecognized content digit → clear it.
        pg = entries[i].get("page", 0) or 0
        left = entries[pi].get("page", 0) or 0
        right = 0
        for j in range(i + 1, n):
            right = entries[j].get("page", 0) or 0
            if right > 0:
                break
        if pg > 0 and left > 0 and right > 0:
            lo, hi = min(left, right), max(left, right)
            if pg > hi + _ALIGN_PAGE_OUTLIER_MARGIN or \
                    pg < lo - _ALIGN_PAGE_OUTLIER_MARGIN:
                continue  # misplaced entry, not a bad number
        invalid[i] = True

    # ── 1b. Top-level gap outliers (digit-leading titles, e.g. "35 kV") ──
    # A top-level number far ahead of the preceding chapter (gap >= 5), with
    # no dense continuation after it, a digit-leading title, and a
    # non-"numbering" level source is title content, not a chapter number.
    for i in range(n):
        if invalid[i] or nums[i] is None or len(nums[i]) != 1:
            continue
        x = nums[i][0]
        p = None
        for j in range(i - 1, -1, -1):
            if nums[j] is not None and not invalid[j] and len(nums[j]) == 1:
                p = nums[j][0]
                break
        if p is None or x - p < 5:
            continue
        nxt = None
        for j in range(i + 1, n):
            if nums[j] is not None and not invalid[j] and len(nums[j]) == 1:
                nxt = nums[j][0]
                break
        if nxt is not None and nxt - x <= 1:
            continue  # dense continuation → a legitimate chapter
        if entries[i].get("level_source") == "numbering":
            continue  # confidently recognized chapter pattern
        if re.match(r"^\s*" + re.escape(str(x)), entries[i].get("title", "")):
            invalid[i] = True

    for i in range(n):
        if invalid[i]:
            entries[i]["numbering"] = None
            entries[i]["numbering_invalid"] = True
            nums[i] = None

    # ── 2. Canonical order: numbered entries by numbering tuple, unnumbered
    #      entries positioned by page (relative order preserved) ──
    numbered_idx = sorted((i for i in range(n) if nums[i] is not None),
                          key=lambda i: nums[i])
    unnumbered_idx = [i for i in range(n) if nums[i] is None]
    canonical: list[int] = []
    pending = list(unnumbered_idx)
    for i in numbered_idx:
        pg = entries[i].get("page", 0) or 0
        still = []
        for u in pending:
            if (entries[u].get("page", 0) or 0) <= pg:
                canonical.append(u)
            else:
                still.append(u)
        pending = still
        canonical.append(i)
    canonical.extend(pending)

    # ── 3. Page monotonicity in canonical order (context: prev/next) ──
    anchors = [_align_page_anchor(entries[i]) for i in canonical]
    pages = [entries[i].get("page", 0) or 0 for i in canonical]

    def _set_page(k: int, pg: int) -> None:
        e = entries[canonical[k]]
        if e.get("page", 0) == pg:
            return
        e["page"] = pg
        e["page_estimated"] = True
        e["node_ids"] = []          # old ids were assigned for the old page
        e["orphan_node_ids"] = []
        pages[k] = pg

    # 3a. Demote anchors whose page is an outlier vs both neighbors
    # (mislinked to a later duplicate), iterating to a fixed point (demoting
    # one anchor changes its neighbors' windows).
    for _ in range(3):
        changed = False
        for k in range(n):
            if not anchors[k] or pages[k] <= 0:
                continue
            left = pages[k - 1] if k > 0 and pages[k - 1] > 0 else None
            right = pages[k + 1] if k + 1 < n and pages[k + 1] > 0 else None
            if left is None and right is None:
                continue
            lo = min(v for v in (left, right) if v is not None)
            hi = max(v for v in (left, right) if v is not None)
            if pages[k] > hi + _ALIGN_PAGE_OUTLIER_MARGIN or \
                    pages[k] < lo - _ALIGN_PAGE_OUTLIER_MARGIN:
                anchors[k] = False
                changed = True
        if not changed:
            break

    # 3b. Clamp non-anchors into [prev, next]; inherit for missing pages.
    for k in range(n):
        if anchors[k]:
            continue
        pg = pages[k]
        prev_pg = max((pages[j] for j in range(k) if pages[j] > 0), default=0)
        next_pg = min((pages[j] for j in range(k + 1, n) if pages[j] > 0), default=0)
        if pg <= 0:
            new_pg = prev_pg or next_pg
        elif prev_pg and next_pg:
            new_pg = min(max(pg, prev_pg), next_pg)
        elif prev_pg:
            new_pg = max(pg, prev_pg)
        elif next_pg:
            new_pg = min(pg, next_pg)
        else:
            new_pg = pg
        if new_pg != pg and new_pg > 0:
            _set_page(k, new_pg)

    # 3c. Final monotonicity sweeps: remaining reversals/overshoots are
    # resolved by the non-anchor (or the later entry) yielding.
    for _ in range(2):
        changed = False
        for k in range(1, n):
            if pages[k] > 0 and pages[k - 1] > 0 and pages[k] < pages[k - 1]:
                if anchors[k] and not anchors[k - 1]:
                    _set_page(k - 1, pages[k])
                else:
                    if anchors[k]:
                        anchors[k] = False
                    _set_page(k, pages[k - 1])
                changed = True
        for k in range(n - 2, -1, -1):
            if pages[k] > 0 and pages[k + 1] > 0 and pages[k] > pages[k + 1]:
                if anchors[k] and not anchors[k + 1]:
                    _set_page(k + 1, pages[k])
                else:
                    if anchors[k]:
                        anchors[k] = False
                    _set_page(k, pages[k + 1])
                changed = True
        if not changed:
            break

    return [entries[i] for i in canonical]


def align_toc_and_body(tree: dict, toc_data: dict, toc_metadata: dict = None) -> dict:
    """Three-stage TOC-body alignment: link -> promote -> assign.

    Stage 1: link_toc_to_body  (existing, kept for backward compat)
    Stage 2: promote_body_to_toc  (body nodes -> synthetic TOC entries)
    Stage 3: assign_nodes_to_entries  (node_ids per TOC entry)

    Bilingual TOC: when the document has a secondary-language TOC (e.g. an
    English "Contents" alongside a Chinese 「目次」), only the primary-language
    entries drive the tree; the secondary-language entries are stored
    separately in toc_data["secondary_toc"] so they don't pollute the main
    TOC with duplicate (translated) entries.

    Mutates toc_data in-place and returns it.
    """
    all_entries = toc_data.get("entries", [])
    primary_language = toc_data.get("primary_language")

    # Separate primary and secondary language entries (bilingual TOC support).
    # When no primary_language is set (single-language doc), all entries are
    # primary and behavior is unchanged.
    if primary_language:
        toc_entries = [e for e in all_entries if e.get("language") == primary_language]
        secondary_entries = [e for e in all_entries if e.get("language") != primary_language]
    else:
        toc_entries = all_entries
        secondary_entries = []

    # If no primary-language TOC entries, promote body nodes to synthetic TOC entries
    if not toc_entries:
        body_nodes = _collect_body_titles(tree)
        if body_nodes:
            if toc_metadata is None:
                toc_metadata = {}
            if "page_types" not in toc_metadata:
                toc_metadata["page_types"] = toc_data.get("page_types", {})
            if toc_data.get("back_matter_start") is not None:
                toc_metadata["back_matter_start"] = toc_data["back_matter_start"]
            toc_entries = promote_body_to_toc(tree, [], toc_metadata)
        else:
            return toc_data

    # Normalize: ensure all original TOC entries have source='original'
    for entry in toc_entries:
        if not entry.get("source"):
            entry["source"] = "original"

    # Run full alignment pipeline (primary language only)
    linked_entries = link_toc_to_body(tree, toc_entries)

    # Repair body headings that lost their numbering in extraction (MinerU
    # misclassifies the page-edge chapter number as a page number and drops
    # it): the TOC page kept "10 绝缘管型母线" while the body heading node
    # only has "绝缘管型母线".  Writing the number back keeps tree-rendered
    # outlines consistent with the TOC.
    _backfill_body_heading_numbers(tree, linked_entries)

    # Clean garbage entries (header/footer/metadata incorrectly extracted)
    linked_entries = _clean_garbage_toc_entries(linked_entries)
    
    # Pass page_types to promotion so cover/copyright titles are excluded
    if toc_metadata is None:
        toc_metadata = {}
    if "page_types" not in toc_metadata:
        toc_metadata["page_types"] = toc_data.get("page_types", {})
    # Pass the back-matter start page so promotion skips the back matter's own
    # sections (their numbering restarts at 1 and would pollute the main TOC).
    if toc_data.get("back_matter_start") is not None:
        toc_metadata["back_matter_start"] = toc_data["back_matter_start"]
    
    enriched_entries = promote_body_to_toc(tree, linked_entries, toc_metadata)

    # ── 页码规范化: 统一所有条目的 page 为 PDF 页码 ──
    page_offset, is_double_page = _normalize_toc_pages(enriched_entries)

    final_entries, orphan_nodes = assign_nodes_to_entries(tree, enriched_entries)

    # Get layout orientation from metadata
    layout_orientation = (toc_metadata or {}).get("layout_orientation", "horizontal")
    layout_vertical_ratio = (toc_metadata or {}).get("layout_vertical_ratio", 0.0)

    # Store metadata
    toc_data["metadata"] = {
        "is_double_page": is_double_page,
        "page_offset_k": page_offset,
        "layout_orientation": layout_orientation,
        "layout_vertical_ratio": layout_vertical_ratio,
    }

    # Propagate layout_orientation to top level for easy access
    toc_data["layout_orientation"] = layout_orientation
    toc_data["layout_vertical_ratio"] = layout_vertical_ratio

    toc_data["orphan_nodes"] = orphan_nodes

    # ── Merge clause-level entries (X.0.Y) extracted from body text ──
    # These are numbered paragraphs (not headings) that the document's TOC
    # doesn't list.  Extracted from body blocks in inference.py and passed via
    # toc_data["clause_entries"].  Their pages are already PDF pages, so we
    # just tag content_page and append to the primary TOC.
    clause_entries = toc_data.pop("clause_entries", [])
    if clause_entries:
        for ce in clause_entries:
            # page / linked_body_page 保持为 PDF 页码；content_page 统一为
            # 印刷页码（与 _normalize_toc_pages 对提升条目一致：用 offset
            # 从 PDF 页码反推估计值）。
            pg = ce.get("page", 0) or 0
            if pg > 0:
                if is_double_page:
                    ce["content_page"] = max(1, 2 * pg + page_offset)
                else:
                    ce["content_page"] = max(1, pg - page_offset)
            else:
                ce["content_page"] = 0
        final_entries = final_entries + clause_entries
        final_entries.sort(key=_toc_sort_key)
        # Complete the traceability chain: link each clause to the tree node
        # containing its first block (node_ids / body_block_ids / page_range).
        _link_clause_entries_to_tree(tree, final_entries, page_offset)
        # Relink any level-1 chapter the linker attached to its back-matter
        # duplicate (e.g. "15 套管" -> 修订说明 copy) so it points at its real
        # first clause instead of the appendix.
        _correct_mislinked_chapters(final_entries, page_offset)

    # ── Final order alignment: numbering and page numbers must be mutually
    # consistent.  Uses preceding/following context to clear misrecognized
    # numbering and clamp out-of-sequence pages, so the emitted TOC is
    # ordered by both numbering and page (no out-of-order results). ──
    final_entries = _align_toc_order(final_entries)
    # Re-sort after alignment (page corrections may have moved entries).
    final_entries.sort(key=_toc_sort_key)
    # Recompute page_range after alignment (subtree-span semantics, same as
    # assign_nodes_to_entries).
    _compute_page_ranges(final_entries, _max_body_page(tree))
    toc_data["entries"] = final_entries

    # Store the secondary-language TOC separately (bilingual support).
    # These entries are kept as a parallel reference (title/level/page/language)
    # and do NOT drive the tree.
    if secondary_entries:
        sec_lang_counts: dict[str, int] = {}
        for e in secondary_entries:
            lang = e.get("language", "unknown")
            sec_lang_counts[lang] = sec_lang_counts.get(lang, 0) + 1
        sec_language = max(sec_lang_counts, key=sec_lang_counts.get)
        toc_data["secondary_toc"] = {
            "language": sec_language,
            "entries": secondary_entries,
        }

    # ── Store the back-matter section TOC (e.g. 条文说明) ─────────
    # A back-matter section (条文说明/附录) may carry its own TOC, extracted
    # separately in inference.py (toc_data["back_matter_toc_entries"]).  Its
    # entries duplicate the main chapters at later pages, so they are kept OUT
    # of the main TOC (to avoid polluting it) but stored here as a parallel
    # reference.  The back-matter section shares the document's content
    # pagination, so its printed page numbers are normalized to PDF pages with
    # the SAME offset computed for the main TOC above.
    back_matter_entries = toc_data.pop("back_matter_toc_entries", [])
    if back_matter_entries:
        for e in back_matter_entries:
            cp = e.get("content_page", e.get("page", 0)) or 0
            e["content_page"] = cp  # 印刷页码（TOC 中显示的原始页码）
            # ``page`` still holds the printed page number at this point;
            # convert to PDF page using the main TOC's offset (mirrors the
            # unlinked-entry branch of _normalize_toc_pages).
            if cp > 0:
                if is_double_page:
                    e["page"] = max(1, (cp - page_offset) // 2)
                else:
                    e["page"] = max(1, cp + page_offset)
            else:
                e["page"] = 0
        bm_lang_counts: dict[str, int] = {}
        for e in back_matter_entries:
            lang = e.get("language", "unknown")
            bm_lang_counts[lang] = bm_lang_counts.get(lang, 0) + 1
        bm_language = max(bm_lang_counts, key=bm_lang_counts.get) if bm_lang_counts else "zh"
        toc_data["back_matter_toc"] = {
            "language": bm_language,
            "entries": back_matter_entries,
        }

    return toc_data


def _build_toc_level_map(
    linked_toc_entries: list[dict],
    threshold: float = 0.85,
) -> dict[str, int]:
    """Build a mapping from normalized body title to TOC-inferred depth.

    Only entries with linked_score >= threshold are used to avoid
    polluting the level map with uncertain matches.

    The depth is taken directly from the TOC entry's own ``level`` field —
    the ground-truth hierarchy computed during TOC extraction.  This avoids
    the per-title numbering fallback in :func:`_toc_numbering_depth`, which
    (with no level model) mis-anchors flat GB-standard chapters such as
    "3 基本规定" at depth 2, demoting them one level below their true rank.
    A model-based fallback is kept only for the rare case where an entry
    lacks a valid level.

    Args:
        linked_toc_entries: TOC entries after link_toc_to_body().
        threshold: Minimum linked_score for a link to be considered reliable.

    Returns:
        Dict mapping normalized body title → 1-based toc depth.
    """
    # Fallback model for entries missing a valid level (rare).
    model = build_toc_level_model(linked_toc_entries)
    level_map: dict[str, int] = {}
    for entry in linked_toc_entries:
        is_clause = entry.get("source") == "clause"
        score = entry.get("linked_score")
        # Clause entries (X.0.Y) are merged after assign_nodes_to_entries and
        # carry no linked_score; they are body-extracted so trust them directly.
        if not is_clause and (score is None or score < threshold):
            continue
        body_title = entry.get("linked_body_title")
        if not body_title:
            if not is_clause:
                continue
            # Clause entries have no linked_body_title; match by their own
            # title so their level (2) can correct the clause heading node.
            body_title = entry.get("title", "")
        if not body_title:
            continue
        toc_title = entry.get("title", "")
        depth = entry.get("level")
        if not isinstance(depth, int) or isinstance(depth, bool) or depth < 1:
            depth = _toc_numbering_depth(toc_title, model)
        norm_key = _normalize_title(body_title)
        # Numbered chapter titles (e.g. "1 总则", "2 术语") can be as short as
        # 3 normalized chars; allow a 3-char floor for them while keeping the
        # 4-char floor for unnumbered titles (avoids matching generic words).
        numbering, _ = _parse_numbering(body_title)
        min_len = 3 if numbering else 4
        if norm_key and len(norm_key) >= min_len:
            level_map[norm_key] = depth

    # Normalize: shift all depths so the minimum starts at 1.
    # (Safety net: if a document's TOC has no level-1 entries, the
    # shallowest level is promoted to 1.)  The net applies ONLY when the
    # top-level numbering family is UNCONFIRMED: with a confirmed top
    # family, scheme/top-family anchoring already put real chapters at 1,
    # so min_depth > 1 means the top-level entries simply failed to link
    # and the shallowest linked entry is a genuine sub-level — shifting
    # would mis-anchor the whole map one level up.
    if level_map:
        min_depth = min(level_map.values())
        if min_depth > 1 and not model.get("top_family"):
            shift = min_depth - 1
            level_map = {k: v - shift for k, v in level_map.items()}

    return level_map


def _build_toc_canonical_pages(linked_toc_entries: list[dict]) -> dict[str, int]:
    """Map normalized title → canonical body page from reliable TOC entries.

    The canonical page is the entry's ``linked_body_page``.  A back-matter
    duplicate chapter list (e.g. the 修订说明 / 条文说明 copy of "1 总则")
    carries the same title but sits on a page far from the real body page.
    Matching a node's page against this map lets us tell the real chapter
    (always within a few pages of the canonical page) from its duplicate
    (100+ pages away) *without* relying on ``node_ids`` — which is empty for
    some chapters (e.g. 1 总则 / 2 术语 / 18 电容器), so a node-id-based
    exclusion would miss their duplicates.
    """
    canonical: dict[str, int] = {}
    for entry in linked_toc_entries:
        score = entry.get("linked_score")
        if score is None or score < 0.85:
            continue
        linked_page = entry.get("linked_body_page")
        if linked_page is None:
            continue
        title = entry.get("linked_body_title") or entry.get("title")
        if not title:
            continue
        key = _normalize_title(title)
        if key and key not in canonical:
            canonical[key] = linked_page
    return canonical


# A node whose page is this far from its title's canonical body page is a
# back-matter duplicate.  The real chapter is always within a few pages of its
# canonical page (even when the entry was relinked to the first clause), while
# the 修订说明 duplicate sits 100+ pages later.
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

    return tree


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
                    r"^(第[一二三四五六七八九十百千\d]+[篇章节部]|\d+(?:\.\d+)+|\d+[\.、)．]|[1-9]\d?(?=[\s\u4e00-\u9fff]))",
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
        exist = []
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
        toc_model = build_toc_level_model(linked_entries)
        text_tree, vlm_decisions = validate_title_levels(
            text_tree, toc_level_map, toc_canonical_pages, toc_model)
        # Drive the back-matter section (修订说明 / 条文说明) from its own
        # TOC: link its entries to the sub-chapter nodes and correct their
        # levels, so the section is structured consistently with the main
        # body.  No-op when there is no back-matter TOC.
        text_tree, toc_data = apply_back_matter_toc(text_tree, toc_data)
        text_tree = rebalance_tree(text_tree)
    else:
        # No TOC at all — try to build one from body
        toc_data = align_toc_and_body(text_tree, toc_data, toc_metadata)
        text_tree, toc_data = apply_back_matter_toc(text_tree, toc_data)

    # ── Split clause-level text (X.0.Y) into child nodes ─────────
    # Uses the TOC clause entries (linked via node_ids) to carve numbered
    # paragraphs out of chapter/body text nodes into their own nodes.
    # Runs after level correction/rebalance and before ordered-list extraction.
    split_clauses_into_nodes(text_tree, toc_data)

    # Extract ordered lists from leaf text nodes (purely additive)
    extract_ordered_lists(text_tree)

    # Build output: always wrap with tree+toc for consistency
    output = {
        "tree": text_tree,
        "toc": toc_data if toc_data else {"ranges": [], "entries": [], "page_types": {}},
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
