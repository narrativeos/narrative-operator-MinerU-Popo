"""Page type detection via content/layout heuristics.

This module detects page types using text content and block bbox patterns
from MinerU OCR output. It does NOT use VLM - the Popo model is fine-tuned
for 4 specific document-parsing tasks and cannot perform general classification.

Detection is based on well-established patterns in Chinese technical books:
- TOC pages: distinctive right-aligned page numbers with dot leaders
- Copyright pages: ISBN/CIP standard format
- Cover pages: centered large titles, no header/footer
- etc.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# Page type constants

PAGE_TYPE_COVER = "cover"
PAGE_TYPE_COPYRIGHT = "copyright"
PAGE_TYPE_PREFACE = "preface"
PAGE_TYPE_TOC = "toc"
PAGE_TYPE_BODY = "body"
PAGE_TYPE_APPENDIX = "appendix"
PAGE_TYPE_REFERENCE = "reference"
PAGE_TYPE_ANNOUNCEMENT = "announcement"

ALL_PAGE_TYPES = [
    PAGE_TYPE_COVER,
    PAGE_TYPE_COPYRIGHT,
    PAGE_TYPE_PREFACE,
    PAGE_TYPE_TOC,
    PAGE_TYPE_BODY,
    PAGE_TYPE_APPENDIX,
    PAGE_TYPE_REFERENCE,
    PAGE_TYPE_ANNOUNCEMENT,
]


@dataclass
class TocRange:
    """A detected TOC page range."""
    start_page: int      # inclusive, 1-based
    end_page: int        # inclusive, 1-based
    toc_type: str = "toc"  # "brief" or "full"


# TOC detection patterns

# Chinese: "第1章 液压理论 …… 25" or "1.1 流体力学 …… 30"
# Also: "I. Overview …… 1", "A. Background …… 2", "a) Detail …… 3"
# Leader chars: ellipsis (……) / middle dot (·) allow 1+; ASCII '.' only allow 2+
# to avoid matching decimal points inside titles (e.g. "4.0" is NOT a leader).
# Page number may be bare ("…… 25") or parenthesized ("…… (25)") — the latter is
# standard in GB/JB national-standard TOCs (e.g. "1 总 则 …… (1)").
#
# 附录/Appendix prefixes MUST be listed before the bare-digit alternative:
# an appendix title that starts with a digit (e.g. "附录 D（资料性） 35 kV 及以下
# 电压等级交联聚乙烯电缆附件中金属层的接地方法 …… 46" or
# "附录 E（资料性） GB 2536《电工流体…》的标准要求 …… 47") would
# otherwise match from the embedded digit and silently drop the "附录 X" prefix
# from the extracted title (Q/GDW 11447—2024, Appendix D/E).
# Chinese ordinal prefixes ("一、" / "一．" / "（一）") are listed before the
# bare-digit alternative: they are the third level of 章/节/一、 book TOCs (and
# the top level of 报告-style TOCs); the same tokens are already understood by
# _GENERIC_NUMBERING_RE / _numbering_family ("cnnum" / "paren").
TOC_LINE_PATTERN = re.compile(
    r"(?:第[一二三四五六七八九十百千\d]+[篇章节部]|Appendix\s+[A-Z0-9]+|附\s*录\s*[A-Z0-9]|[一二三四五六七八九十]+[、．]|[（(][一二三四五六七八九十]+[）)]|[\d]+(?:\.[\d]+)*|[IVXivx]+\.[ ]|[A-Z]\.(?!\d)|[a-z]\)(?:\s|$))\s*.*?(?:[……·]{1,}|\.{2,})\s*\(?\s*[\dIVXivx]+\s*\)?"
)

# English fallback: "Chapter 1 Introduction ..... 25" or "1.1 Overview ... 30"
TOC_LINE_PATTERN_EN = re.compile(
    r"(?:Chapter|Part|Section|Appendix)\s+\d+.*?\.{2,}\s*\d+",
    re.IGNORECASE,
)

# Appendix heading prefix ("附录 D", "附 录 A", "Appendix B").  Used to rejoin
# appendix TOC lines that OCR split across lines when the title part starts
# with a digit (e.g. "附录 D（资料性）" + "35 kV 及以下… …… 46"): the digit-
# leading second line would otherwise be treated as a brand-new numbered entry.
_APPENDIX_PREFIX_RE = re.compile(r"^(?:附\s*录|Appendix)\s*[A-Z0-9]", re.IGNORECASE)

# Body heading detection (fallback when TOC not found)
_BODY_HEADING_PATTERN = re.compile(
    r"第[一二三四五六七八九十百千\d]+[章]|Chapter\s+\d+|^\d+\.\d+\s"
)

# Matches standalone right-aligned page numbers (Arabic or Roman)
RIGHT_ALIGNED_NUMBER_PATTERN = re.compile(r"^[\dIVXivx]+$")

# TOC header patterns (page headers on TOC pages).
# GB/T 1.1 standard documents use "目 次" (not "目录") as the TOC title,
# so both variants plus the English "Contents" are recognised.
TOC_HEADER_PATTERN = re.compile(r"目\s*[录次]|Contents", re.IGNORECASE)

# ── Canonical TOP-LEVEL (level 1) unnumbered sections ─────────────
# Front/back matter that is top-level by TYPICALITY regardless of the
# document's numbering scheme (GB/T 1.1: 前言, 附录, 参考文献, 编制说明, ...).
# This is the SINGLE source of truth shared by both the TOC-extraction path
# (page_type_detect) and the body-promotion path (get_json_tree), so the two
# agree on the level of these sections instead of each hard-coding its own
# (previously one said level 1, the other level 2, with different lists).
TOP_LEVEL_UNNUMBERED_RE = re.compile(
    r"^(附\s*录|前\s*言|序\s*言|引\s*言|编\s*制\s*说\s*明|参\s*考\s*文\s*献|"
    r"索\s*引|后\s*记|跋|致\s*谢|"
    r"Abstract|Foreword|Preface|Introduction|Index|Appendix|"
    r"References|Acknowledgments)",
    re.IGNORECASE,
)


def _is_top_level_section(title: str) -> bool:
    """Whether a title is a canonical top-level (level 1) front/back section."""
    return bool(TOP_LEVEL_UNNUMBERED_RE.match((title or "").strip()))


def _group_blocks_by_page(blocks: list[dict]) -> dict[int, list[dict]]:
    """Group normalized blocks by page number (1-based)."""
    pages: dict[int, list[dict]] = {}
    for block in blocks:
        page = block.get("page", 0)
        if page not in pages:
            pages[page] = []
        pages[page].append(block)
    return pages


def _count_toc_lines(text: str) -> int:
    """Count TOC-like lines in block content (handles multi-line blocks)."""
    return len(TOC_LINE_PATTERN.findall(text)) + len(TOC_LINE_PATTERN_EN.findall(text))


def _is_right_aligned_number(block: dict) -> bool:
    """Check if a block is a right-aligned page number."""
    content = str(block.get("content", "")).strip()
    if not content or len(content) > 4:
        return False
    if not RIGHT_ALIGNED_NUMBER_PATTERN.match(content):
        return False
    bbox = block.get("bbox", [0, 0, 0, 0])
    # Right-aligned: x2 > 0.8 (normalized to [0,1])
    return bbox[2] > 0.8 if len(bbox) >= 4 else False


def _has_toc_header(blocks: list[dict]) -> bool:
    """Check if page has a TOC header block (目录/目次/Contents)."""
    for block in blocks:
        btype = str(block.get("type", ""))
        content = str(block.get("content", ""))
        if btype in ("header", "page_header") and TOC_HEADER_PATTERN.search(content):
            return True
        # Also check text blocks that might be headers
        if TOC_HEADER_PATTERN.search(content):
            bbox = block.get("bbox", [0, 0, 0, 0])
            # Header is typically at the top of the page
            if bbox[1] < 0.1 and len(bbox) >= 4:
                return True
        # TOC title block: a SHORT block that is exactly a TOC title
        # ("目 次" / "目录" / "Contents") in the top part of the page.
        # GB-standard TOC titles sit lower than running headers (y0 up to
        # ~0.2), so the 0.1 cutoff above misses them.  The length guard
        # avoids matching body lines that merely contain the word
        # (e.g. "本文件目录如下").
        stripped = content.strip()
        if 0 < len(stripped) <= 8 and TOC_HEADER_PATTERN.fullmatch(stripped):
            bbox = block.get("bbox", [0, 0, 0, 0])
            if len(bbox) >= 4 and bbox[1] < 0.3:
                return True
    return False


def _toc_line_count(page_blocks: list[dict]) -> int:
    """Total TOC-like lines across a page's blocks."""
    return sum(_count_toc_lines(str(b.get("content", ""))) for b in page_blocks)


def _is_strong_toc_page(page_blocks: list[dict]) -> bool:
    """Strong TOC signal: explicit TOC title + dense TOC-like lines.

    Such a page is accepted as TOC even when it stands alone (single-page
    GB-standard "目 次" pages) and bypasses the consecutivity/density
    filters that guard against body-page false positives.
    """
    return (
        bool(page_blocks)
        and _has_toc_header(page_blocks)
        and _toc_line_count(page_blocks) >= 8
    )


def detect_toc_pages(
    blocks: list[dict],
    min_toc_lines: int = 3,
    min_consecutive: int = 2,
) -> list[TocRange]:
    """Detect TOC (table of contents) page ranges from document blocks.

    Uses multiple signals:
    1. TOC header blocks (containing "目 录" / "目 次" / "Contents")
    2. High density of TOC-like lines (chapter numbers + dot leaders + page numbers)
    3. Right-aligned page number blocks
    4. Page continuity (TOC pages are consecutive)

    Args:
        blocks: List of normalized blocks with page, type, content, bbox fields.
        min_toc_lines: Minimum TOC-like lines per page to flag as candidate.
        min_consecutive: Minimum consecutive candidate pages to form a range.

    Returns:
        List of TocRange objects, empty if no TOC detected.
        Handles 0, 1, or 2+ TOC sections.
    """
    pages = _group_blocks_by_page(blocks)
    if not pages:
        return []

    candidate_pages: set[int] = set()

    for page_num, page_blocks in pages.items():
        score = 0

        # Signal 1: TOC header
        if _has_toc_header(page_blocks):
            score += 3

        # Signal 2: TOC-like text lines (count per-line in multi-line blocks)
        toc_lines = 0
        right_aligned_nums = 0
        for block in page_blocks:
            content = str(block.get("content", ""))
            toc_lines += _count_toc_lines(content)
            if _is_right_aligned_number(block):
                right_aligned_nums += 1

        if toc_lines >= min_toc_lines:
            score += 2
        if right_aligned_nums >= 2:
            score += 1

        if score >= 2:
            candidate_pages.add(page_num)

    # Strong-signal pages (explicit TOC title + dense TOC lines) are
    # candidates even when they would otherwise fail the score threshold.
    strong_pages = {pn for pn, pb in pages.items() if _is_strong_toc_page(pb)}
    candidate_pages |= strong_pages

    # Merge consecutive candidate pages into ranges
    if not candidate_pages:
        return []

    def _range_ok(start: int, end: int) -> bool:
        # A range is valid when it spans enough consecutive pages, OR when
        # it contains a strong-signal page (single-page "目 次" TOCs).
        if end - start + 1 >= min_consecutive:
            return True
        return any(p in strong_pages for p in range(start, end + 1))

    sorted_pages = sorted(candidate_pages)
    ranges: list[TocRange] = []
    range_start = sorted_pages[0]
    prev = sorted_pages[0]

    for page in sorted_pages[1:]:
        if page - prev > 1:
            # Gap > 1: end current range, start new one
            if _range_ok(range_start, prev):
                ranges.append(TocRange(start_page=range_start, end_page=prev))
            range_start = page
        prev = page

    # Don't forget the last range
    if _range_ok(range_start, prev):
        ranges.append(TocRange(start_page=range_start, end_page=prev))

    # Classify each range as brief or full TOC
    for r in ranges:
        r.toc_type = _classify_toc_range(r, pages)

    # Filter: keep only the most significant TOC ranges
    # Remove brief ranges that appear inside body content (false positives)
    ranges = _filter_toc_ranges(ranges, pages)

    # Post-filter: keep only the dominant TOC range(s).
    # A valid TOC range should have at least 20% of the top range's line count.
    ranges = _keep_dominant_ranges(ranges, pages)

    return ranges


def _keep_dominant_ranges(
    ranges: list[TocRange],
    pages: dict[int, list[dict]],
) -> list[TocRange]:
    """Keep only TOC ranges that are significant compared to the top range.

    Prevents false positives from formula-heavy or list-heavy body pages
    being misclassified as brief TOC ranges after threshold relaxation.
    """
    if len(ranges) <= 1:
        return ranges

    # Compute total TOC lines per range
    range_scores = []
    for r in ranges:
        total = 0
        for p in range(r.start_page, r.end_page + 1):
            if p in pages:
                for block in pages[p]:
                    total += _count_toc_lines(str(block.get("content", "")))
        range_scores.append((r, total))

    if not range_scores:
        return []

    # Sort by line count descending
    range_scores.sort(key=lambda x: x[1], reverse=True)
    top_score = range_scores[0][1]

    # Keep ranges with >= 20% of the top range's line count.
    # Strong-signal ranges (explicit TOC title + dense lines) are always kept.
    def _strong(r: TocRange) -> bool:
        return any(
            _is_strong_toc_page(pages.get(p, []))
            for p in range(r.start_page, r.end_page + 1)
        )

    threshold = max(top_score * 0.2, 10)
    score_of = dict(range_scores)
    return [r for r in ranges if _strong(r) or score_of[r] >= threshold]


