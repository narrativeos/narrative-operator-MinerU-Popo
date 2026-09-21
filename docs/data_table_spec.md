# 数据表分解规范（table_data / table_key_value）

> **目标**：把试验报告中的"填报型表单"表格分解为结构化子表，供审计引擎做
> 求和、偏差分析等计算。
> **关联代码**：
> - `post_processing/table_decompose.py` — 纯函数分解管线
>   （`decompose_table_html` 子表 / `extract_table_toc` 表级 TOC /
>   `extract_table_grid` 整表列式网格）
> - `post_processing/get_json_tree.py` — 树集成（`add_special_elements`）
> - `post_processing/table_merge_utils.py` — `merged_row_offsets`（行级页码追踪）
> - `api/models.py` — `TreeNode.grid` 字段（API 返回时 Pydantic 校验贯通）
> - `post_processing/test_table_decompose.py` — 回归测试（洛口 16 个真实表块）
>
> **数据来源**：本文所有示例均来自"洛口主变试验报告"真实推理输出
> （fixture：`post_processing/fixtures/luokou_tables.json`）。

---

## 1. 设计原则

1. **树内子节点，而非平行结构**：子表是 `table` 节点的 `children`
   （与 `table_caption` / `table_footnote` 同级），不引入 `result.tables`
   平行数组。理由：表单在语义上就是"父表包含子表"；复用现有
   caption/footnote 子节点模式；零交叉引用开销。
2. **父节点逐字节不变**：`table.content`（布局保真 HTML）永不修改，
   子节点纯增量。无法分类的内容永远可以从 `content` 找回。
3. **只存数据，不存结论**：求和、偏差判定、合格性结论是下游审计引擎的
   职责。树只提供 `raw` + 类型化 `value` + `unit`。
4. **双值单元格**：每个单元格保留 `raw`（原始文本，NFKC 前）与 `value`
   （int / float / str / null），审计可回溯、可计算。

## 2. 子表类型

| 类型 | 节点 type | 形态 | 载荷字段 |
|------|-----------|------|----------|
| 横表 / 明细表 | `table_data` | 表头 + 记录行 | `headers` + `rows` |
| 纵表 / 属性表 | `table_key_value` | 键值对（EAV） | `pairs` |
| 其他 | （不产生节点） | 布局行 / 纯文本 / 无法分类 | — |

一个物理表格可产生 **0~N 个子节点**：按章节标题行切段后，每段独立分类；
数据段还可再拆出尾部的标签行（见 §5.3）。

## 3. Schema

### 3.1 公共字段（继承自 `cp_init`）

```json
{
  "type": "table_data | table_key_value",
  "title": "3.绕组连同套管的直流电阻",
  "level": 3,
  "location": [
    {"page": 2, "bbox": [x0, y0, x1, y1], "row_range": [2, 30]},
    {"page": 3, "bbox": [x0, y0, x1, y1], "row_range": [0, 26]}
  ],
  "block_index": [8, 10],
  "block_ids": ["mineru-8", "mineru-10"],
  "node_id": "uuid5"
}
```

- `title`：章节标题行文本；无标题行的段为空字符串。
- `location[].row_range`：`[start, end)`，**相对该页片段自己的表格 HTML**
  （跨页合并表按 `merged_row_offsets` 裁剪到各片段）。
- `block_index` / `block_ids`：继承父表节点（合并表为全部源块）。
  `block_ids` 为 MinerU block UUID（`middle_json.json` 原生 `block_id`）；
  `block_index` 为 popo 内部 block 序号。
- `node_id`：确定性 uuid5，由 `type` + 排序去重后的 `block_ids` 集派生
  （`uuid5(NODE_ID_NAMESPACE, f"{type}:{','.join(sorted(set(block_ids)))}")`），
  同一输入可复现；子表与父表 `block_ids` 相同但 `type` 不同，不碰撞。

### 3.2 table_data

```json
{
  "headers": [
    {"index": 0, "name": "绕组", "group": null, "unit": null},
    {"index": 1, "name": "分接开关位置", "group": null, "unit": null},
    {"index": 3, "name": "出厂值(Ω)(18.1°C)", "group": null, "unit": "Ω"},
    {"index": 1, "name": "额定变比", "group": "高压/低压", "unit": null}
  ],
  "rows": [
    {
      "row_index": 2,
      "page": 2,
      "cells": {
        "绕组": {"raw": "高压侧", "value": "高压侧"},
        "分接开关位置": {"raw": "1", "value": 1},
        "实测值(Ω)": {"raw": "0.3523", "value": 0.3523, "unit": "Ω"}
      }
    }
  ]
}
```

