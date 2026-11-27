# TOC 提取与建树流程开发说明

> **目标**：说明从 MinerU OCR 产物到最终 `{tree, toc}` 结构化输出的完整
> 流程，重点覆盖 **TOC 页面识别**、**TOC 条目提取**、**TOC-正文对齐**、
> **标题级别修正** 与 **建树** 五个环节，供后续维护与排障参考。
>
> **关联代码**：
> - `api/services/worker.py` — 三阶段管线编排（normalize → infer → tree）
> - `post_processing/inference/` — 页面类型识别 + TOC/条款/参考文献/版权
>   元数据提取（正则，无 VLM）+ VLM 各阶段（截断/标题级别/图片/表格合并），
>   主编排在 `inference/pipeline.py::main`
> - `post_processing/page_type_detect/` — 页面类型与 TOC 页面检测
>   （`toc_pages.py::cross_validate_toc_pages` 双源交叉验证 /
>   `toc_entries.py::extract_toc_entries_from_blocks`）
> - `post_processing/get_json_tree/` — 建树 + TOC-正文对齐 + 级别修正
>   （`tree_build.py::build_tree_from_raw` / `toc_align.py::align_toc_and_body`）
> - `post_processing/vlm_validation.py` — 规则信号融合修正 VLM 标题级别
>   （`validate_title_levels`，取代原 `correct_levels_by_toc`）
> - `post_processing/test_toc_gdw11447.py` 等 — 回归测试
>
> **配套文档**：`docs/data_table_spec.md`（表格分解，本文表格节点部分引用）。
>
> **路径同步**：本文中引用的模块路径由 `post_processing/test_architecture_diagram_sync.py`
> 校验存在性；拆分/移动模块后若不同步更新本文，pytest 门禁会失败。
> 全局分层与流水线阶段图见 `docs/architecture.md`。

---

## 1. 总览：三阶段管线

`api/services/worker.py::process_task` 把一份 MinerU OCR 产物加工成结构化树，
分三个阶段，各自独立、可单独重跑：

```
MinerU 4.x OCR 产物 (middle_json.json, docvortex MiddleJson v2.0)
        │
        ▼
[1] normalize  api/services/normalize.py
    把 OCR 原始输出归一化为 pages 结构
        │
        ▼
[2] infer      api/services/infer.py → post_processing/inference/ (pipeline.main)
    ① 页面类型识别（MinerU 标注 × 启发式 双源交叉验证）
    ② TOC / 条款 / 参考文献 / 版权 / 标题 提取（正则，无 VLM）
    ③ VLM 阶段：文本截断、标题级别、图片判断、表格合并
    产物：{ blocks, toc, metadata, reference }
        │
        ▼
[3] tree       api/services/tree_builder.py → post_processing/get_json_tree/ (build_tree_from_raw)
    ① 由正文块建层级树（跳过 toc/copyright 页）
    ② TOC-正文对齐（link → promote → assign）
    ③ TOC 引导的级别修正 + 重平衡
    ④ 条文拆分 + 有序列表提取
    产物：{ tree, toc }
```

**关键数据契约**：
- 阶段 2 输出 `toc` 字典：`{ ranges, entries, page_types, back_matter_toc_entries, ... }`。
- 阶段 3 输入该字典，输出 `toc` 字典被**就地增强**（补 `node_ids`、`page_range`、
  `metadata`、`secondary_toc`、`back_matter_toc`）。
- 所有节点都带 `block_ids`（MinerU 原生 block UUID，直读自
  `middle_json.json`），可回溯到 MinerU 原始块；
  `node_id` 为确定性 uuid5（由 `type` + 排序去重后的 `block_ids` 集派生），
  同一输入可复现。ID 体系详见 `docs/node_block_id_spec.md`。

---

## 2. 阶段一：TOC 页面识别（inference 包）

**问题**：MinerU 的 `page_type` 分类器会误标目录页——把真正的单页「目 次」
标成 `half_title`/`cover`（漏检），又把表格密集的正文页标成 `toc`（误报）。
早期管线盲信 MinerU 标注，启发式回退仅在「一个 toc 页都没标」时触发，条件过窄。

**现状：双源交叉验证**（`page_type_detect/toc_pages.py::cross_validate_toc_pages`）：

| 情形 | 处理 |
|------|------|
| **A** MinerU 未标任何 toc 页 | 全量启发式回退（`detect_toc_pages`），保留原行为 |
| **B1** MinerU 标了 toc 页，但漏标了 strong 目录页 | 补入 strong 页（显式 目录/目次/Contents 标题 + ≥8 密集点线行） |
| **B2** MinerU 把正文页误标为 toc | 无显式标题且平均 TOC 行密度 < 3 的连续区间降级为 `body` |
| **安全网** | 绝不降级到 0 个 toc 页（宁可留可疑目录，不可无目录） |