def _filter_toc_ranges(
    ranges: list[TocRange],
    pages: dict[int, list[dict]],
) -> list[TocRange]:
    """Filter out likely false positive TOC ranges.

    Heuristics:
    - A valid full TOC has >= 3 pages and high TOC line density (>= 8 lines/page)
    - A valid brief TOC appears before the main body (before page 30 or before a full TOC)
    - Remove ranges where pages also contain copyright content (ISBN/CIP)
    - Remove ranges with very low density (< 3 lines/page)
    """
    if not ranges:
        return []

    # Find the first full TOC as an anchor point
    first_full_toc = None
    for r in ranges:
        if r.toc_type == "full":
            first_full_toc = r
            break

    # Body starts after the first full TOC (or page 30 if none)
    body_boundary = first_full_toc.end_page if first_full_toc else 30

    filtered = []
    for r in ranges:
        # Strong-signal ranges (explicit TOC title + dense lines) are kept
        # unconditionally — the density heuristics below target body pages
        # that merely LOOK like TOCs, not pages with an explicit TOC title.
        if any(
            _is_strong_toc_page(pages.get(p, []))
            for p in range(r.start_page, r.end_page + 1)
        ):
            filtered.append(r)
            continue

        # Calculate TOC line density
        total_lines = 0
        page_count = 0
        has_copyright = False
        for p in range(r.start_page, r.end_page + 1):
            if p in pages:
                page_count += 1
                for block in pages[p]:
                    content = str(block.get("content", ""))
                    total_lines += _count_toc_lines(content)
                    # Check for copyright content
                    if any(kw in content for kw in ("ISBN", "CIP", "图书在版编目", "Copyright")):
                        has_copyright = True

        if page_count == 0:
            continue

        density = total_lines / page_count

        # Full TOC: the dominant range — at least 2 pages and 5 lines/page.
        if r.toc_type == "full":
            if page_count >= 2 and density >= 5 and not has_copyright:
                filtered.append(r)
            continue

        # Brief TOC: before body boundary, at least 2 lines/page, not copyright
        if r.toc_type == "brief":
            if r.start_page < body_boundary and density >= 2 and not has_copyright:
                filtered.append(r)
            continue

    return filtered


def _classify_toc_range(toc_range: TocRange, pages: dict[int, list[dict]]) -> str:
    """Classify a TOC range as 'brief' or 'full'.

    Brief TOCs typically:
    - Have fewer pages (1-2)
    - Have lower TOC line density
    - Have no or few right-aligned page numbers
    - Are at the very beginning of the document

    Full TOCs typically:
    - Have 3+ pages
    - Have high TOC line density
    - Have many right-aligned page numbers
    """
    total_toc_lines = 0
    total_pages = 0
    for page_num in range(toc_range.start_page, toc_range.end_page + 1):
        if page_num in pages:
            total_pages += 1
            for block in pages[page_num]:
                total_toc_lines += _count_toc_lines(str(block.get("content", "")))

    avg_lines = total_toc_lines / max(total_pages, 1)

    # Brief TOC: <= 2 pages and <= 5 TOC lines per page on average
    if total_pages <= 2 and avg_lines <= 5:
        return "brief"
    return "full"


# Minimum average TOC-line density for a MinerU-labelled toc range to be
# trusted when it carries no explicit TOC header.  Below this, the range is
# treated as a body false positive (e.g. table-heavy pages MinerU mislabelled
# as toc).  Legit TOC pages are dense (many dot-leader entries); body
# false positives are sparse (0-2 incidental dotted lines).
_MIN_TRUSTED_TOC_DENSITY = 3.0


def _consecutive_page_ranges(page_set: set[int]) -> list[tuple[int, int]]:
    """Group a set of page numbers into consecutive (start, end) ranges."""
    if not page_set:
        return []
    pages = sorted(page_set)
    ranges: list[tuple[int, int]] = []
    start = prev = pages[0]
    for p in pages[1:]:
        if p == prev + 1:
            prev = p
        else:
            ranges.append((start, prev))
            start = prev = p
    ranges.append((start, prev))
    return ranges


def cross_validate_toc_pages(blocks: list[dict], page_types: dict[int, str]) -> bool:
    """Cross-validate MinerU toc annotations against the layout/content heuristic.

    MinerU's page_type classifier can mislabel TOC pages in two ways:
      * MISS the real TOC (e.g. a single-page GB-standard "目 次" page labelled
        half_title/cover), and
      * FALSE-POSITIVE on body pages (e.g. table-heavy pages labelled toc).

    The layout/content heuristic (_is_strong_toc_page / TOC-line density) is more
    robust for these cases, so we use it to refine MinerU's annotations:
      1. ADD strong heuristic TOC pages (explicit 目录/目次/Contents header + dense
         TOC lines) that MinerU did not label as toc.
      2. DEMOTE MinerU-labelled toc ranges that carry no explicit TOC header and
         have low TOC-line density (likely body false positives) — but never to
         the point of leaving zero toc pages.

    When MinerU labelled no toc page at all, this falls back to full heuristic
    detection (the previous "heuristic toc fallback" behaviour).

    Args:
        blocks: Normalized blocks with page, type, content, bbox fields.
        page_types: Mutable dict page -> Popo page type; refined in place.

    Returns:
        True when page_types was modified.
    """
    pages = _group_blocks_by_page(blocks)
    if not pages:
        return False

    mineru_toc = {pg for pg, t in page_types.items() if t == PAGE_TYPE_TOC}

    # Case A: MinerU labelled no toc page -> full heuristic fallback.
    if not mineru_toc:
        ranges = detect_toc_pages(blocks)
        if not ranges:
            return False
        for r in ranges:
            for p in range(r.start_page, r.end_page + 1):
                page_types[p] = PAGE_TYPE_TOC
        return True

    # Case B: MinerU labelled some toc pages -> cross-validate.
    changed = False
    strong_pages = {pg for pg, pb in pages.items() if _is_strong_toc_page(pb)}
    toc_lines = {pg: _toc_line_count(pb) for pg, pb in pages.items()}

    # B1. ADD strong heuristic TOC pages MinerU missed.
    for pg in sorted(strong_pages - mineru_toc):
        page_types[pg] = PAGE_TYPE_TOC
        changed = True

    # B2. DEMOTE false-positive MinerU toc ranges (no header + low density).
    toc_pages = {pg for pg, t in page_types.items() if t == PAGE_TYPE_TOC}
    demote: set[int] = set()
    for start, end in _consecutive_page_ranges(toc_pages):
        if any(pg in strong_pages for pg in range(start, end + 1)):
            continue  # range has an explicit TOC header -> trust it
        total = sum(toc_lines.get(pg, 0) for pg in range(start, end + 1))
        density = total / (end - start + 1)
        if density >= _MIN_TRUSTED_TOC_DENSITY:
            continue  # dense TOC lines -> trust it
        demote.update(range(start, end + 1))

    # Safety: never demote to zero toc pages.
    if demote and (toc_pages - demote):
        for pg in demote:
            page_types[pg] = PAGE_TYPE_BODY
            changed = True

    return changed


# General page type detection

# Patterns for detecting special page types from text content
COPYRIGHT_PATTERNS = [
    re.compile(r"ISBN"),
    re.compile(r"CIP"),
    re.compile(r"图书在版编目"),
    re.compile(r"版权"),
    re.compile(r"版次"),
    re.compile(r"印次"),
    re.compile(r"开本"),
    # English fallback
    re.compile(r"Copyright\s+[©©]", re.IGNORECASE),
    re.compile(r"All\s+Rights?\s+Reserved", re.IGNORECASE),
    re.compile(r"Library\s+of\s+Congress", re.IGNORECASE),
    re.compile(r"Published\s+by", re.IGNORECASE),
    re.compile(r"Printed\s+in", re.IGNORECASE),
    re.compile(r"Edition", re.IGNORECASE),
]

PREFACE_TITLE_PATTERNS = [
    re.compile(r"^序$"),
    re.compile(r"^序言$"),
    re.compile(r"^前言$"),
    re.compile(r"^Foreword$", re.IGNORECASE),
    re.compile(r"^Preface$", re.IGNORECASE),
    re.compile(r"^作者简介$"),
    re.compile(r"^编者的话$"),
    re.compile(r"^主编简介$"),
]

APPENDIX_PATTERNS = [
    re.compile(r"附录"),
]

REFERENCE_PATTERNS = [
    re.compile(r"^\[?\d+\]?\s*\["),  # [1] [Author
    re.compile(r"参考文献"),
    re.compile(r"References", re.IGNORECASE),
]


def _page_has_pattern(page_blocks: list[dict], patterns: list[re.Pattern], min_matches: int = 1) -> bool:
    """Check if any block on the page matches any of the given patterns."""
    matches = 0
    for block in page_blocks:
        content = str(block.get("content", ""))
        for pat in patterns:
            if pat.search(content):
                matches += 1
                if matches >= min_matches:
                    return True
                break
    return False


def _page_has_title(page_blocks: list[dict], patterns: list[re.Pattern]) -> bool:
    """Check if page has a title block matching a pattern."""
    for block in page_blocks:
        btype = str(block.get("type", ""))
        if btype not in ("title",):
            continue
        content = str(block.get("content", "")).strip()
        for pat in patterns:
            if pat.search(content):
                return True
    return False


def _is_large_centered_title(page_blocks: list[dict]) -> bool:
    """Check if page has a large centered title (characteristic of cover pages)."""
    for block in page_blocks:
        btype = str(block.get("type", ""))
        content = str(block.get("content", "")).strip()
        bbox = block.get("bbox", [0, 0, 0, 0])
        if btype in ("title",) and len(bbox) >= 4:
            width = bbox[2] - bbox[0]
            center_x = (bbox[0] + bbox[2]) / 2
            # Centered: center_x near 0.5, wide block, meaningful content
            if 0.25 < center_x < 0.75 and width > 0.25 and len(content) > 2:
                return True
    return False


def detect_page_types(
    blocks: list[dict],
    toc_ranges: list[TocRange] | None = None,
) -> dict[int, str]:
    """Classify every page in the document.

    Args:
        blocks: List of normalized blocks.
        toc_ranges: Pre-detected TOC ranges (from detect_toc_pages).
                    If None, TOC detection is run internally.

    Returns:
        Dict mapping page number (int, 1-based) to page type string.
    """
    if toc_ranges is None:
        toc_ranges = detect_toc_pages(blocks)

    pages = _group_blocks_by_page(blocks)
    result: dict[int, str] = {}

    # Build TOC page set
    toc_pages: set[int] = set()
    for r in toc_ranges:
        for p in range(r.start_page, r.end_page + 1):
            toc_pages.add(p)

    # Find body start: first page AFTER the last TOC range.
    # Safety net: if TOC not detected, detect body start from first chapter heading.
    body_start = 1
    if toc_ranges:
        body_start = max(r.end_page for r in toc_ranges) + 1
    else:
        body_start = _detect_body_start_from_headings(pages)

    all_pages = sorted(pages.keys())

    for page_num in all_pages:
        page_blocks = pages[page_num]

        # 1. TOC pages
        if page_num in toc_pages:
            result[page_num] = PAGE_TYPE_TOC
            continue

        # 2. Copyright: before TOC, has ISBN/CIP patterns
        if page_num < body_start and _page_has_pattern(page_blocks, COPYRIGHT_PATTERNS):
            result[page_num] = PAGE_TYPE_COPYRIGHT
            continue

        # 3. Cover: front-matter pages with centered large titles
        if page_num < body_start and _is_large_centered_title(page_blocks):
            result[page_num] = PAGE_TYPE_COVER
            continue

        # 4. Before body: classify as front-matter (preface if patterns match, else cover)
        if page_num < body_start:
            if _page_has_title(page_blocks, PREFACE_TITLE_PATTERNS):
                result[page_num] = PAGE_TYPE_PREFACE
                continue
            if _is_large_centered_title(page_blocks):
                result[page_num] = PAGE_TYPE_COVER
                continue
            # Generic front-matter: default to preface (not catastrophic if wrong)
            result[page_num] = PAGE_TYPE_PREFACE
            continue

        # 5. Appendix: after body, has 附录 in title
        if _page_has_pattern(page_blocks, APPENDIX_PATTERNS):
            result[page_num] = PAGE_TYPE_APPENDIX
            continue

        # 6. Reference: after body, has citation patterns
        if _page_has_pattern(page_blocks, REFERENCE_PATTERNS, min_matches=3):
            result[page_num] = PAGE_TYPE_REFERENCE
            continue

        # 7. Default: body
        result[page_num] = PAGE_TYPE_BODY

    return result


def annotate_blocks_with_page_type(
    blocks: list[dict],
    page_types: dict[int, str],
) -> list[dict]:
    """Add page_type field to each block based on its page.

    Args:
        blocks: List of normalized blocks.
        page_types: Dict from detect_page_types().

    Returns:
        Same blocks list with page_type field added (mutated in place).
    """
    for block in blocks:
        page = block.get("page", 0)
        block["page_type"] = page_types.get(page, PAGE_TYPE_BODY)
    return blocks


