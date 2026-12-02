"""toc entries — split from page_type_detect.py (docs/refactor_giant_files.md)."""
from __future__ import annotations

import re

from toc_rules import get_rule

from .page_types import PAGE_TYPE_TOC
from .toc_levels import _GENERIC_NUMBERING_RE, _discover_numbering_scheme, _extract_numbering, _fuse_spatial_and_text_levels, _infer_level_from_title, _infer_levels_from_context, _infer_levels_from_spatial, _is_top_level_section, _score_toc_entries
from .toc_lines import TOC_LINE_PATTERN, _clean_toc_title, _detect_line_language, _extract_target_page, _is_new_toc_line, _is_toc_heading_title, _is_toc_table_figure_caption, _is_toc_title_line, _is_valid_toc_entry, _line_ends_with_page, _page_system_of, _sanitize_page_numbers_by_language
from .toc_pages import _APPENDIX_PREFIX_RE


# ── New magazine TOC rules (feature-based detection) ──────────────

# R1: 3-digit page number prefix at start of line (e.g. "010 京沪高铁...")
# Leading zero is a strong signal of magazine-style TOC article entry.
_MAGAZINE_PAGE_PREFIX_PATTERN = re.compile(r'^0\d{2}\s')


# R2: Location-based sub-header: 2-4 Chinese chars that are city/place names
# These act as category headers within sections like "专题/Feature"
# Common Chinese city names for pattern matching
_LOCATION_CANDIDATE_PATTERN = re.compile(r'^[\u4e00-\u9fff]{2,4}\s*$')
# Numbered section prefixes like "第一卷"/"第三编" — type-detection signal,
# never a location name (shares the char class with TOC_LINE_PATTERN).
_NUMBERED_SECTION_HEADER_RE = re.compile(r"^第[一二三四五六七八九十百千\d]+[篇章节部编卷]\s*$")


# R5: Colon-separated sub-topic: "胜芳：运河边的商贸老时光"
# Chinese colon (：) separates sub-topic name from description
_MAGAZINE_SUBTOPIC_PATTERN = re.compile(r'^([\u4e00-\u9fff]{2,10})：(.+)$')


# R6: Section gap threshold (in normalized y coordinates)
# Large vertical gap between entries indicates a new section boundary
_SECTION_GAP_THRESHOLD = 0.08  # 8% of page height in normalized coordinates


# R28-A: spaced numbering shapes in glued TOC lines. 77552-style
# front-TOC listings glue heads without separators ('…… 64第 5 章 铸铁
# …… 65') and space the dotted head ('5. 6. 2 铬锰…'); _is_new_toc_line
# accepts neither ('第5章' unspaced only; the digit alternative needs a
# space right after the number and so stops at the first '.').  When
# tree.toc_listing_spaced_head is on the tail gate also accepts, at the
# line start: a spaced 第/附录 head, or a spaced dotted head, with the
# tail's own leader+page required after it.  The leader requirement is
# what keeps a wrapped prose fragment from being cut at a bare digit.
# 第-form heads at every chain position the loop sees are then space-
# normalized ('第 5 章' -> '第5章') so pass 3 matches the whole entry
# instead of a bare-digit prefix + tail.  Cut positions stay where R25
# put them (right after a matched entry's page number), so no new cut
# site ever appears inside an entry; off is byte-for-byte R27.
_MIDLINE_HEAD_ALTERNATION = (
    r"(?:第\s*[零一二三四五六七八九十百千\d][\s零一二三四五六七八九十百千\d]*[篇章节部编卷]"
    r"|附\s*录\s*[A-Z0-9]"
    r"|\d+(?:\.\s*\d+)+)")
_SPACED_TOC_HEAD_PATTERN = re.compile(
    _MIDLINE_HEAD_ALTERNATION
    + r"\s*.*(?:[……·]{1,}|\.{2,})\s*\(?\s*[\dIVXivx]+\s*\)?")
# R29-A: in-line seam scan finds where the NEXT entry starts inside the
# line, before the R28 cut point (which sits at the end of the first full
# TOC-line match).  A seam is a legal cut only when both sides prove it:
# the head side ends with a leader+page ('…… 21 ' / '153附录 A') or
# already starts with a chain head ('2. 2. 10 高温…高温 4. 2. 7 锰铁
# …… 53'), and the tail side is a SPACED head carrying its OWN
# leader+page.  Requiring the SPACED numbering shape at the seam head is
# what keeps two-column interleaved listings out: 74324's front TOC
# prints the columns glued with unspaced heads ('8.2.1 单向比例电磁铁的
# 结构与工作 9.5 比例方向控制阀 …… 498' / '原理…… 401 9.5.1 …… 498'),
# and cutting there truncates the left-column entry whose continuation
# lives on the next line; 77552's front TOC — the case the rule targets —
# numbers its heads spaced ('2. 2. 7 … 4. 2. 3 …… 50'), so only its
# seams survive the shape gate.  A dotted standard code ('GB/T
# 1222.1-2012') stays excluded by the boundary guards: the seam must
# start after whitespace, a digit or ')' (a page boundary), and the head
# must not continue into '-digit' (version suffix).  The 第-form is kept
# out of the seam gate: 74324's front TOC glues a 第-form chapter line
# after a page ('xProPneu ……… 1037第 18章 液压数字孪生建模与HyPneu仿真软件
# ……… 1038'); its tree builder merges 第-form chapter entries into the
# body headings, so cutting that seam injects a level-1 entry gold does
# not have (ablation: +1 produced, +0 matched).  77552's gains come from
# the spaced numbered and 附录 seams alone, which the gate keeps.
_MIDLINE_HEAD_START_PATTERN = re.compile(_MIDLINE_HEAD_ALTERNATION)
_MIDLINE_SPACED_HEAD_START = re.compile(r"(?:附\s*录\s+[A-Z0-9]|\d+\.\s+\d+)")
_MIDLINE_SEAM_STOP_DASH = "-－—–"
_DI_HEAD_NORMALIZE = re.compile(
    r"^(第\s*)([零一二三四五六七八九十百千\d]+(?:\s+[零一二三四五六七八九十百千\d]+)*)(\s*)([篇章节部编卷])")


def _normalize_glued_head(part: str) -> str:
    """R28-A: fold a spaced 第 head ('第 5 章') at the start of a part."""
    return _DI_HEAD_NORMALIZE.sub(lambda m: "第" + m.group(2).replace(" ", "") + m.group(4),
                                  part, count=1)


