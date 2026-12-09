# 架构总览（随代码同步）

> **本文与代码同步维护**。`post_processing/test_architecture_diagram_sync.py`
> 会把下文第 3 节的推理阶段表、第 4 节的建树阶段列表，与
> `post_processing/inference/pipeline.py`、`post_processing/get_json_tree/tree_build.py`
> 的真实代码做双向校验（代码有而文档缺 → 红；文档有而代码没有 → 红），
> 并校验文中引用的模块路径仍然存在。改动流水线阶段、建树顺序或模块路径时，
> 必须同步更新本文，否则 pytest 门禁失败。
>
> 深度展开：TOC 提取与对齐细节见 `docs/toc_tree_pipeline.md`；
> 大文件拆分过程见 `docs/refactor_giant_files.md`；每次输出语义变化记
> `OUTPUT_CHANGELOG.md`。

## 1. 分层架构

依赖方向自上而下单向：`api` 编排调用 `post_processing` 各包，包内不反向依赖 `api`
（`post_processing/inference/pipeline.py` 对 `api.services.worker` 仅做运行时探测，失败即 no-op）。

```mermaid
graph TD
    API[api/ FastAPI + SQLite 任务队列] --> WK[api/services/worker.py 独立 worker 进程]
    WK --> NORM[api/services/normalize.py 输入归一化]
    WK --> INF[post_processing/inference/ VLM 推理 + 动态分块]
    WK --> PTD[post_processing/page_type_detect/ 页面先验 + 条目提取]
    WK --> GJT[post_processing/get_json_tree/ 确定性建树 + TOC 对齐]
    WK --> TB[api/services/tree_builder.py 建树门面]
    TB --> GJT
    INF --> MU[post_processing/model_utils.py Popo 4B 模型加载/生成]
    DE[data_engine/ Task-Oriented 训练数据引擎] -.-> INF
    DOWN[下游消费方 Caly 章节切分 / 九录 MCP 推送] -.-> WK
```

| 层 | 包 / 入口 | 职责 | 无模型? |
|---|---|---|---|
| 服务层 | `api/main.py`、`api/services/worker.py` | 任务受理（JSON/文件夹/ZIP）、进度上报、监控心跳、模型驻留与 MPS 池回收 | — |
| 推理层 | `post_processing/inference/pipeline.py::main` | 四个 VLM 子任务 + 提取阶段，产物为带标签的 blocks | 否 |
| 页面先验 | `post_processing/page_type_detect/` | MinerU page_type 标注 × 启发式交叉验证；TOC/条款/参考文献条目提取（纯正则） | 是 |
| 结构层 | `post_processing/get_json_tree/` | 文档树构建、TOC-正文对齐、条款拆分（纯规则） | 是 |
| 训练侧 | `data_engine/` | 生成训练数据，不在推理路径上 | — |

设计主线：**VLM 只输出四个局部判断（截断、层级、图文、表格合并），全局文档结构
全部由确定性规则构建并纠偏**。规则可测试、可回归（`post_processing/test_*.py`），
模型失败时规则兜底（如 table_merge 的 C1a 规则 override）。

## 2. 端到端工作流

```mermaid
flowchart TD
    A[MinerU OCR 产物<br/>pages blocks + page_type 标注] --> W1[worker Step1 normalize<br/>输入归一化]
    W1 --> W2[worker Step2 run_inference]
    subgraph INFER[inference.main]
        P1[页面先验阶段<br/>page_type 交叉验证 + TOC 页检测] --> P2[VLM 文本截断分析]
        P2 --> P3[VLM 标题层级分析]
        P3 --> P4[VLM 图文关联分析]
        P4 --> P5[表格合并检测<br/>含 C1a 规则兜底]
        P5 --> P6[TOC/条款/参考文献条目提取]
        P6 --> P7[版权元数据 + 标题消解]
    end
    W2 --> P1
    P7 --> W3[worker Step3 build_tree]
    subgraph TREE[build_tree_from_raw]
        T1[树构建 + 噪声清洗] --> T2[页面附属节点 supplements 双写]
        T2 --> T3[node_id 固化]
        T3 --> T4[TOC-正文对齐<br/>link → 垃圾清洗 → 页码归一化<br/>→ 切片过滤 → promote → assign]
        T4 --> T5[back matter TOC 对齐<br/>对齐二轮]
        T5 --> T6[条款级拆分]
    end
    W3 --> T1
    T6 --> OUT[popo_result.json + markdown.md<br/>可选 EPUB / embed_images]
    OUT --> D[下游消费方]
```

worker 的四个步骤各自独立可重跑（`api/services/worker.py::process_task`，
进度百分比区间 15%→85% 对应推理段）；推理阶段的 raw records 由
`chunk_record.py` 落盘，进程被 MPS 回收（`os.execv` 自重启）后文档从干净池重跑。

**闭环通道（M1–M3/R8–R10，不改推理只重制 TOC）**：推理产物落盘后，TOC
质量问题不再重跑推理，而是在规则包（`post_processing/toc_rules/`，规则语义见
`docs/toc-self-learning-loop.md`）下重放上方 TREE 子图：