# TOC entry extraction

# Pattern to extract page number from TOC entry text.
# Leader chars: ellipsis (……) / middle dot (·) allow 1+; ASCII '.' only allow 2+.
# Page number may be bare ("…… 25") or parenthesized ("…… (25)").
TOC_PAGE_NUM_PATTERN = re.compile(r"(?:[……·]{1,}|\.{2,})\s*\(?\s*([\dIVXivx]+)\s*\)?\s*$")

# Magazine-style: page number embedded in text (e.g. "025中华文脉" or "010京沪高铁" or "022 老舍笔下")
# Matches 2-3 digit number followed by optional space then Chinese text (no dot leader).
_MAGAZINE_PAGE_PATTERN = re.compile(r'(\d{2,3})\s*([\u4e00-\u9fff])')

# ── New magazine TOC rules (feature-based detection) ──────────────

# R1: 3-digit page number prefix at start of line (e.g. "010 京沪高铁...")
# Leading zero is a strong signal of magazine-style TOC article entry.
_MAGAZINE_PAGE_PREFIX_PATTERN = re.compile(r'^0\d{2}\s')

# R2: Location-based sub-header: 2-4 Chinese chars that are city/place names
# These act as category headers within sections like "专题/Feature"
# Common Chinese city names for pattern matching
_LOCATION_CANDIDATE_PATTERN = re.compile(r'^[\u4e00-\u9fff]{2,4}\s*$')

# R5: Colon-separated sub-topic: "胜芳：运河边的商贸老时光"
# Chinese colon (：) separates sub-topic name from description
_MAGAZINE_SUBTOPIC_PATTERN = re.compile(r'^([\u4e00-\u9fff]{2,10})：(.+)$')

# R6: Section gap threshold (in normalized y coordinates)
# Large vertical gap between entries indicates a new section boundary
_SECTION_GAP_THRESHOLD = 0.08  # 8% of page height in normalized coordinates

# Section number prefix pattern (e.g., "第1章 ", "3.2 ", "Chapter 5 ")
_SECTION_PREFIX = re.compile(
    r"^(?:第[一二三四五六七八九十百千\d]+[篇章节部]|[\d]+(?:\.[\d]+)*)\s"
)


def _detect_body_start_from_headings(pages: dict[int, list[dict]]) -> int:
    """Fallback: detect body start from the first chapter-like heading.

    Used when TOC detection fails (no TOC page found). Scans pages in order
    and returns the page number of the first chapter heading encountered.
    Returns 1 if no heading found (safe fallback).
    """
    for page_num in sorted(pages.keys()):
        for block in pages[page_num]:
            btype = block.get("type", "")
            content = str(block.get("content", ""))
            if btype in ("title",) and _BODY_HEADING_PATTERN.search(content):
                return page_num
    return 1


# ── GB standard clause (X.0.Y) extraction ────────────────────────────────
# GB standard clauses are numbered paragraphs (章.0.条), not headings, so they
# never appear in the document's TOC and are not marked as title blocks.  OCR
# renders the clause number in several ways:
#   plain:         "12 0 7 测量..."
#   dotted:        "2. 0. 1 自动灭磁装置"
#   <sub> dots:    "10<sub>.</sub> 0<sub>.</sub> 1 互感器..."
#   split chapter: "1 2<sub>.</sub> 0<sub>.</sub> 1 六氟化硫..."  (= 12.0.1)
# The middle component is always 0, which makes the structure specific to GB
# clause numbering (avoids matching "GB 50 150", formulas, etc.).


def _extract_clause_number(content: str):
    """Extract (chapter, clause, num_token_count) from the start of a block.

    Strips HTML tags, then parses the leading tokens as X 0 Y (chapter 0
    clause), where the chapter may be a 2-digit number split into two tokens
    by OCR.  Returns (chapter, clause, num_token_count) or None.
    """
    clean = re.sub(r"<[^>]+>", "", content)
    tokens = clean.split()
    if not tokens:
        return None

    def dig(t: str) -> str:
        return t.strip(".．")

    d0 = dig(tokens[0])
    if not d0.isdigit() or len(d0) > 2:
        return None
    # Case A: X 0 Y  (chapter contiguous, 1-2 digits)
    if len(tokens) >= 3:
        d1, d2 = dig(tokens[1]), dig(tokens[2])
        if d1 == "0" and d2.isdigit() and len(d2) <= 2:
            # Year guard: "2 0 1 6" (year 2016) looks like X=2,0,Y=1 followed
            # by a digit.  Reject only when the four digits form a plausible
            # year (1900-2099); otherwise it's a clause whose text starts with
            # a number (e.g. "5 0 3 2 倍..." -> clause 5.0.3).
            if len(tokens) >= 4 and len(d0) == 1 and dig(tokens[3]).isdigit():
                four = int(d0 + "0" + d2 + dig(tokens[3]))
                if 1900 <= four <= 2099:
                    return None
            return int(d0), int(d2), 3
    # Case B: X1 X2 0 Y  (2-digit chapter split into two tokens by OCR)
    if len(tokens) >= 4:
        d1, d2, d3 = dig(tokens[1]), dig(tokens[2]), dig(tokens[3])
        if (len(d0) == 1 and d1.isdigit() and len(d1) == 1
                and d2 == "0" and d3.isdigit() and len(d3) <= 2):
            return int(d0 + d1), int(d3), 4
    return None


def _leading_chapter(content: str):
    """Return the chapter number implied by the block's leading digits, or None.

    Used by the continuity pass to loosely identify a clause start (X 0 Y...)
    even when the clause number is corrupted.  Returns None for sub-items
    (a bare number like "1 测量...") and non-numeric blocks.
    """
    clean = re.sub(r"<[^>]+>", "", content)
    lead = re.match(r"^[\d\.．\s]+", clean)
    if not lead:
        return None
    digits = [t.strip(".．") for t in lead.group(0).split() if t.strip(".．").isdigit()]
    if len(digits) >= 2 and digits[1] == "0":
        return int(digits[0])
    if (len(digits) >= 3 and digits[2] == "0"
            and len(digits[0]) == 1 and len(digits[1]) == 1):
        return int(digits[0] + digits[1])
    return None


def _make_clause_title(content: str, chapter: int, clause: int, num_tokens: int) -> str:
    """Build a short TOC title for a clause: number + descriptor.

    The descriptor is the clause text after the number tokens (tag-stripped).
    For term clauses it is the term name; for regular clauses the first phrase.
    """
    # Convert $...$ LaTeX (e.g. $\mathrm { S F _ { 6 } }$ -> SF6) to readable
    # text first: MinerU emits spaces inside the math, which would otherwise
    # make the "first phrase" a truncated fragment like "$\mathrm".
    content = _clean_math_artifacts(content)
    num = f"{chapter}.0.{clause}"
    clean = re.sub(r"<[^>]+>", "", content)
    tokens = clean.split()
    descriptor = " ".join(tokens[num_tokens:])
    if len(descriptor) > 20:
        phrase = descriptor.split(" ", 1)[0]
        descriptor = phrase if len(phrase) <= 20 else descriptor[:15]
    return f"{num} {descriptor}".strip()


def _make_supplemented_title(content: str, chapter: int, clause: int) -> str:
    """Title for a continuity-supplemented clause (number may be corrupted).

    Strips the whole leading number region (digits/dots/spaces) rather than a
    fixed token count, since a corrupted number's extent is unknown.
    """
    # Convert $...$ LaTeX to readable text first (see _make_clause_title).
    content = _clean_math_artifacts(content)
    num = f"{chapter}.0.{clause}"
    clean = re.sub(r"<[^>]+>", "", content)
    m = re.match(r"^[\d\.．\s]+", clean)
    descriptor = (clean[m.end():] if m else clean).strip()
    if len(descriptor) > 20:
        phrase = descriptor.split(" ", 1)[0]
        descriptor = phrase if len(phrase) <= 20 else descriptor[:15]
    return f"{num} {descriptor}".strip()


def _clause_entry(
    content: str, chapter: int, clause: int, page: int,
    num_tokens: int | None, supplemented: bool = False,
    block: dict | None = None,
) -> dict:
    """Build a clause TOC entry dict.  ``num_tokens=None`` => supplemented.

    ``block`` is the body block the clause was extracted from; it provides the
    traceability fields (``block_id`` = extraction-block int id,
    ``block_id`` = MinerU UUID bridging to middle.json / tree nodes,
    ``bbox``).  ``origin`` always keeps the block's raw OCR text so downstream
    consumers can locate and split the original text.
    """
    if supplemented or num_tokens is None:
        title = _make_supplemented_title(content, chapter, clause)
    else:
        title = _make_clause_title(content, chapter, clause, num_tokens)
    entry = {
        "title": title,
        "level": 2,
        "page": page,  # PDF page; converted to printed page downstream
        "numbering": f"{chapter}.0.{clause}",
        "numbering_type": "d:3",
        "level_source": "clause",
        "source": "clause",
        "language": _detect_line_language(content),
        "linked_score": 1.0,
        "linked_body_title": None,
        "linked_body_page": page,
        "block_index": block.get("id", -1) if block else -1,
        "block_id": (block or {}).get("block_id"),
        "bbox": (block or {}).get("bbox"),
        "origin": content,
    }
    if supplemented:
        entry["clause_supplemented"] = True
    return entry


def _iter_body_clause_blocks(blocks: list[dict], max_page: int | None):
    """Yield (block, content) for body text blocks eligible for clause extraction."""
    for b in blocks:
        if b.get("type") != "text":
            continue
        if max_page is not None and b.get("page", 0) >= max_page:
            continue
        pt = (b.get("page_type") or "").strip().lower()
        if pt in (PAGE_TYPE_TOC, PAGE_TYPE_COPYRIGHT):
            continue
        content = str(b.get("content", "")).strip()
        if not re.search(r"[\u4e00-\u9fff]", content):
            continue
        yield b, content


def _extract_clauses_by_rule(blocks: list[dict], max_page: int | None) -> list[dict]:
    """Pass 1: extract clauses whose number is parseable at block start."""
    entries: list[dict] = []
    seen: set[tuple[int, int]] = set()
    for b, content in _iter_body_clause_blocks(blocks, max_page):
        r = _extract_clause_number(content)
        if not r:
            continue
        chapter, clause, num_tokens = r
        key = (chapter, clause)
        if key in seen:
            continue
        seen.add(key)
        entries.append(_clause_entry(content, chapter, clause, b.get("page", 0), num_tokens, block=b))
    return entries


def _supplement_clauses_by_continuity(
    entries: list[dict], blocks: list[dict], max_page: int | None,
) -> list[dict]:
    """Pass 2: fill numbering gaps using continuity + position.

    Clause numbers within a chapter should be contiguous (1..N).  For a missing
    clause N (between N-1 and N+1), search the page range between the two
    neighbors for a block that is a clause start of the same chapter and is not
    already a known clause.  If exactly one candidate is found, create the entry
    (the number comes from continuity, so a corrupted OCR number is recovered).
    Ambiguous cases (0 or >1 candidates) are skipped to avoid wrong entries.
    """
    by_num: dict[tuple[int, int], int] = {}
    for e in entries:
        m = re.match(r"^(\d{1,2})\.0\.(\d{1,2})$", e.get("numbering") or "")
        if m:
            by_num[(int(m.group(1)), int(m.group(2)))] = e.get("page", 0)
    if not by_num:
        return entries

    # Candidate blocks: body text blocks that look like a clause start.
    candidates = [
        (b, content)
        for b, content in _iter_body_clause_blocks(blocks, max_page)
        if _leading_chapter(content) is not None
    ]

    chapters: dict[int, set[int]] = {}
    for (ch, cl) in by_num:
        chapters.setdefault(ch, set()).add(cl)

    supplemented = list(entries)
    for ch in sorted(chapters):
        present = chapters[ch]
        for n in range(min(present), max(present) + 1):
            if n in present:
                continue
            prev_page = by_num.get((ch, n - 1))
            next_page = by_num.get((ch, n + 1))
            if prev_page is None or next_page is None:
                continue
            lo_page, hi_page = min(prev_page, next_page), max(prev_page, next_page)
            matched = []
            for b, content in candidates:
                pg = b.get("page", 0)
                if not (lo_page <= pg <= hi_page):
                    continue
                r = _extract_clause_number(content)
                if r and (r[0], r[1]) in by_num:
                    continue  # already a known clause
                if _leading_chapter(content) != ch:
                    continue
                matched.append((b, content))
            if len(matched) == 1:
                b, content = matched[0]
                pg = b.get("page", 0)
                supplemented.append(
                    _clause_entry(content, ch, n, pg, None, supplemented=True, block=b)
                )
                by_num[(ch, n)] = pg
                present.add(n)
    return supplemented


def _subitem_number(content: str):
    """Return the first-level sub-item (款) number if the block starts with a
    bare number followed by text (e.g. "1 测量绝缘电阻"), else None.

    Excludes clause numbers (X 0 Y) and nested "N）..." items, so only the
    top-level 款 numbering is considered.
    """
    clean = re.sub(r"<[^>]+>", "", content)
    m = re.match(r"^(\d{1,2})\s+\S", clean)
    if not m:
        return None
    if _extract_clause_number(content) is not None:
        return None
    return int(m.group(1))


