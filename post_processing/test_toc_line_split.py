#!/usr/bin/env python3
"""Regression tests for R23 TOC line materialization (in-slice P3, in place).

Unlinked TOC entries whose heading line the body prints verbatim are
materialized at that line's position: a standalone line's node is
converted in place; a line embedded in a paragraph is split in place,
its parts joining the head of the node's children (content precedes
children in document order).  An entry the aligner anchored
(node_ids) or an entry with a matching in-tree title is never touched
— the R22 candidate run regressed exactly where firing bypassed those
gates.  On by default since the R23 promotion (gold gate passed: zero
sentinel drift, jiaoduitong missing 36→8, zero regressions elsewhere);
per-document rollback via
``override {"tree": {"toc_line_text_split": false}}``.

R24-A adds ``tree.toc_inline_title_split``: a heading printed at the
line start and glued into the sentence without any boundary splits at
the heading's end into [title, rest].  R24-B adds
``tree.toc_body_page_offset``: the page gates move to the physical
frame (body = entry's PDF ``page`` ∪ printed ``content_page`` +
estimated offset) and TOC listing pages are detected structurally.
Both on by default since the R24 promotion (gold gate passed: zero
sentinel drift, 77552 missing 307→296, zero regressions elsewhere);
overridden off — alone they restore R24-B's / R23's byte-for-byte
behavior, all three off the pass never runs.
"""

import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from get_json_tree import build_tree_from_raw, materialize_toc_lines_in_tree
from get_json_tree.toc_line_split import (
    _lift_materialized_page_order,
    _lift_materialized_page_tie,
    _lift_materialized_tie_string,
    _ride_materialized_onto_chapter_page,
)
from toc_rules import use_pack

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  PASS  {name}")
    else: FAIL += 1; print(f"  FAIL  {name}  {detail}")


_ID = [0]
def node(title="", content="", level=-1, page=None, children=None, block="B"):
    _ID[0] += 1
    n = {
        "type": "text", "title": title, "metadata": "", "content": content,
        "level": level, "location": [{"page": page}] if page is not None else [],
        "block_index": [], "block_ids": [f"{block}{_ID[0]}"], "node_id": f"N{_ID[0]}",
    }
    if children:
        n["children"] = children
    return n


def tree(*children):
    return {"type": "root", "title": "", "level": 0, "children": list(children)}


def entry(title, page=1, content_page=2, level=2, linked=False):
    e = {"title": title, "page": page, "content_page": content_page,
         "level": level, "source": "original"}
    if linked:
        e["node_ids"] = ["N-linked"]
    return e


def linked_ref(title, content_page, linked_body_page):
    e = {"title": title, "page": linked_body_page, "content_page": content_page,
         "level": 2, "source": "original", "node_ids": ["N-ref"],
         "linked_score": 0.9, "linked_body_page": linked_body_page}
    return e


def toc(*entries):
    return {"entries": list(entries)}


def find(t, predicate):
    out = []
    def walk(n):
        for c in n.get("children", []):
            if predicate(c):
                out.append(c)
            walk(c)
    walk(t)
    return out


def split_nodes(t):
    return find(t, lambda n: n.get("toc_line_split"))


def titles(t):
    return [str(c["title"]).strip() for c in find(t, lambda n: bool(str(n.get("title", "")).strip()))]


# ── 1. Pack override off: identity; default pack: fires ─────────
print("\nFully overridden off keeps the tree byte-for-byte")
_tree = tree(node(title="第1章 总则", level=1,
                  children=[node(content="1.2 适用范围", page=2)]))
_before = repr(_tree)
with use_pack({"tree": {"toc_line_text_split": False,
                        "toc_inline_title_split": False,
                        "toc_body_page_offset": False}}):
    _ret = materialize_toc_lines_in_tree(_tree, toc(entry("1.2 适用范围", content_page=2)))
check("off: same object returned", _ret is _tree)
check("off: tree untouched", repr(_tree) == _before)

print("\nR23/R24 promoted: the default pack materializes")
_para = node(content="1.2 适用范围", page=2)
_tree = tree(node(title="第1章 总则", level=1, children=[_para]))
_ret = materialize_toc_lines_in_tree(_tree, toc(entry("1.2 适用范围", content_page=2)))
check("default: standalone line converted", _para["title"] == "1.2 适用范围"
      and _para.get("toc_line_split") is True, _para)

# ── 2. Standalone line converts in place ───────────────────────
print("\nR23 a standalone body line becomes the title node in place")
with use_pack({"tree": {"toc_line_text_split": True}}):
    _para = node(content="1.2 适用范围", page=2)
    _tree = tree(node(title="第1章 总则", level=1, children=[node(content="1.1 背景", page=2), _para]))
    materialize_toc_lines_in_tree(_tree, toc(entry("1.2 适用范围", content_page=2)))
    check("standalone node gains title", _para["title"] == "1.2 适用范围" and _para["content"] == "",
          (_para["title"], _para["content"]))
    check("flagged", _para.get("toc_line_split") is True)
    check("title drops block ids", _para["block_ids"] == [], _para["block_ids"])
    check("location kept", _para["location"] == [{"page": 2}])
    check("no extra siblings", len(_tree["children"][0]["children"]) == 2)

# ── 2b. Level: TOC level, dotted depth when deeper ─────────────
print("\nR23 level: TOC entry level; dotted number raises a shallow one")
with use_pack({"tree": {"toc_line_text_split": True}}):
    _para = node(content="5.2.2.1 齿面接触疲劳强度计算", page=8)
    _tree = tree(node(title="5.2 强度", level=2, children=[_para]))
    materialize_toc_lines_in_tree(_tree, toc(entry("5.2.2.1 齿面接触疲劳强度计算", content_page=8, level=1)))
    check("flat TOC level raised to dots+1", _para["level"] == 4, _para["level"])
    _para = node(content="第 3 章 纯铁和铁粉", page=9)
    _tree = tree(node(content="前言正文", page=8, children=[_para]))
    materialize_toc_lines_in_tree(_tree, toc(entry("第 3 章 纯铁和铁粉", content_page=9, level=1)))
    check("chapter entry takes TOC level", _para["level"] == 1, _para["level"])

# ── 3. Embedded line splits the paragraph in place ─────────────
print("\nR23 a paragraph-embedded line becomes title between text parts")
with use_pack({"tree": {"toc_line_text_split": True}}):
    _para = node(content="1.1 背景说明。\n1.2 适用范围\n本标准适用于机械传动装置。", page=2)
    _tree = tree(node(title="第1章 总则", level=1, children=[_para]))
    materialize_toc_lines_in_tree(_tree, toc(entry("1.2 适用范围", content_page=2)))
    _kids = _para["children"]
    check("source node keeps its identity and prefix", _tree["children"][0]["children"] == [_para]
          and _para["content"] == "1.1 背景说明。", _para["content"])
    check("title spliced at the head of the node's children", len(_kids) == 2
          and _kids[0].get("toc_line_split") is True
          and _kids[0]["title"] == "1.2 适用范围", titles(_tree))
    check("title level from entry", _kids[0]["level"] == 2, _kids[0]["level"])
    check("title carries no block ids", _kids[0]["block_ids"] == [], _kids[0]["block_ids"])
    check("suffix text follows the title", _kids[1]["content"] == "本标准适用于机械传动装置。", _kids[1]["content"])
    check("materialized parts located", _kids[0]["location"] == [{"page": 2}], _kids[0]["location"])

# ── 4. Linked entry: never touched ─────────────────────────────
print("\nR23 an entry the aligner anchored is not this module's problem")
with use_pack({"tree": {"toc_line_text_split": True}}):
    _para = node(content="1.2 适用范围", page=2)
    _tree = tree(node(title="第1章 总则", level=1, children=[_para]))
    materialize_toc_lines_in_tree(_tree, toc(entry("1.2 适用范围", content_page=2, linked=True)))
    check("linked entry: tree untouched", not split_nodes(_tree) and _para["content"] == "1.2 适用范围")

# ── 5. Ambiguous hit: unique or entry page decides ─────────────
print("\nR23 an ambiguous line materializes nowhere unless the page agrees")
with use_pack({"tree": {"toc_line_text_split": True}}):
    _a = node(content="前文\n9.1 概述\n后文", page=9)
    _b = node(content="别处\n9.1 概述\n结尾", page=20)
    _tree = tree(node(title="9 概述", level=1, children=[_a, _b]))
    materialize_toc_lines_in_tree(_tree, toc(entry("9.1 概述", page=4, content_page=77)))
    check("double hit wrong page: untouched", not split_nodes(_tree))
    _a = node(content="前文\n9.1 概述\n后文", page=9)
    _b = node(content="别处\n9.1 概述\n结尾", page=20)
    _tree = tree(node(title="9 概述", level=1, children=[_a, _b]))
    materialize_toc_lines_in_tree(_tree, toc(entry("9.1 概述", page=4, content_page=20)))
    _flags = split_nodes(_tree)
    check("double hit one on entry page: only that one",
          len(_flags) == 1 and _flags[0]["location"] == [{"page": 20}],
          [f["location"] for f in _flags])

# ── 6. TOC page's own listing line is never a site ─────────────
print("\nR23 the TOC page's own listing line is not the body heading")
# Pinned to R23's page frame: R24-B's structural cluster replaced the
# page-identity exclusion when promoted (pinned in §12; on-pack gate
# verified the swap).
with use_pack({"tree": {"toc_line_text_split": True,
                        "toc_body_page_offset": False}}):
    _listing = node(content="第1章 总则 1\n第2章 各论 12", page=4)
    _tree = tree(_listing, node(title="第1章 总则", level=1, children=[node(content="正文。", page=10)]))
    materialize_toc_lines_in_tree(_tree, toc(entry("第2章 各论 12", page=4, content_page=12, level=1)))
    check("listing line on the TOC page untouched", not split_nodes(_tree), _listing["content"])
    _para = node(content="第2章 各论", page=12)
    _tree = tree(node(content="第1章 总则 1\n第2章 各论 12", page=4), _para)
    materialize_toc_lines_in_tree(_tree, toc(entry("第2章 各论", page=4, content_page=12, level=1)))
    _flags = split_nodes(_tree)
    check("body line still materializes", len(_flags) == 1 and _flags[0] is _para, len(_flags))

# ── 7. Numbering continuity ────────────────────────────────────
print("\nR23 context: a line materializes only where its numbering fits")
with use_pack({"tree": {"toc_line_text_split": True}}):
    _para = node(content="阀体装配见图示。\n3.3.10 绘制正式工作图\n调试时应复查。", page=253)
    _tree = tree(node(title="6.释压阀", level=1, children=[_para]))
    materialize_toc_lines_in_tree(_tree, toc(entry("3.3.10 绘制正式工作图", content_page=253, level=3)))
    check("cross-chapter line not materialized", not split_nodes(_tree))
    _para = node(content="校对设置如下。\n5.2.1.1 语义重复\n判定标准如下。", page=22)
    _tree = tree(node(title="5.2 校对类型", level=2, children=[_para]))
    materialize_toc_lines_in_tree(_tree, toc(entry("5.2.1.1 语义重复", content_page=22, level=4)))
    _flags = split_nodes(_tree)
    check("descendant line materializes", len(_flags) == 1 and _flags[0]["level"] == 4, _flags)
    _para = node(content="系统功能包括。\n3. 选择功能\n选择功能指。", page=510)
    _tree = tree(node(title="第9章 客户资源", level=1, children=[_para]))
    materialize_toc_lines_in_tree(_tree, toc(entry("3. 选择功能", content_page=510, level=2)))
    check("list item under unrelated chapter not materialized", not split_nodes(_tree))
    _para = node(content="工业纯铁应用。\n7.8.4 合金结构钢丝\n钢丝按用途分类。", page=387)
    _tree = tree(node(title="第7章 纯铁和铁粉", level=1, children=[_para]))
    materialize_toc_lines_in_tree(_tree, toc(entry("7.8.4 合金结构钢丝", content_page=387, level=3)))
    check("7.x under 第7章 materializes", len(split_nodes(_tree)) == 1)

# ── 8. Guards: shape and length ────────────────────────────────
print("\nR23 guards: no numbered shape or too short -> never materialize")
with use_pack({"tree": {"toc_line_text_split": True}}):
    _para = node(content="前言\n序\n后文", page=5)
    _tree = tree(node(title="前言", level=1, children=[_para]))
    materialize_toc_lines_in_tree(_tree, toc(entry("序", content_page=5, level=1)))
    check("short bare title untouched", not split_nodes(_tree))
    _para = node(content="引用了某条目内容较长者\n后文", page=5)
    _tree = tree(_para)
    materialize_toc_lines_in_tree(_tree, toc(entry("引用了某条目内容较长者", content_page=5)))
    check("un-numbered line untouched", not split_nodes(_tree))

# ── 9. Entry with a matching in-tree title: skipped ────────────
print("\nR23 entries already covered by an in-tree title never materialize again")
# The R22 coverage contract pinned under inline-off; R24-C's in-place
# split of chain-equal dirty titles is the one deliberate exception and
# is pinned in §13.
with use_pack({"tree": {"toc_line_text_split": True,
                        "toc_inline_title_split": False}}):
    _para = node(content="手册里引用。\n4.2.4 齿轮的失效形式\n正文在后。", page=6)
    _tree = tree(node(title="4.2.4 齿轮的失效形式", level=3, children=[_para]))
    materialize_toc_lines_in_tree(_tree, toc(entry("4.2.4 齿轮的失效形式", content_page=6)))
    check("in-tree title suppresses materialization", not split_nodes(_tree), titles(_tree))
    # containment: a titled node that prints the entry with a suffix also counts
    _para = node(content="承接。\n第3章 各论\n各论开始。", page=7)
    _tree = tree(node(title="第3章 各论要览", level=1, children=[_para]))
    materialize_toc_lines_in_tree(_tree, toc(entry("第3章 各论", content_page=7, level=2)))
    check("suffix title in tree suppresses too", not split_nodes(_tree))

# ── 10. Integration: build_tree_from_raw materializes in place ──
print("\nR23 integration: the line enters the real tree under its chapter")
with use_pack({"tree": {"toc_line_text_split": True}}):
    _blocks = [
        {"type": "title", "content": "第1章 总则", "level": 1, "bbox": [72, 50, 300, 70], "page": 1, "id": 0, "contd": -1, "image": -1},
        {"type": "text", "content": "1.1 背景\n背景说明文字。\n1.2 适用范围\n本标准适用于机械传动装置的设计与计算。",
         "bbox": [72, 80, 500, 300], "page": 1, "id": 1, "contd": -1, "image": -1},
        {"type": "text", "content": "第2页正文内容。", "bbox": [72, 80, 400, 100], "page": 2, "id": 2, "contd": -1, "image": -1},
    ]
    _raw = {
        "blocks": _blocks,
        "toc": {"ranges": [], "entries": [
            {"title": "第1章 总则", "page": 1, "content_page": 1, "level": 1, "source": "original"},
            {"title": "1.2 适用范围", "page": 1, "content_page": 1, "level": 2, "source": "original"},
        ]},
    }
    _tree = build_tree_from_raw(_raw)["tree"]
    _n12 = [n for n in find(_tree, lambda n: "适用范围" in str(n.get("title", "")))]
    check("1.2 appears in the tree", len(_n12) == 1, titles(_tree))
    check("1.2 flagged materialized", bool(_n12) and _n12[0].get("toc_line_split") is True)
    _body_ok = find(_tree, lambda n: "机械传动" in str(n.get("content", "")))
    check("following text still in tree", len(_body_ok) == 1, len(_body_ok))

# ── 11. R24-A inline headings: prefix lines cut at the heading end ──
print("\nR24-A inline: switch off leaves the glued line untouched")
with use_pack({"tree": {"toc_line_text_split": True, "toc_inline_title_split": False}}):
    _para = node(content="1.2 适用范围本标准适用于X。", page=2)
    _tree = tree(node(title="第1章 总则", level=1, children=[_para]))
    materialize_toc_lines_in_tree(_tree, toc(entry("1.2 适用范围", content_page=2)))
    check("off: glued line untouched", not split_nodes(_tree)
          and _para["content"] == "1.2 适用范围本标准适用于X。", _para["content"])

