"""toc linking — split from get_json_tree.py (docs/refactor_giant_files.md)."""

import re
from page_type_detect import detect_layout_orientation, _extract_clause_number, _make_clause_title, build_toc_level_model, resolve_toc_level, _is_top_level_section, _GENERIC_NUMBERING_RE, _token_matches_top_family
from toc_rules import get_list, get_rule, get_set
from .node_ids import _lcs_ratio, _normalize_title
from .numbering import _extract_numbering, _is_subsection, _matches_top_family, _parse_numbering, _toc_numbering_depth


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


# R45 ② fix 3: preface-typed page types eligible for front-matter
# promotion (book-convention sections above 篇/章).
_FRONT_MATTER_PAGE_TYPES = {"preface"}
# R45 ② bisect switch: front-matter promotion (fix 3).  False = ON.
_R45D_FRONT_MATTER = True


def _is_excluded_title(title: str, bbox: list = None, layout_orientation: str = 'horizontal', bypass_short: bool = False) -> bool:
    """Check if a title should be excluded from TOC promotion using pure rules.
    
    Returns True if the title should NOT be promoted.
    All rules are content-agnostic (no specific keywords).
    bypass_short=True skips Rule 3 (too-short) only — fix 3's front-matter
    branch uses it so a 1-char book-convention title like 序 stays
    promotable on a preface page.
    """
    stripped = title.strip()
    
    # Rule 1: Empty or whitespace only
    if not stripped:
        return True
    
    # Rule 2: Pattern-based exclusions
    for pattern in get_list("linking.excluded_title_patterns"):
        if re.search(pattern, stripped):
            return True
    
    # Rule 3: Too short - count meaningful characters
    # Chinese chars, letters, digits are meaningful; punctuation/spaces are not
    meaningful_chars = len([c for c in stripped if c.isalnum() or '\u4e00' <= c <= '\u9fff'])
    if not bypass_short and meaningful_chars < 4:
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
    # The dotted numbering tolerates whitespace after the dots ("16. 2 锡锭"):
    # extraction inserts them there, and a two-char material name then falls
    # to the short-title floor in rule 3 while the strict "x.y" regex missed
    # the exemption (77552: 锡锭/铅锭/钒/铕/铥/镥 and two long 频率元件 titles
    # were deleted; R24 probe _r24/diag_garbage.py).
    if re.match(r'(第[一二三四五六七八九十百千\d]+[篇章节部编卷]|\d+(?:\.\s*\d+)+)', title):
        return False

    # Canonical front/back-matter headings (前言/参考文献/附录...) are real TOC
    # entries even when short and unlinked — never garbage.
    if _normalize_title(title).lower() in get_set("linking.structural_headings"):
        return False

    # Rule 1: Title is too long (>25 chars) and unlinked - likely merged garbage
    if len(title) > 25 and (linked_score is None or linked_score < 0.7):
        return True
    
    # Rule 2: Title contains garbage keywords (header/footer/metadata)
    # Only remove if the title is short AND mostly consists of the keyword
    # This avoids removing legitimate long titles that happen to contain keywords
    for keyword in get_list("linking.garbage_keywords"):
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
            is_numbered = bool(re.match(r'(第[一二三四五六七八九十百千\d]+[篇章节部编卷]|[1-9]\.\d+|\d+\s+\S)', title))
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
    year_run_drop = _find_year_table_row_runs(entries)
    cleaned = []
    removed_count = 0
    year_count = 0
    for i, entry in enumerate(entries):
        if _is_garbage_toc_entry(entry):
            removed_count += 1
        elif i in year_run_drop:
            year_count += 1
        else:
            cleaned.append(entry)

    if removed_count > 0:
        print(f"[TOC Clean] Removed {removed_count} garbage entries")
    if year_count > 0:
        print(f"[TOC Clean] Removed {year_count} year-table-row entries")

    return cleaned


# Bare-year TOC titles ("1949 年") are usually year-column labels of yearly
# data tables (情况表/一览表) that leaked into TOC extraction — a local
# gazetteer TOC can carry dozens of them.  A single bare year CAN be a real
# chronology heading, so garbage is judged on the run level: consecutive
# unlinked year-row titles whose page numbers stay dense (|Δpage| <= 1)
# belong to the rows of one table, not to the document's outline.
_BARE_YEAR_TITLE_RE = re.compile(r'^\d{3,4}\s*年$')
_YEAR_RANGE_TABLE_TITLE_RE = re.compile(r'^\d{3,4}\s*[—–\-~]\s*\d{3,4}\s*年.*表$')
_YEAR_TABLE_RUN_MIN = 5


