# Node / Block ID 体系与命名规范

> **状态**：✅ 已执行 + 已验证（2026-09-21）
> 验证结果：30/30 回归测试通过；MinerU 4.x 真实产物（出版业"十五五"规划，
> 18 页 93 块）确定性管线端到端验证通过（93 个 block_id 全部为原生
> v5 UUID 且可反查 middle_json；89 个节点 block_ids 全部可反查；19 个
> node_id 合法/唯一/与 block_id 无交集/两次建树一致）。
> **范围**：MinerU 4.x（docvortex MiddleJson v2.0）输入 + Popo 树 / TOC / API 输出契约
> **原则**：不兼容旧格式，直接切换；命名一次改干净
> **关联代码**：
> - `post_processing/label_normalization.py` — MinerU 4.x reader（唯一输入路径）
> - `post_processing/inference/`（`pipeline.py`）— block 序号分配（`block_index`）、TOC 提取
> - `post_processing/get_json_tree/`（`node_ids.py`）— 建树、`node_id` 派生（`compute_node_id` / `finalize_node_ids`）
> - `post_processing/page_type_detect/` — TOC 条目提取（`block_index` 字段产出）
> - `post_processing/table_merge_utils.py` — 跨页表格合并（`merged_block_ids`）
> - `api/models.py` — `TreeNode` 输出模型
>
> **事实依据**（MinerU 4.0.1 实测，样本：出版业发展"十五五"规划，18 页 93 块）：
> - `middle_json.json` 顶层：`{metadata, extensions, pages, is_full_document, schema: "docvortex.middle", schema_version: "2.0"}`
> - 每个 block 带原生 `block_id`（**v5 UUID，name-based 确定性派生**，重跑同文档 ID 不变）
> - `bbox` 已归一化（0..1）；`content` 为 inline span 数组；跨页续段带 `continues_prev: true`
> - `extensions.mineru_page_types`：`{page_idx: {page_type}}`（cover / chapter_start / body …）

---

## 1. ID 分层与命名铁律

三个 ID 严格分层，**名字即语义，不得混用**：

| 名字 | 层 | 类型 | 来源 | 语义 |
|------|----|------|------|------|
| `block_id` | MinerU 层 | string（v5 UUID） | `middle_json.json` 的 `block.block_id`，**直读透传，popo 不改写** | OCR 块身份，最细粒度，全局可回查 MinerU 产物 |
| `block_index` | Popo 块层 | int（从 1 起） | `inference/pipeline.py::main` 按阅读顺序分配（`block['id'] = idx`） | popo 内部管线用（VLM、表格合并），不出现在树节点字段名中 |
| `node_id` | Popo 节点层 | string（v5 UUID，popo 命名空间派生） | `compute_node_id` 由节点关联的 `block_ids` 集合派生 | 聚合身份；node 是 popo 对 1..N 个 block 的聚合，**node_id 永远 ≠ 任何 block_id**（不同命名空间派生，碰撞概率 ~2⁻¹²⁸） |

```
MinerU block (block_id: v5 UUID, 原生)
   │  1..N 个
   ▼
Popo node (node_id: v5 UUID, popo 命名空间派生; 字段 block_ids 列出全部源块)
```

> 注：两者 UUID 版本位相同（都是 v5），**不能靠版本位区分**；区分靠字段上下文——
> `block_id` 只出现在 MinerU 产物与 `block_ids` 列表里，`node_id` 只出现在
> 节点 `node_id` 字段与 TOC 条目 `node_ids` 里。

## 2. node_id 派生规则

```python
# post_processing/get_json_tree/node_ids.py
NODE_ID_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://narrativeos.dev/popo/node")

def compute_node_id(node_type: str, block_ids, title: str = "", page: int = 0) -> str:
    ids = sorted({str(b) for b in (block_ids or []) if str(b)})   # 排序 + 去重
    if ids:
        # 有块节点：type 前缀 + 排序后的 block_id 集（type 前缀防父子同块碰撞，
        # 如 table 与其继承同块集的 table_data 子节点）
        return str(uuid.uuid5(NODE_ID_NAMESPACE, f"{node_type}:{','.join(ids)}"))
    # 合成节点（root 等无块节点）：type|title|page 兜底
    return str(uuid.uuid5(NODE_ID_NAMESPACE, f"{node_type}:|{title}:|{page}"))
```

