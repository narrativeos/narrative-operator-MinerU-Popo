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