- `headers[].name`：列名（唯一；重名自动加 `_index` 后缀，空名 `col_<index>`）。
- `headers[].group`：多行表头的上层分组，`/` 连接（如 `高压/低压`）；无则 null。
- `headers[].unit`：列名中首个不含数字的括号组（`额定容量(kVA)` → `kVA`；
  `出厂值(Ω)(18.1°C)` → `Ω`，温度注记被跳过）。
- `rows[].row_index`：在**整张表**（含标题行/表头行）中的绝对行号。
- `rows[].page`：该行所在页码（跨页合并表按 `merged_row_offsets` 追踪；
  合并行归属后一页）。
- `rows[].cells`：列名 → `{raw, value, unit?}`。`unit` 仅在 `value` 为
  数值时附加。缺失列（如低压侧行没有分接列）→ `value: null`。

### 3.3 table_key_value

```json
{
  "pairs": [
    {
      "key": "额定容量(kVA)",
      "value": {"raw": "50000", "value": 50000, "unit": "kVA"},
      "row_index": 2,
      "page": 1
    },
    {
      "key": "额定电压(kV)",
      "value": {"raw": "(110±8×1.25%)/10.5", "value": "(110±8×1.25%)/10.5"},
      "row_index": 2,
      "page": 1
    }
  ]
}
```

- 每行视觉格按 `(c0,c1),(c2,c3),...` 配对；单格行（整行文本，如
  `另附:...`）跳过；空 key 跳过。
- `unit` 取自 key 的括号组，仅数值 value 附加。

## 4. 分解管线（`decompose_table_html`）

纯函数，无 I/O。输入表格 HTML（+ 可选 `page_of_row` 回调），输出子表 dict 列表。

```
HTML
 └─ 1. 视觉行解析（_visual_rows_with_span）：每行视觉格 + colspan/rowspan
 └─ 2. 占用矩阵（_occupied_cells）：(row,col) → (cell, origin_row)
     ├─ 值展开（_expand_grid）：rowspan 前向填充、colspan 重复
     └─ 逻辑格（_row_logical_cells）：同一 cell 占据的连续物理列 = 1 个逻辑格
 └─ 3. 章节标题切段（_split_segments）
     标题行 = 单格 + colspan 满宽 + 文本匹配 ^\d{1,2}[.、]\S
     或多级编号 ^\d{1,2}(\.\d{1,2})+（带防误判守卫，见 4.4）
     （与 TOC 吸收问题共用同一判定）
 └─ 4. 逐段分类
     ├─ data 段：前导全文本行（≤3 行）为表头，且数据行含数值
     │   └─ 5a. 逻辑列（_logical_columns + _split_overwide_columns）
     │   └─ 5b. 行对齐（_align_row）→ 记录行 / 标签行
     ├─ key_value 段：每行 1~4 视觉格、无 rowspan、至少一行是"非数值标签|值"
     └─ other：不产生子节点
```

### 4.1 逻辑列（表头 → 列定义）

取**最后一行表头**的占用格：同一 cell 占据的连续物理列 = 1 个逻辑列
（吸收 MinerU 的 colspan 填充——同一逻辑列在不同行可能是 colspan=2 或
colspan=1，按物理位置对齐会错位，按"格"对齐才稳定）。

- `name` = 该格文本；`group` = 上方表头行中不同格的文本（`/` 连接）。
- **过宽表头拆分**（`_split_overwide_columns`）：若某些数据行的逻辑格数
  超过逻辑列数，说明一个表头格覆盖多个真实子列（如 `相别/项目`
  colspan=3 覆盖 相别+项目）。在"超长行"的格起点频率最高的内部位置
  拆分；表头名含 `/` 时拆为子名（`相别/项目` → `相别`, `项目`）。
  只用超长行投票，避免嵌入的外来表（如 tanδ 限值表）污染拆分位置。

### 4.2 行对齐（`_align_row`）

- **格数 == 列数**：按顺序映射（对 MinerU 的左右格偏移鲁棒——洛口
  第 11 节表同一逻辑列在不同行起点相差 1~2 列，顺序映射全部正确）。