流程（`inference/pipeline.py::main`）：
1. 从块 0 的 `mineru_page_type` / `mineru_page_type_secondary` 采样每页类型
   （`_resolve_page_type` 处理混合页，如 toc+copyright）。
2. `cross_validate_toc_pages(doc_blocks, page_types)` 精炼标注。
3. `annotate_blocks_with_page_type` 把类型写回块。
4. `_build_toc_ranges_from_page_types` 把连续 toc 页聚成区间
   （`toc` 主目录 / `brief_toc` 短目录）。
5. **条目提取跑在归一化块上**：MinerU 4.x 只产出 `middle_json.json`
   （无 content_list.json），TOC 条目提取直接对 `doc_blocks` 进行。
6. **拆分 back-matter 子目录**：主目录之后（>10 页）出现的短 `brief_toc` 区间
   属于「条文说明/附录」章节的自带目录，单独抽出 `back_matter_toc_blocks`，
   避免污染主目录。

> 真实案例（Q/GDW 11447）：坏 ZIP 原始标注 toc 页 `[32,33,34,37,38,40,41,55]`
> （p2 被标 cover）→ 交叉验证后 `[2,55]`（p2 补入、p32–41 降级、p55 保留）。

---

## 3. 阶段二：TOC 条目提取（inference 包，正则无 VLM）

在确定 toc 页后，用正则（非 VLM）从块文本抽取条目：

| 提取 | 函数 | 产物 | 说明 |
|------|------|------|------|
| 主目录条目 | `extract_toc_entries_from_blocks` | `toc.entries` | 识别 `1 范围`/`第1篇`/`附录 A` 等编号 + 点线 + 页码 |
| back-matter 目录 | 同上（对 `back_matter_toc_blocks`） | `toc.back_matter_toc_entries` | 条文说明章节自带目录，单独存 |
| 条款级条目 | `extract_clause_entries_from_blocks` | `clause_entries` | GB 标准的 `X.0.Y` 编号段落（正文非标题），补第二层级 |
| 参考文献 | `extract_reference_entries_from_blocks` | `reference` | 从 `reference` 页抽取，带类型标签 |
| 版权元数据 | `extract_copyright_metadata` | `metadata` | 从 copyright 页抽取 CIP 等字段 |
| 文档标题 | `resolve_document_title` | `metadata.title` | 多源融合：CIP > 封面 > 目录头 |

**双语目录**：若文档同时有主语言目录（如中文「目次」）与次语言目录（如英文
"Contents"），以条目数最多者为 `primary_language`；次语言条目在阶段 3 单独存到
`toc.secondary_toc`，不驱动树，避免重复（翻译）条目污染主目录。

---

## 4. 阶段三：建树（get_json_tree/tree_build.py::build_tree_from_raw）

`build_tree_from_raw(raw_data)` 是 CLI 与 API 共用的核心建树逻辑，输入
`{blocks, toc, metadata}`，输出 `{tree, toc}`。步骤：

### 4.1 预处理
- `merge_cross_page_tables`：合并跨页表格。
- `_merge_adjacent_titles`：合并被 OCR 拆碎的相邻标题块（如「第1篇」+「液压技术基础」）。
- `detect_layout_orientation`：判定横/竖排，用于过滤竖排书法/OCR 噪声。

### 4.2 正文层级树
- `get_text_components`：按阅读顺序把块聚成「标题 + 其正文」组件；
  **跳过 `page_type` 为 `toc`/`copyright` 的块**（这些页不进正文树）。
- `construct_by_level`：基于 VLM 给的 `level`，用栈式算法把组件挂成层级树
  （遇到更高层级就弹栈找父节点）。
- `add_special_elements`：把 table/chart/image/seal 等视觉块挂到对应正文节点下；
  表格节点额外做**纯增量**分解（见 `docs/data_table_spec.md`）：
  `extract_table_toc`（表内目录）+ `extract_table_grid`（整表网格）+
  `decompose_table_html`（子表 `table_data`/`table_key_value`）。
- `add_supplement`：附录类补充块挂到根。
- 根节点 `title` / `doc_metadata` 来自阶段 2 解析的 metadata。

### 4.3 TOC-正文对齐（`align_toc_and_body`，三阶段）
这是 TOC 与正文树「缝合」的核心，**就地增强** `toc_data`：