with use_pack({"tree": {"toc_inline_title_split": True}}):
    print("\nR24-A inline: the glued line becomes a title at its heading's end")
    _para = node(content="1.2 适用范围本标准适用于X。", page=2)
    _tree = tree(node(title="第1章 总则", level=1, children=[_para]))
    materialize_toc_lines_in_tree(_tree, toc(entry("1.2 适用范围", content_page=2)))
    _kids = _para["children"]
    check("standalone inline converts in place", _para["title"] == "1.2 适用范围"
          and _para.get("toc_line_split") is True, (_para["title"], _para.get("toc_line_split")))
    check("rest joins the children head", len(_kids) == 1 and _kids[0]["content"] == "本标准适用于X。", _kids)

    _para = node(title="5.2 校对类型", level=2,
                 content="承前启后。\n5.2.1 文字标点差错校对文字标点差错包括如下。", page=21)
    _tree = tree(_para)
    materialize_toc_lines_in_tree(_tree, toc(entry("5.2.1 文字标点差错校对", content_page=21, level=3)))
    _kids = _para["children"]
    check("titled node keeps title and prefix", _para["title"] == "5.2 校对类型"
          and _para["content"] == "承前启后。", (_para["title"], _para["content"]))
    check("inline title spliced at children head", len(_kids) == 2
          and _kids[0]["title"] == "5.2.1 文字标点差错校对"
          and _kids[0].get("toc_line_split") is True and _kids[0]["level"] == 3, _kids)
    check("rest text follows the inline title", _kids[1]["content"] == "文字标点差错包括如下。", _kids)

    print("\nR24-A guards: multi-heading lines stay whole; R25-A moved cell sites into scope")
    _para = node(content="1.1 A篇1.2 B篇内容续写。", page=5)
    _tree = tree(_para)
    materialize_toc_lines_in_tree(_tree,
                                  toc(entry("1.1 A篇", content_page=5), entry("1.2 B篇", content_page=5)))
    check("multi-heading line not split", not split_nodes(_tree)
          and _para["content"] == "1.1 A篇1.2 B篇内容续写。", _para["content"])
    _para = node(content="<table><tr><td>1.1.3 铁合金的分类铁合金的分类见表1-5。", page=16)
    _tree = tree(_para)
    materialize_toc_lines_in_tree(_tree, toc(entry("1.1.3 铁合金的分类", content_page=16, level=4)))
    _kids = _para["children"]
    check("R25-A in the default pack the cell heading cuts at the label tail",
          len(_kids) == 2 and _para["content"] == "<table><tr><td>"
          and _kids[0]["title"] == "1.1.3 铁合金的分类" and _kids[0]["level"] == 4
          and _kids[1]["content"] == "铁合金的分类见表1-5。", (_para["content"], _kids))
    _para = node(content="1.2 适用范围正文继续。", page=6)
    _tree = tree(node(title="1.2 适用范围", level=2, children=[_para]))
    materialize_toc_lines_in_tree(_tree, toc(entry("1.2 适用范围", content_page=6)))
    check("in-tree title suppresses inline too", not split_nodes(_tree), _para["content"])

    print("\nR24-A ambiguous inline hits resolve by the entry page")
    _a = node(content="9.1 概述前言A。", page=9)
    _b = node(content="9.1 概述前言B。", page=20)
    _tree = tree(node(title="9 概述", level=1, children=[_a, _b]))
    materialize_toc_lines_in_tree(_tree, toc(entry("9.1 概述", page=4, content_page=20)))
    _flags = split_nodes(_tree)
    check("only the entry-page inline fires",
          len(_flags) == 1 and _flags[0] is _b and _a["content"] == "9.1 概述前言A。", _flags)

# ── 12. R24-B page semantics: physical frame + TOC cluster ───────
print("\nR24-B offset book: the body site is no longer excluded by its own entry page")
_listing = node(content="1.1.1 纯铁与铁粉的分类\n1.1.2 生铁的分类\n1.1.3 铁合金的分类", page=12)
_body15 = node(content="1.1.2 生铁的分类正文续写。", page=15)
_tree = tree(_listing, _body15)
_entries12 = [entry("1.1.1 纯铁与铁粉的分类", page=16, content_page=3),
              entry("1.1.2 生铁的分类", page=15, content_page=2),
              entry("1.1.3 铁合金的分类", page=16, content_page=3)]
with use_pack({"tree": {"toc_inline_title_split": True,
                        "toc_body_page_offset": False}}):
    materialize_toc_lines_in_tree(_tree, toc(*_entries12))
    check("off: body p15 site excluded, listing page materialized instead",
          not _body15.get("toc_line_split") and len(split_nodes(_tree)) == 3,
          len(split_nodes(_tree)))
with use_pack({"tree": {"toc_inline_title_split": True, "toc_body_page_offset": True}}):
    _listing = node(content="1.1.1 纯铁与铁粉的分类\n1.1.2 生铁的分类\n1.1.3 铁合金的分类", page=12)
    _body15 = node(content="1.1.2 生铁的分类正文续写。", page=15)
    _tree = tree(_listing, _body15)
    materialize_toc_lines_in_tree(_tree, toc(*_entries12))
    _flags = split_nodes(_tree)
    check("on: listing page clustered out, only the p15 line fires",
          len(_flags) == 1 and _flags[0] is _body15
          and _body15["title"] == "1.1.2 生铁的分类", [f.get("title") for f in _flags])

print("\nR24-B a unique listing page with the body in a table stays unsplit")
_listing = node(content="第4章丁\n第5章戊\n第6章己", page=12)
_table = node(content="<td>第4章丁正文。", page=40)
_tree = tree(_listing, _table)
_entries12b = [entry("第4章丁", page=40, content_page=40),
               entry("第5章戊", page=41, content_page=41),
               entry("第6章己", page=42, content_page=42)]
with use_pack({"tree": {"toc_inline_title_split": True,
                        "toc_body_page_offset": False}}):
    materialize_toc_lines_in_tree(_tree, toc(*_entries12b))
    check("off: unique listing lines materialize on the TOC page", len(split_nodes(_tree)) == 3)
with use_pack({"tree": {"toc_inline_title_split": True, "toc_body_page_offset": True}}):
    _listing = node(content="第4章丁\n第5章戊\n第6章己", page=12)
    _table = node(content="<td>第4章丁正文。", page=40)
    _tree = tree(_listing, _table)
    materialize_toc_lines_in_tree(_tree, toc(*_entries12b))
    check("on: TOC cluster excluded, table body stays whole",
          not split_nodes(_tree) and _table["content"] == "<td>第4章丁正文。", split_nodes(_tree))

print("\nR24-B the estimated offset resolves a double body occurrence")
_p15 = node(content="1.1.2 生铁的分类甲段。", page=15)
_p16 = node(content="1.1.2 生铁的分类乙段。", page=16)
with use_pack({"tree": {"toc_inline_title_split": True,
                        "toc_body_page_offset": False}}):
    _tree = tree(_p15, _p16)
    materialize_toc_lines_in_tree(_tree, toc(entry("1.1.2 生铁的分类", page=0, content_page=2),
                                             linked_ref("1.1.1 纯铁与铁粉的分类", 2, 15)))
    check("off: neither site passes the printed-page gate", not split_nodes(_tree))
with use_pack({"tree": {"toc_inline_title_split": True, "toc_body_page_offset": True}}):
    _p15 = node(content="1.1.2 生铁的分类甲段。", page=15)
    _p16 = node(content="1.1.2 生铁的分类乙段。", page=16)
    _tree = tree(_p15, _p16)
    materialize_toc_lines_in_tree(_tree, toc(entry("1.1.2 生铁的分类", page=0, content_page=2),
                                             linked_ref("1.1.1 纯铁与铁粉的分类", 2, 15)))
    _flags = split_nodes(_tree)
    check("on: only the site on content_page+offset fires",
          len(_flags) == 1 and _flags[0] is _p15 and _p16["content"] == "1.1.2 生铁的分类乙段。",
          [id(f) for f in _flags])

print("\nR24-C in-tree dirty titles split in place under inline")
_dirty = node(title='11.3.5 铝及铝合金波纹板铝及铝合金波纹板的牌号、状态和规格见表11-37。',
              content='', level=3, page=266)
_tree = tree(_dirty)
_dirty_id, _dirty_blocks = _dirty["node_id"], list(_dirty["block_ids"])
_dirty_before = repr(_tree)
with use_pack({"tree": {"toc_line_text_split": False,
                        "toc_inline_title_split": False,
                        "toc_body_page_offset": False}}):
    materialize_toc_lines_in_tree(_tree, toc(entry("11.3.5 铝及铝合金波纹板", page=12,
                                                   content_page=266, level=4)))
    check("off: dirty title stays in-tree coverage, node untouched",
          repr(_tree) == _dirty_before)
with use_pack({"tree": {"toc_inline_title_split": True}}):
    materialize_toc_lines_in_tree(_tree, toc(entry("11.3.5 铝及铝合金波纹板", page=12,
                                                   content_page=266, level=4)))
    check("on: dirty title cut at the entry end",
          _dirty["title"] == "11.3.5 铝及铝合金波纹板", _dirty["title"])
    check("on: glued sentence heads the node's own content",
          _dirty["content"] == "铝及铝合金波纹板的牌号、状态和规格见表11-37。", _dirty["content"])
    check("on: node level stays the build level, split flag set",
          _dirty["level"] == 3 and _dirty.get("toc_line_split") is True,
          (_dirty["level"], _dirty.get("toc_line_split")))
    check("on: node identity survives the in-place split",
          _dirty["node_id"] == _dirty_id and _dirty["block_ids"] == _dirty_blocks,
          (_dirty["node_id"], _dirty["block_ids"]))

print("\nR24-C a merely longer real title stays in-tree coverage (chain guard)")
_a = node(title='12.5.2 镁及镁合金板与带', content='镁及镁合金板与带的牌号见表12-5。', page=300)
_b = node(title='12.5 镁及镁合金板与带', content='', page=301)
_tree = tree(_a, _b)
with use_pack({"tree": {"toc_inline_title_split": True}}):
    materialize_toc_lines_in_tree(_tree, toc(entry("12.5 镁及镁合金板与带",
                                                   page=1, content_page=301)))
    check("on: numbering-chain mismatch never cuts the 12.5.2 node title",
          not split_nodes(_tree) and _a["title"] == "12.5.2 镁及镁合金板与带",
          [f["title"] for f in split_nodes(_tree)])
with use_pack({"tree": {"toc_inline_title_split": False}}):
    materialize_toc_lines_in_tree(_tree, toc(entry("12.5 镁及镁合金板与带",
                                                   page=1, content_page=301)))
    check("off: covered by the in-tree title", not split_nodes(_tree))

print("\nR24-C the dirty-title hit respects the TOC-page and table guards")
_td = node(title='<td>11.3.5 铝及铝合金波纹板铝及铝合金波纹板的牌号见表11-37。',
           content='', page=266)
_tree = tree(_td)
with use_pack({"tree": {"toc_inline_title_split": True}}):
    materialize_toc_lines_in_tree(_tree, toc(entry("11.3.5 铝及铝合金波纹板", page=12,
                                                   content_page=266)))
    check("on: table-markup title never cut",
          not split_nodes(_tree) and _td["title"].startswith("<td>"), _td["title"])
_tocp = node(title='3.3.10 绘制正式工作图绘制正式工作图如图3-3。', content='', page=8)
_tree = tree(_tocp)
# R24-A frame: the entry-page identity is what excludes the listing page.
# Under the promoted page frame (R24-B) the exclusion is structural
# (cluster) instead, and this bare single-node tree has no cluster — the
# page-identity guard is the R24-A behavior being pinned here.
with use_pack({"tree": {"toc_inline_title_split": True,
                        "toc_body_page_offset": False}}):
    materialize_toc_lines_in_tree(_tree, toc(entry("3.3.10 绘制正式工作图", page=8,
                                                   content_page=3)))
    check("on: the TOC page's own dirty title is not split",
          not split_nodes(_tree) and _tocp["title"].startswith("3.3.10 绘制正式工作图绘"),
          _tocp["title"])

print("\nR24-C bare chapter numbers pass the shape guard and chain in the 第 family")
_ch1 = node(title='第1章 总论', content='总论正文。', page=2)
_body = node(content='2章 金属材料\n金属材料按成分分类。', page=15)
_tree = tree(_ch1, _body)
_all_off = repr(_tree)
with use_pack({"tree": {"toc_line_text_split": False,
                        "toc_inline_title_split": False,
                        "toc_body_page_offset": False}}):
    _ret = materialize_toc_lines_in_tree(_tree, toc(entry("2章 金属材料", page=1, content_page=15, level=1)))
    check("all off: same object returned, tree untouched", _ret is _tree and repr(_tree) == _all_off)
with use_pack({"tree": {"toc_line_text_split": True}}):
    materialize_toc_lines_in_tree(_tree, toc(entry("2章 金属材料", page=1, content_page=15, level=1)))
    _flags = split_nodes(_tree)
    check("default pack: bare 2章 materializes at its line (C3 rides no switch)",
          len(_flags) == 1 and _flags[0] is _body and _body["title"] == "2章 金属材料"
          and _body["level"] == 1, (_body["title"], _body["level"]))
with use_pack({"tree": {"toc_inline_title_split": True}}):
    _body = node(content='2章 金属材料\n金属材料按成分分类。', page=15)
    _tree = tree(node(title='第1章 总论', content='总论正文。', page=2), _body)
    materialize_toc_lines_in_tree(_tree, toc(entry("2章 金属材料", page=1, content_page=15, level=1)))
    _flags = split_nodes(_tree)
    check("on: 2章 金属材料 materializes at its verbatim line under 第1章",
          len(_flags) == 1 and _flags[0] is _body and _body["title"] == "2章 金属材料"
          and _body["level"] == 1 and _body["content"] == ""
          and _body["children"][0]["content"] == "金属材料按成分分类。",
          (_body["title"], _body["content"], _body["level"]))
with use_pack({"tree": {"toc_inline_title_split": True}}):
    _t2 = tree(node(content='7-34\n126～179\n', page=15))
    materialize_toc_lines_in_tree(_t2, toc(entry("7-34", page=1, content_page=15),
                                           entry("126～179", page=1, content_page=15)))
    check("on: table-like numeric rows are never targeted",
          not split_nodes(_t2) and _t2["children"][0]["content"] == "7-34\n126～179\n",
          split_nodes(_t2))

# ── 14. R25-A site expansion: mid-line / relaxed-guard cuts ─────
print("\nR25-A: switch off leaves cell and page-number-rest sites whole (R24-C byte-for-byte)")
with use_pack({"tree": {"toc_line_site_expand": False}}):
    _cell = node(content="<tr><td>716</td><td>7.4.23 合金结构钢薄钢板</td></tr>", page=140)
    _rest = node(content="21.3.6 频率元件用恒弹性合金 3J53和3J58 1072", page=1065)
    _tree = tree(_cell, _rest)
    materialize_toc_lines_in_tree(_tree, toc(
        entry("7.4.23 合金结构钢薄钢板", content_page=140, level=4),
        entry("21.3.6 频率元件用恒弹性合金 3J53和3J58", content_page=1065, level=4)))
    check("off: table cell site stays R24-C whole", not split_nodes(_tree), _cell["content"][:30])
    check("off: page-number rest guard refuses the N2 line", not split_nodes(_tree), _rest["content"])

