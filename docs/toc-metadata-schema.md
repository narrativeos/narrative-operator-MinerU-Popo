# TOC 元数据标准结构(结构树 × 修订谱系)— 设计稿

> **状态**: 草案,待评审定稿;定稿前不动代码。
>
> **目标**: 从 TOC 出发,把文档解析产物整理为一套有主键、可版本化、可挂接
> 一切下游元数据的**标准元数据结构**。核心主张: TOC 树是文档的主键
> (spine),其余一切按目录节点 id 挂上去;retoc/自学习闭环的产物因此从
> "被覆盖的结果"升格为"可追溯的修订史"。
>
> **关联文档/代码**:
> - `docs/toc-self-learning-loop.md` — 闭环机制(本文定义其**产物形态**,
>   §2.4 存储结果形状、§2.7 retoc 台账是本文 L4 的前身)
> - `docs/toc-standard.md`(初版定稿 v1.0) — 质量标准;其指标落在本文 L4 `metrics`
> - `api/services/retoc.py` + `api/services/queue.py`（`retoc_history`）
> - `post_processing/toc_structure.py` — 两个 sidecar schema 与纯函数实现（M4-A）
> - `post_processing/get_json_tree/node_ids.py` — 既有的确定性 node_id 机制
> - `post_processing/page_type_detect/toc_entries.py` — TOC 条目字段来源
> - DocVortex `schema.py` — 协议身份惯例(`schema` + `schema_version` +
>   `extensions`,`DocumentMetadata`)
> - 架构约束以 `AGENTS.md`「DocVortex 与 MinerU 的文档架构」为准

---

## 1. 定位:从产物到骨架

现状: TOC 是流水线末端的一个输出(`result.tree` / `result.toc`),每次
retoc **就地覆盖**,历史轮次只活在旁路台账 `retoc_history` 里。标准结构
要做两个升格:

1. **TOC 树升格为主键** — 内容单元、素材、切面都以目录节点 id 寻址;
2. **结构决策升格为修订** — 每一轮 retoc 追加一条 revision(规则包指纹 +
   overrides + 指标 + 层级 diff),而不是抹掉上一轮。

这不是新能力,是把 retoc 已经在做的事(证据不可变、结构可重算)写进
数据契约,让"改规则只重制 TOC、不重加工"从行为约定变成 schema 不变式。

## 2. 设计公理(不变式)

| # | 公理 | 现状依据 |
|---|---|---|
| A1 | **证据与决策分离**: 内容证据(elements JSON、block UUID、素材)不可变;结构树与修订史可重算。重放永远从证据出发,永不改写证据 | retoc 从 `inferred_path` 重放 `build_tree_from_raw`,从不触碰推理产物 |
| A2 | **稳定 node_id**: 每个目录节点有跨 revision 稳定的 id;revision 间 diff 按 id 对齐,标题 LCS 只作展示与兜底 | 现 `_level_diff` 按规范化标题对齐,同标题多处即歧义——id 化消除它 |
| A3 | **协议身份继承**: 每段 schema 携带 `schema` + `schema_version`,宿主扩展进 `extensions` 并 `extra="forbid"` 校验 | DocVortex `DocumentModel` / `MinerUMetadata` 惯例 |
| A4 | **修订只追加**: revisions 数组 append-only,无人改写历史;审批的对象就是"追加这一条" | §2.6 智能体写域(写操作唯一且经人审批) |

## 3. 分层契约

```
L0 身份 Identity ──► L1 结构树 Structure ──► L2 内容归属(派生)
                          │
                          ├──► L3 切面 Facets(summary/keywords/chunk…, key=node_id)
                          └──► L4 修订谱系 Revisions(规则指纹/overrides/指标)
```

### L0 身份 — 复用,不新造

直接引用现有 `metadata`(`docvortex` 的 `DocumentMetadata`: `file_suffix`
+ `producer{name,version}` + `document`),外加任务侧既有的 `doc_id` /
`task_id` / 源文件 sha256。标准只要求: 一切引用文档身份之处用同一组键,
禁止各产物自造文档标识。

### L1 结构树 `<doc_id>.structure.json`(新增文件,主产物)

