#!/usr/bin/env python3
"""洛口主变试验报告 — 跨页表格合并回归 fixture。

基于 7 页洛口主变试验报告的真实推理记录（table_merge_chunk_0000~0003.json）
与归一化中间结果重建的最小 HTML。完整背景见
docs/table_merge_followup_training.md §1/§4.2。

每个 pair 结构::

    {
        "name": str,              # 页对名称，如 "p6->p7"
        "table1_html": str,       # 上一页最后一个 table block 的 HTML
        "table2_html": str,       # 当前页第一个 table block 的 HTML
        "expected": {
            "pre_filter": bool,   # filter_table_merge_candidates 是否放行
            "merge": bool,        # ground-truth 合并决策
            "cell_list": list,    # ground-truth cell_list（不合并时为空）
        },
    }

blocks 由 :func:`make_blocks` 构造（table1 在 idx 0、table2 在 idx 1，
同宽 bbox、无 caption/footnote 干扰），用于预筛测试。
"""

# ── p2→p3 (C2)：第 0 列"高压侧" rowspan 跨页延续 ─────────────────
P2_P3 = {
    "name": "p2->p3",
    "table1_html": """
<table>
<tr><th>相别</th><th>序号</th><th>项目</th><th>A相</th><th>B相</th><th>C相</th><th>极差</th><th>备注</th></tr>
<tr><td rowspan="3">高压侧</td><td rowspan="2">9</td><td>C-0</td><td>0.2972</td><td>0.2978</td><td>0.2977</td><td>0.21</td><td rowspan="2">0.57</td></tr>
<tr><td>10</td><td>A-0</td><td>0.3025</td><td>0.3084</td><td>0.3033</td><td>0.30</td><td>1.18</td></tr>
</table>
""",
    "table2_html": """
<table>
<tr><th>相别</th><th>序号</th><th>项目</th><th>A相</th><th>B相</th><th>C相</th><th>极差</th><th>备注</th></tr>
<tr><td rowspan="2"></td><td rowspan="2">11</td><td>B-0</td><td>0.3101</td><td>0.3122</td><td>0.3110</td><td>0.21</td><td rowspan="2">1.20</td></tr>
<tr><td>12</td><td>C-0</td><td>0.3140</td><td>0.3155</td><td>0.3148</td><td>0.15</td><td>0.90</td></tr>
</table>
""",
    "expected": {
        "pre_filter": True,
        "merge": True,
        "cell_list": [1, 0, 0, 0, 0, 0, 0, 0],
    },
    "category": "C2",
}

# ── p3→p4 (C1b)：普通行边界，序号 7→8 连续，无跨页单元格 ─────────
P3_P4 = {
    "name": "p3->p4",
    "table1_html": """
<table>
<tr><th colspan="2">序号</th><th colspan="2">电容量(pF)</th><th>tanδ</th><th colspan="2">互差</th><th>备注</th></tr>
<tr><td colspan="2">6</td><td colspan="2">10.700</td><td>0.02</td><td colspan="2">0.04</td><td>0.04</td></tr>
<tr><td colspan="2">7</td><td colspan="2">10.738</td><td>0.03</td><td colspan="2">0.05</td><td>0.05</td></tr>
</table>
""",
    "table2_html": """
<table>
<tr><th>序号</th><th colspan="2">电容量(pF)</th><th colspan="2">tanδ</th><th colspan="2">互差</th><th colspan="2">备注</th></tr>
<tr><td>8</td><td colspan="2">10.608</td><td colspan="2">0.11</td><td colspan="2">0.13</td><td colspan="2">0.14</td></tr>
<tr><td>9</td><td colspan="2">10.650</td><td colspan="2">0.12</td><td colspan="2">0.14</td><td colspan="2">0.15</td></tr>
</table>
""",
    "expected": {
        "pre_filter": True,
        "merge": True,
        "cell_list": [0, 0, 0, 0, 0],
    },
    "category": "C1b",
}

# ── p4→p5 (C2)：“规程要求”大单元格跨页延续 ───────────────────────
P4_P5 = {
    "name": "p4->p5",
    "table1_html": """
<table>
<tr><th colspan="4">项目</th><th colspan="5">结果</th></tr>
<tr><td colspan="4">绝缘电阻</td><td colspan="5">5000</td></tr>
<tr><td colspan="4">规程要求</td><td colspan="5">1被测绕组的tanδ值不宜大于产品出厂试验值的130%,当大于130%时,可结合其他绝缘试验结果综合分析判断;</td></tr>
</table>
""",
    "table2_html": """
<table>
<tr><th colspan="4">项目</th><th colspan="5">结果</th></tr>
<tr><td></td><td colspan="8">2换算至同一温度进行比较70°C时介质损耗因数要求330kV及以上: tgδ≤0.5%;110(66)kV-220kV: tgδ≤0.8%;35kV及以下≤1.5%3绕组电容量与出厂试验值相超过±3%,应予以注意。</td></tr>
</table>
""",
    "expected": {
        "pre_filter": True,
        "merge": True,
        "cell_list": [1, 1],
    },
    "category": "C2",
}

