"""clause rules — split from page_type_detect.py (docs/refactor_giant_files.md)."""
from __future__ import annotations

import re

from .page_types import PAGE_TYPE_COPYRIGHT, PAGE_TYPE_TOC
from .toc_entries import _clean_math_artifacts
from .toc_lines import _detect_line_language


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