**性质**：
1. **确定性**：哈希输入为排序去重后的 block_id 集，与节点组装顺序解耦；
   同一 MinerU 输入（block_id 本身确定性）→ 恒同 node_id。
2. **唯一性**：同块集不同 type 不碰撞（type 前缀）；极端碰撞由
   `finalize_node_ids` 的 `#k` 重哈希消歧（文档顺序，确定性）。
3. **可追溯**：node → blocks 读节点 `block_ids` 字段；block → node 由下游
   遍历树建反向索引（`get_json_tree/toc_align.py` 的 `_link_clause_entries_to_tree` 已有同款
   `uuid_map` 实现）。
4. **重算时机**：`cp_init` 创建时初算；`finalize_node_ids` 在树组装完成后
   （TOC 对齐引用 node_id 之前）按最终 `block_ids` 全量重算。

**示例**（block_id 取真实样本）：

```
单块 text 节点:
  block_ids = ["d636f576-8d47-5592-99e0-cbe12608442a"]
  node_id   = uuid5(NS, "text:d636f576-8d47-5592-99e0-cbe12608442a")

双块 text 节点（跨块合并段落）:
  block_ids = ["c6f7378d-…", "fea297d4-…"]（输出按阅读顺序）
  node_id   = uuid5(NS, "text:c6f7378d-…,fea297d4-…")（哈希输入按字典序排序）

root 节点（无块）:
  node_id   = uuid5(NS, "root:|:|0")
```

## 3. 输出契约

### 3.1 树节点（`TreeNode`）

| 字段 | 类型 | 说明 |
|------|------|------|
| `node_id` | string | 派生 UUID（§2 规则） |
| `block_ids` | string[] | 本节点由哪些 MinerU block 构成（1..N 个原生 UUID；**阅读顺序**输出，哈希内部排序） |
| `block_index` | int[] | popo 内部 block 序号（不变） |
| 其余字段 | — | `type` / `title` / `content` / `level` / `location` / `children` 等不变 |

### 3.2 TOC 条目（`toc.entries[]`）

| 字段 | 类型 | 说明 |
|------|------|------|
| `block_index` | int | 条目对应 popo block 序号（**原 `block_id` 字段改名**，消除与 MinerU UUID 的命名冲突） |
| `block_id` | string\|null | 条目对应 MinerU block UUID（**2026-09-21**：主 TOC 条目补齐产出 + 由 `source_block_id` 统一改名，全部条目类型可反查 middle_json） |
| `parent_block_index` | int | 提升条目的父条目 `block_index`（**原 `parent_id` 字段改名**） |
| `node_ids` | string[] | 对齐后关联的树节点 node_id（不变） |

> **内部字段不进入输出契约**：提取阶段的工作字段（`_x0`/`_y0`/`_y1`/
> `_single_line`，TOC 块 bbox 与分行标记）仅在 `page_type_detect` 提取阶段
> 消费，`inference.py::main` 写输出前统一剥离所有下划线前缀字段。

### 3.3 API 模型（`api/models.py::TreeNode`）

`mineru_block_ids: List[str]` → **`block_ids: List[str]`**（无兼容别名，直接切换）。

## 4. 字段改名对照表

### 4.1 输出契约改名（破坏性，无兼容）

| 位置 | 旧名 | 新名 |
|------|------|------|
| 树节点字段 | `mineru_block_ids` | `block_ids` |
| 树节点合并桥接字段（table_merge_utils → get_json_tree） | `merged_mineru_block_ids` | `merged_block_ids` |
| TOC 条目字段（int） | `block_id` | `block_index` |
| TOC 提升条目字段（int） | `parent_id` | `parent_block_index` |
| `api/models.py::TreeNode` | `mineru_block_ids` | `block_ids` |

