#!/usr/bin/env python3
"""Unit tests for reference entry extraction functions in page_type_detect.py.

Usage:
    .venv/bin/python3 post_processing/test_reference_extract.py
"""

import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from page_type_detect import (
    _parse_reference_entry,
    _is_ref_entry_start,
    _line_ends_ref,
    extract_reference_entries_from_blocks,
    PAGE_TYPE_REFERENCE,
    PAGE_TYPE_BODY,
)

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  PASS  {name}")
    else: FAIL += 1; print(f"  FAIL  {name}  {detail}")


# ═══════════════════════════════════════════════════════════════
#  1. _is_ref_entry_start
# ═══════════════════════════════════════════════════════════════
print("\n1. _is_ref_entry_start")
check("[1] prefix", _is_ref_entry_start("[1] 作者．标题[J]．期刊，2020．"))
check("[12] prefix", _is_ref_entry_start("[12] Author. Title[J]. Journal, 2020."))
check("[100] prefix", _is_ref_entry_start("[100] multi-digit"))
check("Loose format '1.'", _is_ref_entry_start("1. Author. Title[J]."))
check("Mid-text bracket", not _is_ref_entry_start("See [1] for details"))
check("Empty string", not _is_ref_entry_start(""))


# ═══════════════════════════════════════════════════════════════
#  2. _line_ends_ref
# ═══════════════════════════════════════════════════════════════
print("\n2. _line_ends_ref")
check("Ends with period", _line_ends_ref("Some text."))
check("Ends with Chinese dot", _line_ends_ref("一些文字．"))
check("Ends with year+period", _line_ends_ref("Journal, 2020．"))
check("Ends with parenthesis", _line_ends_ref("(in Chinese)）"))
check("Mid-sentence", not _line_ends_ref("Some text without end"))
check("Ends with comma", not _line_ends_ref("Some text, more to come"))
check("Empty string", _line_ends_ref(""))


# ═══════════════════════════════════════════════════════════════
#  3. _parse_reference_entry — Chinese formats (GB/T 7714)
# ═══════════════════════════════════════════════════════════════
print("\n3. _parse_reference_entry — Chinese (GB/T 7714)")

# 3a. Journal article [J]
ref_j = "[1] 许仰曾，王兆强．现代液压系统建模与仿真[J]．机械工程学报，2020，56(2)：100-110．"
entry = _parse_reference_entry(ref_j)
check("J-id", entry["id"] == 1, f"got {entry['id']}")
check("J-authors", "许仰曾" in (entry["authors"] or ""))
check("J-title", entry["title"] == "现代液压系统建模与仿真", f"got {entry['title']}")
check("J-type", entry["ref_type"] == "J", f"got {entry['ref_type']}")
check("J-year", entry["year"] == "2020", f"got {entry['year']}")
check("J-volume", entry["volume"] == "56", f"got {entry['volume']}")
check("J-issue", entry["issue"] == "2", f"got {entry['issue']}")
check("J-pages", entry["pages"] == "100-110", f"got {entry['pages']}")
check("J-raw", entry["raw_text"] == ref_j)

# 3b. Monograph/book [M]
ref_m = "[2] 许仰曾．现代液压气动手册[M]．北京：机械工业出版社，2023．"
entry = _parse_reference_entry(ref_m)
check("M-id", entry["id"] == 2)
check("M-type", entry["ref_type"] == "M", f"got {entry['ref_type']}")
check("M-publisher", entry["journal_or_publisher"] == "机械工业出版社",
      f"got {entry['journal_or_publisher']}")
check("M-year", entry["year"] == "2023", f"got {entry['year']}")

# 3c. Conference paper [C]
ref_c = "[3] 张三，李四．液压系统故障诊断方法研究[C]//全国流体传动与控制学术会议论文集．上海：上海交通大学出版社，2019：45-52．"
entry = _parse_reference_entry(ref_c)
check("C-type", entry["ref_type"] == "C", f"got {entry['ref_type']}")
check("C-year", entry["year"] == "2019", f"got {entry['year']}")
check("C-pages", entry["pages"] == "45-52", f"got {entry['pages']}")