def _infer_clauses_from_subitems(
    entries: list[dict], blocks: list[dict], max_page: int | None,
) -> list[dict]:
    """Pass 3: infer a missing clause from a sub-item (款) sequence reset.

    When a clause's number is dropped by OCR, its sub-items remain.  Between two
    known neighboring clauses (N-1 and N+1), the sub-items form runs; if the
    numbering RESETS back to 1 after the prev clause's own run, the sub-items
    after the last reset belong to the missing clause N.  Infer N when the last
    reset is followed by >= 2 sub-items (avoids single-fragment noise).  The
    number comes from continuity and the page from the first inferred sub-item;
    the entry is flagged ``clause_inferred`` and given a marker title.
    """
    by_num: dict[tuple[int, int], int] = {}
    for e in entries:
        m = re.match(r"^(\d{1,2})\.0\.(\d{1,2})$", e.get("numbering") or "")
        if m:
            by_num[(int(m.group(1)), int(m.group(2)))] = e.get("page", 0)
    if not by_num:
        return entries

    # Ordered body blocks with their clause number (if any).
    ordered: list[tuple[dict, str, tuple[int, int] | None]] = []
    for b, c in _iter_body_clause_blocks(blocks, max_page):
        cn = _extract_clause_number(c)
        ordered.append((b, c, (cn[0], cn[1]) if cn else None))

    # Map each known clause to its first block index.
    clause_idx: dict[tuple[int, int], int] = {}
    for i, (_b, _c, cn) in enumerate(ordered):
        if cn and cn in by_num and cn not in clause_idx:
            clause_idx[cn] = i

    chapters: dict[int, set[int]] = {}
    for (ch, cl) in by_num:
        chapters.setdefault(ch, set()).add(cl)

    inferred = list(entries)
    for ch in sorted(chapters):
        present = chapters[ch]
        for n in range(min(present), max(present) + 1):
            if n in present:
                continue
            pi = clause_idx.get((ch, n - 1))
            ni = clause_idx.get((ch, n + 1))
            if pi is None or ni is None or ni <= pi + 1:
                continue
            # Sub-items strictly between the two neighbor clauses.
            runs: list[tuple[int, int, int]] = []  # (block_idx, page, number)
            for i in range(pi + 1, ni):
                sn = _subitem_number(ordered[i][1])
                if sn is not None:
                    runs.append((i, ordered[i][0].get("page", 0), sn))
            # Last reset (numbering back to 1 after the first element).
            last_reset = None
            for k in range(1, len(runs)):
                if runs[k][2] == 1:
                    last_reset = k
            if last_reset is None or len(runs) - last_reset < 2:
                continue
            block_idx, first_page, _ = runs[last_reset]
            first_block = ordered[block_idx][0]
            content = ordered[block_idx][1]
            inferred.append({
                "title": f"{ch}.0.{n} （编号缺失，据子项推断）",
                "level": 2,
                "page": first_page,  # PDF page; converted to printed downstream
                "numbering": f"{ch}.0.{n}",
                "numbering_type": "d:3",
                "level_source": "clause",
                "source": "clause",
                "language": _detect_line_language(content),
                "linked_score": 1.0,
                "linked_body_title": None,
                "linked_body_page": first_page,
                "block_index": first_block.get("id", -1),
                "block_id": first_block.get("block_id"),
                "bbox": first_block.get("bbox"),
                "origin": content,
                "clause_supplemented": True,
                "clause_inferred": True,
            })
            by_num[(ch, n)] = first_page
            present.add(n)
    return inferred


def extract_clause_entries_from_blocks(
    blocks: list[dict],
    max_page: int | None = None,
) -> list[dict]:
    """Extract clause-level (X.0.Y) entries from body text blocks (three-pass).

    Pass 1 (rule): parse the clause number at block start, handling OCR
    variants (plain, dotted, <sub>-wrapped dots, space-split chapter).
    Pass 2 (continuity): fill numbering gaps by locating a clause-start block
    between the neighbors (recovers corrupted numbers that pass 1 can't parse).
    Pass 3 (sub-item inference): when a clause's number is dropped entirely,
    infer it from a sub-item (款) numbering reset between the neighbors.

    The returned entries carry the block's PDF page; the caller converts it to
    the printed page (consistent with the chapter TOC entries) before merging.
    Deduplicates by (chapter, clause) keeping the first occurrence.

    Args:
        blocks: Body text blocks (with ``type``/``content``/``page``/``page_type``).
        max_page: If set, ignore blocks on pages >= max_page.  Used to exclude
            the 条文说明 (clause-explanation) back matter, whose clauses
            duplicate the main body at later pages.
    """
    entries = _extract_clauses_by_rule(blocks, max_page)
    entries = _supplement_clauses_by_continuity(entries, blocks, max_page)
    entries = _infer_clauses_from_subitems(entries, blocks, max_page)
    return entries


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
        # per-line indent is meaningless — mark as multi_line.
        lines_in_block = [ln.strip() for ln in content.split("\n") if ln.strip()]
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
    """
    title = title.strip()
    if not _LOCATION_CANDIDATE_PATTERN.match(title):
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


# Sliding-window size for page-monotonicity validation.
_PAGE_MONOTONIC_WINDOW = 3
# An entry whose page deviates from its neighbors' median by more than this
# absolute margin, or is a wild over-estimate, is treated as mis-extracted.
_PAGE_REVERSAL_TOLERANCE = 5


def _sanitize_page_numbers(entries: list[dict]) -> list[dict]:
    """Validate TOC entry page numbers for monotonicity.

    TOC entries in reading order should reference target pages in roughly
    non-decreasing order. An entry whose page is an outlier relative to its
    already-seen predecessors (preceding-window median baseline) is almost
    certainly a mis-extracted page number from OCR or a wrong continuation
    merge.

    We mark it `page_reliable: false` and zero the page so downstream linking
    won't be misled, while keeping the title intact (text-based linking still
    works). Two passes: first compute reliability flags from ORIGINAL page
    values (so earlier zeroing cannot poison later windows), then apply.

    Args:
        entries: List of TOC entries from extract_toc_entries_from_blocks.

    Returns:
        The same list, with anomalous page numbers zeroed and flagged.
    """
    # Pass 1: compute reliability flags from original page values.
    pages = [e.get("page", 0) for e in entries]
    n = len(entries)
    reliable = [True] * n

    for i in range(n):
        pg = pages[i]
        if pg <= 0:
            continue

        # Page-system boundary (roman front matter ↔ arabic body): the two
        # sequences are independent, so a drop across the boundary (前言 II=2
        # → 1 范围 1) is expected, not an OCR outlier.
        if (i > 0
                and entries[i].get("page_system") != entries[i - 1].get("page_system")):
            continue

        # Preceding-window pages (already-seen entries only), excluding self.
        start = max(0, i - _PAGE_MONOTONIC_WINDOW)
        window = [pages[k] for k in range(start, i) if pages[k] > 0]
        if not window:
            continue

        window_sorted = sorted(window)
        median = window_sorted[len(window_sorted) // 2]

        # Reversal: page dropped well below the median of predecessors.
        if pg < median - _PAGE_REVERSAL_TOLERANCE:
            reliable[i] = False
            continue
        # Wild over-estimate: only flag when we have enough context to know the
        # normal range (a single predecessor can't establish it).
        if len(window) >= 2 and pg > median * 3 + _PAGE_REVERSAL_TOLERANCE:
            reliable[i] = False

    # Pass 2: apply flags.
    for i, e in enumerate(entries):
        e.setdefault("page_reliable", True)
        if not reliable[i]:
            e["page"] = 0
            e["page_reliable"] = False

    return entries


def _sanitize_page_numbers_by_language(entries: list[dict]) -> list[dict]:
    """Run page-number monotonicity validation per language group.

    A bilingual TOC (e.g. 中文「目次」 followed by an English "Contents")
    contains two independent page sequences.  Validating the combined list
    would flag the secondary language's first page as a reversal outlier
    (its page restarts from the beginning of the document) and wrongly zero
    it.  Grouping entries by their ``language`` tag and validating each group
    independently keeps every TOC section's pages monotonic within itself.

    Entries are mutated in place, so the original reading order is preserved.

    Args:
        entries: List of TOC entries, each with a ``language`` field
                 (set by ``_detect_line_language``).

    Returns:
        The same list, with per-language page anomalies zeroed and flagged.
    """
    groups: dict[str, list[dict]] = {}
    for e in entries:
        groups.setdefault(e.get("language", "unknown"), []).append(e)

    for group in groups.values():
        _sanitize_page_numbers(group)

    return entries


def _is_valid_toc_entry(title: str) -> bool:
    """Check if a TOC entry title is valid (not a garbage fragment).

    Filters out:
    - Very short titles (< 2 chars) — unless they are known
      unnumbered headings like "序", "概述".
    - Pure number/separator fragments like "393 8", "705 13"
    - Section-number-only entries like "1.1", "1.2.10" without any Chinese text
    - Footer/credit lines like "责任校对：苗丹", "责任编辑：xxx"
    
    For magazine-style TOC, allow shorter titles (2+ chars) since
    section headers like "印象", "专题", "畅游" are valid.
    """
    title = title.strip()
    # Allow magazine-style short titles (2+ chars)
    if len(title) < 2:
        return False
    if len(title) < 4 and not _is_toc_title_line(title):
        return False
    # Contains at least some Chinese characters or a meaningful word
    has_chinese = bool(re.search(r'[\u4e00-\u9fff]', title))
    has_alpha = bool(re.search(r'[a-zA-Z]{2,}', title))
    # Magazine-style: allow entries with page number prefix (e.g. "010京沪高铁").
    # The prefix must be followed by actual title content (CJK/letter), not more
    # digits/whitespace — otherwise number-only fragments like "393 8" leak in.
    has_page_prefix = bool(re.match(r'^\d{2,3}\s*[^\d\s]', title))
    if not has_chinese and not has_alpha and not has_page_prefix:
        return False
    # Filter out footer/credit lines (e.g. "责任校对：苗丹", "责任编辑：xxx")
    if re.match(r'^(责任校对|责任编辑|封面设计|版式设计|责任美编|责任印制|出版人|主编|副主编|执行主编|策划|统筹|采写|摄影|美术|校对|审稿|发行|印刷|装订)\s*[:：]\s*', title):
        return False
    return True


def _is_new_toc_line(line: str) -> bool:
    """Whether a line is the start of a TOC entry (full entry or section-title line).

    Used for continuation absorb: a line that neither starts a TOC entry nor
    starts a new section is treated as a continuation of the previous entry.

    NOTE: must be ANCHORED to the start of the line. Using an unanchored
    TOC_LINE_PATTERN.search would match a bare page suffix inside a continuation
    (e.g. "Wheel 100 …… 894" matches "100 …… 894") and prevent absorption.
    """
    return bool(
        _SECTION_PREFIX.match(line)
        or TOC_LINE_PATTERN_EN.match(line)
        or _is_toc_title_line(line)
        # Magazine-style: sub-entry with colon (e.g. "长城：王朝的边界叙事")
        or bool(re.match(r'^[\u4e00-\u9fff]{2,10}：', line))
    )


# Line-tail page number: ellipsis/middle-dot 1+ or ASCII dot 2+, then digits to EOL.
# NOTE: must NOT reuse TOC_PAGE_NUM_PATTERN — its char class includes ASCII '.'
# which would misjudge "5.4" as already having a page number.
_LEADER_TAIL_PATTERN = re.compile(r"(?:[……·]{1,}|\.{2,})\s*\(?\s*[\dIVXivx]+\s*\)?\s*$")


def _line_ends_with_page(line: str) -> bool:
    """Whether the line already ends with a page number."""
    return bool(_LEADER_TAIL_PATTERN.search(line))


# ── TOC line language detection (bilingual TOC support) ──────────
# A line containing ANY CJK character is treated as a Chinese entry, even when
# it embeds English technical terms (e.g. "4.2.4 Big Dog四足机器人液压系统").
# A line with no CJK but with Latin words is an English entry (e.g. "1 General
# provisions").  This lets us segment a bilingual TOC (中文「目次」+ 英文
# "Contents") into a primary and a secondary language.
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z]{2,}")


def _detect_line_language(text: str) -> str:
    """Detect the dominant language of a TOC line.

    Returns:
        'zh'      - contains CJK characters (Chinese entry; may embed English terms)
        'en'      - no CJK but has Latin words (English entry)
        'unknown' - neither (pure numbers / symbols)
    """
    if _CJK_CHAR_RE.search(text):
        return "zh"
    if _LATIN_WORD_RE.search(text):
        return "en"
    return "unknown"


# TOC page headings: "目 次", "目录", "Contents", "Table of Contents", ...
# These label the TOC page itself; they are not entries of the TOC.
_TOC_HEADING_TITLE_RE = re.compile(
    r"^(?:目\s*[次录]|contents|table\s+of\s+contents|inhaltsverzeichnis)$",
    re.IGNORECASE,
)


def _is_toc_heading_title(title: str) -> bool:
    """Check if a title is the TOC page's own heading (目次/目录/Contents)."""
    return bool(_TOC_HEADING_TITLE_RE.match(title.strip()))


