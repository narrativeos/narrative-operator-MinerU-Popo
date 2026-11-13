#!/usr/bin/env python3
"""Regression tests for table/figure caption filtering in TOC extraction.

Root cause (GBT+10228-2023): the TOC page lists individual tables
("表 1 6 kV ... 2", "表 2 ... 3", ...).  The "表" prefix is stripped from the
cleaned title, leaving "1 6 kV ..." which looks like a numbered chapter.  These
fake entries dilute the flat-numbered chapter run, so ``_run_is_flat_numbered``
returns False and the L4/L5 regression rules demote the REAL chapters (1-7) to
level 2.  With 前言 left at level 1, ``_compute_page_ranges`` then treats 前言
as the parent of every chapter and gives it page_range [3, 11] instead of
[3, 3].

The fix filters table/figure captions (origin starting with 表/图 + digit) out
of the TOC entries before level validation.  These tests pin that behaviour.
"""

import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from page_type_detect import (
    _is_toc_table_figure_caption,
    extract_toc_entries_from_blocks,
    _run_is_flat_numbered,
)

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  PASS  {name}")
    else: FAIL += 1; print(f"  FAIL  {name}  {detail}")


# ── 1. _is_toc_table_figure_caption unit tests ─────────────────
print("\n_is_toc_table_figure_caption")

check("表 1 caption detected", _is_toc_table_figure_caption("表 1 6 kV 级配电变压器 …… 2") is True)
check("表1 caption (no space) detected", _is_toc_table_figure_caption("表1 数据") is True)
check("图 3 caption detected", _is_toc_table_figure_caption("图 3 结构示意 …… 5") is True)
check("图2 caption (no space) detected", _is_toc_table_figure_caption("图2 流程图") is True)
check("chapter '1 范围' NOT a caption", _is_toc_table_figure_caption("1 范围 …… 1") is False)
check("chapter '6 检验规则' NOT a caption", _is_toc_table_figure_caption("6 检验规则及方法 …… 7") is False)
check("'表格说明' section NOT a caption", _is_toc_table_figure_caption("表格说明") is False)
check("'图表' section NOT a caption", _is_toc_table_figure_caption("图表") is False)
check("'表' alone NOT a caption", _is_toc_table_figure_caption("表") is False)
check("empty origin NOT a caption", _is_toc_table_figure_caption("") is False)
check("None origin NOT a caption", _is_toc_table_figure_caption(None) is False)


# ── 2. extract_toc_entries_from_blocks filters captions ────────
print("\nextract_toc_entries_from_blocks filters table/figure captions")

def _block(bid, text, level=-1):
    return {"id": bid, "type": "text", "content": text, "level": level,
            "page": 2, "page_type": "toc", "bbox": [0.1, 0.1, 0.9, 0.2]}

# A TOC page with a foreword, 7 real chapters, and 7 table captions
# (the GBT+10228 layout).  The table captions' "表" prefix is stripped by
# _clean_toc_title, so their titles look like numbered chapters.
toc_text = (
    "前言 …… III\n"
    "1 范围 …… 1\n"
    "2 规范性引用文件 …… 1\n"
    "3 术语和定义 …… 1\n"
    "4 性能参数 …… 1\n"
    "5 技术要求 …… 7\n"
    "6 检验规则及方法 …… 7\n"
    "7 标志、包装、运输和贮存 …… 8\n"
    "表 1 6 kV、10 kV 级 30 kVA～2 500 kVA 无励磁调压配电变压器 …… 2\n"
    "表 2 6 kV、10 kV 级 630 kVA～6 300 kVA 无励磁调压电力变压器 …… 3\n"
    "表 3 6 kV、10 kV 级 315 kVA～2 500 kVA 有载调压配电变压器 …… 4\n"
    "表 4 20 kV 级 50 kVA～2 500 kVA 无励磁调压配电变压器 …… 4\n"
    "表 5 35 kV 级 50 kVA～2 500 kVA 无励磁调压配电变压器 …… 5\n"
    "表 6 35 kV 级 800 kVA～2 5000 kVA 无励磁调压电力变压器 …… 6\n"
    "表 7 35 kV 级 2 000 kVA～2 5000 kVA 有载调压电力变压器 …… 6\n"
)
blocks = [_block(0, "目次", 2), _block(1, toc_text, -1)]
entries = extract_toc_entries_from_blocks(blocks)
titles = [e["title"] for e in entries]

check("8 entries (foreword + 7 chapters), captions dropped",
      len(entries) == 8, f"got {len(entries)}: {titles}")
check("no table caption leaked",
      not any(t.startswith(("6 kV", "10 kV", "20 kV", "35 kV")) for t in titles),
      f"leaked: {[t for t in titles if t.startswith(('6 kV','10 kV','20 kV','35 kV'))]}")
check("前言 present", "前言" in titles)
check("1 范围 present", "1 范围" in titles)
check("7 标志、包装、运输和贮存 present", "7 标志、包装、运输和贮存" in titles)

# The real chapters must NOT be demoted to level 2 by the regression rules —
# with the captions gone, the flat-numbered guard protects them at level 1.
by_title = {e["title"]: e for e in entries}
check("1 范围 stays level 1 (not demoted)", by_title.get("1 范围", {}).get("level") == 1,
      f"level={by_title.get('1 范围', {}).get('level')}")
check("7 标志 stays level 1 (not demoted)", by_title.get("7 标志、包装、运输和贮存", {}).get("level") == 1,
      f"level={by_title.get('7 标志、包装、运输和贮存', {}).get('level')}")
check("flat-numbered guard now True", _run_is_flat_numbered(entries, 0, len(entries)) is True)


# ── 3. A TOC with NO captions is unaffected ────────────────────
print("\nTOC without captions is unaffected")

plain_text = "前言 …… III\n1 范围 …… 1\n2 术语 …… 1\n3 要求 …… 2\n"
plain_blocks = [_block(0, "目次", 2), _block(1, plain_text, -1)]
plain_entries = extract_toc_entries_from_blocks(plain_blocks)
check("plain TOC keeps all 4 entries", len(plain_entries) == 4,
      f"got {len(plain_entries)}: {[e['title'] for e in plain_entries]}")


# ── Summary ────────────────────────────────────────────────────
print(f"\n{'='*50}")
print(f"  {PASS} passed, {FAIL} failed, {PASS+FAIL} total")


def test_script_checks_passed():
    """The checks above run at import; surface any failure to pytest."""
    assert FAIL == 0, f"{FAIL} check(s) failed - see the printed output above"


if __name__ == "__main__":
    if FAIL > 0:
        print(f"  FAILURES: {FAIL}")
        sys.exit(1)