# 3d. Dissertation [D]
ref_d = "[4] 王五．电液伺服系统自适应控制研究[D]．北京：清华大学，2018．"
entry = _parse_reference_entry(ref_d)
check("D-type", entry["ref_type"] == "D", f"got {entry['ref_type']}")
check("D-year", entry["year"] == "2018", f"got {entry['year']}")

# 3e. Electronic resource [EB/OL]
ref_e = "[5] 国家标准委员会．液压传动术语[EB/OL]．https://example.com/standard，2021-06-01．"
entry = _parse_reference_entry(ref_e)
check("E-type", entry["ref_type"] == "EB/OL", f"got {entry['ref_type']}")
check("E-url", "https://example.com/standard" in (entry["url"] or ""),
      f"got {entry['url']}")

# 3f. Newspaper [N]
ref_n = "[6] 赵六．液压行业发展趋势[N]．中国工业报，2022-03-15(4)．"
entry = _parse_reference_entry(ref_n)
check("N-type", entry["ref_type"] == "N", f"got {entry['ref_type']}")
check("N-year", entry["year"] == "2022", f"got {entry['year']}")

# 3g. Standard [S]
ref_s = "[7] 全国液压气动标准化技术委员会．液压传动-术语和定义[S]．GB/T 17446-2012．北京：中国标准出版社，2012．"
entry = _parse_reference_entry(ref_s)
check("S-type", entry["ref_type"] == "S", f"got {entry['ref_type']}")
check("S-year", entry["year"] == "2012", f"got {entry['year']}")

# 3h. No type tag (edge case)
ref_no_type = "[8] 作者名．没有类型标识的文献．出版社，2020．"
entry = _parse_reference_entry(ref_no_type)
check("NoType-id", entry["id"] == 8)
check("NoType-type", entry["ref_type"] is None, f"got {entry['ref_type']}")
check("NoType-year", entry["year"] == "2020", f"got {entry['year']}")


# ═══════════════════════════════════════════════════════════════
#  4. _parse_reference_entry — English formats
# ═══════════════════════════════════════════════════════════════
print("\n4. _parse_reference_entry — English")

ref_en1 = "[1] Smith J, Jones A. Hydraulic system modeling and simulation[J]. Journal of Mechanical Engineering, 2020, 56(2): 100-110."
entry = _parse_reference_entry(ref_en1)
check("EN-id", entry["id"] == 1)
check("EN-authors", "Smith" in (entry["authors"] or ""))
check("EN-title", "Hydraulic system modeling and simulation" in (entry["title"] or ""))
check("EN-type", entry["ref_type"] == "J", f"got {entry['ref_type']}")
check("EN-year", entry["year"] == "2020")
check("EN-volume", entry["volume"] == "56")
check("EN-issue", entry["issue"] == "2")
check("EN-pages", entry["pages"] == "100-110")

# English with DOI
ref_en2 = "[2] Brown R. Modern control theory[M]. New York: Springer, 2019. DOI: 10.1007/978-3-030-12345-6"
entry = _parse_reference_entry(ref_en2)
check("EN2-type", entry["ref_type"] == "M", f"got {entry['ref_type']}")
check("EN2-doi", entry["doi"] == "10.1007/978-3-030-12345-6", f"got {entry['doi']}")
check("EN2-publisher", "Springer" in (entry["journal_or_publisher"] or ""),
      f"got {entry['journal_or_publisher']}")

# English en-dash pages
ref_en3 = "[3] Wilson D. A review of electro-hydraulic actuators[J]. IEEE Access, 2021, 9: 12345–12367."
entry = _parse_reference_entry(ref_en3)
check("EN3-pages", entry["pages"] == "12345–12367", f"got {entry['pages']}")


