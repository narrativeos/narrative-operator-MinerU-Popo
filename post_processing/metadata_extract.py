"""Copyright page metadata extraction via regex patterns.

Extracts structured book-level metadata (ISBN, CIP, title, authors,
publisher, date, etc.) from text blocks on copyright pages.

Pure regex approach — no VLM needed. Chinese technical book CIP format
is standardized (GB/T 12451), making regex extraction reliable.

Usage:
    from post_processing.metadata_extract import extract_copyright_metadata
    metadata = extract_copyright_metadata(copyright_blocks)
"""

from __future__ import annotations

import re
from typing import Any

# ── Individual extractors ────────────────────────────────────────

# ISBN: "ISBN 978-7-111-74324-8" or "标准书号：ISBN 978-7-111-74324-8"
_ISBN_PATTERN = re.compile(r"ISBN\s*([\d]{3}-[\d]-[\d]{3}-[\d]{5}-[\d])")

# CIP 核字号: "中国国家版本馆 CIP 数据核字（2023）第 225853 号"
_CIP_NUMBER_PATTERN = re.compile(
    r"CIP\s*数据核字[（(]\s*(\d{4})\s*[）)]\s*第\s*([\d]+)\s*号"
)

# Copyright registration: "北京市版权局著作权合同登记 图字：01-2023-4239 号"
_COPYRIGHT_REG_PATTERN = re.compile(
    r"(?:版权局|著作权).*?(?:图字|登记号?)[：:\s]*([\d\-A-Za-z]+)\s*号"
)

# Price: "定价：435.00 元" / "定价: 435.00元"
_PRICE_PATTERN = re.compile(r"定价[：:]\s*([\d,.]+)\s*元")

# Edition / printing: "2024年4月第1版第1次印刷"
_EDITION_PATTERN = re.compile(
    r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*第\s*(\d+)\s*版\s*第\s*(\d+)\s*次印刷"
)

# Format: "169mm×239mm · 70.5 印张 · 2 插页 · 1449 千字"
_FORMAT_PATTERN = re.compile(
    r"(\d+)\s*mm\s*[×xX]\s*(\d+)\s*mm"
)
_FORMAT_EXTRA_PATTERN = re.compile(
    r"([\d,.]+)\s*印张.*?([\d]+)\s*插页.*?([\d,.]+)\s*千字"
)

# Publisher line: "机械工业出版社（北京市百万庄大街22号 邮政编码100037）"
_PUBLISHER_PATTERN = re.compile(
    r"([\u4e00-\u9fff]{2,}出版社)[（(]([^）)]+)[）)]"
)
# Fallback: just publisher name from CIP data line
_PUBLISHER_CIP_PATTERN = re.compile(r"—[^：:]*[：:]\s*([\u4e00-\u9fff]{2,}出版社)")

# Editors line: "策划编辑：雷云辉 责任编辑：雷云辉 王春雨"
_PLANNING_EDITOR_PATTERN = re.compile(r"策划编辑[：:]\s*(.+?)(?:\s+责任|\s*$)")
_RESPONSIBLE_EDITOR_PATTERN = re.compile(r"责任编辑[：:]\s*(.+?)(?:\s+责任|\s*$)")
# Proofreader / designer: "责任校对：樊钟英 王 延 李 杉 封面设计：鞠 杨"
# These may appear on the same line; use boundary-aware patterns.
_PROOFREADER_PATTERN = re.compile(r"责任校对[：:]\s*(.+?)(?:\s+封面设计|\s+责任|\s*$)")
_COVER_DESIGNER_PATTERN = re.compile(r"封面设计[：:]\s*(.+?)(?:\s+责任|\s*$)")
_PRINT_SUPERVISOR_PATTERN = re.compile(r"责任印制[：:]\s*(.+?)(?:\s+责任|\s*$)")

# Printer: "北京盛通印刷股份有限公司印刷"
_PRINTER_PATTERN = re.compile(r"([\u4e00-\u9fff]{2,}(?:印刷|印务)[\u4e00-\u9fff]*)印刷")

# ── CIP data line parser ─────────────────────────────────────────
# Standard Chinese CIP format (GB/T 12451):
#   正书名 . 卷次 / 第一作者，（国籍）第二作者（外文名）主编
#       . —出版地：出版社，出版日期
# Example:
#   现代液压气动手册 . 第 1 卷 / 许仰曾，（德）斯蒂芬·哈克（StefenHaack）主编
#       . —北京：机械工业出版社，2023.11