# ── p5→p6 (C3c)：第 9 节表尾 + 第 10 节新表（标题行开头）→ 拒绝 ──
P5_P6 = {
    "name": "p5->p6",
    "table1_html": """
<table>
<tr><th colspan="4">项目</th><th colspan="5">结果</th></tr>
<tr><td colspan="4">绝缘电阻</td><td colspan="5">5000</td></tr>
<tr><td colspan="4">规程要求</td><td colspan="5">采用2500V兆欧表测量,持续时间1min,绝缘电阻值不小于1000MΩ,应无闪络及击穿现象。</td></tr>
</table>
""",
    "table2_html": """
<table>
<tr><td colspan="14">10.套管的介质损耗角正切值tanδ和电容量</td></tr>
<tr><th colspan="3">相别/项目</th><th colspan="2">tanδ(%)出厂值</th><th colspan="2">tanδ(%)实测值</th><th>电容量铭牌值(pF)</th><th colspan="2">电容量实测值(pF)</th><th colspan="2">电容量互差(%)</th><th colspan="2">绝缘电阻(GΩ)</th></tr>
<tr><td colspan="3">A相</td><td colspan="2">0.5</td><td colspan="2">0.6</td><td>100</td><td colspan="2">101</td><td colspan="2">0.9</td><td colspan="2">500</td></tr>
</table>
""",
    "expected": {
        "pre_filter": False,
        "merge": False,
        "cell_list": [],
    },
    "category": "C3c",
}

# ── p6→p7 (C1a)：行组边界分页，无跨页单元格 ─────────────────────
# table1 为真实 p6 block：第 10 节表（14 列 grid）+ 第 11 节表（4 行组）
# 合并在一个 block 内（上游未拆分的污染状态）。末行是 07-08/08-09 两个
# 4 行组的最后一行（过渡同期，6 个视觉单元格）；末 5 行中的行组首行
# 有 10 个视觉单元格，与 table2 首行匹配 —— 这正是 _check_rows_match
# tail-5 修复所保护的回归点（仅看末行会误杀）。
P6_P7 = {
    "name": "p6->p7",
    "table1_html": """
<table>
<tr><td colspan="14">10.套管的介质损耗角正切值tanδ和电容量</td></tr>
<tr><th colspan="3">相别/项目</th><th colspan="2">tanδ(%)出厂值</th><th colspan="2">tanδ(%)实测值</th><th>电容量铭牌值(pF)</th><th colspan="2">电容量实测值(pF)</th><th colspan="2">电容量互差(%)</th><th colspan="2">绝缘电阻(GΩ)</th></tr>
<tr><td colspan="3">A相</td><td colspan="2">0.5</td><td colspan="2">0.6</td><td>100</td><td colspan="2">101</td><td colspan="2">0.9</td><td colspan="2">500</td></tr>
<tr><td rowspan="4">07-08</td><td>过渡时间/ms</td><td>76.1</td><td>75.2</td><td>76.3</td><td rowspan="4">08-09</td><td>过渡时间/ms</td><td>76.2</td><td>75.1</td><td>76.4</td></tr>
<tr><td>过渡同期/ms</td><td>1.1</td><td>1.2</td><td>1.3</td><td>过渡同期/ms</td><td>1.4</td><td>1.5</td><td>1.6</td></tr>
<tr><td>过渡同期/ms</td><td>1.1</td><td>1.2</td><td>1.3</td><td>过渡同期/ms</td><td>1.4</td><td>1.5</td><td>1.6</td></tr>
<tr><td colspan="2">过渡同期/ms</td><td colspan="4">1.2</td><td colspan="2">过渡同期/ms</td><td colspan="4">1.4</td></tr>
</table>
""",
    "table2_html": """
<table>
<tr><td rowspan="4">09-10</td><td>过渡时间/ms</td><td>76.9</td><td>75.5</td><td>76.8</td><td rowspan="4">10-11</td><td>过渡时间/ms</td><td>76.8</td><td>75.4</td><td>76.9</td></tr>
<tr><td>过渡同期/ms</td><td>1.3</td><td>1.4</td><td>1.5</td><td>过渡同期/ms</td><td>1.6</td><td>1.7</td><td>1.8</td></tr>
</table>
""",
    "expected": {
        "pre_filter": True,
        "merge": True,
        "cell_list": [0, 0, 0, 0, 0, 0],
    },
    "category": "C1a",
}

PAIRS = [P2_P3, P3_P4, P4_P5, P5_P6, P6_P7]


def make_blocks(pair):
    """构造预筛测试用的最小 blocks 列表。

    table1 在 idx 0（page 6），table2 在 idx 1（page 7）；
    同宽 bbox、无 caption/footnote/中间文本干扰，
    使预筛结果只由列结构检查决定。
    """
    return [
        {
            "id": 1,
            "type": "table",
            "page": 6,
            "bbox": [50, 100, 550, 400],
            "content": pair["table1_html"],
        },
        {
            "id": 2,
            "type": "table",
            "page": 7,
            "bbox": [50, 100, 550, 400],
            "content": pair["table2_html"],
        },
    ]