with use_pack({"tree": {"toc_line_site_expand": True}}):
    print("\nR25-A: the table cell heading cuts at its delimiter boundaries")
    _cell = node(content="<tr><td>716</td><td>7.4.23 合金结构钢薄钢板</td></tr>", page=140)
    _tree = tree(_cell)
    materialize_toc_lines_in_tree(_tree, toc(entry("7.4.23 合金结构钢薄钢板", content_page=140, level=4)))
    _kids = _cell["children"]
    check("cell: cell head stays text", _cell["content"] == "<tr><td>716</td><td>", _cell["content"])
    check("cell: clean title materialized", len(_kids) == 2
          and _kids[0]["title"] == "7.4.23 合金结构钢薄钢板"
          and _kids[0].get("toc_line_split") is True and _kids[0]["level"] == 4, _kids)
    check("cell: trailing markup kept as text", _kids[1]["content"] == "</td></tr>", _kids)

    print("\nR25-A: the pure-page-number rest cuts at the line start")
    _rest = node(content="21.3.6 频率元件用恒弹性合金 3J53和3J58 1072", page=1065)
    _tree = tree(_rest)
    materialize_toc_lines_in_tree(_tree, toc(
        entry("21.3.6 频率元件用恒弹性合金 3J53和3J58", content_page=1065, level=4)))
    _kids = _rest["children"]
    check("N2: title in place at the line", _rest["title"] == "21.3.6 频率元件用恒弹性合金 3J53和3J58"
          and _rest.get("toc_line_split") is True, (_rest["title"], _rest.get("toc_line_split")))
    check("N2: the page number survives as text", len(_kids) == 1 and "1072" in _kids[0]["content"], _kids)

    print("\nR25-A boundary guards: prose, glued listings and 第-class stay whole")
    _para = node(content="其晶粒度按 7.4.5 的规定检验。", page=141)
    _tree = tree(_para)
    materialize_toc_lines_in_tree(_tree, toc(entry("7.4.5 钢的淬透性", content_page=141, level=4)))
    check("cross-reference after CJK never cuts", not split_nodes(_tree), _para["content"])
    _para = node(content="7.4.23合金结构钢薄钢板7.4.24低碳钢冷轧钢带。", page=142)
    _tree = tree(_para)
    materialize_toc_lines_in_tree(_tree, toc(
        entry("7.4.23 合金结构钢薄钢板", content_page=142, level=4),
        entry("7.4.24 低碳钢冷轧钢带", content_page=142, level=4)))
    check("rest starting with another key stays whole", not split_nodes(_tree), _para["content"])
    _para = node(content="前述内容如下。第7章 总则。", page=143)
    _tree = tree(_para)
    materialize_toc_lines_in_tree(_tree, toc(entry("第7章 总则", content_page=143, level=1)))
    check("第-class mid-line is R25-B scope, not cut here", not split_nodes(_tree), _para["content"])

    print("\nR25-A a glued-after-sentence site cuts at the sentence delimiter")
    _para = node(title="7.4 合金结构钢", level=2,
                 content="合金结构钢的牌号见下表。7.4.24 低碳钢冷轧钢带的规格见表11-37。", page=144)
    _tree = tree(_para)
    materialize_toc_lines_in_tree(_tree, toc(entry("7.4.24 低碳钢冷轧钢带", content_page=144, level=4)))
    _kids = _para["children"]
    check("titled node keeps head sentence", _para["content"] == "合金结构钢的牌号见下表。", _para["content"])
    check("glued heading becomes node", len(_kids) == 2
          and _kids[0]["title"] == "7.4.24 低碳钢冷轧钢带" and _kids[0]["level"] == 4
          and _kids[1]["content"] == "的规格见表11-37。", _kids)

    print("\nR25-A: a heading between number tokens in a table row cuts at the space boundary")
    _row = node(content="其成分含量 ≤ 0.50 4.2.14 铌铁 铌铁的牌号和用途见表4-9。", page=70)
    _tree = tree(_row)
    materialize_toc_lines_in_tree(_tree, toc(entry("4.2.14 铌铁", content_page=70, level=4)))
    _kids = _row["children"]
    check("number-token boundary: data head stays text", "0.50" in _row["content"]
          and "铌铁" not in _row["content"], _row["content"])
    check("number-token boundary: title cut mid-line", len(_kids) == 2
          and _kids[0]["title"] == "4.2.14 铌铁" and _kids[0]["level"] == 4
          and "铌铁的牌号" in _kids[1]["content"], _kids)

    print("\nR25-A a number glued into the data digits still never cuts")
    _row = node(content="其成分含量0.504.2.14 铌铁。", page=71)
    _tree = tree(_row)
    materialize_toc_lines_in_tree(_tree, toc(entry("4.2.14 铌铁", content_page=71, level=4)))
    check("glued digit run is one number, no cut", not split_nodes(_tree), _row["content"])

    print("\nR25-A the cut title rides the sequence even in a table-typed host")
    _tab = node(content="<table><tr><td>716</td><td>7.4.23 合金结构钢薄钢板</td></tr></table>", page=140)
    _tab["type"] = "table"
    _tree = tree(_tab)
    materialize_toc_lines_in_tree(_tree, toc(entry("7.4.23 合金结构钢薄钢板", content_page=140, level=4)))
    _kids = _tab["children"]
    check("host stays table, title part becomes text", _tab["type"] == "table"
          and _kids[0]["type"] == "text" and _kids[0]["title"] == "7.4.23 合金结构钢薄钢板"
          and _kids[1]["type"] == "table", [_k.get("type") for _k in _kids])

# ══ R25-C listing salvage ═══════════════════════════════════════════
# Front-TOC listing pages glue entries on one physical line; the frozen
# toc lost the tails. With the flag on the build re-extracts the TOC
# pages (line splitting in pass 1) over shallow copies and appends the
# wsn-novel entries so the materialize pass below anchors them.
from get_json_tree.tree_build import _salvage_glued_toc_listing_entries

_glue_elements = [
    {"id": 2, "type": "text", "page": 2, "mineru_page_type": "toc",
     "content": "第1篇 金属材料 …… 1\n18. 铂及铂合金 …… 913\n18. 3 铂及铂合金板带 …… 917"},
    {"id": 0, "type": "text", "page": 11, "mineru_page_type": "toc",
     "content": "18. 3. 2 铂及铂合金板和带………………… 917 18. 3. 3 铂及铂合金箔……………………… 918"},
    {"id": 1, "type": "title", "page": 932, "level": 4, "mineru_page_type": "body",
     "content": "18. 3. 3 铂及铂合金箔"},
]

print("\nR25-C off: toc_data unchanged")
_e = [dict(b) for b in _glue_elements]
_t = toc(entry("18.3.2 铂及铂合金板和带", page=931, content_page=917, level=4))
with use_pack({"tree": {"toc_listing_salvage": False}}):
    _salvage_glued_toc_listing_entries(_e, _t)
check("off: no appended entries", len(_t["entries"]) == 1, _t["entries"])
check("off: blocks untouched", all("page_type" not in b for b in _e), _e)

print("\nR25-C on: glued tail appended as an original entry")
_e = [dict(b) for b in _glue_elements]
_t = toc(entry("18.3.2 铂及铂合金板和带", page=931, content_page=917, level=4))
with use_pack({"tree": {"toc_listing_salvage": True}}):
    _salvage_glued_toc_listing_entries(_e, _t)
    _s = next((e for e in _t["entries"] if e["title"].replace(" ", "").startswith("18.3.3")), None)
    check("on: 18.3.3 appended", _s is not None, _t["entries"])
    check("on: printed page on both keys, no node_ids",
          _s is not None and _s["page"] == 918 and _s.get("content_page") == 918
          and "node_ids" not in _s, _s)
    check("on: existing entry untouched",
          _t["entries"][0]["title"] == "18.3.2 铂及铂合金板和带", _t["entries"])
    # Extraction level on this synthetic probe is lv2: _discover_numbering_
    # scheme collapses the spaced '18. 3 …' lines to the '18.' prefix. That
    # does not decide the node level — materialize re-floors it with
    # max(entry.level, dotted_depth+1) against the body-tree context, and on
    # the real doc the body siblings sit at lv4, so any entry.level<4 lands
    # at 4. Do not gate the node level on the extraction level here.
    check("on: appended entry carries a positive extraction level",
          _s is not None and isinstance(_s["level"], int) and _s["level"] >= 1,
          _s)
    check("on: shared blocks never stamped", all("page_type" not in b for b in _e), _e)
    _n = len(_t["entries"])
    _salvage_glued_toc_listing_entries(_e, _t)
    check("on: second run adds no duplicates", len(_t["entries"]) == _n, _t["entries"])
    _t0 = toc()
    _salvage_glued_toc_listing_entries(_e, _t0)
    _salvage_glued_toc_listing_entries(_e, {})
    check("on: empty toc_data is a no-op", len(_t0["entries"]) == 0, _t0["entries"])

print("\nR25-C the salvaged entry materializes at its body line")
_e = [dict(b) for b in _glue_elements]
_row = node(content="18.3.3 铂及铂合金箔\n铂及铂合金箔的化学成分见表18-26。", page=932)
_tree = tree(node("18.3.2 铂及铂合金板和带", content="", page=931, level=4), _row)
_t = toc(entry("18.3.2 铂及铂合金板和带", page=931, content_page=917, level=4),
         linked_ref("18.3.4 铂及铂合金管", 918, 932))
with use_pack({"tree": {"toc_listing_salvage": True}}):
    _salvage_glued_toc_listing_entries(_e, _t)
    materialize_toc_lines_in_tree(_tree, _t)
# The synthetic tree floors the node at max(2, dots(18.3.3)+1)=3; on the real
# 77552 body tree the sibling context floors it at 4. Accept either.
check("salvaged entry materializes at its body line",
      _row["title"].replace(" ", "").startswith("18.3.3") and _row["level"] in (3, 4)
      and "表18-26" in (_row["content"] + "\n".join(
          str(_c.get("content", "")) for _c in _row.get("children", []))),
      (_row["title"], _row.get("level"), _row["content"], _row.get("children")))

# ── 16. R27-A: 第-form body line vs 「第」-less entry key ───────
print("\nR27-A off: the 第-form line never hits the 第-less key (R26 byte-for-byte)")
with use_pack({"tree": {"toc_materialize_di_alias": False}}):
    _body = node(content="第2章 金属材料的牌号和代号\n金属材料按成分分类。", page=21)
    _tree = tree(node(title="第1章 金属材料的分类", content="正文", level=1, page=19), _body)
    _before = repr(_tree)
    materialize_toc_lines_in_tree(_tree, toc(entry("2 章 金属材料的牌号和代号",
                                                   page=1, content_page=21, level=1)))
    check("off: no materialization, tree byte-for-byte",
          not split_nodes(_tree) and repr(_tree) == _before, split_nodes(_tree))

print("\nR27-A on: the 第-form line materializes at itself, title keeps 第")
with use_pack({"tree": {"toc_materialize_di_alias": True}}):
    _body = node(content="第2章 金属材料的牌号和代号\n金属材料按成分分类。", page=21)
    _tree = tree(node(title="第1章 金属材料的分类", content="正文", level=1, page=19), _body)
    materialize_toc_lines_in_tree(_tree, toc(entry("2 章 金属材料的牌号和代号",
                                                   page=1, content_page=21, level=1)))
    _flags = split_nodes(_tree)
    check("on: in-place at the line, title keeps 第, level from entry",
          len(_flags) == 1 and _flags[0] is _body
          and _body["title"] == "第2章 金属材料的牌号和代号" and _body["level"] == 1
          and _body["content"] == ""
          and _body["children"][0]["content"] == "金属材料按成分分类。",
          (_body["title"], _body["level"], _body["content"], _body.get("children")))

print("\nR27-A on: gates and other paths unchanged")
with use_pack({"tree": {"toc_materialize_di_alias": True}}):
    _ch = node(title="第2章 金属材料的牌号和代号", content="分类正文。", level=1, page=21)
    _tree = tree(node(title="第1章 金属材料的分类", content="正文", level=1, page=19), _ch)
    materialize_toc_lines_in_tree(_tree, toc(entry("2 章 金属材料的牌号和代号",
                                                   page=1, content_page=21, level=1)))
    check("on: in-tree 第-form title is still coverage, no double node",
          not split_nodes(_tree) and len(titles(_tree)) == 2, titles(_tree))
with use_pack({"tree": {"toc_materialize_di_alias": True}}):
    _body = node(content="第附录 A 资料性附录\n附录正文。", page=30)
    _tree = tree(node(title="第1章 总则", content="正文", level=1, page=2), _body)
    materialize_toc_lines_in_tree(_tree, toc(entry("2 章 金属材料的牌号和代号",
                                                   page=1, content_page=21, level=1)))
    check("on: a 第-form line matching no key stays untouched",
          not split_nodes(_tree) and _body["content"].startswith("第附录 A"), _body["content"])
with use_pack({"tree": {"toc_inline_title_split": True,
                        "toc_materialize_di_alias": True}}):
    _body = node(content="1.1.2 生铁的分类生铁的分类见表 1-4。", page=2)
    _tree = tree(node(title="第1章 金属材料的分类", content="正文", level=1, page=1), _body)
    materialize_toc_lines_in_tree(_tree, toc(entry("1.1.2 生铁的分类",
                                                   page=1, content_page=2, level=4)))
    _flags = split_nodes(_tree)
    check("on: the R24-A inline cut is byte-for-byte under the alias",
          len(_flags) == 1 and _body["title"] == "1.1.2 生铁的分类"
          and _body["content"] == "" and "见表" in _body["children"][0]["content"],
          (_body["title"], _body["content"], _body.get("children")))
with use_pack({"tree": {"toc_inline_title_split": True,
                        "toc_body_page_offset": True,
                        "toc_materialize_site_page": True,
                        "toc_materialize_di_alias": True}}):
    _host = node(title="第1章 金属材料的分类", level=1,
                 content="本章介绍牌号与代号。\n第2章 金属材料的牌号和代号\n分类正文。",
                 page=15, children=[node(content="旧正文", page=21)])
    _host["location"] = [{"page": 15}, {"page": 21}]
    _tree = tree(_host)
    materialize_toc_lines_in_tree(
        _tree, toc(entry("2 章 金属材料的牌号和代号", page=0, content_page=7, level=1),
                   linked_ref("2 章 金属材料的牌号和代号", 7, 21)))
    _flags = split_nodes(_tree)
    check("on: keep-phase page carry resolves the 第-form text to the alias key",
          len(_flags) == 1 and _flags[0]["title"] == "第2章 金属材料的牌号和代号"
          and _flags[0]["level"] == 1 and _flags[0]["location"][0]["page"] == 21,
          [(_f["title"], _f["level"], _f["location"]) for _f in _flags])

# ── 17. R28-A: glued TOC line with spaced chain heads ───────────
from page_type_detect.toc_entries import _split_glued_toc_line

_GLUED_SPACED = "4. 2. 31 稀土镁硅铁合金 ………………… 64第 5 章 铸铁 ………………………………… 65"
_GLUED_SPACED_DOTTED = ("5. 6. 2 铬锰钨系抗磨铸铁……………………………………87"
                        " 5. 6. 3 铬锰钨系抗磨铸铁的应用………………88")
_GLUED_NOSPACE = ("第1章 绪论…………………………………………………………1"
                  "第2章 材料的力学性能………………12")
_WRAP = "而铸铁的石墨形态对性能有重要影响……………………………………该方法的优点在于工艺简"
_SINGLE_SPACED = "第 5 章 铸铁 ………………………………………………………65"
_GLUED_3RD_SPACED = "第1章 A……1第2章 B……10第 3 章 C……20"

_OFF = {}
with use_pack({"tree": {"toc_listing_spaced_head": False}}):
    for _k, _v in (("glued", _GLUED_SPACED), ("dotted", _GLUED_SPACED_DOTTED),
                   ("nospace", _GLUED_NOSPACE), ("wrap", _WRAP),
                   ("single", _SINGLE_SPACED), ("3rd", _GLUED_3RD_SPACED)):
        _OFF[_k] = _split_glued_toc_line(_v)

