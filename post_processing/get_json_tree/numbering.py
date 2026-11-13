"""numbering — split from get_json_tree.py (docs/refactor_giant_files.md)."""

import re
from page_type_detect import detect_layout_orientation, _extract_clause_number, _make_clause_title, build_toc_level_model, resolve_toc_level, _is_top_level_section, _GENERIC_NUMBERING_RE, _token_matches_top_family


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


def _extract_numbering(title: str) -> str:
    """Extract numbering prefix from title.
    
    Returns normalized numbering like '1.1.2' or empty string if no numbering.
    """
    numbering, _ = _parse_numbering(title)
    return numbering
