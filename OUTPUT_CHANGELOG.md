# 输出格式变更说明

## 概述

本次变更新增了**页面类型检测**、**目录（TOC）识别与提取**、**TOC-正文关联**功能。两个管线阶段的输出格式有变化，均为**向后兼容**。

---

## 1. 推理输出（`inference.py`）

**文件路径**：`outputs/inference/<model>/<doc_id>.json`

### 旧格式

```json
[
  {"type": "text", "content": "...", "page": 1, "id": 0, ...},
  {"type": "title", "content": "...", "page": 1, "id": 1, ...}
]
```

### 新格式

```json
{
  "blocks": [
    {"type": "text", "content": "...", "page": 1, "id": 0, "page_type": "cover", ...},
    {"type": "title", "content": "...", "page": 1, "id": 1, "page_type": "cover", ...}
  ],
  "toc": {
    "ranges": [
      {"start": 12, "end": 22, "type": "full"}
    ],
    "entries": [
      {
        "title": "第1章 液压理论与工作介质基础",
        "level": 4,
        "page": 25,
        "block_id": 123
      }
    ],
    "page_types": {
      "1": "cover",
      "5": "copyright",
      "12": "toc"
    }
  }
}
```

### 字段说明

| 字段 | 类型 | 说明 |
|------|------|------|
| `blocks` | `list[dict]` | 原有 block 列表，每个 block 新增 `page_type` 字段 |
| `blocks[].page_type` | `str` | 页面类型：`cover`/`copyright`/`preface`/`toc`/`body`/`appendix`/`reference` |
| `toc.ranges` | `list[dict]` | 检测到的目录页区间，含 `start`、`end`、`type`（`full`/`brief`） |
| `toc.entries` | `list[dict]` | 提取的目录条目，含 `title`、`level`、`page`（目标页码）、`block_id` |
| `toc.page_types` | `dict[str,str]` | 非正文页面类型映射（`body` 不输出以减少体积） |

### 兼容性

- 下游消费者通过 `isinstance(data, dict) and "blocks" in data` 判断新旧格式
- 旧格式（扁平列表）仍被 `get_json_tree.py` 支持

---

## 2. 树输出（`get_json_tree.py`）

**文件路径**：`outputs/trees/<doc_id>.json`

### 旧格式

```json
{
  "type": "root",
  "level": 0,
  "children": [...]
}
```

### 新格式

```json
{
  "tree": {
    "type": "root",
    "level": 0,
    "children": [...]
  },
  "toc": {
    "ranges": [
      {"start": 12, "end": 22, "type": "full"}
    ],
    "entries": [
      {
        "title": "第1章 液压理论与工作介质基础",
        "level": 4,
        "page": 25,
        "block_id": 123,
        "linked_body_title": "第 1章 液压理论与工作介质基础",
        "linked_body_page": 25,
        "linked_score": 0.95
      }
    ],
    "page_types": {
      "1": "cover",
      "5": "copyright"
    }
  }
}
```

### 字段说明

| 字段 | 类型 | 说明 |
|------|------|------|
| `tree` | `dict` | 原有文档树结构，不变 |
| `toc.entries[].page` | `int` | 最终统一 PDF 页码（通过 offset/双页公式规范化） |
| `toc.entries[].content_page` | `int` | 印刷页码（原始条目=TOC 中显示的值；提升/条款条目=用 offset 反推的估计值） |
| `toc.entries[].linked_body_title` | `str\|null` | 关联到的正文标题文本 |
| `toc.entries[].linked_body_page` | `int\|null` | 关联到的正文标题所在 PDF 页码（桥梁） |
| `toc.entries[].linked_score` | `float\|null` | 关联置信度（归一化 LCS 比例 + 页面 proximity bonus） |
| `toc.entries[].numbering_invalid` | `bool` | （可选）标题开头的数字被上下文判定为正文内容而非章节号（如 "35 kV…" 误读为第 35 章）时为 `true`，此时 `numbering` 置空、排序按无编号条目处理 |
| `toc.entries[].page_estimated` | `bool` | （可选）该条目的 `page` 被顺序对齐通道按前后序上下文修正（钳制/继承）时为 `true`，此时 `node_ids` 清空 |

### 兼容性

- `api/services/tree_builder.py` 已适配：自动检测 `"tree"` 键并提取
- 无 TOC 的文档：`toc.ranges` 为空数组，`toc.entries` 为空数组

---

## 3. 页面类型枚举

| 值 | 含义 | 检测方式 |
|----|------|---------|
| `cover` | 封面/扉页 | 前置于正文、大号居中标题 |
| `copyright` | 版权页 | ISBN/CIP/图书在版编目 等关键词 |
| `preface` | 前置内容 | 序/前言/作者简介 等，位于目录之前 |
| `toc` | 目录页 | 点线引导符 + 右对齐页码 + 多级缩进（最可靠） |
| `body` | 正文 | 默认值（不输出到 `page_types`） |
| `appendix` | 附录 | 标题含"附录" |
| `reference` | 参考文献 | `[1]` `[2]` 引用格式 |

---

## 4. TOC 条目结构

```typescript
interface TocEntry {
  title: string;              // 目录条目标题（已清理页码后缀和省略号）
  level: number;              // 层级：3=篇, 4=章, 5=节, 6=小节
  page: number;               // 最终统一页码（PDF 页码，0 表示未提取到）
  content_page: number;       // 印刷页码（TOC 条目=TOC 中显示的值；提升/条款条目=offset 反推估计值）
  block_id: number;           // 对应 content_list.json block ID

  // 以下字段在树输出中存在（推理输出中不存在）
  linked_body_title?: string | null;   // 关联到的正文标题
  linked_body_page?: number | null;    // 关联到的正文页码（PDF 页码，桥梁）
  linked_score?: number | null;        // 关联置信度 [0, 1]
}
```

### 页码字段说明

| 字段 | 含义 | 原始 TOC 条目 | 提升/条款条目 |
|------|------|-------------|-------------|
| `content_page` | 印刷页码（统一坐标系） | TOC 中显示的印刷页码 | 用 offset 从 PDF 页码反推的估计值 |
| `page` | 最终统一 PDF 页码 | 通过 offset/双页公式从 `content_page` 转换 | 正文节点 PDF 页码（不变） |
| `linked_body_page` | 桥梁（正文匹配 PDF 页码） | 正文标题节点的 PDF 页码 | 同 `page` |

**规范化流程**（`_normalize_toc_pages`）：
1. 从可靠链接条目（`linked_score >= 0.7`）计算 offset
2. 检测双页杂志模式（`content_page ≈ 2 * linked_body_page`）
3. 单页文档：`page = content_page + offset`
4. 双页杂志：`page = (content_page - k) // 2`
5. 已链接条目直接用 `linked_body_page` 作为 `page`（最准确）
6. 统一 `content_page` 为印刷页码：提升/条款条目用 offset 反推（单页 `content_page = page - offset`，双页 `content_page = 2 * page + k`）

## 5. 无 TOC 文档的表现

对于没有目录页的文档：

```json
{
  "tree": { ... },
  "toc": {
    "ranges": [],
    "entries": [],
    "page_types": { "1": "cover", "2": "copyright", "5": "body" }
  }
}
```

`body_start` 通过章标题推断（`_detect_body_start_from_headings`），不会将所有页面标记为 preface。

---

## 6. 表格子表分解（`table_data` / `table_key_value`）

**变更类型**：新增（向后兼容，纯增量）

**文件路径**：`outputs/trees/<doc_id>.json`（树输出）

### 背景

试验报告中的"填报型表单"表格在物理上是一个 `<table>`，但逻辑上包含多个子表：
章节标题行（如 `3.绕组连同套管的直流电阻`）、键值段（设备参数）、行列数据段
（测量明细表）。此前这些内容只能以布局保真的 HTML（`table.content`）形式存在，
无法直接用于审计计算（求和、偏差分析）。

### 新格式

`table` 节点新增两类**子节点**（与 `table_caption` / `table_footnote` 同级）：

```json
{
  "type": "table",
  "content": "<table>...</table>",
  "toc": [
    {"title": "3.绕组连同套管的直流电阻", "numbering": "3.",
     "level": 1, "row_range": [0, 1], "page": 2, "source": "table"},
    {"title": "3.1 高压侧", "numbering": "3.1",
     "level": 2, "row_range": [30, 31], "page": 3, "source": "table"}
  ],
  "children": [
    {
      "type": "table_data",
      "title": "3.绕组连同套管的直流电阻",
      "location": [
        {"page": 2, "bbox": [...], "row_range": [2, 30]},
        {"page": 3, "bbox": [...], "row_range": [0, 26]}
      ],
      "mineru_block_ids": [8, 10],
      "source_block_ids": ["mineru-8", "mineru-10"],
      "headers": [
        {"index": 0, "name": "绕组", "group": null, "unit": null},
        {"index": 3, "name": "出厂值(Ω)(18.1°C)", "group": null, "unit": "Ω"}
      ],
      "rows": [
        {
          "row_index": 2,
          "page": 2,
          "cells": {
            "绕组": {"raw": "高压侧", "value": "高压侧"},
            "实测值(Ω)": {"raw": "0.3523", "value": 0.3523, "unit": "Ω"}
          }
        }
      ]
    },
    {
      "type": "table_key_value",
      "title": "1.设备参数",
      "location": [{"page": 1, "bbox": [...], "row_range": [1, 7]}],
      "mineru_block_ids": [6],
      "source_block_ids": ["mineru-6"],
      "pairs": [
        {
          "key": "额定容量(kVA)",
          "value": {"raw": "50000", "value": 50000, "unit": "kVA"},
          "row_index": 2,
          "page": 1
        }
      ]
    }
  ]
}
```

### 字段说明

| 字段 | 类型 | 说明 |
|------|------|------|
| `toc[]` | `list[dict]` | **表级 TOC**：表内章节标题结构（多级编号 `3.`/`3.1`/`3.1.1`），`{title, numbering, level, row_range, page?, source}`；`level` 为编号深度，`row_range` 为段数据行范围，`source` 固定 `table`。无编号标题时为空数组 |
| `children[].type` | `str` | `table_data`（横表/明细表）或 `table_key_value`（纵表/属性表） |
| `children[].title` | `str` | 章节标题行文本（无标题行时为空字符串） |
| `children[].level` | `int` | `parent_level + 1 + (depth - min_depth)`；`depth` 为所属标题深度（无标题 0），`min_depth` 为表内最浅标题层级。单级标题表恒为 `parent+1`（与旧版一致） |
| `children[].location[].row_range` | `[int, int)` | 该子表在**该页片段**表格 HTML 中的行范围 |
| `table_data.headers[]` | `dict` | `{index, name, group, unit}`；`group` 为多行表头的上层分组（如 `高压/低压`） |
| `table_data.rows[].cells` | `dict` | 列名 → `{raw, value, unit?}`；`value` 为 int/float/str/null |
| `table_data.rows[].page` | `int` | 该行所在页码（跨页合并表按行追踪） |
| `table_key_value.pairs[]` | `dict` | `{key, value, row_index, page}` |