_CIP_DATA_PATTERN = re.compile(
    r"^(.+?)\s*\.\s*—\s*"     # ... title/authors ... . —
    r"([^：:]+)[：:]\s*"        # 出版地：出版社
    r"([^，,]+)[，,]\s*"        # 出版社，日期
    r"(\d{4}(?:\.\d{1,2})?)"   # 2023.11 or 2023
)

# Sub-patterns for the CIP title/author portion
_CIP_TITLE_VOL_PATTERN = re.compile(
    r"^(.+?)\s*\.\s*第\s*([\d一二三四五六七八九十]+)\s*[卷册]"
)
_CIP_AUTHORS_PATTERN = re.compile(
    r"/\s*(.+?)主编"
)


def _extract_isbn(text: str) -> str | None:
    """Extract ISBN from a block of text."""
    m = _ISBN_PATTERN.search(text)
    return m.group(1) if m else None


def _extract_cip_number(text: str) -> str | None:
    """Extract CIP data number, e.g. '2023-225853'."""
    m = _CIP_NUMBER_PATTERN.search(text)
    return f"{m.group(1)}-{m.group(2)}" if m else None


def _extract_copyright_reg(text: str) -> str | None:
    """Extract copyright registration number."""
    m = _COPYRIGHT_REG_PATTERN.search(text)
    return m.group(1) if m else None


def _extract_price(text: str) -> str | None:
    """Extract price, e.g. '435.00'."""
    m = _PRICE_PATTERN.search(text)
    return m.group(1) if m else None


def _extract_edition(text: str) -> dict[str, Any] | None:
    """Extract edition info: year, month, edition number, printing number."""
    m = _EDITION_PATTERN.search(text)
    if not m:
        return None
    return {
        "year": int(m.group(1)),
        "month": int(m.group(2)),
        "edition": int(m.group(3)),
        "printing": int(m.group(4)),
    }


def _extract_format(text: str) -> dict[str, Any] | None:
    """Extract physical format: width, height, sheets, plates, kilo-chars."""
    m = _FORMAT_PATTERN.search(text)
    if not m:
        return None
    result: dict[str, Any] = {
        "width_mm": int(m.group(1)),
        "height_mm": int(m.group(2)),
    }
    extra = _FORMAT_EXTRA_PATTERN.search(text)
    if extra:
        result["sheets"] = float(extra.group(1))
        result["plates"] = int(extra.group(2))
        result["kilo_chars"] = float(extra.group(3))
    return result


def _extract_publisher(text: str) -> dict[str, str] | None:
    """Extract publisher name and address."""
    m = _PUBLISHER_PATTERN.search(text)
    if m:
        return {"name": m.group(1), "address": m.group(2).strip()}
    return None


def _extract_publisher_from_cip(text: str) -> str | None:
    """Extract publisher name from CIP data line."""
    m = _PUBLISHER_CIP_PATTERN.search(text)
    return m.group(1) if m else None


def _extract_editors(text: str) -> dict[str, str]:
    """Extract editor roles. May capture multiple roles from one block."""
    editors: dict[str, str] = {}
    for key, pat in [
        ("planning_editor", _PLANNING_EDITOR_PATTERN),
        ("responsible_editor", _RESPONSIBLE_EDITOR_PATTERN),
        ("proofreader", _PROOFREADER_PATTERN),
        ("cover_designer", _COVER_DESIGNER_PATTERN),
        ("print_supervisor", _PRINT_SUPERVISOR_PATTERN),
    ]:
        m = pat.search(text)
        if m:
            val = m.group(1).strip()
            if val and key not in editors:
                editors[key] = val
    return editors


def _extract_printer(text: str) -> str | None:
    """Extract printer name."""
    m = _PRINTER_PATTERN.search(text)
    return m.group(1) if m else None


