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

ALL_PAGE_TYPES = [
    PAGE_TYPE_COVER,
    PAGE_TYPE_COPYRIGHT,
    PAGE_TYPE_PREFACE,
    PAGE_TYPE_TOC,
    PAGE_TYPE_BODY,
    PAGE_TYPE_APPENDIX,
    PAGE_TYPE_REFERENCE,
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
TOC_LINE_PATTERN = re.compile(
    r"(?:第[一二三四五六七八九十百千\d]+[篇章节部]|[\d]+(?:\.[\d]+)*|[IVXivx]+\.[ ]|[A-Z]\.(?!\d)|[a-z]\)(?:\s|$))\s*.*?(?:[……·]{1,}|\.{2,})\s*[\dIVXivx]+"
)

# English fallback: "Chapter 1 Introduction ..... 25" or "1.1 Overview ... 30"
TOC_LINE_PATTERN_EN = re.compile(
    r"(?:Chapter|Part|Section|Appendix)\s+\d+.*?\.{2,}\s*\d+",
    re.IGNORECASE,
)

# Body heading detection (fallback when TOC not found)
_BODY_HEADING_PATTERN = re.compile(
    r"第[一二三四五六七八九十百千\d]+[章]|Chapter\s+\d+|^\d+\.\d+\s"
)

# Matches standalone right-aligned page numbers (Arabic or Roman)
RIGHT_ALIGNED_NUMBER_PATTERN = re.compile(r"^[\dIVXivx]+$")

# TOC header patterns (page headers on TOC pages)
TOC_HEADER_PATTERN = re.compile(r"目\s*录")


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
    """Check if page has a TOC header block."""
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
    return False


def detect_toc_pages(
    blocks: list[dict],
    min_toc_lines: int = 3,
    min_consecutive: int = 2,
) -> list[TocRange]:
    """Detect TOC (table of contents) page ranges from document blocks.

    Uses multiple signals:
    1. TOC header blocks (containing "目 录")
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

    # Merge consecutive candidate pages into ranges
    if not candidate_pages:
        return []

    sorted_pages = sorted(candidate_pages)
    ranges: list[TocRange] = []
    range_start = sorted_pages[0]
    prev = sorted_pages[0]

    for page in sorted_pages[1:]:
        if page - prev > 1:
            # Gap > 1: end current range, start new one
            if prev - range_start + 1 >= min_consecutive:
                ranges.append(TocRange(start_page=range_start, end_page=prev))
            range_start = page
        prev = page

    # Don't forget the last range
    if prev - range_start + 1 >= min_consecutive:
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

    # Keep ranges with >= 20% of the top range's line count
    threshold = max(top_score * 0.2, 10)
    return [r for r, score in range_scores if score >= threshold]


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
TOC_PAGE_NUM_PATTERN = re.compile(r"(?:[……·]{1,}|\.{2,})\s*([\dIVXivx]+)\s*$")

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
        if (
            merged_lines
            and not _is_new_toc_line(_ln)
            and not _line_ends_with_page(merged_lines[-1][0])
        ):
            # Absorb into the unfinished previous line (keep its block_id/level/bbox/multi)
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
            # Also check if it's a TOC entry without dot leaders
            # (some TOC entries like ""第1篇 液压技术基础" have no page number)
            if _is_toc_title_line(line):
                level = block_level
                if level <= 0:
                    level = _infer_level_from_title(line)
                num, ntype = _extract_numbering(line)
                entry = {
                    "title": line,
                    "level": level,
                    "page": 0,
                    "block_id": block_id,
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
            "level": level,
            "page": target_page or 0,
            "block_id": block_id,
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

    # Validate page-number monotonicity (detect reversals / outliers)
    entries = _sanitize_page_numbers(entries)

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

    return entries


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


def _is_valid_toc_entry(title: str) -> bool:
    """Check if a TOC entry title is valid (not a garbage fragment).

    Filters out:
    - Very short titles (< 4 chars) — unless they are known
      unnumbered headings like "序", "概述".
    - Pure number/separator fragments like "393 8", "705 13"
    - Section-number-only entries like "1.1", "1.2.10" without any Chinese text
    """
    title = title.strip()
    if len(title) < 4 and not _is_toc_title_line(title):
        return False
    # Contains at least some Chinese characters or a meaningful word
    has_chinese = bool(re.search(r'[\u4e00-\u9fff]', title))
    has_alpha = bool(re.search(r'[a-zA-Z]{2,}', title))
    if not has_chinese and not has_alpha:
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
    )


# Line-tail page number: ellipsis/middle-dot 1+ or ASCII dot 2+, then digits to EOL.
# NOTE: must NOT reuse TOC_PAGE_NUM_PATTERN — its char class includes ASCII '.'
# which would misjudge "5.4" as already having a page number.
_LEADER_TAIL_PATTERN = re.compile(r"(?:[……·]{1,}|\.{2,})\s*[\dIVXivx]+\s*$")


def _line_ends_with_page(line: str) -> bool:
    """Whether the line already ends with a page number."""
    return bool(_LEADER_TAIL_PATTERN.search(line))


def _is_toc_title_line(text: str) -> bool:
    """Check if a line looks like a TOC title entry (without page number).

    Matches numbered patterns (第1章, 1.1) and common unnumbered
    headings that frequently appear on Chinese book TOC pages
    (概述, 前言, 参考文献, 序, etc.).
    """
    # Numbered patterns
    if re.match(r"第[一二三四五六七八九十百千\d]+[篇章节部]", text):
        return True
    if re.match(r"[\d]+(?:\.[\d]+)*\s+\S", text):
        return True
    # Common unnumbered headings
    _UNNUMBERED_HEADINGS = (
        r"^(概述|前言|序言|Foreword|Preface|后记|跋|"
        r"索引|Index|附录|Appendix|参考文献|References|"
        r"目录|Contents|致谢|Acknowledgments)$"
    )
    return bool(re.match(_UNNUMBERED_HEADINGS, text))


def _extract_target_page(text: str) -> int | None:
    """Extract the target page number from a TOC entry text."""
    m = TOC_PAGE_NUM_PATTERN.search(text)
    if m:
        num_str = m.group(1)
        try:
            return int(num_str)
        except ValueError:
            # Roman numeral
            return _roman_to_int(num_str)
    return None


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
    """Remove page number suffix and dot leaders from TOC entry text.

    "第1章 液压理论 …… 25" → "第1章 液压理论"
    """
    # Remove trailing page number
    cleaned = TOC_PAGE_NUM_PATTERN.sub("", text)
    # Remove trailing dots/dots leaders
    cleaned = re.sub(r"[……\.·]+\s*$", "", cleaned)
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

    # Parenthesized: (1) / (a) / (i)
    m = re.match(r"^[（(](\d+|[A-Za-z]+|[IVXivx]+)[）)]$", token)
    if m:
        inner = m.group(1)
        if inner.isdigit():
            return "p:n"
        elif re.match(r"^[IVXivx]+$", inner, re.IGNORECASE):
            return "p:r"
        else:
            return "p:l"

    # Chinese numbered: 一、
    if re.match(r"^[一二三四五六七八九十]+[、．]$", token):
        return "n:c"

    return f"?:{token[:6]}"


def _discover_numbering_scheme(
    titles: list[str],
) -> dict[str, int] | None:
    """Auto-discover numbering hierarchy from a set of TOC titles.

    1. Extract numbering tokens from every title.
    2. Group tokens by structure signature.
    3. Assign depth: more complex / nested structures → deeper.

    Returns ``{token_prefix → depth}`` or None when the numbering
    scheme cannot be determined (e.g. no numbered titles at all).

    Works for any numbering style — dotted, Chinese, Roman, lettered,
    parenthesized, or mixed.
    """
    # Extract (token, signature) pairs
    pairs: list[tuple[str, str]] = []
    for title in titles:
        m = _GENERIC_NUMBERING_RE.match(title)
        if m:
            token = m.group()
            sig = _structure_signature(token)
            pairs.append((token, sig))

    if len(pairs) < 3:
        return None

    # Unique signatures in order of increasing complexity.
    # We use the order in which signatures first appear in the
    # document — this naturally captures the hierarchy.
    seen: dict[str, int] = {}
    order: list[str] = []
    for _, sig in pairs:
        if sig not in seen:
            seen[sig] = len(order)
            order.append(sig)

    if len(order) < 2:
        return None  # Only one structure type → no hierarchy to discover

    # Map each token to its depth (1-based, by appearance order).
    scheme: dict[str, int] = {}
    for token, sig in pairs:
        scheme[token] = seen[sig] + 1

    return scheme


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

        # 3. Page monotonicity
        if i > 0:
            prev_page = entries[i - 1].get("page", 0)
            cur_page = e.get("page", 0)
            page_reliable = e.get("page_reliable", True)
            if cur_page > 0 and prev_page > 0 and page_reliable:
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
    """Infer hierarchy level from title numbering pattern.

    "第1篇 液压技术基础" → level 3 (篇)
    "第1章 液压理论" → level 4 (章)
    "1.1 流体力学" → level 5 (节)
    "1.1.1 静力学" → level 6 (小节)
    "1. 概述" → level 7
    """
    # 篇
    if re.search(r"第[一二三四五六七八九十百千\d]+篇", title):
        return 3
    # 章
    if re.search(r"第[一二三四五六七八九十百千\d]+章", title):
        return 4
    # X.X.X 三级编号
    if re.match(r"\d+\.\d+\.\d+", title):
        return 6
    # X.X 二级编号
    if re.match(r"\d+\.\d+", title):
        return 5
    # X. 编号
    if re.match(r"\d+[\.\)、．]", title):
        return 7
    # 数字开头
    if re.match(r"\d+", title):
        return 6
    return 3  # default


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
        pages, doi, url, page, block_ids.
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
    for text, block_ids, page, bbox in merged:
        if len(text) < 4:
            continue
        entry = _parse_reference_entry(text)
        entry["page"] = page
        entry["block_ids"] = block_ids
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