def _midline_glued_seam(rest: str) -> int | None:
    """R29-A: earliest in-line position where a glued next entry starts.

    Scans spaced chain-head shapes inside ``rest``; position 0 is skipped
    (that is the line's own head).  Returns the earliest seam whose head
    side ends with a leader+page or starts with a chain head, and whose
    tail side is a spaced numbered/附录 head with its own leader+page
    (spaced 第-form tails are excluded — see the pattern comment).
    """
    for match in _MIDLINE_HEAD_START_PATTERN.finditer(rest):
        j = match.start()
        if j <= 0:
            continue
        prev = rest[j - 1]
        if not (prev.isspace() or prev.isdigit() or prev == ")"):
            continue
        tail = rest[j:].strip()
        head_at_tail = _MIDLINE_SPACED_HEAD_START.match(tail)
        if not head_at_tail or not _SPACED_TOC_HEAD_PATTERN.match(tail):
            continue
        end = head_at_tail.end()
        if end < len(tail) and tail[end] in _MIDLINE_SEAM_STOP_DASH:
            continue
        head_part = rest[:j].rstrip()
        if _line_ends_with_page(head_part) or _MIDLINE_SPACED_HEAD_START.match(head_part):
            return j
    return None


def _split_glued_toc_line(line: str) -> list[str]:
    """Split a physical TOC line that glues 2-3 entries side by side.

    Front-TOC listing pages often print several entries on one physical
    line ('18. 3. 2 铂及铂合金板和带…… 917 18. 3. 3 铂及铂合金箔……… 918');
    pass 3's TOC_LINE_PATTERN.search would take the first match only and
    lose the tail entries.  Cut at the end of the first TOC-line match
    while the tail is itself a TOC line starting with a chain head
    (_is_new_toc_line) — a wrapped fragment or prose tail is left
    untouched, and a single-match line returns byte-identical, so
    non-glued lines are unaffected.

    R28-A (tree.toc_listing_spaced_head, on only): the tail gate
    additionally accepts spaced 第/附录 heads, and a spaced 第 head at a
    chain position the loop cuts to is normalized to its unspaced shape.
    A line the loop never cuts is returned byte-for-byte even when on,
    so the already-extractable standalone spaced-head lines are
    untouched.  Off is byte-for-byte R27.

    R29-A (tree.toc_listing_midline_head, on only): the loop may also
    cut at the earliest in-line seam (_midline_glued_seam) where the
    next entry's spaced chain head starts inside the line, which the
    R28 cut point (end of the first full match) cannot reach when that
    match already swallowed the glued tail entry.  The earliest legal
    cut wins; where the seam coincides with or trails the R28 point the
    output is byte-for-byte R28, and off is byte-for-byte R28 as well.

    R40-A (tree.toc_listing_midline_tail_entry, on only): when the R28
    match swallowed the seam inside its OWN title ('2. 2. 7 贵金属及其
    合金牌号的表示 4. 2. 3 高纯金属铬 …… 50' — the parent entry lost its
    leaders+page, so cut stays None), the part-split relied on pass-2
    continuation absorb to rebuild the merged line, and absorb re-glued
    the page-carrying tail into the page-less head as ONE polluted entry
    ('_is_new_toc_line' rejects the spaced dotted head).  There the loop
    now emits the joined merged line — byte-identical to what absorb
    produces from the parts today, so the entry that currently carries
    the PARENT listing entry is untouched — plus the tail part as its own
    line, and pass 3 gives the tail a novel toc_data entry the R24-A
    salvage / R36 special-site machinery can materialize.  Only
    head-starting swallowed lines fire (the seam head side must start
    with a spaced chain head): a seam accepted on the page-ending head
    side ('方法…… 21 4. 2. 4 金属锰 …… 51') already extracts both entries
    through the R29 part-split and stays byte-for-byte R29.  Off is
    byte-for-byte R29.
    """
    spaced_head = get_rule("tree.toc_listing_spaced_head")
    midline_head = get_rule("tree.toc_listing_midline_head")
    midline_tail = get_rule("tree.toc_listing_midline_tail_entry")
    parts: list[str] = []
    rest = line
    while True:
        m = TOC_LINE_PATTERN.search(rest)
        if not m or not m.end():
            break
        cut: int | None = None
        tail = rest[m.end():].strip()
        if tail and TOC_LINE_PATTERN.search(tail) and (
                _is_new_toc_line(tail)
                or (spaced_head and bool(_SPACED_TOC_HEAD_PATTERN.match(tail)))):
            cut = m.end()
        if midline_head:
            seam = _midline_glued_seam(rest)
            if seam is not None and (cut is None or seam < cut):
                if cut is None and midline_tail and seam < m.end() \
                        and _MIDLINE_SPACED_HEAD_START.match(rest):
                    parts.append(rest[:seam].strip() + rest[seam:].strip())
                    rest = _normalize_glued_head(rest[seam:].strip()) if spaced_head else rest[seam:].strip()
                    continue
                cut = seam
        if cut is None:
            break
        parts.append(rest[:cut].strip())
        rest = _normalize_glued_head(rest[cut:].strip()) if spaced_head else rest[cut:].strip()
    parts.append(rest.strip())
    return parts