### 4.2 内部字段（不改名，映射关系固定）

| 内部字段 | 等价于 | 说明 |
|----------|--------|------|
| block dict `id`（int） | 输出 `block_index` | `inference.py::main` 分配 |
| `NormalizedBlock.block_index`（`{doc_id}:{order}`） | — | reader 内部临时 ID，`reassign_block_indexes` 重排，仅内部用（**2026-09-21 由 `block_id` 改名**，让出名字给 MinerU UUID） |
| `NormalizedBlock.block_id` | MinerU `block_id` ≡ 输出 `block_ids[]` | 内部载体，**与原生字段同名**（2026-09-21 由 `source_block_id` 统一） |
| `NormalizedBlock.block_ids` | 同上（列表） | 表格合并/污染表格切分等场景的多源块 |
| `validate_page_type_heuristic.py` 局部变量 `mineru_block_ids` | — | 实际读的是 `block_index`，属误命名，局部变量改 `block_indexes` |

## 5. Reader 契约（MinerU 4.x only）

`MineruReader` **只认 `middle_json.json`**（docvortex MiddleJson v2.0）：

1. **查找顺序**：`{root}/middle_json.json` → `{root}/{doc_id}/middle_json.json`
   → `{root}/{doc_id}/hybrid_auto/middle_json.json`；均无 → `status="missing"`，
   报错信息指明期望路径。**删除** MineruReader 旧路径：`{doc_id}_model.json` /
   `{doc_id}_content_list.json` 分支及 `_read_model` / `_read_content_list` /
   `_enrich_img_paths` / `_INNER_DIR_CANDIDATES` / `_find_doc_root`。
   **保留** `_read_middle` 与 `map_mineru_label`：`MonkeyOCRReader`
   （继承 MineruReader）复用旧 middle.json（`pdf_info` 结构）读取路径。
   （`extract_block_content` / `iter_model_pages` / `extract_middle_text` 为
   GlmOCRReader 与测试共用，保留。）
2. **block_id 直读透传**：归一化块字段与原生**同名**（`block_id =
   str(item["block_id"])`），追溯零映射；**废弃** `page:index` 合成伪 ID
   （原 `_new_source_block_id`，现 `_new_block_id`）。
3. **视觉父块子元素**（image/table/chart/code 的 body/caption/footnote）：
   子元素有 `block_id` 则直读；无则派生 `f"{parent_block_id}#c{child_idx}"`
   （child_idx 从 0 起，按子元素出现顺序），保证可回查到父块。
4. **页面类型**：读 `extensions.mineru_page_types`（key 为 0-based `page_idx`
   字符串），按页挂到该页所有 block 的 `mineru_page_type`，恢复
   inference 双源交叉验证的 MinerU 一侧。
5. **bbox**：新格式已归一化，`normalize_bbox_to_unit` 原样通过。

## 6. inference 契约

- **删除** `_find_content_list` / `_content_list_to_blocks` 及 `main` 中
  content_list 分支（MinerU 4.x 不产出 content_list.json）；TOC 条目提取
  直接跑在归一化块（`doc_blocks`）上。
- block `id`（block_index）分配逻辑不变（`main` 中 `block['id'] = idx`，从 1 起）。
- caption/footnote 预链接（`parent_block_id` → 父块 `id`）逻辑不变，
  其键值现在是原生 UUID（或 `#c{i}` 派生 ID），语义一致。


## 7. 已知缺口（本次不处理，留档）

