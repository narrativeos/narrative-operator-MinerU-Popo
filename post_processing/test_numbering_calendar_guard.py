"""R8 回归: 编号解析的日历护栏(_parse_numbering calendar guard)。

契约: docs/toc-self-learning-loop.md §9。

R7 教训的根源之一: "8 日"按编号解析出 numbering="8"/level=1,与真章节
8 号同族;一旦 linking 层过滤掉日期,编号回退又把它们送回 L1。护栏让
日历尾巴("N 日/月/年",单位未与词粘连)和隔空数字年份("2 0 1 8")
不再被当作编号;粘连形态(日光灯/年猪/日月潭)与"3 2019年工作回顾"
这类"编号+内容"照常解析。月份形态("N 月…")仍可按编号解析——按
设计由序列模式处理,不在此处收紧。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from get_json_tree.numbering import _parse_numbering

# 日历日期与隔空年份: 一律 ('', 0)。
REJECT = [
    "8 日",
    "8日—9日",
    "12月26日",
    "10 月 8 日提请省委十一届六次全会",
    "2018 年，全省共有民革、民",
    "2 0 1 8",
]

# 正常编号形态: 结果不变(粘连日历词不受负向前瞻影响)。
KEEP = [
    ("1.1.2 X", ("1.1.2", 3)),
    ("1. X", ("1", 1)),
    ("3 2019年工作回顾", ("3", 1)),
    ("1 日光灯更换", ("1", 1)),
    ("4 年猪养殖", ("4", 1)),
    ("2.3 日月潭旅游", ("2.3", 2)),
]


def test_calendar_dates_are_not_numbering():
    for title in REJECT:
        assert _parse_numbering(title) == ("", 0), title


def test_regular_numbering_unchanged():
    for title, expected in KEEP:
        assert _parse_numbering(title) == expected, title