def extract_toc_entries_from_blocks(
    blocks: list[dict],
) -> list[dict]:
    """Extract structured TOC entries from blocks on detected TOC pages.

    Handles multi-line text blocks where multiple TOC entries are concatenated.
    Uses regex to extract {title, level, target_page} from TOC page blocks.
    The level comes from the VLM title_level task result or is inferred from
    title numbering patterns.

    Continuation absorb works ACROSS block boundaries: OCR often splits one TOC
    entry across multiple content_list blocks (e.g. "8.1.3 交流本整型电磁铁基本"
    in one block, "特性 …… 368" in the next). Lines are first collected from all
    TOC blocks in reading order, then continuation lines (no section prefix,
    previous line has no page yet) are absorbed into the previous line.

    Args:
        blocks: List of blocks (should already have page_type field).

    Returns:
        List of TOC entries: [{"title": str, "level": int, "page": int, ...}, ...]
    """
    # Native MinerU UUID per block, so TOC entries stay traceable to
    # middle_json.json (mirrors the clause entries' block_id).
    src_id_by_block = {b.get("id", -1): b.get("block_id") for b in blocks}

    # Pass 1: collect all TOC content lines across blocks, in reading order.
    # Each entry is (text, block_id, level, bbox).
    raw_lines: list[tuple[str, int, int, list[float], bool]] = []
    for block in blocks:
        if block.get("page_type") != PAGE_TYPE_TOC:
            continue

        btype = block.get("type", "text")
        # Skip non-content blocks on TOC pages
        if btype in ("image", "table", "page_number", "header", "footer"):
            continue

        content = str(block.get("content", "")).strip()
        if not content:
            continue

        block_id = block.get("id", -1)
        block_level = block.get("level", -1)
        block_bbox = block.get("bbox", [0, 0, 0, 0])

        # Count lines in this block.  When a block contains multiple
        # TOC lines they all share the same block-level bbox, so the
        # per-line indent is meaningless — mark as multi_line.  Physical
        # lines that glue several entries side by side are split here so
        # pass 2's continuation absorb and pass 3's one-match-per-line
        # each see a single entry.
        lines_in_block: list[str] = []
        for _raw_ln in content.split("\n"):
            _raw_ln = _raw_ln.strip()
            if _raw_ln:
                lines_in_block.extend(_split_glued_toc_line(_raw_ln))
        multi_line = len(lines_in_block) > 1
        for _ln in lines_in_block:
            raw_lines.append((_ln, block_id, block_level, list(block_bbox), multi_line))

    # Pass 2: continuation absorb across block boundaries.
    merged_lines: list[tuple[str, int, int, list[float], bool]] = []
    for _ln, _bid, _lvl, _bbox, _multi in raw_lines:
        # Magazine-style: if previous line is a short city name (2-4 Chinese chars)
        # without page number, and current line starts with page number prefix,
        # combine them into one entry (e.g. "北京" + "022老舍..." → "北京022老舍...")
        prev_txt = merged_lines[-1][0] if merged_lines else ""
        _is_city_name = bool(re.match(r'^[\u4e00-\u9fff]{2,4}\s*$', prev_txt))
        _is_page_prefix = bool(re.match(r'^\d{2,3}', _ln))
        _prev_no_page = not _line_ends_with_page(prev_txt)
        
        if (
            merged_lines
            and not _is_new_toc_line(_ln)
            and not _line_ends_with_page(merged_lines[-1][0])
        ):
            # Absorb into the unfinished previous line (keep its block_id/level/bbox/multi)
            prev_txt, prev_bid, prev_lvl, prev_bbox, prev_multi = merged_lines[-1]
            merged_lines[-1] = (prev_txt + _ln, prev_bid, prev_lvl, prev_bbox, prev_multi)
        elif (
            merged_lines
            and _prev_no_page
            and _APPENDIX_PREFIX_RE.match(prev_txt)
            and re.match(r"^\d", _ln)
        ):
            # Appendix heading split across lines: the title part starts
            # with a digit ("35 kV 及以下…"), which _is_new_toc_line would
            # otherwise treat as a brand-new numbered entry and drop the
            # "附录 X" prefix from the TOC title.  Only digit-leading
            # continuations are absorbed — an unnumbered back-matter line
            # ("编制说明 …… 51") after a page-less appendix line is a
            # separate entry, not a continuation.  A space is inserted so
            # the rejoined title matches the single-line form
            # ("附录 D（资料性） 35 kV ……").
            prev_txt, prev_bid, prev_lvl, prev_bbox, prev_multi = merged_lines[-1]
            merged_lines[-1] = (
                prev_txt + (" " if not prev_txt.endswith(" ") else "") + _ln,
                prev_bid, prev_lvl, prev_bbox, prev_multi,
            )
        elif (
            merged_lines
            and _is_city_name
            and _is_page_prefix
            and _prev_no_page
        ):
            # Magazine-style: combine city name with page-prefixed subtitle
            prev_txt, prev_bid, prev_lvl, prev_bbox, prev_multi = merged_lines[-1]
            merged_lines[-1] = (prev_txt + _ln, prev_bid, prev_lvl, prev_bbox, prev_multi)
        else:
            merged_lines.append((_ln, _bid, _lvl, _bbox, _multi))

    # Pass 3: extract per merged line.
    entries = []
    for line, block_id, block_level, block_bbox, multi_line in merged_lines:
        # Try to match TOC entry pattern
        m = TOC_LINE_PATTERN.search(line)
        if not m:
            # No leading section prefix.  Some TOC entries have none —
            # unnumbered front/back matter ("编制说明 …… 51", "参考文献 …… 55")
            # or title-only lines ("第1篇 液压技术基础").  Test the CLEANED
            # title (page/leader stripped): the raw line's trailing "…… 51"
            # would otherwise defeat the anchored ^...$ heading patterns and
            # silently drop the entry.
            clean_title = _clean_toc_title(line)
            if clean_title and (
                _is_toc_title_line(clean_title) or _is_top_level_section(clean_title)
            ):
                level = block_level
                if level <= 0:
                    level = _infer_level_from_title(clean_title)
                num, ntype = _extract_numbering(clean_title)
                # Try to extract page number from magazine-style entries (e.g. "010京沪高铁")
                target_page = _extract_target_page(line)
                entry = {
                    "title": clean_title,
                    "origin": line,  # raw TOC line (pre-cleaning) for text retrieval
                    "level": level,
                    "page": target_page or 0,
                    "content_page": target_page or 0,  # 印刷页码（TOC 中显示的原始页码）
                    "page_system": _page_system_of(line),
                    "block_index": block_id,
                    "block_id": src_id_by_block.get(block_id),
                    "_x0": block_bbox[0] if len(block_bbox) >= 1 else 0,
                    "_y0": block_bbox[1] if len(block_bbox) >= 2 else 0,
                    "_y1": block_bbox[3] if len(block_bbox) >= 4 else 0,
                    "_single_line": not multi_line,
                    "numbering": num,
                    "numbering_type": ntype,
                }
                entries.append(entry)
            continue

        # Extract title and target page
        full_match = m.group()
        target_page = _extract_target_page(full_match)
        clean_title = _clean_toc_title(full_match)

        if not clean_title:
            continue

        level = block_level
        if level <= 0:
            level = _infer_level_from_title(clean_title)

        num, ntype = _extract_numbering(clean_title)
        entry = {
            "title": clean_title,
            "origin": line,  # raw TOC line (pre-cleaning) for text retrieval
            "level": level,
            "page": target_page or 0,
            "content_page": target_page or 0,  # 印刷页码（TOC 中显示的原始页码）
            "page_system": _page_system_of(line),
            "block_index": block_id,
            "block_id": src_id_by_block.get(block_id),
            "_x0": block_bbox[0] if len(block_bbox) >= 1 else 0,
            "_y0": block_bbox[1] if len(block_bbox) >= 2 else 0,
            "_y1": block_bbox[3] if len(block_bbox) >= 4 else 0,
            "_single_line": not multi_line,
            "numbering": num,
            "numbering_type": ntype,
        }
        entries.append(entry)

    # Filter out garbage entries (short fragments from line splits, pure numbers)
    entries = [e for e in entries if _is_valid_toc_entry(e["title"])]

    # Filter out TOC page headings ("目 次", "目录", "Contents", ...) — they
    # label the TOC page itself and are not entries of the TOC.  Keeping them
    # would add spurious L1 nodes and distort level validation.
    entries = [e for e in entries if not _is_toc_heading_title(e["title"])]

    # Filter out table/figure captions ("表 1 ...", "图 2 ...") — they
    # reference specific tables/figures, not document sections.  Keeping them
    # pollutes the TOC and their leading numbers dilute the flat-numbered
    # chapter run, breaking the top-level level guard (real chapters get
    # demoted to L2).  Detected via the raw origin line, since the "表"/"图"
    # prefix is stripped from the cleaned title.
    entries = [e for e in entries if not _is_toc_table_figure_caption(e.get("origin", ""))]


    # Tag each entry with its dominant language (bilingual TOC support).
    # A bilingual document (e.g. 中文「目次」+ 英文 "Contents") produces two
    # language groups; downstream uses this to keep the primary language as the
    # tree-driving TOC and store the secondary language separately.
    for e in entries:
        e["language"] = _detect_line_language(e["title"])

    # Validate page-number monotonicity PER LANGUAGE.  Sanitizing the combined
    # list would treat the secondary language's first page (which restarts the
    # page sequence) as a reversal outlier and wrongly zero it.  Grouping by
    # language keeps each TOC section's pages validated as its own monotonic
    # sequence.  (Entries are mutated in place, so original order is preserved.)
    _sanitize_page_numbers_by_language(entries)

    # ── Level fusion (numbering > spatial > text) ──────────────
    # 1. Auto-discover numbering scheme and apply it.
    #    Works for ANY numbering style — dotted, Chinese,
    #    Roman, lettered, parenthesized, or mixed.
    scheme = _discover_numbering_scheme([e.get("title", "") for e in entries])
    if scheme:
        for e in entries:
            m = _GENERIC_NUMBERING_RE.match(e.get("title", ""))
            if m and m.group() in scheme:
                e["level"] = scheme[m.group()]
                e["level_source"] = "numbering"

    # 2. Apply spatial inference for entries without numbering.
    spatial_levels = _infer_levels_from_spatial(entries)
    if spatial_levels is not None:
        entries = _fuse_spatial_and_text_levels(entries, spatial_levels)

    # 3. Infer levels for unnumbered entries from context.
    #    "概述", "前言", "参考文献" etc. get the level of adjacent
    #    numbered entries — they're usually at the same hierarchy.
    _infer_levels_from_context(entries)

    # Clean up internal fields from output (always, not only when
    # spatial inference ran).
    for e in entries:
        e.pop("_x0", None)
        e.pop("_y0", None)
        e.pop("_y1", None)
        e.pop("_single_line", None)

    # ── 4. Confidence scoring ─────────────────────────────────
    _score_toc_entries(entries)
    
    # ── 5. Quality improvements for magazine-style TOC ─────────
    _improve_magazine_toc_quality(entries)
    
    return entries


