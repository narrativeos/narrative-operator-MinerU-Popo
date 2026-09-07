#!/usr/bin/env python3
"""Regression tests for the GBT+10228-2023 TOC/tree defects.

Two defects found while validating the GBT+10228-2023 result:

1. Document title leaked into the TOC.  The resolved document title was
   "GB/T 10228—2023" (the standard number, taken from the TOC-page running
   header) instead of the real title "干式电力变压器技术参数和要求" on the
   cover.  Because the title-resolution guard in ``promote_body_to_toc`` and
   the element filter in ``build_tree_from_raw`` compare against the resolved
   title, the running subtitle on the first body page was promoted as a
   ``toc_supplement`` entry wedged between chapters 4 and 5.

   Fix: ``extract_cover_title`` now drops cover boilerplate (issuing body,
   standard numbers, dates, ...), and ``resolve_document_title`` demotes a
   running header that is a standard number so the cover title wins.

2. Table nodes had empty titles.  MinerU content_list stores the table
   caption in the table item's ``table_caption`` field, not as a separate
   block; the reader dropped it, so the table node was left untitled.

   Fix: ``MineruReader._read_content_list`` emits the embedded captions as
   separate caption blocks carrying ``parent_source_block_id``;
   ``inference.main`` pre-links them to their parent deterministically;
   ``add_special_elements`` titles the table node from its linked caption.

Run:  python3 test_gbt10228_toc_regression.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from metadata_extract import (
    extract_cover_title,
    resolve_document_title,
    _is_cover_boilerplate,
)
from label_normalization import MineruReader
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


DOC_TITLE = "干式电力变压器技术参数和要求"
STD_NUMBER = "GB/T 10228—2023"

# ── 1. Cover boilerplate detection ──────────────────────────────
print("\n_is_cover_boilerplate")
check("issuing body is boilerplate", _is_cover_boilerplate("中华人民共和国国家标准") is True)
check("standard number is boilerplate", _is_cover_boilerplate("GB/T 10228—2023") is True)
check("ICS number is boilerplate", _is_cover_boilerplate("ICS 29.180") is True)
check("replaced standard is boilerplate", _is_cover_boilerplate("代替 GB/T 10228—2015") is True)
check("date line is boilerplate", _is_cover_boilerplate("2023-05-23 发布") is True)
check("implement date is boilerplate", _is_cover_boilerplate("2023-12-01 实施") is True)
check("real title is NOT boilerplate", _is_cover_boilerplate(DOC_TITLE) is False)
check("English title is NOT boilerplate",
      _is_cover_boilerplate("Technical parameters and requirements for dry-type power transformers") is False)
check("title with year only is NOT boilerplate", _is_cover_boilerplate("2023年变压器行业报告") is False)


# ── 2. extract_cover_title on a GB-standard cover ───────────────
print("\nextract_cover_title (GB-standard cover)")

def _cblock(content, y, level=-1, btype="text"):
    return {"type": btype, "content": content, "level": level,
            "bbox": [0.1, y, 0.9, y + 0.05]}

gb_cover = [
    _cblock("ICS 29.180\nCCS K 41", 0.05, btype="header"),
    _cblock("中华人民共和国国家标准", 0.10),
    _cblock(STD_NUMBER, 0.20),
    _cblock("代替 GB/T 10228—2015", 0.28),
    _cblock(DOC_TITLE, 0.40),
    _cblock("Technical parameters and requirements for dry-type power transformers", 0.50),
    _cblock("2023-05-23 发布", 0.80),
    _cblock("2023-12-01 实施", 0.85),
    _cblock("国家市场监督管理总局 发布", 0.92, btype="footer"),
]
cover_title = extract_cover_title(gb_cover)
check("cover title is the real title", cover_title == DOC_TITLE, repr(cover_title))

# A book cover (no boilerplate) must keep working: topmost CJK line wins.
book_cover = [
    _cblock("现代液压气动手册", 0.30),
    _cblock("第1卷", 0.40),
    _cblock("机械工业出版社", 0.85),
]
check("book cover title unchanged", extract_cover_title(book_cover) == "现代液压气动手册",
      repr(extract_cover_title(book_cover)))


# ── 3. resolve_document_title: standard-number header demoted ───
print("\nresolve_document_title (standard-number running header)")
resolved = resolve_document_title(
    cip_title=None, cover_title=DOC_TITLE, toc_header_title=STD_NUMBER)
check("title is the cover title, not the standard number",
      resolved["title"] == DOC_TITLE, repr(resolved))
check("source is cover", resolved["source"] == "cover", repr(resolved["source"]))
check("standard number kept as alias", STD_NUMBER in resolved["aliases"],
      repr(resolved["aliases"]))

# A real book running header (the book title) must still win over the cover.
resolved_book = resolve_document_title(
    cip_title=None, cover_title="现代液压气动手册", toc_header_title="现代液压气动手册 第1卷")
check("book toc-header title still wins", resolved_book["title"] == "现代液压气动手册 第1卷",
      repr(resolved_book))

# CIP still has top priority.
resolved_cip = resolve_document_title(
    cip_title="干式电力变压器", cover_title=DOC_TITLE, toc_header_title=STD_NUMBER)
check("CIP title still wins", resolved_cip["title"] == "干式电力变压器", repr(resolved_cip))


# ── 4. Reader emits embedded table captions as separate blocks ──
print("\nMineruReader._read_content_list (embedded table_caption)")

reader = MineruReader(model_root="/tmp/nonexistent", bbox_scale="source")
cl_items = [
    {"type": "text", "text": "4 性能参数", "page_idx": 3, "text_level": 2,
     "bbox": [60, 100, 940, 130], "block_id": "blk-title-4"},
    {"type": "table", "table_body": "<table><tr><td>30</td></tr></table>",
     "table_caption": ["表 1 6 kV、10 kV 级 30 kVA～2 500 kVA 无励磁调压配电变压器"],
     "table_footnote": [], "page_idx": 4,
     "bbox": [61, 129, 525, 746], "block_id": "blk-table-1"},
    {"type": "image", "img_path": "images/x.jpg",
     "image_caption": ["图 1 结构示意图"], "image_footnote": [],
     "page_idx": 4, "bbox": [100, 100, 400, 400], "block_id": "blk-image-1"},
]
result = reader._read_content_list("GBT+10228-2023", cl_items)
popo = [b.to_popo_block() for b in result.blocks]
types = [b["type"] for b in popo]
check("table block present", "table" in types, repr(types))
check("table_caption block emitted", "table_caption" in types, repr(types))
check("image_caption block emitted", "image_caption" in types, repr(types))

cap = next(b for b in popo if b["type"] == "table_caption")
check("caption content preserved",
      cap["content"] == "表 1 6 kV、10 kV 级 30 kVA～2 500 kVA 无励磁调压配电变压器",
      repr(cap["content"]))
check("caption carries parent_source_block_id",
      cap.get("parent_source_block_id") == "blk-table-1", repr(cap))
img_cap = next(b for b in popo if b["type"] == "image_caption")
check("image caption carries parent_source_block_id",
      img_cap.get("parent_source_block_id") == "blk-image-1", repr(img_cap))
tbl = next(b for b in popo if b["type"] == "table")
check("table block has no parent link", "parent_source_block_id" not in tbl, repr(tbl))


# ── 5. Tree: table node is titled from its linked caption ───────
print("\nbuild_tree_from_raw (table node titled from caption)")

def _block(bid, btype, content, page, level=-1, image=-1, page_type="body",
           source_block_id=None):
    b = {"type": btype, "content": content, "page": page, "level": level,
         "bbox": [0.1, 0.1, 0.9, 0.5], "id": bid, "contd": -1, "image": image,
         "page_type": page_type}
    if source_block_id:
        b["source_block_id"] = source_block_id
    return b

tree_blocks = [
    _block(1, "title", "4 性能参数", 4, level=1),
    _block(2, "text", "4.1 应符合表 1～表 3 的规定。", 4),
    _block(3, "table", "<table><tr><td>30</td></tr></table>", 5,
           source_block_id="blk-table-1"),
    _block(4, "table_caption", "表 1 6 kV、10 kV 级 30 kVA～2 500 kVA 无励磁调压配电变压器",
           5, image=3, source_block_id="blk-table-1"),
]
out = gjt.build_tree_from_raw({
    "blocks": tree_blocks,
    "toc": {"ranges": [], "entries": []},
})
tree = out["tree"]

table_nodes = []
def _walk(n):
    if n.get("type") == "table":
        table_nodes.append(n)
    for c in n.get("children", []):
        _walk(c)
_walk(tree)
check("table node exists", len(table_nodes) == 1, f"got {len(table_nodes)}")
if table_nodes:
    check("table node titled from caption",
          table_nodes[0].get("title") == "表 1 6 kV、10 kV 级 30 kVA～2 500 kVA 无励磁调压配电变压器",
          repr(table_nodes[0].get("title")))
    cap_children = [c for c in table_nodes[0].get("children", [])
                    if "caption" in c.get("type", "")]
    check("caption attached as child", len(cap_children) == 1,
          repr([c.get("type") for c in table_nodes[0].get("children", [])]))


# ── 6. End-to-end: doc title not in tree, not in TOC ────────────
print("\nbuild_tree_from_raw (document title excluded end-to-end)")

e2e_blocks = [
    # cover (page 1)
    _block(1, "text", "中华人民共和国国家标准", 1, page_type="cover"),
    _block(2, "text", STD_NUMBER, 1, page_type="cover"),
    _block(3, "text", DOC_TITLE, 1, page_type="cover"),
    # toc page (page 2)
    _block(4, "text", "目次", 2, page_type="toc"),
    _block(5, "text", "前言 …… III\n1 范围 …… 1\n7 标志、包装、运输和贮存 …… 8",
           2, page_type="toc"),
    # preface (page 3)
    _block(6, "title", "前言", 3, level=1),
    _block(7, "text", "本文件按照 GB/T 1.1—2020 的规定起草。", 3),
    # first body page (page 4): running subtitle + chapters
    _block(8, "title", DOC_TITLE, 4, level=1),
    _block(9, "title", "1 范围", 4, level=1),
    _block(10, "text", "本文件规定了干式电力变压器的性能参数。", 4),
    _block(11, "title", "2 规范性引用文件", 4, level=1),
    _block(12, "text", "下列文件中的内容通过文中的规范性引用而构成本文件必不可少的条款。", 4),
    _block(13, "title", "4 性能参数", 4, level=1),
    _block(14, "text", "4.1 应符合表 1 的规定。", 4),
    _block(15, "title", "5 技术要求", 10, level=1),
    _block(16, "text", "5.1 按本文件制造的变压器应符合规定。", 10),
    _block(17, "title", "7 标志、包装、运输和贮存", 11, level=1),
    _block(18, "text", "7.1 变压器应附有铭牌。", 11),
]

def _tentry(title, level, page):
    return {"title": title, "origin": title, "level": level, "page": page,
            "content_page": page, "block_id": 0, "numbering": None,
            "numbering_type": None, "language": "zh", "page_reliable": True,
            "level_source": "numbering", "confidence": 0.95, "reliable": True,
            "source": "original"}

e2e_out = gjt.build_tree_from_raw({
    "blocks": e2e_blocks,
    "toc": {
        "ranges": [{"start": 2, "end": 2, "type": "brief_toc"}],
        "entries": [
            _tentry("前言", 1, 3),
            _tentry("1 范围", 1, 4),
            _tentry("2 规范性引用文件", 1, 4),
            _tentry("4 性能参数", 1, 4),
            _tentry("5 技术要求", 1, 10),
            _tentry("7 标志、包装、运输和贮存", 1, 11),
        ],
        "primary_language": "zh",
        "page_types": {"1": "cover", "2": "toc", "3": "preface"},
    },
    "metadata": {"title": DOC_TITLE},
})
e2e_tree = e2e_out["tree"]
e2e_toc = e2e_out.get("toc", {})

all_titles = []
def _walk_titles(n):
    for c in n.get("children", []):
        all_titles.append(c.get("title", ""))
        _walk_titles(c)
_walk_titles(e2e_tree)
check("running subtitle NOT a tree node", DOC_TITLE not in all_titles, repr(all_titles))
toc_titles = [e.get("title", "") for e in e2e_toc.get("entries", [])]
check("doc title NOT a TOC entry", DOC_TITLE not in toc_titles, repr(toc_titles))
check("no toc_supplement for the doc title",
      not any(e.get("source") == "toc_supplement" and e.get("title") == DOC_TITLE
              for e in e2e_toc.get("entries", [])), repr(e2e_toc.get("entries", [])))
check("real chapters still TOC entries",
      all(t in toc_titles for t in ("1 范围", "5 技术要求", "7 标志、包装、运输和贮存")),
      repr(toc_titles))
check("root title is the document title", e2e_tree.get("title") == DOC_TITLE,
      repr(e2e_tree.get("title")))


# ── Summary ─────────────────────────────────────────────────────
print(f"\n{'='*50}")
print(f"  {passed} passed, {failed} failed, {passed+failed} total")
if failed > 0:
    print(f"  FAILURES: {failed}")
    sys.exit(1)
