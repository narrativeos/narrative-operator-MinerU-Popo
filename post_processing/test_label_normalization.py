#!/usr/bin/env python3
"""Unit tests for post_processing.label_normalization.normalize_text."""

import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from label_normalization import normalize_text, extract_block_content, extract_middle_text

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

# ── Summary ────────────────────────────────────────────────────
print(f"\n{'='*50}")
print(f"  {PASS} passed, {FAIL} failed, {PASS+FAIL} total")
if FAIL > 0:
    print(f"  FAILURES: {FAIL}")
    sys.exit(1)
else:
    print("  All tests passed! ✓")