with use_pack({"tree": {"toc_listing_spaced_head": True}}):
    check("on: spaced 第 tail cut at the joint, tail head normalized",
          _split_glued_toc_line(_GLUED_SPACED) ==
          ["4. 2. 31 稀土镁硅铁合金 ………………… 64",
           "第5章 铸铁 ………………………………… 65"],
          _split_glued_toc_line(_GLUED_SPACED))
    check("on: spaced dotted chain cut into the raw entries",
          _split_glued_toc_line(_GLUED_SPACED_DOTTED) ==
          ["5. 6. 2 铬锰钨系抗磨铸铁……………………………………87",
           "5. 6. 3 铬锰钨系抗磨铸铁的应用………………88"],
          _split_glued_toc_line(_GLUED_SPACED_DOTTED))
    check("on: R25 no-space glued line byte-for-byte",
          _split_glued_toc_line(_GLUED_NOSPACE) == _OFF["nospace"],
          _split_glued_toc_line(_GLUED_NOSPACE))
    check("on: wrapped fragment stays uncut",
          _split_glued_toc_line(_WRAP) == [_WRAP], _split_glued_toc_line(_WRAP))
    check("on: standalone spaced line never normalized without a cut",
          _split_glued_toc_line(_SINGLE_SPACED) == [_SINGLE_SPACED],
          _split_glued_toc_line(_SINGLE_SPACED))
    check("on: 3-entry chain with spaced last head cuts to 3",
          _split_glued_toc_line(_GLUED_3RD_SPACED) ==
          ["第1章 A……1", "第2章 B……10", "第3章 C……20"],
          _split_glued_toc_line(_GLUED_3RD_SPACED))

with use_pack({"tree": {"toc_listing_spaced_head": False}}):
    for _k, _v in (("glued", _GLUED_SPACED), ("dotted", _GLUED_SPACED_DOTTED),
                   ("wrap", _WRAP), ("single", _SINGLE_SPACED), ("3rd", _GLUED_3RD_SPACED)):
        check(f"off: {_k} line byte-for-byte R27",
              _split_glued_toc_line(_v) == _OFF[_k], _split_glued_toc_line(_v))

# ── 18. R29-A: glued TOC line with an in-line chain-head seam ─────
# 77552-style front-TOC lines glue the next entry's spaced head INSIDE
# the line, past where the R28 full-match cut point can reach; the seam
# gate (head side ends with leader+page or starts with a spaced head,
# tail side is a spaced numbered/附录 head with its own leader+page)
# cuts there; a spaced 第-form tail never cuts the seam.
_MID_E61 = "方法………………………………… 21 4. 2. 4 金属锰 ……………………………… 51"
_MID_E64 = "2. 2. 10 高温合金和金属间化合物高温 4. 2. 7 锰铁 ……………………………… 53"
_MID_E154 = ("轴承钢 ……………………… 158 7. 2. 6 冷镦和冷挤压用钢 …………… 158"
             " 7. 2. 7 涡轮机高温螺栓用钢 … 161")
_MID_E794 = ("附录……………………… 1153附录 A 金属材料常用力学性能的符号 ……… 1153"
             "附录 B ……………………1154")
_MID_STD = "4. 2. 5 依据 GB/T 1222.1-2012 的规定 ……………………………… 45"
# 74324 front TOC glues a 第-form chapter line after a page; its tree
# merges chapter entries from body headings, so the seam must stay uncut.
_MID_DI = ("智能选型与仿真软件xProPneu ………………… 1037"
           "第 18章 液压数字孪生建模与HyPneu仿真软件……… 1038")
# 74324 two-column interleaving: left-column head is unspaced and the
# right-column head is too; the seam must not fire there.
_TWCOL_A = "8.2.1 单向比例电磁铁的结构与工作 9.5 比例方向控制阀 ………………… 498"
_TWCOL_B = "原理………………………… 401 9.5.1 比例方向控制阀的分类 …… 498"

_OFF18 = {}
with use_pack({"tree": {"toc_listing_spaced_head": True,
                        "toc_listing_midline_head": False}}):
    for _k, _v in (("glued", _GLUED_SPACED), ("dotted", _GLUED_SPACED_DOTTED),
                   ("nospace", _GLUED_NOSPACE), ("wrap", _WRAP),
                   ("single", _SINGLE_SPACED), ("3rd", _GLUED_3RD_SPACED),
                   ("e61", _MID_E61), ("e64", _MID_E64), ("e154", _MID_E154),
                   ("e794", _MID_E794), ("std", _MID_STD), ("di", _MID_DI),
                   ("twcol_a", _TWCOL_A), ("twcol_b", _TWCOL_B)):
        _OFF18[_k] = _split_glued_toc_line(_v)

# explicit false: the promoted R40 default would else bleed into the R29
# on-goldens (e64's swallowed seam now joins head+tail; §29 covers on).
with use_pack({"tree": {"toc_listing_spaced_head": True,
                        "toc_listing_midline_head": True,
                        "toc_listing_midline_tail_entry": False}}):
    check("on: page-bounded head cuts at the spaced dotted seam (e61)",
          _split_glued_toc_line(_MID_E61) ==
          ["方法………………………………… 21",
           "4. 2. 4 金属锰 ……………………………… 51"],
          _split_glued_toc_line(_MID_E61))
    check("on: head-starting side cuts at the in-line seam (e64)",
          _split_glued_toc_line(_MID_E64) ==
          ["2. 2. 10 高温合金和金属间化合物高温",
           "4. 2. 7 锰铁 ……………………………… 53"],
          _split_glued_toc_line(_MID_E64))
    check("on: seam earlier than the R28 point wins and chains (e154)",
          _split_glued_toc_line(_MID_E154) ==
          ["轴承钢 ……………………… 158",
           "7. 2. 6 冷镦和冷挤压用钢 …………… 158",
           "7. 2. 7 涡轮机高温螺栓用钢 … 161"],
          _split_glued_toc_line(_MID_E154))
    check("on: digit-adjacent 附录 seam cuts to three parts (e794)",
          _split_glued_toc_line(_MID_E794) ==
          ["附录……………………… 1153",
           "附录 A 金属材料常用力学性能的符号 ……… 1153",
           "附录 B ……………………1154"],
          _split_glued_toc_line(_MID_E794))
    check("on: dotted standard code never cut mid-token",
          _split_glued_toc_line(_MID_STD) == [_MID_STD],
          _split_glued_toc_line(_MID_STD))
    check("on: page-glued spaced 第-form tail never cuts the seam (74324 shape)",
          _split_glued_toc_line(_MID_DI) == [_MID_DI],
          _split_glued_toc_line(_MID_DI))
    check("on: two-column glued line stays uncut (74324 shape)",
          _split_glued_toc_line(_TWCOL_A) == [_TWCOL_A],
          _split_glued_toc_line(_TWCOL_A))
    check("on: wrapped left column with unspaced right head stays uncut",
          _split_glued_toc_line(_TWCOL_B) == _OFF18["twcol_b"],
          _split_glued_toc_line(_TWCOL_B))
    for _k in ("glued", "dotted", "nospace", "wrap", "single", "3rd", "di",
               "twcol_a", "twcol_b"):
        _v = {"glued": _GLUED_SPACED, "dotted": _GLUED_SPACED_DOTTED,
              "nospace": _GLUED_NOSPACE, "wrap": _WRAP,
              "single": _SINGLE_SPACED, "3rd": _GLUED_3RD_SPACED,
              "di": _MID_DI,
              "twcol_a": _TWCOL_A, "twcol_b": _TWCOL_B}[_k]
        check(f"on: R28 golden {_k} line byte-for-byte",
              _split_glued_toc_line(_v) == _OFF18[_k],
              _split_glued_toc_line(_v))

with use_pack({"tree": {"toc_listing_spaced_head": True,
                        "toc_listing_midline_head": False}}):
    for _k, _v in (("e61", _MID_E61), ("e64", _MID_E64), ("e154", _MID_E154),
                   ("e794", _MID_E794), ("std", _MID_STD), ("di", _MID_DI),
                   ("twcol_a", _TWCOL_A), ("twcol_b", _TWCOL_B)):
        check(f"off: {_k} line byte-for-byte R28",
              _split_glued_toc_line(_v) == _OFF18[_k],
              _split_glued_toc_line(_v))

# ── 19. R30-A: special-block materialize sites (table-family blocks) ──
# A heading printed verbatim inside a table block never enters the R23
# site stream; on, its line re-enters the gates in block document order
# with position-based context and the sequence-order tie gate.  The
# p76 shape (children [N(==pos), …, host(min<pos)]) keeps rejecting the
# inverted tie; the p917/p974 shape (N a direct child, min == pos) splices
# the part in front and rides the sequence; ('x',)-form ties pass.


def _bnode(title="", content="", level=-1, page=None, y=None, children=None,
           type_="text"):
    """node() with bbox-bearing location: own position is (page, y)."""
    return {"type": type_, "title": title, "metadata": "", "content": content,
            "level": level,
            "location": ([{"page": page, "bbox": [0.1, y, 0.9, y + 0.02]}]
                         if page is not None else []),
            "block_index": [], "block_ids": [],
            "children": list(children or [])}


def _dump(t):
    return json.dumps(t, ensure_ascii=False, sort_keys=True)


def _blk(content, page=2, y=0.2, type_="table", page_type=None):
    b = {"type": type_, "page": page, "bbox": [0.1, y, 0.9, y + 0.4],
         "content": content}
    if page_type:
        b["page_type"] = page_type
    return b


_ON19 = {"tree": {"toc_inline_title_split": True, "toc_body_page_offset": True,
                  "toc_line_site_expand": True,
                  "toc_materialize_special_sites": True}}
_OFF19 = {"tree": {"toc_inline_title_split": True, "toc_body_page_offset": True,
                   "toc_line_site_expand": True,
                   "toc_materialize_special_sites": False}}
_L26 = "4.2.26 \u91d1\u5c5e\u9530"
_B26 = "4.2.26 \u91d1\u5c5e\u9530\n<fcel>\u6570\u636e<fcel>"


def _run19(t, blocks, pack):
    with use_pack(pack):
        return materialize_toc_lines_in_tree(t, toc(entry(_L26)), special_blocks=blocks)


# off: byte-for-byte the pre-R30 pass, blocks present or not
_t = tree(_bnode(page=2, y=0.05, type_="table"))
_a = _dump(_run19(copy.deepcopy(_t), [_blk(_B26)], _OFF19))
_b = _dump(_run19(copy.deepcopy(_t), None, _OFF19))
check("off: special blocks byte-for-byte the pre-R30 pass", _a == _b)
check("on: no special_blocks is a no-op",
      _dump(_run19(copy.deepcopy(_t), None, _ON19)) == _dump(_t))

# on: line inside a table host splices into the host's children[0]
# (host min < pos_b shape; part lands under the host)
_t = tree(_bnode(page=2, y=0.05, type_="table"))
_run19(_t, [_blk(_B26)], _ON19)
_host = _t["children"][0]
check("on: inline table-block heading lands in the host's children[0]",
      _host["children"] and _host["children"][0]["title"] == _L26
      and _host["children"][0]["type"] == "text"
      and _host["children"][0].get("toc_line_split") is True,
      _dump(_host["children"][:1]))

# on: p917 shape — tie N is a direct child with min == pos_b, so the
# part splices in FRONT and sequence order matches numbering order
_t = tree(_bnode(title="4.2.27 \u7845\u94c1", page=2, y=0.2),)
_run19(_t, [_blk(_B26)], _ON19)
check("on: p917 tie child (min == pos_b) passes the tie gate, part first",
      [c["title"] for c in _t["children"]] == [_L26, "4.2.27 \u7845\u94c1"],
      [c["title"] for c in _t["children"]])

# on: p76 shape — host with min < pos_b comes AFTER the tie N, so the
# part would land after N and invert the sequence: rejected, tree intact
_t = tree(_bnode(title="4.2.27 \u7845\u94c1", page=2, y=0.2),
          _bnode(page=2, y=0.1, type_="table", children=[_bnode(page=2, y=0.15)]))
_before = _dump(_t)
_run19(_t, [_blk(_B26)], _ON19)
check("on: p76 inverted tie stays rejected, tree byte-for-byte",
      _dump(_t) == _before, _dump(_t))

# on: a non-successor tie at the same position never fires the gate,
# even in the p76 landing order
_t = tree(_bnode(title="4.2.30 \u94bc\u94c1", page=2, y=0.2),
          _bnode(page=2, y=0.1, type_="table"))
_run19(_t, [_blk(_B26)], _ON19)
check("on: non-successor tie passes the gate even in inverted order",
      any(c["title"] == _L26 for c in _t["children"][1]["children"]), _dump(_t))

# on: chain gate still rules — 4.2.26 under 第9章 context is refused
_t = tree(_bnode(title="\u7b2c9\u7ae0 \u6db2\u538b", page=2, y=0.1))
_before = _dump(_t)
_run19(_t, [_blk(_B26)], _ON19)
check("on: chain gate rejects 4.2.26 under a 第9章 context", _dump(_t) == _before,
      _dump(_t))

# on: coverage skip — an entry the tree already titles is never doubled
_t = tree(_bnode(title=_L26, page=2, y=0.2))
_before = _dump(_t)
_run19(_t, [_blk(_B26)], _ON19)
check("on: in-tree coverage skips an already-titled entry", _dump(_t) == _before,
      _dump(_t))

# on: scan filter — plain text blocks and toc-page tables never ride
# the special pass
# (R42-E: the R41-A/C flags now default true; this pair tests ONLY the
# special-pass scan filter, so pin the R41 seats closed — R41-C's raw
# revisit legitimately fires on a text-typed frame-page line whose head
# is the full key, the e797 shape; §31/§32 own that behavior.)
_ON19_41OFF = {"tree": dict(_ON19["tree"],
                             toc_materialize_fragment_join=False,
                             toc_materialize_rawline_revisit=False,
                             toc_materialize_entry_order_gate=False)}
_t = tree(_bnode(page=2, y=0.2))
_before = _dump(_t)
_run19(_t, [_blk(_B26, type_="text")], _ON19_41OFF)
check("on: text-typed blocks are out of the special scan", _dump(_t) == _before,
      _dump(_t))
_run19(_t, [_blk(_B26, page_type="toc")], _ON19_41OFF)
check("on: toc-page tables are out of the special scan", _dump(_t) == _before,
      _dump(_t))

# on: markup-stripped line hits after the tag strip ('<' no longer
# poisons the inline exclusion and the markup boundary is a delimiter)
_t = tree(_bnode(page=2, y=0.05, type_="table"))
_run19(_t, [_blk("<fcel>4. 2. 26 \u91d1\u5c5e\u9530<fcel>")], _ON19)
check("on: markup line hits after tag stripping",
      _t["children"][0]["children"][0]["title"] == "4. 2. 26 \u91d1\u5c5e\u9530",
      _dump(_t["children"][0]["children"][:1]))

# ── 20. R31-A: materialized page-order fix ACROSS children lists ──
# R26-A's trigger sees only DIRECT materialized children and sorts only
# within one list; R31-A extends the page sort to every list whose subtree
# holds materialized nodes (band49: the R30 wrapper rides in the host list
# above 4.1.1 p60) and lifts the flagged side of the first flatten
# inversion into the other side's list at its (page, old-flatten-pos)
# place (band43: p57 parts under 3.2 jump past 3.2.1 p55).  Only flagged
# nodes move: flagless inversions, in-subtree pairs and inversion-free
# trees are byte-for-byte untouched.


def _n20(title, page, flag=False, children=None):
    n = node(title=title, page=page, children=children)
    if flag:
        n["toc_line_split"] = True
    return n


# band43: the flagged p57 part under host p55 flattens BEFORE host-level
# 3.2.1 p55; the lift re-places it in the host list at its page slot
# (rule wiring is the gold matrix's job, as for R26-A)
_t = tree(_n20("3.2 气缸", 55, children=[_n20("3.2.5 密封", 57, flag=True)]),
          _n20("3.2.1 总装", 55))
_lift_materialized_page_order(_t)
check("on: band43 part lands after host-level 3.2.1 in the flatten",
      [c["title"] for c in _t["children"]] == ["3.2 气缸", "3.2.1 总装", "3.2.5 密封"],
      _dump(_t))
check("on: band43 leaves the host childless",
      not _t["children"][0].get("children"), _dump(_t["children"][0]))

# band49: the wrapper itself carries no flag, the extended sort orders the
# host list by page without any lift move
_t = tree(_n20("4.1 泵壳", 70, children=[_n20("4.1.1 材料", 70, flag=True)]),
          _n20("4.1.2 装配", 60))
_lift_materialized_page_order(_t)
check("on: subtree-triggered sort orders the band49 list",
      [c["title"] for c in _t["children"]] == ["4.1.2 装配", "4.1 泵壳"],
      _dump(_t))

