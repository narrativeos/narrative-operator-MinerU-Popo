#!/usr/bin/env python3
"""Unit tests for post_processing.label_normalization.normalize_text."""

import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from label_normalization import (
    normalize_text,
    extract_block_content,
    extract_middle_text,
    NormalizedBlock,
    split_table_html_at_section_titles,
    split_polluted_table_blocks,
)

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  PASS  {name}")
    else: FAIL += 1; print(f"  FAIL  {name}  {detail}")

# ── OCR garbled-character fixes (Yi Syllables -> Chinese punctuation) ──
print("\nnormalize_text - garbled Yi-syllable punctuation")

check("comma ꎬ -> ，", normalize_text("畴与基本问题ꎬ 是一个学科") == "畴与基本问题， 是一个学科")
check("period ꎮ -> 。", normalize_text("改革开放后 出版ꎮ 作为一门") == "改革开放后 出版。 作为一门")
check("semicolon ꎻ -> ；", normalize_text("更重要ꎻ二是基于") == "更重要；二是基于")
check("all three in one string", normalize_text("甲ꎬ乙ꎮ丙ꎻ丁") == "甲，乙。丙；丁")

# ── Normal text must be untouched ──────────────────────────────
print("\nnormalize_text - normal text unchanged")

check("real punctuation kept", normalize_text("正常中文，。；不变") == "正常中文，。；不变")
check("no garbled chars", normalize_text("无乱码文本") == "无乱码文本")
check("None -> empty", normalize_text(None) == "")
check("whitespace collapsed", normalize_text("a\u3000b\nc") == "a b c")

# ── Table HTML extraction (middle.json nested table_body spans) ─
print("\nextract_middle_text - nested table_body html spans")

TABLE_HTML = '<table><tr><td colspan="2">设备名称</td><td colspan="6">2#主变</td></tr><tr><td colspan="8">1.设备参数</td></tr></table>'

middle_table_block = {
    "type": "table",
    "bbox": [38, 69, 556, 781],
    "blocks": [
        {
            "type": "table_body",
            "bbox": [38, 69, 556, 781],
            "lines": [
                {"bbox": [38, 69, 556, 781], "spans": [{"bbox": [38, 69, 556, 781], "type": "table", "html": TABLE_HTML}]}
            ],
        }
    ],
}

check("nested table html returned", extract_middle_text(middle_table_block) == TABLE_HTML)
check("html returned raw (no whitespace collapse)",
      extract_middle_text(middle_table_block) == TABLE_HTML and "\n" not in extract_middle_text(middle_table_block))

middle_text_block = {
    "type": "text",
    "lines": [
        {"spans": [{"content": "第一行 "}, {"content": "文本"}]},
        {"spans": [{"content": "第二行"}]},
    ],
}
check("plain text block unchanged", extract_middle_text(middle_text_block) == "第一行 文本 第二行")
check("empty block -> empty string", extract_middle_text({"type": "text"}) == "")

# ── Table HTML extraction (content_list.json table_body key) ───
print("\nextract_block_content - content_list table_body")

content_list_table_item = {
    "type": "table",
    "bbox": [38, 69, 556, 781],
    "table_body": TABLE_HTML,
    "table_caption": "",
    "table_footnote": "",
}
check("table_body key returned raw", extract_block_content(content_list_table_item) == TABLE_HTML)

check("top-level content still preferred",
      extract_block_content({"type": "text", "content": "  甲\u3000乙 ", "table_body": TABLE_HTML}) == "甲 乙")
check("top-level html key still normalized",
      extract_block_content({"type": "table", "html": "<td>a</td>\n<td>b</td>"}) == "<td>a</td> <td>b</td>")
check("fallback to middle text", extract_block_content(middle_text_block) == "第一行 文本 第二行")
check("nested table via extract_block_content", extract_block_content(middle_table_block) == TABLE_HTML)

# ── Table block splitting (polluted multi-table blocks) ─────────
print("\nsplit_table_html_at_section_titles - polluted p6-style block")

# Luokou p6: section 10 table (14-col grid) + section 11 table (10-col grid)
# merged into one block by MinerU, boundary = numbered full-width title row.
POLLUTED_TABLE = """
<table>
<tr><td colspan="14">10.套管的介质损耗角正切值tanδ和电容量</td></tr>
<tr><th colspan="3">相别/项目</th><th colspan="11">数据</th></tr>
<tr><td colspan="3">A相</td><td colspan="11">0.5</td></tr>
<tr><td colspan="14">11.套管的过渡同期特性</td></tr>
<tr><th>分接位置</th><th>项目</th><th>A相</th><th>B相</th><th>C相</th><th>分接位置</th><th>项目</th><th>A相</th><th>B相</th><th>C相</th></tr>
<tr><td>07-08</td><td>过渡时间/ms</td><td>76.1</td><td>75.2</td><td>76.3</td><td>08-09</td><td>过渡时间/ms</td><td>76.2</td><td>75.1</td><td>76.4</td></tr>
</table>
"""
segments = split_table_html_at_section_titles(POLLUTED_TABLE)
check("polluted table split into 2 segments", segments is not None and len(segments) == 2,
      f"got {segments}")
if segments and len(segments) == 2:
    check("segment row ranges (0-2, 3-5)",
          segments[0][1] == 0 and segments[0][2] == 2 and segments[1][1] == 3 and segments[1][2] == 5)
    check("segment 1 keeps section 10 only",
          "10.套管" in segments[0][0] and "11.套管" not in segments[0][0])
    check("segment 2 keeps section 11 only",
          "11.套管" in segments[1][0] and "10.套管" not in segments[1][0] and "07-08" in segments[1][0])