### 兼容性

- **父节点不变**：`table.content`（布局保真 HTML）逐字节不变，子节点纯增量
- **表级 TOC 与文档级 TOC 域隔离**：`table.toc` 是表级结构，不合并进
  文档根 `toc.entries`，不经过 `link_toc_to_body`——即使某文档中两者
  恰好描述同一组章节
- **子表 level 向后兼容**：单级标题表（现状全部数据）`depth - min_depth = 0`，
  level 仍为 `parent+1`，与旧版输出一致
- **无子节点的情况**：无法分类的表格（纯文本表、布局表）不产生子节点，
  `content` 仍是唯一表示（`toc` 字段仍会输出，无编号标题时为空数组）
- **内嵌表提取**：标签行中内嵌的数据小表（如第 10 节 `规程要求` 内的
  tanδ 限值表）拆为独立 `table_data` 子表，不再被扁平化成假 kv pair；
  仅当 ≥3 连续同宽行（≥3 格）+ 全文本表头 + 数值签名同时满足才触发，
  合法 4 格 kv 行 `[key1, val1, key2, val2]` 不受影响。触发时该表 kv
  子表的 pair 数减少（洛口第 10 节：21 → 5），其余表输出不变
- **审计结论不入树**：求和、偏差判定等结论是下游（审计引擎）职责，
  树只提供结构化数据
- 完整 schema 与算法说明见 `docs/data_table_spec.md`（§4.5 内嵌表提取）
- 回归测试：`post_processing/test_table_decompose.py`（219 项，基于洛口报告 16 个真实表块 + 多级标题/内嵌表合成表）

### 推理输出新增字段

跨页合并表元素（`merge_cross_page_tables` 产物）新增：

| 字段 | 类型 | 说明 |
|------|------|------|
| `merged_row_offsets` | `list[int]` | 每个片段在合并后内容中的起始行号，与 `merged_mineru_block_ids` / `merged_locations` 对齐；用于行级页码追踪 |

---

## 7. 表格整表列式网格（`table.grid`）

**变更类型**：新增（向后兼容，纯增量）

**文件路径**：`outputs/trees/<doc_id>.json`（树输出）

### 背景

`table.content` 是布局保真的 HTML（MinerU 原生表格格式），适合显示但不
适合直接计算；`table_data` / `table_key_value` 子表只覆盖可分类的段
（数值数据行、键值行），无法分类的行（纯文本行、布局行、无表头表的行）
只存在于 HTML 中。`grid` 提供**整表每一行**的列式语义化表示，合并单元格
已展开，可直接转 DataFrame 计算。

### 新格式

`table` 节点新增 `grid` 字段（与 `toc` 同级）：

```json
{
  "type": "table",
  "content": "<table>...</table>",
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
}
```

### 字段说明

| 字段 | 类型 | 说明 |
|------|------|------|
| `grid.columns[]` | `dict` | 列定义 `{index, name, group, unit}`，取第一个数据段的逻辑列（与其 `table_data` 子表 `headers` 完全一致）；无数据段时按物理列回退 `col_<i>` |
| `grid.rows[]` | `dict` | **整表每一行**（行数 == HTML `<tr>` 数），`{row_index, kind, cells, page?}` |
| `grid.rows[].row_index` | `int` | 整表绝对行号（含标题行/表头行） |
| `grid.rows[].kind` | `str` | `title`（章节标题行）/ `header`（表头行）/ `data`（记录行）/ `label`（键值/标签行）/ `other`（无法分类）；分类规则与子表分解完全一致 |
| `grid.rows[].cells` | `dict` | 列名 → `{raw, value, unit?}`（双值约定同子表） |
| `grid.rows[].page` | `int` | 该行所在页码（跨页合并表按行追踪；无 `page_of_row` 时不输出） |

### 合并单元格约定

- **展开填充**：rowspan 向下填充（被跨的行都带该值）、colspan 按所在逻辑列
  记一个键——每个物理格位置都有值，不保留 span 信息
- **data 行是完整记录**：缺失的逻辑列补 `{raw: null, value: null}`，与
  `table_data` 子表行逐格一致（`grid` 的 data 行 == 主数据子表的 rows）
- **映射回退**：无法单射映射到逻辑列的行（如结构异行），cells 键回退为
  物理位置 `col_<起始列>`

### 兼容性

- **父节点不变**：`table.content` 与既有子节点逐字节不变，`grid` 纯增量
- **data 行不变量**：`grid` 中 `kind == "data"` 的行与第一个 `table_data`
  子表的 `rows` 逐格相等（row_index 与 cells 均一致）
- **内嵌表行**：被拆为独立 `table_data` 子表的内嵌表行，在 `grid` 中仍标
  `label`（属于主表的标签行区域）；其结构化数据以独立子表为准
- **体积**：整表数据以结构化形式再存一份，JSON 体积增大（洛口报告约
  +50~100%）
- **API 层字段贯通**：`api/models.py` 的 `TreeNode` 补充 `grid` 可选字段
  （`Optional[Dict[str, Any]]`），否则 Pydantic 校验会静默丢弃该字段
  （与 §6 中 `toc`/`headers`/`rows`/`pairs` 的修复同理）
- 完整 schema 与算法说明见 `docs/data_table_spec.md`（§4.6 整表列式网格）
- 回归测试：`post_processing/test_table_decompose.py`（290 项，含 grid
  专项：合并单元格展开、行分类、kv 回退列、页码标注、16 表 data 行一致性）

## 8. 条款级文本拆分为子节点（`split_clauses_into_nodes`）

### 背景

GB 标准类文档中，章节（如「3 基本规定」）正文里的编号段落（`3.0.1`、`3.0.2` …，
OCR 形如 `3 0 1`）此前全部堆在章节节点的 `content` 里，没有拆成独立节点。
本次变更利用 TOC 已有的条款条目（`source == "clause"`，经
`_link_clause_entries_to_tree` 通过 `node_ids` 关联到正文节点）把这些编号段落
拆成章节的 `level+1` 子节点。

### 行为

- **触发条件**：文本节点 `content` 中检测到 ≥2 个条款起始（`_extract_clause_number`
  识别 `X 0 Y` 模式）。与是否有 TOC 条目无关，因此正文主章节与「修订说明」等
  未列入 TOC 的后附章节都会被拆分。
- **标题 / 溯源**：优先取匹配 TOC 条款条目的 `title` / `block_id` / `page` /
  `bbox` / `source_block_id`；无匹配时标题由 `_make_clause_title` 从条款文本生成，
  溯源字段留空。
- **父节点**：仅保留首个条款之前的前言（preamble）作为自身 `content`；原有非条款
  子节点（表格、图片等）保留在新条款子节点之后。
- **有序列表**：拆分在 `extract_ordered_lists` 之前执行，故各条款子节点会各自
  提取 `ordered_lists`（如 `3.0.1` 下的 1/2/3 子项）。
- **执行时机**：`build_tree_from_raw` 中，`align_toc_and_body` 与 `rebalance_tree`
  之后、`extract_ordered_lists` 之前。
- **幂等**：拆分后父节点只剩前言、每个条款子节点仅含一个条款起始，二次运行不再
  产生新节点。

### 兼容性

- **纯增量**：不改动既有节点的 `content` 字节（条款内容按原分隔符逐字节切片），
  仅新增子节点；无条款的节点完全不受影响。
- **离线回填**：`scripts/split_clauses.py` 可对既有 `popo_result.json` 应用同一逻辑
  （`python3 scripts/split_clauses.py <project_dir> [--dry-run]`），无需重跑推理。
- 回归测试：`post_processing/test_get_json_tree.py`（新增 3 项：含 TOC 拆分、
  单条款不拆、无 TOC 内容生成标题）。

## 9. 后附章节目录提取（`toc.back_matter_toc`）

### 背景

GB 标准类文档在正文之后常有「附:条文说明」等后附章节，其内部会再带一份**章节目录**
（如 GB50150 的 PDF 106-107 页，列出章节 1-26 + 附录 B/D/F，页码相对正文偏移）。
此前 `inference.py` 会把这份子目录的块**直接丢弃**（理由是"条目会在更晚页码重复
主章节，污染主 TOC"），导致后附章节的目录完全不被提取。

### 行为

- **拆分而非丢弃**：`inference.py` 检测到主目录之后出现的 `brief_toc` 范围
  （`start > main_end + 10`）时，把这些块**单独抽出**（`back_matter_toc_blocks`），
  用 `extract_toc_entries_from_blocks` 提取为 `back_matter_toc_entries`，仍从主目录
  提取集中剔除（不污染主 TOC）。
- **页码规范化**：`align_toc_and_body` 取出 `back_matter_toc_entries`，用主目录算出的
  `page_offset`（后附章节与正文共用同一正文页码体系）把印刷页码换算为 PDF 页码，
  保留 `content_page`（印刷页码）。
- **存储**：结果存入 `toc.back_matter_toc = {language, entries}`，与 `secondary_toc`
  （双语目录）平行。
- **驱动后附章节树**（`apply_back_matter_toc`）：用这份目录驱动后附章节
  （修订说明/条文说明）的树，使其与主正文结构一致、全局统一：
  1. **溯源链接**：把每个条目链接到它指向的子章节节点，写入 `node_ids` /
     `page_range` / `linked_body_title` / `linked_body_page` / `linked_score`
     （与主 `toc.entries[]` 同构）。匹配以「PDF 页码 + 标题」为准，限定在后附章节
     页码范围内，避免误链到主正文的同名章节。
  2. **层级修正**：按 `tree_level = section_level + back_matter_toc_level` 修正子章节
     节点层级（`section_level` 取后附章节节点层级）。原本被 VLM 误判为兄弟节点的
     后附附录（如 附录 B/D/F）会被折入后附章节之下，成为其子节点。
  3. 该步骤在 `correct_levels_by_toc` 之后、`rebalance_tree` 之前执行；无后附目录时
     为 no-op。

### 字段说明

| 字段 | 类型 | 说明 |
|------|------|------|
| `toc.back_matter_toc` | `dict` | 后附章节（条文说明/附录）的目录；无后附目录时不输出 |
| `toc.back_matter_toc.language` | `str` | 该目录的主导语言（如 `zh`） |
| `toc.back_matter_toc.entries[]` | `list[dict]` | 目录条目，字段同 `toc.entries[]`（`title`/`level`/`page`(PDF)/`content_page`(印刷)/`block_id`/`language` 等） |
| `toc.back_matter_toc.entries[].node_ids` | `list[str]` | 该条目指向的后附章节子章节节点 `node_id`（由 `apply_back_matter_toc` 填充） |
| `toc.back_matter_toc.entries[].page_range` | `list[int]` | 该条目覆盖的 PDF 页码区间 `[start, end]` |
| `toc.back_matter_toc.entries[].linked_body_*` | — | `linked_body_title` / `linked_body_page` / `linked_score`，链接到的子章节节点信息 |

