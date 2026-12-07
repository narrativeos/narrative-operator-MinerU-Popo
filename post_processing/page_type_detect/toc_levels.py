"""toc levels — split from page_type_detect.py (docs/refactor_giant_files.md)."""
from __future__ import annotations

import re

from toc_rules import get_flags, get_list, get_regex, get_rule
from .toc_lines import _is_toc_title_line, _roman_to_int

# R45 ② bisect switches: co-occurrence rank (fix 2) and the double-channel
# whitespace retry (fix 1).  Both True = final R45 ② behaviour.
_R45D_CO_OCCUR = False
_R45D_DUAL_CHANNEL = False
# R45 ③: chapter-rank sequence scan excludes front-matter-page titles.
# 74324's 篇 rank inversion came from summary-page 篇 listings + 卷 blocks
# (MinerU typed them paragraph_title on preface pages) duplicating the real
# 篇 1-4 entries in the sequence scan → 篇 restart 2 > 章 restart 0.
# Preface pages carry volume furniture, not chapter starts.
_R45E_RANK_PREFACE_EXCLUDE = False
_R45E_PREFACE_MARKERS = {"preface"}
_R45E_SUBSET_RANK_OVERRIDE = True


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
# Runtime consumers read ``levels.top_level_unnumbered_re`` from the TOC rule
# pack (toc_rules); this constant stays for the import surface and is pinned
# equal to the default pack by post_processing/test_toc_rules.py.


def _is_top_level_section(title: str) -> bool:
    """Whether a title is a canonical top-level (level 1) front/back section."""
    pattern = get_regex(
        "levels.top_level_unnumbered_re",
        flags=get_flags("levels.top_level_unnumbered_flags"),
    )
    return bool(pattern.match((title or "").strip()))


# ── Numbering extraction (auto-discovery) ─────────────────────
# Broad regex to extract ANY potential numbering prefix from a title.
# Covers: Chinese chapters (第X章), dotted (1.1.1), parenthesized ((1), a)),
# lettered (A., a)), Roman (I., iv.), Chinese numbered (一、), etc.