# ─── Magazine TOC quality improvements ───────────────────────────

# Patterns indicating merged/garbled entries
_MERGED_ENTRY_PATTERNS = [
    r'$\d+[^$]*$',  # LaTeX/math artifacts like $082270^{\circ}$
    r'——.*——',  # Double em-dash (merged entries)
    r'[:：].*[:：]',  # Multiple colons (merged entries)
    r'\d{2,3}[\u4e00-\u9fff].*\d{2,3}[\u4e00-\u9fff]',  # Multiple page-prefixed entries merged on one line
]


def _improve_magazine_toc_quality(entries: list[dict]) -> None:
    """Improve TOC quality for magazine-style documents.
    
    Fixes:
    1. Normalize section header levels (bilingual headers like "印象 Impression")
    2. Inherit page number from next sub-entry for section headers with page=0
    3. Split merged/garbled entries
    4. Clean LaTeX/math artifacts from titles
    5. Apply new magazine TOC rules (R1-R6):
       - R1: 3-digit page prefix detection
       - R2: Location-based sub-headers
       - R3: Multi-line article grouping
       - R4: Grid layout detection
       - R5: Colon-separated sub-topic parsing
       - R6: Section boundary detection
    """
    if not entries:
        return
    
    # Step 1: Normalize section header levels to L1 (parent)
    # Section headers are parent categories (no indent), sub-entries are children (indented).
    # Use feature-based detection instead of hardcoded list.
    for i, entry in enumerate(entries):
        title = entry.get("title", "")
        if _is_magazine_section_header(title, entry, entries, i):
            entry["level"] = 1
            entry["level_source"] = "magazine_section"
    
    # Step 1b: Hierarchical level normalization within each section
    # After section headers are identified as L1, normalize sub-entry levels
    # to ensure continuity (no jumps > 1) and proper hierarchy.
    # For magazine TOC: section header = L1, ALL sub-entries = L2.
    # This fixes cases where spatial inference assigns inconsistent levels
    # (e.g., 畅游 sub-entries get L4 while other sections get L2).
    i = 0
    while i < len(entries):
        entry = entries[i]
        if entry.get("level", 1) == 1 and entry.get("level_source") == "magazine_section":
            # Collect consecutive sub-entries under this section
            sub_start = i + 1
            sub_end = sub_start
            while sub_end < len(entries):
                e = entries[sub_end]
                if e.get("page", 0) == 0:
                    break
                if e.get("level", 1) == 1:
                    break  # Next section header
                sub_end += 1
            
            # Normalize: ALL sub-entries under a magazine section header should be L2.
            # This ensures level continuity (L1 -> L2, no jumps).
            if sub_end > sub_start:
                for s in entries[sub_start:sub_end]:
                    s["level"] = 2
                    s["level_source"] = "magazine_subentry"
            
            i = sub_end  # Skip past this section's sub-entries
        else:
            i += 1
    
    # Step 2: Inherit page from next sub-entry for section headers with page=0
    for i, entry in enumerate(entries):
        if entry.get("page") == 0 and _is_magazine_section_header(entry.get("title", ""), entry, entries, i):
            # Look ahead for next entry with page > 0
            for j in range(i + 1, len(entries)):
                if entries[j].get("page", 0) > 0:
                    entry["page"] = entries[j]["page"]
                    entry["page_reliable"] = False  # Mark as inherited
                    break
    
    # Step 3: Clean LaTeX/math artifacts from all titles
    for entry in entries:
        title = entry.get("title", "")
        cleaned = _clean_math_artifacts(title)
        if cleaned != title:
            entry["title"] = cleaned
    
    # Step 4: Split merged entries (e.g., "A——B" or "A:B:C")
    split_entries = []
    for entry in entries:
        title = entry.get("title", "")
        if _is_merged_entry(title):
            # Try to split on common delimiters
            parts = _split_merged_title(title)
            for idx, part in enumerate(parts):
                part = part.strip()
                if part:
                    new_entry = dict(entry)
                    new_entry["title"] = part
                    if idx > 0:
                        new_entry["confidence"] = min(new_entry.get("confidence", 0.5), 0.4)
                    split_entries.append(new_entry)
        else:
            split_entries.append(entry)
    
    # Replace entries with split versions if any splits occurred
    if len(split_entries) != len(entries):
        # Update the entries list in place
        entries.clear()
        entries.extend(split_entries)

    # Step 5: Apply new magazine TOC rules (R1-R6)
    _apply_magazine_rules(entries)

    # Step 6: Regression validation — fix anomalies using title length & distribution
    _validate_toc_levels(entries)


