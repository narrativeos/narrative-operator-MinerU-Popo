#!/usr/bin/env python3
"""Unit tests for extract_ordered_lists.py."""

import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from extract_ordered_lists import (
    extract_ordered_lists,
    extract_ordered_lists_from_content,
)

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  PASS  {name}")
    else: FAIL += 1; print(f"  FAIL  {name}  {detail}")

S = "<|txt_split|>"  # segment separator


# --- 1. Basic list extraction --------------------------------
print("\n1. Basic list extraction")
content = S.join(["1 测量绝缘电阻", ">2 测量直流电阻", ">3 交流耐压试验"])
lists = extract_ordered_lists_from_content(content)
check("Finds exactly 1 list", len(lists) == 1, f"got {len(lists)}")
n = len(lists[0]["items"])
check("List has 3 items", n == 3, f"got {n}")
check("Item 1 num=1", lists[0]["items"][0]["num"] == 1)
check("Item 1 text", lists[0]["items"][0]["text"] == "测量绝缘电阻")
check("Item 2 text (no > prefix)", lists[0]["items"][1]["text"] == "测量直流电阻")
check("starts_at_one is True", lists[0]["starts_at_one"] is True)
check("segment_range [0,2]", lists[0]["segment_range"] == [0, 2])


# --- 2. Clause numbers (N 0 M) excluded ---------------------
print("\n2. Clause numbers (N 0 M) excluded")
content = S.join(["4 0 24 转子通风试验", "4 0 25 水流量试验", "4 0 26 轴承试验"])
lists = extract_ordered_lists_from_content(content)
check("No list from pure clause numbers", len(lists) == 0, f"got {len(lists)}")


# --- 3. Non-consecutive numbers rejected --------------------
print("\n3. Non-consecutive numbers rejected")
content = S.join(["1 第一项", "3 第三项", "4 第四项"])
lists = extract_ordered_lists_from_content(content)
check("No list for 1,3,4 (gap)", len(lists) == 0, f"got {len(lists)}")


# --- 4. Single item not a list -------------------------------
print("\n4. Single item not a list")
check("Single item -> no list", extract_ordered_lists_from_content("1 单项") == [])
check("Two non-consec 1,3 -> no list",
      extract_ordered_lists_from_content(S.join(["1 甲", "3 乙"])) == [])


# --- 5. Mixed content: intro clause + list -------------------
print("\n5. Mixed content (intro clause + list)")
content = S.join([
    "14 0 1 隔离开关交接试验应包括下列内容",
    "1 测量绝缘电阻",
    "2 测量熔丝管直流电阻",
    "3 测量导电回路电阻",
    "4 交流耐压试验",
])
lists = extract_ordered_lists_from_content(content)
check("Finds 1 list", len(lists) == 1, f"got {len(lists)}")
check("List skips intro (starts seg 1)", lists[0]["segment_range"][0] == 1)
n = len(lists[0]["items"])
check("List has 4 items", n == 4, f"got {n}")
check("First item text", lists[0]["items"][0]["text"] == "测量绝缘电阻")


# --- 6. List followed by clause numbers ----------------------
print("\n6. List followed by clause numbers")
content = S.join([
    "1 现场组装引线",
    "2 定子绕组施加直流电压",
    "3 所测表面直流电位",
    "4 厂家已对某些部位",
    "4 0 24 转子通风试验",
    "4 0 25 水流量试验",
])
lists = extract_ordered_lists_from_content(content)
check("Finds 1 list", len(lists) == 1, f"got {len(lists)}")
n = len(lists[0]["items"])
check("List has 4 items (stops before clauses)", n == 4, f"got {n}")
check("segment_range [0,3]", lists[0]["segment_range"] == [0, 3])


# --- 7. Two separate lists -----------------------------------
print("\n7. Two separate lists")
content = S.join([
    "1 第一项", "2 第二项",
    "中间说明文字",
    "1 甲项", "2 乙项", "3 丙项",
])
lists = extract_ordered_lists_from_content(content)
check("Finds 2 lists", len(lists) == 2, f"got {len(lists)}")
n0 = len(lists[0]["items"])
n1 = len(lists[1]["items"])
check("First list 2 items", n0 == 2, f"got {n0}")
check("Second list 3 items", n1 == 3, f"got {n1}")


# --- 8. Empty / no-list content ------------------------------
print("\n8. Empty / no-list content")
check("Empty string -> no list", extract_ordered_lists_from_content("") == [])
check("Plain text -> no list", extract_ordered_lists_from_content("这是一段普通说明文字。") == [])
check("Starts at 2 -> no list",
      extract_ordered_lists_from_content(S.join(["2 甲", "3 乙"])) == [])


# --- 9. Tree walk --------------------------------------------
print("\n9. Tree walk")
tree = {
    "type": "chapter", "title": "第14章",
    "children": [
        {"type": "text", "title": "14.0.1",
         "content": S.join(["14 0 1 隔离开关应包括下列内容", "1 测量绝缘电阻", "2 测量熔丝"])},
        {"type": "text", "title": "14.0.2", "content": "普通说明文字，无列表。"},
        {"type": "section", "title": "14.1",
         "children": [
             {"type": "text", "title": "14.1.1",
              "content": S.join(["1 甲", "2 乙", "3 丙"])},
         ]},
    ],
}
extract_ordered_lists(tree)
n = len(tree["children"][0]["ordered_lists"])
check("Node 14.0.1 has 1 list", n == 1, f"got {n}")
check("Node 14.0.2 has 0 lists", tree["children"][1]["ordered_lists"] == [])
n = len(tree["children"][2]["children"][0]["ordered_lists"])
check("Nested node 14.1.1 has 1 list", n == 1, f"got {n}")
check("Content unchanged",
      tree["children"][0]["content"].startswith("14 0 1 隔离开关"))


# --- Summary -------------------------------------------------
sep = "=" * 50
print(f"\n{sep}")
print(f"  {PASS} passed, {FAIL} failed")
print(sep)


def test_script_checks_passed():
    """The checks above run at import; surface any failure to pytest."""
    assert FAIL == 0, f"{FAIL} check(s) failed - see the printed output above"


if __name__ == "__main__":
    sys.exit(1 if FAIL else 0)