def _is_year_table_row_title(title: str) -> bool:
    """True for bare-year titles ('1949 年') and year-range table captions
    ('1953—1955 年威海市区公房租金标准一览表') that sit between them."""
    return bool(_BARE_YEAR_TITLE_RE.match(title) or _YEAR_RANGE_TABLE_TITLE_RE.match(title))


def _find_year_table_row_runs(entries: list[dict]) -> set[int]:
    """Indices of consecutive bare-year TOC entries that are table-row labels.

    A run of >= _YEAR_TABLE_RUN_MIN candidate titles (bare year or year-range
    table caption, unlinked, source 'original') with consecutive page deltas
    <= 1 is year-column garbage.  Sparse page progression (a chronology) or a
    linked entry breaks the run.  Only original TOC entries are candidates.
    """
    def _is_candidate(entry: dict) -> bool:
        if entry.get("source", "original") != "original":
            return False
        if entry.get("linked_score") is not None and entry.get("linked_score") >= 0.7:
            return False
        return _is_year_table_row_title(entry.get("title", ""))

    drop: set[int] = set()
    run: list[int] = []

    def _flush() -> None:
        if len(run) >= _YEAR_TABLE_RUN_MIN:
            drop.update(run)

    for i, entry in enumerate(entries):
        if not _is_candidate(entry):
            _flush()
            run = []
            continue
        page = entry.get("page")
        prev_page = entries[run[-1]].get("page") if run else None
        if run and (page is None or prev_page is None or abs(page - prev_page) > 1):
            # Page jump: chronology-like sequence, not one table.
            _flush()
            run = [i]
        else:
            run.append(i)
    _flush()

    return drop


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
    if re.search(r"第[一二三四五六七八九十百千\d]+[篇编卷部]", title):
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

    LCS_THRESHOLD = get_rule("alignment.lcs_threshold")
    structural_headings = get_set("linking.structural_headings")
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
    _NUMBERING_ASSIST_FLOOR = get_rule("alignment.numbering_assist_floor")
    _NUMBERING_ASSIST_SCORE = get_rule("alignment.numbering_assist_score")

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
        is_structural = norm_entry.lower() in structural_headings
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
                    and norm_body.lower() not in structural_headings):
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


# R50 ③ bisect switch: partial-numbering body heading repair.
# 77552: MinerU dropped the chapter number from 7 body headings but
# kept the section number — "10. 1 加工铜及铜合金的牌号和化学成
# 分" printed as "1 加工铜…", "15. 10 镍及镍合金焊丝" as "10 镍及…
# 焊丝".  _backfill_body_heading_numbers only repairs headings whose
# body title carries NO numbering; these carry a fragment and were
# skipped.  When a TOC entry's numbering ends with the body node's
# numbering and the remainders are compatible (equal, or the entry's
# remainder is a truncated prefix ≥6 chars — 77552's printed row
# "11. 1 变形铝及铝合金的牌号和化学" lost "成分" to a wrapped
# line), rewrite the node to "<entry numbering> <body remainder>"
# at the entry level.  A same-titled node at that level may exist as
# a stranded leaf (R35 tie-string hoist pushed 15.10/16.4/17.7/10.4
# leaves into unrelated deep subtrees) while the corrupt node is a
# content container: when the corrupt node has children, rewrite IT
# in place and drop the leaf twin instead of the container; when it
# has none, drop the corrupt node as before.
_R50_PARTIAL_NUMBER_REPAIR = True
_BARE_HEAD_RE = re.compile(r"^(\d+)\s+(\S.*)$")
_R50_REMAINDER_MIN_CHARS = 6