def _parse_cip_data_line(text: str) -> dict[str, Any]:
    """Parse the CIP data line into structured fields.

    Returns dict with: title, subtitle, authors, publisher, publication_date,
    optionally publisher_city.
    """
    result: dict[str, Any] = {}

    # Split at " . —" to get title+author portion and publisher+date portion
    m = _CIP_DATA_PATTERN.search(text)
    if not m:
        return result

    title_author_part = m.group(1).strip()
    city = m.group(2).strip()
    publisher_raw = m.group(3).strip()
    date_str = m.group(4).strip()

    # Publisher: prefer the one before the comma (in the CIP line it's:
    #   出版地：出版社，日期  → group(3) is the publisher part)
    result["publisher"] = publisher_raw
    result["publisher_city"] = city
    result["publication_date"] = date_str

    # Parse title/volume
    vol_m = _CIP_TITLE_VOL_PATTERN.match(title_author_part)
    if vol_m:
        result["title"] = vol_m.group(1).strip()
        result["volume"] = f"第{vol_m.group(2)}卷"
        remaining = title_author_part[vol_m.end():].strip()
        if remaining.startswith("."):
            remaining = remaining[1:].strip()
    else:
        # No volume marker — use the part before " / " as title
        if " / " in title_author_part:
            title_part = title_author_part.split(" / ", 1)[0].strip()
        else:
            title_part = title_author_part
        result["title"] = title_part
        remaining = title_author_part[len(title_part):].strip()
        if remaining.startswith("/"):
            remaining = remaining[1:].strip()

    # Parse authors from "作者1，（国籍）作者2（外文名）主编"
    auth_m = _CIP_AUTHORS_PATTERN.search(remaining if remaining else title_author_part)
    if auth_m:
        authors_str = auth_m.group(1).strip()
        # Split multiple authors by "，" but not inside （）
        authors = _split_authors(authors_str)
        result["authors"] = authors

    return result


def _split_authors(authors_str: str) -> list[str]:
    """Split author string into individual names.

    Handles patterns like:
        "许仰曾，（德）斯蒂芬·哈克（StefenHaack）"
        "作者1，作者2，作者3"
    """
    result: list[str] = []
    depth = 0
    current: list[str] = []
    for ch in authors_str:
        if ch in "（(":
            depth += 1
            current.append(ch)
        elif ch in "）)":
            depth -= 1
            current.append(ch)
        elif ch in "，," and depth == 0:
            author = "".join(current).strip()
            if author:
                result.append(author)
            current = []
        else:
            current.append(ch)
    if current:
        author = "".join(current).strip()
        if author:
            result.append(author)
    return result


# ── Document title extraction & resolution ───────────────────────

# Volume suffix patterns to strip from titles
_VOLUME_SUFFIX_PATTERN = re.compile(
    r"\s*第\s*[\d一二三四五六七八九十百千万]+\s*[卷册集]\s*$"
)
# Book name suffix: "手册", "指南", "教程" etc. — keep these
_BOOK_TITLE_CLEAN_PATTERN = re.compile(r"[《》〈〉「」『』\s]+")

# Standard/classification number: "GB/T 10228—2023", "GB 191", "ISO 9001",
# "JB/T 501", "ICS 29.180".  On GB-standard pages this is the running header
# and the cover identifier — it is the document's NUMBER, not its title.
_STANDARD_NUMBER_PATTERN = re.compile(r"^[A-Z]{1,6}(?:/[A-Z])?\s*\d")

# Cover-page boilerplate that is NOT the document title.  GB-standard covers
# carry the issuing body, the standard number, the replaced standard and the
# publication dates around the real title; book covers carry publisher lines.
_COVER_BOILERPLATE_PATTERNS = [
    re.compile(r"^[A-Z]{1,6}(?:/[A-Z])?\s*\d"),  # GB/T 10228—2023, ICS 29.180
    re.compile(r"^中华人民共和国(?:国家|行业|地方|军用)?标准"),
    re.compile(r"^(?:代替|采用|修改|等同)\s*"),
    re.compile(r"\d{4}\s*[-/年]\s*\d{1,2}\s*[-/月]\s*\d{1,2}"),  # 2023-05-23 发布
    re.compile(r"^(?:发布|实施|提出|归口|起草|出版|印刷|发行)"),
    re.compile(r"^(?:国家市场监督管理总局|国家标准化管理委员会)"),
]


def _is_cover_boilerplate(text: str) -> bool:
    """Whether a cover-page line is boilerplate rather than the document title."""
    t = text.strip()
    return any(p.search(t) for p in _COVER_BOILERPLATE_PATTERNS)


def _strip_volume_suffix(title: str) -> str:
    """Remove volume suffix like ' 第1卷' from title."""
    return _VOLUME_SUFFIX_PATTERN.sub("", title).strip()


