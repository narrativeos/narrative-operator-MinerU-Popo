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
| `toc.entries[].linked_body_title` | `str\|null` | 关联到的正文标题文本 |
| `toc.entries[].linked_body_page` | `int\|null` | 关联到的正文标题所在页码 |
| `toc.entries[].linked_score` | `float\|null` | 关联置信度（归一化 LCS 比例 + 页面 proximity bonus） |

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
  page: number;               // 目标页码（0 表示未提取到）
  block_id: number;           // 对应 content_list.json block ID

  // 以下字段在树输出中存在（推理输出中不存在）
  linked_body_title?: string | null;   // 关联到的正文标题
  linked_body_page?: number | null;    // 关联到的正文页码
  linked_score?: number | null;        // 关联置信度 [0, 1]
}
```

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
      "block_ids": [8, 10],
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
      "block_ids": [6],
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
| `merged_row_offsets` | `list[int]` | 每个片段在合并后内容中的起始行号，与 `merged_block_ids` / `merged_locations` 对齐；用于行级页码追踪 |