1. **Stage 1 — `link_toc_to_body`**：用 LCS 相似度把每个 TOC 条目匹配到正文
   标题节点，填 `node_ids` / `body_block_ids` / `page_range`。
2. **`_clean_garbage_toc_entries`**：清掉误抽的页眉/页脚/元数据条目。
3. **Stage 2 — `promote_body_to_toc`**：把正文里未被目录覆盖的标题**提升**为
   合成 TOC 条目（`source='promoted'`），保证目录完整；封面/版权页标题被排除。
4. **`_normalize_toc_pages`**：统一所有条目页码为 **PDF 页码**；自动识别
   双页（对开）版式并计算 `page_offset`。
5. **Stage 3 — `assign_nodes_to_entries`**：给每个条目确定其管辖的正文节点集合。
6. **条款链接** `_link_clause_entries_to_tree`：把 `X.0.Y` 条款条目链到含其
   首块的节点；`_correct_mislinked_chapters` 修正被误挂到 back-matter 副本的
   一级章节；重排并重算 `page_range`。
7. **存储旁路**：次语言目录 → `toc.secondary_toc`；back-matter 目录 →
   `toc.back_matter_toc`（用主目录同一 `page_offset` 归一化页码）。

> 无 TOC 时（`toc_entries` 为空）：`align_toc_and_body` 会用
> `promote_body_to_toc` 从正文标题**兜底建目录**。

### 4.4 级别修正与重平衡
- `validate_title_levels`（`vlm_validation.py`，取代原 `correct_levels_by_toc`）：
  按置信度融合规则信号纠正 VLM 草稿级别——S2 TOC 链接深度(0.95) >
  S1 编号深度(0.90) > S3 文本模式(0.85，附录/尾缀/裸标准号；标准号**降级**为
  正文文本) > S4 与最近已纠正祖先的偏移一致性(0.70) > S5 VLM 草稿(0.60)。
  每条决策写入 `vlm_decisions`/`vlm_corrections.json` 供审计与 VLM 精度统计。
- `apply_back_matter_toc`：用 back-matter 自带目录驱动「修订说明/条文说明」
  章节，链接其条目并纠正级别，使其与正文结构一致。
- `rebalance_tree`：重平衡树，消除异常层级跳变。

### 4.5 条文拆分与有序列表
- `split_clauses_into_nodes`：依据已链接的条款条目，把编号段落（`X.0.Y`）
  从章节/正文文本节点里**切分**成独立子节点。
- `extract_ordered_lists`：从叶子文本节点抽取有序列表（纯增量）。

### 4.6 输出
```json
{
  "tree": { "type": "root", "title": "...", "doc_metadata": {...}, "children": [...] },
  "toc": {
    "ranges": [...], "entries": [...], "page_types": {...},
    "metadata": { "is_double_page": false, "page_offset_k": 0, ... },
    "secondary_toc": {...}, "back_matter_toc": {...},
    "extension_toc": {...}, "local_tocs": [...]   // 设计稿（R23）
  },
  "reference": [...]
}
```

设计稿（R23，未实现）新增两个旁路成员：

- `extension_toc`：全书级「第二个目录页」的旁路树（多卷本把全套书大纲印在第
  一本/每本）。`{type: "extension"|"subordinate", source_pages, layout, entries}`，
  类型由集合判定确定（B=次目录单元集，A=主树单元集）：B=A→并入主树；
  B⊂A（镜像/子集，锚点本文件内可解析）→`subordinate`；B⊃A 或含跨文件
  条目→`extension`（扩展的是**覆盖范围**不是层级，跨卷条目保印刷页码+unresolved）。
  分流前先走定位规则：次语言→`secondary_toc`、本文件后附区→`back_matter_toc`。
- `local_tocs[]`：卷/编/篇**题注页兼局部目录页**（如 74324 的 p401：第 3 篇起始页
  同时列出本篇第 8–16 章+作者署名）。`[{anchor: {node_id|page, title},
  source_pages, layout, entries}]`，可出现多个，各自确定性挂在所属节点之后。
  页面签名（确定性）：题注大标题 + 同页 ≥2 行「第N章…作者/主审…」+ 无正文。
- 条目结构升级为四元组 **number-title-author-page**（除 title 外全部可选）：
  `number` 为印刷序号串（`第8章`/`4.2.1`/`4.`），编号比对走字段不再走标题正则；
  `author` 收纳署名信息（主审以「主审：」后缀），title 保持匹配身份纯净；
  四个目录家族（main/extension/subordinate/local）同构，既有 case 零迁移。

