#!/usr/bin/env python3
"""Integration test: full pipeline validation for reference extraction.

Usage:
    .venv/bin/python3 post_processing/selftest_reference.py

This test validates:
1. Reference page type detection (PAGE_TYPE_REFERENCE constant + patterns)
2. Reference entry extraction from simulated reference blocks
3. Output format correctness (reference.entries in final JSON)
4. Edge cases (no reference pages, empty input, mixed page types)

NOTE: The test data at ~/.TraceView/978-7-111-74324-8_1-1_2 does NOT
contain reference pages in its current slice (only front matter + Ch.1).
When reference page data becomes available, extend the test with actual
end-to-end pipeline verification.
"""

import json, os, sys, tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  {'✓' if condition else '✗'} {name}")
    else: FAIL += 1; print(f"  ✗ {name}  {detail}")


print("=" * 60)
print("  Integration Test: Reference Extraction Pipeline")
print("=" * 60)

# ── 1. Constants & Pattern Validation ──────────────────────────
print("\n1. Reference Page Type Constants")
from post_processing.page_type_detect import (
    PAGE_TYPE_REFERENCE,
    PAGE_TYPE_BODY,
    PAGE_TYPE_TOC,
    REFERENCE_PATTERNS,
    extract_reference_entries_from_blocks,
    _parse_reference_entry,
    _is_ref_entry_start,
    _line_ends_ref,
)

check("PAGE_TYPE_REFERENCE defined", PAGE_TYPE_REFERENCE == "reference")
check("REFERENCE_PATTERNS is list", isinstance(REFERENCE_PATTERNS, list))
check("REFERENCE_PATTERNS has entries", len(REFERENCE_PATTERNS) >= 3)

# Verify each pattern is a compiled regex
for i, pat in enumerate(REFERENCE_PATTERNS):
    check(f"Pattern {i} is compiled regex", hasattr(pat, "search"))

# ── 2. Reference Pattern Matching ─────────────────────────────
print("\n2. Reference Pattern Matching")

# Test citation format [1] [Author — expects author name IN brackets
pat_citation = REFERENCE_PATTERNS[0]
check("Match [1] [Smith", pat_citation.search("[1] [Smith J. Title[J].") is not None)
check("Match [12] [Zhang", pat_citation.search("[12] [张三] 标题．") is not None)
check("Match [1][Author (no space)", pat_citation.search("[1][Author] Title.") is not None)
check("No match author without brackets", pat_citation.search("[1] Smith J. Title[J].") is None)
check("No match plain text", pat_citation.search("Normal paragraph text.") is None)
check("No match mid-sentence", pat_citation.search("See [1] for details") is None)

# Test Chinese keyword
pat_chinese = REFERENCE_PATTERNS[1]
check("Match 参考文献", pat_chinese.search("参考文献") is not None)
check("Match contains 参考文献", pat_chinese.search("本章参考文献如下") is not None)

# Test English keyword
pat_english = REFERENCE_PATTERNS[2]
check("Match References", pat_english.search("References") is not None)
check("Match REFERENCES", pat_english.search("REFERENCES") is not None)

# ── 3. Edge Cases ─────────────────────────────────────────────
print("\n3. Edge Cases")

# Empty input
check("Empty blocks", extract_reference_entries_from_blocks([]) == [])

# No reference pages
check("No ref pages", extract_reference_entries_from_blocks([
    {"id": 1, "type": "text", "content": "hello", "page": 1,
     "bbox": [0,0,1,1], "page_type": PAGE_TYPE_BODY}
]) == [])

# Single reference entry
single = extract_reference_entries_from_blocks([
    {"id": 1, "type": "text", "content": "[1] Author. Title[J]. Journal, 2020.",
     "page": 100, "bbox": [0.1, 0.1, 0.9, 0.15], "page_type": PAGE_TYPE_REFERENCE},
])
check("Single entry", len(single) == 1)
check("Single entry id", single[0]["id"] == 1)

# Reference page with title block (should not extract the title)
mixed = extract_reference_entries_from_blocks([
    {"id": 1, "type": "title", "content": "参考文献",
     "page": 100, "bbox": [0.1, 0.05, 0.3, 0.1], "page_type": PAGE_TYPE_REFERENCE},
    {"id": 2, "type": "text", "content": "[1] Author. Title[J]. Journal, 2020.",
     "page": 100, "bbox": [0.1, 0.15, 0.9, 0.2], "page_type": PAGE_TYPE_REFERENCE},
])
check("Title block filtered", len(mixed) == 1, f"got {len(mixed)}")

# Empty content blocks mixed in
empty_mixed = extract_reference_entries_from_blocks([
    {"id": 1, "type": "text", "content": "",
     "page": 100, "bbox": [0.1, 0.1, 0.9, 0.15], "page_type": PAGE_TYPE_REFERENCE},
    {"id": 2, "type": "text", "content": "[1] Author. Title[J]. Journal, 2020.",
     "page": 100, "bbox": [0.1, 0.2, 0.9, 0.25], "page_type": PAGE_TYPE_REFERENCE},
])
check("Empty block skipped", len(empty_mixed) == 1)

# Very short text (garbage)
short = extract_reference_entries_from_blocks([
    {"id": 1, "type": "text", "content": "ab",
     "page": 100, "bbox": [0.1, 0.1, 0.9, 0.15], "page_type": PAGE_TYPE_REFERENCE},
])
check("Short text filtered", len(short) == 0, f"got {len(short)}")

# ── 4. Continuation Absorb ────────────────────────────────────
print("\n4. Continuation Absorb (Multi-line References)")