# no flag anywhere: the pass never touches a tree
_t = tree(_n20("A", 70), _n20("B", 60))
_before20 = _dump(_t)
_lift_materialized_page_order(_t)
check("on: flagless inversions are untouched", _dump(_t) == _before20, _dump(_t))

# inversion-free tree: no-op by construction
_t = tree(_n20("A", 55, children=[_n20("A.1", 57, flag=True)]), _n20("B", 60))
_before20 = _dump(_t)
_lift_materialized_page_order(_t)
check("on: inversion-free tree is a no-op", _dump(_t) == _before20, _dump(_t))

# in-subtree pair: the mover is blocked, the walk terminates, tree intact
_t = _n20("7 液压", 70, flag=True, children=[_n20("7.1 泵", 60, flag=True)])
_t = tree(_t)
_before20 = _dump(_t)
_lift_materialized_page_order(_t)
check("on: in-subtree pair blocks the mover, tree byte-for-byte",
      _dump(_t) == _before20, _dump(_t))

# placement: the mover lands at its (page, old-flatten-pos) slot inside the
# other side's list, not merely appended
_t = tree(_n20("X", 55, children=[_n20("X.9", 57, flag=True)]),
          _n20("", 55, children=[_n20("H.1", 56)]))
_lift_materialized_page_order(_t)
check("on: lifted part places by page inside the target list",
      not _t["children"][0].get("children")
      and [c["title"] for c in _t["children"][1]["children"]] == ["H.1", "X.9"],
      _dump(_t))

# ── 21. R32-B: same-page ties the TOC's own row order contradicts ──
# e20: the body prints 2.2.2 before its sibling 2.2.1 on the same page and
# the TOC lists 2.2.1's row first — the flagged side is re-placed in the
# other side's list at its ekey slot.  Every shape the R32-A forensics
# proved is NOT gold (ekey vs numbering contradictions, prefix ancestors,
# headers vs their own sections, bare 小节 items, entry-less nodes) must
# stay byte-for-byte intact.


def _e21(title):
    return {"title": title}


_ENTS21 = [_e21("2. 2. 1 \u94dc\u53ca\u94dc\u5408\u91d1\u724c\u53f7\u7684\u8868\u793a\u65b9\u6cd5"),
           _e21("2. 2. 2 \u94dd\u53ca\u94dd\u5408\u91d1\u724c\u53f7\u7684\u8868\u793a\u65b9\u6cd5")]


def _tie21():
    return tree(_n20("", None, children=[_n20("2. 2. 2 \u94dd\u53ca\u94dd\u5408\u91d1\u724c\u53f7\u7684\u8868\u793a\u65b9\u6cd5", 30, flag=True)]),
                _n20("2. 2. 1 \u94dc\u53ca\u94dc\u5408\u91d1\u724c\u53f7\u7684\u8868\u793a\u65b9\u6cd5", 30))


# e20 shape: the flagged 2.2.2 rides before 2.2.1 and the TOC lists
# 2.2.1's row first: the lift re-homes it after 2.2.1 in the target list
_t = _tie21()
_lift_materialized_page_tie(_t, _ENTS21)
check("on: ekey-agreeing dotted sibling tie lifts the flagged row",
      [c["title"] for c in _t["children"]] == ["", _ENTS21[0]["title"], _ENTS21[1]["title"]],
      _dump(_t))
check("on: tie lift empties the donor list", not _t["children"][0].get("children"),
      _dump(_t["children"][0]))

# ekey contradicts the numbering (entries swapped): never moves
_t = _tie21()
_b21 = _dump(_t)
_lift_materialized_page_tie(_t, _ENTS21[::-1])
check("on: ekey-vs-numbering contradiction is byte-for-byte", _dump(_t) == _b21, _dump(_t))

# e22 shape: ekey order contradicts the dotted numbering (7.4.4 vs 7.4.5)
_t = tree(_n20("", None, children=[_n20("7. 4. 4 \u4f18\u8d28\u78b3\u7d20\u7ed3\u6784\u94a2\u51b7\u8f67\u94a2\u677f\u548c\u94a2\u5e26", 214, flag=True)]),
          _n20("7. 4. 5 \u4f18\u8d28\u78b3\u7d20\u7ed3\u6784\u94a2\u70ed\u8f67\u94a2\u677f\u548c\u94a2\u5e26", 214))
_b21 = _dump(_t)
_lift_materialized_page_tie(_t, [_e21("7. 4. 5 \u4f18\u8d28\u78b3\u7d20\u7ed3\u6784\u94a2\u70ed\u8f67\u94a2\u677f\u548c\u94a2\u5e26"),
                                 _e21("7. 4. 4 \u4f18\u8d28\u78b3\u7d20\u7ed3\u6784\u94a2\u51b7\u8f67\u94a2\u677f\u548c\u94a2\u5e26")])
check("on: numbering contradicts ekey is byte-for-byte", _dump(_t) == _b21, _dump(_t))

# prefix shape: 4.1 vs 4.1.5 is ancestor order, never a tie
_t = tree(_n20("", None, children=[_n20("4. 1. 5 \u7403\u58a8\u94f8\u94c1\u7528\u751f\u94c1", 61, flag=True)]),
          _n20("4. 1 \u751f\u94c1", 61))
_b21 = _dump(_t)
_lift_materialized_page_tie(_t, [_e21("4. 1 \u751f\u94c1"), _e21("4. 1. 5 \u7403\u58a8\u94f8\u94c1\u7528\u751f\u94c1")])
check("on: prefix shape is byte-for-byte", _dump(_t) == _b21, _dump(_t))

# header vs its own section: 第N章 has no dotted numbering at all
_t = tree(_n20("", None, children=[_n20("第 2 章 \u91d1\u5c5e\u6750\u6599\u7684\u724c\u53f7\u548c\u4ee3\u53f7", 21, flag=True)]),
          _n20("2. 1 \u94a2\u94c1\u6750\u6599\u724c\u53f7\u7684\u8868\u793a\u65b9\u6cd5", 21))
_b21 = _dump(_t)
_lift_materialized_page_tie(_t, [_e21("2. 1 \u94a2\u94c1\u6750\u6599\u724c\u53f7\u7684\u8868\u793a\u65b9\u6cd5"),
                                 _e21("第 2 章 \u91d1\u5c5e\u6750\u6599\u7684\u724c\u53f7\u548c\u4ee3\u53f7")])
check("on: header-vs-own-section shape is byte-for-byte", _dump(_t) == _b21, _dump(_t))

# 74324 shape: a bare 小节 item ('1.x', no dotted numbering) never moves
_t = tree(_n20("", None, children=[_n20("2. 12. 4 \u6db2\u538b\u7f38\u8d1f\u8d1f\u8f7d", 201, flag=True)]),
          _n20("1.\u6db2\u538b\u8d1f\u8d1f\u8f7d\u4e0b\u5e73\u8861\u9600", 201))
_b21 = _dump(_t)
_lift_materialized_page_tie(_t, [_e21("1.\u6db2\u538b\u8d1f\u8d1f\u8f7d\u4e0b\u5e73\u8861\u9600"),
                                 _e21("2. 12. 4 \u6db2\u538b\u7f38\u8d1f\u8d1f\u8f7d")])
check("on: bare 小节 item never moves under the tie gate", _dump(_t) == _b21, _dump(_t))

# no TOC entries at all: ekey INF both sides, no-op by construction
_t = _tie21()
_b21 = _dump(_t)
_lift_materialized_page_tie(_t, [])
check("on: entry-less pair is a no-op", _dump(_t) == _b21, _dump(_t))

# in-subtree pair: the mover is blocked, tree byte-for-byte
_t = tree(_n20("2. 2. 2 \u94dd\u53ca\u94dd\u5408\u91d1\u724c\u53f7\u7684\u8868\u793a\u65b9\u6cd5", 30, flag=True,
               children=[_n20("2. 2. 1 \u94dc\u53ca\u94dc\u5408\u91d1\u724c\u53f7\u7684\u8868\u793a\u65b9\u6cd5", 30)]))
_b21 = _dump(_t)
_lift_materialized_page_tie(_t, _ENTS21)
check("on: in-subtree pair blocks the mover, tree byte-for-byte", _dump(_t) == _b21, _dump(_t))

# flagless pair: the tie never fires without a mover
_t = tree(_n20("", None, children=[_n20("2. 2. 2 \u94dd\u53ca\u94dd\u5408\u91d1\u724c\u53f7\u7684\u8868\u793a\u65b9\u6cd5", 30)]),
          _n20("2. 2. 1 \u94dc\u53ca\u94dc\u5408\u91d1\u724c\u53f7\u7684\u8868\u793a\u65b9\u6cd5", 30))
_b21 = _dump(_t)
_lift_materialized_page_tie(_t, _ENTS21)
check("on: flagless pair is byte-for-byte", _dump(_t) == _b21, _dump(_t))

# e684 shape: cross-section tie (20.12 vs 20.11.3) with ekey agreeing fires
_t = tree(_n20("", None, children=[_n20("20. 12 \u94e5", 1009, flag=True)]),
          _n20("20. 11. 3 \u6c1f\u5316\u94d2", 1009))
_lift_materialized_page_tie(_t, [_e21("20. 11. 3 \u6c1f\u5316\u94d2"), _e21("20. 12 \u94e5")])
check("on: ekey-agreeing cross-section tie lifts the flagged row",
      [c["title"] for c in _t["children"]] == ["", "20. 11. 3 \u6c1f\u5316\u94d2", "20. 12 \u94e5"],
      _dump(_t))

# ── 22. R33-A: the special-site tie gate reads ekey evidence ──
# R30 rejected every p76-shape insertion because the printed successor N
# ties before the part; R32-B's tree tie re-lands exactly that pair at the
# build tail in ekey order, so on the tie rule the gate allows the
# insertion when ekey(cand) < ekey(N) with BOTH sides carrying a TOC
# entry.  ekey-inverted pairs, entry-less N and the rule-off pack stay
# byte-for-byte the R30 pass.

_N27 = "4. 2. 27 \u7845\u94c1"
_N30 = "4. 2. 30 \u94bc\u94c1"
_ON22 = {"tree": dict(_ON19["tree"], toc_materialize_special_tie=True)}
# explicit false: the promoted default would else bleed into _ON19 packs
_OFF22 = {"tree": dict(_ON19["tree"], toc_materialize_special_tie=False)}


def _run22(t, blocks, pack, entries):
    with use_pack(pack):
        return materialize_toc_lines_in_tree(t, toc(*entries), special_blocks=blocks)


def _p76():
    # p76 shape: N at the block position, host min strictly below it
    return tree(_bnode(title=_N27, page=2, y=0.2),
                _bnode(page=2, y=0.1, type_="table",
                       children=[_bnode(page=2, y=0.15)]))


def _flat22(t):
    out = []

    def walk(n):
        for c in n.get("children") or []:
            if str(c.get("title", "") or "").strip():
                out.append(c["title"])
            walk(c)
    walk(t)
    return out


# e83 shape: ekey(cand) < ekey(N) allows the insertion; the deep landing
# still flattens N-first, and the build-tail R32-B tie re-homes the pair
# in ekey order.
_parts22 = [entry(_L26), entry(_N27)]
_t = _p76()
_run22(_t, [_blk(_B26)], _ON22, _parts22)
check("on: ekey-agreeing tie inserts the part despite the N-first flatten",
      _L26 in _flat22(_t) and _flat22(_t).index(_L26) > _flat22(_t).index(_N27),
      _flat22(_t))
_lift_materialized_page_tie(_t, _parts22)
check("on: build-tail tie re-lands the pair in ekey order",
      _flat22(_t)[:2] == [_L26, _N27], _flat22(_t))

# ekey inverted (TOC lists N's row first): the R30 rejection stands,
# byte-for-byte the rule-off pass.
_rev22 = [entry(_N27), entry(_L26)]
_t = _p76()
_before22 = _dump(_t)
_run22(_t, [_blk(_B26)], _ON22, _rev22)
check("on: ekey-inverted tie stays rejected", _dump(_t) == _before22, _dump(_t))

# N without a TOC entry: ekey INF, rejection stands byte-for-byte.
_t = _p76()
_before22 = _dump(_t)
_run22(_t, [_blk(_B26)], _ON22, [entry(_L26)])
check("on: entry-less N keeps the R30 rejection", _dump(_t) == _before22, _dump(_t))

# rule off: ekeys never built, the R30 gate is byte-for-byte intact even
# with ekey-agreeing entries present.
_t = _p76()
_a22 = _dump(_run22(_p76(), [_blk(_B26)], _ON22, _parts22))
_b22 = _dump(_run22(_t, [_blk(_B26)], _OFF22, _parts22))
check("off: rule off is byte-for-byte the R30 pass", _a22 != _b22 and _b22 == _dump(_p76()), _dump(_t))

# non-successor N (4.2.30): the tie gate never fires for it, so the
# ekeys map changes nothing over R30.
_t = tree(_bnode(title=_N30, page=2, y=0.2),
          _bnode(page=2, y=0.1, type_="table", children=[_bnode(page=2, y=0.15)]))
_b22 = _dump(_run22(tree(_bnode(title=_N30, page=2, y=0.2),
                         _bnode(page=2, y=0.1, type_="table",
                                children=[_bnode(page=2, y=0.15)])),
                    [_blk(_B26)], _ON19, [entry(_L26), entry(_N30)]))
_run22(_t, [_blk(_B26)], _ON22, [entry(_L26), entry(_N30)])
check("on: non-successor N is byte-for-byte the R30 insertion", _dump(_t) == _b22, _dump(_t))

# ── 23. R34-A: fused multi-heading runs in special blocks ──
# The p126/p992 shape: two wanted headings on one special-block line.
# R24-A's rest guard and R25-A's "rest starts with another key" break
# both refuse the pair BY DESIGN; on the multihit rule the run scan
# emits both members when the second starts directly at the first's
# end, and the second lands AFTER its sibling (the same-pos descent
# would otherwise splice it in front and the LCS would drop it).  The
# packs spell the rule explicitly both ways: the promoted default must
# not bleed into either form.

_P23 = "12.3 \u9541\u5408\u91d1\u7ba1\u6750"
_C23 = "12.3.1 \u9541\u5408\u91d1\u70ed\u6324\u538b\u7ba1"
# midcell pinned false: R36's promoted default must not start cutting the
# second member here mid-line and change these runs' shape.
_ON23 = {"tree": dict(_ON19["tree"], toc_materialize_special_multihit=True,
                      toc_materialize_special_midcell=False)}
_OFF23 = {"tree": dict(_ON19["tree"], toc_materialize_special_multihit=False,
                       toc_materialize_special_midcell=False)}


def _run23(t, blocks, pack, entries=()):
    with use_pack(pack):
        return materialize_toc_lines_in_tree(
            t, toc(*(entries or (entry(_P23), entry(_C23)))), special_blocks=blocks)


def _flat23(t):
    return _flat22(t)


# on: the glued pair cuts at the line start and both members materialize,
# parent first (sibling placement).
_t = tree(_bnode(page=2, y=0.05, type_="table"))
_run23(_t, [_blk(_P23 + _C23 + "\u7684\u76d1\u6210\u5206\u89c1\u8868")], _ON23)
_host23 = _t["children"][0]
check("on: glued pair materializes both members, parent first",
      [c["title"] for c in _host23["children"][:2]] == [_P23, _C23]
      and all(c["type"] == "text" and c.get("toc_line_split")
              for c in _host23["children"][:2]),
      _dump(_host23["children"][:2]))

# off: the R24/R25 refusals stand byte-for-byte.
_t = tree(_bnode(page=2, y=0.05, type_="table"))
_b23 = _dump(_t)
_run23(_t, [_blk(_P23 + _C23 + "\u7684\u76d1\u6210\u5206\u89c1\u8868")], _OFF23)
check("off: glued pair is byte-for-byte the R25 refusal", _dump(_t) == _b23, _dump(_t))