def _repair_partial_number_headings(tree: dict, toc_entries: list[dict]) -> int:
    """Repair body headings whose leading number lost its chapter part.

    Returns the number of repaired/dropped nodes.
    """
    if not _R50_PARTIAL_NUMBER_REPAIR:
        return 0
    entries_info: list[tuple[tuple, str, str, dict]] = []
    for e in toc_entries:
        if not isinstance(e, dict):
            continue
        t = str(e.get("title", ""))
        m = re.match(r"\s*(\d+(?:\s*\.\s*\d+)*\s*\.?)\s*(\S.*)$", t)
        if not m:
            continue
        parts = tuple(int(p) for p in re.findall(r"\d+", m.group(1)))
        rest = _normalize_title(m.group(2))
        if len(rest) < _R50_REMAINDER_MIN_CHARS:
            continue
        entries_info.append((parts, m.group(1).strip(), str(m.group(2)).strip(), e))
    # collect heading nodes with a bare single-number lead
    targets: list[tuple[list, dict, dict]] = []  # (parents, node, info)

    def walk(node, parent):
        if node.get("type") == "text" and node.get("title"):
            t = str(node["title"])
            hm = _BARE_HEAD_RE.match(t.strip())
            if hm and len(t.strip()) > 6:
                targets.append(([parent] if parent else [], node, hm))
        for c in node.get("children") or []:
            walk(c, node)

    walk(tree, None)
    repaired = 0
    for parents, node, hm in targets:
        body_num = int(hm.group(1))
        body_rest = hm.group(2).strip()
        body_rest_norm = _normalize_title(body_rest)
        if len(body_rest_norm) < _R50_REMAINDER_MIN_CHARS:
            continue
        cands = []
        for parts, num_raw, rest_raw, e in entries_info:
            if parts[-1:] != (body_num,):
                continue
            rn = _normalize_title(rest_raw)
            if rn == body_rest_norm or (
                    body_rest_norm.startswith(rn) and len(rn) >= _R50_REMAINDER_MIN_CHARS):
                cands.append((parts, num_raw, e))
        if len(cands) != 1:
            continue
        _parts, num_raw, e = cands[0]
        level = e.get("level")
        if not isinstance(level, int) or not 1 <= level <= 12:
            continue
        new_title = re.sub(r"\s+", " ", num_raw) + " " + body_rest
        target_norm = _normalize_title(new_title)
        # duplicate twin already present at the entry level → drop the
        # corrupt node instead of rewriting (77552 15.10/16.4/17.7)
        twin = [None]
        twin_pl: list[list] = [[]]

        def find_twin(n, pl):
            if twin[0] is not None:
                return
            if (n is not node and n.get("type") == "text"
                    and _normalize_title(n.get("title", "")) == target_norm
                    and n.get("level") == level):
                twin[0] = n
                twin_pl[0] = pl
                return
            for c in n.get("children") or []:
                find_twin(c, n.get("children") or [])

        find_twin(tree, tree.get("children") or [])
        node_has_kids = bool(node.get("children"))
        parent_list = parents[0].get("children") if parents and parents[0] else None
        if twin[0] is not None and not node_has_kids and parent_list is not None:
            try:
                parent_list.remove(node)
                repaired += 1
                continue
            except ValueError:
                pass
        node["title"] = new_title
        node["level"] = level
        if twin[0] is not None and not twin[0].get("children"):
            # container rewritten in place — drop the stranded leaf twin
            try:
                twin_pl[0].remove(twin[0])
            except ValueError:
                pass
        repaired += 1
    return repaired


# R51 ④ bisect switch: stranded-leaf heading hoist + level repair.
# 77552: 5 leaf headings survive with a fully correct title but a
# stranded position and a wrong level — "第 3 章 纯铁和铁粉" L2 stuck
# at the end of 2.4's children, "4. 1. 2炼钢用直接还原铁" L4 buried
# inside 4.1.1's table subtree, "第 19 章" L3 stuck under 18.8, etc.
# Repair: chapter rows (第 N 章) → level 1, inserted before the first
# heading whose leading number is N; fully numbered leaves with ≥2
# number tokens → level = token depth, inserted as a child of the node
# bearing the (k-1)-token prefix, before the first child with a greater
# number tuple.  Single-token table sub-leads ("2. 铁钴合金的磁性能")
# are never touched.
_R50_STRANDED_LEAF_REPAIR = True
_CHAPTER_ROW_RE = re.compile(r"^\s*第\s*(\d+)\s*章")
_FULL_NUM_HEAD_RE = re.compile(r"^\s*(\d+(?:\s*\.\s*\d+)*\s*\.?)\s*")


