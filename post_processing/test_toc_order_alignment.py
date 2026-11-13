#!/usr/bin/env python3
"""Regression tests for the final TOC order-alignment pass (_align_toc_order).

The emitted TOC must be self-consistent: in the final order, numbering is in
logical sequence AND pages are non-decreasing, and the two agree (an entry's
position is consistent with both its numbering and its page).  Both signals
use preceding/following context:

  1. Numbering context — a number that fits nowhere in the monotonic
     numbering sequence, or a top-level number that breaks a dense chapter
     sequence with a digit-leading title ("35 kV..." after chapter 20), is a
     misrecognized content digit → cleared (numbering_invalid).
  2. Page context — out-of-sequence pages are corrected toward the neighbors:
     trusted anchors (body-linked / promoted / clause) are kept; an anchor
     whose page is an outlier vs both neighbors is demoted (mislinked
     duplicate); unanchored pages are clamped into [prev, next] and marked
     page_estimated; page-less entries inherit the nearest neighbor's page.

Run:  python3 test_toc_order_alignment.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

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


def make_entry(title, page, level=1, source="original", linked_score=None,
               level_source="numbering"):
    e = {
        "title": title, "level": level, "page": page, "content_page": page,
        "source": source, "level_source": level_source,
        "page_reliable": True, "confidence": 0.9, "reliable": True,
        "node_ids": [], "orphan_node_ids": [],
    }
    if linked_score is not None:
        e["linked_score"] = linked_score
        e["linked_body_page"] = page
        e["linked_body_title"] = title
    return e


def pages_of(entries):
    return [e["page"] for e in entries]


def titles_of(entries):
    return [e["title"] for e in entries]


# ── 1. Numbering context: digit-leading title breaking a dense sequence ──
print("\n1. '35 kV' after chapter 20 → numbering cleared")
entries = [
    make_entry("1 范围", 4, linked_score=1.0),
    make_entry("2 规范性引用文件", 4, linked_score=1.0),
    make_entry("3 术语和定义", 5, linked_score=1.0),
    make_entry("20 接地电阻器", 43, linked_score=1.0),
    make_entry("35 kV 及以下电压等级交联聚乙烯电缆附件中金属层的接地方法",
               49, level_source="magazine_section", linked_score=0.95),
    make_entry("编制说明", 51, level_source="structural"),
]
out = gjt._align_toc_order(entries)
e35 = next(e for e in out if e["title"].startswith("35 kV"))
check("35 kV numbering cleared", e35.get("numbering") is None,
      repr(e35.get("numbering")))
check("35 kV flagged numbering_invalid", e35.get("numbering_invalid") is True)
check("35 kV page kept (within neighbor window)", e35["page"] == 49,
      repr(e35["page"]))
check("real chapters keep numbering",
      next(e for e in out if e["title"] == "20 接地电阻器").get("numbering") == "20")
check("order unchanged", titles_of(out) == titles_of(entries), repr(titles_of(out)))

# A confidently recognized chapter pattern is NOT cleared even with a gap.
entries = [
    make_entry("1 范围", 4, linked_score=1.0),
    make_entry("2 规范性引用文件", 4, linked_score=1.0),
    make_entry("8 开关设备", 30, linked_score=1.0),  # gap 6, level_source=numbering
]
out = gjt._align_toc_order(entries)
check("level_source=numbering gap kept",
      next(e for e in out if e["title"] == "8 开关设备").get("numbering") == "8")

# A dense continuation after the gap → legitimate chapter, kept.
entries = [
    make_entry("20 接地电阻器", 43, linked_score=1.0),
    make_entry("35 接地装置", 50, level_source="magazine_section", linked_score=0.9),
    make_entry("36 避雷器", 52, level_source="magazine_section", linked_score=0.9),
]
out = gjt._align_toc_order(entries)
check("dense continuation kept",
      next(e for e in out if e["title"] == "35 接地装置").get("numbering") == "35")

# ── 2. Numbering context: number that fits nowhere in the sequence ──
print("\n2. '1.5' between 2.2 and 2.3 → numbering cleared")
entries = [
    make_entry("2.1 一般规定", 10, level=2, linked_score=1.0),
    make_entry("2.2 试验项目", 11, level=2, linked_score=1.0),
    make_entry("1.5 错误编号", 12, level=2, linked_score=1.0),
    make_entry("2.3 判定", 13, level=2, linked_score=1.0),
]
out = gjt._align_toc_order(entries)
e15 = next(e for e in out if e["title"].startswith("1.5"))
check("1.5 numbering cleared", e15.get("numbering") is None,
      repr(e15.get("numbering")))
check("1.5 flagged numbering_invalid", e15.get("numbering_invalid") is True)

# A backward number that FITS the sequence is an order problem, not a
# numbering problem → numbering kept, order fixed by the canonical sort.
print("\n3. '11' listed after '12' → numbering kept, order fixed")
entries = [
    make_entry("10 绝缘管型母线", 30, linked_score=1.0),
    make_entry("12 电容器", 31, linked_score=1.0),
    make_entry("11 二次回路", 30, linked_score=1.0),
]
out = gjt._align_toc_order(entries)
e11 = next(e for e in out if e["title"].startswith("11"))
check("11 numbering kept", e11.get("numbering") == "11", repr(e11.get("numbering")))
check("order fixed to 10, 11, 12",
      titles_of(out) == ["10 绝缘管型母线", "11 二次回路", "12 电容器"],
      repr(titles_of(out)))
check("pages non-decreasing", pages_of(out) == [30, 30, 31], repr(pages_of(out)))

# ── 4. Page context: unanchored out-of-sequence page clamped ──
print("\n4. Unlinked entry with mis-extracted page → clamped to [prev, next]")
entries = [
    make_entry("6 电力变压器及电抗器", 7, linked_score=1.0),
    make_entry("7 互感器", 13, linked_score=1.0),
    make_entry("8 开关设备", 99, linked_score=None),  # OCR misread
    make_entry("9 套管", 23, linked_score=1.0),
]
out = gjt._align_toc_order(entries)
e8 = next(e for e in out if e["title"].startswith("8"))
check("8 page clamped into [13, 23]", 13 <= e8["page"] <= 23, repr(e8["page"]))
check("8 marked page_estimated", e8.get("page_estimated") is True)
check("anchors untouched",
      next(e for e in out if e["title"].startswith("6"))["page"] == 7
      and next(e for e in out if e["title"].startswith("9"))["page"] == 23)
check("pages non-decreasing",
      all(b >= a for a, b in zip(pages_of(out), pages_of(out)[1:])),
      repr(pages_of(out)))

# ── 5. Page context: mislinked anchor (back-matter duplicate) demoted ──
print("\n5. Chapter mislinked to a later duplicate → demoted + clamped")
entries = [
    make_entry("14 交联聚乙烯电力电缆线路", 34, linked_score=1.0),
    make_entry("15 接地装置", 55, linked_score=1.0),  # linked to 条文说明 copy
    make_entry("16 串联补偿装置", 37, linked_score=1.0),
]
out = gjt._align_toc_order(entries)
e15 = next(e for e in out if e["title"].startswith("15"))
check("15 page clamped into [34, 37]", 34 <= e15["page"] <= 37, repr(e15["page"]))
check("15 marked page_estimated", e15.get("page_estimated") is True)
check("15 node_ids cleared", e15.get("node_ids") == [])
check("pages non-decreasing",
      all(b >= a for a, b in zip(pages_of(out), pages_of(out)[1:])),
      repr(pages_of(out)))

# ── 6. Page context: page-less entry inherits the nearest neighbor ──
print("\n6. Page-less entry inherits neighbor page")
entries = [
    make_entry("3 术语和定义", 5, linked_score=1.0),
    make_entry("4 符号", 0, linked_score=None),  # zeroed by the sanitizer
    make_entry("5 总则", 6, linked_score=1.0),
]
out = gjt._align_toc_order(entries)
e4 = next(e for e in out if e["title"].startswith("4"))
check("4 page inherited (5)", e4["page"] == 5, repr(e4["page"]))
check("4 marked page_estimated", e4.get("page_estimated") is True)

# ── 7. No-op safety: a consistent TOC is left untouched ──
print("\n7. Consistent TOC → no page changes, no flags")
entries = [
    make_entry("1 范围", 4, linked_score=1.0),
    make_entry("2 规范性引用文件", 4, linked_score=1.0),
    make_entry("6 电力变压器及电抗器", 7, linked_score=1.0),
    make_entry("6.1 油浸式电力变压器（电抗器）", 7, level=2,
               source="toc_extension", linked_score=1.0),
    make_entry("7 互感器", 13, linked_score=1.0),
    make_entry("附录 A（规范性） 断路器操动机构的试验", 44, linked_score=1.0),
]
snapshot = [(e["title"], e["page"]) for e in entries]
out = gjt._align_toc_order(entries)
check("order unchanged",
      list(zip(titles_of(out), pages_of(out))) == snapshot,
      repr(list(zip(titles_of(out), pages_of(out)))))
check("no page_estimated flags", not any(e.get("page_estimated") for e in out))
check("no numbering_invalid flags",
      not any(e.get("numbering_invalid") for e in out))
check("6.1 numbering kept",
      next(e for e in out if e["title"].startswith("6.1")).get("numbering") == "6.1")

# ── 8. Integration: align_toc_and_body end-to-end (mislinked chapter) ──
print("\n8. align_toc_and_body: mislinked chapter re-ordered + page fixed")


def make_tree(chapters):
    children = []
    for i, (title, pdf) in enumerate(chapters):
        children.append({
            "type": "text", "title": title, "level": 1,
            "location": [{"page": pdf, "bbox": [0.1, 0.1, 0.9, 0.2]}],
            "block_index": [100 + i], "node_id": f"n{i}", "children": [],
        })
    return {
        "type": "root", "title": "测试文档", "level": -1,
        "doc_metadata": {"title": "测试文档"},
        "children": children,
    }


# The body node for "11 二次回路" sits at p40 (VLM misplacement / a later
# duplicate), so the linker anchors it there; the alignment pass must pull
# it back between 10 (p30) and 12 (p31).
CH = [
    ("10 绝缘管型母线", 27, 30),
    ("11 二次回路", 27, 40),   # body node misplaced at p40
    ("12 电容器", 28, 31),
    ("13 金属氧化物避雷器", 30, 33),
]
tree = make_tree([(t, pdf) for t, _pp, pdf in CH])
toc_data = {"entries": [], "page_types": {}}
for i, (title, pp, _pdf) in enumerate(CH):
    toc_data["entries"].append({
        "title": title, "origin": f"{title} …… {pp}",
        "level": 1, "page": pp, "content_page": pp,
        "block_index": 100 + i, "numbering": None, "numbering_type": None,
        "language": "zh", "page_reliable": True,
        "level_source": "numbering", "confidence": 0.95, "reliable": True,
        "source": "original",
    })
toc_data = gjt.align_toc_and_body(tree, toc_data, {})
entries = toc_data["entries"]
order = [e["title"][:2] for e in entries]
check("final order 10, 11, 12, 13", order == ["10", "11", "12", "13"], repr(order))
check("final pages non-decreasing",
      all(b["page"] >= a["page"] for a, b in zip(entries, entries[1:])),
      repr(pages_of(entries)))
e11 = next(e for e in entries if e["title"].startswith("11"))
check("11 page pulled back near its neighbors (<= 33)", e11["page"] <= 33,
      repr(e11["page"]))

# ── 9. Real-world shape: promoted entries piled after the appendices ──
# (Q/GDW 11447: 6.x/7.x toc_extension entries landed at the end of the list,
# after 附录 A–D, with pages 7–21 following page 49.)
print("\n9. Extension entries after appendices → interleaved, pages monotonic")
entries = [
    make_entry("6 电力变压器及电抗器", 7, linked_score=1.0),
    make_entry("7 互感器", 13, linked_score=1.0),
    make_entry("8 开关设备", 23, linked_score=1.0),
    make_entry("20 接地电阻器", 43, linked_score=1.0),
    make_entry("附录 A（规范性） 断路器操动机构的试验", 44, linked_score=1.0),
    make_entry("附录 D（资料性） 35 kV 及以下电压等级交联聚乙烯电缆附件中金属层的接地方法",
               49, level_source="magazine_section", linked_score=0.95),
    make_entry("6.1 油浸式电力变压器（电抗器）", 7, level=2,
               source="toc_extension", linked_score=1.0),
    make_entry("6.2 干式变压器（电抗器）", 10, level=2,
               source="toc_extension", linked_score=1.0),
    make_entry("7.1 电磁式电流互感器", 13, level=2,
               source="toc_extension", linked_score=1.0),
    make_entry("7.3 电容式电压互感器", 21, level=2,
               source="toc_extension", linked_score=1.0),
]
out = gjt._align_toc_order(entries)
order = titles_of(out)
check("6.1/6.2 interleaved between 6 and 7",
      order.index("6.1 油浸式电力变压器（电抗器）") > order.index("6 电力变压器及电抗器")
      and order.index("6.2 干式变压器（电抗器）") < order.index("7 互感器"),
      repr(order))
check("7.1/7.3 interleaved between 7 and 8",
      order.index("7.1 电磁式电流互感器") > order.index("7 互感器")
      and order.index("7.3 电容式电压互感器") < order.index("8 开关设备"),
      repr(order))
check("appendices stay after chapter 20",
      order.index("附录 A（规范性） 断路器操动机构的试验")
      > order.index("20 接地电阻器"), repr(order))
check("pages non-decreasing",
      all(b >= a for a, b in zip(pages_of(out), pages_of(out)[1:])),
      repr(pages_of(out)))
e35 = next(e for e in out if e["title"].startswith("附录 D"))
check("附录 D numbering not fabricated", e35.get("numbering") is None,
      repr(e35.get("numbering")))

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
    print("  All TOC order-alignment tests passed ✓")