def _normalize_title_for_compare(title: str) -> str:
    """Normalize title for fuzzy comparison: remove spaces, punctuation, bookmarks."""
    t = _BOOK_TITLE_CLEAN_PATTERN.sub("", title)
    t = t.replace(" ", "").replace("\u3000", "")
    return t


def extract_cover_title(cover_blocks: list[dict[str, Any]]) -> str | None:
    """Extract the main title from cover page blocks.

    Heuristic: find the block with the largest font / highest text_level
    near the top of the page. In Chinese book covers, the main title is
    typically the dominant text block at the top-center.

    Args:
        cover_blocks: Blocks from cover pages (page_type == "cover"),
                      sorted by reading order (top-to-bottom).

    Returns:
        Title string or None.
    """
    candidates: list[tuple[str, int, float]] = []  # (text, level, y)

    for block in cover_blocks:
        btype = block.get("type", "text")
        if btype in ("header", "footer", "image", "table"):
            continue
        content = str(block.get("content", "")).strip()
        if not content or len(content) < 2:
            continue
        # Drop boilerplate (issuing body, standard number, dates, ...).  On a
        # GB-standard cover the topmost CJK line is "中华人民共和国国家标准",
        # not the title — without this filter the old topmost-CJK strategy
        # returned the boilerplate.
        if _is_cover_boilerplate(content):
            continue
        level = block.get("level", -1)
        bbox = block.get("bbox", [0, 0, 0, 0])
        y = bbox[1] if len(bbox) > 1 else 0
        candidates.append((content, level, y))

    if not candidates:
        return None

    # Strategy 1: prefer block with highest level (text_level from MinerU)
    max_level = max(c[1] for c in candidates)
    if max_level > 0:
        level_candidates = [c for c in candidates if c[1] == max_level]
        # Among same level, pick the topmost
        level_candidates.sort(key=lambda c: c[2])
        return level_candidates[0][0]

    # Strategy 2: pick the topmost block that looks like a title (>3 chars, Chinese)
    for content, _, _ in sorted(candidates, key=lambda c: c[2]):
        if len(content) >= 4 and any("\u4e00" <= ch <= "\u9fff" for ch in content):
            return content

    # Strategy 3: just return the first candidate
    return candidates[0][0] if candidates else None


def extract_toc_header_title(toc_blocks: list[dict[str, Any]]) -> str | None:
    """Extract document title from TOC page header blocks.

    On TOC pages, headers typically alternate between "目 录" (even pages)
    and "书名 第N卷" (odd pages). We look for the non-"目录" header text
    and strip the volume suffix.

    Args:
        toc_blocks: Blocks from TOC pages, including header-type blocks.

    Returns:
        Cleaned title string or None.
    """
    header_texts: list[str] = []
    for block in toc_blocks:
        btype = block.get("type", "text")
        if btype != "header":
            continue
        content = str(block.get("content", "")).strip()
        if not content:
            continue
        # Skip pure "目录" headers and pure decoration
        normalized = _normalize_title_for_compare(content)
        if normalized in ("目录", "") or len(normalized) < 3:
            continue
        header_texts.append(content)

    if not header_texts:
        return None

    # Take the most common header text (voting across pages)
    from collections import Counter
    counter = Counter(header_texts)
    most_common = counter.most_common(1)[0][0]

    return _strip_volume_suffix(most_common)


