# 巨型文件拆分方案（page_type_detect / get_json_tree / inference）

**状态**：已实施（Phase 0–3A，2026-11-13）；Phase 3B（main() 闭包→orchestrator）仍为可选后续项
**日期**：2026-11-13
**关联**：项目完整 review 项 #7

---

## 1. 背景与目标

| 文件 | 行数 | 问题 |
|---|---|---|
| `post_processing/page_type_detect.py` | 3788 | 页型检测、TOC 页检测、条款抽取、杂志 TOC 规则、编号方案发现、文献抽取等 ≥7 个职责同居一文件；近期 TOC 规则仍以"往尾部加函数"的方式增长 |
| `post_processing/get_json_tree.py` | 3261 | 节点 ID、TOC-正文链接、对齐、背节处理、条款拆分、树构建混在一起 |
| `post_processing/inference.py` | 2373 | 页面渲染、chunk 编排、内存预算、prompt 预算、过滤器、记录缓存与 main() 编排同居 |

**目标**：每个职责一个模块（目标 ≤ ~800 行/文件），**外部导入面零改动**——所有现有 `from page_type_detect import X`（含私有名）继续可用。

## 2. 总体策略：文件 → 包 + 兼容再导出

每个巨型文件转为**同名包**，原文件变为其 `__init__.py`：

```
post_processing/page_type_detect.py
        ↓ git mv
post_processing/page_type_detect/
    __init__.py        # 只做再导出（兼容面），不写逻辑
    toc_pages.py       # 各职责模块
    ...
```

`__init__.py` 用**显式 import**（含下划线私有名）再导出，因为测试与脚本直接导入私有名（如 `from page_type_detect import _GENERIC_NUMBERING_RE, TOC_LINE_PATTERN, TocRange`）。不用 `import *`（会漏私有名）。

### 为什么此策略安全（已验证的前提）

1. **无 monkeypatch**：全仓测试对这三个模块**没有** `monkeypatch.setattr` 或模块属性赋值（已 grep 验证），因此"再导出名与源模块名不再是同一绑定"的经典陷阱不存在。若未来要 patch，应 patch 定义处模块。
2. **依赖方向单向**：`get_json_tree → page_type_detect`（`get_json_tree.py:14` 导入 7 个名字）；`inference` 不依赖前两者的反向。包化后保持 **page_type_detect 绝不 import get_json_tree**，杜绝环。
3. **模块级可变状态极少**：`page_type_detect` 纯函数 + 正则常量（0 处 `global`）；`get_json_tree` 仅 1 处；`inference` 有 `_MISSING_PAGES`（模块级 set，`main()` 每文档 clear）与 `memory_budget`——这两个是拆分时的重点看护对象。
4. **安全网已就位**：306 个 pytest 测试（含刚转为可收集的 25 个脚本式测试），CI（`.github/workflows/test.yml`）门控每次改动。

## 3. 逐文件拆分设计

### 3.1 `page_type_detect/`（第一优先：纯函数、零状态、风险最低）

| 新模块 | 内容（按现有行段搬迁） |
|---|---|
| `page_types.py` | `PAGE_TYPE_*` 常量、`ALL_PAGE_TYPES`、`TocRange`、copyright/preface/appendix/reference 图案、`detect_page_types`、`annotate_blocks_with_page_type` |
| `toc_pages.py` | `TOC_LINE_PATTERN(_EN)`、`detect_toc_pages`、`_keep_dominant_ranges`、`_filter_toc_ranges`、`_classify_toc_range`、`cross_validate_toc_pages`、`_MIN_TRUSTED_TOC_DENSITY` |
| `clause_rules.py` | GB 标准条款（X.0.Y）：`_extract_clause_number`、`_make_clause_title`、`_make_supplemented_title`、`_clause_entry`、`_extract_clauses_by_rule`、`_supplement_clauses_by_continuity`、`_infer_clauses_from_subitems`、`extract_clause_entries_from_blocks` |
| `toc_entries.py` | `extract_toc_entries_from_blocks` + 杂志规则族（`_apply_magazine_rules`、`_improve_magazine_toc_quality`、`_group_multi_line_articles`、`_detect_grid_layout`、`_detect_section_boundaries`、`_split_merged_title`、`_MAGAZINE_*` 图案）+ `detect_layout_orientation` |
| `toc_lines.py` | 行级解析：`TOC_PAGE_NUM_PATTERN`、`_sanitize_page_numbers*`、`_detect_line_language`、`_is_toc_title_line`、`_extract_target_page`、`_roman_to_int`、`_clean_toc_title`、`_is_valid_toc_entry` |
| `toc_levels.py` | 编号方案发现与层级模型：`_GENERIC_NUMBERING_RE`、`_discover_numbering_scheme`、`_discover_top_level_scheme`、`build_toc_level_model`、`resolve_toc_level`、`_token_matches_top_family`、`_infer_levels_from_spatial`、`_fuse_spatial_and_text_levels`、`_score_toc_entries` |
| `reference_extract.py` | `_REF_*` 常量、`_parse_reference_entry`、`_parse_source_info`、`extract_reference_entries_from_blocks` |

