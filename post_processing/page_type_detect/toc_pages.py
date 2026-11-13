"""toc pages — split from page_type_detect.py (docs/refactor_giant_files.md)."""
from __future__ import annotations

import re

from .page_types import PAGE_TYPE_BODY, PAGE_TYPE_TOC, TocRange, _group_blocks_by_page
from .toc_lines import _count_toc_lines


# Appendix heading prefix ("附录 D", "附 录 A", "Appendix B").  Used to rejoin
# appendix TOC lines that OCR split across lines when the title part starts
# with a digit (e.g. "附录 D（资料性）" + "35 kV 及以下… …… 46"): the digit-
# leading second line would otherwise be treated as a brand-new numbered entry.
_APPENDIX_PREFIX_RE = re.compile(r"^(?:附\s*录|Appendix)\s*[A-Z0-9]", re.IGNORECASE)


# Matches standalone right-aligned page numbers (Arabic or Roman)
RIGHT_ALIGNED_NUMBER_PATTERN = re.compile(r"^[\dIVXivx]+$")


# TOC header patterns (page headers on TOC pages).
# GB/T 1.1 standard documents use "目 次" (not "目录") as the TOC title,
# so both variants plus the English "Contents" are recognised.
TOC_HEADER_PATTERN = re.compile(r"目\s*[录次]|Contents", re.IGNORECASE)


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