def _is_magazine_section_header(title: str, entry: dict, entries: list, index: int) -> bool:
    """Detect magazine-style section headers using feature rules.
    
    Features:
    1. Bilingual pattern: Chinese chars + space + English word (e.g., "印象 Impression")
    2. Short length: typically 2-15 characters
    3. No page number: page=0 indicates section header
    4. Multiple sub-entries: followed by ≥2 entries with page numbers
    5. Similar length to peers: parallel section headers have similar lengths
    6. Similar sub-count: parallel sections have similar article counts
    """
    title = title.strip()
    if not title:
        return False

    # Hard guard: multi-level dotted numbering ("6.9 AR 内容", "7.2 公式")
    # marks a standard-style subsection, never a magazine section header.
    # Without this, a short bilingual title like "6.9 AR 内容" (Chinese +
    # "AR") scores high on the feature rules below and is forced to L1,
    # overriding the numbering-derived level (d:2 → L2).  The lookahead
    # requires a space/CJK boundary after the number so technical terms like
    # "2.4GHz 天线" are not treated as section numbering.
    if re.match(r"\d+(?:\.\d+)+(?=[\s\u3000\u4e00-\u9fff]|$)", title):
        return False

    # Feature 1: Bilingual pattern (Chinese + English word, not LaTeX artifacts)
    has_chinese = bool(re.search(r'[\u4e00-\u9fff]', title))
    # Match English words (2+ letters) but exclude LaTeX patterns like $...$
    clean_title = re.sub(r'\$[^$]*\$', '', title)  # Remove LaTeX artifacts
    has_english = bool(re.search(r'[A-Za-z]{2,}', clean_title))
    is_bilingual = has_chinese and has_english
    
    # Feature 2: Short length (section headers are typically very short, 2-15 chars)
    is_short = len(title) <= 15
    
    # Feature 3: No page number (section headers often have page=0)
    has_no_page = entry.get("page", 0) == 0
    # Hard guard: non-bilingual entries with page > 0 are articles, not section headers.
    # This prevents false positives like "京沪高铁，让旅客出行更美好" (page=10)
    # from being misclassified as section headers just because they are short and
    # followed by many other entries.
    if not is_bilingual and not has_no_page:
        return False

    
    # Feature 4: Followed by **multiple** sub-entries with page numbers (≥2)
    # Count consecutive sub-entries after this entry
    sub_entry_count = 0
    if index < len(entries) - 1:
        for j in range(index + 1, len(entries)):
            next_e = entries[j]
            # Stop counting if we hit another page=0 entry (likely another section)
            if next_e.get("page", 0) == 0:
                break
            if next_e.get("page", 0) > 0:
                sub_entry_count += 1
    has_multiple_subs = sub_entry_count >= 2  # At least 2 sub-entries
    
    # Feature 5: Similar length to other no-page entries (parallel sections)
    # Collect lengths of all page=0 entries to check for length consistency
    has_similar_length = False
    if has_no_page:
        no_page_entries = [e for e in entries if e.get("page", 0) == 0]
        if len(no_page_entries) >= 3:  # Need at least 3 to compute meaningful stats
            lengths = [len(e.get("title", "")) for e in no_page_entries]
            current_len = len(title)
            # Calculate mean and check if current length is within 1.5x of mean
            mean_len = sum(lengths) / len(lengths)
            if mean_len > 0:
                ratio = current_len / mean_len
                has_similar_length = 0.5 <= ratio <= 2.0  # Within 50%-200% of mean
    
    # Feature 6: Sub-entry count consistency among parallel sections
    # If multiple page=0 entries exist, check if their sub-entry counts are similar
    has_similar_sub_count = False
    if has_no_page and has_multiple_subs:
        no_page_entries = [e for e in entries if e.get("page", 0) == 0]
        if len(no_page_entries) >= 3:
            # Count sub-entries for each page=0 entry
            sub_counts = []
            for i, sec in enumerate(no_page_entries):
                idx = entries.index(sec)
                count = 0
                for j in range(idx + 1, len(entries)):
                    if entries[j].get("page", 0) == 0:
                        break
                    if entries[j].get("page", 0) > 0:
                        count += 1
                sub_counts.append(count)
            # Check if current entry's sub count is within range of others
            if len(sub_counts) >= 3:
                valid_counts = [c for c in sub_counts if c >= 2]
                if len(valid_counts) >= 2:
                    mean_count = sum(valid_counts) / len(valid_counts)
                    # Current count should be within 0.5-2.0x of mean
                    if mean_count > 0:
                        ratio = sub_entry_count / mean_count
                        has_similar_sub_count = 0.5 <= ratio <= 2.0
    
    # Scoring: need multiple features to match
    score = 0
    if is_bilingual:
        score += 2  # Strong indicator
    if is_short:
        score += 1
    if has_no_page:
        score += 1
    if has_multiple_subs:
        score += 2  # Multiple sub-entries is stronger signal
    if has_similar_length:
        score += 1  # Parallel section length consistency
    if has_similar_sub_count:
        score += 1  # Parallel section sub-count consistency
    
    # Threshold: need at least 2 features, or bilingual + 1 more
    return score >= 3 or (is_bilingual and score >= 2)


def _clean_math_artifacts(title: str) -> str:
    r"""Normalize LaTeX/math artifacts in titles to readable text.

    GB-standard TOC lines wrap units/subscripts in inline math:
        $1\mathrm{kV}$   -> 1kV
        $\mathrm{SF}_6$  -> SF6
    Older magazine TOCs wrap page numbers in math ($082270^{\circ}$);
    those are still dropped because a bare number is not content.
    """
    def _math_to_text(s: str) -> str:
        s = re.sub(r'\\mathrm\s*', '', s)                    # \mathrm -> ''
        s = re.sub(r'\\text\s*\{([^}]*)\}', r'\1', s)        # \text{X} -> X
        s = s.replace('\\circ', '°').replace('\\cdot', '·')
        s = re.sub(r'\\[a-zA-Z]+', '', s)                    # drop other commands
        s = re.sub(r'[\{\}]', '', s)                         # drop braces
        s = re.sub(r'[_^]', '', s)                           # drop sub/superscript markers
        s = re.sub(r'\s+', '', s)                            # math mode ignores spaces
        return s.strip()

    def _math_repl(m: 're.Match') -> str:
        text = _math_to_text(m.group(1))
        # A bare number (e.g. a page number like 082270) is not content -> drop.
        if re.fullmatch(r'[\d°·\s]+', text):
            return ''
        return text

    # Convert $...$ math to plain text (pairs of $, non-greedy)
    title = re.sub(r'\$([^$]*)\$', _math_repl, title)
    # Remove any remaining unmatched braces
    title = re.sub(r'\{[^}]*\}', '', title)
    # Clean up extra spaces and punctuation
    title = re.sub(r'\s+', ' ', title).strip()
    # Remove trailing/leading punctuation
    title = title.strip(' ,;:—-')
    return title