def _is_toc_table_figure_caption(origin: str) -> bool:
    """Whether a TOC line is a table/figure caption (表 1 ..., 图 2 ...).

    TOC pages sometimes list individual tables/figures with their page
    numbers ("表 1 6 kV ... 2", "图 3 结构示意 ... 5").  These reference
    specific tables/figures, not document sections, and must not become TOC
    entries: they pollute the TOC and, worse, their leading number ("1",
    "2", ...) dilutes the flat-numbered chapter run and breaks the top-level
    level guard, demoting the real chapters.  The "表"/"图" prefix is stripped
    from the cleaned title, so the raw ``origin`` line is the reliable signal.
    """
    return bool(re.match(r"^[表图]\s*\d", (origin or "").strip()))



def _is_toc_title_line(text: str) -> bool:
    """Check if a line looks like a TOC title entry (without page number).

    Matches numbered patterns (第1章, 1.1), common unnumbered
    headings that frequently appear on Chinese book TOC pages
    (概述, 前言, 参考文献, 序, etc.), and magazine-style section
    headers (双语标题, 短中文标题, 页码前缀等).
    """
    # Numbered patterns
    if re.match(r"第[一二三四五六七八九十百千\d]+[篇章节部]", text):
        return True
    if re.match(r"[\d]+(?:\.[\d]+)*\s+\S", text):
        return True
    # Chinese ordinal numbering ("一、出版的内涵") — the 章/节/一、 third
    # level and the 报告-style top level.  A title after the prefix is
    # required so a bare "一、" fragment is not an entry.
    if re.match(r"[一二三四五六七八九十]+[、．]\s*\S", text):
        return True
    # Parenthesized Chinese ordinal ("（一）出版的属性") — one level below
    # the bare 一、 style.  Same title-required rule as above.
    if re.match(r"[（(][一二三四五六七八九十]+[）)]\s*\S", text):
        return True
    # Appendix with letter/number suffix: "附录 A 特殊试验项目", "Appendix A ..."
    # (the bare "附录"/"Appendix" is handled by _UNNUMBERED_HEADINGS below)
    if re.match(r"^(附录|Appendix)\s*[A-Z0-9]", text, re.IGNORECASE):
        return True
    # Common unnumbered headings
    _UNNUMBERED_HEADINGS = (
        r"^(概述|前言|序言|Foreword|Preface|后记|跋|"
        r"索引|Index|附录|Appendix|参考文献|References|"
        r"目录|Contents|致谢|Acknowledgments)$"
    )
    if re.match(_UNNUMBERED_HEADINGS, text):
        return True
    # Magazine-style: bilingual "中文 English" patterns (e.g. "印象 Impression")
    if re.match(r"^[^\d]{1,10}\s+[A-Za-z]+$", text):
        return True
    # Magazine-style: bilingual "中文English" without space (e.g. "寻味Cuisine")
    if re.match(r"^[^\d]{1,8}[A-Za-z]+[A-Za-z]+$", text):
        return True
    # Magazine-style: short Chinese 栏目 title (2-3 chars) as standalone entry.
    # Capped at 3 chars: magazine section headers (印象/专题/畅游) are very short,
    # while a 4+ char unnumbered phrase (e.g. "液压理论") is a body fragment, not
    # a TOC title — accepting it would inject false entries into standard TOCs.
    # A bare numbering fragment ("一、" / "（一）") is a line-split artifact,
    # not a 栏目.
    if (re.match(r'^[^\d]{2,3}$', text) and re.search(r'[\u4e00-\u9fff]', text)
            and not re.match(r'^(?:[一二三四五六七八九十]+[、．]|[（(][一二三四五六七八九十]+[）)])$',
                             text)):
        return True
    # Magazine-style: page number prefix followed by title (e.g. "010京沪高铁...")
    if re.match(r'^\d{2,3}[^\d]', text):
        return True
    # Magazine-style: city name + page number + title (e.g. "曲阜025中华文脉...")
    if re.match(r'^[\u4e00-\u9fff]{2,4}\d{2,3}', text):
        return True
    # Magazine-style: city name as standalone line (e.g. "北京").
    # Capped at 3 chars: real city names are 2-3 chars (北京/曲阜/哈尔滨); a 4+
    # char unnumbered phrase (e.g. "液压理论") is a body fragment, not a city.
    # Same bare-numbering exclusion as the 栏目 branch above.
    if (re.match(r'^[\u4e00-\u9fff]{2,3}\s*$', text)
            and not re.match(r'^(?:[一二三四五六七八九十]+[、．]|[（(][一二三四五六七八九十]+[）)])$',
                             text)):
        return True
    # Magazine-style: title with decorative prefix (e.g. "… 多远都要在一起")
    if re.match(r'^[…○●◆■▪•]+\s*', text) and len(text.strip()) >= 4:
        return True
    return False


def _extract_target_page(text: str) -> int | None:
    """Extract the target page number from a TOC entry text.
    
    Handles both traditional TOC format (with dot leaders) and magazine-style
    format (page number embedded in text, e.g. "025中华文脉" or "010京沪高铁").
    """
    m = TOC_PAGE_NUM_PATTERN.search(text)
    if m:
        num_str = m.group(1)
        try:
            return int(num_str)
        except ValueError:
            # Roman numeral
            return _roman_to_int(num_str)
    # Magazine-style: try embedded page number.
    # Only when there is NO dot-leader — standard/book TOC lines have a leader,
    # and their leading number is a chapter number (e.g. "10 互感器 …… (32)"),
    # NOT a page number. Without this guard the chapter number "10" is wrongly
    # returned as the target page.
    if not re.search(r"(?:[……·]{1,}|\.{2,})", text):
        m = _MAGAZINE_PAGE_PATTERN.search(text)
        if m:
            try:
                return int(m.group(1))
            except ValueError:
                pass
    return None


def _page_system_of(text: str) -> str:
    """Return the page-number system of a TOC line's trailing page number.

    'roman' when the dot-leader page number is a Roman numeral (front matter
    "前言 .... II"), 'arabic' otherwise.  Downstream uses the marker to skip
    page-monotonicity checks across a system boundary (roman front matter →
    arabic body), where a page "reversal" is expected, not an OCR outlier.
    """
    m = TOC_PAGE_NUM_PATTERN.search(text)
    if m:
        num_str = m.group(1)
        if not num_str.isdigit() and _roman_to_int(num_str) is not None:
            return "roman"
    return "arabic"


def _roman_to_int(s: str) -> int | None:
    """Convert Roman numeral to integer. Returns None if invalid."""
    roman_map = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
    s = s.upper().strip()
    result = 0
    prev = 0
    for ch in reversed(s):
        if ch not in roman_map:
            return None
        val = roman_map[ch]
        if val < prev:
            result -= val
        else:
            result += val
        prev = val
    return result if result > 0 else None


def _clean_toc_title(text: str) -> str:
    """Remove page number suffix, dot leaders, and decorative prefixes from TOC entry text.

    "第1章 液压理论 …… 25" → "第1章 液压理论"
    "… 多远都要在一起" → "多远都要在一起"
    "○○○ 热爱生活的'小太阳'" → "热爱生活的'小太阳'"
    "010京沪高铁" → "京沪高铁"
    "曲阜025中华文脉的时光印记" → "曲阜中华文脉的时光印记"
    "北京022老舍笔下的秋之共鸣" → "北京老舍笔下的秋之共鸣"
    """
    # Detect standard-format line: dot-leader followed by a PARENTHESIZED page
    # number (e.g. "10 互感器 …… (32)"). This is the GB/JB national-standard TOC
    # style. For these lines the leading number is a CHAPTER number, NOT a
    # magazine page prefix, so magazine-style cleaning must be skipped —
    # otherwise "10 互感器" gets corrupted to "互感器".
    #
    # The guard covers BOTH bare ("10 互感器 …… 27") and parenthesized
    # ("10 互感器 …… (27)") page numbers: any line with a dot leader ending
    # in a page number is a standard TOC line, and its leading number is a
    # chapter number.  Magazine article lines ("010京沪高铁") have no dot
    # leader, so they still get the magazine cleaning below.
    has_leader_page = bool(_LEADER_TAIL_PATTERN.search(text))
    # Remove trailing page number
    cleaned = TOC_PAGE_NUM_PATTERN.sub("", text)
    # Remove trailing dots/dots leaders
    cleaned = re.sub(r"[……\.·]+\s*$", "", cleaned)
    # Remove leading decorative characters (…, ○○○, •, ◆, ■, etc.)
    cleaned = re.sub(r'^[…○●◆■▪•]+\s*', '', cleaned)
    if not has_leader_page:
        # Magazine-style: remove leading page number prefix
        # (e.g. "010京沪高铁" → "京沪高铁")
        cleaned = re.sub(r'^\d{2,3}(\s*)([\u4e00-\u9fff])', r'\2', cleaned)
        # Remove embedded page number (e.g. "曲阜025中华文脉" → "曲阜中华文脉")
        # Only when it's between Chinese characters (magazine-style city+page+title)
        cleaned = re.sub(r'([\u4e00-\u9fff])\d{2,3}([\u4e00-\u9fff])', r'\1\2', cleaned)
    return cleaned.strip()


# ── Numbering extraction (auto-discovery) ─────────────────────
# Broad regex to extract ANY potential numbering prefix from a title.
# Covers: Chinese chapters (第X章), dotted (1.1.1), parenthesized ((1), a)),
# lettered (A., a)), Roman (I., iv.), Chinese numbered (一、), etc.

_GENERIC_NUMBERING_RE = re.compile(
    r"^("
    r"(?:第[一二三四五六七八九十百千\d]+[篇章节部])|"   # 第1章
    r"(?:\d+(?:\.\d+)+)|"                               # 1.1.1
    r"(?:\d+[\.\)、．](?!\d))|"                          # 1. / 1) / 1、
    r"(?:\d+\s(?!\d))|"                                  # 1 Introduction
    r"(?:[IVXivx]+[\.\)])|"                              # I. / iv)  ← Roman before letter
    r"(?:[A-Z][\.\)](?!\d))|"                            # A. / A)
    r"(?:[a-z][\)\.](?!\d))|"                            # a) / a.
    r"(?:[一二三四五六七八九十]+[、．])|"                   # 一、
    r"(?:[（(][一二三四五六七八九十]+[）)])|"               # （一）
    r"(?:[（(]\d+[）)])|"                                 # (1)
    r"(?:[（(][A-Za-z][）)])|"                            # (a)
    r"(?:[（(][IVXivx]+[）)])"                            # (i)
    r")"
)


def _structure_signature(token: str) -> str:
    """Convert a numbering token to a canonical structure signature.

    The signature encodes the *type* and *complexity* of the numbering
    so that tokens with the same structure can be grouped and ranked.

    Examples:
        ``1.1.1``  → ``d:3``   (dotted, 3 components)
        ``第1章``  → ``c:章``  (chinese, chapter)
        ``a)``     → ``l:L``   (lowercase letter)
        ``I.``     → ``r:U``   (uppercase roman)
    """
    # Dotted: count components
    if re.match(r"^\d+(?:\.\d+)+$", token):
        return f"d:{token.count('.') + 1}"

    # Space-delimited plain number: "1 Introduction"
    if re.match(r"^\d+\s", token):
        return "n:1"  # plain number (typically top-level)

    # Chinese chapter / section / part
    m = re.match(r"^第[一二三四五六七八九十百千\d]+([篇章节部])", token)
    if m:
        return f"c:{m.group(1)}"

    # Number + delimiter: 1. / 1) / 1、
    if re.match(r"^\d+[\.\)、．]$", token):
        return "n:1"

    # Roman numeral + delimiter: I. / iv)  ← before letter check
    m = re.match(r"^([IVXivx]+)([\.\)])$", token)
    if m:
        return f"r:{'U' if m.group(1).isupper() else 'L'}"

    # Letter + delimiter: a) / A.
    m = re.match(r"^([A-Za-z])([\)\.])$", token)
    if m:
        return f"l:{'U' if m.group(1).isupper() else 'L'}"

    # Parenthesized: (1) / (a) / (i) / （一）
    m = re.match(r"^[（(](\d+|[A-Za-z]+|[IVXivx]+|[一二三四五六七八九十]+)[）)]$", token)
    if m:
        inner = m.group(1)
        if inner.isdigit():
            return "p:n"
        elif re.match(r"^[IVXivx]+$", inner, re.IGNORECASE):
            return "p:r"
        elif re.match(r"^[一二三四五六七八九十]+$", inner):
            return "p:c"
        else:
            return "p:l"

    # Chinese numbered: 一、
    if re.match(r"^[一二三四五六七八九十]+[、．]$", token):
        return "n:c"

    return f"?:{token[:6]}"


# ── Top-down numbering scheme discovery ─────────────────────────
#
# Different documents use different TOP-LEVEL numbering styles:
#   GB/Q-GDW standards:  "1 范围"          (bare number + space)
#   Books:               "第1章 概述"       (Chinese chapter)
#   Reports:             "1. 概述"         (number + delimiter)
#   Chinese reports:     "一、总则"         (Chinese numeral + 、)
#   English:             "A. Introduction" (lettered) / "I. Overview" (roman)
#
# The legacy approach grouped tokens by structure signature and assumed the
# hierarchy shows up as *multiple* signature types — it failed on flat
# "N 标题" TOCs where every entry shares one signature.  The top-down
# approach instead: (1) identify the top-level scheme first, (2) confirm
# sub-levels relative to it.