```mermaid
flowchart TD
    INF2["推理产物 inferred/{doc_id}.json<br/>tasks.inferred_path"] --> RT["POST /tasks/{id}/retoc<br/>override 下重放建树阶段<br/>→ retoc_history 台账"]
    RT -->|打分对比| EV["POST /toc/evaluate<br/>gold 集全量打分 + 防退化门禁"]
    GOLD[("gold 集 gold/{case_id}/<br/>capture → 人工 approve")] --> EV
    INF2 --> INFEREP["GET /tasks/{id}/inferred<br/>404 未知任务 / 409 产物缺或 TTL 过期<br/>（capture 的可复现输入源）"] --> GOLD
    RT --> DI["POST /toc/distill<br/>台账蒸馏 → 全局规则候选"]
    DI -->|候选经人工评审| PACK2["规则包 toc_rules/<br/>default.yaml + override<br/>（树阶段阈值唯一来源）"]
    PACK2 --> TREEIN["建树阶段（上方 TREE 子图）<br/>含 R10 levels.sequence_excluded_patterns<br/>与 numbering 日历护栏"]
    TV["TraceView 内建智能体<br/>call site popo.toc-tune"] --> RT
    EV -->|gate.passed=false 拒收| TV
```

写域：override 只作用于树阶段；任何规则变更必须过 gold 门禁，distill
候选进 `default.yaml` 仍走人工评审 + 全套回归（docs/toc-self-learning-loop.md §3）。

## 3. 推理阶段（inference.main）

下表与 `post_processing/inference/pipeline.py` 中 `_report("<phase>", ...)` 的
字面阶段名双向同步。`{phase}_chunk_size` 等 f-string 动态阶段不单独列行。

| 代码阶段 | 阶段含义 |
|---|---|
| `page_type` | MinerU 标注读取、启发式交叉验证、TOC 页检测与子 TOC 分离 |
| `contd_start` | VLM 文本截断分析开始（自适应分块） |
| `contd_chunk` | 文本截断分块进度（N/M） |
| `contd_chunk_token` | 文本截断当前分块 token 量 |
| `contd_done` | 文本截断完成 |
| `title_start` | VLM 标题层级分析开始 |
| `title_chunk` | 标题层级分块进度 |
| `title_chunk_token` | 标题层级当前分块 token 量 |
| `title_done` | 标题层级完成 |
| `image_start` | VLM 图文关联分析开始 |
| `image_chunk` | 图文关联分块进度 |
| `image_chunk_token` | 图文关联当前分块 token 量 |
| `image_done` | 图文关联完成 |
| `toc_extract` | TOC 条目提取（含条款条目，正则无 VLM） |
| `ref_extract` | 参考文献条目提取 |
| `metadata` | 版权元数据提取与文档标题消解 |

表格合并检测（table_merge）在 `image_done` 之后执行，无独立进度阶段；
其分块与兜底见 `post_processing/inference/filters.py` 与 `post_processing/inference/pipeline.py` 内注释。

## 4. 建树阶段（build_tree_from_raw）

下列函数按代码调用顺序出现在 `post_processing/get_json_tree/tree_build.py` 的
`build_tree_from_raw` 中，同步守卫校验相对顺序：

1. `_clean_tree_noise` — 剔除树构建噪声节点。
2. `add_supplement` — 页眉/页脚/页码/脚注页面附属节点，顶层 `supplements`
   数组与 `tree.children` **双写**（2026-11，见 OUTPUT_CHANGELOG）。
3. `finalize_node_ids` — 在 TOC 对齐引用前固化 node_id ↔ block_ids。
4. `align_toc_and_body` — TOC-正文对齐三阶段（link → promote → assign）；内部
   依次执行年份表格行 run 清洗、页码归一化（印刷页 ↔ PDF 页 offset）、
   切片过滤（`slice_page_range`）、节点分配。
5. `apply_back_matter_toc` — 文末材料（条文说明/附录）自身编号重启，
   对齐后其条目单独存放。
6. `split_clauses_into_nodes` — 条款级文本（X.0.Y）按 TOC 条款条目拆入子节点。

## 5. 关键不变量

- **页码坐标系**：`location.page` / 条目 `page` 为物理 PDF 页；`content_page`
  统一为文档印刷页。跨坐标系换算只发生在 `_normalize_toc_pages`；
  `toc_data["metadata"]["slice_page_range"]` 给出正文覆盖的物理页边界。
- **确定性优先**：新增/迁移能力走显式映射与 `__init__.py` 导出，
  不做运行时注册；私有 helper 导出面由 `test_compat_surface.py` 钉住。
- **进程边界**：模型只驻留 worker 进程；单文档推理必须幂等可重放
  （`chunk_record` 续跑 + MPS 池回收自重启）。

## 6. 维护契约

| 你改了什么 | 必须同步 |
|---|---|
| `_report` 阶段增删改名 | 第 3 节阶段表（守卫双向校验） |
| `build_tree_from_raw` 阶段顺序 | 第 4 节列表（守卫校验相对顺序与集合） |
| 模块拆分/移动 | 第 1、2 节图与路径引用（守卫校验路径存在） |
| 输出 JSON 语义 | `OUTPUT_CHANGELOG.md`（既有约定）+ 如涉及结构层再补本文 |
| 交接物 `middle_json.json` 的字段契约 | `docs/mineru-boundary.md`（正本：MinerU 仓 ADR-0046，两仓同轮提交） |