def _is_merged_entry(title: str) -> bool:
    """Check if title appears to be merged entries."""
    for pattern in _MERGED_ENTRY_PATTERNS:
        if re.search(pattern, title):
            return True
    # Also check for very long titles with multiple colons/em-dashes
    if title.count('——') > 0 or title.count(':') > 1 or title.count('：') > 1:
        return True
    if len(title) > 50 and ('——' in title or '：' in title):
        return True
    # Check for multiple page-prefixed entries on one line (e.g. "010京沪... 012铁路... 014高铁...")
    if len(title) > 30 and len(re.findall(r'\d{2,3}[\u4e00-\u9fff]', title)) >= 2:
        return True
    return False


def _split_merged_title(title: str) -> list[str]:
    """Split a merged title into separate entries."""
    import re
    # Split on em-dash or colon patterns
    parts = re.split(r'[——:：]+', title)
    # Clean each part
    cleaned = []
    for part in parts:
        part = _clean_math_artifacts(part.strip())
        if part:
            cleaned.append(part)
    
    # If we still detect multiple page-prefixed entries, split by page prefix
    # (e.g. "010京沪... 012铁路... 014高铁..." → ["010京沪...", "012铁路...", "014高铁..."])
    # Use a pattern that matches leading-zero 3-digit page numbers (010, 012, etc.)
    # or 2-3 digit page numbers at word boundaries followed by Chinese text
    page_prefix_pattern = r'(?:^|(?<=\s))0\d{2}[\u4e00-\u9fff]'
    if len(re.findall(page_prefix_pattern, title)) >= 2:
        # Split using lookahead for leading-zero page prefixes
        parts = re.split(r'(?=(?:^|\s)0\d{2}[\u4e00-\u9fff])', title)
        # Filter empty strings and pure whitespace
        parts = [p.strip() for p in parts if p.strip()]
        # Clean each part
        cleaned = []
        for part in parts:
            part = _clean_math_artifacts(part.strip())
            if part:
                cleaned.append(part)
    elif len(re.findall(r'\d{2,3}[\u4e00-\u9fff]', title)) >= 2:
        # Fallback: split on whitespace between page-prefixed segments
        # Match patterns like "010京沪... 012铁路..." by finding boundaries.
        # NOTE: use a whitespace-consuming split + lookahead only. A variable-width
        # lookbehind (the previous `(?<=\d[\u4e00-\u9fff][\u4e00-\u9fff\s]*)`) is
        # rejected by `re` ("look-behind requires fixed-width pattern").
        parts = re.split(r'\s+(?=\d{2,3}[\u4e00-\u9fff])', title)
        parts = [p.strip() for p in parts if p.strip()]
        cleaned = []
        for part in parts:
            part = _clean_math_artifacts(part.strip())
            if part:
                cleaned.append(part)
    
    return cleaned if cleaned else [title]


# ═══════════════════════════════════════════════════════════════
#  Layout Orientation Detection
# ═══════════════════════════════════════════════════════════════


def detect_layout_orientation(elements: list[dict]) -> dict:
    """检测文档整体排版方向。
    
    分析所有块的 bbox 宽高比，判断文档是横排为主还是竖排为主。
    
    Args:
        elements: 带 'bbox' 字段的块列表 [x1, y1, x2, y2]。
        
    Returns:
        Dict with:
        - 'orientation': 'horizontal' 或 'vertical'
        - 'vertical_ratio': 竖排块比例 (0.0-1.0)
        - 'total_blocks': 总块数
        - 'vertical_blocks': 竖排块数
        - 'horizontal_blocks': 横排块数
    """
    # 阈值：<30% 竖排 = 横排文档
    VERTICAL_THRESHOLD = 0.30
    
    h_count = 0
    v_count = 0
    total = 0
    
    for el in elements:
        bbox = el.get('bbox', [])
        if len(bbox) < 4:
            continue
        w = abs(bbox[2] - bbox[0])
        h = abs(bbox[3] - bbox[1])
        # 跳过极小块（噪声、页码等）
        if w < 0.01 and h < 0.01:
            continue
        if w < 5 and h < 5:
            continue
        total += 1
        if w > h:
            h_count += 1
        else:
            v_count += 1
    
    if total == 0:
        return {
            'orientation': 'horizontal',
            'vertical_ratio': 0.0,
            'total_blocks': 0,
            'vertical_blocks': 0,
            'horizontal_blocks': 0,
        }
    
    v_ratio = v_count / total
    orientation = 'horizontal' if v_ratio < VERTICAL_THRESHOLD else 'vertical'
    
    return {
        'orientation': orientation,
        'vertical_ratio': v_ratio,
        'total_blocks': total,
        'vertical_blocks': v_count,
        'horizontal_blocks': h_count,
    }


# ═══════════════════════════════════════════════════════════════
#  New Magazine TOC Rules (Feature-based Detection)
# ═══════════════════════════════════════════════════════════════


def _is_page_prefix_entry(title: str) -> bool:
    """R1: Check if entry starts with a 3-digit page number prefix.

    Magazine-style TOC entries often have the target page number embedded
    at the beginning: "010 京沪高铁，让旅客出行更美好".
    The leading zero is a strong signal (normal page numbers don't start
    with zero in Chinese publishing).
    """
    return bool(_MAGAZINE_PAGE_PREFIX_PATTERN.match(title))


def _is_location_subheader(title: str, entry: dict, entries: list, index: int) -> bool:
    """R2: Detect location-based sub-headers (city/place names).

    In magazine TOC sections like "专题/Feature", city names act as
    category headers grouping related articles. These are typically:
    - 2-4 Chinese characters (e.g., "北京", "黄山", "曲阜", "蚌埠")
    - No page number (page=0)
    - Followed by 1+ article entries with page numbers

    Numbered section prefixes ("第一卷", "第三编" …) are never locations:
    they carry explicit numbering, so their level must come from the
    numbering model, not from the location heuristic.
    """
    title = title.strip()
    if not _LOCATION_CANDIDATE_PATTERN.match(title):
        return False
    if _NUMBERED_SECTION_HEADER_RE.match(title):
        return False
    if entry.get("page", 0) != 0:
        return False
    if index >= len(entries) - 1:
        return False
    sub_count = 0
    for j in range(index + 1, len(entries)):
        next_e = entries[j]
        if next_e.get("page", 0) == 0:
            break
        if next_e.get("page", 0) > 0:
            sub_count += 1
    return sub_count >= 1