- **格数 < 列数**：按物理位置映射（格起点 → 包含它的列 span），要求
  映射单射且**锚定**（首格落第 0 列、末格落末列）。接受"缺中间列"的
  记录行（低压侧行没有分接列 → `分接开关位置: null`），拒绝嵌入的外来
  行（限值表行末格不锚定末列）。
- **格数 > 列数**：不可对齐 → 标签行。

### 4.3 记录行 vs 标签行

数据段中，可对齐且含数值的行 → 记录行（`table_data`）；其余行 →
标签行（并入 `table_key_value`）。洛口报告中测量表尾部普遍附带
`规程要求 / 试验环境 / 试验人员 / 试验日期` 标签行，以及结构不同的
汇总行（第 11 节的 `起跳同期/过渡同期` 行）——它们都路由到 kv 子表，
不污染数据行。

### 4.4 多级章节标题与表级 TOC（`extract_table_toc`）

章节标题支持多级编号（`3.` / `3.1` / `3.1.1`）。标题行判定扩展：

- **单级**：`^\d{1,2}[.、]\s*\S`（原规则，不变）
- **多级**：`^\d{1,2}(\.\d{1,2})+`（如 `3.1 高压侧`），带**防误判守卫**——
  编号后须跟空白或 CJK 字符，或整条标题 ≤30 字；否则仅以小数开头的
  满宽文本行（如 `1.6MVA以上变压器...`）会被误判为标题。

**深度（depth）**：点分编号的组件数（`3` → 1，`3.1` → 2，`3.1.1` → 3）；
非点分编号（如 `一、`）默认 1。同一表内多种编号方案共存时（如
`一、` + `1.` + `1.1`），回退 `page_type_detect._discover_numbering_scheme`
按出现顺序定深度（与文档级 TOC 同一规则）。

**表级 TOC**（`extract_table_toc(html, page_of_row)`）：返回表内的章节
结构，挂在树中 table 节点的 `toc` 字段：

```json
"toc": [
  {"title": "3.绕组连同套管的直流电阻", "numbering": "3.",
   "level": 1, "row_range": [1, 4], "page": 2, "source": "table"},
  {"title": "3.1 高压侧", "numbering": "3.1",
   "level": 2, "row_range": [5, 8], "page": 3, "source": "table"}
]
```

| 字段 | 说明 |
|------|------|
| `title` | 完整标题文本（含编号） |
| `numbering` | 编号前缀（`_extract_numbering` 提取） |
| `level` | 编号深度（`3.` → 1，`3.1` → 2） |
| `row_range` | 该段数据行的 `[start, end)` 行范围（绝对行号） |
| `page` | 段首行页码（仅 `page_of_row` 给出时） |
| `source` | 固定 `table`（为将来与文档 TOC 合并预留） |

**域隔离**：表级 TOC 是**表级结构**，不合并进文档根 `toc.entries`，
也不经过 `link_toc_to_body`——即使某个文档中两者恰好描述同一组章节。

**子表定级**：每个子表 dict 携带 `depth`（所属标题深度；无标题为 0），
`get_json_tree.py` 据此定级：

```
min_depth = min(toc 各条目 level)                # 表内最浅层级
子表 level = parent_level + 1 + (depth - min_depth)   # depth=0 → parent+1
```

- 单级标题表（现状）：`depth - min_depth = 0` → `parent+1`，与既有输出一致
- `3.1` 子表 → `parent+2`；`3.1.1` → `parent+3`
- 仅含 `10.1`/`10.2` 的表（min_depth=2）→ 仍为 `parent+1`

### 4.5 内嵌表提取（embedded table carving）

标签行中可能**内嵌一张独立的数据小表**——典型如第 10 节 `规程要求`
区域内的 tanδ 限值表（`电压等级(kV) × 绝缘类型 → 限值`）。若按普通
标签行两两配对，4 列表行会被撕成假 pair（`66~110 → 220~500`、
`油浸纸 → 0.007`…）。分解器在标签行中检测这类内嵌表并拆为独立
`table_data` 子表（与主数据子表、kv 子表同级，继承段 title/depth）。

**检测规则**（`_find_nested_table_runs`，data 段与纯 kv 段共用）：

- **run** = ≥3 个**绝对行号连续**的标签行，每行视觉格数相同且 ≥3
- **表头**：run 首行须为**全文本行**（kv 行如 `[key1, 50000, key2, 110]`
  含数值，不会被当作表头）
