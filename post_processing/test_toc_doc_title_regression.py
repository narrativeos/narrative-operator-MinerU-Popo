#!/usr/bin/env python3
"""Regression tests: the document's own main title must not be promoted into the TOC.

Defect (GBT+10228-2023): the full document title "干式电力变压器技术参数和要求"
reappears as a running subtitle on the first body page (page 4).  The element-level
filter in ``build_tree_from_raw`` only drops blocks already typed ``title``; when the
body re-statement is typed ``text`` there (and later surfaced as a heading node), it
slips through and is promoted as a ``toc_supplement`` entry wedged between chapters
4 and 5.

Fix: ``promote_body_to_toc`` now skips any body node whose title closely matches the
resolved document title (``tree["doc_metadata"]["title"]``).  Real chapters must
still be promoted.
"""

import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from get_json_tree import promote_body_to_toc

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  PASS  {name}")
    else: FAIL += 1; print(f"  FAIL  {name}  {detail}")


def _tnode(nid, title, level, page, block_id):
    return {
        "type": "text", "title": title, "level": level,
        "location": [{"page": page, "bbox": [0.1, 0.1, 0.9, 0.2]}],
        "node_id": nid, "block_index": [block_id], "children": [],
    }


def _tentry(title, level, page, block_id):
    return {
        "title": title, "origin": title, "level": level, "page": page,
        "content_page": page, "block_index": block_id, "source": "original",
        "linked_body_title": title, "linked_body_page": page,
        "linked_score": 1.0, "page_reliable": True, "numbering": None,
    }


DOC_TITLE = "干式电力变压器技术参数和要求"

# ── 1. The document main title is NOT promoted ─────────────────
print("\npromote_body_to_toc - document main title not promoted")

# The running subtitle (doc title) sits on the first body page between the
# chapters, exactly as in GBT+10228.  It is a body node (heading) that the
# element-level filter did not catch.
_tree = {"type": "root", "title": DOC_TITLE,
         "doc_metadata": {"title": DOC_TITLE},
         "children": [
             _tnode("b1", "4 性能参数", 1, 4, 40),
             _tnode("b2", DOC_TITLE, 1, 4, 34),          # running subtitle
             _tnode("b3", "5 技术要求", 1, 10, 50),
             _tnode("b4", "6 检验规则及方法", 1, 10, 60),
             _tnode("b5", "6.1 检验规则", 2, 10, 61),
         ]}
_toc = [
    _tentry("1 范围", 1, 4, 1),
    _tentry("2 规范性引用文件", 1, 4, 2),
    _tentry("3 术语和定义", 1, 4, 3),
    _tentry("4 性能参数", 1, 4, 40),
    _tentry("5 技术要求", 1, 10, 50),
    _tentry("6 检验规则及方法", 1, 10, 60),
]
_promoted = promote_body_to_toc(_tree, _toc)
_titles = [e["title"] for e in _promoted]
check("document main title NOT promoted", DOC_TITLE not in _titles, _titles)
check("no toc_supplement for the doc title",
      not any(e.get("source") == "toc_supplement" and e["title"] == DOC_TITLE
              for e in _promoted), _promoted)
# A real subsection must still be promoted.
check("real subsection '6.1 检验规则' still promoted", "6.1 检验规则" in _titles, _titles)


# ── 2. A near-match (typo/OCR variant) is also excluded ────────
print("\npromote_body_to_toc - near-match doc title excluded")

_tree2 = {"type": "root", "title": DOC_TITLE,
          "doc_metadata": {"title": DOC_TITLE},
          "children": [
              _tnode("c1", "4 性能参数", 1, 4, 40),
              _tnode("c2", "干式电力变压器技术参数和要求 ", 1, 4, 34),  # trailing space
              _tnode("c3", "5 技术要求", 1, 10, 50),
          ]}
_promoted2 = promote_body_to_toc(_tree2, _toc)
_titles2 = [e["title"] for e in _promoted2]
check("near-match doc title (trailing space) NOT promoted",
      "干式电力变压器技术参数和要求 " not in _titles2, _titles2)


# ── 3. No doc_metadata → guard is a no-op (nothing over-excluded) ──
print("\npromote_body_to_toc - no doc_metadata is a no-op")

_tree3 = {"type": "root", "title": "X", "children": [
    _tnode("d1", "4 性能参数", 1, 4, 40),
    _tnode("d2", "5 技术要求", 1, 10, 50),
    _tnode("d3", "5.1 一般要求", 2, 10, 51),
]}
_toc3 = [_tentry("4 性能参数", 1, 4, 40), _tentry("5 技术要求", 1, 10, 50)]
_promoted3 = promote_body_to_toc(_tree3, _toc3)
_titles3 = [e["title"] for e in _promoted3]
check("subsection '5.1 一般要求' promoted when no doc_metadata",
      "5.1 一般要求" in _titles3, _titles3)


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