def _lead_number_tuple(title: str) -> tuple | None:
    m = _FULL_NUM_HEAD_RE.match(str(title))
    if not m:
        return None
    toks = tuple(int(x) for x in re.findall(r"\d+", m.group(1)))
    return toks or None


def _has_text_tail(title: str) -> bool:
    """True when a fully-numbered title carries a real text tail.

    Guard against numeric table fragments (shandong "1.0.0", "3 . 0"):
    a repairable heading has a non-numeric remainder after its leading
    number block, e.g. "4. 1. 2炼钢用直接还原铁" → 炼钢用直接还原铁.
    """
    m = _FULL_NUM_HEAD_RE.match(str(title))
    if not m:
        return False
    return bool(re.sub(r"[\d\s.·•—–\-–]", "", str(title)[m.end():]))


def _has_heading_like_content(n: dict, max_len: int = 40) -> bool:
    """True when a numbered leaf looks like a heading rather than a body row.

    Heading nodes carry no body ``content`` (77552's stranded leaves are
    all 0 chars).  A numbered "leaf" whose content is a 40+ char paragraph
    fragment is a truncated table/body row, not a heading — shandong's
    "9.6 亿元专项资金用于农村改厕工" (1007 chars, content starts mid-
    sentence) and "52.4 万元新建博爱家园 1 个和博爱家" (2429 chars) are
    that false-positive class.
    """
    content = str(n.get("content") or "").strip()
    return len(content) <= max_len


def _looks_like_chapter_row(t: str) -> bool:
    """True for a clean 第 N 章 heading row (77552's stranded chapters).

    74324 counter-example: multi-line junk rows like
    "第14章 二维（2D）液压气动数字元件作者 阮 健 李 胜" carry the
    chapter number but are a title+author concatenation — hoisting those
    scrambles document order downstream.  Clean chapter titles run ≤ 8
    chars in 77552 / ≤ 11 in 74324; the junk rows run 19-40 and say
    作者/主审.
    """
    m = _CHAPTER_ROW_RE.match(t)
    if not m:
        return False
    tail = re.sub(r"\s+", "", t[m.end():])
    return len(tail) <= 12 and "作者" not in t and "主审" not in t