- **数值签名**：除表头外 ≥50% 行的**第 3 格（index 2）是数值**——
  嵌套表数据行（`油浸纸 | 0.007 | 0.007 | 0.005`）满足；合法 4 格 kv 行
  `[key1, val1, key2, val2]` 的第 3 格是 key（文本），不满足
- 候选起点失败时逐行步进重试（真实表头可能位于同宽 kv 行之下）

**构建**（`_build_nested_table_subtable`）：首行 → `headers`
（空名回退 `col_<i>`，含单位提取）；其余行 → `rows`
（`_parse_value` 类型化 + 页码标注）；`row_range` 为精确行范围。

**边界约定**：

- run 尾部的 2 格合并行（如 `其他 | 按供需双方协商`）不并入嵌套表，
  留在 kv（语义上本就是合法 pair）
- 剩余标签行仍合成**一个** kv 子表；其 `row_range` 可能跨越被拆出的
  嵌套表行（如 `[10, 23)` 含 `[11, 19)`）——每个 pair 自带精确
  `row_index`，无歧义
- 洛口报告 16 表中仅第 10 节触发（拆出 7 行限值表，kv 由 21 对降为
  5 对合法 pair）

### 4.6 整表列式网格（`extract_table_grid` → `table.grid`）

子表只覆盖可分类的段；`extract_table_grid` 额外输出**整表每一行**的
列式语义化表示，挂在 table 节点的 `grid` 字段（与 `toc` 同级，纯增量，
`content` 与子表不变）。目的：除 HTML 显示外，提供一份合并单元格已展开、
可直接计算（如 `pd.DataFrame([r['cells'] for r in grid['rows']])`）的
整表数据。

```json
"grid": {
  "columns": [
    {"index": 0, "name": "绕组", "group": null, "unit": null},
    {"index": 3, "name": "出厂值(Ω)(18.1°C)", "group": null, "unit": "Ω"}
  ],
  "rows": [
    {"row_index": 0, "page": 2, "kind": "title",
     "cells": {"绕组": {"raw": "3.绕组连同套管的直流电阻",
                        "value": "3.绕组连同套管的直流电阻"}}},
    {"row_index": 1, "page": 2, "kind": "header",
     "cells": {"绕组": {"raw": "绕组", "value": "绕组"}}},
    {"row_index": 2, "page": 2, "kind": "data",
     "cells": {"绕组": {"raw": "高压侧", "value": "高压侧"},
               "分接开关位置": {"raw": "1", "value": 1},
               "实测值(Ω)": {"raw": "0.3523", "value": 0.3523, "unit": "Ω"}}},
    {"row_index": 30, "page": 3, "kind": "label",
     "cells": {"绕组": {"raw": "试验人员", "value": "试验人员"}}}
  ]
}
```

| 字段 | 说明 |
|------|------|
| `columns[]` | 列定义 `{index, name, group, unit}`：取**第一个数据段**的逻辑列（与其 `table_data` 子表 `headers` 完全一致，复用 `_logical_columns` + `_split_overwide_columns`）；表内无数据段时按物理列回退 `col_<i>` |
| `rows[]` | 整表每一行（行数 == HTML `<tr>` 数），`{row_index, kind, cells, page?}` |
| `rows[].row_index` | 整表绝对行号（含标题行/表头行） |
| `rows[].kind` | `title` / `header` / `data` / `label` / `other`，分类规则与 `decompose_table_html` 逐段一致（`_is_section_title_row` / `_count_header_rows` / `_row_has_numeric` + `_align_row` / `_classify_key_value`） |
| `rows[].cells` | 列名 → `{raw, value, unit?}`（双值约定同 §1.4） |
| `rows[].page` | 行级页码（`page_of_row` 回调，同 §5） |

**合并单元格（展开填充，不保留 span 信息）**：

- rowspan 向下填充：被跨的每一行都带该值（`_expand_grid` 占用矩阵）
- colspan 按所在逻辑列记一个键：单元格映射到**包含其起始物理列**的逻辑列
  （无包含则取最近 span）
- **data 行是完整记录**：缺失的逻辑列补 `{raw: null, value: null}`，与
  `table_data` 子表行逐格一致
- **映射回退**：无法单射映射到逻辑列的行（结构异行），cells 键回退为
  物理位置 `col_<起始列>`

