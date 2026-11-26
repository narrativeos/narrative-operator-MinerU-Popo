"""toc lines — split from page_type_detect.py (docs/refactor_giant_files.md)."""
from __future__ import annotations

import re

from .page_types import _SECTION_PREFIX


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
    r"(?:第[一二三四五六七八九十百千\d]+[篇章节部编卷]|Appendix\s+[A-Z0-9]+|附\s*录\s*[A-Z0-9]|[一二三四五六七八九十]+[、．]|[（(][一二三四五六七八九十]+[）)]|[\d]+(?:\.[\d]+)*|[IVXivx]+\.[ ]|[A-Z]\.(?!\d)|[a-z]\)(?:\s|$))\s*.*?(?:[……·]{1,}|\.{2,})\s*\(?\s*[\dIVXivx]+\s*\)?"
)


# English fallback: "Chapter 1 Introduction ..... 25" or "1.1 Overview ... 30"
TOC_LINE_PATTERN_EN = re.compile(
    r"(?:Chapter|Part|Section|Appendix)\s+\d+.*?\.{2,}\s*\d+",
    re.IGNORECASE,
)


def _count_toc_lines(text: str) -> int:
    """Count TOC-like lines in block content (handles multi-line blocks)."""
    return len(TOC_LINE_PATTERN.findall(text)) + len(TOC_LINE_PATTERN_EN.findall(text))


# TOC entry extraction

# Pattern to extract page number from TOC entry text.
# Leader chars: ellipsis (……) / middle dot (·) allow 1+; ASCII '.' only allow 2+.
# Page number may be bare ("…… 25") or parenthesized ("…… (25)").
TOC_PAGE_NUM_PATTERN = re.compile(r"(?:[……·]{1,}|\.{2,})\s*\(?\s*([\dIVXivx]+)\s*\)?\s*$")


# Magazine-style: page number embedded in text (e.g. "025中华文脉" or "010京沪高铁" or "022 老舍笔下")
# Matches 2-3 digit number followed by optional space then Chinese text (no dot leader).
_MAGAZINE_PAGE_PATTERN = re.compile(r'(\d{2,3})\s*([\u4e00-\u9fff])')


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
    if re.match(r"第[一二三四五六七八九十百千\d]+[篇章节部编卷]", text):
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