def _group_multi_line_articles(entries: list[dict]) -> list[dict]:
    """R3: Group multi-line article entries with their sub-topics.

    In magazine TOC, some articles span multiple lines:
        056 水脉流转：古镇的千年故事
        胜芳：运河边的商贸老时光
        大汶口：...
        三河：...

    The first line has a page number + main title.
    Subsequent lines are sub-topics (no page number, often with colon).
    This function marks sub-topics as children of the parent article.
    """
    if not entries:
        return entries

    i = 0
    while i < len(entries):
        entry = entries[i]
        if entry.get("page", 0) > 0:
            parent_level = entry.get("level", 3)
            parent_title = entry.get("title", "")
            sub_topics: list[dict] = []
            j = i + 1
            while j < len(entries):
                next_e = entries[j]
                # Stop if we hit another entry with a page number (new article)
                if next_e.get("page", 0) > 0:
                    break
                # Stop if we hit a section header or location subheader
                if next_e.get("page", 0) == 0:
                    if _is_magazine_section_header(
                        next_e.get("title", ""), next_e, entries, j
                    ):
                        break
                    if _is_location_subheader(
                        next_e.get("title", ""), next_e, entries, j
                    ):
                        break
                next_title = next_e.get("title", "")
                is_subtopic = bool(_MAGAZINE_SUBTOPIC_PATTERN.match(next_title))
                if not is_subtopic and len(next_title) < 20:
                    is_subtopic = True
                if is_subtopic:
                    next_e["level"] = parent_level + 1
                    next_e["level_source"] = "multi_line_child"
                    next_e["parent_page"] = entry["page"]
                    next_e["parent_title"] = parent_title
                    next_e["page"] = entry["page"]
                    next_e["page_reliable"] = False
                    sub_topics.append(next_e)
                    j += 1
                else:
                    break
            if sub_topics:
                entry["sub_topics"] = sub_topics
        i += 1
    return entries


def _detect_grid_layout(entries: list[dict]) -> list[dict]:
    """R4: Detect grid layout in magazine TOC sections.

    In "专题/Feature" sections, entries are often arranged in a 2-column
    grid layout. Entries at similar Y-coordinates but different X-coordinates
    are parallel entries (same level).
    """
    if len(entries) < 2:
        return entries

    ROW_THRESHOLD = 0.03  # 3% of page height
    rows: list[list[dict]] = []
    current_row: list[dict] = []

    for entry in entries:
        y0 = entry.get("_y0", 0)
        if not current_row:
            current_row.append(entry)
        else:
            last_y0 = current_row[-1].get("_y0", 0)
            if abs(y0 - last_y0) <= ROW_THRESHOLD:
                current_row.append(entry)
            else:
                if len(current_row) >= 2:
                    rows.append(current_row)
                current_row = [entry]

    if len(current_row) >= 2:
        rows.append(current_row)

    for row in rows:
        if len(row) < 2:
            continue
        x0_values = [e.get("_x0", 0) for e in row]
        if len(set(x0_values)) < 2:
            continue
        levels = [e.get("level", 0) for e in row]
        most_common_level = max(set(levels), key=levels.count)
        for entry in row:
            if entry.get("page", 0) > 0:
                entry["level"] = most_common_level
                entry["level_source"] = "grid_layout"

    return entries


def _parse_colon_subtopics(entries: list[dict]) -> list[dict]:
    """R5: Parse colon-separated sub-topics into structured fields.

    Magazine TOC sub-topics often follow the pattern:
        "胜芳：运河边的商贸老时光"
        "大汶口：...的文明探脉"

    Extracts the sub-topic name (before colon) as "subtitle"
    and the description (after colon) as "description".
    """
    for entry in entries:
        title = entry.get("title", "")
        m = _MAGAZINE_SUBTOPIC_PATTERN.match(title)
        if m:
            entry["subtitle"] = m.group(1).strip()
            entry["description"] = m.group(2).strip()
            entry["is_subtopic"] = True
    return entries


def _detect_section_boundaries(entries: list[dict]) -> list[int]:
    """R6: Detect section boundaries using large vertical gaps.

    In magazine TOC, sections are separated by large vertical whitespace.
    A gap > _SECTION_GAP_THRESHOLD (8% of page height) between consecutive
    entries indicates a section boundary.

    Returns a list of indices where new sections begin.
    """
    if len(entries) < 2:
        return []

    boundaries: list[int] = []
    for i in range(1, len(entries)):
        prev_y1 = entries[i - 1].get("_y1", 0)
        curr_y0 = entries[i].get("_y0", 0)
        if prev_y1 > 0 and curr_y0 > 0:
            gap = curr_y0 - prev_y1
            if gap >= _SECTION_GAP_THRESHOLD:
                boundaries.append(i)

    return boundaries


def _apply_magazine_rules(entries: list[dict]) -> list[dict]:
    """Apply all magazine TOC rules in order.

    Order matters:
    1. R5: Parse colon sub-topics first (extracts structure from raw titles)
    2. R3: Group multi-line articles (needs R5 to identify sub-topics)
    3. R1: Identify page-prefix entries (extracts page numbers)
    4. R2: Identify location sub-headers (needs R1 to distinguish from articles)
    5. R4: Detect grid layout (needs R2 to identify category boundaries)
    6. R6: Detect section boundaries (final pass for section structure)

    Mutates entries in-place and returns the same list.
    """
    if not entries:
        return entries

    # R5: Parse colon-separated sub-topics
    _parse_colon_subtopics(entries)

    # R3: Group multi-line articles with sub-topics
    _group_multi_line_articles(entries)

    # R1: Mark page-prefix entries and extract embedded page numbers
    for entry in entries:
        title = entry.get("title", "")
        if _is_page_prefix_entry(title):
            entry["is_page_prefix"] = True
            if entry.get("page", 0) == 0:
                m = _MAGAZINE_PAGE_PREFIX_PATTERN.match(title)
                if m:
                    prefix = m.group(0).strip()
                    try:
                        entry["page"] = int(prefix)
                        entry["page_reliable"] = True
                    except ValueError:
                        pass

    # R2: Identify location sub-headers
    for i, entry in enumerate(entries):
        if _is_location_subheader(entry.get("title", ""), entry, entries, i):
            entry["level"] = 3
            entry["level_source"] = "location_subheader"
            entry["is_location"] = True

    # R4: Detect grid layout
    _detect_grid_layout(entries)

    # R6: Detect section boundaries
    boundaries = _detect_section_boundaries(entries)
    if boundaries:
        for idx in boundaries:
            if idx < len(entries):
                entries[idx]["is_section_boundary"] = True

    return entries


# ═══════════════════════════════════════════════════════════════
#  Regression Validation — Post-TOC Quality Check
# ═══════════════════════════════════════════════════════════════