def _repair_stranded_leaf_headings(tree: dict) -> int:
    """Hoist fully-titled leaf headings to their numbering position.

    Returns the number of nodes moved/leveled.
    """
    if not _R50_STRANDED_LEAF_REPAIR:
        return 0

    def is_heading(n: dict) -> bool:
        return n.get("type") == "text" and n.get("title") and 1 <= int(n.get("level") or 0) <= 12

    # document-order pre-order index: leading-number tuple -> anchor node,
    # first token -> anchor node, node id -> its parent's children list.
    # An anchor is a node whose parent list holds the MOST same-first-token
    # numbered siblings (ties: earliest in document order).  Stray copies of
    # the same title in sparse lists lose to the canonical container, so
    # leaves get re-homed next to their real siblings instead of into a
    # random deep orphan list.
    best_by_lead: dict[tuple, tuple] = {}  # key -> (same, order_idx, node)
    best_by_token: dict[int, tuple] = {}
    first_by_token: dict[int, tuple] = {}  # token -> (lead, order_idx, node)
    fb_by_lead: dict[tuple, dict] = {}
    fb_by_token: dict[int, dict] = {}
    parents_of: dict[int, list] = {}
    order: list[dict] = []
    stack: list[dict] = [tree]
    while stack:
        x = stack.pop()
        order.append(x)
        stack.extend(reversed(x.get("children") or []))
    for x in order:
        for c in x.get("children") or []:
            parents_of[id(c)] = x.get("children")
    for oi, x in enumerate(order):
        if not is_heading(x):
            continue
        title = str(x.get("title"))
        t = _lead_number_tuple(title)
        if not t:
            # a clean 第 N 章 row is the anchor for its chapter's 2-token
            # leaves (77552 12.3 镁合金管材 → 第12章 镁及镁合金's children)
            cm = _CHAPTER_ROW_RE.match(title)
            if cm and _looks_like_chapter_row(title):
                t = (int(cm.group(1)),)
        if not t:
            continue
        if t not in fb_by_lead:
            fb_by_lead[t] = x
        if t[0] not in fb_by_token:
            fb_by_token[t[0]] = x
        pl = parents_of.get(id(x))
        same = 0
        if pl:
            for sib in pl:
                if is_heading(sib):
                    st = _lead_number_tuple(sib.get("title"))
                    if st and st[0] == t[0]:
                        same += 1
        if same >= 2:
            cand = (-same, oi)
            cur = best_by_lead.get(t)
            if cur is None or cand < (-cur[0], cur[1]):
                best_by_lead[t] = (same, oi, x)
            cur = best_by_token.get(t[0])
            if cur is None or cand < (-cur[0], cur[1]):
                best_by_token[t[0]] = (same, oi, x)
        # 第 N 章 row / a.b leaf anchor: the LEAST-leading 2+ token node of
        # the chapter.  "most same-token siblings" (the rule above) picks
        # deep children lists instead — 77552 第 2 章 would land inside
        # 2.2's 10-child list rather than before 2.1 in Default Title's.
        if len(t) >= 2:
            cur = first_by_token.get(t[0])
            if cur is None or (t, oi) < (cur[0], cur[1]):
                first_by_token[t[0]] = (t, oi, x)

    def anchor_lead(key: tuple) -> dict | None:
        hit = best_by_lead.get(key)
        return hit[2] if hit else fb_by_lead.get(key)

    def anchor_token(key: int) -> dict | None:
        hit = best_by_token.get(key)
        return hit[2] if hit else fb_by_token.get(key)

    def anchor_first(token: int) -> dict | None:
        hit = first_by_token.get(token)
        return hit[2] if hit else None

    targets: list[tuple[list, dict, tuple, int]] = []  # (plist, node, lead, level)

    def walk(n, pl):
        if is_heading(n) and not n.get("children"):
            t = str(n.get("title"))
            if _looks_like_chapter_row(t):
                lead = (int(_CHAPTER_ROW_RE.match(t).group(1)),)
                # anchor = least-leading a.x section of chapter N; a chapter
                # row sits one level above its own sections (77552 第 3 章
                # L1 above 3.1 纯铁 L2; 篇/卷 books keep 第 N 章 at L2).
                entry = anchor_first(lead[0])
                if entry is not None:
                    tpl = parents_of.get(id(entry))
                    if tpl is not None:
                        level = max(1, int(entry.get("level") or 1) - 1)
                        targets.append((pl, tpl, n, lead, level))
            else:
                toks = _lead_number_tuple(t)
                if toks and len(toks) >= 2 and _has_text_tail(t) and _has_heading_like_content(n):
                    if len(toks) == 2:
                        # a.b leaf → sibling of the least-leading a.x section,
                        # same level as it (77552 12.3 镁合金管材 beside
                        # 12.1 in 第12章 镁及镁合金's list; 74324 篇/卷 books
                        # put 16.2 锡锭 at 16.1's L3).
                        entry = anchor_first(toks[0])
                        if entry is not None:
                            tpl = parents_of.get(id(entry))
                            if tpl is not None:
                                targets.append((pl, tpl, n, toks,
                                                int(entry.get("level") or 1)))
                    else:
                        # a.b.c leaf → child of the a.b heading node, level
                        # = parent level + 1 (NOT token depth: 74324 is a
                        # 篇/卷-structured book where 13.6 is L3, so 13.6.3
                        # is gold-L4; 77552 4.1 is L2, so 4.1.2 is gold-L3)
                        entry = anchor_lead(toks[:-1])
                        if entry is not None:
                            targets.append((pl, entry.setdefault("children", []), n, toks,
                                            int(entry.get("level") or 0) + 1))
        for c in n.get("children") or []:
            walk(c, n.get("children") or [])

    walk(tree, tree.get("children") or [])

    repaired = 0
    for pl, plist, node, lead, level in targets:
        try:
            pl.remove(node)
        except ValueError:
            continue
        # duplicate leaf already at the target list → drop the copy
        dup = False
        for sib in plist:
            if is_heading(sib) and sib is not node and _normalize_title(sib.get("title")) == _normalize_title(node.get("title")):
                dup = True
                break
        if dup:
            repaired += 1
            continue
        idx = len(plist)
        for i, sib in enumerate(plist):
            if is_heading(sib):
                st = _lead_number_tuple(sib.get("title"))
                if st and st > lead:
                    idx = i
                    break
        node["level"] = level
        plist.insert(idx, node)
        repaired += 1
    return repaired