```jsonc
{
  "schema": "popo.structure",
  "schema_version": "1.0",
  "doc_id": "shandong_nianjian2019",
  "head": 6,                          // 当前生效 revision 号
  "nodes": [
    {
      "node_id": "f9f1895e-f398-56f0-9503-…",  // 树内既有 uuid5，见 §4
      "title": "大事记",               // 现 TOC entry 的 title
      "level": 1,
      "parent_id": null,
      "anchors": {
        "page": 12,                    // 标题所在页（覆盖范围由 derive_page_ranges 派生，M4-B 已落地）
        "block_ids": ["…"],            // 标题块的 MinerU block id，证据可追溯
        "toc_entry": {"origin": "大 事 记 …", "page_system": "arabic", "page": 3}
      }
    }
  ],
  "extensions": {}
}
```

- 字段全部来自现状的**并集**： `title/origin/level/page/content_page/
  page_system` + tree 节点的层级/父子关系；新增的只有 `node_id`、
  `parent_id`、结构化 `anchors`。决策置信/信号详情仍留在 tree 阶段的
  `vlm_decisions`，由 revision 的 diff `reason` 携带，不在结构里存第二份
  （M4-B 评估结论：暂不入结构，维持由 diff reason 承载）。
- 与 MiddleJson 的关系是**并列引用**，不是嵌入（见 §5）。

### L2 内容归属 — 派生视图,不另存

block/图/表 → node_id 的归属**不复制存储**,由标准钉死派生规则: 按文档
阅读序,每个 block UUID 归入 `anchors.page_range` 覆盖它的最深节点。
现 link→promote→assign 三阶段算的就是这个;标准把它从过程字段固化为
可重算的派生函数,避免第二份真值。

### L3 切面 Facets — key = node_id

摘要、关键词、chunk、译文等每类切面声明 `key: node_id`,天然获得
"按章节寻址、按章节重算"。注意与 `chunk_record.py` 的分工: 该模块的
content-addressed key(task+prompt 哈希)是**缓存回放轴**,保持不变;
node_id 是**结构地址轴**,新增挂接,两轴不得混用。

### L4 修订谱系 `<doc_id>.revisions.json`(新增文件)

```jsonc
{
  "schema": "popo.revisions",
  "schema_version": "1.0",
  "doc_id": "shandong_nianjian2019",
  "revisions": [
    {
      "rev": 1,
      "at": "2026-11-25T…Z",
      "source": "baseline",           // baseline | user | agent（distiller 只提案，从不写 revision）
      "rule_pack": {"pack": "default", "schema_version": "…", "fingerprint": "…"},
      "overrides": {"levels.inference.mode": "viterbi", "…": "…"}, // 展平形,同台账
      "level_diff": [{"node_id": "n:…", "old": 2, "new": 3, "reason": "viterbi …"}],
      "metrics": {                    // 名字与 toc_eval 打分器一致
        "coverage": 0.97, "level_accuracy": null,
        "level_jump_violations": 9,
        "noise_rate": 0.50, "l1_share": 0.78, "max_depth": 4   // 标准草案新增,先报告不门禁
      }
    }
  ],
  "extensions": {}
}
```

- 这就是 `retoc_history` 台账行的**升格入册**: 台账继续做蒸馏原料
  (跨文档聚合视图),revisions 做文档内谱系(单文档真相)。两处同源,
  由同一次 retoc 写入,不互抄。
- `level_diff` 按 node_id 对齐(A2),取代现按标题对齐的
  `{block_index, title, old, new, reason}`;旧形状在 retoc 响应里保留一个
  过渡期,兼容 `popo.toc-tune` 工具面。
- 存储有界: 每条 revision 只存决策(overrides + diff + 指标),不存整树;
  树只保留 head。需要完整快照的 case(已批 gold)显式 `pinned: true`。

## 4. node_id 规则（复用树阶段既有机制，不再造第二个）

树节点**已经**携带确定性 id： `get_json_tree/node_ids.compute_node_id` —
按排序去重的 block_ids 集合做 uuid5（类型前缀防碰撞，碰撞按文档序
`#k` 决定性重哈希），`finalize_node_ids` 在树装配完成后统一重算，TOC
对齐已经在引用它。结构层**直接采用**，不另起标题哈希。

对照 A2 的要求：