---

## 5. 关键设计原则

1. **双源交叉验证**：TOC 页面识别不盲信 MinerU，用布局/内容启发式交叉校验
   （补漏 + 降级 + 零目录安全网），降低对上游标注的依赖。
2. **纯增量（additive）**：表格分解、条文拆分、有序列表提取都不改父节点
   `content`（布局保真 HTML），无法分类的内容永远可从 `content` 找回。
3. **可追溯**：节点带 `block_ids`（MinerU block UUID）、TOC 条目带
   `block_id`，可回溯 MinerU 原始块。
4. **页码统一为 PDF 页**：`_normalize_toc_pages` 把印刷页码（含双页版式）
   统一换算成 PDF 页码，`content_page` 保留原始印刷页码。
5. **主目录不被污染**：次语言目录、back-matter 目录、扩展/附属目录、局部
   目录都存到旁路字段（`secondary_toc` / `back_matter_toc` / `extension_toc` /
   `local_tocs`），不混入主 `entries`。题注页/局部目录页上的「第N章…」行**永远
   不进主树**——署名页行不是章起始锚（74324 p401 教训）。
5a. **局部 TOC 只归属不并树**（设计稿 R23）：即使局部目录条目集是主树子集，
   也只挂 anchor 就地保留，不 promote 进主 `entries`（避免给每章再造一个题注页
   假锚点）。集合判定（B⊂A→并树）只适用于全书级第二个目录。
6. **正则优先、VLM 兜底**：TOC/条款/参考文献/版权/标题提取均为正则（快、稳）；
   VLM 只用于文本截断、标题级别、图片判断、表格合并。

---

## 6. 关键函数索引

| 环节 | 函数 | 文件 |
|------|------|------|
| 页面类型交叉验证 | `cross_validate_toc_pages` | `page_type_detect/toc_pages.py` |
| 启发式 TOC 页检测 | `detect_toc_pages` | `page_type_detect/toc_pages.py` |
| 目录区间聚合 | `_build_toc_ranges_from_page_types` | `inference/mineru_types.py` |
| 目录条目提取 | `extract_toc_entries_from_blocks` | `page_type_detect/toc_entries.py` |
| 条款条目提取 | `extract_clause_entries_from_blocks` | `page_type_detect/clause_rules.py` |
| 建树核心 | `build_tree_from_raw` | `get_json_tree/tree_build.py` |
| TOC-正文对齐 | `align_toc_and_body` | `get_json_tree/toc_align.py` |
| 目录→正文链接 | `link_toc_to_body` | `get_json_tree/toc_linking.py` |
| 正文提升为目录 | `promote_body_to_toc` | `get_json_tree/toc_linking.py` |
| 页码归一化 | `_normalize_toc_pages` | `get_json_tree/toc_align.py` |
| 节点分配 | `assign_nodes_to_entries` | `get_json_tree/toc_linking.py` |
| 级别修正（信号融合） | `validate_title_levels` | `vlm_validation.py` |
| back-matter 目录 | `apply_back_matter_toc` | `get_json_tree/back_matter.py` |
| 条文拆分 | `split_clauses_into_nodes` | `get_json_tree/clause_split.py` |

---

## 7. 排障速查

| 症状 | 可能原因 | 排查点 |
|------|----------|--------|
| 目录页被当正文 | MinerU 漏标 + 启发式未触发 | 检查 `cross_validate_toc_pages` 日志；确认 strong 页（标题+密集点线） |
| 正文页被当目录 | MinerU 误标，密度不足未降级 | 检查 B2 降级日志；确认该页 TOC 行密度 |
| 目录条目缺页码 | 点线/页码正则未命中 | 看 `extract_toc_entries_from_blocks` 的 `with_page` 计数 |
| 标题层级错乱 | VLM 级别误判 | 看 `vlm_corrections.json` 中该标题的 `reason`/`signals`（S2 需可靠 TOC-正文链接） |
| 双页文档页码偏移 | 对开版式未识别 | 看 `toc.metadata.is_double_page` / `page_offset_k` |
| 目录出现重复/翻译条目 | 双语目录未分离 | 看 `toc.secondary_toc` 是否承接了次语言条目 |
| 章锚点落在署名页/题注页 | 局部目录页未识别，条目被当正文收编 | 看该页「第N章…作者」行密度；R23 后应落 `toc.local_tocs`（设计稿） |
| 「N.」小节编号锚定错位 | 编号埋在标题文本里靠正则拆 | R23 条目四元组 `number` 字段化后走编号序列比对（设计稿） |


