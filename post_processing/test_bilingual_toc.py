#!/usr/bin/env python3
"""Unit tests for bilingual (second-language) TOC support."""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from page_type_detect import (
    _detect_line_language,
    _sanitize_page_numbers_by_language,
    _sanitize_page_numbers,
    extract_toc_entries_from_blocks,
    PAGE_TYPE_TOC,
)
from get_json_tree import align_toc_and_body

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  {detail}")


# ── 1. _detect_line_language ─────────────────────────────────────
print("\n=== 1. _detect_line_language ===")
check("pure Chinese", _detect_line_language("1 总 则") == "zh")
check("Chinese chapter", _detect_line_language("10 互感器") == "zh")
check("Chinese with English term", _detect_line_language("4.2.4 Big Dog四足机器人液压系统") == "zh")
check("pure English", _detect_line_language("1 General provisions") == "en")
check("English chapter", _detect_line_language("10 Instrument transformer") == "en")
check("English header", _detect_line_language("Contents") == "en")
check("Chinese header", _detect_line_language("目 次") == "zh")
check("pure number", _detect_line_language("123") == "unknown")
check("single latin letter", _detect_line_language("A") == "unknown")


# ── 2. _sanitize_page_numbers_by_language ────────────────────────
print("\n=== 2. _sanitize_page_numbers_by_language ===")
# Realistic bilingual TOC: Chinese pages are high & stable (90..107), then the
# English "Contents" restarts the page sequence at the low end (11..30).
# On the COMBINED list, the English first page (11) sits right after ~107, so
# its preceding-window median is ~105 and 11 is flagged as a reversal -> zeroed.
# Per-language sanitization keeps the English first page intact.
entries = [
    {"title": "90 章", "page": 90, "language": "zh"},
    {"title": "95 章", "page": 95, "language": "zh"},
    {"title": "100 章", "page": 100, "language": "zh"},
    {"title": "105 章", "page": 105, "language": "zh"},
    {"title": "107 章", "page": 107, "language": "zh"},
    {"title": "1 General provisions", "page": 11, "language": "en"},
    {"title": "2 Terms", "page": 15, "language": "en"},
    {"title": "3 Scope", "page": 20, "language": "en"},
    {"title": "4 Definitions", "page": 25, "language": "en"},
    {"title": "5 Requirements", "page": 30, "language": "en"},
]
_sanitize_page_numbers_by_language(entries)
en_first = entries[5]
check("English first page NOT zeroed (per-language)", en_first["page"] == 11,
      f"got page={en_first['page']} reliable={en_first.get('page_reliable')}")
check("Chinese pages intact",
      all(entries[i]["page"] == p for i, p in enumerate([90, 95, 100, 105, 107])),
      f"got {[entries[i]['page'] for i in range(5)]}")

old_entries = [
    {"title": "90 章", "page": 90},
    {"title": "95 章", "page": 95},
    {"title": "100 章", "page": 100},
    {"title": "105 章", "page": 105},
    {"title": "107 章", "page": 107},
    {"title": "1 General provisions", "page": 11},
    {"title": "2 Terms", "page": 15},
    {"title": "3 Scope", "page": 20},
    {"title": "4 Definitions", "page": 25},
    {"title": "5 Requirements", "page": 30},
]
_sanitize_page_numbers(old_entries)
check("OLD combined-list zeros English first page (demonstrates the bug)",
      old_entries[5]["page"] == 0,
      f"got page={old_entries[5]['page']}")


# ── 3. extract_toc_entries_from_blocks (language tagging) ────────
print("\n=== 3. extract_toc_entries_from_blocks language tagging ===")
blocks = [
    {"id": 1, "type": "text", "page": 7, "page_type": PAGE_TYPE_TOC,
     "content": "1 总 则 …… (11)\n2 术语和定义 …… (15)", "bbox": [0, 0, 100, 50], "level": -1},
    {"id": 2, "type": "text", "page": 9, "page_type": PAGE_TYPE_TOC,
     "content": "1 General provisions ...... (11)\n2 Terms and definitions ...... (15)",
     "bbox": [0, 0, 100, 50], "level": -1},
]
extracted = extract_toc_entries_from_blocks(blocks)
check("extracted some entries", len(extracted) >= 2, f"got {len(extracted)}")
langs = {e["title"]: e.get("language") for e in extracted}
has_zh = any(v == "zh" for v in langs.values())
has_en = any(v == "en" for v in langs.values())
check("has Chinese entries", has_zh, f"langs={langs}")
check("has English entries", has_en, f"langs={langs}")
check("every entry has a language field", all("language" in e for e in extracted))


# ── 4. align_toc_and_body (primary/secondary split) ──────────────
print("\n=== 4. align_toc_and_body primary/secondary split ===")
tree = {
    "children": [
        {"title": "1 总 则", "level": 1, "children": [],
         "location": [{"page": 11, "bbox": [0, 0, 100, 50]}], "block_index": [100]},
    ]
}
toc_data = {
    "entries": [
        {"title": "1 总 则", "level": 1, "page": 11, "language": "zh"},
        {"title": "2 术语和定义", "level": 1, "page": 15, "language": "zh"},
        {"title": "1 General provisions", "level": 1, "page": 11, "language": "en"},
        {"title": "2 Terms and definitions", "level": 1, "page": 15, "language": "en"},
    ],
    "primary_language": "zh",
}
result = align_toc_and_body(tree, toc_data)
final = result.get("entries", [])
final_langs = {e.get("language") for e in final}
check("final entries are primary (zh) only, no en", "en" not in final_langs,
      f"langs={final_langs}")
check("secondary_toc present", "secondary_toc" in result, f"keys={list(result.keys())}")
sec = result.get("secondary_toc", {})
check("secondary_toc language is en", sec.get("language") == "en", f"got {sec.get('language')}")
check("secondary_toc has 2 entries", len(sec.get("entries", [])) == 2,
      f"got {len(sec.get('entries', []))}")

toc_single = {
    "entries": [
        {"title": "1 总 则", "level": 1, "page": 11, "language": "zh"},
        {"title": "2 术语和定义", "level": 1, "page": 15, "language": "zh"},
    ],
    "primary_language": "zh",
}
res_single = align_toc_and_body(tree, toc_single)
check("single-language: no secondary_toc", "secondary_toc" not in res_single)


# ── Summary ──────────────────────────────────────────────────────
print(f"\n{'=' * 50}")
print(f"Bilingual TOC tests: {PASS} passed, {FAIL} failed")
print(f"{'=' * 50}")


def test_script_checks_passed():
    """The checks above run at import; surface any failure to pytest."""
    assert FAIL == 0, f"{FAIL} check(s) failed - see the printed output above"


if __name__ == "__main__":
    sys.exit(1 if FAIL else 0)
