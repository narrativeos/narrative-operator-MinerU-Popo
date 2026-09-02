#!/usr/bin/env python3
"""Regression tests for TOC↔body node linking and secondary-TOC levels.

Covers the bugs fixed in this change:

1. ``_normalize_title`` / ``_strip_latex``: body titles carrying LaTeX
   (``\\mathrm { S F _ { 6 } }``, ``$SF_6$``) now normalize to the same string
   as their plain-text TOC counterparts, so they fuzzy-match.
2. ``assign_nodes_to_entries``:
   a. Short numbered chapter titles ("1总则", "2术语" — 3 normalized chars) are
      no longer dropped by the 4-char floor, so they get node_ids.
   b. Exact title matches take priority over fuzzy (substring/LCS) matches, so
      a chapter links to its own heading rather than a clause whose title merely
      contains the chapter title ("10互感器" ⊂ "10.0.10 互感器…").
   c. In-range matches take priority over anywhere matches, so a chapter links
      to its real body node rather than a same-titled back-matter duplicate.
3. ``TOC_LINE_PATTERN``: an "Appendix X …" line matches from the "Appendix X"
   prefix (not from a mid-title "A." that is really "A.C." = alternating
   current), so the prefix is kept and "A." is not misread as letter numbering.
4. ``_validate_toc_levels``: canonical front/back matter (附录/Appendix/前言/
   参考文献/…) is top-level by typicality and is never demoted to L2, even when
   its English title is long.
"""

import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from get_json_tree import (
    _normalize_title,
    _strip_latex,
    assign_nodes_to_entries,
)
from page_type_detect import (
    TOC_LINE_PATTERN,
    _clean_toc_title,
    _extract_numbering,
    _validate_toc_levels,
)


# ── _strip_latex / _normalize_title ─────────────────────────────────────────
def test_strip_latex_removes_markup():
    # _strip_latex removes backslash commands, braces, dollars and underscores;
    # the letters/digits survive (whitespace is normalized away later).
    out = _strip_latex(r"\mathrm { S F _ { 6 } }")
    assert "\\" not in out and "{" not in out and "}" not in out and "_" not in out
    assert "S" in out and "F" in out and "6" in out
    assert _strip_latex("$SF_6$") == "SF6"
    assert _strip_latex(r"\text{abc}") == "abc"


def test_normalize_title_latex_matches_plain():
    body = r"19 绝缘油和\mathrm { S F _ { 6 } }气体"
    toc = "19 绝缘油和 SF6 气体"
    assert _normalize_title(body) == _normalize_title(toc)


def test_normalize_title_plain_unchanged():
    # Normal titles (no LaTeX) are unaffected by the LaTeX stripping.
    assert _normalize_title("3 基本规定") == "3基本规定"
    assert _normalize_title("1 总 则") == "1总则"


# ── assign_nodes_to_entries ─────────────────────────────────────────────────
def _node(node_id, title, page):
    return {
        "type": "text",
        "title": title,
        "node_id": node_id,
        "location": [{"bbox": [0, 0, 1, 1], "page": page}],
        "children": [],
    }


def _tree(children):
    return {"type": "root", "title": "", "level": 0, "children": children}


def _entry(title, linked, page):
    return {
        "title": title,
        "linked_body_title": linked,
        "page": page,
        "level": 1,
        "source": "original",
    }


def test_short_numbered_chapter_gets_node_id():
    # "1总则" / "2术语" are 3 normalized chars — previously dropped by the
    # 4-char floor, leaving these chapters with empty node_ids.
    tree = _tree([
        _node("body-1", "1 总则", 12),
        _node("body-2", "2 术语", 13),
        _node("body-3", "3 基本规定", 15),
    ])
    entries = [
        _entry("1 总 则", "1 总则", 12),
        _entry("2 术语", "2 术语", 13),
        _entry("3 基本规定", "3 基本规定", 15),
    ]
    final, _ = assign_nodes_to_entries(tree, entries)
    by_title = {e["title"]: e for e in final}
    assert by_title["1 总 则"]["node_ids"] == ["body-1"], by_title["1 总 则"]["node_ids"]
    assert by_title["2 术语"]["node_ids"] == ["body-2"], by_title["2 术语"]["node_ids"]
    assert by_title["3 基本规定"]["node_ids"] == ["body-3"], by_title["3 基本规定"]["node_ids"]


def test_latex_body_title_matches_plain_toc():
    # Body title carries LaTeX; TOC title is plain.  Must link to the body node.
    tree = _tree([
        _node("body-19", r"19 绝缘油和\mathrm { S F _ { 6 } }气体", 69),
        _node("body-20", "20 避雷器", 70),
    ])
    entries = [
        _entry("19 绝缘油和 SF6 气体", "19 绝缘油和 SF6 气体", 69),
        _entry("20 避雷器", "20 避雷器", 70),
    ]
    final, _ = assign_nodes_to_entries(tree, entries)
    by_title = {e["title"]: e for e in final}
    assert by_title["19 绝缘油和 SF6 气体"]["node_ids"] == ["body-19"]


