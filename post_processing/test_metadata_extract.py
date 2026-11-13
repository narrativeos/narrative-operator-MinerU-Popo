"""Unit tests for post_processing.metadata_extract."""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

pass_count = 0
fail_count = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global pass_count, fail_count
    if condition:
        pass_count += 1
        print(f"  PASS  {name}")
    else:
        fail_count += 1
        detail_str = f" ({detail})" if detail else ""
        print(f"  FAIL  {name}{detail_str}")


# ── Load real copyright page data ───────────────────────────────
TEST_DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "output_cases")
REAL_DATA_PATH = os.path.expanduser(
    "~/.TraceView/978-7-111-74324-8_1-1_2/mineru/"
    "978-7-111-74324-8_1-1_2/hybrid_auto/"
    "978-7-111-74324-8_1-1_2_content_list.json"
)

real_blocks = None
if os.path.exists(REAL_DATA_PATH):
    import importlib
    import post_processing.metadata_extract as _me
    importlib.reload(_me)
    from post_processing.metadata_extract import extract_copyright_metadata

    with open(REAL_DATA_PATH) as f:
        cl_data = json.load(f)

    real_blocks = []
    for i, item in enumerate(cl_data):
        if not isinstance(item, dict):
            continue
        if item.get("page_idx") != 4:  # page 5 (copyright)
            continue
        p = item.get("page_idx", 0) + 1
        bb = item.get("bbox", [0, 0, 0, 0])
        real_blocks.append({
            "id": i,
            "type": str(item.get("type", "text")),
            "content": str(item.get("text", "")),
            "page": p,
            "bbox": [v / 1000 for v in bb],
        })


# ── ISBN extraction ─────────────────────────────────────────────
print("\nISBN extraction")
from post_processing.metadata_extract import _extract_isbn

check("Standard ISBN", _extract_isbn("ISBN 978-7-111-74324-8") == "978-7-111-74324-8")
check("With prefix", _extract_isbn("标准书号：ISBN 978-7-111-74324-8") == "978-7-111-74324-8")
check("No ISBN", _extract_isbn("普通文本 没有ISBN") is None)
check("Partial ISBN", _extract_isbn("ISBN 978-7-111") is None)


# ── CIP number extraction ───────────────────────────────────────
print("\nCIP number extraction")
from post_processing.metadata_extract import _extract_cip_number

check("Standard CIP", _extract_cip_number("中国国家版本馆 CIP 数据核字（2023）第 225853 号") == "2023-225853")
check("Parentheses CIP", _extract_cip_number("CIP数据核字(2024)第123456号") == "2024-123456")
check("No CIP", _extract_cip_number("普通文本") is None)


# ── Price extraction ────────────────────────────────────────────
print("\nPrice extraction")
from post_processing.metadata_extract import _extract_price

check("Chinese price", _extract_price("定价：435.00 元") == "435.00")
check("Colon price", _extract_price("定价: 128.00元") == "128.00")
check("No price", _extract_price("普通文本") is None)


# ── Edition extraction ──────────────────────────────────────────
print("\nEdition extraction")
from post_processing.metadata_extract import _extract_edition

ed = _extract_edition("2024年4月第1版第1次印刷")
check("Edition year", ed["year"] == 2024)
check("Edition month", ed["month"] == 4)
check("Edition number", ed["edition"] == 1)
check("Printing number", ed["printing"] == 1)
check("No edition", _extract_edition("普通文本") is None)


# ── Format extraction ───────────────────────────────────────────
print("\nFormat extraction")
from post_processing.metadata_extract import _extract_format

fmt = _extract_format("169mm×239mm · 70.5 印张 · 2 插页 · 1449 千字")
check("Format width", fmt["width_mm"] == 169)
check("Format height", fmt["height_mm"] == 239)
check("Format sheets", fmt["sheets"] == 70.5)
check("Format plates", fmt["plates"] == 2)
check("Format kilo_chars", fmt["kilo_chars"] == 1449.0)
check("No format", _extract_format("普通文本") is None)