def _numbering_family(token: str) -> str:
    """Classify a numbering token into a family.

    Families:
        'plain'    — "1"   bare number (from "1 范围")
        'dotted'   — "1.1" / "1.1.2"
        'numdelim' — "1." / "1)" / "1、"
        'chapter'  — "第1章" / "第1篇"
        'cnnum'    — "一、"
        'roman'    — "I." / "iv)"
        'letter'   — "A." / "a)"
        'paren'    — "(1)" / "(a)" / "(i)"
    """
    t = token.strip()
    if re.match(r"^\d+$", t):
        return "plain"
    if re.match(r"^\d+(?:\.\d+)+$", t):
        return "dotted"
    if re.match(r"^\d+[\.、)．]$", t):
        return "numdelim"
    if re.match(r"^第[一二三四五六七八九十百千\d]+[篇章节部]$", t):
        return "chapter"
    if re.match(r"^[一二三四五六七八九十]+[、．]$", t):
        return "cnnum"
    if re.match(r"^[IVXivx]+[\.)]$", t):
        return "roman"
    if re.match(r"^[A-Za-z][\.)]$", t):
        return "letter"
    if re.match(r"^[（(].+[）)]$", t):
        return "paren"
    return "other"


def _cn_num_to_int(s: str) -> int | None:
    """Convert a small Chinese numeral (一~九十九) to int, else None."""
    digits = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9}
    if not s:
        return None
    if s == "十":
        return 10
    if "十" in s:
        parts = s.split("十")
        tens = digits.get(parts[0], 1) if parts[0] else 1
        ones = digits.get(parts[1], 0) if len(parts) > 1 and parts[1] else 0
        return tens * 10 + ones
    if len(s) == 1:
        return digits.get(s)
    return None


def _family_values(family: str, values: list[str]) -> list:
    """Parse a family's token values into comparable numbers (for
    monotonicity checks).  Unparseable values become None."""
    out = []
    for v in values:
        if family in ("plain", "numdelim"):
            core = v.rstrip(".、)．")
            out.append(int(core) if core.isdigit() else None)
        elif family == "dotted":
            parts = v.split(".")
            out.append(tuple(int(p) for p in parts)
                       if all(p.isdigit() for p in parts) else None)
        elif family == "chapter":
            m = re.match(r"^第([一二三四五六七八九十百千\d]+)[篇章节部]$", v)
            if m:
                g = m.group(1)
                out.append(int(g) if g.isdigit() else _cn_num_to_int(g))
            else:
                out.append(None)
        elif family == "cnnum":
            out.append(_cn_num_to_int(v[0]))
        elif family == "letter":
            out.append(ord(v.upper()) - ord("A"))
        elif family == "roman":
            out.append(_roman_to_int(v.rstrip(".)")))
        elif family == "paren":
            inner = v.strip("()（）")
            if inner.isdigit():
                out.append(int(inner))
            elif re.match(r"^[A-Za-z]$", inner):
                out.append(ord(inner.upper()) - ord("A"))
            else:
                out.append(_roman_to_int(inner))
        else:
            out.append(None)
    return out