# on: prose between the two keys is not adjacency — no run fires, the
# pass stays the R25 site cut of the first member only (rule-off equal).
_line23 = _P23 + " \u89c1\u8868 " + _C23
_a23 = _dump(_run23(tree(_bnode(page=2, y=0.05, type_="table")),
                    [_blk(_line23)], _OFF23))
_t = tree(_bnode(page=2, y=0.05, type_="table"))
_run23(_t, [_blk(_line23)], _ON23)
check("on: prose between the keys keeps the second one out",
      _flat23(_t) == [_P23] and _dump(_t) == _a23, _flat23(_t))

# on: a run member already covered in-tree leaves no half-run: with one
# key gone the scan fires nothing, byte-for-byte the rule-off pass.
_cov23 = tree(_bnode(title=_P23, page=2, y=0.3),
              _bnode(page=2, y=0.05, type_="table"))
_b23 = _dump(_run23(tree(_bnode(title=_P23, page=2, y=0.3),
                         _bnode(page=2, y=0.05, type_="table")),
                    [_blk(_P23 + _C23)], _OFF23))
_run23(_cov23, [_blk(_P23 + _C23)], _ON23)
check("on: a covered member leaves no half-run", _dump(_cov23) == _b23, _dump(_cov23))

# on: both members already covered — the run scan never sees the line as
# wanted, byte-for-byte the rule-off pass.
_cov23b = tree(_bnode(title=_P23, page=2, y=0.3), _bnode(title=_C23, page=2, y=0.4))
_b23 = _dump(_run23(tree(_bnode(title=_P23, page=2, y=0.3), _bnode(title=_C23, page=2, y=0.4)),
                    [_blk(_P23 + _C23)], _OFF23))
_run23(_cov23b, [_blk(_P23 + _C23)], _ON23)
check("on: fully covered run is byte-for-byte inert", _dump(_cov23b) == _b23, _dump(_cov23b))

# ── §24 R35-A: string-tie backfill in page-equal runs ────────────────
# (_lift_materialized_tie_string; both gates and both landing shapes in
# miniature, shapes taken from 77552 e28/e69/e87/e641 and the guard books.)

_t = tree(_bnode("4. 2. 3 \u4e19", page=5, y=0.1),
          _bnode("4. 2. 1 \u7532", page=5, y=0.3),
          _bnode("4. 2. 2 \u4e59", page=5, y=0.5))
_lift_materialized_tie_string(_t)
check("on: max-tiekey row slides back into its string slot",
      [c["title"] for c in _t["children"]]
      == ["4. 2. 1 \u7532", "4. 2. 2 \u4e59", "4. 2. 3 \u4e19"], _dump(_t))

# already string-sorted tie: byte-for-byte inert
_t = tree(_bnode("4. 2. 1 \u7532", page=5, y=0.1),
          _bnode("4. 2. 2 \u4e59", page=5, y=0.3),
          _bnode("4. 2. 3 \u4e19", page=5, y=0.5))
_b24 = _dump(_t)
_lift_materialized_tie_string(_t)
check("on: sorted tie is byte-for-byte inert", _dump(_t) == _b24, _dump(_t))

# R35-B gate: rank-2 x ('3. prose' before a dotted member) never fires —
# the jixie74324 p90 guard shape; x is the max key so only the gate stops it.
_t = tree(_bnode("3. \u6db2\u538b\u6cf5\u6392\u91cf\u7684\u5f62\u6210", page=5, y=0.1),
          _bnode("2. 3. 2 \u6d41\u91cf", page=5, y=0.3))
_b24 = _dump(_t)
_lift_materialized_tie_string(_t)
check("on: rank-2 x never fires (R35-B gate)", _dump(_t) == _b24, _dump(_t))

# R35-C gate: 2-deep pseudo-number x ('6. 7 stat text') never fires —
# the shandong p108 guard shape.
_t = tree(_bnode("6. 7 \u5168\u4e8b\u6545\u6b7b\u4ea1\u7387", page=8, y=0.1),
          _bnode("10. 20. 3 \u8868", page=8, y=0.3))
_b24 = _dump(_t)
_lift_materialized_tie_string(_t)
check("on: 2-deep pseudo-number x never fires (R35-C gate)",
      _dump(_t) == _b24, _dump(_t))

# e69 shape: a run member INSIDE x is hoisted in front of x before the move,
# so it cannot travel with x's subtree.
_m69 = _bnode("4. 2. 5 \u4e59", page=7, y=0.4)
_x69 = _bnode("4. 2. 9 \u4e19", page=7, y=0.2, children=[_m69])
_t = tree(_bnode("4. 2. 1 \u7532", page=7, y=0.1), _x69)
_lift_materialized_tie_string(_t)
check("on: in-subtree member hoists in front of x (e69 shape)",
      [c["title"] for c in _t["children"]]
      == ["4. 2. 1 \u7532", "4. 2. 5 \u4e59", "4. 2. 9 \u4e19"]
      and not _x69.get("children"), _dump(_t))

# e87 shape: a hoist member whose subtree runs past p_x pins x in place.
_m87 = _bnode("4. 2. 5 \u4e59", page=8, y=0.4,
              children=[_bnode("", page=9, y=0.4, content="z")])
_x87 = _bnode("4. 2. 9 \u4e19", page=8, y=0.2, children=[_m87])
_t = tree(_bnode("4. 2. 1 \u7532", page=8, y=0.1), _x87)
_b24 = _dump(_t)
_lift_materialized_tie_string(_t)
check("on: pdrop-unsafe hoist pins x byte-for-byte (e87 shape)",
      _dump(_t) == _b24, _dump(_t))

# e641 shape: the landing member's own subtree crosses p_x, so x lands at
# the HEAD of that member's children instead of after it in the parent list.
_nd641 = _bnode("19. 9. 1 \u94d2", page=9, y=0.4,
                children=[_bnode("", page=10, y=0.4, content="w")])
_t = tree(_bnode("19. 9. 2 \u9452", page=9, y=0.2), _nd641)
_lift_materialized_tie_string(_t)
check("on: cross-page landing member takes x at head-of-nd (e641 shape)",
      len(_t["children"]) == 1 and _t["children"][0] is _nd641
      and _nd641["children"][0].get("title") == "19. 9. 2 \u9452",
      _dump(_t))

# ── §25 R36-A: full-key mid-line scan in special blocks ──────────────
# The 77552 p72/p988/p1004 shapes: a deep dotted heading printed MID a
# table header line behind CJK prose or glued data digits, where the
# R25-A boundary cut refuses by design.  Trust = the full key (deep
# dotted numbering + whole title) matches the TOC entry verbatim.
# Packs spell the rule explicitly both ways: the promoted default must
# not bleed into either form.

_P25 = "19.7.4 \u9517\u7c92"
_D25 = "4.2.28 \u9530\u6c2e\u5408\u91d1"
_S25 = "7.4 \u89c4\u5b9a"
_ON25 = {"tree": dict(_ON19["tree"], toc_materialize_special_midcell=True)}
_OFF25 = {"tree": dict(_ON19["tree"], toc_materialize_special_midcell=False)}


def _run25(t, blocks, pack, entries):
    with use_pack(pack):
        return materialize_toc_lines_in_tree(t, toc(*entries), special_blocks=blocks)


# on: the p988 shape — heading mid-line after CJK prose materializes.
_t = tree(_bnode(page=2, y=0.05, type_="table"))
_run25(_t, [_blk("\u724c\u53f7 \u8f7d\u6d41\u5b50\u8fc1\u79fb\u738719. 7. 4 \u9517\u7c92 \u7535\u963b\u7387")],
       _ON25, [entry(_P25)])
_host25 = _t["children"][0]
check("on: deep dotted key mid a special line materializes (p988 shape)",
      _host25["children"] and _host25["children"][0]["title"] == "19. 7. 4 \u9517\u7c92"
      and _host25["children"][0]["type"] == "text"
      and _host25["children"][0].get("toc_line_split") is True,
      _dump(_host25["children"][:1]))

# off: the R25 refusal stands byte-for-byte.
_t = tree(_bnode(page=2, y=0.05, type_="table"))
_b25 = _dump(_t)
_run25(_t, [_blk("\u724c\u53f7 \u8f7d\u6d41\u5b50\u8fc1\u79fb\u738719. 7. 4 \u9517\u7c92 \u7535\u963b\u7387")],
       _OFF25, [entry(_P25)])
check("off: mid-line class is byte-for-byte the R25 refusal", _dump(_t) == _b25, _dump(_t))

# on: the p1004 glued-data shape — the raw-span scan trims the data run
# outside the cut, the title starts at the heading's own number.
_t = tree(_bnode(page=2, y=0.05, type_="table"))
_run25(_t, [_blk("\u6570\u636e 00024. 2. 28 \u9530\u6c2e\u5408\u91d1 \u4e0b\u9650")],
       _ON25, [entry(_D25)])
check("on: glued data digits stay out of the cut (p1004 shape)",
      _t["children"][0]["children"][0]["title"] == "4. 2. 28 \u9530\u6c2e\u5408\u91d1",
      _dump(_t["children"][0]["children"][:1]))

# on: the 7.4-class shallow 2-segment number is NOT the trusted deep
# dotted form — the pass stays byte-for-byte the rule-off refusal.
_line25 = "\u6309\u7167\u8f7d\u6d41\u5b50\u8fc1\u79fb\u73877. 4 \u89c4\u5b9a\u6267\u884c"
_a25 = _dump(_run25(tree(_bnode(page=2, y=0.05, type_="table")),
                    [_blk(_line25)], _OFF25, [entry(_S25)]))
_t = tree(_bnode(page=2, y=0.05, type_="table"))
_run25(_t, [_blk(_line25)], _ON25, [entry(_S25)])
check("on: shallow numbered key never fires the mid-cell scan",
      _dump(_t) == _a25 and not _flat22(_t), _dump(_t))

# on: p == 0 stays R24 territory — a line STARTING with the key but
# refused by the R24 rest guard (rest opens with a number: listing-line
# class) is not cut by the mid-cell scan either: the R34 run already
# owns the pair, and with the run on, R36 stays byte-for-byte inert on
# it (multihit spelled on in both packs so only R36 itself varies).
_glue25 = _P25 + " " + _C23
_MH_ON25 = {"tree": dict(_ON19["tree"], toc_materialize_special_multihit=True,
                          toc_materialize_special_midcell=True)}
_MH_OFF25 = {"tree": dict(_ON19["tree"], toc_materialize_special_multihit=True,
                           toc_materialize_special_midcell=False)}
_a25 = _dump(_run25(tree(_bnode(page=2, y=0.05, type_="table")),
                    [_blk(_glue25)], _MH_OFF25, [entry(_P25), entry(_C23)]))
_t = tree(_bnode(page=2, y=0.05, type_="table"))
_run25(_t, [_blk(_glue25)], _MH_ON25, [entry(_P25), entry(_C23)])
check("on: run-owned pair stays byte-for-byte R34 (p == 0 skipped)",
      _dump(_t) == _a25 and len(_flat22(_t)) == 2, _dump(_t))

# ── §26 R37-A: un-anchor the mis-anchored entry ──────────────────
# The 77552 e52/e518/e0/e516 shape: the aligner anchored an original
# entry on a node whose title never prints the key — the entry rides
# the anchored skip in _target_entries and can never materialize.
# Only a mis-link with NO resolved anchor carrying the key wsn at all
# drops the anchor; the existing gates decide the rest.

_KEY26 = "4. 1. 4 \u94f8\u9020\u7528\u9ad8\u7eaf\u751f\u94c1"
_DIRTY26 = "4. 1. 3 \u9ad8\u7eaf\u751f\u94c1\u7684\u5316\u5b66\u6210\u5206\u88684-4"
_ON26 = {"tree": dict(_ON19["tree"], toc_materialize_misanchor_unanchor=True)}
_OFF26 = {"tree": dict(_ON19["tree"], toc_materialize_misanchor_unanchor=False)}


def _mis26(anchor_title=_DIRTY26, anchor_id="N-linked", host_pages=4):
    anchor = _bnode(anchor_title, page=3, y=0.2)
    anchor["node_id"] = anchor_id
    host = _bnode(page=host_pages, y=0.1, content=_KEY26 + "\n\u6210\u5206\u8303\u56f4\u89c1\u88684-4")
    return tree(anchor, host)


# on: the mis-link drops and the entry materializes at its verbatim line.
_e26 = entry(_KEY26, page=1, content_page=4, linked=True)
_t = _mis26()
with use_pack(_ON26):
    materialize_toc_lines_in_tree(_t, toc(_e26))
check("on: mis-anchored entry drops the anchor and materializes",
      _e26["node_ids"] == []
      and any(x.startswith("4. 1. 4") for x in titles(_t)), _dump(_t))

# off: byte-for-byte the anchored-skip refusal, anchor intact.
_e26 = entry(_KEY26, page=1, content_page=4, linked=True)
_t = _mis26()
_b26 = _dump(_t)
with use_pack(_OFF26):
    materialize_toc_lines_in_tree(_t, toc(_e26))
check("off: mis-anchor class is byte-for-byte the refusal",
      _dump(_t) == _b26 and _e26["node_ids"] == ["N-linked"], _dump(_t))

# on: an anchor whose title carries the key verbatim is coverage, not a
# mis-link — the anchor stays and nothing materializes.
_e26 = entry(_KEY26, page=1, content_page=4, linked=True)
_t = _mis26(anchor_title=_KEY26 + " \u7684\u5e94\u7528")
with use_pack(_ON26):
    materialize_toc_lines_in_tree(_t, toc(_e26))
check("on: verbatim-carrying anchor is left in place",
      _e26["node_ids"] == ["N-linked"]
      and len([x for x in titles(_t) if x.startswith("4. 1. 4")]) == 1, _dump(_t))

# on: unresolvable ids keep the anchor (conservative) — no second landing.
_e26 = entry(_KEY26, page=1, content_page=4, linked=True)
_t = _mis26(anchor_id="N-ghost")
with use_pack(_ON26):
    materialize_toc_lines_in_tree(_t, toc(_e26))
check("on: unresolvable anchor ids are not un-anchored",
      _e26["node_ids"] == ["N-linked"]
      and not any(x.startswith("4. 1. 4") for x in titles(_t)), _dump(_t))

# on: a non-original entry is out of scope even on a mis-link.
_e26 = dict(entry(_KEY26, page=1, content_page=4, linked=True), source="derived")
_t = _mis26()
with use_pack(_ON26):
    materialize_toc_lines_in_tree(_t, toc(_e26))
check("on: non-original entries keep their anchors",
      _e26["node_ids"] == ["N-linked"]
      and not any(x.startswith("4. 1. 4") for x in titles(_t)), _dump(_t))

# ── §27 R38-A: flagged-member slide in page-equal string-tie runs ────
# (_lift_materialized_tie_string's second candidate: the 77552 e52 p61
# shape, the in-tree invariance, and the ambiguous two-flagged run.)

def _flag27(nd):
    nd["toc_line_split"] = True
    return nd


def _run27(t, pack):
    with use_pack(pack):
        _lift_materialized_tie_string(t)
    return t


_ON27 = {"tree": dict(_ON19["tree"], toc_materialize_tie_mat_slide=True)}
_OFF27 = {"tree": dict(_ON19["tree"], toc_materialize_tie_mat_slide=False)}

# e52 shape: the materialized 4.1.4 leads, in-tree 4.1.3 second,
# materialized 4.1.5 last; only the part's removal sorts the run, so it
# slides between 4.1.3 and 4.1.5 (ekey is NO signal: the 4.1.3 TOC row is
# supplement-backfilled, ek 678 vs 46 — the e22 class R32-B refuses).
_t = tree(_flag27(_bnode("4. 1. 4铸造用高纯生铁", page=61, y=0.2)),
          _bnode("4. 1. 3 铸造用生铁", page=61, y=0.4),
          _flag27(_bnode("4. 1. 5球墨铸铁用生铁", page=61, y=0.6)))
_run27(_t, _ON27)
check("on: the materialized 4.1.4 part slides behind in-tree 4.1.3 (e52)",
      [c["title"] for c in _t["children"]]
      == ["4. 1. 3 铸造用生铁", "4. 1. 4铸造用高纯生铁",
          "4. 1. 5球墨铸铁用生铁"], _dump(_t))