# Simulate a reference split across 3 blocks
continuation_blocks = [
    {"id": 1, "type": "text",
     "content": "[1] 张三，李四，王五，赵六，孙七．基于深度学习的液压系统故障诊断方法",
     "page": 100, "bbox": [0.1, 0.1, 0.9, 0.15], "page_type": PAGE_TYPE_REFERENCE},
    {"id": 2, "type": "text",
     "content": "研究[J]．机械工程学报，2020，56(2)：100-110．",
     "page": 100, "bbox": [0.1, 0.2, 0.9, 0.25], "page_type": PAGE_TYPE_REFERENCE},
]
entries = extract_reference_entries_from_blocks(continuation_blocks)
check("Absorbed to 1 entry", len(entries) == 1, f"got {len(entries)}")
if entries:
    check("Absorbed has full title", "故障诊断方法" in entries[0].get("title", "") and "研究" in entries[0].get("title", ""))
    check("Absorbed has year", entries[0].get("year") == "2020")
    check("Absorbed has pages", entries[0].get("pages") == "100-110")

# ── 5. Multiple Reference Entries ─────────────────────────────
print("\n5. Multiple Reference Entries")

multi_blocks = [
    {"id": 1, "type": "text",
     "content": "[1] Author A. Title A[J]. Journal A, 2020, 10(1): 1-10.",
     "page": 100, "bbox": [0.1, 0.1, 0.9, 0.15], "page_type": PAGE_TYPE_REFERENCE},
    {"id": 2, "type": "text",
     "content": "[2] Author B. Title B[M]. Publisher B, 2019.",
     "page": 100, "bbox": [0.1, 0.2, 0.9, 0.25], "page_type": PAGE_TYPE_REFERENCE},
    {"id": 3, "type": "text",
     "content": "[3] Author C, Author D. Title C[C]// Proc. Conf. 2018: 50-60.",
     "page": 100, "bbox": [0.1, 0.3, 0.9, 0.35], "page_type": PAGE_TYPE_REFERENCE},
    {"id": 4, "type": "text",
     "content": "[4] Author E. Title E[D]. University U, 2017.",
     "page": 100, "bbox": [0.1, 0.4, 0.9, 0.45], "page_type": PAGE_TYPE_REFERENCE},
    {"id": 5, "type": "text",
     "content": "[5] Author F. Title F[EB/OL]. https://example.com, 2016.",
     "page": 100, "bbox": [0.1, 0.5, 0.9, 0.55], "page_type": PAGE_TYPE_REFERENCE},
]

entries = extract_reference_entries_from_blocks(multi_blocks)
check("5 entries", len(entries) == 5, f"got {len(entries)}")

ids = [e["id"] for e in entries]
check("Sequential ids", ids == [1, 2, 3, 4, 5], f"got {ids}")

types = [e["ref_type"] for e in entries]
check("Type tags", types == ["J", "M", "C", "D", "EB/OL"], f"got {types}")

# ── 6. Output Format Validation ───────────────────────────────
print("\n6. Output Format Validation")

entry = _parse_reference_entry("[1] 作者A．标题B[J]．期刊C，2020，10(1)：1-10．")
required_fields = ["id", "raw_text", "authors", "title", "ref_type",
                   "journal_or_publisher", "year", "volume", "issue",
                   "pages", "doi", "url"]
for field in required_fields:
    check(f"Has field '{field}'", field in entry, f"missing: {field}")

check("id is int", isinstance(entry["id"], int))
check("raw_text is str", isinstance(entry["raw_text"], str))
check("raw_text non-empty", len(entry["raw_text"]) > 0)

# ── 7. Integration with get_json_tree output ──────────────────
print("\n7. Integration with get_json_tree.py")

from get_json_tree import build_tree_from_raw

# Simulate inference output with reference data
raw_data = {
    "blocks": [
        {"id": 1, "type": "text", "content": "[1] Author. Title[J]. Journal, 2020.",
         "page": 100, "bbox": [0.1, 0.1, 0.9, 0.15], "level": -1, "contd": -1,
         "image": -1, "page_type": PAGE_TYPE_REFERENCE},
    ],
    "toc": {"ranges": [], "entries": [], "page_types": {}},
    "reference": {
        "entries": [
            {"id": 1, "raw_text": "[1] Author. Title[J]. Journal, 2020.",
             "authors": "Author", "title": "Title", "ref_type": "J",
             "journal_or_publisher": "Journal", "year": "2020",
             "volume": None, "issue": None, "pages": None,
             "doi": None, "url": None, "page": 100, "block_index": [1]},
        ]
    },
}

output = build_tree_from_raw(raw_data)
check("Output has 'reference'", "reference" in output)
check("Reference has 'entries'", "entries" in output["reference"])
check("Reference entries count", len(output["reference"]["entries"]) == 1)
check("Reference entry fields preserved",
      output["reference"]["entries"][0]["id"] == 1
      and output["reference"]["entries"][0]["ref_type"] == "J")

# ── 8. No reference data → no reference output ────────────────
print("\n8. No Reference Data Handling")

raw_no_ref = {
    "blocks": [
        {"id": 1, "type": "text", "content": "Normal body text",
         "page": 1, "bbox": [0.1, 0.1, 0.9, 0.15], "level": -1, "contd": -1,
         "image": -1, "page_type": PAGE_TYPE_BODY},
    ],
    "toc": {"ranges": [], "entries": [], "page_types": {}},
}

output_no_ref = build_tree_from_raw(raw_no_ref)
check("No reference when absent", "reference" not in output_no_ref)

# ── Summary ───────────────────────────────────────────────────
print(f"\n{'='*60}")
print(f"  RESULTS: {PASS} passed, {FAIL} failed, {PASS+FAIL} total")
if PASS + FAIL > 0:
    print(f"  Rate: {PASS/(PASS+FAIL)*100:.1f}%")
print("=" * 60)
if FAIL > 0:
    sys.exit(1)