# ── Publisher extraction ────────────────────────────────────────
print("\nPublisher extraction")
from post_processing.metadata_extract import _extract_publisher

pub = _extract_publisher("机械工业出版社（北京市百万庄大街22号 邮政编码100037）")
check("Publisher name", pub["name"] == "机械工业出版社")
check("Publisher address", "百万庄" in pub["address"])


# ── Editor extraction ───────────────────────────────────────────
print("\nEditor extraction")
from post_processing.metadata_extract import _extract_editors

editors = _extract_editors("策划编辑：雷云辉 责任编辑：雷云辉 王春雨")
check("Planning editor", editors.get("planning_editor") == "雷云辉")
check("Responsible editor", editors.get("responsible_editor") == "雷云辉 王春雨")

# Cross-block: proofreader + cover designer on same line
editors2 = _extract_editors("责任校对：樊钟英 王 延 李 杉 封面设计：鞠 杨")
check("Proofreader", editors2.get("proofreader") == "樊钟英 王 延 李 杉")
check("Cover designer", editors2.get("cover_designer") == "鞠 杨")

# Print supervisor on separate line
editors3 = _extract_editors("责任印制：邓 博")
check("Print supervisor", editors3.get("print_supervisor") == "邓 博")


# ── CIP data line parsing ───────────────────────────────────────
print("\nCIP data line parsing")
from post_processing.metadata_extract import _parse_cip_data_line

cip = _parse_cip_data_line(
    "现代液压气动手册 . 第 1 卷 / 许仰曾，（德）斯蒂芬·哈克（StefenHaack）主编"
    " . —北京：机械工业出版社，2023.11"
)
check("CIP title", cip.get("title") == "现代液压气动手册")
check("CIP volume", cip.get("volume") == "第1卷")
check("CIP authors count", len(cip.get("authors", [])) == 2)
check("CIP author 1", cip["authors"][0] == "许仰曾")
check("CIP author 2 (with nationality)", "哈克" in cip["authors"][1])
check("CIP publisher", cip.get("publisher") == "机械工业出版社")
check("CIP date", cip.get("publication_date") == "2023.11")
check("CIP city", cip.get("publisher_city") == "北京")


# ── Author splitting ────────────────────────────────────────────
print("\nAuthor splitting")
from post_processing.metadata_extract import _split_authors

check("Single author", _split_authors("许仰曾") == ["许仰曾"])
check("Two authors", len(_split_authors("许仰曾，王春雨")) == 2)
auth3 = _split_authors("A，B，C")
check("Three authors", len(auth3) == 3)
check("Author with parens", len(_split_authors("许仰曾，（德）斯蒂芬·哈克（StefenHaack）")) == 2)


# ── Full metadata extraction (real data) ────────────────────────
print("\nFull metadata extraction (real data)")
if real_blocks:
    meta = extract_copyright_metadata(real_blocks)
    check("Real data: has isbn", meta.get("isbn") == "978-7-111-74324-8")
    check("Real data: has cip", meta.get("cip_number") == "2023-225853")
    check("Real data: has title", meta.get("title") == "现代液压气动手册")
    check("Real data: has publisher", meta.get("publisher") == "机械工业出版社")
    check("Real data: has price", meta.get("price_cny") == "435.00")
    check("Real data: has edition", isinstance(meta.get("edition"), dict))
    check("Real data: has authors", isinstance(meta.get("authors"), list))
    check("Real data: >= 19 fields", len(meta) >= 19)
else:
    print("  SKIP  Real data not available")


# ── Summary ─────────────────────────────────────────────────────
print(f"\n{'='*50}")
print(f"  RESULTS: {pass_count} passed, {fail_count} failed, {pass_count+fail_count} total")
print(f"{'='*50}")



def test_script_checks_passed():
    """The checks above run at import; surface any failure to pytest."""
    assert fail_count == 0, f"{fail_count} check(s) failed - see the printed output above"


if __name__ == "__main__":
    if fail_count > 0:
        sys.exit(1)