**注意**：`get_json_tree`、`table_decompose`、`vlm_validation`、`scripts/backfill_*` 从本模块导入的名字（含 `_extract_clause_number`、`_make_clause_title`、`_is_top_level_section`、`_GENERIC_NUMBERING_RE`、`_token_matches_top_family`、`TOC_LINE_PATTERN`、`TocRange`）必须全部出现在 `__init__.py` 再导出清单里。


### 3.2 `get_json_tree/`（第二：依赖 page_type_detect，单向）

| 新模块 | 内容 |
|---|---|
| `node_ids.py` | `NODE_ID_NAMESPACE`、`compute_node_id`、`finalize_node_ids`、`cp_init`、`_strip_latex`、`_normalize_title`、`_lcs_ratio` |
| `numbering.py` | `_parse_numbering`、`_normalize_numbering`、`_toc_numbering_depth`、`_is_subsection`、`_matches_top_family`、`_extract_numbering` |
| `toc_linking.py` | `link_toc_to_body`、`assign_nodes_to_entries`、`promote_body_to_toc`、`_toc_promotion_score`、`_collect_body_titles`、`_backfill_body_heading_numbers`、`_check_numbering_conflict`、`_find_parent_toc_entry`、`_try_supplement_or_extend`、`_is_bare_numbered_heading`、`is_promoted_source`、`EXCLUDED_TITLE_PATTERNS`、`_is_excluded_title`、`_is_vertical_block`、`MAX_TOC_DEPTH` |
| `toc_align.py` | `align_toc_and_body`、`_normalize_toc_pages`、`_align_toc_order`、`_align_page_anchor`、`_align_num_tuple`、`_compute_page_offset`、`_correct_mislinked_chapters`、`_compute_page_ranges`、`_build_toc_level_map`、`_build_toc_canonical_pages`、`_link_clause_entries_to_tree`、`_toc_sort_key` |
| `back_matter.py` | `apply_back_matter_toc`、`rebalance_tree`、`_clean_tree_noise`、`_merge_node_into`、`_is_running_header_dup`、`_node_first_page/_node_last_page/_node_y0`、`_find_parent_node`、`_BACK_MATTER_PAGE_TOLERANCE` |
| `clause_split.py` | `split_clauses_into_nodes`、`_split_node_clauses`、`_CLAUSE_SEG_SPLIT`、`_CLAUSE_NUMBERING_RE` |
| `tree_build.py` | `build_tree_from_raw`、`construct_json_tree`、`_merge_adjacent_titles`、`_make_page_of_row`、`_subtable_locations`、`special_types`/`large_block_types`/`supplement_types`/`supplement_source_label_map`、`main`/`parse_args` |

### 3.3 `inference/`（第三：有状态 + 嵌套闭包，分两步走）

**Step A（低风险）**——搬出顶层纯/近纯部分，`main()` 暂留原处：

| 新模块 | 内容 |
|---|---|
| `rendering.py` | `_MISSING_PAGES`、`missing_pages_summary`、`_missing_pages_note`、`_placeholder_page_image`、`_blank_page_image`、`_render_page_image`、`concatenate_pdf_pages_with_border`、`concatenate_page_images`、`PageImageCache` |
| `mineru_types.py` | MinerU→Popo 页型映射常量、`_map_mineru_page_type`、`_resolve_page_type`、`_is_page_type`、`_build_toc_ranges_from_page_types` |
| `chunking.py` | `adaptive_chunk`、`_MemoryBudget` 与内存预算、`PEAK_*` 与 peak 量化、`_grid_snap`、`stack_natural_size`、`peak_image_target/tokens`、`class_prompt_budget`、`PROMPT_BUDGET`、`BLOCK_CONTENT_*`、`cap_block_content`、`budgeted_content_cap` |
| `filters.py` | `filter_contd/title/image`、`filter_table_merge`、`_c1a_fallback_for_pair`、`check_overlap`、`add_contd/title/image/table_merge`、`merge_rules`、`_bbox_to_judge_coords`、`extract_label1/2`、`get_tail_sentence`、`get_head_sentence`、`is_list_item` |
| `parsing.py` | `parse_string_notype`、`parse_string_type` |
| `records.py` | `write_raw_record`、`_try_load_chunk_record`、`write_raw_summary`、`safe_doc_stem` |

**Step B（可选、后置）**——`main()`（约 1000 行，含 `_govern`、`_process_chunk_*` 等 9 个共享状态的嵌套闭包）移入 `pipeline.py`，并把闭包状态收敛为一个 orchestrator 类（持有 governor、memory_budget、page_cache、`_last_peak_tokens`）。**这是整个方案里唯一真正难的改动**，单独立项，不阻塞 Step A。