def test_chapter_prefers_body_over_back_matter_duplicate():
    # A same-titled back-matter duplicate (条文说明 copy, 100+ pages away) must
    # NOT be claimed by the main chapter — the in-range body node wins.
    tree = _tree([
        _node("body-3", "3 基本规定", 15),
        _node("body-4", "4 同步发电机", 18),
        _node("bm-3", "3 基本规定", 110),  # back-matter duplicate
    ])
    entries = [
        _entry("3 基本规定", "3 基本规定", 15),
        _entry("4 同步发电机", "4 同步发电机", 18),
    ]
    final, _ = assign_nodes_to_entries(tree, entries)
    by_title = {e["title"]: e for e in final}
    # "3 基本规定" range is [15, 17]; the back-matter copy @p110 is out of range.
    assert by_title["3 基本规定"]["node_ids"] == ["body-3"], by_title["3 基本规定"]["node_ids"]


def test_chapter_not_matched_by_clause_substring():
    # "10互感器" is a substring of the clause "10.0.10 互感器误差…" — the chapter
    # must link to its own heading (exact match), not the clause (fuzzy match).
    tree = _tree([
        _node("ch-10", "10 互感器", 43),
        _node("clause-10", "10.0.10 互感器误差及变比测量，应符合下列规定", 47),
        _node("ch-11", "11 真空断路器", 48),
    ])
    entries = [
        _entry("10 互感器", "10 互感器", 43),
        _entry("11 真空断路器", "11 真空断路器", 48),
    ]
    final, _ = assign_nodes_to_entries(tree, entries)
    by_title = {e["title"]: e for e in final}
    assert by_title["10 互感器"]["node_ids"] == ["ch-10"], by_title["10 互感器"]["node_ids"]


# ── TOC_LINE_PATTERN: Appendix prefix ───────────────────────────────────────
def test_appendix_line_keeps_prefix():
    line = "Appendix D A. C. withstand test voltage of power transformer and reactor …… (78)"
    m = TOC_LINE_PATTERN.search(line)
    assert m is not None
    # The match must start at "Appendix D", not at the mid-title "A.".
    assert m.group().startswith("Appendix D"), m.group()
    clean = _clean_toc_title(m.group())
    assert clean.startswith("Appendix D"), clean
    # "A." (really "A.C." = alternating current) must NOT be read as numbering.
    num, ntype = _extract_numbering(clean)
    assert num is None, f"numbering={num!r} type={ntype}"


def test_appendix_letter_line_matches():
    line = "Appendix E The test of circuit breaker operating mechanism …… (80)"
    m = TOC_LINE_PATTERN.search(line)
    assert m is not None and m.group().startswith("Appendix E"), m.group() if m else None


# ── _validate_toc_levels: canonical sections never demoted ──────────────────
def test_appendix_not_demoted_when_long():
    # Long English "Appendix …" titles are still top-level (L1) — the magazine
    # "long L1 title → article" heuristic must not demote canonical sections.
    entries = []
    for i in range(20, 27):  # numbered chapters → flat-top protection
        entries.append({
            "title": "%d Chapter %d" % (i, i), "level": 1, "page": 60 + i,
            "numbering_type": "n:1", "numbering": "%d " % i,
        })
    for letter, pg in [("A", 74), ("B", 76), ("C", 77), ("D", 78),
                       ("E", 80), ("F", 83), ("G", 85)]:
        entries.append({
            "title": "Appendix %s A rather long english appendix title %s" % (letter, letter),
            "level": 1, "page": pg,
        })
    _validate_toc_levels(entries)
    for e in entries:
        if e["title"].startswith("Appendix"):
            assert e["level"] == 1, f"{e['title']} demoted to L{e['level']}"
    # Numbered chapters stay L1 too (flat-top protection unaffected).
    for e in entries:
        if e.get("numbering_type") == "n:1":
            assert e["level"] == 1, f"{e['title']} demoted to L{e['level']}"


def test_appendix_not_demoted_in_dense_run():
    # Even inside a dense run of L1s (where L4 demotes the middle), a canonical
    # section in the middle is preserved.
    entries = [
        {"title": "24 Above 1kV overhead power line", "level": 1, "page": 68, "numbering_type": "n:1", "numbering": "24 "},
        {"title": "25 Grounding connection", "level": 1, "page": 69, "numbering_type": "n:1", "numbering": "25 "},
        {"title": "26 Low voltage electrical apparatus", "level": 1, "page": 72, "numbering_type": "n:1", "numbering": "26 "},
        {"title": "Appendix A Special test items", "level": 1, "page": 74},
        {"title": "Appendix B Conversion coefficient of motor stator winding insulation", "level": 1, "page": 76},
        {"title": "Appendix C Temperature conversion of winding with bushing", "level": 1, "page": 77},
    ]
    _validate_toc_levels(entries)
    for e in entries:
        if e["title"].startswith("Appendix"):
            assert e["level"] == 1, f"{e['title']} demoted to L{e['level']}"

