#!/usr/bin/env python3
"""Unit tests for _normalize_toc_pages in get_json_tree.py."""

import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from get_json_tree import _normalize_toc_pages, is_promoted_source

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  PASS  {name}")
    else: FAIL += 1; print(f"  FAIL  {name}  {detail}")


# ── Single-page document: additive offset ─────────────────────
print("\nSingle-page document (additive offset)")
entries_single = [
    {"title": "第1章 概述", "level": 1, "page": 10, "content_page": 10,
     "source": "original", "linked_body_page": 25, "linked_score": 1.0},
    {"title": "第2章 原理", "level": 1, "page": 20, "content_page": 20,
     "source": "original", "linked_body_page": 35, "linked_score": 1.0},
    {"title": "第3章 应用", "level": 1, "page": 30, "content_page": 30,
     "source": "original", "linked_body_page": None, "linked_score": None},
    {"title": "附录A", "level": 2, "page": 50, "content_page": 50,
     "source": "body_promoted", "linked_body_page": 50, "linked_score": 1.0},
]
offset, is_dp = _normalize_toc_pages(entries_single)
check("Offset computed (15)", offset == 15, f"got {offset}")
check("Not double-page", is_dp is False)
check("Linked ch1 page = 25", entries_single[0]["page"] == 25, f"got {entries_single[0]['page']}")
check("Linked ch2 page = 35", entries_single[1]["page"] == 35, f"got {entries_single[1]['page']}")
check("Unlinked ch3 page = 30+15=45", entries_single[2]["page"] == 45, f"got {entries_single[2]['page']}")
check("Promoted page = 50 (unchanged)", entries_single[3]["page"] == 50, f"got {entries_single[3]['page']}")
check("content_page ch1 preserved", entries_single[0]["content_page"] == 10)
check("content_page ch3 preserved", entries_single[2]["content_page"] == 30)
# Promoted entries: content_page unified to the printed page (PDF page 50
# minus offset 15 = printed page 35 estimate).
check("content_page promoted = printed estimate (50-15=35)",
      entries_single[3]["content_page"] == 35,
      f"got {entries_single[3]['content_page']}")


# ── Double-page magazine: formula ─────────────────────────────
print("\nDouble-page magazine (formula)")
entries_double = [
    {"title": "Article A", "level": 1, "page": 10, "content_page": 10,
     "source": "original", "linked_body_page": 5, "linked_score": 1.0},
    {"title": "Article B", "level": 1, "page": 20, "content_page": 20,
     "source": "original", "linked_body_page": 10, "linked_score": 1.0},
    {"title": "Article C", "level": 1, "page": 30, "content_page": 30,
     "source": "original", "linked_body_page": None, "linked_score": None},
]
offset, is_dp = _normalize_toc_pages(entries_double)
check("Detected double-page", is_dp is True, f"is_dp={is_dp}")
check("k = 0", offset == 0, f"got {offset}")
check("Linked A page = 5", entries_double[0]["page"] == 5, f"got {entries_double[0]['page']}")
check("Unlinked C page = 30//2=15", entries_double[2]["page"] == 15, f"got {entries_double[2]['page']}")


# ── Double-page with k=1 ──────────────────────────────────────
print("\nDouble-page magazine (k=1)")
entries_k1 = [
    {"title": "A", "level": 1, "page": 11, "content_page": 11,
     "source": "original", "linked_body_page": 5, "linked_score": 1.0},
    {"title": "B", "level": 1, "page": 21, "content_page": 21,
     "source": "original", "linked_body_page": 10, "linked_score": 1.0},
    {"title": "C", "level": 1, "page": 31, "content_page": 31,
     "source": "original", "linked_body_page": None, "linked_score": None},
]
offset, is_dp = _normalize_toc_pages(entries_k1)
check("Detected double-page (k=1)", is_dp is True)
check("k = 1", offset == 1, f"got {offset}")
check("Linked A page = 5", entries_k1[0]["page"] == 5, f"got {entries_k1[0]['page']}")
check("Unlinked C page = (31-1)//2=15", entries_k1[2]["page"] == 15, f"got {entries_k1[2]['page']}")


# ── No reliable links: offset = 0 ─────────────────────────────
print("\nNo reliable links (offset = 0)")
entries_nolink = [
    {"title": "X", "level": 1, "page": 10, "content_page": 10,
     "source": "original", "linked_body_page": None, "linked_score": None},
    {"title": "Y", "level": 1, "page": 20, "content_page": 20,
     "source": "original", "linked_body_page": None, "linked_score": 0.3},
]
offset, is_dp = _normalize_toc_pages(entries_nolink)
check("Offset = 0", offset == 0, f"got {offset}")
check("Not double-page", is_dp is False)
check("X page = 10+0=10", entries_nolink[0]["page"] == 10, f"got {entries_nolink[0]['page']}")
check("Y page = 20+0=20", entries_nolink[1]["page"] == 20, f"got {entries_nolink[1]['page']}")


# ── Low score entries excluded from offset calc ───────────────
print("\nLow score entries excluded from offset")
entries_low = [
    {"title": "A", "level": 1, "page": 10, "content_page": 10,
     "source": "original", "linked_body_page": 25, "linked_score": 1.0},
    {"title": "B", "level": 1, "page": 20, "content_page": 20,
     "source": "original", "linked_body_page": 99, "linked_score": 0.5},
]
offset, _ = _normalize_toc_pages(entries_low)
check("Offset from A only (15)", offset == 15, f"got {offset}")


# ── Promoted entries don't contribute to offset ───────────────
print("\nPromoted entries excluded from offset")
entries_promo = [
    {"title": "A", "level": 1, "page": 10, "content_page": 10,
     "source": "original", "linked_body_page": 25, "linked_score": 1.0},
    {"title": "B", "level": 2, "page": 30, "content_page": 30,
     "source": "body_promoted", "linked_body_page": 30, "linked_score": 1.0},
]
offset, _ = _normalize_toc_pages(entries_promo)
check("Offset from original only (15)", offset == 15, f"got {offset}")
check("Promoted page unchanged (30)", entries_promo[1]["page"] == 30)


# ── page=0 entries stay 0 ─────────────────────────────────────
print("\npage=0 entries stay 0")
entries_zero = [
    {"title": "A", "level": 1, "page": 10, "content_page": 10,
     "source": "original", "linked_body_page": 25, "linked_score": 1.0},
    {"title": "B", "level": 1, "page": 0, "content_page": 0,
     "source": "original", "linked_body_page": None, "linked_score": None},
]
_normalize_toc_pages(entries_zero)
check("Zero page stays 0", entries_zero[1]["page"] == 0, f"got {entries_zero[1]['page']}")


# ── Summary ──────────────────────────────────────────────────
print(f"\n{'='*50}")
print(f"  {PASS} passed, {FAIL} failed, {PASS+FAIL} total")


def test_script_checks_passed():
    """The checks above run at import; surface any failure to pytest."""
    assert FAIL == 0, f"{FAIL} check(s) failed - see the printed output above"


if __name__ == "__main__":
    if FAIL > 0:
        print(f"  FAILURES: {FAIL}")
        sys.exit(1)