### 兼容性

- **主 TOC 不变**：`toc.entries` 与既有 `secondary_toc` 完全不受影响；后附目录条目
  只进 `back_matter_toc`，不并入主目录。
- **API 层**：`toc` 在 `api/models.py` 中为 `Optional[Dict[str, Any]]`，新字段自动
  透传，无需改模型。
- **离线回填**：`scripts/backfill_back_matter_toc.py` 可对既有 `popo_result.json`
  应用同一逻辑（`python3 scripts/backfill_back_matter_toc.py <project_dir> [--dry-run]`）。
- **树结构**：`apply_back_matter_toc` 只调整**后附章节内部**的层级与链接，不触碰主正文
  章节；后附章节的 `node_id` / 内容不变，仅层级与父子关系按目录归一。
- 回归测试：`post_processing/test_back_matter_toc.py`（21 项：单独存储、主 TOC 不污染、
  页码按主目录 offset 规范化、无后附目录时不输出、条目溯源链接、子章节层级修正、
  后附附录折入章节、无后附目录时 no-op）。

---

## 10. 局部目录页与条目四元组（`toc.local_tocs`，设计稿 R23，未实现）

### 背景

多卷本手册在卷/编/**篇**的起始**题注页**上，常同时印一份**本篇局部目录**
（章名 + 作者 + 主审，无页码）。实证：《现代液压气动手册》第 1 卷 p401 为
第 3 篇起始页，双栏列出第 8–16 章署名。此前该页无页型、条目被当作正文
章起始收编进主 TOC，造成三类错误：锚点落在署名页（非章正文起始）、标题
携带作者人名污染匹配、每章出现双重锚点。与 §9 back_matter_toc 同属“第二份
目录”问题家族，但位置在正文内部、面向卷/编/篇节点。

### 设计行为

- **页型识别**：新增确定性签名——题注大标题块 + 同页 ≥2 行
  「第N章…作者/主审…」 + 无正文，判为题注页兼局部目录页。
**旁路存储**：条目存 `toc.local_tocs[]`（可多个，一篇一个），每项带
  确定性 `anchor`（所属卷/编/篇节点 node_id + PDF 页）、`source_pages`、
  分栏 `layout`。不进主 `entries`，不驱动主树（与 secondary/back_matter 同族）。
- **只归属不并树**：即使局部目录条目集是主树子集也不 promote（避免再造署名页
  假锚点）；集合判定只适用于全书级第二个目录（→ `extension_toc`，见
  `docs/toc_tree_pipeline.md` §4.6）。
- **条目四元组**：目录条目结构升级为 number-title-author-page，除 title 外
  全可选；署名从标题剥离进 `author` 字段（价值保留、匹配身份不变），序号
  进 `number` 字段供编号序列比对（兼治「N.」残片锚定 bug）。

### 字段说明

| 字段 | 类型 | 说明 |
|------|------|------|
| `toc.local_tocs` | `list[dict]` | 局部目录，按 anchor 出现顺序排列；无题注页时不输出 |
| `toc.local_tocs[].anchor` | `dict` | 所属节点：`node_id` + `page` + `title`，确定性锤定 |
| `toc.local_tocs[].source_pages` | `list[int]` | 局部目录页 PDF 页码 |
| `toc.local_tocs[].layout` | `dict` | 分栏信息（`columns`/`column_boundary_x`），抽取时按栏 x 分栏、栏内 y 排序 |
| `toc.local_tocs[].entries[]` | `list[dict]` | 条目，四元组结构（`number`/`title`/`author`/`page`，除 title 外可选；署名页无页码则 `page` 缺席） |

### 兼容性

- 主 TOC 与 `secondary_toc`/`back_matter_toc` 不受影响；新字段仅增不改，API 层
  `Optional[Dict]` 自动透传。
- 既有 gold case 零迁移：`number`/`author` 缺席即兼容，匹配身份仍为
  node_id→title 兑底，新字段不参与 level/匹配。
- 评分器暂不读旁路字段；gold 侧先行采用同构 schema 做前向锚定
  （首个实例：`gold/jixie74324-r22` expected `local_tocs`，rev5）。
- 状态：本节为 R23 设计稿；实现后按 §9 惯例补回归测试与排障行。

---

## TOC 顺序对齐通道（编号 ↔ 页码一致性）

**位置**：`get_json_tree._align_toc_order`，在 `align_toc_and_body` 末尾（条款条目
合并、`_correct_mislinked_chapters` 之后）对**完整条目列表**运行，随后按
`_toc_sort_key` 重排并重算 `page_range`。

**不变式**：最终 TOC 自洽——最终顺序下**编号按逻辑序列**、**页码单调不减**，
且两者一致（条目的位置同时与其编号和页码相符），不出现编号/页码不按顺序落定。

两个信号都取**前后序上下文**：

1. **编号上下文**：`numbering` 字段先从标题重新同步（标题为唯一事实来源），
   再对照编号邻居校验：
   - 编号相对前序回退、且在全体编号的值序列中"无处可放"（如 2.2/2.3 之间出现
     1.5）→ 判定为误识别数字，清除并标记 `numbering_invalid`；
   - 顶层编号打破密集章节序列（间隔 ≥ 5）、标题以该数字开头、且
     `level_source != "numbering"`（如第 20 章后出现 "35 kV…"）→ 同上清除；
   - 编号在值序列中合法但列表位置错乱（如 11 列在 12 之后）→ 保留编号，
     由规范序排序修正位置。
2. **页码上下文**：按编号建立规范序（有编号条目按编号元组、无编号条目按页码
   定位且保持相对顺序），再在该顺序下使页码单调不减：
   - 可信锚点（正文可靠链接 `linked_score >= 0.7` / 提升 / 条款条目，页码来自
     正文节点）保留；
   - 锚点页码相对前后邻居为离群值（误链到后附重复标题）→ 降级为估计页码；
   - 非锚点页码钳制到 `[前序页, 后序页]` 区间并标记 `page_estimated`；
   - 无页码（0）条目继承最近邻居页码。

被修正页码的条目清空 `node_ids`（旧 id 对应旧页码，避免错误溯源）。

**兼容性**：已自洽的 TOC 完全不受影响（no-op，不加任何标记）；新字段
`numbering_invalid` / `page_estimated` 为可选，仅在修正时出现。
回归测试：`post_processing/test_toc_order_alignment.py`（34 项）。

---

## 正文标题编号回填（MinerU 页码误判丢编号）

**位置**：`get_json_tree._backfill_body_heading_numbers`，在 `align_toc_and_body`
中 `link_toc_to_body` 之后运行。

**问题**：MinerU 布局分析会把页边的章节号误判为 `page_number` 丢弃——如
Q/GDW 11447 第 30 页左上角的 "10"（与标题"绝缘管型母线"同一行）被当作页码，
正文标题节点只剩"绝缘管型母线"，而从正文树渲染的目录就缺了编号（TOC 页
单独抽取，条目仍是完整的"10 绝缘管型母线"）。

**修复**：当 TOC 条目可靠链接到正文标题（子串匹配 `linked_score >= 0.95`）
且 TOC 标题恰好等于"编号 + 正文标题"（正文标题自身无编号）时，把 TOC 标题
写回正文节点，并同步更新条目的 `linked_body_title`（保证
`_build_toc_level_map` 的"归一化正文标题 → 层级"查表与修复后的节点一致）。
同名重复标题（后附 条文说明 副本）按 `linked_body_page` 定位，只修真实章节。
编号不一致（TOC 10 vs 正文 11）、TOC 无编号、余部不等于正文标题、
低置信链接均不触碰。

回归测试：`post_processing/test_body_heading_number_backfill.py`（18 项，
含 `align_toc_and_body` 端到端与层级映射一致性）。

---

## 节点 ID 统一：`block_ids` 语义对齐 MinerU UUID + `node_id` 改为确定性 uuid5

**变更类型**：**破坏性**（树节点字段改名 + `node_id` 取值规则变更）

**文件路径**：`outputs/trees/<doc_id>.json`（树输出）、API `TreeNode`

> ⚠️ 本条目的字段命名已被下一节「节点 ID 命名修正」取代：
> `block_ids` → `mineru_block_ids`、`popo_block_ids` → `block_index`。
> 此处保留原始记录（commit `5bdb8ee`）。

### 背景

MinerU 为每个 block 分配了全局唯一的 `block_id`（UUID），而树节点此前同时
携带两套 ID：`block_ids`（popo 内部 int 序号）与 `source_block_ids`
（MinerU UUID），命名上 `block_ids` 与 MinerU 的 `block_id` 冲突；
`node_id` 则是随机 `uuid4()`，同一文档两次推理结果不可对齐。

### 变更内容

1. **字段改名**（树节点层）：
   - `source_block_ids` → `block_ids`：节点所包含的 **MinerU block UUID**
     列表（与 MinerU content_list 的 `block_id` 对齐）。
   - 原 int 序号字段 `block_ids` → `popo_block_ids`：popo 推理阶段分配的
     内部 block 序号，保留用于内部挂接 / VLM 校验 / TOC `body_block_ids`。
   - 跨页合并表元素字段同步：`merged_block_ids` → `merged_popo_block_ids`，
     `merged_source_block_ids` → `merged_block_ids`。
   - block 层（inference 输出的 `source_block_id(s)`）与 TOC 条目的
     `source_block_id`（单数）**不变**。
2. **`node_id` 改为确定性 uuid5**：
   `node_id = uuid5(NODE_ID_NAMESPACE, f"{type}:{','.join(block_ids)}")`，
   其中 `NODE_ID_NAMESPACE = uuid5(NAMESPACE_URL,
   "https://narrativeos.dev/popo/node")`（定义于 `get_json_tree.py`）。
   - `type` 前缀避免父表与继承同一 `block_ids` 的子表
     （`table_data` / `table_key_value`）碰撞。
   - 无 `block_ids` 的节点（root、合成节点）回退为
     `uuid5(NODE_ID_NAMESPACE, f"{type}:|{title}:|{page}")`。
   - 树构建完成后由 `finalize_node_ids` 统一重算（text 节点在创建后还会
     累积 block）；残余碰撞按文档顺序以 `#k` 重哈希消歧，保证全树唯一。
   - 同一输入两次推理，`node_id` 完全一致（可跨运行对齐）。

### 新格式示例

```json
{
  "type": "table_data",
  "title": "3.绕组连同套管的直流电阻",
  "popo_block_ids": [8, 10],
  "block_ids": ["mineru-8", "mineru-10"],
  "node_id": "<uuid5>"
}
```

### 兼容性

- **旧产物不兼容**：已持久化的 `popo_result.json` 仍是旧字段名与随机
  `node_id`。下游若按 `node_id` 做跨版本关联会断；TOC 条目内的
  `node_ids` 引用只在同一产物内部自洽。
- `scripts/backfill_toc_trace.py` 已内置旧产物字段迁移
  （`source_block_ids` → `block_ids`、`block_ids` → `popo_block_ids`），
  对旧产物 backfill 时自动升级节点字段（`node_id` 保持原值不动）。
- API `TreeNode`（`api/models.py`）同步更新：`block_ids: List[str]`、
  新增 `popo_block_ids: List[int]`、移除 `source_block_ids`。

回归测试：`post_processing/test_get_json_tree.py`、
`post_processing/test_table_decompose.py`、
`post_processing/test_clause_traceability.py` 等全部回归脚本。

---

## 节点 ID 命名修正：`block_ids` → `mineru_block_ids`、`popo_block_ids` → `block_index`

**变更类型**：**破坏性**（树节点字段再次改名，取值不变）

**文件路径**：`outputs/trees/<doc_id>.json`（树输出）、API `TreeNode`

> ⚠️ 本条目的字段命名已被下一节「MinerU 4.x 切换 + ID 体系定稿」取代：
> `mineru_block_ids` → `block_ids`（`block_index` 保留）。此处保留原始记录。

### 背景

上一条改名把 MinerU UUID 列表命名为 `block_ids`，与 MinerU content_list 的
`block_id` 字段名直接冲突，容易误读为「MinerU 的 block_id 原值」；而
`popo_block_ids` 冗长且与 `block_ids` 仅前缀之差。校验真实产物
（`舆情服务项目`）后发现命名与实际数据语义仍有偏差，故按「来源前缀」原则
再次修正。

### 变更内容

1. **字段改名**（树节点层，取值不变）：
   - `block_ids` → `mineru_block_ids`：节点所包含的 **MinerU block UUID**
     列表（与 MinerU content_list 的 `block_id` 对齐，`mineru_` 前缀标明来源）。
   - `popo_block_ids` → `block_index`：popo 推理阶段分配的内部 block 序号，
     用于内部挂接 / VLM 校验 / TOC `body_block_ids`。
   - 跨页合并表元素字段同步：`merged_popo_block_ids` → `merged_block_index`，
     `merged_block_ids` → `merged_mineru_block_ids`。
   - `node_id` 派生规则不变，仍由 `type` + `mineru_block_ids` 计算，
     因此**同一输入下 `node_id` 与上一条改名后完全一致**。
   - 参考文献条目（`extract_reference_entries_from_blocks` 输出）的
     `block_ids`（popo int 序号）同步改名为 `block_index`。
   - block 层（inference 输出的 `source_block_id(s)`）与 TOC 条目的
     `source_block_id`（单数）、`body_block_ids` **不变**。
   - MinerU **输入**数据（content_list.json 的 `block_id` / `block_ids`
     字段）是上游格式，**不改动**；pipeline 读取处保持原名。

### 新格式示例

```json
{
  "type": "table_data",
  "title": "3.绕组连同套管的直流电阻",
  "block_index": [8, 10],
  "mineru_block_ids": ["mineru-8", "mineru-10"],
  "node_id": "<uuid5>"
}
```

### 兼容性

- 对上一条改名（commit `5bdb8ee`）产出的中间产物同样是破坏性的：
  `scripts/backfill_toc_trace.py` 的迁移逻辑同时兼容**旧产物**
  （`source_block_ids` + `block_ids`）与**中间产物**
  （`block_ids` + `popo_block_ids`），统一迁移到
  `mineru_block_ids` + `block_index`（`node_id` 保持原值不动）。
- API `TreeNode`（`api/models.py`）同步更新：`mineru_block_ids: List[str]`、
  `block_index: List[int]`。

回归测试：`post_processing/test_get_json_tree.py`、
`post_processing/test_table_decompose.py`、
`post_processing/test_clause_traceability.py` 等全部回归脚本。

---

## MinerU 4.x 切换 + ID 体系定稿：`mineru_block_ids` → `block_ids`、TOC 条目 `block_id` → `block_index`

**变更类型**：**破坏性**（输入格式切换 + 树/TOC 字段改名 + `node_id` 哈希输入微调）

**文件路径**：`outputs/trees/<doc_id>.json`（树输出）、`toc.entries[]`、API `TreeNode`

> 完整规范见 `docs/node_block_id_spec.md`（ID 分层、派生公式、改名对照表、验证清单）。

### 背景

1. **MinerU 4.x（docvortex MiddleJson v2.0）** 只产出 `middle_json.json`
   （无 `content_list.json` / `model.json`），且每个 block 自带**原生确定性
   `block_id`（v5 UUID）**。旧管线依赖的 `page:index` 合成伪 ID 与
   content_list 逐行 TOC 路径全部失效。
2. 命名上 `mineru_block_ids` 的 `mineru_` 前缀在直读原生 UUID 后不再必要
   （值就是 MinerU 的 `block_id` 原值）；而 TOC 条目的 int 字段仍叫
   `block_id`，与 MinerU UUID 语义冲突。

### 变更内容

1. **输入切换（MinerU 4.x only，不兼容旧格式）**：
   - `MineruReader` 只认 `middle_json.json`；删除 `_read_model` /
     `_read_content_list` / `_enrich_img_paths` 旧路径
     （`_read_middle` 保留：MonkeyOCR 模型复用）。
   - `source_block_id` 直读原生 `block_id`（v5 UUID）；视觉父块子元素
     无 UUID 时派生 `<parent_block_id>#c<child_idx>`。
   - 读取 `extensions.mineru_page_types` 挂到 block 的 `mineru_page_type`，
     恢复页面类型双源交叉验证的 MinerU 一侧。
   - `inference.py` 删除 `_find_content_list` / `_content_list_to_blocks`
     及 content_list 分支；TOC 条目提取直接跑在归一化块上。
2. **字段改名**：
   - 树节点 `mineru_block_ids` → **`block_ids`**（MinerU block UUID 列表）。
   - 树节点 `block_index`（popo int 序号）**不变**。
   - 合并表桥接字段 `merged_mineru_block_ids` → **`merged_block_ids`**。
   - TOC 条目 int 字段 `block_id` → **`block_index`**；
     提升条目 `parent_id` → **`parent_block_index`**。
   - `LevelDecision`（VLM 层级校正日志）int 字段 `block_id` →
     **`block_index`**。
   - block 层 `source_block_id(s)`、TOC 条目 `source_block_id`（MinerU
     UUID，单数）**不变**。
3. **`node_id` 派生规则微调**（公式不变，哈希输入规范化）：
   哈希输入改为**排序去重**后的 `block_ids` 集，与节点组装顺序解耦：
   `node_id = uuid5(NODE_ID_NAMESPACE, f"{type}:{','.join(sorted(set(block_ids)))}")`。
   注意：与上一版（未排序）相比，**多块节点的 node_id 取值会变化**；
   单块节点不变。

### 新格式示例

```json
{
  "type": "table_data",
  "title": "3.绕组连同套管的直流电阻",
  "block_index": [8, 10],
  "block_ids": ["<mineru-uuid-8>", "<mineru-uuid-10>"],
  "node_id": "<uuid5>"
}
```

TOC 条目：

```json
{
  "title": "4 性能参数",
  "level": 1,
  "page": 12,
  "block_index": 8,
  "source_block_id": "<mineru-uuid-8>",
  "node_ids": ["<uuid5>"]
}
```

### 兼容性

- **旧产物不兼容**：4.x 之前产出的 `popo_result.json` 仍是
  `mineru_block_ids` 字段名与旧 `node_id`；`scripts/backfill_toc_trace.py`
  等旧格式 backfill 脚本已标记 deprecated（仅用于旧产物）。
- API `TreeNode`（`api/models.py`）同步更新：`block_ids: List[str]`。
- `selftest_toc.py` 依赖旧格式数据，已标记 deprecated。

回归测试：`post_processing/` 下全部 30 个回归脚本通过；
MinerU 4.x 真实产物（出版业"十五五"规划，18 页 93 块）端到端验证：
93 个 `source_block_id` 全部为原生 v5 UUID 且可反查 `middle_json.json`，
`mineru_page_type` 正确挂接，`node_id` 确定性/排序无关性/命名空间隔离
全部核对通过。

---

## `source_block_id` → `block_id` 全局统一（MinerU 原生命名回归）

**变更类型**：**破坏性**（block 层 / TOC 条目字段改名）

**文件路径**：`outputs/inference/<model>/<doc_id>.json`（block 层 + TOC 条目）、
`outputs/trees/<doc_id>.json`（TOC 条目透传）

> 完整规范见 `docs/node_block_id_spec.md`（ID 分层铁律 + 改动清单 #15）。

### 背景

上一轮命名修正把 popo 内部 int 序号改名为 `block_index` 后，`block_id`
这个名字已不再与内部 ID 冲突。此前归一化块 / TOC 条目用 `source_block_id`
承载 MinerU 原生 UUID，`source_` 前缀的历史使命（与旧 int `block_id` 消歧）
已完成。统一回 MinerU 原生命名后，**`block_id` 在 popo 全链路中恒等于
`middle_json.json` 的 `block.block_id`（v5 UUID），追溯零映射**。

### 变更内容

1. **block 层**（inference 输出 `blocks[]`）：
   - `source_block_id` → `block_id`（MinerU 原生 v5 UUID，直读透传）
   - `source_block_ids` → `block_ids`（多源块列表，如污染表格切分段）
   - `parent_source_block_id` → `parent_block_id`（caption/footnote 预链接）
2. **TOC 条目**（`toc.entries[]` / `clause_entries[]` /
   `back_matter_toc_entries[]`）：`source_block_id` → `block_id`；
   主 TOC 条目**补齐**该字段产出（此前仅 clause 条目有）。
3. **内部载体**（`label_normalization.py::NormalizedBlock`）：
   - 内部临时 ID 字段 `block_id` → `block_index`（`{doc_id}:{order}`，
     `reassign_block_ids` → `reassign_block_indexes`）
   - `source_block_id(s)` → `block_id(s)`（与原生同名）
   - `_new_source_block_id` → `_new_block_id`、
     `_collect_source_block_ids` → `_collect_block_ids`
4. **污染表格切分**（`split_polluted_table_blocks`）：段块追溯改为优先
   原块原生 UUID（无 UUID 的旧格式源回退内部 id）。

### 新格式示例

```json
// block 层
{"type": "text", "id": 8, "block_id": "<mineru-uuid-8>", ...}

// TOC 条目
{
  "title": "4 性能参数",
  "level": 1,
  "block_index": 8,
  "block_id": "<mineru-uuid-8>",
  "node_ids": ["<uuid5>"]
}
```

### 兼容性

- **旧产物不兼容**：4.x 迁移后产出的 `popo_result.json` 仍是
  `source_block_id` 字段名；读取旧产物需按旧名解析。
- 树节点字段（`block_ids` / `block_index` / `node_id`）**不变**。
- `NormalizedBlock` 为内部数据类，无外部 API 影响。

回归测试：`post_processing/` 下全部 30 个回归脚本通过；
MinerU 4.x 真实产物端到端复验：93/93 块 `block_id` 为原生 v5 UUID
且可反查 `middle_json.json`，旧字段零残留，确定性建树契约（D1–D5）
全部通过。

---

## API 输出格式：`output_format` 三档（json / markdown / both）

**接口**：`POST /process`、`POST /tasks`、`POST /process/json`（FastAPI 服务，
详见 `api/README.md` / `api/README_zh.md`「输出格式」章节）

### 背景

API 此前只返回 JSON 文档树（`ProcessResponse` / `TaskResultResponse`）。
下游常有直接要 Markdown 正文的场景，逐次手工从树渲染不便。本次给所有
处理接口加 `output_format` 字段，服务端直接产出三种形态之一。

### 变更内容

新增请求字段 `output_format`（Form 字段 / JSON 体字段，默认 `json`，
大小写不敏感，非法值返回 400）：

| 取值 | 响应体 | Content-Type |
|------|--------|--------------|
| `json`（默认） | 原 JSON 文档树 + TOC，**与旧行为完全一致** | `application/json` |
| `markdown` | Markdown 文档纯文本 | `text/markdown; charset=utf-8` |
| `both` | ZIP 压缩包，内含 `{doc_id}.json` + `{doc_id}.md` | `application/zip`（`Content-Disposition: attachment; filename="{doc_id}_result.zip"`） |

- ZIP 内 `{doc_id}.json` 即 `json` 模式的完整响应体
  （`doc_id` / `status` / `message` / `tree` / `toc`）
- 异步任务（`POST /tasks`）的格式**提交时确定并落库**
  （`tasks` 表新增 `output_format` 列，旧库 `init_db` 时 `ALTER TABLE`
  自动迁移），`GET /tasks/{task_id}/result` 按该格式返回；
  取结果时不可改格式
- Markdown 在响应侧从已存树**现场渲染**（`api/services/markdown_builder.py::tree_to_markdown`），
  数据库不重复存储 md

### Markdown 渲染规则

| 树节点 | 渲染 |
|--------|------|
| `text` 且 `1 <= level <= 6` 且有真实标题 | ATX 标题（`#`×level + title），content 继续按段落渲染 |
| `text` / `aside_text` 的 `content` | `<\|txt_split\|>` 拆段、`<\|txt_contd\|>` 拼接续段 |
| `table` | 标题加粗（`**title**`）+ `content`（HTML 表格）原样嵌入 |
| `image` | 有 `img_path` → `![title](img_path)`；无路径有标题 → 斜体标题；均无 → 跳过 |
| `page_number` / `header` / `footer` / `page_footnote` | 跳过（布局噪声不进正文） |

连续空行折叠为一行；空树返回空字符串；兼容 `level` 为数字字符串的旧树。

### 兼容性

- **完全向后兼容**：不传 `output_format` 时所有接口行为、响应结构不变；
  旧客户端零感知。
- 树 JSON 结构本身**不变**（本变更只影响 API 响应形态，不影响
  `outputs/build_tree/` 等批处理产物）。
- 旧 SQLite 库自动迁移 `output_format` 列（默认 `'json'`），
  迁移前创建的任务取结果时按 `json` 处理。

回归测试：`api/services/test_markdown_builder.py`（21 项全过，含
`output_cases/trees/6.json` 真实样例树冒烟与 ZIP 内容校验）；
旧库迁移、三模式响应类型、OpenAPI schema 实测验证通过。

---

## 节选文档：PDF 页数少于 OCR 报的页码时，缺失页渲染为空白页

**接口**：所有走推理的入口（`POST /process`、`POST /tasks`、`POST /tasks/folder`、
`POST /process/json`）；实现在 `post_processing/inference.py`

### 背景

OCR 输出里的 `page` 是**原书**的页码，而上传的 PDF 可能只是其中一部分（一份年鉴抽了
38 页，OCR 却报了 1-218 页）。此前视觉通道按页码取图，`doc[page_num - 1]` 直接抛
`IndexError: page 38 not in document`，整份文档失败。但结构是从文本建的，而文本是全的
——这个失败没有必要。

### 变更内容

- 取不到图的页不再抛错：改成一张**写着页码的空白页**，尺寸取该 PDF 里已有页的尺寸
  （于是 peak 量化把它当整页大小算）——与「JSON 任务未带 PDF」时同一个答案。
- 每份文档第一次发生时记一条 worker 日志：

  ```text
  [pages] the OCR names pages 39-218 that are not in this PDF - 179 page(s) rendered as
          blank pages carrying their number; the visual pass sees the text of those pages only
  ```

- 完成的进度行加一句短摘要（`GET /tasks/{task_id}` 的 `progress` 与 `/monitor` 都读这里）：

  ```text
  [100%] Processing completed (218 pages) · 179 page(s) not in this PDF (39-218)
  ```

- 缺失页集合每份文档开始时清空，不会串到下一份。

### 影响

- 树的结构与产出文件的格式**不变**；变的只是这些页在视觉通道里看到的是空白页。若某一页
  的真实内容要靠图才能定（整页是图表之类），那一页的视觉判断会偏保守。
- 若节选本身就是按节选的页做的 OCR，把对应页的 PDF 一起上传即可，页码就对上了。

### 兼容性

- 页数对得上的文档**逐字节不变**，一条日志也不会多。
- 以前会失败（`page N not in document`）的节选文档现在会完成 ——这是唯一的差异。

回归测试：`api/services/test_partial_document_pages.py`（越界页不抛错、真实页仍走原路、
计数与摘要格式、混合 chunk 拼接等）；真实年鉴（OCR 218 页 / PDF 38 页）端到跑通，
888 节点，产物约 2 MB。

---

## 产物自包含与 EPUB：`embed_images` / `output_epub`（均默认关）

**接口**：`POST /process`、`POST /tasks`、`POST /tasks/folder`（Form 字段）、
`POST /process/json`（JSON 体字段）；取结果 `GET /tasks/{task_id}/result`（`format=epub`）；
实现在 `api/services/image_archiver.py` 与 `api/services/epub_builder.py`

### 背景

`output_format` 三档之后，产物依旧只有树 JSON 与 Markdown：图片仍是 MinerU 输出目录里的
相对路径 `images/<name>`，离开那个目录就打不开；而想把一份文档直接丢给阅读器，还需要一个
通用格式。本次加两个开关（均默认关）与第四档 `output_format=epub`。

### `embed_images`（默认 `false`）

- 把树引用到的图片（`img_path`，去重、保留首次出现顺序）从 MinerU 输出目录**复制**进产物目录
  （树 JSON 旁边）并**保持相对路径不变** ——树与 Markdown 里的 `images/...` 引用原样有效，
  产物从此自包含（也是 EPUB 不依赖 MinerU 目录的前提）。
- 开启时 `both` 的 ZIP 里多出 `images/…`。
- 复制不到的（源文件不在、路径越界）**不是错误**：只计数，进结果的 `images_missing`
  （`missing` + `rejected`），任务照常完成。

### `output_epub`（默认 `false`）

- 在产物目录里多渲染一个 EPUB 3 包 `{doc_id}.epub`：`mimetype`（stored、第一个 entry）、
  `META-INF/container.xml`、`OEBPS/content.opf`、`OEBPS/nav.xhtml` 与一份
  `OEBPS/toc.ncx`（给只认 EPUB 2 的阅读器），**每个一级小节一个 XHTML**，引用到的图片嵌进
  `OEBPS/images/` —— 包自身完整，建完不再碰 MinerU 目录。封面与目录见下一节
  （`OEBPS/cover.xhtml` / `OEBPS/cover-image.svg`，`nav.xhtml` 在 spine 里）。
- 渲染规则与 `markdown_builder` **同源**（共用 `_SKIP_TYPES` / `_heading_level` /
  `_is_real_title` / `_content_to_paragraphs`）：标题→h1..h6、`<|txt_split|>` 拆段、
  表格 HTML 原样嵌入、`image` 取 `img_path`、`page_number` / `header` / `footer` 等噪声跳过。
- 图片优先取 `embed_images` 归档的那份，没有就直取 MinerU 目录；解析不到的引用就地跳过并
  计入 `images_missing`，不致命。
- 每次渲染说一句：`[worker] epub: N chapters, T toc entries, cover <path|generated>, M images embedded, K missing`。
- `output_format=epub` **隐含**开启它，不必再传 `output_epub=true`。

### 第四档 `output_format=epub`

| 取值 | 响应体 | Content-Type |
|------|--------|--------------|
| `epub` | 渲染好的 EPUB 包 | `application/epub+zip`（`Content-Disposition: attachment; filename="{doc_id}.epub"`） |
| `both` | ZIP，内含 `{doc_id}.json` + `{doc_id}.md`（+ `images/`、`{doc_id}.epub`） | `application/zip` |

异步任务依旧**提交时定格式并落库**；取结果时 `?format=epub` 可临时改渲染形态，但不能决
定当初有没有归档图片 —— 这一份没渲染过 EPUB（或产物已不在）则
`409 EPUB was not generated for this task; submit it with output_epub=true (or output_format=epub)`。

### 产物活多久（谁能取到 EPUB）

那条 409 背地里是“产物已经不在了”，而它在不在**取决于从哪个入口提交的**：

| 入口 | 产物目录 | 之后还能取到 `{doc_id}.epub` / `images/` 吗 |
|------|----------|--------------------------------------|
| `POST /process/json`（同步） | `{temp}/{task_id}/tree` | **不能**：端点在 `finally` 里 `rmtree(work_dir)`，归档与 EPUB 只存在于当次响应 |
| `POST /process`（同步，ZIP） | `{temp}/{task_id}/extracted/tree` | 同上 |
| `POST /tasks`（异步，ZIP） | `{temp}/{task_id}/extracted/tree` | 能，到 `POPO_TASK_TTL`（默认 86400s）为止 —— 到期由 worker 的 `cleanup_old_work_dirs()` 收回（在跑的任务从不被碰） |
| `POST /tasks/folder`（异步，MinerU 目录） | 该目录旁的 `tree/` | 能，随时；它不在 temp 里，不被 TTL 收回（但 `embed_images` 的副本也在那里） |

所以：“先同步跑一下看看”，EPUB 就看那一次响应里的（`both` 的 ZIP或 `epub` 的响应体）；
要一份任务反复取（下载按钮、给阅读器），走 `POST /tasks` 或 `POST /tasks/folder`。
JSON 来源本身也没有本地 MinerU 目录，图片引用只会记为 missing，EPUB 不含图。

### 数据库

`tasks` 表新增两列 `embed_images` / `output_epub`（`INTEGER DEFAULT 0`），旧库 `init_db` 时
`ALTER TABLE` 自动迁移；与 `output_format` 一样提交时确定，任务生命周期内不再变。

### 兼容性

- **完全向后兼容**：两个开关默认 `false`，不传时产物与响应逐字节不变。
- 图片是**复制**不是移动，MinerU 输出目录不受影响；EPUB 是新增文件，不改树 JSON / Markdown
  的任何字节。
- 旧库自动迁移，旧任务读出来为 0（即旧行为）。
- 前端已接：提交表单两个勾选框，结果预览有 EPUB 下载按钮（见 `web/README.md`）。

回归测试与实测：`api/services/test_epub_builder.py` + `api/services/test_image_archiver.py`（共 18 项）：
包结构与 `mimetype` 居于首位、各 XML 部分良构、标题/拆段/噪声跳过、TOC 锚点与标题一一对应、
图片嵌入与引用、缺图跳过并上报、表格 HTML 嵌入、空树仍是合法包、ZIP 内含 EPUB；以及
图片路径收集去重、按相对路径复制、**拒绝绝对与穿越路径**、无源目录时全报 missing、子目录
图片、ZIP 内含图片 / 不开关时 ZIP 不变。

上表是实跑验的：folder 来源（`/tasks/folder` + `embed_images=true` + `output_epub=true`）的产物为
`<MinerU 目录>/tree/{doc_id}.epub`、`{doc_id}.json`、`images/`，`?format=epub` 回
`application/epub+zip`，包内为 `mimetype` / `META-INF/container.xml` / `OEBPS/content.opf` /
`OEBPS/nav.xhtml` / `OEBPS/toc.ncx` / `OEBPS/chapter-1.xhtml` 加 2 张内嵌图片；异步 ZIP 同样 200，
产物在 `{temp}/{task_id}/extracted/tree/`；同步 `/process/json` 的 `both` ZIP 里含 `{doc_id}.epub`，
但事后再取就是 409 —— 它的工作目录已随响应一起删了。

## 产物里的 Markdown：`tree/markdown.md`（始终生成）

### 动机

MinerU 自己的输出目录里就带一份 `markdown.md`（扁平、按 OCR 版式排布）。Popo 侧此前只有
`output_format=markdown` 现渲染的响应体与 `both` ZIP 里的 `{doc_id}.md`，**产物目录里那份
Markdown 一直不存在** —— 拿着 `popo_result.json` 的人看不到重新结构化之后的层级。

现在树构建阶段顺手把它写出来，与树 JSON 同目录同名（对齐 MinerU 的命名）：

```
<产物目录>/
├── {doc_id}.json      ← 树 + TOC（原有）
├── markdown.md        ← 新增：按重排后的层级渲染
└── images/            ← 仅 embed_images=true 时
```

### 以什么为准

渲染只认树：`markdown_builder.tree_to_markdown()` 走节点 `level`（1–6 → `#`…`######`）、
`title`、`content`（`<|txt_split|>` 断段、`<|txt_contd|>` 合并），`page_number` / `header` /
`footer` / `page_footnote` 跳过。也就是说标题落在**重排后的那一级**，不是 OCR 原始 Markdown
的那一级；与 `output_format=markdown` 的响应体逐字节相同，两条路不会给出不同结果。

### 字段说明

任务结果新增一个键（与 `epub_path` 同一类）：

| 字段 | 类型 | 说明 |
|------|------|------|
| `markdown_path` | `str` | 产物目录里 `markdown.md` 的绝对路径；树为空时也写出（空文件），故始终有值 |

### 离线补生成

早于本变更的产物、或被回填脚本（`split_clauses.py` / `backfill_back_matter_toc.py`）改过的产物，
用 `scripts/export_markdown.py` 就地补一份，不必重跑推理：

```bash
python3 scripts/export_markdown.py ~/.TraceView/<project>            # 写 popo/markdown.md
python3 scripts/export_markdown.py <path/to/popo_result.json>        # 写在 JSON 同目录
python3 scripts/export_markdown.py <path/to/popo_result.json> --stdout
python3 scripts/export_markdown.py <path/to/popo_result.json> --output /tmp/doc.md --dry-run
```

它接受四种形态：TraceView 项目目录、`popo_result.json`、`{"result": {...}}` 包一层的旧文件、
以及 `build_tree` 写的树文件；只读 JSON，不碰模型。重复跑是幂等的（每次整份重写）。

### 兼容性

- **向后兼容**：只是在产物目录多写一个文件，树 JSON / `{doc_id}.md` / EPUB 的字节都不变；
  不新增开关，也无从关闭 —— 产物从此始终带 Markdown。
- 写在**产物目录**（folder 来源是 MinerU 目录旁的 `tree/`），MinerU 自带的 `markdown.md` 不受影响。
- `markdown_path` 是新增键，旧客户端读不到也不受影响；temp 里的产物照旧随 TTL / 同步端点的
  `rmtree` 一起消失，能长期取到的只有 folder 来源那份。

回归测试：`api/services/test_tree_builder_markdown.py`（4 项：与树 JSON 同目录、内容与树一致、
`build_tree_from_file` 也回报路径、空树仍出文件）、`api/services/test_markdown_builder.py` 的
`TestArtifactMarkdown`（8 项：四种形态取树、无树返回 `None`、建父目录、幂等、空树写空文件）、
`scripts/test_export_markdown.py`（10 项：项目目录 / 直接文件 / 树文件、`--output` / `--stdout` /
`--dry-run`、幂等、**降级后的标题按新层级渲染**、缺文件与无树的报错）。

## EPUB 补上封面与目录：`api/services/epub_builder.py`

### 问题

`{doc_id}.epub` 在阅读器里**没有封面、目录也是空的**。三处原因，都不在渲染正文的代码里：

| 症状 | 原因 |
|------|------|
| 没有封面 | 包里根本没有封面页与封面图：spine 从 `chapter-1.xhtml` 起，manifest 里也没有任何带 `properties="cover-image"` 的条目，阅读器无从取封面 |
| 目录是空的 | `nav.xhtml` 只在 manifest 里、**不在 spine 里**。EPUB 3 允许这样，但多数阅读器（含手机自带的那几个）只列 spine 里的导航文档 |
| 目录是平的 | `nav.xhtml` 与 `toc.ncx` 把 h1..h6 拉平成一个列表，靠 `margin-left` 假装层级；阅读器读的是结构不是样式，于是只显示一层 |

另外两处顺带修掉的规范问题：`dc:title` 取的是 `doc_id`（文件名）而不是文档标题；`xml:lang`
恒为 `en`，中文书被阅读器按拉丁字体排版。

### 封面

封面**先判断、再兜底**，判断用的是 MinerU 的 page 类型标注（`inference.py` 读每块的
`mineru_page_type` → 映射成 Popo 类型 → TOC 交叉校验 → 写回 `block["page_type"]`）：

| 判断 | 依据 | 结果 |
|------|------|------|
| 封面页上的图 | inference 的 block 落在 `page_type == "cover"` 的页（含 `mineru_page_type_secondary` 为 cover 的混合页），且占页面积 ≥ 0.35 | 直接用它当封面 |
| 树里的封面页图 | 树里某个 `image` 节点落在 `toc.page_types` 标为 `cover` 的页，占页面积 ≥ 0.35 | 直接用它当封面（不复制第二份，原图条上加 `properties="cover-image"`） |
| 首页是整页扫描 | 没有任何 `cover` 标注时，第 1 页上占页面积 ≥ 0.6 的图 | 用它当封面 |
| 都不成立 | 首页只有 logo、示意图（论文首页那种） | 用书名**现生成**的标题页封面（`OEBPS/cover-image.svg`） |

第一行为什么是必需的：建树时 `add_special_elements` 会把 `page_type` 属于
`cover`/`half_title`/`copyright`/`toc` 的视觉元素**整批跳过**（`get_json_tree.py:2905`），封面页上的图
根本进不了树——只问树，MinerU 这条标注等于白读。所以 Worker 从 inference 的 blocks 上取封面图
（`pick_cover_from_blocks`），作为 `cover_src_hint` 传给 `build_epub`；这张图不被正文引用，会单独
打包进 `OEBPS/images/`，取不到时不算 `images_missing`（正文本来就没引用它）。

判断宁可保守：拿错封面比没封面更糟，所以宁可用生成的标题页。`bbox` 归一化坐标缺失或不是
0..1（认不出占页比例）时按“判不出来”处理，不猜。

- `OEBPS/cover.xhtml`：**spine 的第一项**，整页只有封面图（`html, body { margin: 0 }`），带
  `epub:type="cover"`；`<meta name="cover" content="…"/>`（EPUB 2 写法）指向那张封面图条目。
- 生成的封面是 1200×1600 的 SVG（纯 stdlib，不引外部字体与图片）：标题按 CJK/拉丁的字宽分别
  折行（拉丁整词、中日韩逐字），最多 8 行、超出加省略号。
- 标题取值：显式 `title` → 树里第一个一级标题 → `doc_id` → `"Document"`。`dc:title`、封面、
  `<docTitle>` 从此是同一个书名，不再是一个文件名。

### 目录

- `<itemref idref="nav" linear="no"/>` 进 spine（排在封面之后、正文之前）：`linear="no"`
  表示它是导航页、不参与顺序阅读。
- `nav.xhtml` 与 `toc.ncx` 都按 `level` **嵌套**生成：`<ol>` 套 `<ol>`、`<navPoint>` 套
  `<navPoint>`，`playOrder` 按嵌套后的遍历顺序编号，`dtb:depth` 报实际层数（不再恒为 6）。
- 一个字标题都没有的文档也必须有目录：`<nav><ol>` 与 `<navMap>` 为空是**不合法**的，
  所以补一条指向 `chapter-1.xhtml#top` 的条目（每个章节文件现在都带 `id="top"`）。
- 补 `<guide>` 的 `cover` / `toc` 两条引用，给还按 EPUB 2 找路的老阅读器兜底。
- `dc:date` 补上；`xml:lang` 由正文文字判定（中日韩字符过半 → `zh-CN`，否则 `en`），
  目录页标题随语言取「目录」/「Table of Contents」。显式传 `lang` 仍然优先。

### 兼容性

- **向后兼容**：`build_epub` 的签名只是把 `lang` 的默认值从 `"en"` 放宽为 `None`（判定）并新增
  可选的 `page_types` / `cover_src_hint`（Worker 传 `toc.page_types` 与从 inference blocks 判出的
  封面图），返回值多 `toc_entries` 与 `cover` 两个键；已有的 `chapters` / `images_embedded` /
  `images_missing` 不变。新增公开函数 `pick_cover_from_blocks(blocks, page_types)`。
- 包内多出 `OEBPS/cover.xhtml`（以及没有自带封面图时的 `OEBPS/cover-image.svg`）；用文档自己的
  封面图时不新增 entry，只在该图条上加 `properties="cover-image"`。章节文件的划分与锚点编号
  （`h1..hN`）一字未改；`toc_entries` 与原先的条目数一致。
- 不新增开关：`output_epub` / `output_format=epub` 的语义不变。

回归测试：`api/services/test_epub_builder.py`（27 项，原 9 项 + 新增 18 项）。新增部分分三组：
`TestCover`（封面页与封面图都在包里且是合法 XML、`properties="cover-image"` 与
`<meta name="cover">`、封面排 spine 第一项、封面与 `dc:title` 用树里的一级标题、
超长标题折行不越界、中文标题逐字折行）、`TestCoverJudgement`（封面页上的图当封面且不复制第二份、
无标签时整页首页图当封面、首页小图**不**当封面、封面页上的非整页图当封面、图取不到时退回生成页、
非归一化 bbox 不猜、**blocks 上的 `page_type` 标注当封面（树里没有这张图）**、混合页的
secondary cover 也算、非封面页的图与非归一化 bbox 不猜、取不到的 hint 不记进 `images_missing`）
与 `TestTableOfContents`（`nav` 在 spine 里、`nav.xhtml` / `toc.ncx` 按层级
嵌套且 `dtb:depth` 是实际层数、无标题文档也有非空目录且 `#top` 可解析、按正文判定 `zh-CN` 且
显式 `lang` 优先）。

---

## TOC 定级一致性修复（2026-11）

三处修复，均影响输出：

1. **S3 降级信号落地**（`vlm_validation.py`）：裸标准号标题（如
   `Q/GDW 11651.1`）此前只被记进 `vlm_decisions` 却仍留在树里当标题；现在
   `validate_title_levels` 会把它**降级为正文**——标题文本并入节点
   `content`（`<|txt_split|>` 分隔）、`title` 清空、`level=-1`。
2. **level 尺度统一为 1-based**（`page_type_detect.py`）：
   `_infer_level_from_title` 原返回 3–7 尺度（篇=3…`X.`=7），与
   scheme/spatial/context/VLM 各路径的 1-based 尺度混用，会漏进
   `toc.entries[].level` 与级别修正映射。现委托 `_toc_level_fallback`
   （篇=1、章=2、`X.X`=3、`X.X.X`=4、`X.`=2、无编号=1），两条兜底路径合一。
3. **`_build_toc_level_map` 的 min-shift 安全网收紧**（`get_json_tree.py`）：
   仅在顶层编号族**未确认**时才平移；顶层族已确认而 min>1 说明一级条目
   链接失败，平移会把整表错误上提一级。

另：`fuse_signals` 不再把 toc/numbering 同源一致记为 "confirmed by"
（TOC 条目的 level 多由编号启发式派生，非独立确认），VLM 精度统计不再虚高。

回归测试：`test_vlm_validation.py`（33 项，新增降级落地与同源确认 2 项）、
`test_page_type_detect.py`（56 项，`_infer_level_from_title` 尺度断言更新为
1-based）；其余 16 个 TOC 回归脚本全部通过。

---

## MinerU 4.x 目录页行结构保留（2026-11）

MinerU 4.x `middle_json.json` 的目录页是**单个 `index` 块**（每行目录是一个嵌套
child）。此前 reader 展平时用空格连接 children，且 `normalize_text` 会把换行折叠成
空格——整页目录被压成一行，`extract_toc_entries_from_blocks` 的按行拆分失效，一个
目录页块只产出 1 条 entry，且 `TOC_LINE_PATTERN` 在粘连文本上跨条目匹配，产出
“上一条页码 + 下一条标题”的污染标题（如 `152 二、出版市场细分的依据与标准`），
目录页信息几乎全部丢失、只能靠正文标题 supplement 补齐。

- `label_normalization.py`：`_new_block_text` 对 `index` 块改用 `\n` 连接 children
  （`list` 保持空格连接不变）；新增 `normalize_multiline_text`（逐行 normalize、
  保留换行），`make_block` 增加 `multiline` 参数，仅 `index` 块使用。
- 下游 `extract_toc_entries_from_blocks` 的多行拆分/跨块续行逻辑复用既有路径，
  popo prompt 解析按 `\n<|id|>` 切分不受块内换行影响。
- 效果（出版学基础教程-合稿3.0 实测）：目录页 original 条目 4 → 48，污染标题清零；
  旧格式（content_list）路径行为不变。

回归测试：`test_label_normalization.py`（38 项，新增 index 行结构 8 项）。

---

## 目录页中文序数行收录（2026-11）

行结构修复后，目录页的 `一、` `二、` 中文序数行仍会被丢弃：编号基础设施
（`_GENERIC_NUMBERING_RE`、`_numbering_family` 的 `cnnum` 族、scheme 定级）早已认识
`一、`，但**行识别**两处没有接入——`TOC_LINE_PATTERN` 的前缀备选无中文序数，
`_is_toc_title_line` 也无对应分支，这类行落入无编号兜底后被拒。

- `TOC_LINE_PATTERN`：新增 `[一二三四五六七八九十]+[、．]` 前缀备选（置于裸数字
  备选之前，与 `_GENERIC_NUMBERING_RE` 对齐）。
- `_is_toc_title_line`：新增中文序数分支（要求前缀后必须有标题文字，裸 `一、`
  碎片不算）；杂志式“2-3 字短标题/城市名”分支同步排除纯编号碎片。
- `_is_new_toc_line` 经由 `_is_toc_title_line` 自动受益：换行拆开的序数行不再被
  误当上一条目续行吸收；定级由既有 scheme discovery 完成（章/节/一、 → 1/2/3）。
- 效果（出版学基础教程-合稿3.0 实测）：original 条目 48 → 173，level 分布
  {1:5, 2:43, 3:125}，与 章/节/一、 结构一致；污染 0。
- `（一）` 括注式中文序数同步接入（下一节）。

回归测试：`test_page_type_detect.py`（64 项，新增中文序数 8 项）。

---

## 目录页括注式中文序数收录（2026-11）

`（一）` 与 `一、` 同理：`_numbering_family` 的 `paren` 兜底分类早已覆盖，缺的仍是
行识别与编号正则。

- `_GENERIC_NUMBERING_RE`：新增 `[（(][一二三四五六七八九十]+[）)]` 备选；
  `_structure_signature` 括注族新增 `p:c` 签名，与 `p:n`（（1））区分，避免两种
  括注被 scheme 归为同一族。
- `TOC_LINE_PATTERN` / `_is_toc_title_line`：同步新增括注中文序数备选/分支
  （同样要求前缀后有标题文字）；杂志式碎片排除同步覆盖裸 `（一）`。
- 定级仍由 scheme discovery 完成：章/节/一、/（一） → 1/2/3/4（合成 4 级目录
  实测层级顺序正确）。
- 《合稿3.0》无括注行，提取结果不变（173 条、污染 0），确认零扰动。

回归测试：`test_page_type_detect.py`（70 项，新增括注序数 6 项，含 4 级定级顺序）。

---

## 页面附属节点双写：`supplements` 顶层数组（2026-11）

页眉/页脚/页码/脚注（`header` / `footer` / `page_number` / `page_footnote` 等
supplement 类型）挂在树根 children 下，在《威海市志·卷一》这类扫描志书里占根
children 的 82%（774/943），下游每个消费者（Markdown 导出、知识平台推送、
Caly 章节切分）都要各自过滤一遍。

- `get_json_tree.tree_build.build_tree_from_raw`：新增顶层 `supplements` 数组，
  按文档顺序平铺全部 supplement 节点（含 `page`/`bbox`/`content`/`block_index`）。
- **双写、不迁移**：这些节点仍保留在 `tree.children` 原位，现有消费方零改动；
  需要过滤噪音的消费方改读 `result.supplements`（同一节点对象，序列化两份）。
- `api/services/tree_builder.build_tree` 与 `api/services/worker` 透传：
  `popo_result.json` 的 `result` 中出现 `supplements`（旧任务无此字段，读方按
  `get("supplements", [])` 兜底）。

回归测试：`test_get_json_tree.py`（新增 `test_supplements_double_written`，
断言双写两侧同源不漂移）。

---

## TOC 垃圾清洗：年份表格行 run 规则（2026-11）

扫描志书的年度数据表（情况表/一览表）年份行被 TOC 提取误收为条目：
《威海市志·卷一》300 条目录里一大半是 `1949 年`、`1950 年` … 这种表格行标签。
单条裸年份可能是大事记的真标题，`_is_garbage_toc_entry` 的裸编号保护
（`\d+\s+\S`）也会放行它们，故清洗在 **run 级别** 判定。

- `get_json_tree.toc_linking._find_year_table_row_runs`：连续的未链接、
  source=original 的候选标题（裸年份 `\d{3,4}年`，或夹在中间的年份区间表题
  `1953—1955 年…一览表`），若相邻页码差 ≤1 且连续段 ≥5 条，判为同一张表的
  年份列，整段剔除；页码稀疏推进（大事记式 chronology）或已链接条目断开 run。
- `_clean_garbage_toc_entries` 应用该规则，日志新增
  `[TOC Clean] Removed N year-table-row entries`。

回归测试：`test_toc_garbage_clean.py`（新增 8 项：密集年份 run 剔除、短 run
保留、稀疏年份（大事记）保留、已链接保留、表题夹断续 run、章节标题断开处两侧
保留、promoted 条目不受影响）。

已知边界（2026-11 用《威海市志·卷一》存量产物验证）：该产物里的年份条目
`linked_score=1.0` —— TOC 年份行与正文里同样被误判为 title 的表格年份行互相
匹配上了，按上面的安全边界（保护大事记）这些已链接条目不会被本规则删除。
它们需要正文侧修复（表格行不应被判为 title block）或页码切片偏移修复后才能
被链路整体消解；本规则只拦截未链接的表格行。

---

## TOC 切片过滤：全书目录的越界条目（2026-11）

多卷书只切了其中一卷时，切片里的目录页往往是**全书**目录：《威海市志·卷一》
切片物理页 4–827，目录页（物理 68–118）却列到印刷页 3212。其它卷的条目在本
切片内永远链接不到正文节点，却参与 offset 统计、定级修正和 promote 信号，
最终作为幽灵条目混入结果 TOC（如 `第一章 综述` content_page=958、
`第十一章 …` content_page=1611）。

- `get_json_tree.toc_align._filter_out_of_slice_entries`：在
  `align_toc_and_body` 的页码规范化之后、节点分配之前，剔除页码明显落在本
  PDF 之外的**未链接原始条目**。删除要求 offset 归一化后的 `page` 与原始
  `content_page` **双双**越出正文节点 location 覆盖的物理页范围 ±10 页，
  全局 offset 估错也不会误删片内条目；页码缺失/解析失败（0 或非法）判为
  无法判断，保留。
- **安全边界**：已可靠链接（`linked_score ≥ 0.7` 且有 `linked_body_page`）的
  条目永不删除（链接即证明正文存在，错链由 `_correct_mislinked_chapters`
  处理）；promote/supplement 条目来自正文本身，天然在片内，不参与过滤。
- `toc_data["metadata"]["slice_page_range"]` 新增字段：正文覆盖的物理页
  `[min, max]`（无 location 页信息时为 `null`），下游可据此感知切片边界。
- 日志：`[TOC Slice] Removed N out-of-slice entries (slice pages ...)`。

回归测试：`test_toc_out_of_slice_regression.py`（12 项：页范围提取、删除判定
矩阵（双越界删/单轴越界留/页码缺失留/链接与 promoted 保护）、全书目录端到端
剔除、offset=0 文档端到端剔除、`slice_page_range` 元数据）。

## R22 · jiaoduitong rev2 裁决落盘（C4/C5/C7/C8，2026-11-27）

并集原则用户裁决：**目录页与正文是两份互补的条目清单，谁漏了另一侧补谁，
补入方证据充分即保留**。gold 由 36 条扩到 **72 条**（rev2，source=user）：

- **C4**：9 条四段号 L3→L4（4.2.1.1/.2、4.2.2.1、4.2.3.1–.3、5.2.2.7–.9）。
  证据：目录页 61 行原文对**全部**四段号一律标 L4，与候选中已对的
  5.2.3.1/5.2.4.4–.7 同制；目录行标注自身仅 4.3 一处孤立错标（候选 L2 正确）。
- **C5**：6 个 x.y.z 中间节点从正文补入 L3（4.2.1@8/4.2.2@12/4.2.3@14/
  5.2.1@22/5.2.2@24/5.2.4@25），均为正文独立标题行但是 `text` 块——
  被 title 型标题检测漏掉（同页 5.2.3/5.2.5 是 `title` 块故被捡到）。
- **C7**（研究新发现）：目录页共 61 行、管线只收 36 行。28 条缺口
  （5.2.1.1–.14、5.2.2.3–.6、5.2.3.2–.6、5.2.4.1–.3、5.2.5.1 共 27 条 L4 叶
  集中在 p22–25，另 x.y 条目 5.9 漏报反馈@p32）：目录解析层有行、
  **目录页→树**一步丢失，属 74324 同族缺陷；28 条均在正文行首独立行
  交叉验证实存，按并集原则入 gold。
- **C8**：5.2.2.1 重要讲话引用/5.2.2.2 姓名和职务信息 @p24——藏在目录页
  p3 并块里被行解析吞掉（toc.entries 也没有），正文侧独立实锤入 gold。

结构指标：level_jump_violations 0、max_depth 4、l1_share 0.069；单 case
coverage 0.50（matched 36/72，缺口全部是管线侧 C7/C8 丢条目）、level_accuracy
0.75 趋势。**门禁语义钉错**：`aggregate.coverage` 是逐 case 均值非池化——
approved 该 case 会把聚合拉到 (0.999+0.5)/2≈0.75，故 manifest 回
**candidate**：gold 忠实存盘、不进 R22 门禁，列入 **R23 增益基线**（与 74324
rev6 同批），R23 修复目录页→树丢条目与 text 块标题检测后 coverage ≥0.95
再 approve。R23 待办据此追加：目录页→树条目完整性（p22–25 区段与末页
行）、text 块正文标题行识别、目录页并块行拆分。
R22 门禁继续由 74324 保持绿（gold_cases=1，coverage 0.999，gate passed）。




## R22 · gb50150 rev2 裁决落盘（C1-C6，2026-11-27）

- **C1 删除说明区 162 项**（idx266-427，条文说明 p102-107 与修订说明区非正文
  目录，428→266）。12.0.1x 重复由 159/162 标题修正自然解决；交接记录的
  109/123"重复"经实测为第 8/9 章 opener 级条目（8.0.1/9.0.1，p13/p15 正文
  整行实存），**不删**。修订说明 p104 按并集原则保留为 L1。
- **C2 正文整行证据补入 10 项**（目录页仅章名、条文在正文行首独立行，并集
  原则）：10.0.6 p45、12.0.15 p54、14.0.1 p57、15.0.6 p61、17.0.8 p66、
  18.0.3 p67、19.0.5 p72、G.0.1/.2/.3 p96。其中 10.0.6/17.0.8/19.0.5 的
  破空格整行位于 **table_footnote** 块（p45/p66/p72）——type 过滤漏检的根因；
  18.0.3 在 p67 段中整行（行首并入段落），拆分规则记 R23。7.0.6/19.0.4
  正文仅存"表 x.y.z"交叉引用、无条行，**不补**（表引用型条文识别记 R23）。
- **C3 层级修正 28**：228/233 L1→L2；19/163 →L3；229-232/234-239 L2→L3；
  59/60/175-178/195-198 L4→L3；262-265 正文尾部能力件 →L1。修正后
  level_jump_violations 0、max_depth 3。
- **C4 标题修正**：8 个破空格章 opener 按目录页归一（新发现第 7 个 opener
  245 "2 6 低 压 电 器"→"26 低压电器"；19 章正文树 SF6 为 LaTeX 标记，按章
  号锚定）；12 个破空格条号压缩；12.0.10/12.0.13 错误截断标题按 p53-54 正文
  整行修正；23.0.1/24.0.1 截断补全；修订说明去空格。
- **C5 page 修正 3**：idx11 None→13（正文交叉引用）；159/162 52→53。
- **C6 LD 形状扩展**：title/page 修正采用 old==new + title/title_old/
  page/page_old + reason 键（74324 rev4/rev5 add/remove 形状之上的新扩展）。
- 结果：expected 428→**276**，revisions rev2。单 case coverage **0.9638**
  ≥0.95 → manifest **approved**。R22 门禁 gold_cases=2（74324 0.999 +
  gb50150 0.9638），聚合 coverage **0.9814**，gate **passed**。测试 40
  passed。


## R22 · jixie77552 rev2 裁决落盘（并集原则，C1-C7，2026-11-27）

- **C1 并集 ADD 目录缺项 273**（assign 主表，并集原则：目录页与正文互补，
  证据充分都保留）：目录页行缺失/截断的编号标题以正文证据补入。页码修正 3：
  6.2→107、18.5→936、21.4.6→1079（正文表格标题全文；目录 p13 行末截断）。
- **C2 章 opener ADD 23**：第N章 L1 条目，页码=TOC 点线值+14 偏移，标题取
  TOC；TOC 点线可能仅单个"…"，解析须 `[.。.…·]+` 才不误抓附录 B 的 1154。
- **C3 附录 ADD 4**：附录 A-D L1。A 页码同样点线；B p1168 **正文单源**（目
  录缺行）；C 1154、D 1157。
- **C4 两栏断行截断改写 8**：10.1/10.4/11.1/12.1/13.1/15.10/16.4/17.7 由截
  断 L1 改写为 L2+补编号，不再 ADD（assign 行存在 19.10.1/6.12.1 型粘连污
  染，编号 key 用 parts tuple 防 10.1/1.0.1 碰撞）。
- **C5 层级重编**：want=**len(parts)**（x.y→L2、x.y.z→L3、x.y.w→L4）；列表
  型 odd 34 条=page 序最近前置编号标题+1；"参考 文 献" p1173 保留 L3 不动。
- **C6 删噪声 7**：`(n)` 序号行×2、`⑦`×1、`①`×3、表格单元格 `9.`。
- **C7 前言不补**：TOC 存在但页码粘连、正文无标题行，证据不足，记 R23。
- 结果：expected 506→**799**，revisions rev2。diff 671=level 356/add 300
  （assign 273+opener 23+附录 4）/remove 7/titlefix 8；层级分布
  L1 27/L2 176/L3 570/L4 26，level_jump_violations 0。单 case coverage
  **0.6158**<0.95（管线产 506 vs gold 799，缺口为目录页→树丢条目）→
  manifest 留 **candidate**（与 A1 jiaoduitong 先例一致：gold 忠实存盘、
  不进 R22 门禁，列 R23 增益基线）。门禁仍 gold_cases=2、聚合 coverage
  0.9814、gate passed。测试 40 passed。


## R22 · jixie74324 rev6 裁决落盘（并集原则，B1-B3+C3/C5，2026-11-27）

- **B1 p834 正文主锚修复（titlefix 1）**：第14章正文 opener 在 p834 拆为
  text+title 两块，主树条目仅存残片"元件"→修正为"第14章 二维（2D）液压气动
  数字元件"（p401 local_toc 仅存署名，不替代正文主锚）。
- **B2 第1篇 锚 ADD 1**：p23 title 块"第1篇液压技术基础"为篇正文 opener，
  第2/3/4篇锚均在树、独缺第1篇（p23 整页 mineru type=cover，目录页→树链路
  丢失）→ADD {L2, p23}"第1篇 液压技术基础"，插入第1章之前。
- **C3 第4篇副题补齐（titlefix 1）**：p981 篇题块+text 副题"液压建模、仿真
  与数字孪生"与 p3 sidecar 行印证，对齐第2/3篇合并锚先例。
- **B3 local_tocs 新增 2**：p211（第3-7章 5 条）、p981（第17-18章 2 条），
  照 p401 rev5 形状 number/level2/title/author，署名线为篇题页正文证据。
- **C5 p23 local_toc 新增（对称补齐）**：第1章、第2章 2 条（第2章主审跨块
  续行归属第2章）；p23/p211/p401/p981 四个篇题页 local_toc 全齐。人名归一
  照 p401 先例去词内空格（刘 珊→刘珊、涂 琴→涂琴、吴 杨→吴杨、徐 兵→徐兵）。
- 结果：entries 959→**960**，local_tocs 1→**4**（LT 条目 9→16），rev6。
  level_jump_violations 19 持平（该 case 篇锚与章同为 L2，rev2 起即有）。
  74324 单 case coverage 0.999→**0.9979**（titlefix+1 新锚为管线侧未产，
  均为已知缺口）仍 approved。门禁 gold_cases=2、聚合 coverage **0.9808**、
  gate passed、regressed false。测试 363 passed + 7 xfailed。
