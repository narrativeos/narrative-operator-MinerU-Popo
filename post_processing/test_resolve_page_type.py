#!/usr/bin/env python3
"""Tests for _resolve_page_type — mixed-page TOC detection via page_type_secondary."""

import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from page_type_detect import (
    PAGE_TYPE_TOC,
    PAGE_TYPE_BODY,
    PAGE_TYPE_COPYRIGHT,
    PAGE_TYPE_COVER,
    PAGE_TYPE_PREFACE,
)

# Inline the logic from _resolve_page_type for unit testing without heavy imports
_MINERU_TO_POPO_PAGE_TYPE = {
    "cover": PAGE_TYPE_COVER,
    "copyright": PAGE_TYPE_COPYRIGHT,
    "preface": PAGE_TYPE_PREFACE,
    "toc": PAGE_TYPE_TOC,
    "body": PAGE_TYPE_BODY,
    "appendix": "appendix",
    "reference": "reference",
    "half_title": PAGE_TYPE_COVER,
    "colophon": PAGE_TYPE_COVER,
    "back_cover": PAGE_TYPE_COVER,
    "acknowledgment": PAGE_TYPE_PREFACE,
    "chapter_start": PAGE_TYPE_BODY,
    "image_dominant": PAGE_TYPE_BODY,
    "blank": PAGE_TYPE_BODY,
    "index": "appendix",
    "glossary": "appendix",
}

def _map_mineru_page_type(mineru_pt):
    pt = (mineru_pt or "").strip().lower()
    if not pt:
        return PAGE_TYPE_BODY
    mapped = _MINERU_TO_POPO_PAGE_TYPE.get(pt)
    if mapped is None:
        return PAGE_TYPE_BODY
    return mapped

def _resolve_page_type(mineru_pt, mineru_pt_sec):
    pt = (mineru_pt or "").strip().lower()
    pt_sec = (mineru_pt_sec or "").strip().lower()
    if pt == "toc":
        return PAGE_TYPE_TOC
    if pt_sec == "toc":
        return PAGE_TYPE_TOC
    return _map_mineru_page_type(mineru_pt)

PASS = 0
FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")

# ── Primary is toc ─────────────────────────────────────────
print("\nPrimary is toc")
check("toc + empty", _resolve_page_type("toc", "") == PAGE_TYPE_TOC)
check("toc + copyright", _resolve_page_type("toc", "copyright") == PAGE_TYPE_TOC)
check("toc + body", _resolve_page_type("toc", "body") == PAGE_TYPE_TOC)
check("TOC uppercase", _resolve_page_type("TOC", "") == PAGE_TYPE_TOC)

# ── Secondary is toc (key scenario: mixed pages) ───────────
print("\nSecondary is toc (mixed pages)")
check("copyright + toc", _resolve_page_type("copyright", "toc") == PAGE_TYPE_TOC)
check("body + toc", _resolve_page_type("body", "toc") == PAGE_TYPE_TOC)
check("cover + toc", _resolve_page_type("cover", "toc") == PAGE_TYPE_TOC)
check("preface + toc", _resolve_page_type("preface", "toc") == PAGE_TYPE_TOC)
check("empty + toc", _resolve_page_type("", "toc") == PAGE_TYPE_TOC)
check("empty + Toc (case)", _resolve_page_type("", "Toc") == PAGE_TYPE_TOC)

# ── Neither is toc ─────────────────────────────────────────
print("\nNeither is toc")
check("copyright only", _resolve_page_type("copyright", "") == PAGE_TYPE_COPYRIGHT)
check("body only", _resolve_page_type("body", "") == PAGE_TYPE_BODY)
check("cover only", _resolve_page_type("cover", "") == PAGE_TYPE_COVER)
check("cover + copyright", _resolve_page_type("cover", "copyright") == PAGE_TYPE_COVER)
check("body + copyright", _resolve_page_type("body", "copyright") == PAGE_TYPE_BODY)

# ── Edge cases ─────────────────────────────────────────────
print("\nEdge cases")
check("both empty → body", _resolve_page_type("", "") == PAGE_TYPE_BODY)
check("unknown primary", _resolve_page_type("unknown", "") == PAGE_TYPE_BODY)
check("unknown + toc", _resolve_page_type("unknown", "toc") == PAGE_TYPE_TOC)


def _is_page_type(block, target_type):
    """Inline copy of _is_page_type for standalone testing."""
    pt = (block.get("page_type") or "").strip().lower()
    pt_sec = (block.get("mineru_page_type_secondary") or "").strip().lower()
    target = target_type.strip().lower()
    return pt == target or pt_sec == target


# ── _is_page_type (mixed-page detection for copyright/cover) ──
print("\n_is_page_type — copyright")
check("pure copyright", _is_page_type({"page_type": "copyright", "mineru_page_type_secondary": ""}, "copyright") == True)
check("toc + copyright secondary", _is_page_type({"page_type": "toc", "mineru_page_type_secondary": "copyright"}, "copyright") == True)
check("body + copyright secondary", _is_page_type({"page_type": "body", "mineru_page_type_secondary": "copyright"}, "copyright") == True)
check("pure toc not copyright", _is_page_type({"page_type": "toc", "mineru_page_type_secondary": ""}, "copyright") == False)
check("empty not copyright", _is_page_type({"page_type": "", "mineru_page_type_secondary": ""}, "copyright") == False)

print("\n_is_page_type — cover")
check("pure cover", _is_page_type({"page_type": "cover", "mineru_page_type_secondary": ""}, "cover") == True)
check("copyright + cover secondary", _is_page_type({"page_type": "copyright", "mineru_page_type_secondary": "cover"}, "cover") == True)
check("body + cover secondary", _is_page_type({"page_type": "body", "mineru_page_type_secondary": "cover"}, "cover") == True)
check("pure toc not cover", _is_page_type({"page_type": "toc", "mineru_page_type_secondary": ""}, "cover") == False)

print("\n_is_page_type — missing fields")
check("no secondary field", _is_page_type({"page_type": "copyright"}, "copyright") == True)
check("no page_type field", _is_page_type({"mineru_page_type_secondary": "copyright"}, "copyright") == True)
check("empty dict", _is_page_type({}, "copyright") == False)

print("\n_is_page_type — case insensitive")
check("Copyright uppercase", _is_page_type({"page_type": "Copyright", "mineru_page_type_secondary": ""}, "copyright") == True)
check("Toc secondary uppercase", _is_page_type({"page_type": "toc", "mineru_page_type_secondary": "Copyright"}, "copyright") == True)


# ── Summary ────────────────────────────────────────────────
print(f"\n{'='*50}")
print(f"  {PASS} passed, {FAIL} failed, {PASS+FAIL} total")


def test_script_checks_passed():
    """The checks above run at import; surface any failure to pytest."""
    assert FAIL == 0, f"{FAIL} check(s) failed - see the printed output above"


if __name__ == "__main__":
    if FAIL > 0:
        sys.exit(1)