def _run_is_flat_numbered(entries: list[dict], start: int, end: int) -> bool:
    """Check whether entries[start:end] is a flat list of top-level chapters.

    A flat book/standard TOC lists its top-level chapters as a sequence of
    single-integer numbers ("1 总则", "2 术语", ... "26 低压电器").  When such
    a sequence dominates an L1 run, the run is the document's genuine
    top-level structure — not a mislabelled magazine section — and must not
    be demoted by the L1/L2/L4/L5 regression rules.

    Returns True when at least 3 entries in the run carry a single-integer
    numbering (signature ``n:1``) and they form the majority of the run.
    """
    run_len = end - start
    if run_len < 3:
        return False
    numbered = sum(
        1 for k in range(start, end)
        if entries[k].get("numbering_type") == "n:1"
    )
    return numbered >= 3 and numbered * 2 >= run_len


def _validate_toc_levels(entries: list[dict]) -> None:
    """回归检验：基于标题长度和分级分布特征，修正可能的错误定级。

    在初步定级完成后，通过统计特征检测异常条目并修正。

    层级语义（杂志 TOC）：
      - level=1: 栏目标题（父级，无缩进）— 通常短、双语
      - level=2: 文章标题（子级，有缩进）— 可长可短

    规则：
    - L1: level=1 标题过长（>=15字）且非双语 → 实际上是文章，升级为 level=2
    - L2: level=1 标题长度 > 同level中位数的1.5倍且非双语 → 升级为 level=2
    - L3: level=2 双语短标题（≤15字）且有≥2个子条目 → 实际上是栏目，降级为 level=1
    - L4: 连续3+个 level=1（异常密集）→ 降级中间项为 level=2
    - L5: level=1 孤立（后面无子条目）且非双语 → 实际上是文章，升级为 level=2

    执行顺序：L4 → L1/L2/L5 → L3（避免规则间冲突）
    修正后的条目标记 level_source="regression" 便于追踪。
    """
    if not entries:
        return

    # 辅助函数：计算中位数
    def _median(lst):
        s = sorted(lst)
        return s[len(s) // 2] if s else 0

    # 辅助函数：判断是否为双语标题（中文+英文）
    def _is_bilingual(title: str) -> bool:
        has_cn = bool(re.search(r'[\u4e00-\u9fff]', title))
        has_en = bool(re.search(r'[A-Za-z]{2,}', title))
        return has_cn and has_en

    # 辅助函数：统计当前条目后面的子条目数量
    # 遇到 page=0 或另一个 level=1 条目时停止（新 section boundary）
    def _count_sub_entries(idx: int) -> int:
        count = 0
        for j in range(idx + 1, len(entries)):
            if entries[j].get("page", 0) == 0:
                break
            # 遇到另一个 level=1 条目，说明进入了新的 section
            if entries[j].get("level", 1) == 1:
                break
            if entries[j].get("page", 0) > 0:
                count += 1
        return count

    # 预计算各 level 的标题长度列表
    level_lengths: dict[int, list[int]] = {}
    for e in entries:
        lvl = e.get("level", 1)
        if lvl not in level_lengths:
            level_lengths[lvl] = []
        level_lengths[lvl].append(len(e.get("title", "")))

    # ── 第一轮：检测 L4（连续3+个 level=1，异常密集的栏目）──
    # 先处理连续密集问题，避免 L5 误杀
    # 记录 L4 保留的条目索引，L5 不应再处理它们
    l4_preserved: set[int] = set()
    # Entries in genuine flat top-level chapter lists — protected from ALL
    # demotion rules (L1/L2/L4/L5) below.
    flat_top_indices: set[int] = set()
    i = 0
    while i < len(entries):
        if entries[i].get("level", 1) == 1:
            j = i
            while j < len(entries) and entries[j].get("level", 1) == 1:
                j += 1
            run_length = j - i
            if run_length >= 3:
                # Flat book/standard TOC guard: a run dominated by
                # single-integer numbered chapters ("1 总则", "2 术语", ...)
                # is the document's real top-level structure, not a dense
                # magazine section — keep every entry at L1.
                if _run_is_flat_numbered(entries, i, j):
                    flat_top_indices.update(range(i, j))
                    i = j
                    continue
                l4_preserved.add(i)  # 保留第一个
                l4_preserved.add(j - 1)  # 保留最后一个
                for k in range(i + 1, j - 1):
                    # Canonical front/back matter (附录/Appendix/前言/...) is
                    # top-level by typicality — never demote it to L2.
                    if _is_top_level_section(entries[k].get("title", "")):
                        continue
                    entries[k]["level"] = 2
                    entries[k]["level_source"] = "regression"
            i = j
        else:
            i += 1

    # 重新计算 level 分布（L4 可能已修改）
    level_lengths = {}
    for e in entries:
        lvl = e.get("level", 1)
        if lvl not in level_lengths:
            level_lengths[lvl] = []
        level_lengths[lvl].append(len(e.get("title", "")))

    # ── 第二轮：逐条检测 L1/L2/L5 ──
    for i, entry in enumerate(entries):
        # Genuine top-level chapters (flat TOC) — level is final.
        if i in flat_top_indices:
            continue
        title = entry.get("title", "")
        level = entry.get("level", 1)
        title_len = len(title)
        corrected = False
        # Canonical front/back matter (附录/Appendix/前言/参考文献/...) is
        # top-level by typicality regardless of title length or isolation —
        # a long English "Appendix F ..." is still L1, so skip all demotion.
        if _is_top_level_section(title):
            continue

        # L1: level=1 标题过长（>=15字）且非双语 → 实际上是文章，升级为 level=2
        if level == 1 and title_len >= 15 and not _is_bilingual(title):
            entry["level"] = 2
            entry["level_source"] = "regression"
            corrected = True

        # L2: level=1 标题长度远超同 level 中位数（>1.5倍）→ 升级为 level=2
        # 使用 1.5 倍而非 2 倍，以捕获相对较长的非双语标题
        if not corrected and level == 1 and len(level_lengths.get(1, [])) >= 2:
            med = _median(level_lengths[1])
            if med > 0 and title_len > med * 1.5 and not _is_bilingual(title):
                entry["level"] = 2
                entry["level_source"] = "regression"
                corrected = True

        # L5: level=1 孤立（后面无子条目）→ 实际上是文章，升级为 level=2
        # 但双语标题是强信号，不应仅因孤立而升级
        # L4 保留的条目不再被 L5 处理（避免误杀连续密集区的首尾）
        if not corrected and level == 1 and not _is_bilingual(title) and i not in l4_preserved:
            sub_count = _count_sub_entries(i)
            if sub_count == 0:
                entry["level"] = 2
                entry["level_source"] = "regression"
                corrected = True

    # ── 第三轮：检测 L3（level=2 应降级为 level=1）──
    for i, entry in enumerate(entries):
        title = entry.get("title", "")
        level = entry.get("level", 1)
        title_len = len(title)

        # L3: level=2 双语短标题（≤15字）且有≥2个子条目 → 实际上是栏目，降级为 level=1
        if level == 2 and _is_bilingual(title) and title_len <= 15:
            sub_count = _count_sub_entries(i)
            if sub_count >= 2:
                entry["level"] = 1
                entry["level_source"] = "regression"