| 缺口 | 影响 | 建议 |
|------|------|------|
| `continues_prev`（跨页续段标记）未被 reader 消费 | 跨页段落合并仍依赖 VLM 截断任务（`add_contd`）判定，VLM 关闭时跨页段落会拆成多个 node | 后续可在 reader 将 `continues_prev: true` 预置为 contd 信号 |
| 新格式目录页行结构未验证 | 旧管线依赖 content_list 逐行结构提 TOC；需带目录的真实文档验证 middle_json 目录行是否逐行成块 | 用 Q/GDW 11447 等带目录文档跑 MinerU 4.x 验证 |
| 视觉块子元素是否自带 `block_id` 未验证 | 决定 `#c{i}` 派生规则触发频率 | 用含图/表文档验证 |
| `scripts/backfill_toc_trace.py`、`post_processing/selftest_toc.py` 依赖旧格式产物 | 旧格式支持删除后失效 | 标记 deprecated（文件头注释），不迁移 |

## 8. 改动清单（按文件）

| # | 文件 | 改动 |
|---|------|------|
| 1 | `post_processing/label_normalization.py` | 删 `_read_model`/`_read_content_list`/`_enrich_img_paths`/`_INNER_DIR_CANDIDATES`/`_find_doc_root`（保留 `_read_middle`/`map_mineru_label` 供 MonkeyOCRReader）；`read_doc` 只走 `middle_json.json`；`_new_source_block_id` 改直读 `block_id`（子元素 `#c{i}` 兜底）；`_read_new_middle`/`_read_new_block` 补 `mineru_page_types` |
| 2 | `post_processing/inference.py` | 删 `_find_content_list`/`_content_list_to_blocks` 及 `main` 中 content_list 分支（~L1000-1031） |
| 3 | `post_processing/get_json_tree.py` | `compute_node_id` 新规则（排序去重）；`mineru_block_ids`→`block_ids`（25 处）；`merged_mineru_block_ids`→`merged_block_ids`；TOC 条目 `block_id`→`block_index`（L987/1223/2562）、`parent_id`→`parent_block_index`（L987-998） |
| 4 | `post_processing/page_type_detect.py` | TOC 条目产出 `block_id`→`block_index`（L907/1105/1276/1307） |
| 5 | `post_processing/table_merge_utils.py` | `merged_mineru_block_ids`→`merged_block_ids`（L382） |
| 6 | `api/models.py` | `TreeNode.mineru_block_ids`→`block_ids` |
| 7 | `post_processing/validate_page_type_heuristic.py` | 局部变量 `mineru_block_ids`→`block_indexes`（L80/91/101） |
| 8 | 测试 | `test_get_json_tree.py`、`test_toc_missing_entries_regression.py`、`test_table_decompose.py`、`test_clause_traceability.py`、`test_tree_noise_cleanup_regression.py`、`test_reference_extract.py`、`test_body_heading_number_backfill.py`、`test_toc_doc_title_regression.py`、`test_toc_order_alignment.py`、`test_toc_order_regression.py`、`test_toc_sentence_heading_regression.py`、`test_gbt10228_toc_regression.py`（删 `_read_content_list` 测试段）：字段名同步 |
| 9 | `post_processing/selftest_toc.py` | 文件头标 deprecated（依赖旧格式数据与 `_find_content_list`） |
| 10 | `scripts/backfill_toc_trace.py` | 文件头标 deprecated（操作旧格式产物，保留旧字段名不动） |
| 11 | 文档 | `api/README.md`、`api/README_zh.md`、`docs/toc_tree_pipeline.md`、`docs/data_table_spec.md`、`OUTPUT_CHANGELOG.md`：字段名 + node_id 规则 + ZIP 布局（4.x 扁平结构） |

**2026-09-21 结构复审补充**（对照 upstream 审计 + TOC/node_id 结构评审）：