# Clean single table: first row is its own title — never a split point
CLEAN_TABLE = """
<table>
<tr><td colspan="10">10.套管的介质损耗角正切值tanδ和电容量</td></tr>
<tr><th>分接位置</th><th>项目</th><th>A相</th><th>B相</th><th>C相</th><th>分接位置</th><th>项目</th><th>A相</th><th>B相</th><th>C相</th></tr>
<tr><td>07-08</td><td>过渡时间/ms</td><td>76.1</td><td>75.2</td><td>76.3</td><td>08-09</td><td>过渡时间/ms</td><td>76.2</td><td>75.1</td><td>76.4</td></tr>
</table>
"""
check("clean table not split", split_table_html_at_section_titles(CLEAN_TABLE) is None)

# Numbered row that is NOT full-width (data row, e.g. "1被测绕组...") — no split
PARTIAL_WIDTH_TABLE = """
<table>
<tr><th colspan="4">项目</th><th colspan="5">结果</th></tr>
<tr><td colspan="4">绝缘电阻</td><td colspan="5">5000</td></tr>
<tr><td colspan="4">1被测绕组的tanδ值</td><td colspan="5">合格</td></tr>
</table>
"""
check("partial-width numbered row not a boundary",
      split_table_html_at_section_titles(PARTIAL_WIDTH_TABLE) is None)

print("\nsplit_polluted_table_blocks - block level")

def make_table_block(content, block_index="doc:0", page=6, bbox=[50, 100, 550, 400],
                     block_id=None):
    return NormalizedBlock(block_index=block_index, page=page, bbox=bbox,
                           type="table", content=content, order=0, popo_type="table",
                           block_id=block_id)

split = split_polluted_table_blocks([make_table_block(POLLUTED_TABLE)])
check("polluted block -> 2 blocks", len(split) == 2, f"got {len(split)}")
if len(split) == 2:
    check("segment 1 bbox slice", split[0].bbox == [50, 100, 550, 250], f"got {split[0].bbox}")
    check("segment 2 bbox slice", split[1].bbox == [50, 250, 550, 400], f"got {split[1].bbox}")
    check("block_ids trace original (internal id fallback)", split[0].block_ids == ["doc:0"])

# Segments must trace to the original block's native MinerU UUID when present.
UUID_BLK = "a1b2c3d4-0000-5000-8000-000000000001"
uuid_split = split_polluted_table_blocks(
    [make_table_block(POLLUTED_TABLE, block_index="doc:9", block_id=UUID_BLK)])
check("block_ids trace native UUID", 
      len(uuid_split) == 2 and uuid_split[0].block_ids == [UUID_BLK],
      f"got {uuid_split[0].block_ids if len(uuid_split) == 2 else 'n/a'}")

clean_split = split_polluted_table_blocks([make_table_block(CLEAN_TABLE)])
check("clean block unchanged", len(clean_split) == 1 and clean_split[0].content == CLEAN_TABLE)

text_block = NormalizedBlock(block_index="doc:1", page=6, bbox=[50, 10, 550, 50],
                             type="text", content="正文", order=1, popo_type="text")
check("non-table block passes through", split_polluted_table_blocks([text_block]) == [text_block])

# ── MinerU 4.x index blocks keep one TOC entry per line ────────
print("\nMineruReader index blocks - TOC line structure preserved")

from label_normalization import MineruReader, normalize_multiline_text

def _idx_line(t):
    return {"type": "text", "content": [{"type": "text", "content": t}]}

INDEX_BLOCK = {
    "type": "index",
    "bbox": [0, 0, 100, 100],
    "content": [
        _idx_line("第一章 出版与出版学知识体系...........12"),
        _idx_line("  第一节 出版的内涵、属性与功能.......12"),
        _idx_line("一、出版的内涵.......................13"),
    ],
}
LIST_BLOCK = {
    "type": "list",
    "bbox": [0, 0, 100, 50],
    "content": [_idx_line("第一项"), _idx_line("第二项")],
}
reader = MineruReader(".")
idx_text = reader._new_block_text(INDEX_BLOCK)
check("index children joined with newlines", idx_text.count("\n") == 2,
      f"got {idx_text!r}")
check("index children order kept",
      idx_text.splitlines()[1].lstrip().startswith("第一节"), f"got {idx_text!r}")
list_text = reader._new_block_text(LIST_BLOCK)
check("list children stay space-joined", list_text == "第一项 第二项",
      f"got {list_text!r}")

blk = reader.make_block("doc", 0, 3, [0, 0, 1, 1], "text", idx_text, multiline=True)
check("multiline make_block keeps line breaks", blk.content.count("\n") == 2,
      f"got {blk.content!r}")
blk_plain = reader.make_block("doc", 1, 3, [0, 0, 1, 1], "text", idx_text)
check("default make_block still collapses newlines", "\n" not in blk_plain.content)
check("normalize_multiline_text normalizes per line",
      normalize_multiline_text("甲\u3000\n\n乙  丙") == "甲\n乙 丙".replace("  ", " "))

# Emitted index blocks must survive the reader with line structure intact.
_index_blocks = []
reader._read_new_block("doc", 0, 3, INDEX_BLOCK, _index_blocks)
check("emitted index block keeps TOC lines",
      len(_index_blocks) == 1 and _index_blocks[0].content.count("\n") == 2,
      f"got {[(b.content, b.content.count(chr(10))) for b in _index_blocks]}")
_text_blocks = []
reader._read_new_block("doc", 1, 3, {"type": "text", "bbox": [0, 0, 1, 1],
                                     "content": [{"type": "text", "content": "普通 段落"}]},
                       _text_blocks)
check("emitted plain text block stays single-line",
      len(_text_blocks) == 1 and "\n" not in _text_blocks[0].content)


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
    else:
        print("  All tests passed! ✓")