def _iter_tree_nodes(root: dict):
    stack = [root]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(n.get("children") or [])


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
        if _lcs_ratio(_normalize_title(bn_title), _normalize_title(entry.get('title', ''))) >= get_rule("alignment.linked_score_min"):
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
                        # level.  Capped at alignment.max_toc_depth.
                        level = (min(bn_level, get_rule("alignment.max_toc_depth"))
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
        if child_level <= get_rule("alignment.max_toc_depth"):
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

    # R45 ② fix 3 safety data: per-page heading counts, unnumbered
    # draft-level classes and title multiplicities.  A front-matter heading
    # is promoted to level 1 only when it is the SOLE heading on its page,
    # the sole unnumbered member of its draft-level class on preface pages,
    # and a non-duplicated title.  Everything else falls through to the
    # normal path below — numbered list items on preface pages keep their
    # list/supplement handling, deep front-matter drafts keep ①'s rebalance
    # pivot, and repeated headings (weihai 编纂委员会 ×6) keep ①'s
    # supplement depth.
    fm_page_counts: dict[str, int] = {}
    fm_draft_classes: dict[int, int] = {}
    fm_title_counts: dict[str, int] = {}
    for _bn in body_nodes:
        _tn = _normalize_title(_bn["title"])
        fm_title_counts[_tn] = fm_title_counts.get(_tn, 0) + 1
        _pg = str(_bn["page"])
        if _pg in page_types and page_types[_pg] in _FRONT_MATTER_PAGE_TYPES:
            fm_page_counts[_pg] = fm_page_counts.get(_pg, 0) + 1
            if not _parse_numbering(_bn["title"])[0]:
                _lv = _bn.get("level", -1)
                fm_draft_classes[_lv] = fm_draft_classes.get(_lv, 0) + 1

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
        model = build_toc_level_model(
            original_entries,
            page_types=(toc_metadata or {}).get("page_types"),
        )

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
        if doc_title_norm and len(doc_title_norm) >= 6 and _lcs_ratio(norm, doc_title_norm) >= get_rule("alignment.linked_score_min"):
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
        # R45 ② fix 3: front-matter promotion WITH fall-through.  Promote a
        # front-matter heading to level 1 only when it is unambiguously a
        # top-level book-convention title (gates above); anything else
        # falls through to the ① normal path below rather than being
        # skipped — chubanxue's numbered list items on preface pages and
        # weihai's 编纂委员会-style front matter must keep their list,
        # supplement and pivot handling.
        if (str(bn["page"]) in page_types
                and page_types[str(bn["page"])] in _FRONT_MATTER_PAGE_TYPES
                and not _R45D_FRONT_MATTER):  # bisect switch
            _promote = not (bare_numbered or _parse_numbering(bn["title"])[0])
            if _promote and _is_excluded_title(
                    bn["title"], bbox=bn.get("bbox"),
                    layout_orientation=layout_orientation, bypass_short=True):
                _promote = False
            if _promote and (
                    fm_page_counts.get(str(bn["page"]), 0) != 1
                    or fm_draft_classes.get(bn.get("level", -1), 0) != 1
                    or fm_title_counts.get(norm, 0) != 1):
                _promote = False
            if _promote:
                promoted.append({
                    "title": bn["title"],
                    "origin": bn["title"],  # raw body heading text
                    "level": 1,
                    "page": bn["page"],
                    "content_page": bn["page"],  # PDF 页码（提升条目无印刷页码）
                    "block_index": bn["block_index"][0] if bn["block_index"] else 0,
                    "numbering": None,
                    "numbering_type": None,
                    "page_reliable": True,
                    "level_source": "body_promoted",
                    "confidence": 0.9,
                    "reliable": True,
                    "source": "body_promoted",
                    "linked_body_title": bn["title"],
                    "linked_body_page": bn["page"],
                    "linked_score": 1.0,
                })
                continue
            # else: fall through to the ① normal promotion path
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