def resolve_document_title(
    cip_title: str | None = None,
    cover_title: str | None = None,
    toc_header_title: str | None = None,
) -> dict[str, Any]:
    """Resolve document title from multiple sources.

    Resolution priority:
        1. CIP title (most authoritative — national library record)
        2. TOC header title (cross-validate with CIP)
        3. Cover title (visual presentation, may be abbreviated)

    Returns:
        {"title": str, "source": str, "aliases": [str], "confidence": str}
        source is one of: "cip", "cip+toc", "toc", "cover", "unresolved"
    """
    title: str | None = None
    source = "unresolved"
    aliases: list[str] = []

    norm_cip = _normalize_title_for_compare(cip_title or "")
    norm_toc = _normalize_title_for_compare(toc_header_title or "")
    norm_cover = _normalize_title_for_compare(cover_title or "")

    # Add raw texts as aliases (deduplicated)
    seen: set[str] = set()
    for t in (cip_title, toc_header_title, cover_title):
        if t:
            normed = _normalize_title_for_compare(t)
            if normed and normed not in seen:
                aliases.append(t)
                seen.add(normed)

    # A running header that is a standard number ("GB/T 10228—2023") is the
    # document's identifier, not its title.  Keep it in the aliases (it is a
    # useful identifier) but demote it so the cover title wins the resolution.
    if toc_header_title and _STANDARD_NUMBER_PATTERN.match(toc_header_title.strip()):
        toc_header_title = None
        norm_toc = ""

    # Priority 1: CIP title
    if cip_title:
        title = cip_title
        source = "cip"
        # Cross-validate with TOC
        if toc_header_title and norm_cip == norm_toc:
            source = "cip+toc"
        elif toc_header_title and norm_cip in norm_toc:
            source = "cip+toc"  # e.g. "现代液压气动手册" in "现代液压气动手册第1卷"

    # Priority 2: TOC header (if no CIP)
    elif toc_header_title:
        title = toc_header_title
        source = "toc"

    # Priority 3: Cover title
    elif cover_title:
        title = cover_title
        source = "cover"

    if not title and aliases:
        title = aliases[0]
        source = "cover"

    return {
        "title": title or "",
        "source": source,
        "aliases": aliases,
        "confidence": {
            "cip": "high",
            "cip+toc": "high",
            "toc": "medium",
            "cover": "low",
            "unresolved": "none",
        }.get(source, "none"),
    }


# ── Main extraction function ─────────────────────────────────────

def extract_copyright_metadata(
    blocks: list[dict[str, Any]],
) -> dict[str, Any]:
    """Extract book-level metadata from copyright page blocks.

    Args:
        blocks: List of block dicts from copyright pages. Each block should
                have at minimum {"content": str, "type": str}.

    Returns:
        Dict with extracted metadata fields. Missing fields are absent
        (not set to empty string).
    """
    # Collect all text from the copyright page as a single string
    # (preserving line breaks for multi-line pattern matching).
    texts: list[str] = []
    for block in blocks:
        btype = block.get("type", "text")
        if btype in ("image", "table", "page_number", "header", "footer"):
            continue
        content = str(block.get("content", "")).strip()
        if content:
            texts.append(content)

    full_text = "\n".join(texts)

    metadata: dict[str, Any] = {}

    # ── ISBN ──
    isbn = None
    for t in texts:
        isbn = _extract_isbn(t)
        if isbn:
            break
    if isbn:
        metadata["isbn"] = isbn

    # ── CIP number ──
    for t in texts:
        cip = _extract_cip_number(t)
        if cip:
            metadata["cip_number"] = cip
            break

    # ── Copyright registration ──
    for t in texts:
        reg = _extract_copyright_reg(t)
        if reg:
            metadata["copyright_registration"] = reg
            break

    # ── Price ──
    for t in texts:
        price = _extract_price(t)
        if price:
            metadata["price_cny"] = price
            break

    # ── Edition ──
    for t in texts:
        ed = _extract_edition(t)
        if ed:
            metadata["edition"] = ed
            break

    # ── Format ──
    for t in texts:
        fmt = _extract_format(t)
        if fmt:
            metadata["format"] = fmt
            break

    # ── Publisher (from publisher line) ──
    for t in texts:
        pub = _extract_publisher(t)
        if pub:
            metadata["publisher"] = pub["name"]
            metadata["publisher_address"] = pub["address"]
            break

    # ── Editors ──
    for t in texts:
        editors = _extract_editors(t)
        for k, v in editors.items():
            if k not in metadata:
                metadata[k] = v

    # ── Printer ──
    for t in texts:
        printer = _extract_printer(t)
        if printer:
            metadata["printer"] = printer
            break

    # ── CIP data line (title, authors, publication_date, publisher if not found) ──
    for t in texts:
        cip_data = _parse_cip_data_line(t)
        if not cip_data:
            continue

        if "title" in cip_data:
            metadata["title"] = cip_data["title"]
        if "volume" in cip_data:
            metadata["volume"] = cip_data["volume"]
        if "authors" in cip_data:
            metadata["authors"] = cip_data["authors"]
        if "publication_date" in cip_data:
            metadata["publication_date"] = cip_data["publication_date"]
        if "publisher" in cip_data and "publisher" not in metadata:
            metadata["publisher"] = cip_data["publisher"]
        if "publisher_city" in cip_data:
            metadata["publisher_city"] = cip_data["publisher_city"]

        break  # Only process the first CIP data line

    return metadata
