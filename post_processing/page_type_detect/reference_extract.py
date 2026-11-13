"""reference extract — split from page_type_detect.py (docs/refactor_giant_files.md)."""
from __future__ import annotations

import re

from .page_types import PAGE_TYPE_REFERENCE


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
