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
"""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from get_json_tree import build_tree_from_raw, materialize_toc_lines_in_tree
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
print("\nR23 switch off keeps the tree byte-for-byte")
_tree = tree(node(title="第1章 总则", level=1,
                  children=[node(content="1.2 适用范围", page=2)]))
_before = repr(_tree)
with use_pack({"tree": {"toc_line_text_split": False}}):
    _ret = materialize_toc_lines_in_tree(_tree, toc(entry("1.2 适用范围", content_page=2)))
check("off: same object returned", _ret is _tree)
check("off: tree untouched", repr(_tree) == _before)

print("\nR23 promoted: the default pack materializes")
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
with use_pack({"tree": {"toc_line_text_split": True}}):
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
with use_pack({"tree": {"toc_line_text_split": True}}):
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

print(f"\n{PASS} passed, {FAIL} failed")


def test_script_checks_passed():
    assert FAIL == 0, f"{FAIL} checks failed (see output)"