_GENERIC_NUMBERING_RE = re.compile(
    r"^("
    r"(?:第\s*[一二三四五六七八九十百千\d]+\s*[篇章节部编卷])|"   # 第1章 / 第 1 章 / 第一编
    r"(?:\d+(?:\.\s*\d+)+)|"                               # 1.1.1 / 1. 1. 1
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

    # Chinese chapter / section / part / bian / juan
    m = re.match(r"^第[一二三四五六七八九十百千\d]+([篇章节部编卷])", token)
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

    R45 (b): internal whitespace is stripped before classification so OCR
    spacing variants ("第 1 章", "1. 1. 1") land in the same family as the
    clean token forms.
    """
    t = re.sub(r"\s+", "", token or "")
    if re.match(r"^\d+$", t):
        return "plain"
    if re.match(r"^\d+(?:\.\d+)+$", t):
        return "dotted"
    if re.match(r"^\d+[\.、)．]$", t):
        return "numdelim"
    if re.match(r"^第[一二三四五六七八九十百千\d]+[篇章节部编卷]$", t):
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
            # R45 (b): OCR spacing variants ("第 1 章") parse like clean tokens.
            v = re.sub(r"\s+", "", v)
            m = re.match(r"^第([一二三四五六七八九十百千\d]+)[篇章节部编卷]$", v)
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


def _discover_top_level_scheme(
    titles: list[str],
    pages: list | None = None,
    page_types: list | None = None,
) -> dict | None:
    """Identify the TOP-LEVEL numbering scheme of a TOC (top-down, step 1).

    Scores candidate numbering families and returns the winner:
        {'family': 'plain', 'numbers': [1, 2, 3, ...], 'count': 20,
         'chapter_rank': {...} | None,
         'marker_numbers': {marker: {int, ...}}}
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
    篇/部/章/节/编/卷 marker to its relative depth.  The rank is derived
    from EVIDENCE, not from the marker names (类型与级别解绑,
    docs/toc-standard.md §4): in document order, a marker that restarts
    its numbering inside the spans of another marker is the deeper class.
    Markers are ordered by (restart count ascending, first appearance
    ascending) and ranked 1, 2, 3… — e.g. 编 runs 1..N once across the
    whole document while 章 restarts inside every 编, so 编 ranks above
    章.  This reproduces the legacy 篇/部 > 章 > 节 order for the books
    that used it, and decides 编/卷 by structure instead of hardcoding.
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
            if fam == "chapter":
                # R45 (a): 第X篇/第X章 carry 第/篇 prefixes that rstrip cannot
                # peel — extract the digit run so nesting confirmation fires
                # (74324: 篇/章 above X.Y, evidenced by chapter markers).
                fam_nums = set()
                for _, v in items:
                    dm = re.search(r"\d+", v)
                    if dm:
                        fam_nums.add(dm.group())
            else:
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

    # Chapter sub-hierarchy: ranked by numbering-reset evidence (type and
    # level are decided separately; marker names never assign a level).
    chapter_rank = None
    marker_numbers: dict[str, set[int]] = {}
    if fam == "chapter":
        seqs: dict[str, list[tuple[int, int | None]]] = {}
        for idx, v in items:
            # R45 ③: skip front-matter-page items — summary listings and
            # volume furniture must not enter rank restart counts.
            if (_R45E_RANK_PREFACE_EXCLUDE and page_types is not None
                    and idx < len(page_types)
                    and page_types[idx] in _R45E_PREFACE_MARKERS):
                continue
            marker = v.strip()[-1]
            seqs.setdefault(marker, []).append(
                (idx, _family_values("chapter", [v])[0])
            )

        def _restart_count(seq: list[tuple[int, int | None]]) -> int:
            vals = [x for _, x in seq if x is not None]
            return sum(1 for a, b in zip(vals, vals[1:]) if b < a)

        # R45 ②: co-occurrence evidence — a title listing marker A before
        # marker B ("1篇 液压技术基础第 1章 …" fused headings) is structural
        # proof A is the shallower class.  The 第-prefixed seq scan above
        # misses exactly these fused titles (their leading marker has no 第,
        # so _GENERIC_NUMBERING_RE.match never fires), which is why 74324's
        # only clean 章 entry ([338]) won the restart heuristic against 4 篇
        # entries polluted by summary pages.  A finditer with an OPTIONAL 第
        # prefix recovers the markers; the vote set is decisive only when it
        # is consistent (no opposing pair) and covers every sequence-bearing
        # marker — otherwise the restart heuristic stands untouched.
        co_re = re.compile(r"(?:第\s*)?[一二三四五六七八九十百千\d]+\s*[篇章节部编卷]")
        co_votes: dict[tuple[str, str], int] = {}
        for title in titles:
            marks = [(mm.start(), mm.group().strip()[-1])
                     for mm in co_re.finditer(title)]
            if len({mk for _, mk in marks}) < 2:
                continue
            ordered = sorted(marks)
            for (_, a), (_, b) in zip(ordered, ordered[1:]):
                if a != b:
                    co_votes[(a, b)] = co_votes.get((a, b), 0) + 1

        seq_markers = set(seqs)
        voted_markers = {m for pair in co_votes for m in pair}
        co_decisive = (
            _R45D_CO_OCCUR
            and co_votes
            and seq_markers <= voted_markers
            and all((b, a) not in co_votes for (a, b) in co_votes)
        )
        net_votes: dict[str, int] = {}
        if co_decisive:
            for (a, b), n in co_votes.items():
                if a in seq_markers and b in seq_markers:
                    net_votes[a] = net_votes.get(a, 0) + n
                    net_votes[b] = net_votes.get(b, 0) - n

        if co_decisive:
            ranked = sorted(
                seqs,
                key=lambda c: (-net_votes.get(c, 0),
                               _restart_count(seqs[c]), seqs[c][0][0]),
            )
        else:
            ranked = sorted(seqs, key=lambda c: (_restart_count(seqs[c]), seqs[c][0][0]))
        chapter_rank = {marker: r + 1 for r, marker in enumerate(ranked)}
        # R45 (c): per-marker number sets — lets dotted anchors pick the
        # DEEPEST matching marker rank when 篇{1-4} ⊂ 章{1-17} overlap.
        # (Named mk_nums: the outer `nums` feeds the return dict below.)
        for marker, seq in seqs.items():
            mk_nums = {v for _, v in seq if v is not None}
            if mk_nums:
                marker_numbers[marker] = mk_nums
        # R45 ③: number-set containment override — when marker A's numbers
        # are a proper subset of marker B's, A is the shallower class
        # (篇{1-4} ⊂ 章{1-17} → 篇 above 章).  Fires when containment is
        # unambiguous: every subset marker promotes, every superset marker
        # demotes, and no marker both promotes and demotes.
        if _R45E_SUBSET_RANK_OVERRIDE and len(seqs) >= 2:
            _subset_promotes: dict[str, bool] = {}  # marker → is_subset_of_other
            for ma in seqs:
                na = marker_numbers.get(ma, set())
                for mb in seqs:
                    if ma == mb:
                        continue
                    nb = marker_numbers.get(mb, set())
                    if na and nb and na < nb:  # proper subset
                        _subset_promotes[ma] = True
                    elif na and nb and nb < na:
                        _subset_promotes[ma] = False
            # Only override when consistent (no marker both promotes and demotes)
            _promotes = {m for m, p in _subset_promotes.items() if p}
            _demotes = {m for m, p in _subset_promotes.items() if not p}
            if _promotes and not (_promotes & _demotes):
                # Promoted markers all get rank 1 (same level — 卷 and 篇
                # are co-equal grouping labels above 章), demoted after.
                _demotes_set = {m for m, p in _subset_promotes.items() if not p}
                _max_promote_rank = 1
                for m in seqs:
                    if m in _promotes:
                        chapter_rank[m] = _max_promote_rank
                    elif m in _demotes_set:
                        chapter_rank[m] = _max_promote_rank + 1
                    else:
                        # Unrelated marker — keep its old rank
                        chapter_rank[m] = chapter_rank.get(m, _max_promote_rank + 1)

    return {
        "family": fam,
        "numbers": nums,
        "count": len(items),
        "chapter_rank": chapter_rank,
        "marker_numbers": marker_numbers,
    }


def _discover_numbering_scheme(
    titles: list[str],
    top: dict | None = None,
) -> dict[str, int] | None:
    """Auto-discover numbering hierarchy from a set of TOC titles.

    Top-down:
      1. Identify the top-level scheme (see :func:`_discover_top_level_scheme`).
      2. Top-level family tokens → depth 1.
      3. Dotted tokens → depth = component count, confirmed by their parent
         number being a top-level number (or the top family being dotted,
         in which case depths are relative to the shallowest dotted token).
      4. Remaining families → depth by first-appearance order (2, 3, ...).
         Within the chapter family's markers (c:章 / c:编 / …) the relative
         order instead follows the numbering-RESET evidence (R19, §4:
         类型不绑定级别 — a marker that restarts inside another marker's
         spans is the deeper class), keeping the depth slots those markers
         occupy in appearance order so the other families' relative
         positions are untouched.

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

    if top is None:
        top = _discover_top_level_scheme(titles)

    if top is not None:
        top_fam = top["family"]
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
            # Step 2: dotted → depth anchored to the deepest matching marker
            # rank (R45 (c): 篇{1-4} ⊂ 章{1-17} overlap defeats the
            # membership gate — a dotted X.Y under both 篇X and 章X must
            # anchor to the DEEPER marker).  Single-marker chapters keep the
            # old value: crank={章:1} → anchor=1 → 1 + count(".") unchanged.
            crank = top.get("chapter_rank") or None
            mn = top.get("marker_numbers") or {}
            max_rank = max(crank.values()) if crank else 1

            def _anchor(first_num: int) -> int:
                if not crank:
                    return 1
                # R45 ② bisect: membership gate restored (① behaviour).
                hits = [crank[m] for m, nums in mn.items() if first_num in nums]
                return max(hits) if hits else max_rank
                # if len(crank) >= 2:
                #     return max_rank
                # hits = [crank[m] for m, nums in mn.items() if first_num in nums]
                # return max(hits) if hits else max_rank

            for token, fam, val in pairs:
                if fam != "dotted":
                    continue
                first = val.split(".")[0]
                first_num = int(first) if first.isdigit() else None
                if first_num is None:
                    scheme[token] = val.count(".") + 1
                else:
                    scheme[token] = _anchor(first_num) + val.count(".")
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

    # R19: order the chapter-family markers by reset evidence, not by which
    # marker's line happens to sit first in the TOC (a 卷-local TOC lists 章
    # before the 编 that contain them — appearance order would invert them).
    # The markers keep the slots they held in appearance order, so dotted /
    # plain / roman depths relative to the chapter block do not move.
    chapter_sigs = [s for s in order if s.startswith("c:")]
    if len(chapter_sigs) > 1:
        marker_seq: dict[str, list[tuple[int, int | None]]] = {}
        for i, (token, sig) in enumerate(sig_pairs):
            if sig in chapter_sigs:
                marker_seq.setdefault(sig, []).append(
                    (i, _family_values("chapter", [token])[0])
                )

        def _sig_restarts(sig: str) -> int:
            vals = [v for _, v in marker_seq.get(sig, []) if v is not None]
            return sum(1 for a, b in zip(vals, vals[1:]) if b < a)

        ranked_markers = sorted(
            chapter_sigs,
            key=lambda s: (_sig_restarts(s), marker_seq[s][0][0]),
        )
        slots = sorted(order.index(s) for s in chapter_sigs)
        for slot, sig in zip(slots, ranked_markers):
            seen[sig] = slot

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

def build_toc_level_model(titles_or_entries, page_types: dict | None = None) -> dict:
    """Build a top-down TOC level model.

    Accepts a list of titles (str) or a list of entry dicts (with ``title``
    and optional ``page``).  Returns a dict usable by :func:`resolve_toc_level`:
        {'top_family': str | None, 'top': dict | None, 'scheme': {token: depth},
         'list_levels': {index: depth}}
    """
    titles: list[str] = []
    pages: list[int] = []
    pt_flags: list | None = [] if page_types else None
    for item in titles_or_entries:
        if isinstance(item, dict):
            titles.append(str(item.get("title", "")))
            pages.append(item.get("page", 0) or 0)
            if pt_flags is not None:
                pt_flags.append(page_types.get(str(item.get("page", 0) or 0)))
        else:
            titles.append(str(item))
            pages.append(0)
            if pt_flags is not None:
                pt_flags.append(None)
    top = _discover_top_level_scheme(titles, pages, pt_flags)
    # The scheme anchors WITHOUT pages (coverage scoring would otherwise make
    # anchoring depend on page metadata).  Lift that no-pages discovery here so
    # its result can be recorded as ``scheme_top`` — R45 (e): consumers need to
    # tell whether the scheme was anchored by a confirmed 篇/章 sub-hierarchy.
    # R45 ③: scheme_top anchors WITHOUT page_types — the 篇 entries on
    # preface pages must still participate in scheme detection so they get
    # a proper rank.  Only the rank seqs (restart counts) exclude preface.
    scheme_top = _discover_top_level_scheme(titles)
    scheme = _discover_numbering_scheme(titles, top=scheme_top)
    model = {
        "top_family": top["family"] if top else None,
        "top": top,
        "scheme": scheme or {},
        "scheme_top": scheme_top,
    }
    # (d) R45: numdelim list items resolve to (nearest preceding non-list
    # entry's level) + 1 in document order.  base_model is copied BEFORE
    # list_levels is attached, so the resolve calls below never recurse.
    base_model = dict(model)
    list_levels: dict[int, int] = {}
    prev_lv: int | None = None
    for i, t in enumerate(titles):
        m = _GENERIC_NUMBERING_RE.match(t)
        if not m:
            prev_lv = resolve_toc_level(t, base_model)
            continue
        if _numbering_family(m.group()) == "numdelim":
            list_levels[i] = (prev_lv if prev_lv is not None else 1) + 1
        else:
            prev_lv = resolve_toc_level(t, base_model)
    model["list_levels"] = list_levels
    return model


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
    is reached, so it is intentionally NOT listed here.  The depth table comes
    from ``levels.fallback_depth_table`` in the TOC rule pack; entries are
    tried in order (mode ``search`` = re.search, ``match`` = re.match).

    R45 ②: when the original title hits NO table row, retry with internal
    whitespace stripped — OCR spacing variants ("第 9章") used to fall
    through to the default level.  The retry only fires on would-be-defaults,
    so titles the table already answers keep their old level: shandong's
    spaced numeric fragments ('1 0 . 4' → 2 via the bare-``\\d+`` row) must
    NOT become dotted '10.4' → 3.
    """
    raw = title or ""
    stripped = re.sub(r"\s+", "", raw)
    candidates = [raw] if (stripped == raw or not _R45D_DUAL_CHANNEL) else [raw, stripped]
    for t in candidates:
        for rule in get_list("levels.fallback_depth_table"):
            pattern = re.compile(rule["pattern"])
            hit = re.search(pattern, t) if rule["mode"] == "search" else re.match(pattern, t)
            if hit:
                return int(rule["level"])
    return int(get_rule("levels.fallback_default_level"))


def resolve_toc_level(title: str, model: dict | None = None,
                      index: int | None = None) -> int:
    """Resolve a title to a 1-based TOC level using the confirmed model.

    *index* is the title's document-order position; when given and the model
    carries ``list_levels``, a confirmed list-item depth wins at that
    position (R45 (d)) — ahead of even the canonical-section check.

    Top-down: canonical top-level sections first (typicality), then the
    confirmed numbering scheme, then dotted depth, then a top-family match,
    then a per-title fallback.  When *model* is None the per-title fallback
    alone is used (legacy behaviour).
    """
    t = (title or "").strip()
    if not t:
        return 1
    # 0. Confirmed list-item depth by document-order index (R45 (d)); wins
    # over canonical sections at that position.
    if index is not None and model:
        list_levels = model.get("list_levels")
        if list_levels and index in list_levels:
            return list_levels[index]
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