def _discover_top_level_scheme(titles: list[str], pages: list | None = None) -> dict | None:
    """Identify the TOP-LEVEL numbering scheme of a TOC (top-down, step 1).

    Scores candidate numbering families and returns the winner:
        {'family': 'plain', 'numbers': [1, 2, 3, ...], 'count': 20,
         'chapter_rank': {...} | None}
    or None when no family qualifies.

    A family qualifies as top-level when it scores >= 4 on:
      - number sequence strictly increasing (+2) / non-decreasing (+1)
      - first occurrence near the start of the numbered entries (+2/+1)
      - common top-level style (plain / chapter / cnnum) (+1)
      - nesting confirmation: dotted "N.N" entries whose first component
        is one of this family's numbers (+2)
      - coverage: the family's entries span most of the document's page
        range (top-level chapters cover the whole body) (+2 / +1)

    ``pages`` (optional) is a per-title list of target page numbers used for
    the coverage signal; when absent the coverage term is skipped.

    For the ``chapter`` family the returned ``chapter_rank`` maps each
    篇/部/章/节 marker to its relative depth (篇/部=1, 章=2, 节=3, or 章=1,
    节=2 when no 篇/部 is present) so downstream resolvers keep the same
    sub-hierarchy.
    """
    numbered: list[tuple[int, str, str]] = []  # (index, family, value)
    for i, title in enumerate(titles):
        m = _GENERIC_NUMBERING_RE.match(title)
        if not m:
            continue
        token = m.group()
        fam = _numbering_family(token)
        if fam != "other":
            numbered.append((i, fam, token.strip()))

    if len(numbered) < 3:
        return None

    families: dict[str, list[tuple[int, str]]] = {}
    for idx, fam, val in numbered:
        families.setdefault(fam, []).append((idx, val))

    # Coverage baseline: the document's overall page span (from target pages).
    all_pages = [p for p in (pages or []) if p and p > 0]
    doc_span = (max(all_pages) - min(all_pages)) if len(all_pages) >= 2 else 0

    best: tuple[int, str, list] | None = None
    for fam, items in families.items():
        count = len(items)
        min_count = 2 if fam == "chapter" else 3
        if count < min_count:
            continue

        vals = [v for v in _family_values(fam, [x[1] for x in items]) if v is not None]
        strict = len(vals) >= 2 and all(b > a for a, b in zip(vals, vals[1:]))
        mono = len(vals) >= 2 and all(b >= a for a, b in zip(vals, vals[1:]))
        first_idx = items[0][0]

        score = 0
        if strict:
            score += 2
        elif mono:
            score += 1
        if first_idx <= max(1, len(numbered) // 5):
            score += 2
        elif first_idx == numbered[0][0]:
            score += 1
        if fam in ("plain", "chapter", "cnnum"):
            score += 1
        # Nesting confirmation: dotted "N.N" entries whose first component
        # is one of this family's numbers — strong evidence this family is
        # the parent (top) level.
        if fam in ("plain", "numdelim", "chapter"):
            fam_nums = {v.rstrip(".、)．") for _, v in items
                        if v.rstrip(".、)．").isdigit()}
            if fam_nums and any(
                _numbering_family(v) == "dotted" and v.split(".")[0] in fam_nums
                for _, _, v in numbered
            ):
                score += 2
        # Coverage: a top-level family's entries span most of the document's
        # page range (first entry near the start, last near the end).
        if doc_span > 0 and pages is not None:
            fam_pages = [pages[idx] for idx, _ in items if pages[idx] and pages[idx] > 0]
            if len(fam_pages) >= 2:
                cov = (max(fam_pages) - min(fam_pages)) / doc_span
                if cov >= 0.8:
                    score += 2
                elif cov >= 0.5:
                    score += 1

        if score >= 4 and (best is None or score > best[0]):
            best = (score, fam, items)

    if best is None:
        return None
    _, fam, items = best
    nums = [v for v in _family_values(fam, [x[1] for x in items]) if v is not None]

    # Chapter sub-hierarchy: 篇/部 sit above 章, which sits above 节.
    chapter_rank = None
    if fam == "chapter":
        present = {v.strip()[-1] for _, v in items}
        if "篇" in present or "部" in present:
            chapter_rank = {"篇": 1, "部": 1, "章": 2, "节": 3}
        elif "章" in present:
            chapter_rank = {"章": 1, "节": 2}
        else:
            chapter_rank = {}

    return {
        "family": fam,
        "numbers": nums,
        "count": len(items),
        "chapter_rank": chapter_rank,
    }


def _discover_numbering_scheme(
    titles: list[str],
) -> dict[str, int] | None:
    """Auto-discover numbering hierarchy from a set of TOC titles.

    Top-down:
      1. Identify the top-level scheme (see :func:`_discover_top_level_scheme`).
      2. Top-level family tokens → depth 1.
      3. Dotted tokens → depth = component count, confirmed by their parent
         number being a top-level number (or the top family being dotted,
         in which case depths are relative to the shallowest dotted token).
      4. Remaining families → depth by first-appearance order (2, 3, ...).

    Returns ``{token_prefix → depth}`` or None when the numbering
    scheme cannot be determined (e.g. no numbered titles at all).

    Works for any numbering style — flat "N 标题" (GB standards), dotted,
    Chinese, Roman, lettered, parenthesized, or mixed.
    """
    pairs: list[tuple[str, str, str]] = []  # (token, family, value)
    for title in titles:
        m = _GENERIC_NUMBERING_RE.match(title)
        if m:
            token = m.group()
            fam = _numbering_family(token)
            if fam != "other":
                pairs.append((token, fam, token.strip()))

    if len(pairs) < 3:
        return None

    top = _discover_top_level_scheme(titles)

    if top is not None:
        top_fam = top["family"]
        top_nums = set(top["numbers"])
        scheme: dict[str, int] = {}
        if top_fam == "dotted":
            # TOC starts mid-hierarchy (only "1.1", "1.1.1", ... listed):
            # depths are relative to the shallowest dotted token.
            depths = [val.count(".") + 1 for _, fam, val in pairs if fam == "dotted"]
            min_depth = min(depths)
            for token, fam, val in pairs:
                if fam == "dotted":
                    scheme[token] = val.count(".") + 1 - min_depth + 1
        else:
            # Step 1: top-level family → depth 1.
            # Within the 'chapter' family, 篇/部 sit above 章, which sits
            # above 节 — reuse the sub-hierarchy confirmed by
            # _discover_top_level_scheme (single source of truth).
            if top_fam == "chapter":
                rank = top.get("chapter_rank") or {}
                for token, fam, _ in pairs:
                    if fam == "chapter":
                        scheme[token] = rank.get(token.strip()[-1], 1)
            else:
                for token, fam, _ in pairs:
                    if fam == top_fam:
                        scheme[token] = 1
            # Step 2: dotted → depth by component count (parent-confirmed)
            for token, fam, val in pairs:
                if fam != "dotted":
                    continue
                first = val.split(".")[0]
                first_num = int(first) if first.isdigit() else None
                if first_num in top_nums or not top_nums:
                    scheme[token] = val.count(".") + 1
        # Step 3: remaining families by first appearance → depth 2, 3, ...
        seen: dict[str, int] = {}
        order: list[str] = []
        for _, fam, _ in pairs:
            if fam == top_fam or fam == "dotted":
                continue
            if fam not in seen:
                seen[fam] = len(order)
                order.append(fam)
        for token, fam, _ in pairs:
            if token not in scheme and fam in seen:
                scheme[token] = seen[fam] + 2
        return scheme or None

    # ── Fallback: legacy appearance-order heuristic ─────────────
    # Group tokens by structure signature; depth by first-appearance order.
    sig_pairs: list[tuple[str, str]] = []
    for title in titles:
        m = _GENERIC_NUMBERING_RE.match(title)
        if m:
            sig_pairs.append((m.group(), _structure_signature(m.group())))

    if len(sig_pairs) < 3:
        return None

    seen: dict[str, int] = {}
    order: list[str] = []
    for _, sig in sig_pairs:
        if sig not in seen:
            seen[sig] = len(order)
            order.append(sig)

    if len(order) < 2:
        return None  # Only one structure type → no hierarchy to discover

    scheme = {}
    for token, sig in sig_pairs:
        scheme[token] = seen[sig] + 1
    return scheme


# ── Unified top-down TOC level model ────────────────────────────
#
# The level model is the SINGLE source of truth for "what level is this
# title?".  It is built top-down (confirm the top level first via typicality
# + coverage, then sub-levels relative to it) and shared by both the
# TOC-extraction path and the body-promotion path (get_json_tree), so the two
# can no longer disagree on the level of the same title.

def build_toc_level_model(titles_or_entries) -> dict:
    """Build a top-down TOC level model.

    Accepts a list of titles (str) or a list of entry dicts (with ``title``
    and optional ``page``).  Returns a dict usable by :func:`resolve_toc_level`:
        {'top_family': str | None, 'top': dict | None, 'scheme': {token: depth}}
    """
    titles: list[str] = []
    pages: list[int] = []
    for item in titles_or_entries:
        if isinstance(item, dict):
            titles.append(str(item.get("title", "")))
            pages.append(item.get("page", 0) or 0)
        else:
            titles.append(str(item))
            pages.append(0)
    top = _discover_top_level_scheme(titles, pages)
    scheme = _discover_numbering_scheme(titles)
    return {
        "top_family": top["family"] if top else None,
        "top": top,
        "scheme": scheme or {},
    }


def _token_matches_top_family(token: str, top_family: str, top: dict | None) -> bool:
    """Whether a numbering token carries the confirmed top-level style.

    For the ``chapter`` family only the confirmed top sub-level (篇 or 章,
    per ``chapter_rank``) counts — 节 is a sub-level, not top-level.
    """
    fam = _numbering_family(token)
    if top_family == "chapter":
        rank = (top or {}).get("chapter_rank") or {}
        if not rank:
            return fam == "chapter"
        return rank.get(token.strip()[-1], 99) == 1
    return fam == top_family


def _toc_level_fallback(title: str) -> int:
    """Per-title book-style depth, used only when the model has no answer.

    Canonical front/back matter is handled by resolve_toc_level() before this
    is reached, so it is intentionally NOT listed here.
    """
    if re.search(r"第[一二三四五六七八九十百千\d]+篇", title):
        return 1
    if re.search(r"第[一二三四五六七八九十百千\d]+章", title):
        return 2
    if re.match(r"\d+\.\d+\.\d+", title):
        return 4
    if re.match(r"\d+\.\d+", title):
        return 3
    if re.match(r"\d+[.\)、．]", title):
        return 2
    if re.match(r"[一二三四五六七八九十]+[、．]", title):
        return 2
    if re.match(r"\d+", title):
        return 2
    return 1


def resolve_toc_level(title: str, model: dict | None = None) -> int:
    """Resolve a title to a 1-based TOC level using the confirmed model.

    Top-down: canonical top-level sections first (typicality), then the
    confirmed numbering scheme, then dotted depth, then a top-family match,
    then a per-title fallback.  When *model* is None the per-title fallback
    alone is used (legacy behaviour).
    """
    t = (title or "").strip()
    if not t:
        return 1
    # 1. Canonical top-level front/back matter → 1 (top by typicality).
    if _is_top_level_section(t):
        return 1
    model = model or {}
    scheme = model.get("scheme") or {}
    top_family = model.get("top_family")
    top = model.get("top")
    m = _GENERIC_NUMBERING_RE.match(t)
    if m:
        token = m.group()
        # 2. Confirmed scheme (top-down discovery).
        if token in scheme:
            return scheme[token]
        fam = _numbering_family(token)
        # 3. Dotted: depth by component count, anchored to the top level.
        if fam == "dotted":
            return token.count(".") + 1
        # 4. Matches the confirmed top-level family → 1.
        if top_family and _token_matches_top_family(token, top_family, top):
            return 1
    # 5. Per-title fallback (book-style defaults).
    return _toc_level_fallback(t)


def _extract_numbering(title: str) -> tuple[str | None, str | None]:
    """Extract numbering prefix and type from a TOC title.

    Returns (prefix, structure_signature) or (None, None).
    This is used to populate the ``numbering`` / ``numbering_type``
    fields on each TOC entry.  The depth is derived later via
    :func:`_discover_numbering_scheme`.
    """
    m = _GENERIC_NUMBERING_RE.match(title)
    if m:
        return m.group(), _structure_signature(m.group())
    return None, None


def _infer_levels_from_spatial(entries: list[dict]) -> list[int] | None:
    """Infer hierarchy levels from spatial layout signals.

    Uses three relative signals derived from normalised bboxes:
    1. **Indent** (x0): left-edge position → deeper indent = deeper level.
    2. **Char height** (y1 - y0): relative font size → larger = higher level.
    3. **Line gap** (Δy0): spacing between entries → large gap before
       indent-reset suggests a chapter / section boundary.

    Returns a list of 1-based depths aligned with *entries*, or None
    when spatial data is insufficient (falls back to text-based inference).

    All values are relative — no absolute pixel / font conversions needed
    because bboxes are already normalised to [0, 1].
    """
    n = len(entries)
    if n < 3:
        return None  # Too few entries for clustering

    # Only use entries from single-line blocks — when a block contains
    # multiple TOC lines they all share the same block-level bbox, so
    # per-line indent is meaningless.
    single_entries = [e for e in entries if e.get("_single_line", False)]
    if len(single_entries) < 3:
        return None

    # Build a mapping from original index to spatial-relevant index.
    # We assign levels to ALL entries, but only single-line entries
    # contribute to the clustering.
    single_indices = {id(e): i for i, e in enumerate(single_entries)}

    # ── 1. Collect spatial features ──────────────────────────
    # Use only single-line entries for clustering.
    x0s: list[float] = []
    char_heights: list[float] = []
    gaps: list[float] = []

    for i, e in enumerate(single_entries):
        x0 = e.get("_x0", 0)
        y0 = e.get("_y0", 0)
        y1 = e.get("_y1", 0)
        x0s.append(x0)
        char_heights.append(y1 - y0 if y1 > y0 else 0)
        if i > 0:
            prev_y0 = single_entries[i - 1].get("_y0", 0)
            gaps.append(max(y0 - prev_y0, 0))
        else:
            gaps.append(0)

    # Filter out zero-height entries (no useful bbox)
    valid_heights = [h for h in char_heights if h > 0]
    if len(valid_heights) < 3:
        return None

    # ── 2. Indent clustering ────────────────────────────────
    # Normalised bboxes are in [0, 1]; typical indent steps are
    # 0.03–0.05 (3–5 % of page width).
    unique_x0 = sorted(set(x0s))
    if len(unique_x0) <= 1:
        return None

    x0_span = unique_x0[-1] - unique_x0[0]
    _MIN_INDENT_SPAN = 0.010  # 1 % of page width
    if x0_span < _MIN_INDENT_SPAN:
        return None

    # Assign indent levels.  When there are only a few distinct
    # x0 values they almost certainly represent discrete indent
    # steps → assign sequential depths.  When there are many
    # distinct values (OCR jitter) try gap-based clustering.
    _MAX_DIRECT_LEVELS = 5
    if len(unique_x0) <= _MAX_DIRECT_LEVELS:
        # Direct mapping: sorted order → depth
        indent_level: dict[float, int] = {
            x0: depth for depth, x0 in enumerate(unique_x0, start=1)
        }
    else:
        # Many distinct x0 values (OCR jitter).  Use quantile
        # binning — typically 4 levels for Chinese tech books
        # (篇/章/节/小节).  Fewer bins when data is sparse.
        n_bins = min(4, max(len(unique_x0) // 8, 2))
        bin_edges: list[float] = []
        for k in range(1, n_bins):
            idx = int(len(unique_x0) * k / n_bins)
            bin_edges.append(unique_x0[min(idx, len(unique_x0) - 1)])

        indent_level = {}
        for x0_val in unique_x0:
            depth = 1
            for edge in bin_edges:
                if x0_val >= edge:
                    depth += 1
            indent_level[x0_val] = depth

    # ── 3. Char-height signal ────────────────────────────────
    median_height = sorted(valid_heights)[len(valid_heights) // 2]

    # ── 4. Line-gap signal ───────────────────────────────────
    nonzero_gaps = [g for g in gaps if g > 0]
    median_gap = sorted(nonzero_gaps)[len(nonzero_gaps) // 2] if nonzero_gaps else 0

    # ── 5. Assign final levels ───────────────────────────────
    # For single-line entries: use spatial cluster level.
    # For multi-line entries: use level of nearest single-line entry
    # with matching text pattern, or default to level 1.
    levels: list[int] = []
    # First, assign levels for single entries
    single_levels: dict[int, int] = {}  # id(e) → spatial level
    for i, e in enumerate(single_entries):
        x0 = x0s[i]
        base = indent_level.get(x0, 1)
        ch = char_heights[i]
        if ch > 0 and median_height > 0 and ch < median_height * 0.6:
            base = min(base + 1, max(indent_level.values()))
        single_levels[id(e)] = base

    # Now assign to ALL entries
    for e in entries:
        if id(e) in single_levels:
            levels.append(single_levels[id(e)])
        else:
            # Multi-line entry: use the level of the nearest preceding
            # single-line entry with a similar text pattern, or default.
            levels.append(1)  # conservative default

    return levels


def _fuse_spatial_and_text_levels(
    entries: list[dict],
    spatial_levels: list[int],
) -> list[dict]:
    """Merge spatial and text-based level assignments.

    Only applies to entries that do NOT already have a level from
    numbering (``level_source == "numbering"``).  Spatial wins over
    text when they differ; otherwise ``level_source`` is ``"both"``.
    """
    for i, e in enumerate(entries):
        # Skip entries already resolved by numbering.
        if e.get("level_source") == "numbering":
            continue

        text_level = e.get("level", 1)
        spat_level = spatial_levels[i] if i < len(spatial_levels) else text_level

        if spat_level != text_level:
            e["level"] = spat_level
            e["level_source"] = "spatial"
        else:
            e["level"] = text_level
            e["level_source"] = "both"

    return entries


def _infer_levels_from_context(entries: list[dict]) -> None:
    """Infer levels for unnumbered entries from their neighbours.

    Entries without numbering (``"概述"``, ``"前言"``, ``"参考文献"``
    etc.) adopt the level of the nearest numbered entry.  Only applied
    when the current source is weak (``"text"`` or unset).

    Mutates *entries* in-place.
    """
    n = len(entries)
    for i, e in enumerate(entries):
        if e.get("numbering") is not None:
            continue
        src = e.get("level_source", "")
        if src in ("numbering", "spatial"):
            continue  # Already confident

        # Well-known unnumbered TOP-LEVEL sections (GB/T 1.1 front/back
        # matter): 附录 A, 前言, 编制说明, 参考文献, ...  These are top
        # level by typicality regardless of their numbered neighbours.
        # Uses the shared TOP_LEVEL_UNNUMBERED_RE so the body-promotion path
        # (get_json_tree) assigns the same level.
        title = e.get("title", "")
        if _is_top_level_section(title):
            e["level"] = 1
            e["level_source"] = "context"
            continue

        # Find nearest numbered neighbour on each side.
        left_level = None
        for j in range(i - 1, -1, -1):
            if entries[j].get("numbering") is not None:
                left_level = entries[j]["level"]
                break

        right_level = None
        for j in range(i + 1, n):
            if entries[j].get("numbering") is not None:
                right_level = entries[j]["level"]
                break

        if left_level is not None and right_level is not None:
            # Both sides agree → adopt; disagree → deeper (conservative).
            e["level"] = left_level if left_level == right_level else max(left_level, right_level)
        elif left_level is not None:
            e["level"] = left_level
        elif right_level is not None:
            e["level"] = right_level
        # else: isolated unnumbered entry, keep current level

        if left_level is not None or right_level is not None:
            e["level_source"] = "context"


def _score_toc_entries(entries: list[dict]) -> None:
    """Assign confidence scores to TOC entries.

    Each entry gets a ``confidence`` (0.0–1.0) and ``reliable`` (bool)
    based on multiple quality signals.  Mutates *entries* in-place.

    Signals (equal weight):
    - **numbering**: entry has a recognised numbering prefix (0 or 1).
    - **continuity**: relationship with the previous entry's numbering.
    - **page_order**: target pages are non-decreasing.
    - **title_quality**: title is ≥ 4 characters or a known short heading.
    """
    for i, e in enumerate(entries):
        score = 0.0
        n_signals = 0

        # 1. Has numbering
        if e.get("numbering") is not None:
            score += 1.0
        n_signals += 1

        # 2. Numbering relationship with previous entry
        if i > 0:
            prev_num = entries[i - 1].get("numbering")
            cur_num = e.get("numbering")
            if prev_num is not None and cur_num is not None:
                score += 0.8  # both numbered — strong signal
            elif prev_num is None and cur_num is None:
                score += 0.5  # both unnumbered — neutral
            else:
                score += 0.3  # transition (numbered↔unnumbered) — normal
            n_signals += 1

        # 3. Page monotonicity (skipped across a roman/arabic page-system
        # boundary, where the two sequences are independent)
        if i > 0:
            prev_page = entries[i - 1].get("page", 0)
            cur_page = e.get("page", 0)
            page_reliable = e.get("page_reliable", True)
            same_system = (e.get("page_system") == entries[i - 1].get("page_system"))
            if cur_page > 0 and prev_page > 0 and page_reliable and same_system:
                score += 1.0 if cur_page >= prev_page else 0.0
                n_signals += 1

        # 4. Title quality (short known headings are OK)
        title = e.get("title", "")
        if len(title) >= 4 or _is_toc_title_line(title):
            score += 1.0
        n_signals += 1

        conf = round(score / max(n_signals, 1), 3)
        e["confidence"] = conf
        e["reliable"] = conf >= 0.5


def _infer_level_from_title(title: str) -> int:
    """Infer the 1-based hierarchy level from a title's numbering pattern.

    Delegates to :func:`_toc_level_fallback` so the TOC-extraction path and
    :func:`resolve_toc_level` share ONE book-style scale (1-based):
        "第1篇 液压技术基础" → 1   (篇)
        "第1章 液压理论"     → 2   (章)
        "1.1 流体力学"       → 3   (X.X)
        "1.1.1 静力学"       → 4   (X.X.X)
        "1. 概述"            → 2   (number + delimiter)
    The legacy 3-7 scale this used to return was inconsistent with every
    other level producer (numbering scheme / spatial / context / VLM) and
    leaked into ``toc.entries[].level`` and the level-correction map.
    """
    return _toc_level_fallback(title)


# ═══════════════════════════════════════════════════════════════
#  Reference (Bibliography) Entry Extraction
# ═══════════════════════════════════════════════════════════════
#
#  Patterned after TOC entry extraction (extract_toc_entries_from_blocks)
#  with the same three-pass structure: collect → absorb → parse.
#
#  Reference entries follow GB/T 7714 format (Chinese) or APA/MLA (English):
#    [1] 作者1，作者2．题名[J]．刊名，年份，卷(期)：起止页码．
#    [2] Author A, Author B. Title[J]. Journal, Year, Vol(No): Pages.
#  where [J]=journal, [M]=monograph, [C]=conference, [D]=dissertation,
#        [EB/OL]=electronic, [N]=newspaper, [P]=patent, [S]=standard, [R]=report

# ── Reference regex constants ──────────────────────────────────

# New reference entry start: "[1]" or "1." at line beginning
_REF_ENTRY_START = re.compile(r"^\[\d+\]")
_REF_ENTRY_START_LOOSE = re.compile(r"^\d+\.\s")  # fallback: "1. Author..."

# Extract citation number: "[1]" → "1"
_REF_ID_PATTERN = re.compile(r"^\[(\d+)\]")

# Literature type tag: [J], [M], [C], [D], [EB/OL], [N], [P], [S], [R]
_REF_TYPE_PATTERN = re.compile(
    r"\[([A-Z]{1,3}(?:/[A-Z]{2})?)\]"
)

# Separator between author/title/source segments in Chinese refs
# Chinese refs use "．" (full-width dot), English use ". "
_REF_SEGMENT_SEP = re.compile(r"[.．](?:\s+|$)")

# Year extraction: standalone 4-digit year (heuristic: 1900-2099)
_REF_YEAR_PATTERN = re.compile(r"\b((?:19|20)\d{2})\b")

# Page range: "100-110", "100–110", "100—110"
_REF_PAGES_PATTERN = re.compile(r"(\d+[-–—]\d+)")

# Volume/Issue: "35(2)" or "Vol.35, No.2"
_REF_VOL_ISSUE_PATTERN = re.compile(r"(\d+)\s*\(\s*(\d+)\s*\)")

# DOI
_REF_DOI_PATTERN = re.compile(r"(?:DOI|doi)[:=\s]*([^\s,;]+)")

# URL
_REF_URL_PATTERN = re.compile(r"(https?://[^\s,;，；]+)")

# Publisher + location: "北京：机械工业出版社" or "New York: Springer"
_REF_PUBLISHER_PATTERN = re.compile(
    r"([^\s:：]+)[：:]\s*([\u4e00-\u9fffA-Za-z&]{2,}(?:出版社|Press|Publishing|Springer|Elsevier|Wiley|IEEE|ACM))"
)


def _is_ref_entry_start(line: str) -> bool:
    """Check if a line starts a new reference entry."""
    return bool(_REF_ENTRY_START.match(line)) or bool(
        _REF_ENTRY_START_LOOSE.match(line)
    )


def _line_ends_ref(text: str) -> bool:
    """Heuristic: a reference entry line is likely complete.

    A reference entry is considered complete when it ends with:
    - A period/full stop `.` or `．` (after page numbers or publisher)
    - A year followed by period (most common ending pattern)
    """
    text = text.strip()
    if not text:
        return True
    if text[-1] in (".", "．", "。", "）", ")"):
        return True
    # Ends with year+period: "2023." or "2023．"
    if re.search(r"\d{4}[.．]$", text):
        return True
    return False


def _parse_reference_entry(raw_text: str) -> dict:
    """Parse a single GB/T 7714 or APA reference entry into structured fields.

    Args:
        raw_text: Full reference text, e.g.
            "[1] 许仰曾．现代液压气动手册[M]．北京：机械工业出版社，2023．"

    Returns:
        Dict with fields: id, raw_text, authors, title, ref_type,
        journal_or_publisher, year, volume, issue, pages, doi, url.
        Fields are None when not extractable.
    """
    result: dict = {
        "id": None,
        "raw_text": raw_text.strip(),
        "authors": None,
        "title": None,
        "ref_type": None,
        "journal_or_publisher": None,
        "year": None,
        "volume": None,
        "issue": None,
        "pages": None,
        "doi": None,
        "url": None,
    }

    text = raw_text.strip()
    if not text:
        return result

    # 1. Extract citation number [N]
    m_id = _REF_ID_PATTERN.match(text)
    if m_id:
        try:
            result["id"] = int(m_id.group(1))
        except ValueError:
            pass
        text = text[m_id.end():].strip()

    # 2. Extract DOI and URL early (they can appear anywhere)
    m_doi = _REF_DOI_PATTERN.search(raw_text)
    if m_doi:
        result["doi"] = m_doi.group(1).rstrip(".")
    m_url = _REF_URL_PATTERN.search(raw_text)
    if m_url:
        result["url"] = m_url.group(1)

    # 3. Find literature type tag position
    #    [J], [M], [C], [D], [EB/OL], [N], [P], [S], [R]
    m_type = _REF_TYPE_PATTERN.search(text)
    type_tag_end = m_type.end() if m_type else -1
    if m_type:
        result["ref_type"] = m_type.group(1)

    # 4. Split text around the type tag [J]/[M]/etc.
    #    Format:  authors．title[J]．source_info
    #    The last "．" before [J] separates authors from title.
    if m_type:
        before_type = text[:m_type.start()]
        after_type = text[type_tag_end:].lstrip(".． ").strip()
    else:
        before_type = text
        after_type = ""

    # ── Extract authors and title from before_type ──
    # Strategy: find the LAST occurrence of ．or . that splits authors from title.
    # Authors typically contain Chinese/English names joined by ， or ,
    # Title is the segment immediately before [J]/[M]/etc.
    if before_type:
        # Find the last segment separator before the type tag.
        # Chinese:  "作者1，作者2．标题"    (fullwidth dot, U+FF0E)
        # Chinese:  "作者1，作者2.标题"     (ASCII dot, no space)
        # English:  "Author1, Author2. Title" (ASCII dot + space)
        # Strategy: find the LAST occurrence of any dot (．or . or . )
        # that is followed by a non-punctuation character.
        last_dot = -1
        # Pattern: a dot (U+FF0E or ASCII) followed by a non-punctuation
        # We use a combined character class that matches both dot forms
        for m_sep in re.finditer(r"[.．]\s*", before_type):
            end_pos = m_sep.end()
            if end_pos < len(before_type):
                # Check: the character after the dot+space is a meaningful start
                after_char = before_type[end_pos] if end_pos < len(before_type) else ""
                # Accept if followed by Chinese char, letter, or digit (not another punct)
                if re.match(r"[\u4e00-\u9fffA-Za-z0-9]", after_char):
                    last_dot = max(last_dot, end_pos)
            elif end_pos == len(before_type):
                # Dot at end — this is the closing of the authors section
                last_dot = max(last_dot, end_pos)

        if last_dot > 0:
            result["authors"] = before_type[:last_dot].rstrip(".． ").strip()
            result["title"] = before_type[last_dot:].strip()
        else:
            # No clear split: if has commas (authors), treat whole as authors
            if "，" in before_type or "," in before_type:
                result["authors"] = before_type.strip()
            else:
                result["title"] = before_type.strip()

    # ── Extract source info from after_type ──
    #    Format: journal/publisher, year, vol(issue): pages．
    #    or:      publisher_location：publisher，year．
    if after_type:
        _parse_source_info(after_type, result)

    # Fallback: parse source from full text if after_type failed
    if result["year"] is None and result["journal_or_publisher"] is None:
        _parse_source_info(text, result)

    return result


def _parse_source_info(source_text: str, result: dict) -> None:
    """Parse journal/publisher, year, volume, issue, pages from source text.

    Mutates *result* in-place (fills year, volume, issue, pages,
    journal_or_publisher).
    """
    if not source_text:
        return

    # Extract year (standalone 4-digit, 19xx-20xx)
    years = _REF_YEAR_PATTERN.findall(source_text)
    if years:
        result["year"] = years[-1]

    # Extract volume/issue: "56(2)" or "Vol.56, No.2"
    m_vi = _REF_VOL_ISSUE_PATTERN.search(source_text)
    if m_vi:
        result["volume"] = m_vi.group(1)
        result["issue"] = m_vi.group(2)

    # Extract pages: "100-110" or "100–110" or "100—110"
    m_pages = _REF_PAGES_PATTERN.search(source_text)
    if m_pages:
        result["pages"] = m_pages.group(1)

    # Extract journal or publisher from source text
    # Priority: explicit "出版社" / "Press" pattern
    m_pub = _REF_PUBLISHER_PATTERN.search(source_text)
    if m_pub:
        result["journal_or_publisher"] = m_pub.group(2)
        return

    # For journal articles: journal name is before the year
    # Strip known trailing info (year, vol, pages)
    journal_candidate = source_text
    if result["year"]:
        journal_candidate = journal_candidate.split(result["year"])[0]
    # Remove vol(issue) patterns
    journal_candidate = re.sub(r"\d+\s*\(\s*\d+\s*\)", "", journal_candidate)
    # Remove page ranges
    journal_candidate = re.sub(r"\d+[-–—]\d+", "", journal_candidate)
    # Remove trailing separators
    journal_candidate = journal_candidate.strip().rstrip("，,．.:：;； ")
    if journal_candidate and len(journal_candidate) >= 3:
        result["journal_or_publisher"] = journal_candidate


def extract_reference_entries_from_blocks(
    blocks: list[dict],
) -> list[dict]:
    """Extract structured reference entries from blocks on reference pages.

    Three-pass processing (mirrors ``extract_toc_entries_from_blocks``):

    **Pass 1 — Collect**: Gather all text lines from blocks whose
    ``page_type == "reference"``, in reading order.

    **Pass 2 — Continuation absorb**: OCR often splits one reference
    entry across multiple blocks. Lines that do NOT start a new entry
    (no ``[N]`` prefix) and whose predecessor is not yet complete
    are absorbed into the previous line.

    **Pass 3 — Parse**: Each complete reference string is parsed by
    :func:`_parse_reference_entry` into structured fields.

    Args:
        blocks: List of blocks (must have ``page_type`` field set via
                ``annotate_blocks_with_page_type``).

    Returns:
        List of reference entries, each with id, raw_text, authors,
        title, ref_type, journal_or_publisher, year, volume, issue,
        pages, doi, url, page, block_index.
    """
    # Pass 1: collect all text lines from reference pages
    raw_lines: list[tuple[str, int, int, list[float]]] = []
    for block in blocks:
        if block.get("page_type") != PAGE_TYPE_REFERENCE:
            continue
        btype = block.get("type", "text")
        if btype in ("image", "table", "page_number", "header", "footer"):
            continue
        content = str(block.get("content", "")).strip()
        if not content:
            continue
        block_id = block.get("id", -1)
        block_page = block.get("page", 0)
        block_bbox = block.get("bbox", [0, 0, 0, 0])
        for line in content.split("\n"):
            line = line.strip()
            if line:
                raw_lines.append((line, block_id, block_page, list(block_bbox)))

    # Pass 2: continuation absorb
    merged: list[tuple[str, list[int], int, list[float]]] = []
    for line, bid, pg, bbox in raw_lines:
        if (
            merged
            and not _is_ref_entry_start(line)
            and not _line_ends_ref(merged[-1][0])
        ):
            prev_text, prev_bids, prev_pg, prev_bbox = merged[-1]
            merged[-1] = (
                prev_text + " " + line,
                prev_bids + [bid],
                prev_pg,
                prev_bbox,
            )
        else:
            merged.append((line, [bid], pg, bbox))

    # Pass 3: parse each merged line
    entries = []
    for text, block_index, page, bbox in merged:
        if len(text) < 4:
            continue
        entry = _parse_reference_entry(text)
        entry["page"] = page
        entry["block_index"] = block_index
        entries.append(entry)

    # ── Post-validation ──────────────────────────────────────
    # Filter entries that are clearly not references:
    # 1. Section headers ("参考文献", "References")
    # 2. Body text paragraphs mixed into reference pages (don't
    #    start with [N] and don't contain a type tag like [J]/[M])
    _REF_HEADER_PATTERNS = [
        re.compile(r"^\s*参\s*考\s*文\s*献\s*$"),
        re.compile(r"^\s*References?\s*$", re.IGNORECASE),
    ]

    def _looks_like_reference(entry: dict) -> bool:
        """Check if an extracted entry actually looks like a reference."""
        raw = entry.get("raw_text", "").strip()
        # Must not be a section header
        if any(p.match(raw) for p in _REF_HEADER_PATTERNS):
            return False
        # A valid reference should either:
        #   a) Start with [N] or N. (numbered reference)
        #   b) Have a literature type tag [J]/[M]/[C]/etc.
        #   c) Have been absorbed from a previous entry (continuation)
        if _REF_ENTRY_START.match(raw) or _REF_ENTRY_START_LOOSE.match(raw):
            return True
        if _REF_TYPE_PATTERN.search(raw):
            return True
        # Check if it looks like a continuation: has year + pages pattern
        if _REF_YEAR_PATTERN.search(raw) and (
            _REF_PAGES_PATTERN.search(raw)
            or _REF_VOL_ISSUE_PATTERN.search(raw)
            or _REF_PUBLISHER_PATTERN.search(raw)
        ):
            return True
        # Has explicit citation markers
        if "．" in raw and _REF_YEAR_PATTERN.search(raw):
            return True
        return False

    entries = [e for e in entries if _looks_like_reference(e)]

    # ── Sort by (page, ref_id) ───────────────────────────────
    # Reference numbering restarts per chapter in Chinese technical
    # books.  Sort by page first (document order), then by ref_id
    # within the same page group.
    entries.sort(key=lambda e: (
        e.get("page", 0),
        e.get("id") if e.get("id") is not None else 0,
    ))

    return entries