**不变量**：`grid` 中 `kind == "data"` 的行与第一个 `table_data` 子表的
`rows` 逐格相等（row_index 与 cells 均一致）——洛口 16 表回归断言。

**边界约定**：

- 被拆为独立 `table_data` 子表的内嵌表行（§4.5），在 `grid` 中仍标
  `label`（属于主表标签行区域）；其结构化数据以独立子表为准
- 多数据段表（罕见）：`columns` 取第一个数据段的 schema，其余段的数据行
  按该 schema 映射，映射失败时回退物理键
- 空 HTML / 无 `<tr>` → `{"columns": [], "rows": []}`

## 5. 跨页合并表的行级页码追踪

`merge_cross_page_tables` 在合并链上记录 `merged_row_offsets`：
片段 i 的内容在合并后 HTML 中的**起始行号**（与 `merged_block_ids` /
`merged_locations` 对齐）。当 `other` 的首数据行被并入 `base` 尾行
（cell_list 文本拼接，尾行文本变化）时，片段起点 = 尾行行号；否则 =
尾行行号 + 1。

`get_json_tree.py` 据此：

- `_make_page_of_row(element)`：`row_index → page` 回调，传给
  `decompose_table_html`，逐行/逐对标注 `page`。
- `_subtable_locations(element, row_range)`：子表 `location` 按片段裁剪，
  每个条目的 `row_range` 相对该片段自己的表格 HTML。

## 6. 已知限制（v1）

| 限制 | 影响 | 兜底 |
|------|------|------|
| 双栏并排表（第 11 节）不拆左右两半 | 右半列名带 `_5.._9` 后缀 | 列名可预测，审计引擎可按后缀分组 |
| 记录行中某格被印章/噪声覆盖（如 `试验专用章`） | 该格 value 为噪声文本 | `raw` 保留原文，可人工复核 |
| 整行无数值的记录行（纯文本记录） | 路由到 kv 子表 | `content` 保留原文 |
| 短行对齐依赖"锚定"假设（首末列存在） | 首/末列缺失的短行被拒 | 路由到 kv，`content` 保留原文 |
| 表头行本身含数值（罕见） | 表头行数判定偏差 | 该表可能整体降级为 kv/other |
| 章节标题须带编号（单级 `^\d{1,2}[.、]` 或多级 `^\d{1,2}(\.\d{1,2})+`） | 无编号标题行不切段 | 全表按单段处理 |
| 内嵌表表头须为全文本行 | 表头含数值（如年份列）的内嵌表不拆 | 行仍路由 kv，`content` 保留原文 |
| 同宽全文本 kv 行紧贴内嵌表上方 | 可能被并入作表头（列名取自该行） | 数据行提取不受影响，仅列名偏差 |

## 7. 回归测试

`post_processing/test_table_decompose.py`（290 项）覆盖：

- 占用矩阵展开（rowspan 填充 / colspan 重复）
- 16 个洛口表块的切段、分类、行列数、kv 对数（逐表断言）
- 值解析（int/float/str/null、全角归一化）、单位提取
- 多行表头 group、过宽表头拆分、缺中间列、结构异行路由
- `page_of_row` 行级页码、`merged_row_offsets` 语义（3 表链）
- 内嵌表提取：洛口第 10 节限值表（真实 fixture）、合成 data 段/纯 kv
  段内嵌表、4 格 kv 行不误报、2 行短 run 不触发、kv 行不被吞作表头
- 多级标题（`3.`/`3.1`/`3.1.1`）切段与深度、表级 TOC 条目
  （title/numbering/level/row_range/page/source）、防误判守卫
  （`1.6MVA以上...` 长文本不识别为标题）、洛口 16 表 toc 回归
- `build_tree_from_raw` 端到端集成（父节点不变、子节点字段、location 裁剪、
  table 节点 `toc` 字段、子表 level 按 depth 定级、`grid` 字段行数/列数/
  data 行一致性/行级页码）
- 整表列式网格（§4.6）：合并单元格展开（rowspan 填充 / colspan 映射）、
  行分类（title/header/data/label）、kv 表 `col_<i>` 回退列、`page_of_row`
  页码标注、16 表 grid 行数 == `<tr>` 数、grid data 行 == 子表 rows
- 边界情况（空 HTML、幂等性）

运行：`python3 post_processing/test_table_decompose.py`