**状态看护**：`_MISSING_PAGES` 被 `api/services/worker.py` 经 `from inference import missing_pages_summary` 读取——留在 `rendering.py` 并由 `__init__` 再导出即可；函数内 `global _MISSING_PAGES` 指向 `rendering._MISSING_PAGES`，worker 只调函数不经手对象，clear/add/读取三方引用同一个 set，安全。


## 4. 实施流程（每一步都跑全量套件）

```bash
# 以 page_type_detect 为例，每个职责模块一个 commit：
mkdir post_processing/page_type_detect
git mv post_processing/page_type_detect.py post_processing/page_type_detect/__init__.py
# 1) 从 __init__ 剪出一块 → 新子模块（git 识别 rename，diff 干净）
# 2) __init__.py 加一行 from .xxx import ...(显式列出该模块的兼容名)
python -m pytest api/ scripts/ post_processing/ -q
git commit
```

顺序与依赖：

1. **Phase 0**：新增 `test_compat_surface.py`——快照式断言"外部实际导入的每个名字都能从原模块路径解析到"（清单来自 grep 全仓 import 语句，含私有名与脚本）。这是拆分期间的护栏。
2. **Phase 1**：`page_type_detect/`（7 个模块，按 3.1 表逐块提交）。
3. **Phase 2**：`get_json_tree/`（7 个模块）。唯一跨包引用是它对 page_type_detect 的 7 个名字——改为 `from page_type_detect.toc_levels import ...`（真实模块路径，不再绕兼容面）。
4. **Phase 3A**：`inference/` Step A；**Phase 3B**（可选）：main() → pipeline.py + orchestrator。

## 5. 风险与对策

| 风险 | 对策 |
|---|---|
| 兼容面遗漏某个私有名 | Phase 0 快照测试先行；CI 每次全量跑 |
| 循环导入 | 固定单向：`tree_build → toc_* → node_ids`；`inference/*` 不 import 另两包；`__init__` 只被外部 import，子模块绝不 import 自身包的 `__init__` |
| 未来 monkeypatch 打在再导出名上失效 | 三个 `__init__.py` 头部注释写明"patch 请打在定义处"；Phase 0 测试钉住对象同一性（`inference.adaptive_chunk is chunking.adaptive_chunk`） |
| `desktop/build.sh` 打包漏目录 | build.sh 整目录 staging（`src-tauri/resources/app` 由脚本生成、已 gitignore），包目录随 `cp -R` 自然带上；实施后跑一次 `bash desktop/build.sh` 冒烟 |
| `main()` 闭包状态搬动引入回归 | Step B 独立立项，以 Step A 的绿为基线 |

## 6. 验收标准

- 三个原路径的**所有现有 import 语句零修改**（含测试、脚本、api）；
- 每个新模块 ≤ ~800 行；原 `__init__.py` ≤ ~150 行（纯再导出）；
- 全量套件 ≥306 passed（新增兼容面测试后更多）；
- `pytest --collect-only` 无 INTERNALERROR；`desktop/build.sh` staging 正常；
- 依赖图无环（AST 扫描脚本或 import-linter 钉住）。

## 7. 工作量估计

| 阶段 | 估计 |
|---|---|
| Phase 0 护栏测试 | 0.5 天 |
| Phase 1 page_type_detect | 1–2 天 |
| Phase 2 get_json_tree | 2–3 天 |
| Phase 3A inference（不含 main） | 2–3 天 |
| Phase 3B main()/orchestrator（可选） | 3–5 天 |


## 8. 实施记录（2026-11-13）

- **Phase 0**：`post_processing/test_compat_surface.py`（86 项，AST 扫描全仓 import 语句 + 属性访问生成）。
- **Phase 1**：`page_type_detect/` 7 个子模块。与设计的偏差：
  - `TOC_LINE_PATTERN(_EN)`、`_MAGAZINE_PAGE_PATTERN` 下沉到 `toc_lines`（行级图案），`_SECTION_PREFIX`、`_BODY_HEADING_PATTERN`、`_detect_body_start_from_headings` 下沉到 `page_types`（基础层）——为消除循环依赖；
  - `page_types.detect_page_types` 对 `detect_toc_pages` 的引用改为函数内惰性导入（`_detect_toc_pages_lazy`），打破 page_types ↔ toc_pages 唯一残余环。
- **Phase 2**：`get_json_tree/` 7 个子模块。`_toc_sort_key/_max_body_page/_compute_page_ranges` 归入 `toc_linking`（消除与 toc_align 的环）；跨包引用仍走 page_type_detect 兼容面。
- **Phase 3A**：`inference/` 7 个子模块；`main()` **原样**（闭包未重构）移入 `pipeline.py`，即提前完成了 Phase 3B 的"搬家"部分，orchestrator 重构仍为可选项。`sys.path` 注入保留在 `__init__`（路径多一层 `..`）。
- 验证：每阶段全量 `pytest api/ scripts/ post_processing/` → **392 passed**（306 + 86 兼容面）；`desktop/build.sh` 为整目录 staging，包目录自然包含。

每阶段可独立停手：任何一步之后仓库都处于全绿可发布状态。