- 调层级 = block 集不变 ⇒ id 不变 ✓
- 重挂树 = block 集不变 ⇒ id 不变 ✓（威海志 编>章>节 重建不蒸发子树 id）
- 纯改标题文本 id 也保持，diff 以 title 字段变化呈现而非 remove+add——
  比本稿早先的 title+page 哈希方案更稳，已采用
- 同标题跨页天然由 block id 区分；`id_level_diff` 对无 id 条目退化为
  标题全文匹配

## 5. 落位:并列文件,不进 MiddleJson extensions

| 方案 | 判断 |
|---|---|
| MiddleJson `extensions["structure"]` | ✗ 结构树按 revision 独立演化,嵌进内容协议会把两个版本轴搅在一起;retoc 还得重写整个 MiddleJson(大文件、违背"只重制 TOC") |
| **并列 sidecar 文件**(本稿) | ✓ MiddleJson 保持纯内容协议;§2.4 钉死的存储结果形状**一个字节都不用动**,新契约完全增量 |

schema 定义归属按架构规则走: 若未来要进统一文档协议再上收 DocVortex;
现阶段 `popo.structure` / `popo.revisions` 是产品层 schema,定义与校验
(严格 Pydantic,`extra="forbid"`)放 Popo 仓库,沿用 DocVortex 的协议
身份惯例。

## 6. 分期

- **M4-A（契约落地，已完成）**： 两个 sidecar schema + node_id 进结构
  产物；retoc 追加 revision；打分器在双方都携带 id 时按 id 对齐。详见 §9。
- **M4-B（挂接，本期完成）**： L2 派生函数与 L3 切面 key 规则实现；chunk_record
  记录上补 `node_id` 标注；capture 流程同时产出 structure+revisions，
  gold case 获得按节点 diff。详见 §10。
- **M4-C(消费，本期完成)**: TraceView 目录面板显示当前 rev 与质量徽章
  (来自 L4 `metrics`),revision 历史可浏览,一键"按此 rev 重放";
  `get_toc_quality` 改读 revisions。详见 §11。

分期纪律同闭环文档: 每期默认包/默认行为零改动,新增字段纯增量,门禁
报告字段名与打分器同源。

## 7. 待裁决的开放问题

1. **层级深度上限**: 威海市志大事记 编>年>条目 到 L12–13 暴露的问题——
   **已裁决**：标准不设深度上限，max_depth 仅报告（toc-standard §3）；
   viterbi `max_depth=5` 保持为推断参数而非结构契约，显示截断归 TraceView
   消费端；
2. **metrics 完备集**: `noise_rate`/`l1_share`/`max_depth` 是标准草案的
   新增提案，先只报告；**已裁决**：四本校准基线与晋升规则见
   toc-standard §5——REPORT 指标连续两次在 level_accuracy 未失守时抓到
   真实退化才晋升进 thresholds；