| # | 文件 | 改动 |
|---|------|------|
| 12 | `post_processing/page_type_detect.py` | 主 TOC 条目补 `source_block_id`（`src_id_by_block` 映射，两处 entry dict）——此前仅 clause 条目有，追溯性不一致 |
| 13 | `post_processing/inference.py` | 写输出前剥离所有下划线前缀内部字段（`_x0`/`_y0`/`_y1`/`_single_line`），内部工作数据不再泄漏进输出契约 |
| 14 | `post_processing/table_merge_utils.py` | 回移植 upstream PR #10 的 `image` 锚点防御清理（表格锚点自指/指向自身 caption/footnote 时置 -1，防建树环致组件丢失）；`test_table_merge.py` +7 项回归 |
| 15 | **`source_block_id` → `block_id` 全局统一**（130 处，5 个活跃文件 + 5 个测试） | 内部 int id 已改名 `block_index` 后，`block_id` 名字空出，统一回 MinerU 原生命名：**归一化块 / TOC 条目 / clause 条目**的 `source_block_id`→`block_id`、`source_block_ids`→`block_ids`、`parent_source_block_id`→`parent_block_id`；连带 `NormalizedBlock` 内部 id 字段 `block_id`→`block_index`（`reassign_block_ids`→`reassign_block_indexes`）、`_new_source_block_id`→`_new_block_id`、`_collect_source_block_ids`→`_collect_block_ids`；`split_polluted_table_blocks` 段块追溯改优先原生 UUID（无 UUID 回退内部 id） |

## 9. 验证清单（Review 用）

**A. 命名清零（grep 必须为空）**
```bash
grep -rn "mineru_block_ids" --include='*.py' --include='*.md' . | grep -v .venv \
  | grep -v output_cases | grep -v 'outputs/' | grep -v backfill_toc_trace
# 允许残留：backfill_toc_trace.py（deprecated，操作旧产物）

grep -rn "merged_mineru_block_ids" --include='*.py' . | grep -v .venv   # 必须为空

# TOC 条目 int block_id 残留检查（人工核对剩余命中均为 block dict 的 UUID 场景）
grep -rn '"block_id"' post_processing/*.py api/ | grep -v .venv
```

**B. 单元测试**
```bash
cd post_processing
for t in test_get_json_tree test_clause_traceability test_table_decompose \
         test_label_normalization test_toc_missing_entries_regression \
         test_toc_order_regression test_toc_order_alignment \
         test_toc_doc_title_regression test_toc_sentence_heading_regression \
         test_body_heading_number_backfill test_reference_extract \
         test_tree_noise_cleanup_regression test_gbt10228_toc_regression \
         test_link_toc_to_body test_toc_node_linking test_toc_level_correction \
         test_toc_level_fix test_back_matter_toc test_bilingual_toc \
         test_toc_garbage_clean test_toc_gdw11447 test_extract_ordered_lists \
         test_metadata_extract test_page_type_detect test_resolve_page_type \
         test_vlm_validation test_table_merge; do
  python3 $t.py > /tmp/$t.log 2>&1 || echo "FAIL $t"
done
```

**C. 端到端（MinerU 4.x 真实产物）** ✅ 已执行（VLM 阶段因本地无模型权重跳过，
确定性阶段全量验证）
```
输入：~/.TraceView/附件：出版业发展“十五五”规划/mineru/附件：出版业发展“十五五”规划/
1) ✅ normalize：93 个 block_id 全部等于 middle_json 原生 UUID（全量核对）
2) ✅ block 的 mineru_page_type 来自 extensions.mineru_page_types（p1=cover, p2-6=chapter_start）
3) ✅ tree：19 个节点 node_id 非空且互不相同；89 个 block_ids 全部能在 middle_json 中反查到
4) ✅ node_id 确定性：两次建树，node_id 集合完全一致
5) ✅ 单块 text 节点 node_id == uuid5(NS, "text:<block_id>")（公式手算核对通过）
```

**D. 输出契约抽查**
- [x] 树节点无 `mineru_block_ids` 字段，有 `block_ids`（string[]，UUID 格式）
- [x] TOC 条目无 int `block_id` / `parent_id`，有 `block_index` / `parent_block_index`
- [x] `api/models.py::TreeNode` 字段为 `block_ids`
- [x] 所有 node_id 为合法 UUID（v5），且不在该文档 block_id 集合中

