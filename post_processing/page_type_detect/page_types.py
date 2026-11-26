"""page types — split from page_type_detect.py (docs/refactor_giant_files.md)."""
from __future__ import annotations

import re
from dataclasses import dataclass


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


# Body heading detection (fallback when TOC not found)
_BODY_HEADING_PATTERN = re.compile(
    r"第[一二三四五六七八九十百千\d]+[章编卷]|Chapter\s+\d+|^\d+\.\d+\s"
)


def _group_blocks_by_page(blocks: list[dict]) -> dict[int, list[dict]]:
    """Group normalized blocks by page number (1-based)."""
    pages: dict[int, list[dict]] = {}
    for block in blocks:
        page = block.get("page", 0)
        if page not in pages:
            pages[page] = []
        pages[page].append(block)
    return pages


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
        toc_ranges = _detect_toc_pages_lazy(blocks)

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


# Section number prefix pattern (e.g., "第1章 ", "3.2 ", "Chapter 5 ")
_SECTION_PREFIX = re.compile(
    r"^(?:第[一二三四五六七八九十百千\d]+[篇章节部编卷]|[\d]+(?:\.[\d]+)*)\s"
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


def _detect_toc_pages_lazy(*args, **kwargs):
    # Lazy import breaks the page_types <-> toc_pages import cycle
    # (detect_page_types needs detect_toc_pages; toc_pages needs the constants).
    from .toc_pages import detect_toc_pages
    return detect_toc_pages(*args, **kwargs)