3. **过渡期长度**: retoc 响应中旧形状 `level_diff` 何时退役(取决于
   `popo.toc-tune` C# 工具面同步节奏)；仍开放；
4. **gold 与 revisions 的联动**: **已裁决：不做 pinned 树快照**。同包+同输入
   replay 字节决定（R10→R13 实测）；规则变更时 gold 的机器字段（node_id）
   随 commit 迁移、人工核准字段（title/level）永不迁移（R14 先例）；
   双保险改记为流程纪律：每轮规则变更附四本门禁读数；
5. **多语/双版本文档**: 一棵树还是每语言一棵树共享 anchors——现有
   bilingual TOC 回归(`test_bilingual_toc.py`)先行语料化后再定；仍开放。

## 9. M4-A 实现状态与验证（2026-11-25）

契约落地完成，默认行为零改动，全部产物纯增量。

### 9.1 新增/改动文件

| 文件 | 内容 |
|---|---|
| `post_processing/toc_structure.py` | **新增**。`popo.structure`/`popo.revisions` 两个 schema 常量与文件名规则、`build_structure`（node_id 直接读树节点既有 uuid5）、`validate_structure`、`init_revisions`/`load_revisions`（损坏或 doc_id 不符即抛错）、`append_revision`、`id_level_diff`、`structure_metrics`（level_jump_violations / l1_share / max_depth，jump 语义与 scorer 同源；noise_rate 需 gold，暂不出）。纯 stdlib、`__all__`、无 import 副作用 |
| `api/services/retoc.py` | `_record_sidecars()`：每次重放向 tree_dir 追加一条 revision 并原子重写 structure；台账编号取自既有谱系；level_diff 按 node_id 对齐；tree_dir 缺失（TTL 过期）时 revision 只进响应、两 flag 为 false；任何异常吞掉记日志，重放本身永不因 sidecar 失败。响应 `artifacts` 新增 `structure`/`revisions`/`revision` 三键 |
| `api/services/worker.py` | 完成链路在 `build_tree` 后写 rev 1（`source="baseline"`）+ structure；失败不影响文档产出 |
| `api/models.py` + `api/main.py` | `RetocRequest.source: Literal["user","agent"]`（缺省 user，非法值 422）透传给 `retoc_task` |
| `toc_eval/score.py` | `extract_title_sequence` 在树节点带 id 时输出 `node_id`；`_entries_match`：双方都有 id 时 id 单独裁决，否则原 title-LCS 回退 |

### 9.2 语义要点

- retoc 顶层 `level_diff` 保持 title 对齐（C# 工具面兼容，见 §7.3）；
  只有 revision 内的 diff 按 node_id 对齐。
- 旧任务首次 retoc 从 rev 1 起谱（`source` 取请求值），baseline 谱系
  自完成链路起算——文档化行为，非缺陷。
- 每次重放（含 no-op）都追加一条 revision：谱系是事实记录，不做去重。
- MiddleJson 与 `save_task_result` 存储形状一字未动（§2.4 契约保持）。

### 9.3 测试

- 新增 `post_processing/test_toc_structure.py`（6 例：schema 身份、
  build/validate 往返、revisions 损坏与 doc_id 不符抛错、append 编号
  与谱系一致、id_level_diff、structure_metrics）。
- `api/test_retoc.py` +2：重放落 sidecar 且台账↔谱系编号一致；
  非法 `source` 422。既有 artifacts 全等断言两处改为子集断言。
- 定向 `test_toc_structure`+`test_toc_eval`+`test_retoc` **29 passed**；
  `post_processing`+`api` 全量 **466 passed**（M3 基线 457，+9）。

## 10. M4-B 实现状态与验证（2026-11-25）

挂接完成，默认包/默认行为零改动，全部字段纯增量；node_id 两轴分工（回放轴
不变、结构地址轴新增）按 §3 L3 执行。

### 10.1 新增/改动文件

| 文件 | 内容 |
|---|---|
| `post_processing/toc_structure.py` | L2 派生函数：`derive_page_ranges(structure)`（前序遍历，父先于子；无后继则末端开口；page 取 `anchors.page`）、`page_attribution(structure)`（page→node_id，最深节点按序列序胜出，开口末端钉在谱系最大页）、`node_id_for_page(structure, page)`。仍是纯 stdlib |
| `post_processing/chunk_record.py` | `annotate_chunk_records(raw_doc_dir, structure)`：给 chunk 记录补 `node_ids`（阅读序去重，落在谱系观察页内；幂等）。content-addressed key 回放轴一字未动 |
| `api/services/retoc.py` | `_record_sidecars()` 增 chunk 回填：经 `_chunk_records_dir(inferred, doc_id)`（`<inferred dir>/raw/<stem>`，inferred 为空短路）调 `annotate_chunk_records`；artifacts 新增 `chunks_annotated`（整数计数）；revision `metrics` 现为 `{**structure_metrics, "numbering": numbering_report(new_seq)}`——toc-standard §6 的挂入建议落地 |
| `post_processing/toc_eval/capture.py` | capture 同时产出 `structure.json`（spine_id=doc_id，缺省退 case_id；head=1）+ `revisions.json`（单条 baseline rev：`rule_pack` 取默认包 `pack_info`，`level_diff=[]`，`metrics` 含 numbering）；含 patch 路径在内一律在默认包下 replay（结构产物是确定性管线的产品，patch 只活在 expected.json） |
| `post_processing/toc_eval/score.py` | `score_case` 新增 `node_diff`：expected 非空且全部带 node_id 时按 `id_level_diff(expected, produced)` 逐节点对齐；否则 `None`（R10 时代 gold 无 id，不能假装对齐） |

### 10.2 语义要点

- 派生不另存：page 归属只在需要时由 structure 重算，不新增第二份真值（§3 L2）。
- 标注失败（目录缺失/损坏）不影响 chunk 记录本体：回填失败记 0，重放链路照常。
- gold 无 id 的旧 case：`node_diff=null`，报告层区分“无 id 不对齐”与“零差异”；
  新 capture 的 expected 携 id，`node_diff` 生效。
- 每次 retoc 都重新标注（幂等），不新增文件：node_ids 直接写回既有 chunk 记录。

### 10.3 测试

- 新增 `post_processing/test_chunk_record_nodes.py`（5 例：pages/range 两种页字段
  形态下的标注往返、幂等、标注后记录仍可回放（回放轴不变）、缺页字段与
  非记录文件不动、空目录/缺 spine 短路）；`test_toc_structure.py` 新增 6 例
  L2 派生（兄区间与开口末端、最深覆盖胜出、开口钉在 spine 最大页、
  无页节点跳过、真实 build_structure 产物、空结构；含 `next_page[i]`
  含自身索引的边界）；retoc/toc_eval 补 sidecar 与
  `chunks_annotated`/`node_diff` 断言。
- `post_processing`+`api` 全量 **498 passed**（M4-A 基线 466）。

## 11. M4-C 实现状态与验证（2026-11-25）

消费端落地，服务端只新增两个只读端点，写路径与门禁一字未动。

### 11.1 新增/改动文件

| 文件 | 内容 |
|---|---|
| `api/main.py` | `GET /tasks/{task_id}/toc/revisions`（谱系账本原文）与 `GET /tasks/{task_id}/toc/structure`（骨架原文）；404=任务未知，409=sidecar 缺失（任务早于 M4-B 或工作目录已过 TTL），500=账本损坏（绝不重新初始化） |
| `api/services/retoc.py` | `read_lineage(task_id)`：定位并校验 revisions sidecar，损坏即抛，不静默降级 |
| TraceView `Caly.Core/Services/PopoService.cs` | `FetchTocLineageAsync`（404/409→null）、`RetocTaskAsync`（面板重放）、纯函数 `ParseTocLineage`（head=最大 rev；扁平 dotted overrides 展成嵌套树）、`NestRuleOverrides`；模型 `PopoTocLineage`/`PopoTocRevision` |
| TraceView `PopoAnalysisViewModel` + `TocRevisionEntryViewModel` + `PopoAnalysisView.axaml` | TOC 面板头部谱系徽章（rev · 指纹 · 跳变 · 编号 · 重放次数）+ 历史列表（新→旧）+「按此 rev 重放」确认式按钮；页内树不可变，重放只改服务端并刷新谱系 |
| TraceView `TocRuleTuningTools` | `get_toc_quality` 输出增 `lineage`：revisions_total/head + 最近 5 次重放（rev/at/source/fingerprint/level_diff 计数/紧凑 metrics）；numbering 只回 `violations_count`，绝不回抄 violations 数组 |

### 11.2 语义要点

- 重放即谱系追加：面板与 agent 走同一 `/retoc`，`source` 分别为 user/agent；
  重放本身成为新的 head rev（append-only，无覆盖语义）。
- 无谱系是正常状态（任务早于 sidecar 或已过期），消费端显示"谱系未开账"，
  不作为错误；账本损坏才是错误，且服务端拒绝带病出账。
- 质量徽章直接读 head revision 的 `metrics`（level_jump_violations /
  numbering.violations_count），与门禁同源；REPORT 指标只提示、不拦截。

### 11.3 测试

- 服务端 `api/test_retoc.py` 新增 4 例（端点往返、404/409、损坏账本 500
  且不重写文件）；`api`+`post_processing` 全量 **502 passed**（M4-B 基线 498）。
- TraceView `Caly.Tests` 新增 `PopoTocLineageTests`（7 例：字段映射、head 取
  最大 rev、dotted→嵌套、编号违规独立触发关注、空/缺账本、坏 JSON、行模型
  截断）与 2 例 `RenderLineageSummary`（recent 上限 5、violations 数组不回抄）；
  全量 **546 passed**。