# ═══════════════════════════════════════════════════════════════
#  5. extract_reference_entries_from_blocks — integration
# ═══════════════════════════════════════════════════════════════
print("\n5. extract_reference_entries_from_blocks")

# Simulate blocks from reference pages + non-reference pages
blocks = [
    # Page 1: reference page
    {"id": 1, "type": "text", "content": "[1] 作者A．标题A[J]．期刊A，2020，10(1)：1-10．",
     "page": 100, "bbox": [0.1, 0.1, 0.9, 0.15], "page_type": PAGE_TYPE_REFERENCE},
    {"id": 2, "type": "text", "content": "[2] 作者B．标题B[M]．出版社B，2019．",
     "page": 100, "bbox": [0.1, 0.2, 0.9, 0.25], "page_type": PAGE_TYPE_REFERENCE},
    # Page 2: also reference, with multi-line entry (simulated as separate block)
    {"id": 3, "type": "text",
     "content": "[3] 作者C，作者D．非常长的标题在一行显示不完需要跨",
     "page": 101, "bbox": [0.1, 0.1, 0.9, 0.15], "page_type": PAGE_TYPE_REFERENCE},
    {"id": 4, "type": "text",
     "content": "行延续[J]．期刊C，2021，20(3)：30-40．",
     "page": 101, "bbox": [0.1, 0.15, 0.9, 0.20], "page_type": PAGE_TYPE_REFERENCE},
    # Page 3: NOT a reference page
    {"id": 5, "type": "text", "content": "Normal body text",
     "page": 102, "bbox": [0.1, 0.1, 0.9, 0.15], "page_type": PAGE_TYPE_BODY},
    # Page 4: section header "参考文献" — should be filtered out
    {"id": 6, "type": "title", "content": "参考文献",
     "page": 103, "bbox": [0.1, 0.1, 0.9, 0.15], "page_type": PAGE_TYPE_REFERENCE},
    {"id": 7, "type": "text", "content": "[4] 作者E．标题E[J]．期刊E，2022．",
     "page": 103, "bbox": [0.1, 0.2, 0.9, 0.25], "page_type": PAGE_TYPE_REFERENCE},
]

entries = extract_reference_entries_from_blocks(blocks)
check("Total entries", len(entries) == 4, f"got {len(entries)}")
check("Entry 1 id", entries[0]["id"] == 1, f"got {entries[0]['id']}")
check("Entry 2 id", entries[1]["id"] == 2, f"got {entries[1]['id']}")
check("Entry 3 id (absorbed)", entries[2]["id"] == 3, f"got {entries[2]['id']}")
check("Entry 3 raw contains full text", "期刊C" in entries[2]["raw_text"])
check("Entry 4 id", entries[3]["id"] == 4, f"got {entries[3]['id']}")
check("No '参考文献' header", all("参考文献" not in (e.get("raw_text", "") or "").strip() for e in entries))
check("Entry pages", all("page" in e for e in entries))
check("Entry block_ids", all("block_index" in e for e in entries))

# Edge: empty blocks
check("Empty input", extract_reference_entries_from_blocks([]) == [])
check("No ref pages", extract_reference_entries_from_blocks([
    {"id": 1, "type": "text", "content": "hello", "page": 1, "bbox": [0,0,1,1], "page_type": PAGE_TYPE_BODY}
]) == [])


# ═══════════════════════════════════════════════════════════════
#  Summary
# ═══════════════════════════════════════════════════════════════
print(f"\n{'='*50}")
print(f"  {PASS} passed, {FAIL} failed, {PASS+FAIL} total")


def test_script_checks_passed():
    """The checks above run at import; surface any failure to pytest."""
    assert FAIL == 0, f"{FAIL} check(s) failed - see the printed output above"


if __name__ == "__main__":
    if FAIL > 0:
        print(f"  FAILURES: {FAIL}")
        sys.exit(1)