_t = tree(_flag27(_bnode("4. 1. 4铸造用高纯生铁", page=61, y=0.2)),
          _bnode("4. 1. 3 铸造用生铁", page=61, y=0.4),
          _flag27(_bnode("4. 1. 5球墨铸铁用生铁", page=61, y=0.6)))
_b27 = _dump(_t)
_run27(_t, _OFF27)
check("off: the e52 tie shape is byte-for-byte inert", _dump(_t) == _b27, _dump(_t))

# in-tree invariance: removing the in-tree 4.1.4 WOULD sort
# [414, 413, 415part], but R38-A only moves the flagged member — and the
# flagged 4.1.5's removal does not sort — so the run stays put even on.
_t = tree(_bnode("4. 1. 4铸造用高纯生铁", page=61, y=0.2),
          _bnode("4. 1. 3 铸造用生铁", page=61, y=0.4),
          _flag27(_bnode("4. 1. 5球墨铸铁用生铁", page=61, y=0.6)))
_b27 = _dump(_t)
_run27(_t, _ON27)
check("on: in-tree members never slide (only flagged movers qualify)",
      _dump(_t) == _b27, _dump(_t))

# ambiguity: two flagged members whose removals each sort the run → no
# unique mover, the run stays put.
_t = tree(_flag27(_bnode("4. 1. 4铸造用高纯生铁", page=61, y=0.2)),
          _flag27(_bnode("4. 1. 3 铸造用生铁", page=61, y=0.4)),
          _bnode("4. 1. 5球墨铸铁用生铁", page=61, y=0.6))
_b27 = _dump(_t)
_run27(_t, _ON27)
check("on: a two-flagged ambiguous run never fires", _dump(_t) == _b27, _dump(_t))

# ── §28 R39-A: frame rows printed the page before a chapter head ride it ──
# (77552 e282 shape: the materialized chapter-8 tail row on p448 rides the
# in-tree 第9章 head at p449 so the existing lifts land it inside the p449
# run; the in-tree invariance and the no-chaining snapshot.)

_ON28 = {"tree": dict(_ON19["tree"], toc_materialize_frame_site_page=True)}
_OFF28 = {"tree": dict(_ON19["tree"], toc_materialize_frame_site_page=False)}


def _flag28(nd):
    nd["toc_line_split"] = True
    return nd


def _ride28(t, pack):
    with use_pack(pack):
        _ride_materialized_onto_chapter_page(t)
    return t


# e282 shape: the materialized row one page before the chapter head rides it.
_t = tree(_flag28(_bnode("8. 6. 4高速工具钢棒", page=448, y=0.2)),
          _bnode("第 9 章 不锈钢和耐热钢", page=449, y=0.1),
          _bnode("9. 1 不锈钢和耐热钢的牌号和化学成分", page=449, y=0.3))
_ride28(_t, _ON28)
check("on: the materialized chapter-tail row rides the chapter head page",
      _t["children"][0]["location"][0]["page"] == 449, _dump(_t))

# off: byte-for-byte inert.
_t = tree(_flag28(_bnode("8. 6. 4高速工具钢棒", page=448, y=0.2)),
          _bnode("第 9 章 不锈钢和耐热钢", page=449, y=0.1))
_b28 = _dump(_t)
_ride28(_t, _OFF28)
check("off: the frame-page ride is byte-for-byte inert", _dump(_t) == _b28, _dump(_t))

# in-tree invariance: an UNflagged row at p never rides — in-tree order is
# the aligner's business, not this pass's.
_t = tree(_bnode("8. 6. 4高速工具钢棒", page=448, y=0.2),
          _bnode("第 9 章 不锈钢和耐热钢", page=449, y=0.1))
_b28 = _dump(_t)
_ride28(_t, _ON28)
check("on: in-tree rows never ride", _dump(_t) == _b28, _dump(_t))

# no chaining: heads at p+1 and p+2 -- the snapshot is taken BEFORE any ride,
# and each row rides at most once, so p lands on p+1, never p+2.
_t = tree(_flag28(_bnode("5. 8高硅耐蚀铸铁", page=104, y=0.2)),
          _bnode("第 6 章 铸铁", page=105, y=0.1),
          _bnode("第 7 章 铸钢", page=106, y=0.1))
_ride28(_t, _ON28)
check("on: a ride never chains onto the next chapter page",
      _t["children"][0]["location"][0]["page"] == 105, _dump(_t))

# only the riding page's locations move: a row spanning p and an earlier
# page keeps the earlier loc entries intact.
_p28 = _flag28(_bnode("13. 11 钦粉", page=849, y=0.2))
_p28["location"].append({"page": 848, "bbox": [0.1, 0.1, 0.9, 0.12]})
_t = tree(_p28, _bnode("第 14 章 钦及钦合金", page=850, y=0.1))
_ride28(_t, _ON28)
check("on: only locations on the ridden page move",
      [loc["page"] for loc in _p28["location"]] == [850, 848], _dump(_t))

# the seat: materialize itself rides -- entry printed verbatim on p, in-tree
# chapter head at p+1; on lands the part at p+1, off leaves it at p byte-exact.
_KEY28 = "8. 6. 4 高速工具钢棒"


def _mat28():
    host = _bnode(content=_KEY28 + "\n高速工具钢棒的化学成分允许偏差", page=8, y=0.2)
    return tree(host, _bnode("第 9 章 不锈钢和耐热钢", page=9, y=0.1))


_e28 = entry(_KEY28, page=1, content_page=8)
_t = _mat28()
with use_pack(_OFF28):
    materialize_toc_lines_in_tree(_t, toc(_e28))
_b28 = _dump(_t)
_e28 = entry(_KEY28, page=1, content_page=8)
_t = _mat28()
with use_pack(_ON28):
    materialize_toc_lines_in_tree(_t, toc(_e28))
_part28 = split_nodes(_t)[0]
check("seat: materialize rides the frame row onto the chapter head page",
      _part28["location"][0]["page"] == 9, _dump(_t))
_part28["location"][0]["page"] = 8
check("seat: off is byte-exact, on differs only by the ridden page",
      _dump(_t) == _b28, _dump(_t))

# ── 29. R40-A: swallowed-seam glued lines emit merged join + tail ────
# (77552 p5 e60/e64/e70 shape: the R28 match swallowed the seam entry
# inside its own title, the parent lost its leaders+page; today pass-2
# absorb rebuilds the polluted merged entry — the parent's carrier — and
# the tail entry dies.  The rule emits the same merged line PLUS the tail
# as its own line.  Head-starting lines only: the e61 shape (head side
# page-ending) already yields both entries through R29 and must stay
# byte-for-byte R29; boundary cuts and the 74324 two-column shapes too.)

_MID_E60 = "2. 2. 7 贵金属及其合金牌号的表示 4. 2. 3 高纯金属铬 ………………………… 50"
_MID_E70 = "2. 4 钢铁及其合金牌号统一数字代号 4. 2. 13 钒铁 ……………………………… 57"

_ON29 = {"tree": {"toc_listing_spaced_head": True,
                  "toc_listing_midline_head": True,
                  "toc_listing_midline_tail_entry": True}}
_OFF29 = {"tree": {"toc_listing_spaced_head": True,
                   "toc_listing_midline_head": True,
                   "toc_listing_midline_tail_entry": False}}

_OFFSNAP29 = {}
with use_pack(_OFF29):
    for _k, _v in (("e60", _MID_E60), ("e64", _MID_E64), ("e70", _MID_E70),
                   ("e61", _MID_E61), ("e154", _MID_E154),
                   ("twcol_a", _TWCOL_A), ("twcol_b", _TWCOL_B)):
        _OFFSNAP29[_k] = _split_glued_toc_line(_v)

with use_pack(_OFF29):
    for _k, _v in (("e60", _MID_E60), ("e64", _MID_E64), ("e70", _MID_E70),
                   ("e61", _MID_E61), ("e154", _MID_E154),
                   ("twcol_a", _TWCOL_A), ("twcol_b", _TWCOL_B)):
        check(f"off: {_k} line byte-for-byte R29",
              _split_glued_toc_line(_v) == _OFFSNAP29[_k], _split_glued_toc_line(_v))

with use_pack(_ON29):
    check("on: e60 swallowed seam emits merged join + tail entry",
          _split_glued_toc_line(_MID_E60) ==
          ["2. 2. 7 贵金属及其合金牌号的表示4. 2. 3 高纯金属铬 ………………………… 50",
           "4. 2. 3 高纯金属铬 ………………………… 50"],
          _split_glued_toc_line(_MID_E60))
    check("on: e64 swallowed seam emits merged join + tail entry",
          _split_glued_toc_line(_MID_E64) ==
          ["2. 2. 10 高温合金和金属间化合物高温4. 2. 7 锰铁 ……………………………… 53",
           "4. 2. 7 锰铁 ……………………………… 53"],
          _split_glued_toc_line(_MID_E64))
    check("on: e70 swallowed seam emits merged join + tail entry",
          _split_glued_toc_line(_MID_E70) ==
          ["2. 4 钢铁及其合金牌号统一数字代号4. 2. 13 钒铁 ……………………………… 57",
           "4. 2. 13 钒铁 ……………………………… 57"],
          _split_glued_toc_line(_MID_E70))
    check("on: page-ending head side (e61) byte-for-byte R29",
          _split_glued_toc_line(_MID_E61) == _OFFSNAP29["e61"],
          _split_glued_toc_line(_MID_E61))
    check("on: page-bounded line (e154) byte-for-byte R29",
          _split_glued_toc_line(_MID_E154) == _OFFSNAP29["e154"],
          _split_glued_toc_line(_MID_E154))
    check("on: 74324 two-column shapes byte-for-byte R29",
          _split_glued_toc_line(_TWCOL_A) == _OFFSNAP29["twcol_a"]
          and _split_glued_toc_line(_TWCOL_B) == _OFFSNAP29["twcol_b"],
          (_split_glued_toc_line(_TWCOL_A), _split_glued_toc_line(_TWCOL_B)))

# ── 30. R40-B: fragment containment is not coverage ──────────────────
# (77552 e392: the TOC-page '续' node covers '11.4.5铝及铝合金连续挤压管'
# through the one-way other-in-wsn direction and deletes it from wanted
# before the site gate; a numbered entry's coverage by an unnumbered
# FRAGMENT title falls back to the LCS floor.)

from get_json_tree.toc_line_split import _chain, _matches_tree, _wsn

_W30 = _wsn("11. 4. 5 铝及铝合金连续挤压管")
_F30 = _wsn("续")
_FULL30 = _wsn("铝及铝合金连续挤压管")
_ON30 = {"tree": dict(_ON19["tree"], toc_materialize_coverage_numbered_strict=True)}
_OFF30 = {"tree": dict(_ON19["tree"], toc_materialize_coverage_numbered_strict=False)}

_DI30 = _wsn("第2章 金属材料的牌号和代号")
_XFRAG30 = _wsn("金属")

with use_pack(_OFF30):
    check("off: the fragment node covers the numbered entry (R39 fact)",
          _matches_tree(_W30, _F30, _chain(_W30), _chain(_F30)) is True)
    check("off: the 第-form fragment covers too (R39 fact)",
          _matches_tree(_DI30, _XFRAG30, _chain(_DI30), _chain(_XFRAG30)) is True)

with use_pack(_ON30):
    check("on: fragment containment no longer covers the numbered entry",
          _matches_tree(_W30, _F30, _chain(_W30), _chain(_F30)) is False)
    check("on: x-node title under the LCS floor is no longer silently covered",
          _matches_tree(_W30, _FULL30, _chain(_W30), _chain(_FULL30)) is False)
    _w30b, _f30b = _wsn("9 概述类与用途"), _wsn("概述类与用途")
    check("on: containment above the LCS floor still covers",
          _matches_tree(_w30b, _f30b, _chain(_w30b), _chain(_f30b)) is True)
    check("on: the 第-form fragment no longer covers either",
          _matches_tree(_DI30, _XFRAG30, _chain(_DI30), _chain(_XFRAG30)) is False)
    _un30 = _wsn("概述"), _wsn("9.1 概述")
    check("on: the other direction (wsn in other) is byte-for-byte R39",
          _matches_tree(_un30[0], _un30[1], _chain(_un30[0]), _chain(_un30[1])) is True)
    check("on: x-chain entry vs fragment is byte-for-byte R39",
          _matches_tree(_FULL30, _F30, _chain(_FULL30), _chain(_F30)) is True)

# ── 31. R41-A: raw fragment clusters join by number value ───────────
# (77552 p603/p808: the TOC prints '10.8.3 …' but the body page keeps
# the line in short same-page RAW blocks — the number fragment even
# follows its title fragment in block order (p603) or inverts it
# (p808), so the join runs in the chain's NUMBER order; every fragment
# must print exactly once and the integer fragments keep the raw shape
# ^\d+\.?$/, so the '1. 0' data fragments never count.)

from get_json_tree.toc_line_split import _frag_chapter_join, _frag_numhead_join

_ON31 = {"tree": dict(_ON19["tree"], toc_materialize_fragment_join=True)}
_OFF31 = {"tree": dict(_ON19["tree"], toc_materialize_fragment_join=False)}


def _l31(y, raw):
    return (y, raw, _wsn(raw))


_K31 = _wsn("10. 8. 3 铜中间合金锭")
_P31 = "10.8.3 铜中间合金锭"

with use_pack(_OFF31):
    # Pure-shape checks over the helpers: the flag gates the SEAT (the
    # byte-for-byte off path is the 8x5 production matrix in _r41), and
    # the helpers never consult the fragment_join flag themselves.
    _j = _frag_numhead_join(_P31, _K31,
                            [_l31(0.5, "8. 3 铜中间合金锭"), _l31(0.3, "10.")])
    check("number-head cluster joins in NUMBER order despite block order",
          _j == (0.3, "10. 8. 3 铜中间合金锭"), _j)
    check("data-shape fragments ('1. 0' class) never join",
          _frag_numhead_join(_P31, _K31,
                             [_l31(0.5, "8. 3 铜中间合金锭"),
                              _l31(0.3, "1. 0")]) is None)
    check("a doubled number fragment rejects the cluster",
          _frag_numhead_join(_P31, _K31,
                             [_l31(0.5, "8. 3 铜中间合金锭"), _l31(0.3, "10."),
                              _l31(0.7, "10.")]) is None)
    check("a doubled title fragment rejects the cluster",
          _frag_numhead_join(_P31, _K31,
                             [_l31(0.5, "8. 3 铜中间合金锭"),
                              _l31(0.6, "8.3 铜中间合金锭"), _l31(0.3, "10.")]) is None)
    check("chapter-form probes are not the number-head class",
          _frag_numhead_join("第10章 铜及铜合金", _wsn("第10章 铜及铜合金"),
                             [_l31(0.5, "8. 3 铜中间合金锭"), _l31(0.3, "10.")]) is None)

    _CQ = "第10章 铜及铜合金"
    _KCQ = _wsn(_CQ)
    _cl31 = [_l31(0.1, "第"), _l31(0.2, "10"), _l31(0.25, "章"),
             _l31(0.3, "铜及铜合金")]
    check("chapter-door cluster joins the four fragments",
          _frag_chapter_join(_CQ, _KCQ, _cl31)
          == (0.1, "第10章 铜及铜合金"), _frag_chapter_join(_CQ, _KCQ, _cl31))
    check("p816 shape: only the dotted '13.' never joins the bare-number slot",
          _frag_chapter_join("第13章 金属化合物", _wsn("第13章 金属化合物"),
                             [_l31(0.1, "第"), _l31(0.2, "13."), _l31(0.25, "章"),
                              _l31(0.3, "金属化合物")]) is None)
    check("a doubled title fragment rejects the chapter cluster",
          _frag_chapter_join(_CQ, _KCQ, _cl31 + [_l31(0.4, "铜及铜合金")]) is None)

