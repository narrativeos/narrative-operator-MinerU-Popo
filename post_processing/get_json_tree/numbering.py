"""numbering — split from get_json_tree.py (docs/refactor_giant_files.md)."""

import re
from page_type_detect import detect_layout_orientation, _extract_clause_number, _make_clause_title, build_toc_level_model, resolve_toc_level, _is_top_level_section, _GENERIC_NUMBERING_RE, _token_matches_top_family


# ─── Unified numbering parsing ───

# Calendar tails: a 日/月/年 unit directly after the digit run (not glued
# into a word such as 日光灯/年猪/日月潭) marks a DATE, not a chapter number.
_CALENDAR_TAIL_RE = re.compile(r'\s*(?:日|月|年)(?![\u4e00-\u9fff])')
# Spaced digit runs ("2 0 1 8") are OCR year markers, not numbering.
_SPACED_DIGITS_RE = re.compile(r'\s*\d(?:\s+\d)+\s*$')
# R45 ② bisect switch: 第X章/篇 digit parse on/off.
_R45D_CHAP_PARSE = False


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
    # R45 ②: 第-prefixed chapter family (第X章/第X篇/…) — the digit run after
    # 第 IS the chapter number (docstring contract above), but the bare-digit
    # regex below never sees it because 第 anchors position 0.  Without this,
    # 章 9-17-style body headings get no numbering signal at all (s1 None)
    # and supplement matching treats them as unnumbered.  Chinese numerals
    # stay unparsed: the numbering string feeds dot-split continuity checks
    # that expect digits, and a 一/十 form would corrupt them.
    chap = re.match(r"第\s*([一二三四五六七八九十百千\d]+)\s*[篇章节部编卷]", normalized)
    if chap and chap.group(1).isdigit() and _R45D_CHAP_PARSE:
        return (chap.group(1), 1)
    match = re.match(r'(\d+(?:\.\d+)*)', normalized)
    if not match:
        return ('', 0)
    # Calendar guard: "8 日" / "12月26日" / "2018 年，…" are chronology
    # dates and spaced runs like "2 0 1 8" are year markers — neither is a
    # chapter number, and parsing them as one makes dates collide with real
    # chapter 8 and fall back to L1 when filtered at the linking stage.
    # The CJK negative lookahead keeps word-initial units ("1 日光灯",
    # "4 年猪养殖", "2.3 日月潭") numbered; 月份 forms stay parseable here
    # and are dropped by sequence/pattern rules instead.
    rest = normalized[match.end():]
    if _CALENDAR_TAIL_RE.match(rest) or _SPACED_DIGITS_RE.match(rest):
        return ('', 0)
    numbering = match.group(1)
    level = len(numbering.split('.'))
    return (numbering, level)


def _toc_numbering_depth(title: str, model: dict | None = None,
                         index: int | None = None) -> int:
    """Derive 1-based heading depth for a body title, anchored to the model.

    Thin wrapper over page_type_detect.resolve_toc_level() so the
    body-promotion path uses the SAME top-down level model as the
    TOC-extraction path (single source of truth).  *model* is the dict from
    build_toc_level_model(); when None the per-title book-style fallback is
    used.  *index* is the title's document-order position, forwarded to
    resolve_toc_level so a confirmed list-item depth (R45 (d)) is honoured
    when the caller walks entries in order.

    Canonical front/back matter is always level 1; the confirmed top-level
    numbering family is level 1; dotted "N.N" is level 2, "N.N.N" level 3,
    etc.  This makes flat "N title" GB-standard chapters anchor at level 1
    and keeps the part/chapter/section hierarchy consistent with the
    TOC-extraction path.
    """
    return resolve_toc_level(title, model, index)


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


def _extract_numbering(title: str) -> str:
    """Extract numbering prefix from title.
    
    Returns normalized numbering like '1.1.2' or empty string if no numbering.
    """
    numbering, _ = _parse_numbering(title)
    return numbering
