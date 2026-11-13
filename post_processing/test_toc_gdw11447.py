#!/usr/bin/env python3
"""Regression tests for GB/Q-GDW standard TOC extraction (Q/GDW 11447).

Covers the four failure modes found on Q/GDW 11447—2024:
  1. MinerU mislabels the single-page "目 次" TOC page as half_title/cover
     → detect_toc_pages must accept a single strong-signal TOC page.
  2. TOC_HEADER_PATTERN missed "目 次" (only matched "目录").
  3. _discover_numbering_scheme failed on flat "N 标题" top-level numbering
     (requires >= 2 distinct structure signatures) → top-down discovery.
  4. _clean_toc_title stripped leading chapter numbers ("10 绝缘管型母线"
     → "绝缘管型母线") on standard TOC lines with dot leaders.

Run:  python3 test_toc_gdw11447.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from page_type_detect import (
    _clean_toc_title,
    _discover_numbering_scheme,
    _discover_top_level_scheme,
    annotate_blocks_with_page_type,
    detect_toc_pages,
    extract_toc_entries_from_blocks,
    build_toc_level_model,
    resolve_toc_level,
    _is_top_level_section,
)
import get_json_tree as gjt

passed = 0
failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS  {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}  {detail}")


# ── 1. _clean_toc_title: keep chapter numbers on standard TOC lines ──
print("\n_clean_toc_title (standard TOC lines)")
check("Bare page: '10 绝缘管型母线 …… 27'",
      _clean_toc_title("10 绝缘管型母线 …… 27") == "10 绝缘管型母线",
      repr(_clean_toc_title("10 绝缘管型母线 …… 27")))
check("Bare page: '1 范围 …… 1'",
      _clean_toc_title("1 范围 …… 1") == "1 范围",
      repr(_clean_toc_title("1 范围 …… 1")))
check("Paren page: '10 互感器 …… (27)'",
      _clean_toc_title("10 互感器 …… (27)") == "10 互感器",
      repr(_clean_toc_title("10 互感器 …… (27)")))
check("Roman page: '前言 …… II'",
      _clean_toc_title("前言 …… II") == "前言",
      repr(_clean_toc_title("前言 …… II")))
check("Magazine line still cleaned: '010京沪高铁'",
      _clean_toc_title("010京沪高铁") == "京沪高铁",
      repr(_clean_toc_title("010京沪高铁")))
check("Chapter line: '第1章 概述 …… 25'",
      _clean_toc_title("第1章 概述 …… 25") == "第1章 概述",
      repr(_clean_toc_title("第1章 概述 …… 25")))

# ── 2. Top-level scheme discovery: flat "N 标题" ─────────────────
print("\n_discover_top_level_scheme (flat N-title)")
gdw_titles = [
    "前言",
    "1 范围",
    "2 规范性引用文件",
    "3 术语和定义",
    "4 符号",
    "5 总则",
    "6 电力变压器及电抗器",
    "7 互感器",
    "8 开关设备",
    "9 套管",
    "10 绝缘管型母线",
    "11 隔离开关",
    "20 接地电阻器",
    "附录 A（规范性） 断路机构的操作试验",
    "编制说明",
]
top = _discover_top_level_scheme(gdw_titles)
check("Top family is 'plain'", top is not None and top["family"] == "plain",
      repr(top))
check("Top numbers collected",
      top is not None and top["numbers"][:3] == [1, 2, 3], repr(top))

scheme = _discover_numbering_scheme(gdw_titles)
check("Scheme discovered", scheme is not None, "None")
check("'1 ' → depth 1", scheme is not None and scheme.get("1 ") == 1, repr(scheme))
check("'10 ' → depth 1", scheme is not None and scheme.get("10 ") == 1, repr(scheme))
check("'20 ' → depth 1", scheme is not None and scheme.get("20 ") == 1, repr(scheme))

# Book-style TOC must still work (chapter + dotted)
book_titles = ["第1章 液压理论", "1.1 流体力学", "1.1.1 静力学",
               "第2章 控制回路", "2.1 压力控制"]
book_scheme = _discover_numbering_scheme(book_titles)
check("Book: '第1章' → 1", book_scheme is not None and book_scheme.get("第1章") == 1,
      repr(book_scheme))
check("Book: '1.1' → 2", book_scheme is not None and book_scheme.get("1.1") == 2,
      repr(book_scheme))
check("Book: '1.1.1' → 3", book_scheme is not None and book_scheme.get("1.1.1") == 3,
      repr(book_scheme))

# Report-style TOC (numdelim top)
report_titles = ["1. 概述", "1.1 背景", "2. 方法", "2.1 步骤", "3. 结论"]
report_top = _discover_top_level_scheme(report_titles)
check("Report: top family 'numdelim'",
      report_top is not None and report_top["family"] == "numdelim", repr(report_top))
report_scheme = _discover_numbering_scheme(report_titles)
check("Report: '1.' → 1", report_scheme is not None and report_scheme.get("1.") == 1,
      repr(report_scheme))
check("Report: '1.1' → 2", report_scheme is not None and report_scheme.get("1.1") == 2,
      repr(report_scheme))

# ── 3. Single-page "目 次" TOC detection ─────────────────────────
print("\ndetect_toc_pages (single-page 目 次)")
toc_content = (
    "前言 …… II\n"
    "1 范围 …… 1\n"
    "2 规范性引用文件 …… 1\n"
    "3 术语和定义 …… 2\n"
    "4 符号 …… 2\n"
    "5 总则 …… 3\n"
    "6 电力变压器及电抗器 …… 4\n"
    "7 互感器 …… 10\n"
    "8 开关设备 …… 20\n"
    "9 套管 …… 25\n"
    "10 绝缘管型母线 …… 27\n"
    "11 隔离开关 …… 29\n"
    "12 组合电器 …… 31\n"
    "13 电容器 …… 34\n"
    "14 电抗器 …… 36\n"
    "15 避雷器 …… 38\n"
    "16 消弧线圈 …… 40\n"
    "17 互感器 …… 42\n"
    "18 接地装置 …… 44\n"
    "19 绝缘子 …… 46\n"
    "20 接地电阻器 …… 48\n"
    "附录 A（规范性） 断路机构的操作试验 …… 50\n"
    "编制说明 …… 51"
)
blocks = [
    {"id": 0, "type": "text", "content": "目 次",
     "page": 2, "bbox": [0.455, 0.150, 0.566, 0.175]},
    {"id": 1, "type": "text", "content": toc_content,
     "page": 2, "bbox": [0.085, 0.200, 0.915, 0.850]},
]
ranges = detect_toc_pages(blocks)
check("Single-page TOC detected",
      any(r.start_page == 2 and r.end_page == 2 for r in ranges),
      repr([(r.start_page, r.end_page) for r in ranges]))

# Body page with a few dotted lines must NOT be detected as TOC
body_blocks = [
    {"id": 0, "type": "text", "content": "6.1 油浸式电力变压器（电抗器）",
     "page": 5, "bbox": [0.1, 0.1, 0.9, 0.15]},
    {"id": 1, "type": "text", "content": "6.1.1 试验项目 …… 见下表",
     "page": 5, "bbox": [0.1, 0.2, 0.9, 0.25]},
    {"id": 2, "type": "text", "content": "6.1.2 试验方法 …… 见下表",
     "page": 5, "bbox": [0.1, 0.3, 0.9, 0.35]},
]
body_ranges = detect_toc_pages(body_blocks)
check("Body page not detected as TOC", len(body_ranges) == 0,
      repr([(r.start_page, r.end_page) for r in body_ranges]))

# ── 4. End-to-end: extract TOC entries from the real page ────────
print("\nextract_toc_entries_from_blocks (Q/GDW 11447 page 2)")
page_types = {}
for r in ranges:
    for p in range(r.start_page, r.end_page + 1):
        page_types[p] = "toc"
annotate_blocks_with_page_type(blocks, page_types)
entries = extract_toc_entries_from_blocks(blocks)
by_title = {e["title"]: e for e in entries}
check("Entry count >= 20", len(entries) >= 20, f"got {len(entries)}")
check("'1 范围' present", "1 范围" in by_title, repr(list(by_title)))
check("'1 范围' level 1",
      by_title.get("1 范围", {}).get("level") == 1,
      repr(by_title.get("1 范围")))
check("'10 绝缘管型母线' present (number kept)",
      "10 绝缘管型母线" in by_title, repr(list(by_title)))
check("'10 绝缘管型母线' level 1",
      by_title.get("10 绝缘管型母线", {}).get("level") == 1,
      repr(by_title.get("10 绝缘管型母线")))
check("'20 接地电阻器' level 1",
      by_title.get("20 接地电阻器", {}).get("level") == 1,
      repr(by_title.get("20 接地电阻器")))
check("'前言' level 1",
      by_title.get("前言", {}).get("level") == 1, repr(by_title.get("前言")))
check("'编制说明' level 1",
      by_title.get("编制说明", {}).get("level") == 1, repr(by_title.get("编制说明")))
check("Appendix entry level 1",
      any(e["title"].startswith("附录 A") and e["level"] == 1 for e in entries),
      repr([e for e in entries if e["title"].startswith("附录")]))
check("'1 范围' page = 1",
      by_title.get("1 范围", {}).get("page") == 1,
      repr(by_title.get("1 范围")))
check("'10 绝缘管型母线' page = 27",
      by_title.get("10 绝缘管型母线", {}).get("page") == 27,
      repr(by_title.get("10 绝缘管型母线")))

# ── 6. Cross-module consistency (single top-down level model) ─────
# The TOC-extraction path (page_type_detect) and the body-promotion path
# (get_json_tree) must agree on the level of the same title.  This locks in
# the P1a (front/back matter = level 1) and P1b (篇/章/节) fixes.
print("\nCross-module level consistency")
model = build_toc_level_model(gdw_titles)
for t in ("前言", "编制说明", "参考文献", "附录 A（规范性） 断路机构的操作试验"):
    r = resolve_toc_level(t, model)          # body-promotion path
    g = gjt._toc_numbering_depth(t, model)   # get_json_tree path
    check(f"front/back matter {t[:8]!r} level 1 in both",
          r == g == 1 and _is_top_level_section(t), f"resolve={r} gjt={g}")
for t in ("1 范围", "10 绝缘管型母线", "20 接地电阻器"):
    r = resolve_toc_level(t, model)
    g = gjt._toc_numbering_depth(t, model)
    check(f"GB chapter {t!r} level 1 in both", r == g == 1,
          f"resolve={r} gjt={g}")

# 篇/章/节: extraction scheme and body resolver must agree.
book2 = ["第1篇 基础", "第1章 概述", "1.1 背景", "第2篇 应用",
         "第3章 设计", "3.1 方法"]
m2 = build_toc_level_model(book2)
s2 = _discover_numbering_scheme(book2)
for t, expect in (("第1篇 基础", 1), ("第1章 概述", 2), ("第2篇 应用", 1),
                  ("第3章 设计", 2)):
    tok = t.split(" ")[0]
    check(f"篇/章 {t!r} scheme==resolve=={expect}",
          s2.get(tok) == resolve_toc_level(t, m2) == expect,
          f"scheme={s2.get(tok)} resolve={resolve_toc_level(t, m2)}")

# _matches_top_family: true top-level only (节 is not top-level).
check("第1篇 matches top family", gjt._matches_top_family("第1篇 基础", m2) is True)
check("第1章 not top when 篇 present",
      gjt._matches_top_family("第1章 概述", m2) is False)
check("plain '1 范围' matches top family",
      gjt._matches_top_family("1 范围", model) is True)
check("no model -> no top match", gjt._matches_top_family("1 范围", None) is False)

# ── 7. cross_validate_toc_pages: refine MinerU page_type annotations ──
# MinerU can (a) MISS the real single-page "目 次" TOC (label it cover/
# half_title) and (b) FALSE-POSITIVE on table-heavy body pages (label them
# toc).  cross_validate_toc_pages must add the missed strong TOC page and
# demote the sparse header-less toc ranges, without touching legit TOCs.
print("\ncross_validate_toc_pages (MinerU 标注交叉验证)")
from page_type_detect import (
    cross_validate_toc_pages,
    PAGE_TYPE_TOC,
    PAGE_TYPE_BODY,
    PAGE_TYPE_COVER,
)

# Real single-page TOC (p2): explicit header + dense dot-leader lines -> strong
real_toc_blocks = [
    {"id": 0, "type": "text", "content": "目 次",
     "page": 2, "bbox": [0.455, 0.150, 0.566, 0.175]},
    {"id": 1, "type": "text", "content": toc_content,
     "page": 2, "bbox": [0.085, 0.200, 0.915, 0.850]},
]
# Body false-positive pages (p32-34): chapter headings, no dot leaders, no header
body_fp_blocks = [
    {"id": 10, "type": "text", "content": "12 电容器",
     "page": 32, "bbox": [0.1, 0.1, 0.9, 0.15]},
    {"id": 11, "type": "text", "content": "12.1 框架式并联电容器",
     "page": 32, "bbox": [0.1, 0.2, 0.9, 0.25]},
    {"id": 12, "type": "text", "content": "12.2 集合式电容器",
     "page": 33, "bbox": [0.1, 0.1, 0.9, 0.15]},
    {"id": 13, "type": "text", "content": "12.3 断路器断口并联电容器",
     "page": 34, "bbox": [0.1, 0.1, 0.9, 0.15]},
]
xval_blocks = real_toc_blocks + body_fp_blocks

# S1: MinerU misses p2 (cover) + false-positives p32-34 (toc) -> the exact
#     Q/GDW 11447 failure mode.
pt = {2: PAGE_TYPE_COVER, 32: PAGE_TYPE_TOC, 33: PAGE_TYPE_TOC, 34: PAGE_TYPE_TOC}
check("S1 changed", cross_validate_toc_pages(xval_blocks, pt) is True)
check("S1 p2 added as toc", pt.get(2) == PAGE_TYPE_TOC, repr(pt.get(2)))
check("S1 p32 demoted to body", pt.get(32) == PAGE_TYPE_BODY, repr(pt.get(32)))
check("S1 p33 demoted to body", pt.get(33) == PAGE_TYPE_BODY, repr(pt.get(33)))
check("S1 p34 demoted to body", pt.get(34) == PAGE_TYPE_BODY, repr(pt.get(34)))

# S2: MinerU already correct (p2=toc) -> idempotent, no spurious change.
pt2 = {2: PAGE_TYPE_TOC}
check("S2 no change when already correct",
      cross_validate_toc_pages(real_toc_blocks, pt2) is False)
check("S2 p2 stays toc", pt2.get(2) == PAGE_TYPE_TOC, repr(pt2.get(2)))

# S3: MinerU labelled no toc page -> full heuristic fallback (Case A).
pt3 = {2: PAGE_TYPE_COVER, 32: PAGE_TYPE_BODY}
check("S3 fallback changed", cross_validate_toc_pages(xval_blocks, pt3) is True)
check("S3 fallback adds strong p2", pt3.get(2) == PAGE_TYPE_TOC, repr(pt3.get(2)))

# S4: legit multi-page TOC (header p1 + dense p2,p3) must NOT be demoted.
multi_toc_blocks = [
    {"id": 20, "type": "text", "content": "目 录",
     "page": 1, "bbox": [0.4, 0.1, 0.6, 0.15]},
    {"id": 21, "type": "text", "content": toc_content,
     "page": 1, "bbox": [0.1, 0.2, 0.9, 0.9]},
    {"id": 22, "type": "text", "content": toc_content,
     "page": 2, "bbox": [0.1, 0.1, 0.9, 0.9]},
    {"id": 23, "type": "text", "content": toc_content,
     "page": 3, "bbox": [0.1, 0.1, 0.9, 0.9]},
]
pt4 = {1: PAGE_TYPE_TOC, 2: PAGE_TYPE_TOC, 3: PAGE_TYPE_TOC}
cross_validate_toc_pages(multi_toc_blocks, pt4)
check("S4 multi-page TOC kept",
      all(pt4.get(p) == PAGE_TYPE_TOC for p in (1, 2, 3)), repr(pt4))

# S5: safety net - a single sparse toc range with no strong page must NOT be
#     demoted to zero toc pages (keep the questionable TOC over having none).
sparse_blocks = [
    {"id": 30, "type": "text",
     "content": "3.1 额定电压 …… 5\n3.2 额定电流 …… 6",
     "page": 10, "bbox": [0.1, 0.1, 0.9, 0.3]},
]
pt5 = {10: PAGE_TYPE_TOC}
cross_validate_toc_pages(sparse_blocks, pt5)
check("S5 never demote to zero toc pages",
      pt5.get(10) == PAGE_TYPE_TOC, repr(pt5.get(10)))

# ── 8. Appendix lines whose title starts with a digit ───────────
# Defect (Q/GDW 11447—2024, Appendix D/E): TOC_LINE_PATTERN had no 附录
# alternative, so "附录 D（资料性） 35 kV 及以下…接地方法 …… 46" matched from
# the embedded digit "35" and the extracted title lost its "附录 D（资料性）"
# prefix (and "附录 E（资料性） GB 2536《电工流体…》… 47" was truncated at
# "2536").  The 附录 prefix must win over the bare-digit alternative.
print("\nAppendix lines with digit-leading titles")
from page_type_detect import TOC_LINE_PATTERN

_app_d_line = "附录 D（资料性） 35 kV 及以下电压等级交联聚乙烯电缆附件中金属层的接地方法 …… 46"
_app_e_line = "附录 E（资料性） GB 2536《电工流体 变压器和开关用的未使用过的矿物绝缘油》的标准要求 …… 47"
_m = TOC_LINE_PATTERN.search(_app_d_line)
check("Pattern matches 附录 D line from the 附录 prefix",
      _m is not None and _m.group().startswith("附录"),
      repr(_m.group() if _m else None))
_m = TOC_LINE_PATTERN.search(_app_e_line)
check("Pattern matches 附录 E line from the 附录 prefix",
      _m is not None and _m.group().startswith("附录"),
      repr(_m.group() if _m else None))

# End-to-end: the full appendix titles survive extraction.
_app_blocks = [
    {"id": 0, "type": "text", "content": "目 次",
     "page": 2, "bbox": [0.455, 0.150, 0.566, 0.175]},
    {"id": 1, "type": "text",
     "content": "20 接地电阻器 …… 40\n"
                "附录 A（规范性） 断路器操动机构的试验 …… 41\n"
                + _app_d_line + "\n"
                + _app_e_line + "\n"
                "编制说明 …… 51",
     "page": 2, "bbox": [0.085, 0.200, 0.915, 0.850]},
]
annotate_blocks_with_page_type(_app_blocks, {2: "toc"})
_app_entries = extract_toc_entries_from_blocks(_app_blocks)
_app_titles = {e["title"] for e in _app_entries}
check("附录 D full title kept",
      "附录 D（资料性） 35 kV 及以下电压等级交联聚乙烯电缆附件中金属层的接地方法"
      in _app_titles, repr(_app_titles))
check("附录 E full title kept",
      "附录 E（资料性） GB 2536《电工流体 变压器和开关用的未使用过的矿物绝缘油》的标准要求"
      in _app_titles, repr(_app_titles))
check("No digit-truncated 附录 D entry",
      not any(t.startswith("35 kV") for t in _app_titles), repr(_app_titles))
check("No GB-number-truncated 附录 E entry",
      not any(t.startswith("2536") for t in _app_titles), repr(_app_titles))
check("附录 D level 1",
      any(e["title"].startswith("附录 D") and e["level"] == 1 for e in _app_entries),
      repr([e for e in _app_entries if e["title"].startswith("附录 D")]))
check("附录 E level 1",
      any(e["title"].startswith("附录 E") and e["level"] == 1 for e in _app_entries),
      repr([e for e in _app_entries if e["title"].startswith("附录 E")]))

# OCR split the appendix line across two lines: the digit-leading title part
# must be absorbed into the page-less "附录 X" line, not become a new entry.
_split_blocks = [
    {"id": 0, "type": "text", "content": "目 次",
     "page": 2, "bbox": [0.455, 0.150, 0.566, 0.175]},
    {"id": 1, "type": "text",
     "content": "20 接地电阻器 …… 40\n"
                "附录 D（资料性）\n"
                "35 kV 及以下电压等级交联聚乙烯电缆附件中金属层的接地方法 …… 46\n"
                "编制说明 …… 51",
     "page": 2, "bbox": [0.085, 0.200, 0.915, 0.850]},
]
annotate_blocks_with_page_type(_split_blocks, {2: "toc"})
_split_entries = extract_toc_entries_from_blocks(_split_blocks)
_split_titles = {e["title"]: e for e in _split_entries}
check("Split 附录 D line rejoined",
      "附录 D（资料性） 35 kV 及以下电压等级交联聚乙烯电缆附件中金属层的接地方法"
      in _split_titles, repr(list(_split_titles)))
check("Split 附录 D page = 46",
      _split_titles.get("附录 D（资料性） 35 kV 及以下电压等级交联聚乙烯电缆附件中金属层的接地方法", {})
      .get("page") == 46, repr(_split_titles))
check("编制说明 stays a separate entry",
      "编制说明" in _split_titles, repr(list(_split_titles)))

# Safety: the digit-continuation rule must NOT absorb a following appendix
# line — "附录 E …" after a page-less "附录 D（资料性）" is a separate entry.
_safe_blocks = [
    {"id": 0, "type": "text", "content": "目 次",
     "page": 2, "bbox": [0.455, 0.150, 0.566, 0.175]},
    {"id": 1, "type": "text",
     "content": "20 接地电阻器 …… 40\n"
                "附录 D（资料性）\n"
                + _app_e_line,
     "page": 2, "bbox": [0.085, 0.200, 0.915, 0.850]},
]
annotate_blocks_with_page_type(_safe_blocks, {2: "toc"})
_safe_entries = extract_toc_entries_from_blocks(_safe_blocks)
_safe_titles = {e["title"] for e in _safe_entries}
check("Following 附录 E line not absorbed into 附录 D",
      "附录 E（资料性） GB 2536《电工流体 变压器和开关用的未使用过的矿物绝缘油》的标准要求"
      in _safe_titles
      and not any(t.startswith("附录 D") and "附录 E" in t for t in _safe_titles),
      repr(_safe_titles))

# ── Summary ──────────────────────────────────────────────────────
print("\n" + "=" * 50)
print(f"  {passed} passed, {failed} failed, {passed + failed} total")


def test_script_checks_passed():
    """The checks above run at import; surface any failure to pytest."""
    assert failed == 0, f"{failed} check(s) failed - see the printed output above"


if __name__ == "__main__":
    if failed:
        print("  FAILURES:", failed)
        sys.exit(1)
    print("  All Q/GDW 11447 TOC tests passed ✓")