# ── 32. R41-C: raw-line revisits over the frame pages' RAW blocks ───
# (77552 p77/p1171: the page keeps the whole heading line in a raw block
# that never entered the tree, so no site stream ever saw the key; p1168:
# the line glues the footnote marker '1)' that _inline_hit refuses.  The
# revisit takes a RAW non-table line that STARTS with the full key and
# either equals it or glues a marker with a non-number after it; the
# placed title cuts at the key end.  The 附录-form key stands in for the
# corpus shapes: the wanted gate only ever holds heading-shaped keys.)

_ON32 = {"tree": dict(_ON19["tree"], toc_materialize_rawline_revisit=True)}
_OFF32 = {"tree": dict(_ON19["tree"], toc_materialize_rawline_revisit=False)}

_L32 = "附录C 部分题目索引"


def _run32(pack, content, type_="text", page=77):
    t = tree(_bnode(page=2, y=0.05, type_="table"))
    with use_pack(pack):
        materialize_toc_lines_in_tree(
            t, toc(entry(_L32, page=4, content_page=77, level=1)),
            special_blocks=[_blk(content, page=page, y=0.3, type_=type_)])
    return t


# off: the revisit seat stays inert (flag-gated byte-for-byte)
_t32 = _run32(_OFF32, _L32)
check("off: whole-line raw revisit stays inert",
      not split_nodes(_t32), titles(_t32))
_t32 = _run32(_OFF32, _L32 + "1)注：示例")
check("off: footnote-glued raw line stays inert",
      not split_nodes(_t32), titles(_t32))

# on: the whole-line shape lands at its raw y, title = the key
_t32 = _run32(_ON32, _L32)
_hits32 = split_nodes(_t32)
check("on: whole-line raw revisit materializes at the raw line",
      len(_hits32) == 1 and _hits32[0]["title"] == _L32
      and _hits32[0]["location"][0]["page"] == 77, titles(_t32))

# on: the footnote marker shape lands with the title cut at the key end
_t32 = _run32(_ON32, _L32 + "1)注：示例")
_hits32 = split_nodes(_t32)
check("on: footnote-glued line lands with the title cut at the key end",
      len(_hits32) == 1 and _hits32[0]["title"] == _L32, titles(_t32))

# on: a number after the marker is the page-number class _inline_hit
# guards (the p785 tie rejection class), not a footnote — no revisit
_t32 = _run32(_ON32, _L32 + "1)358")
check("on: numeric rest after the marker is not revisited",
      not split_nodes(_t32), titles(_t32))

# on: table-family blocks stay with the special pass — with the special
# pass itself turned off, the revisit never touches a table block
_t32 = _run32({"tree": dict(_ON32["tree"], toc_materialize_special_sites=False)},
              _L32, type_="table")
check("on: table blocks never ride the revisit",
      not split_nodes(_t32), titles(_t32))

# ── 33. R42-A: occurrence-unique manifest identity ───────────────────
# (identity is the listing LINE, not the normalized text: a reprinted
# heading must land as wanted_dup with its owner line recorded, raw and
# normalized titles side by side; anchored/synthesized/skipped_shape
# follow the exact _target_entries filter order.)

from get_json_tree.toc_line_split import _build_manifest as _bm33

_ENTS33 = [
    {"title": "第1章 总则"},
    {"title": "第1章 总则"},
    {"title": "x"},
    {"title": "第2章 分则", "node_ids": ["N1"]},
    {"title": "附录A", "source": "added"},
]
_MAN33, _OWN33 = _bm33(_ENTS33)
check("R42-A: manifest classifies per the _target_entries filter order",
      [_r["state"] for _r in _MAN33]
      == ["wanted", "wanted_dup", "skipped_shape", "anchored", "synthesized"],
      [(_r["entry_id"], _r["state"]) for _r in _MAN33])
check("R42-A: the lost setdefault race keeps its owner line",
      _MAN33[1]["state"] == "wanted_dup" and _MAN33[1]["owner"] == 0
      and _OWN33 == {_wsn("第1章 总则"): 0}, _MAN33[1])
check("R42-A: raw and normalized titles live side by side",
      _MAN33[0]["raw_title"] == "第1章 总则"
      and _MAN33[0]["title_wsn"] == _wsn("第1章 总则")
      and _MAN33[0]["probe"] == "第1章总则", _MAN33[0])
check("R42-A: empty entries yield an empty manifest",
      _bm33([]) == ([], {}))

# ── 34. R42-A stage 2: the materialize families update the manifest ───
# (the identity bookkeeping lands with the two consumption families:
# a coverage delete writes covered on its record, a landed part writes
# materialized with its via and the placed node_ref — the half the R41
# ekey gate never had.  No behaviour rides on it yet.)

from get_json_tree.toc_line_split import (_materialize_fragment_sites as _frag34,
                                          _materialize_special_sites as _spec34,
                                          _target_entries as _tgt34)

_K34 = "7.2.1 熔断器的额定电流"
_E34 = entry(_K34, page=4, content_page=9, level=3)
_OWN34 = _wsn(_K34)

# special pass: an in-tree title covering the line writes covered
_w34 = _tgt34([_E34])
_m34, _o34 = _bm33([_E34])
_n34 = node(title=_K34, level=3, page=9)
_spec34(tree(_n34), _w34,
        [_blk("无关的表格内容", page=9)], {}, False, False, False,
        manifest=_m34, wowner=_o34)
check("R42-A: the special coverage delete writes covered on its record",
      not _w34 and _m34[_o34[_OWN34]]["state"] == "covered"
      and _m34[_o34[_OWN34]]["node_ref"] is _n34, _m34[_o34[_OWN34]])

# special pass: a landed part writes materialized, via=special, node_ref
_w34 = _tgt34([_E34])
_m34, _o34 = _bm33([_E34])
_t34 = tree(node(content="引言。", page=9))
_spec34(_t34, _w34, [_blk(_K34, page=9, y=0.3)], {}, False, False, False,
        manifest=_m34, wowner=_o34)
check("R42-A: the special landing writes materialized with node_ref",
      not _w34 and _m34[_o34[_OWN34]]["state"] == "materialized"
      and _m34[_o34[_OWN34]]["via"] == "special"
      and len(split_nodes(_t34)) == 1
      and _m34[_o34[_OWN34]]["node_ref"] is split_nodes(_t34)[0], _m34[_o34[_OWN34]])

# fragment pass: the re-coverage delete writes covered
_w34 = _tgt34([_E34])
_m34, _o34 = _bm33([_E34])
_n34b = node(title=_K34, level=3, page=9)
_frag34(tree(_n34b), _w34, [], None, False,
        False, True, manifest=_m34, wowner=_o34)
check("R42-A: the fragment re-coverage delete writes covered",
      not _w34 and _m34[_o34[_OWN34]]["state"] == "covered"
      and _m34[_o34[_OWN34]]["node_ref"] is _n34b, _m34[_o34[_OWN34]])

# fragment pass: a revisited raw line lands with via=frag and node_ref
_w34 = _tgt34([_E34])
_m34, _o34 = _bm33([_E34])
_t34 = tree(node(content="前言。", page=9))
_frag34(_t34, _w34, [_blk(_K34, page=9, y=0.3, type_="text")], None, False,
        False, True, manifest=_m34, wowner=_o34)
check("R42-A: the fragment landing writes materialized with node_ref",
      not _w34 and _m34[_o34[_OWN34]]["state"] == "materialized"
      and _m34[_o34[_OWN34]]["via"] == "frag"
      and len(split_nodes(_t34)) == 1
      and _m34[_o34[_OWN34]]["node_ref"] is split_nodes(_t34)[0], _m34[_o34[_OWN34]])

# the marking stays inert without the pair: direct callers with no
# manifest behave byte-for-byte as before
_w34 = _tgt34([_E34])
_t34 = tree(node(content="引言。", page=9))
_b34 = _dump(_t34)
_spec34(_t34, _w34, [_blk(_K34, page=9, y=0.3)], {}, False, False, False)
check("R42-A: no manifest argument leaves the pass unchanged",
      not _w34 and len(split_nodes(_t34)) == 1
      and _dump(_t34) != _b34, titles(_t34))

# ── 35. R42-B: entry identity on the materialize landings ───────────
# (identity = the listing row (entry_id), never a text lookup; the
# global cand<last order gate is GONE — the 77552 manifest is two
# listing zones (main rows 0-643, appended front-table/backfill rows
# 644+), so listing index is not document order across zones and a
# cand<last rejection false-fires on true mid-listing rows (iter4
# forensics, _r42/DESIGN.md).  The e490 cross-zone tie-swap shape is
# deferred to R42-C's position-aware site-pass identity.)


_C15_35 = "第 15 章 铜及铜合金"
_S144_35 = "14.4.4 变形铜合金"
# listing order: 第15章 first, 14.4.4 backfilled later (the e490 class)
_ENTS35 = [entry(_C15_35, page=4, content_page=9, level=1),
           entry(_S144_35, page=4, content_page=8, level=3)]
_OWN15_35 = _wsn(_C15_35)

# fragment pass: in-tree 14.4.4 (row 1) stands at p8 before the p9 site
# of the 第15章 part (row 0): NO order gate fires in either mode — the
# earlier-row in-tree title is a different position, not a tie, and the
# row-index comparison across listing zones is unsound (the e490 class
# is R42-C's, not a gate-off/on difference).
for _gate35 in (True, False):
    _w35 = _tgt34(_ENTS35)
    _m35, _o35 = _bm33(_ENTS35)
    _t35 = tree(node(title=_S144_35, level=3, page=8))
    _frag34(_t35, _w35, [_blk(_C15_35, page=9, y=0.3, type_="text")],
            None, False, False, True, manifest=_m35, wowner=_o35,
            gate=_gate35)
    check(f"gate={_gate35}: the in-tree earlier-row site lands "
          "(no global ord gate)",
          len(split_nodes(_t35)) == 1
          and _m35[_o35[_OWN15_35]]["state"] == "materialized",
          (_m35[_o35[_OWN15_35]], titles(_t35)))

# fragment pass: the special stream's future sites are NOT a last side
# (77552 forensics: front-table garbage self-validated continuity in the
# sched stream and false-rejected the true early rows at p156 — the
# sched side is removed; rows the special pass will print reach the
# gate only as in-tree identities, R42-C's site-pass instrumentation).
# The p9 candidate lands in BOTH modes; the p8 special-stream row stays
# wanted for its own pass.
for _gate35 in (True, False):
    _w35 = _tgt34(_ENTS35)
    _m35, _o35 = _bm33(_ENTS35)
    _t35 = tree(node(content="前言。", page=9))
    _blocks35 = [_blk(_C15_35, page=9, y=0.3, type_="text"),
                 _blk(_S144_35, page=8, y=0.2)]
    _frag34(_t35, _w35, _blocks35, None, False, False, True,
            manifest=_m35, wowner=_o35, gate=_gate35)
    check(f"gate={_gate35}: the special-stream p8 site never bars the "
          "earlier-row p9 candidate",
          len(split_nodes(_t35)) == 1
          and _m35[_o35[_OWN15_35]]["state"] == "materialized"
          and _m35[1]["state"] == "wanted",
          (_m35[_o35[_OWN15_35]], _m35[1], titles(_t35)))

# special pass: NO order gate of its own (77552 forensics: the last side
# would ride the pass's own mis-landed parts and reject the true rows
# after the mis-landing site — p61 poisoning the p71-1014 region).  The
# landing against an earlier-row tree title stands in BOTH modes; the
# gate only switches this pass's tie side to the manifest identity.
for _gate35, _want35 in ((True, 1), (False, 1)):
    _w35 = _tgt34(_ENTS35)
    _m35, _o35 = _bm33(_ENTS35)
    _t35 = tree(node(title=_S144_35, level=3, page=5))
    _spec34(_t35, _w35, [_blk(_C15_35, page=9, y=0.2)], {}, False, False,
            False, None, manifest=_m35, wowner=_o35, gate=_gate35)
    check(f"gate={_gate35}: the special landing against an earlier-row "
          + "tree title is never order-rejected",
          len(split_nodes(_t35)) == _want35
          and _m35[_o35[_OWN15_35]]["state"] == "materialized",
          (_m35[_o35[_OWN15_35]], titles(_t35)))

# ── 36. R42-C: the R23 site pass records identity on its landings ────
# (759@p1110 was materialized by the R23 pass and stayed invisible to
# _node_entry_ids, so the R42-B tie gate had no last side at e758's
# p1114 site (_r42/DESIGN.md R42-B 落地记).  The site pass now records
# every carrier — in-place split host and landed part — in node_refs
# with a via tag; node_ref stays the latest landing, _node_entry_ids
# maps them all with first-occurrence order.  Bookkeeping only: no tree
# field changes, the tie gate stays default false.)

import get_json_tree.toc_line_split as _tls36
from get_json_tree.toc_line_split import _node_entry_ids as _nei36

_SEEN36: list = []
_real_bm36 = _tls36._build_manifest


def _hook_bm36(entries):
    _pair36 = _real_bm36(entries)
    _SEEN36.append(_pair36)
    return _pair36


_tls36._build_manifest = _hook_bm36
try:
    # a line embedded in a paragraph: the landed part is the carrier
    _e36 = entry("1.2 适用范围", content_page=2)
    _t36 = tree(node(title="第1章 总则", level=1,
                     children=[node(content="1.2 适用范围\n其他内容。", page=2)]))
    _SEEN36.clear()
    materialize_toc_lines_in_tree(_t36, toc(_e36))
    _m36, _o36 = _SEEN36[0]
    _p36 = split_nodes(_t36)[0]
    _r36 = _m36[_o36[_wsn(_e36["title"])]]
    check("R42-C: a landed R23 part writes materialized with via=split",
          _r36["state"] == "materialized" and _r36["via"] == "split"
          and _r36["node_ref"] is _p36 and _p36 in _r36["node_refs"], _r36)

    # a standalone line converts its host node in place (part is node)
    _t36 = tree(node(title="第1章 总则", level=1,
                     children=[node(content="1.2 适用范围", page=2)]))
    _SEEN36.clear()
    materialize_toc_lines_in_tree(_t36, toc(_e36))
    _m36, _o36 = _SEEN36[0]
    _r36 = _m36[_o36[_wsn(_e36["title"])]]
    check("R42-C: a host node converted in place records the node itself",
          _r36["state"] == "materialized" and _r36["via"] == "split"
          and _r36["node_ref"] is split_nodes(_t36)[0]
          and split_nodes(_t36)[0]["title"] == "1.2 适用范围", _r36)

    # R24-C: a dirty TITLE cut in place keeps its wanted slot but gains
    # the carrier record (via=split_inplace)
    with use_pack({"tree": {"toc_inline_title_split": True}}):
        _d36 = node(title="1.2 适用范围本标准适用于X。", level=2, page=2)
        _t36 = tree(_d36)
        _SEEN36.clear()
        materialize_toc_lines_in_tree(_t36, toc(_e36))
        _m36, _o36 = _SEEN36[0]
        _r36 = _m36[_o36[_wsn(_e36["title"])]]
        check("R42-C: an in-place cut dirty title records its carrier",
              _d36["title"] == "1.2 适用范围"
              and _r36["via"] == "split_inplace"
              and _r36["node_ref"] is _d36
              and _r36["state"] == "wanted", _r36)

    # the tie-side reader maps every recorded carrier, first wins; a
    # body-only titled node stays without identity
    _m36b, _o36b = _real_bm36([entry("9.1 概述", page=4, content_page=77)])
    _n_host = node(title="9.1 概述", level=2, page=77)
    _n_late = node(title="9.1 概述", level=2, page=78)
    _m36b[0]["node_refs"] = [_n_host, _n_late]
    _m36b[0]["node_ref"] = _n_late
    _id36 = _nei36(tree(_n_host, _n_late), _m36b)
    check("R42-C: _node_entry_ids maps every carrier with first-wins",
          _id36.get(id(_n_host)) == 0 and _id36.get(id(_n_late)) == 0, _id36)
    check("R42-C: a body-only titled node holds no identity",
          _nei36(tree(node(title="1.2 适用范围", level=2, page=2)),
                 _real_bm36([])[0]) == {})
finally:
    _tls36._build_manifest = _real_bm36

print(f"\n{PASS} passed, {FAIL} failed")


def test_script_checks_passed():
    assert FAIL == 0, f"{FAIL} checks failed (see output)"
