# TOC 自学习闭环架构(规则包 × gold 集 × 内建智能体)

> **目标**:让 TOC 层级质量可以被持续、安全地改进——内置智能体或用户发现
> 质量不佳时,**改规则而不是改代码**,只对当前文档重放 TOC/tree 阶段,
> 并立刻用 gold 集验证"是否修好了这篇、是否弄坏了别的"。
>
> **关联代码**:
> - `post_processing/toc_rules/` — 规则包(声明式 YAML,版本化,可覆盖)
> - `post_processing/toc_eval/` — gold 集语料与打分器(回归门禁)
> - `api/services/retoc.py` + `POST /tasks/{id}/retoc` — 单文档 TOC 重放端点
> - `POST /toc/evaluate` — gold 集回归门禁端点
> - TraceView `Caly.Core/Services/Agent/TocRuleTuningTools.cs`(call site
>   `popo.toc-tune`)— 内建智能体的调参工具面
> - 既有文档:`docs/toc_tree_pipeline.md`(五环节流程)
>
> 本文定义组件边界与数据契约;实现必须遵守 `AGENTS.md`(确定性优先、
> `__all__` 显式导出、类型注解、无 import 期副作用)。

---

## 1. 为什么这条闭环在这里是"现成"的

1. **tree 阶段是纯规则重放器**:`build_tree_from_raw(raw_data)` 不调 VLM,
   输入只是 infer 阶段的 elements JSON(VLM 草稿 level 已烘在 `block["level"]`)。
   规则变了只需要重跑它,秒级、可复现。
2. **每条层级决策都有审计**:tree 输出携带 `vlm_decisions`(每标题的
   signals/confidence/reason),`vlm_corrections.json` 汇总 correction_rate。
   这是 gold 集打分与规则归因的原料。
3. **TraceView 的 call-site 框架已就位**:`AgentCallSiteDefinitions` +
   工具白名单 + deny-by-default 审批(`AgentCallSiteFactory`),新增智能体
   只需注册一个站点与工具集。

缺口由本架构补齐:规则外置(toc_rules)、质量度量与语料(toc_eval)、
重放与门禁端点(retoc/evaluate)、智能体工具面(TocRuleTuningTools)。

---

## 2. 组件与契约

### 2.1 规则包 RulePack(`post_processing/toc_rules/`)

- 声明式 YAML。`default.yaml` 是唯一默认实现,**必须逐值等于外置前的
  代码常量**——默认包下现有全部 `test_toc_*` 回归必须原样通过。
- 每个可外部化规则有稳定 `rule_id`(dot-path),例如:
  - `signals.confidence.toc|numbering|pattern|consistency|vlm|demote`
  - `signals.pattern.appendix_re` / `back_matter_titles` / `standard_number_re`
  - `alignment.linked_score_min`(0.85)/ `alignment.lcs_threshold`(0.70)/
    `alignment.max_toc_depth`(5)/ `alignment.back_matter_page_tolerance`(10)
  - `levels.top_level_unnumbered_re` / `levels.fallback_depth_table`
  - `linking.garbage_keywords` / `linking.excluded_title_patterns`
- 消费方**在调用期取值**(正则按 `(pack, rule_id)` 缓存编译),不得在
  import 期固化——这是覆盖生效与避免 import 副作用的前提。
- 作用域:进程默认 = `default.yaml`;单次运行可用
  `toc_rules.use_pack(overrides)` 上下文注入。`build_tree_from_raw`
  是全链路唯一注入点,所有信号/阈值都经它生效。
- 规则包只**重排既有确定性规则的参数与词表**,不引入注册表/反射等动态机制。

### 2.2 gold 集(`gold/`,gitignore 之外按需入库)

- 一个 case = 目录 `gold/<case_id>/`:
  - `input.json` — elements JSON(`{blocks, toc}`),即 infer 阶段产物;
  - `expected.json` — 人工确认的期望 `{entries: [{title, level, page}]}`;
  - `source.json` — 出处(doc_id/task、来源: capture | promoted-agent-patch
    | curated),供语料溯源。
- `gold/manifest.json` — case 列表 + 文档类别 + 阈值:
  `{"schema": 1, "thresholds": {"coverage_min": 0.95,
  "max_regressions": 0}, "cases": [...]}`。case 条目带 `role`:
  gold(默认,进聚合与回归通道)或 sentinel(自反 capture,只做漂移
  报警,不进门禁;R22 C1)。
- 语料增长来源(飞轮):
  1. `toc_eval.capture` 从当前 `inferred/{doc_id}.json` 快照,人工确认后入库;
  2. TraceView 内智能体经人审批的 `TocAlignmentPatch` / 规则调整,
     其 input + 补丁产物由客户端回传入库;
  3. 人工整理的疑难文档（即现有 `test_toc_*` 内联用例的语料化）。
     真实任务的 capture 入口是 `GET /tasks/{id}/inferred`：它直接回传
     retoc 重放所用的同一份推理产物，capture 下来的 `input.json` 与
     源任务逐字节同形；未知任务 404，产物缺失或工作目录 TTL 过期 409。

### 2.3 打分器(`post_processing/toc_eval/score.py`)

- 对每个 case:用指定规则包跑 `build_tree_from_raw` → 从 tree/toc 提取
  标题→level 序列 → 与 `expected` 对比(标题按 LCS ≥ 0.85 对齐)。
- 指标:
  - `level_accuracy` — 对齐命中标题的 level 正确率;
  - `level_jump_violations` — 文档序相邻跳级(Δ>1)次数;
  - `coverage` — 期望条目被 tree 覆盖的比例;
  - `eds` — level 序列编辑距离 / max(len)(1−)归一。
- 门禁语义(R22 C1 裁决,替换旧 level_accuracy 绝对阈值):硬门 =
  approved 且 role=gold 的 case 聚合 `coverage` ≥ `coverage_min`
  (默认 0.95);candidate 相对 **基线包** 逐 case 比较,gold-role 的
  approved case 任何 `coverage` 或 `level_accuracy` 下降即
  `regressed=true`,超过 `max_regressions` 即 FAIL;`level_accuracy`/
  `eds` 降为趋势指标——只上报不设绝对下限(见 R22 段:层级税制差使
  绝对正确率结构性不可达);sentinel-role 的漂移只上报
  `aggregate.sentinel_drift`。报告 = 逐 case 指标 + diff + PASS/FAIL。
  报告 JSON 同时落盘,供智能体与 UI 读取。

### 2.4 重放与门禁端点(已实现)

- `POST /tasks/{task_id}/retoc {rule_pack?, overrides?}` —
  读任务留存 `inferred_path`(`api/services/queue.py` SCHEMA_VERSION=5,
  tasks 表新增列;旧任务无该列时返回 409 "no stored inference product"),
  在 `use_pack` 内重放 `build_tree_from_raw`,就地更新 DB result 与已存在的
  tree JSON/markdown 工件,返回
  `{task_id, doc_id, tree, toc, level_diff: [{block_index, title, old, new, reason?}],
  rule_pack: {pack, schema_version, fingerprint}, artifacts: {tree_json, markdown, ...}}`。
  有层级变化时 result 附 `retoc_note`(EPUB 工件**不**重渲染)。
  错误映射经 `RetocError.status_code`：404 无任务 / 409 状态或产物不可用 /
  400 override 校验失败。M4-A 起，`artifacts` 额外携带 `structure`/
  `revisions`/`revision`（sidecar 产物与本次 revision，见元数据结构文档 §9），
  每次重放在 tree_dir 谱系中追加一条 revision，失败不影响重放本身。
- `POST /toc/evaluate {rule_pack?, overrides?, baseline?}` — 对 gold 目录
  全量打分,返回 `{gate: {passed, reasons}, thresholds, aggregate: {regressions, ...},
  cases: [{case_id, baseline: {level_accuracy, ...}, candidate: {...}, regressed}],
  fingerprint}`。**这是任何规则修改生效前的唯一通道。**

### 2.5 全局层级推断与信号开关(M2,已实现)

逐点 fuse 每题独立决策,局部最优可能与邻居矛盾产生跳级/错误平铺。
M2 增加一条可选的全局路径,与逐点路径共存,由规则包开关选择:

- `levels.inference.mode`(enum `pointwise|viterbi`,默认 `viterbi`,R10 转正;
  M2 上线时默认 `pointwise`):
  `pointwise` 与 M1 逐字节一致;`viterbi` 在建树后按文档序对全部标题跑
  Viterbi(`vlm_viterbi.infer_levels_viterbi`),返回与逐点同形的
  `(tree, decisions)`,决策 reason 携带 `viterbi level … path score …`。
- 发射/转移模型:候选层级的发射 = 信号一致计 +conf、不一致计
  -conf×`levels.viterbi.disagree_penalty`;转移 = 同级 0、恰深一级
  +`transition.deeper_one`、更深跳级 `transition.deep_jump`、任意回浅 0。
  层级上限 `levels.viterbi.max_depth`(1..8,信号建议更深时动态加宽)。
- demote 门控与逐点 fuse 语义完全一致(最高置信信号判负才降级,
  TOC 0.95 仍压过编号样式 0.90);全局路径永不把元数据升回头标题。
- S6 = PDF 书签(`signals.bookmarks.enabled`,默认 off):推理阶段由
  `inference.pipeline._extract_pdf_bookmarks`(fitz.get_toc,非 PDF/无书签/
  非法内容一律空)产出,非空时持久化到 elements JSON 的 `bookmarks`
  字段,retoc 重放直接可用、无需源 PDF。置信 `signals.confidence.bookmarks`
  (0.92,介于 TOC 与编号之间)。
- S7 = 标题块几何(`signals.geometry.enabled`,默认 off):按标题文本节点
  location bbox 高度的 max 作字号代理,全文标题高度以 15% 相对容差聚类、
  从大到小排名即层级。置信 `signals.confidence.geometry`(0.60)。
- 两个开关默认 off ⇒ 默认包行为与 M1 逐字节一致;开启必须经 gold 门禁。
  无 TOC 分支的 viterbi 路径需显式 `rebalance_tree` 重挂树(已接线)。

### 2.6 TraceView 内建智能体(call site `popo.toc-tune`,已实现)

工具面(全部经 `AgentCallSiteFactory` deny-by-default,
`TocRuleTuningTools.Create` 工厂;`retoc_document` 在
`ApprovalRequiredTools` 中,唯一写操作):
1. `get_toc_quality` — 当前文档的跳级数/低置信条目/决策摘要(本地 + result);
2. `propose_rule_override{patches}` — 确定性校验(`TocRuleOverrideValidator`,
   与服务端 `RULE_SCHEMA` 同表):白名单 rule_id、类型/区间、正则可编译;
   非法即拒绝并一次列全全部错误;
3. `evaluate_rules{override?}` — 调 `/toc/evaluate`,返回门禁报告;
4. `retoc_document{override?}` — 调 `/tasks/{id}/retoc`(写操作,**人审批**)。

闭环次序(写进站点 instructions):
**先 evaluate(带 override)→ 零回归才允许 retoc → 人确认后才落盘 override/
补丁**。智能体无权修改全局规则包文件;全局包变更走代码评审。

上下文接线(`AgentToolContext`,UI 入口填充,工具不碰 DI/设置):
- `popo.toc_tune.base_url` — 来自 `CalySettings.PopoBaseUrl`(缺省回退
  `PopoService.DefaultBaseUrl`);
- `popo.toc_tune.task_id` — 由 `PopoJsonService.TryReadTaskId` 从项目
  `popo/popo_result.json` 包装格式的顶层 `task_id` 读出;缺失时
  `retoc_document` 拒绝、`get_toc_quality` 保持只读本地;
- `popo.toc_tune.session` — 工厂回写的 `TocRuleTuningSession`,UI 运行后
  读取 `AcceptedOverride` 展示。

UI 入口与闭环交互(`PopoAnalysisView` 工具栏"TOC 规则调优 (Agent)"按钮 →
`AnalysisViewModel.RunTocTuneAgentCommand`,与 popo.toc-align 入口同区):
- 只读三步(get_toc_quality / propose_rule_override / evaluate_rules)无弹窗直接运行;
- `retoc_document` 触发时通过传给 `RunAsync` 的 approver 弹
  `ConfirmationDialog`(标题"智能体重写目录",展示工具名、站点与参数摘要
  含 override JSON);拒绝或缺少弹窗服务均 fail-closed,模型收到明确拒执结果;
- 运行结束后"智能体执行轨迹"折叠面板逐行展示 ToolTrace,末行为
  本轮 accepted override。

### 2.7 corpus 蒸馏(retoc 台账 → 全局规则候选,M3,已实现)

把"多份文档反复出现的 per-doc override"聚合为**只读的全局规则包候选
提案**,供人评审;蒸馏器永远不写规则包、不自动提升(§3/§4 写域承诺不变)。

**台账(`api/services/queue.py`,`retoc_history` 表,SCHEMA_VERSION 6)**:
`retoc_task` 在 overrides 展平后非空时写一行
`{task_id, doc_id, overrides(展平 rule_id→value), fingerprint(包指纹),
level_changes, created_at}`;无 override 的重放不留行。展平形式由
`toc_rules.flatten_overrides` 规范化(嵌套/点号入、点号出),`nest_overrides`
为其逆变换(门禁重放前把候选还原为 use_pack 可合并的嵌套形)。存储结果
形状不变(§2.4 钉死),台账是旁路。

**蒸馏器(`post_processing/toc_eval/distill.py`,纯函数)**:
`distill(records, gold_doc_ids) -> {ledger_size, docs, candidates[]}`。
每 (doc, rule) 取**最后一条**记录的取值;按**精确值**分组计数
(不做容差聚类,保证同台账必得同结果;平票:数值取小、enum 取 schema
序前、bool 取 False、其余按 JSON 键序)。候选字段:
`{rule_id, value, support(支持的去重文档数), docs(≤10 证据),
conflict_ratio(1−胜出份额), mean_level_changes, gold_evidence(支持者中已
入 gold 的文档数), promotable, notes}`。阈值是蒸馏侧策略、不入规则包:
`MIN_SUPPORT=3`、`MAX_CONFLICT=0.4`、`EVIDENCE_DOCS_CAP=10`;
`promotable = support≥3 且 conflict≤0.4 且值≠默认包现值`。
`approved_gold_doc_ids(gold_dir)` 从 approved 用例的 `source.json.doc_id`
取 gold 文档集,仅作证据标注。

**端点(`POST /toc/distill`)**:`{gold_dir?, top?=3}` →
`{ledger_size, docs, candidates}`;对前 `min(top,5)` 个 promotable 候选逐个
以单规则 override 跑一遍 `evaluate_gold`,附紧凑 `gate =
{passed, reasons, regressions, level_accuracy}`。只读端点,无审批。

**TraceView**:工具面(§2.6)追加第 5 个只读工具
`distill_rule_candidates{top?}`(不在 `ApprovalRequiredTools`),instructions
第 (6) 步声明其提案性质;提升(把候选值改进 `default.yaml`)仍只经人
工代码评审 + gold 门禁。per-doc 台账到 corpus 语料的进一步回放(gold
候选捕获联动)留给后续分期。

### 2.8 同类型同级对齐(`levels.sibling_align`,已实现)

**规则(`post_processing/get_json_tree/sibling_align.py`)**:pointwise
融合与 viterbi 都以逐点推断为主,同一编号类型类的两个标题(都是
第X章、都是 1.1 型…)仍可能因局部信号分歧落到不同层级(兄弟漂移,
如第一章→L2、第二/三章→L1)。本 pass 确定性收敛:按类签名分组
(复用 `page_type_detect` 的 `_GENERIC_NUMBERING_RE` + `_structure_signature`,与其余层级信号同源;
第X编/第X卷已在类型层收编进共享 regex(R19),aligner 内的
`_BIAN_JUAN_RE` 仅保留为共享 regex 漏配畸形 token 的兼容兜底),
类成员≥2且层级种数≥2 → 全员收敛到多数层级;平票取文档序最先出现
的层级。被移动的节点产出 `LevelDecision`(signal source `sibling`,
reason `sibling align (类签名)`),retoc 的 level_diff 与 TraceView 对照
overlay 按同一通道展示。

**接线(`tree_build.build_tree_from_raw`)**:TOC 分支在
`apply_back_matter_toc` 之后、`rebalance_tree` 之前(嵌套由随后的
rebalance 重挂);无 TOC 分支在 `apply_back_matter_toc` 之后由管线统一
**无条件** `rebalance_tree`(§2.9 F01 构造即重挂,无移动时为恒等重建)。

**已知限制**:不做跨类 rank 约束——两个类的多数层级若落在同一层,
本 pass 不介入,类间顺序仍由上游推断决定(留给 gold 观察)。

**默认与门禁**:`default.yaml` 默认 `sibling_align: true`(R17 转正:
R15/R16 实例粒度类作用域+R18 序列一致性守卫修复后四例 gold 按新默认包
重 capture 全部 1.0,见 §2.9 R17;R14 曾回退为 false,
见 §2.9「类作用域差距与 R14 回退」;逐文档回退用 override
`{"levels": {"sibling_align": false}}`)。

### 2.9 类型优先层级管线（`levels.sibling_anchor` / `class_rank` / `seq_level` / `gap_fill`）

**思路**（设计稿 `.design-flow/toc-construction-flow`，2026-11-25 批准）：
层级判定以「类型」为第一公民——先判定每个标题的编号类型（类成员表
`build_class_table`，单一事实源；编/卷在管线模块局部收编，顶层前后件
`_is_top_level_section` → `top` 类），同类型即同级兄弟（S01 类内收敛），
不同类型之间按证据排序定相对级别（R01 类间 rank），再对类内序列做
次序校验（O01）与缺号检测（O02）。
**次序不变量**：所有阶段只重排 `level`，绝不重排节点位置；文档序是位置
的唯一依据，`rebalance_tree` 重挂后按原收集序断言每个父节点内的兄弟
次序，违反即 fail-loud（F01）。注意全局 DFS 序会因层级嵌套合法改变，
断言只针对每个父节点内部的兄弟相对顺序。

**阶段与决策 source**（`post_processing/get_json_tree/sibling_align.py`，
入口 `run_class_level_pipeline`）：

| 阶段 | 开关 | source | 行为 |
|---|---|---|---|
| S01 类内收敛 | `levels.sibling_align`（默认 false，见「类作用域差距与 R14 回退」）+ `levels.sibling_anchor`（默认 false） | `converge` | 同类成员收敛到多数层级；锚点开关开且有 TOC 层级映射时，类内锚点多数（平票文档序）优先于正文多数 |
| R01 类间 rank | `levels.class_rank`（默认 false） | `rank` | 每类估计层级（锚点多数或当前层级多数，平票文档序），按（估计层级，首次出现文档序）严格递增；rank 不同层级必不同——同估计层级的类，文档序靠后的被压深一级（设计意图） |
| O01 序列校验 | `levels.seq_level`（默认 false） | `seq` | 文档序扫描中编号序回退（值小于已见最大值）的成员收敛到类内估计层级；位置绝不动；已在目标层级仅记录 corrected=false |
| O02 缺号检测 | `levels.gap_fill`（默认 false） | `gap` | 第X类（整数值）min..max 内缺号（跨度≤50 防病态）仅记录；TOC 有而正文无 → `in TOC but no body node`，两边皆无 → `no evidence`；本迭代不创建节点，正文残块找回 deferred |

序列值解析 `_sequence_value`：第X类（阿拉伯/中文数字，千/百/十）；
dotted → int 元组；n:1 → int；字母/罗马可选支持，解析不了则跳过。
`?:` 未知签名类不参与 R01/O01/O02。决策 source `sibling` 更名为
`converge`（全仓 grep 确认 Popo 与 TraceView 均无按 source/reason 匹配的
消费方；retoc `_level_diff` 按标题匹配、reason 直通，新 source 自然进入
level_diff 与对照 overlay）。

**接线**（`tree_build.build_tree_from_raw`）：两分支统一改调
`run_class_level_pipeline`；TOC 分支带 `level_anchor=toc_level_map` 与
`toc_entries=linked_entries`（锚点与缺号的 TOC 侧证据），无 TOC 分支不带
锚点、同样在管线后无条件 rebalance（§2.9 F01 构造即重挂）。

**与批准设计稿的落地差异**（逐条，均为 gold 前的增量范围；新开关默认全
off，转正前行为与 §2.8 完全一致）：

1. **R01 证据简化**：设计为类两两排序（S2 TOC 深度 > S1 编号深度 >
   嵌套转移 > S6 书签）；实现为单点估计排序（TOC 锚点多数，无锚取类内
   当前层级多数），viterbi/pointwise 仍是上游候选层不改。
2. **R01「文档顶锚定 L1」未采用**：实现首个类 level=估计层级（不强制
   1），类间层级差允许保留 gap；rank 严格有序的硬约束已满足。
3. **E04 rank 证据成环/冲突未实现**：单点估计排序天然无环；
   `reason=rank(conflict)` 留痕与同级证据待 gold 复核标记缺失，仅
   「平票取文档序最先的类」由排序键隐含覆盖。
4. **O01 仅二维校验**：实现了文档序 vs 编号序的类内回退扫描；设计的
   第三维「TOC 序」校验 deferred。
5. **O02 仅缺项检测+TOC 侧标记**：缺项落位正文物理位置（节点创建/
   正文残块找回）deferred；「冗余并漏」（back matter 跨类重复实例并入
   正文段）整条未实现。
6. ~~**F01 重挂时机**~~ **已采用**（`feat(toc): always re-nest in the
   no-TOC branch`）：构造即重挂落地——所有分支（含无 TOC pointwise）在
   管线后无条件重挂。无 stage 移动节点时重挂为恒等重建（与
   `construct_by_level` 同栈算法）；唯一行为差异组合是「back matter TOC
   修正 level 且无其他移动」：此前无 TOC 分支不重挂、嵌套落后于
   level（现状 bug 面），现已修复。断言随每次重挂执行。
7. ~~**编/卷收编层位**~~ **已解决（R19）**：类型层收编落地——共享 regex
   （`page_type_detect._GENERIC_NUMBERING_RE` 等）已覆盖编/卷，管线不再依赖
   局部扩展；`sibling_align._BIAN_JUAN_RE` 仅保留为畸形 token 的兼容兜底。

**类作用域差距与 R14 回退**（2026-11-25）：gold 门禁暴露全局「类=
全局层级」公理在志书重复子树上的缺口：weihai 的节每编/章重启（R10
gold 216 个节在 L5 但 27 个在表内深层 L12）、年表题按 year 入 n: 类被
拍平到单级、山东年鉴正文碎数字题污染 n: 类；另 anchor（0.73）与 rank
（0.44）均与 depth 语义的 R10 gold 直接冲突。据此 sibling_align 回退为
默认关（四例 gold 全部回到 1.0），根治方向 = **类作用域**：S01 的类身份
按（编号签名，祖先签名链）分组收敛，重复子树内的同名类在不同上下文
各自定级；伪标题（年表题/碎数字题）经排除模式不参与类表；R01/O01/O02
的作用域语义随后跟进。设计稿「同类即同级」需按此在下一轮设计裁决。

**R15 类作用域落地**（2026-11-25）：`build_scoped_class_table` 以
（签名，祖先签名链）为类身份，S01/O01/O02 改按 scoped 表迭代（链为空
元组=全局行为，根级 detail 串逐字不变）；链=祖先签名序列（跳 None，
被排除节点的签名仍计入链，排除只去成员身份），链相同则并行子树实例
归同类；R01 保持全局类表（排类族，rank，R14 证据已注）。新规则
`levels.class_excluded_patterns`（regex_list，默认空=零变化）：命中标题
退出一切类表（S01/R01/O01/O02）但保留结构节点、层级不变（区别于
`sequence_excluded_patterns` 的整节点降为正文；R8 尾部收口教训同样
适用）；TraceView 白名单已镜像。

**R16 实例粒度作用域**（2026-11-25，用户裁决选项 1）：scoped 表的上下文
从祖先签名链改为**祖先节点实例路径**——并行子树实例不再归并（教材「同
构异深」的根源是签名链相同而实例不同），收敛只发生在一个实例内部；
未标题容器也算独立实例；detail 的 scope= 后缀仍按祖先签名渲染（未型
记 ?）。副产品：O01 的逆序扫描随实例重启，跨实例重启编号不再产生
 corrected=false 噪音；O02 缺号检测同步按实例。根链仍为空元组，根级
 detail 串逐字不变；无 RULE_SCHEMA 变更（TraceView 无需同步）。

**R16 门禁实测**（override sibling_align=true，其余 off）：shandong
0.9942（残留＝根级碎数字题，同 R15）、weihai **0.9354**（R15 0.8956，
表内节不再被拉平）、教材 **0.9816 / 0.9886**（R15 0.9694 / 0.8826）。
四例均 ≥0.98、全部高于 0.9 阈值；默认包四例仍 1.0（G01 零变化已验）。
教材残留定性完成：gold 在**同一父节点内**对同类兄弟就给了不同深度
（如 3.组稿 L4 vs 同父其它 n:1 项 L3），即 R13 capture 本身就是 context/
depth 语义，S01 在任何作用域粒度下都会动它——这是 capture 语义冲突而
非作用域粒度问题。因此实例作用域作为 shipped 语义落地（S01 仍默认
关），转正的最后一步只剩两个可选项：教材两本 gold 重 capture（须用户
批准），或用户接受四例 ≥0.98 的实测水平直接转正；在那之前本管线仍以
 override 实验态存在（R17 终选与重 capture 见下方「R17 转正落地」）。

**R18 序列一致性守卫**（2026-11-26，用户批准的「根级碎数字题误入
类」根治）：R16 实验态下山东残留偏差的组证据显示，根级 `n:1` 类把
正文碎数字题（小数片段 `9.3`、量词碎块 `7 家…`）与序列成员按名形状
归进同组——文档序扫描 **141 处逆序**；另有多个 `d:3` 组被表内数字行
污染而非单调（如 `71.0.8…` 与 `5.0.0…`）。这些组自身的编号序列与
文档序相互矛盾，按「次序权威＝文档序」的推论不应给出任何层级结论。
S01 因此在算 target 前对每个 scoped 组用 `_sequence_inversions` 按
文档序扫描序列值（镜像 O01 的扫描：`None` 跳过、平值不更新最大值），
**≥1 逆序→整组静默跳过、不产生任何 decision**；守卫只在 S01（O01 的
逆序改级是它的本职工作，不受影响），`class_excluded_patterns` 保留为
按名排除逃生口（默认仍空）。语义钉定：§6 的 `第一章 附注` 重复
（1,2,1）现在整组跳过——附注的层级修正归 seq 阶段（O01），S01 不再
拉平；单调组（含根级 §1-§15 与实例内收敛）detail 串逐字不变；§16
第二个 check 随之改为守卫跳过。

**R18 门禁实测**（override sibling_align=true，其余 off）：shandong
**1.0**（R16 0.9942，override 下 0 偏差，翻转零代价）、weihai
**0.9437**（R16 0.9354；标题级偏差 47→41，守卫消掉逆序组误拉平；残留
定性＝单调而记录层级漂移的合法收敛（年表 `1949/1957/1958/1987 年…表`
的 n:1 组与 `第X编` 组均单调递增但 gold 记录层级漂移），属 R17 重 capture 的吸收面）、教材
0.9816/0.9886 不变（其组均单调，守卫零影响，R13 的 capture 语义阻塞
仍在）。默认包四例仍 1.0（S01 早退，守卫代码不执行）。

**门禁语义更正**：普通门禁路径（`evaluate_gold` 不带
overrides/baseline）base==cand，**regressed 在结构上不可能触发**，
manifest 只会报 aggregate 与阈值判断；regression 比较仅在
candidate-vs-baseline 评测（distill 路径）计算。此前「manifest 报
2 regressions」的表述作废——flip 后普通门禁 aggregate≈0.9824≥0.9
字面通过；真正的转正决策在 R17（重 capture 与默认包翻转的产品裁决）。

**R17 转正落地**（2026-11-26，用户批准方案 A）：`default.yaml` 的
`sibling_align` 翻转为 **true**（G01 默认包首次携带新语义，逐文档回退
可 override false）；四例 gold 按新默认包重 capture 为 `-r17` 并取代
旧例（manifest 只剩 r17，旧 r10/r13 目录删除，capture_case 用 DEFAULT
包 replay 故必翻包在先），教材 R13 capture 语义阻塞由重 capture 吸收；
新默认包下四例全部 **1.0**（重 capture 循环天然成立，预期内）。
`test_toc_standard` 的 GOLD_CASES 按 r17 重校准；weihai 的
level_jump_violations 43→55（碎数字题出类后相邻层级差变多），不在门禁
阈值内但属已知代价，若需收敛另开后续项。TraceView 无需同步（
`levels.sibling_align` 键白名单早已存在，翻转不新增规则）。

**R19 转正落地（contiguous）**（2026-11-26，用户核准）：
`levels.contiguous` 翻转为 **true**（键白名单已在 R19 代码轮入
RULE_SCHEMA，翻转不新增规则，TraceView 无需同步）；四例 gold 按修订
契约重 capture 为 `-r19` 并逐例人工核准（manifest 只剩 r19，r17 目录
删除；capture 用 DEFAULT 包 replay 故翻包在先，R17 先例同款）。
r19 产品四例 jump 全部归零、dense/flat 均过；weihai 分布从 L1-L12 收敛
到 L1-L6，旧 L7-L12 锚点按树深度重编号。`test_toc_standard` GOLD_CASES
按 r19 重校准（jump 3/55/2/0→均 0，weihai max_depth 12→6），toc-standard
V6 与 §3 同步转正。**残余**：威海冻结 input 的 TOC 条目不含编行（提取在
推理侧），r19 仅保证输入内节点连续，编→L1 断言待对威海 PDF 重跑推理链
后再 capture；`fallback_depth_table` 的名称绑级行仍存于无模型降级路径
（待 gold 轮治理）。

**默认与门禁**：新开关默认全部 false=现状（§2.8 行为）；开启须经
`/toc/evaluate` gold 门禁，验收矩阵=逐环节 × 有/无 TOC ×
viterbi/pointwise；次序不变量是第一道免费回归。回滚=关掉对应开关，
无需改代码。规则名以本 commit 的 RULE_SCHEMA 为准（设计图内标注“待
RULE_SCHEMA 评审定稿”）。

**R22 门禁语义更正（C1 裁决）**（2026-11-27，用户批准先 (a) 止血、R23
落 (b)）：manifest 阈值由 `level_accuracy_min: 0.9` 改为
`coverage_min: 0.95` + 原 `max_regressions: 0`；硬门 = approved 且
role=gold 的 case 聚合 `coverage`。`level_accuracy`/`eds` 降为趋势
指标：只上报、不设绝对下限——produced 侧层级税制与 gold 金字塔不对
齐（74324：expected L2–L5 vs produced 主用 L1–L3，绝对层级正确率上限
≈ 0.35），959 条错配中 825 条为系统性降档、真逐条错误约 23 条；旧
阈值在 R22 实测已结构性常红（aggregate 0.8236 < 0.9），且 r19 归档后
会更红（0.118）。回归通道保留并扩为 coverage+level_accuracy 双指标
（仅 gold role；普通门禁路径 regressed 结构上不变，R18 裁定依旧）。
r19 四例自反 capture 标注 `role: "sentinel"`：照常打分并上报漂移
（`aggregate.sentinel_drift`），不进聚合、不触发门禁失败（对应 B4
漂移哨兵分区；书目齐后择机 archive）。R23 待办：以父子边相对层级指
标替换绝对聚合门（对层级税制与树整体平移不变，真实坍缩仍计错）。

**R22 · jiaoduitong rev2（2026-11-27，A1 裁决）**：并集原则（目录页/正文
互补，证据充分则两侧都收）首次成文；gold 36→72（C4 9 条四段号 L4、
C5 6 个正文中间节点、C7 28 条目录页条目、C8 2 条并块条目，详见
OUTPUT_CHANGELOG 同名节）。单 case coverage 0.50，而聚合 coverage 是
**逐 case 均值**非池化——approve 会把门禁拉到 0.75，故 case 留
candidate，与 74324 rev6 同列 R23 增益基线；R23 需修目录页→树条目完整
性、text 块正文标题识别、目录页并块行拆分，coverage 恢复 ≥0.95 后 approve。

**R22 · gb50150 rev2（2026-11-27，A2 裁决）**：并集原则第二次落地。gold
428→276（C1 删说明区 162；C2 正文整行证据补入 10——含 table_footnote 块内
破空格条文行新证据类型与 18.0.3 段中整行；C3 层级修正 28 使 level_jump 归
零、max_depth 3；C4 标题归一/修正；C5 page 修正 3；C6 LD 新增 title/page
修正形状，old==new + title_old/page_old）。交接记录的 109/123"12.0.1x 重
复"实测为 8.0.1/9.0.1 真实条目，保留——**删除清单必须以正文实测为准**。7.0.6/
19.0.4 类"表 x.y.z"引用型条文不补。单 case coverage 0.9638 ≥0.95 →
approved；R22 门禁 gold_cases=2、聚合 coverage 0.9814、gate passed。
R23 待办追加：表引用型条文识别、段中整行拆分、目录页→树丢行、text 块标题
行/table_footnote 条文行收录、相对层级指标。

**R22 · jixie77552 rev2（2026-11-27，A3 裁决）**：并集原则第三次落地，且首次
双向验证——目录页有正文无、正文有目录页无均可单独成立。gold 506→799（并集
ADD 目录缺项 273，assign 主表，页码修正 6.2→107、18.5→936、21.4.6→1079；
第N章 opener 23 条 L1，页码=TOC 点线+14；附录 A-D 4 条，**B 为正文单源**；
8 个两栏断行截断项改写 L2+补编号，不再 ADD；层级重编 want=len(parts)，
x.y→L2、x.y.z→L3、x.y.w→L4，列表型 odd 34 条取最近前置编号标题+1；删噪声 7：
`(n)`/`①⑦` 序号行与表格单元格 `9.`）。前言 TOC 存在但页码粘连、正文无标题，
**不补**。TOC 点线可能仅单个"…"，leader 解析须 `[.。.…·]+`。单 case coverage
**0.6158**<0.95（管线产 506，缺口全部是目录页→树丢条目）→ 留 **candidate**，
与 jiaoduitong 同列 R23 增益基线；门禁仍 gold_cases=2、聚合 coverage 0.9814、
gate passed。R23 待办追加：前言页码粘连恢复、附录 B 正文单源补强，jixie 增益
基线并入目录页→树丢行批次。

**R22 · jixie74324 rev6（2026-11-27，B1-B3 裁决）**：正文证据第三次验证并集
原则——**篇题页双向补齐**。主树：B1 第14章正文主锚修复（p834 opener 拆
 text+title 两块，主树仅存残片“元件”）；B2 ADD 第1篇 锚 {L2, p23}（p23 整页
 mineru type=cover 使目录页→树链路丢失，全书唯一缺锚的篇）；C3 第4篇副题
补齐（p981 text 块副题+p3 sidecar 印证）。local_tocs 1→**4**：p23（第1/2章，
主审跨块续行）、p211（第3-7章）、p981（第17-18章）加入 p401 同形，四个篇题页
署名线全齐；人名归一去词内空格照 p401 先例。entries 959→960，jump 19 持平
（该 case 篇锚与章同为 L2，非本次引入）。74324 coverage 0.999→**0.9979**
仍 approved；门禁 gold_cases=2、聚合 coverage 0.9808、gate passed；测试
**363 passed** + 7 xfailed。R23 待办追加：管线侧 cover 型篇题页（p23）识别与
篇锚恢复、p983 第17章正文 opener 破空格归一。

---

## 3. 写域与安全边界

| 写域 | 谁能写 | 门禁 |
|---|---|---|
| MinerU 原始产物 | 无人(只读) | — |
| 全局规则包 `default.yaml` | 仅代码评审 | 全套 pytest + gold 门禁报告 |
| 单文档 overrides(临时) | 智能体/用户 | evaluate 零回归 |
| 任务 result(tree/toc) | retoc 端点 | 人审批工具 |
| gold case 入库 | 人确认(capture 只产出候选) | 人工确认 expected |

## 4. 防退化机制(架构层保证)

1. **默认包 == 现行为**,由现有回归套件证明;
2. 任何 override 先过 `/toc/evaluate`,regression>0 直接 FAIL;
3. 决策审计携带 `rule_id`/包版本,坏改动可归因、可回滚;
4. 单文档 override 永不隐式变成全局规则(提升必须经人)。

## 5. 分期

- M1(已完成):toc_rules + toc_eval + retoc/evaluate 端点 +
  popo.toc-tune 站点(含 TraceView UI 入口与上下文接线)。
- M2(已完成):全局约束推断(Viterbi)与逐点 fuse 共存,
  由 `levels.inference.mode` 开关选择;新信号 S6=PDF 书签/S7=正文几何
  以规则包信号开关形式接入(默认 off,开启经 gold 门禁)。
- M3(本期,**已完成**):corpus 蒸馏(retoc 台账 + 只读候选提案端点 +
  智能体 `distill_rule_candidates` 工具)。

## 6. M1 实现状态与验证(2026-11-23)

- 可覆盖 rule_id 共 22 个,以 `toc_rules/pack.py:RULE_SCHEMA` 为唯一真源;
  TraceView `TocRuleOverrideValidator.Whitelist` 是它的本地镜像(仅作为
  快速拒绝的前置门禁);服务端 `validate_overrides` 在 evaluate/retoc 时
  始终为权威校验。两边同步靠约定,改 `RULE_SCHEMA` 时必须同步改 C# 镜像。
- 验证:Popo `test_toc_rules`+`test_toc_eval` 28 passed;`api/test_retoc` 8 passed;
  TOC/VLM 全套 123 passed;`api/` 全套 143 passed。TraceView
  `dotnet build Caly.Core` 0 error;`TocRuleTuningTests` 18×2(TFM)passed;
  Caly.Tests 全套 533 passed。
- 默认包逐值等于外置前常量的不变量由 `test_toc_rules.py` 断言;
  默认包下全套既有回归原样通过,即为"默认 == 现行为"的证明。

## 7. M2 实现状态与验证(2026-11-24)

- 可覆盖 rule_id 由 22 个增至 31 个(+9,见 §2.5):新增 enum 与 bool
  两类校验。TraceView C# 镜像同步:白名单 31 项,
  `OverrideKind` 新增 `EnumValues`/`Bool`/`NumberRange`。
- Viterbi 与 S6/S7 默认全部关(默认包 == M1 逐字节一致,
  `test_toc_viterbi.py` 钉死);开启仅在 override 中,必须经 gold 门禁。
- 验证:Popo `test_toc_viterbi` 13 passed;`test_toc_rules`+`test_toc_eval`
  +`test_retoc`+viterbi 49 passed;`api/test_retoc` 9 passed(含 viterbi
  模式 round-trip 与非法 mode→400);`post_processing/`+`api/` 全套
  435 passed,默认包既有回归零改动通过。TraceView `dotnet build
  Caly.Core` 0 error;`TocRuleTuningTests` 21×2(TFM)passed;
  Caly.Tests 全套 536 passed。

## 8. M3 实现状态与验证(2026-11-24)

- 规则包 rule_id 集合不变(31 个);新增的是旁路:retoc 台账
  (`retoc_history`,SCHEMA_VERSION 6)、纯函数蒸馏器与只读
  `/toc/distill` 端点。存储结果形状(§2.4)与默认包逐字节不变。
- 蒸馏阈值(`MIN_SUPPORT=3`/`MAX_CONFLICT=0.4`/`EVIDENCE_DOCS_CAP=10`)
  在 `distill.py` 模块级,与打分器阈值同理**不入规则包**。
- 提升路径不变:候选→人代码评审改 `default.yaml`→全套回归 + gold
  门禁。corpus 级回放联动(把高 support 候选自动 capture 为 gold
  候选用例)留给后续分期。
- 验证：Popo `test_toc_distill` 19 passed；`api/test_retoc` 12 passed
  （含台账行形态、空 override 不留行、`/toc/distill` 端到端聚合 +
  门禁附挂）；`post_processing/`+`api/` 全套 457 passed，默认包既有
  回归零改动通过。TraceView `dotnet build Caly.Core` 0 error；
  `TocRuleTuningTests` 22×2（TFM）passed；Caly.Tests 全套 537×2 passed。

## 9. R7—R10 —— 正文来源条目的序列级过滤（2026-11-25）

背景：山东年鉴 2019（task `b6981e8ab89b4401`）树内 1170 节点，其中约
1100 条是正文大事记的日期条目（"N 日" ×175、隔空年份 ×92、"N 月"日期
×9）；威海市志卷一（task `f8d695e996ec4cf4`）同型。这类条目是**正文
标题直接成节点**，不走 TOC 对齐路径。

- **R7 结论（在 192.168.1.100 实机回放验证）**：把日期模式加进
  `linking.excluded_title_patterns` 后 removed=0 —— linking 层的排除只守
  TOC 对齐/promote，对正文来源节点无效；而在 linking 层强行过滤后，
  被降级日期又经 numbering 回退重新漏进 L1（L1 421/429），净退化为负。
  维特比侧 disagree 2.5 对大事记日期仍优于 1.5（R6 配置丢失后未复现，
  纪律：**每轮 override 必须落盘**）。另：R5==R6 树仅 2 条目差异，R5
  是接受的基线；服务器 DB 当前回置为 R5 树。
- **R8 规则设计**：新增 `levels.sequence_excluded_patterns`（regex_list，
  默认空表⇒默认行为零变化）。命中在 `tree_build` 序列层将标题降级为
  正文（同 negative-level 标题机制：内容并入当前节点、不进层级上下文、
  alignment 也无法 promote），这是唯一能拦住正文来源条目的旋钮。配套
  `numbering._parse_numbering` 日历护栏："N 日/月/年"（单位未与词粘连，
  负向前瞻保日光灯/年猪/日月潭）与隔空数字年份（"2 0 1 8"）不再解析
  为编号，消除编号回退漏进 L1 的通道；"N 月…"粘连形态仍可按编号解析，
  由序列模式兑底。
- 新端点 `GET /tasks/{id}/inferred`（§2.2 capture 入口，404/409 语义）。
- 验证：`test_sequence_exclusion` 4（默认保留日期/空 override==默认/
  降级后内容保留/真标题不受影响）、`test_numbering_calendar_guard` 2
  （6 拒 6 留）、`test_inferred_endpoint` 4、`test_toc_rules` 新增 1；
  `post_processing/`+`api/` 全套 **477 passed**，默认包既有回归零改动通过。

## 10. R8—R10 实机轮：山东年鉴 2019 × 威海市志卷一（2026-11-23 回放）

两本在 192.168.1.100 上按 §9 设计跑了三轮 override 回放（基线：
山东年鉴 R5 树 1170 条、jumps 9；威海市志 R6b 树 734 条、jumps 29）：

| 轮次 | 规则 | 山东年鉴 2019 | 威海市志卷一 |
|---|---|---|---|
| R8 | 模式5 `…年 N 月`（月后无边界） | 856 条，L1 408→204，jumps 9→3，日期出树 323 条 | 726 条；**回归**：4 条“YYYY 年 N 月境内各县（市）政区设置表”被误杀 |
| R9 | 模式5 收紧为 `…年 N 月\s*(?:$\|[，。；])` | 860 条；设置表不误杀，但编年句（“2018 年 7 月 16 日，全省…”等 5 条）经全局路径回流 L1/L2 | 728 条，设置表全部归位 ✓；与 R6b 差异仅 3 处统计表层级抖动 |
| R10 | 模式5 `…年 N 月(?:\s*N 日(?:\s*至\s*N 日)?)?\s*(?:$\|[，。；])` | **856 条，逐节点 ≡ R8**；政府工作报告保持 L4；jumps 3 | **728 条，逐节点 ≡ R9**；设置表保持归位；日期残留 0 |

- 教训一（模式边界）：序列排除模式的尾部必须显式收口（`$` 或标点）。
  月后不带边界的写法会把“1957 年 1 月境内各县（市）政区设置表”这类
  真标题前缀吞掉；带边界又漏掉“…16 日，”形态——最终形态是把可选的
  “N 日 / N 日至 N 日”段放进模式本体、再收标点尾。
- 教训二（全局路径敏感性）：`sequence_excluded_patterns` 改动会改变
  维特比全局上下文，另一本书上可能出现与模式无关的路径翻转（R9 的
  SD removed 323→400 并非模式多杀了 77 条，而是编年区段整段换归位）。
  每轮结论必须按 node_id 联接两树逐项核对，标题/pmap 级 diff 会把
  重分组伪报成 added+removed 双计。
- R10 最终回放包（持久化文件 `/tmp/popo-rerun2/ov_r10.json`，服务器
  retoc override 同源）：
  ```json
  {"levels":{"inference":{"mode":"viterbi"},"viterbi":{"transition":{"deeper_one":0.35,"deep_jump":-1.5},"disagree_penalty":2.5},"sequence_excluded_patterns":["^\\d{1,2}\\s*日","^\\d{1,2}\\s*月","^(?:\\d\\s*){2,4}$","^(?:\\d\\s*){2,4}\\s*年\\s*[，,]","^(?:\\d\\s*){2,4}\\s*年\\s*\\d{1,2}\\s*月(?:\\s*\\d{1,2}\\s*日(?:\\s*至\\s*\\d{1,2}\\s*日)?)?\\s*(?:$|[，。；])"]}}
  ```
- R10 为接受的最终包（指纹 `ba904db4e059`）；服务器 DB 当前持有 R10 树。
  R10 在两本上分别 ≡ 此前各自最优轮，无净新增风险。gold 入库（完成）：
  经 `GET /tasks/{id}/inferred` 取回两本推理产物，以 R10 审阅树为
  expected capture→approve 两个用例（`shandong_nianjian2019-r10` 856 条、
  `weihai_shizhi_v1-r10` 728 条，按 node_id 对齐）；门禁实测：R10 包
  本地重放两例 level_accuracy=1.0、coverage=1.0、eds=1.0，gate.passed=true；
  空 override 回放 aggregate level_accuracy=0.8269 < 0.9，gate 拒收——
  任何后续规则改动若丢序列排除或翻转路径都会被这两例拦下。
- **R10 转正（2026-11-23）**：上述 R10 包已合入默认包
  `post_processing/toc_rules/default.yaml`（`levels.inference.mode` 改
  `viterbi`；`transition.deeper_one` 0.35、`deep_jump` −1.5、
  `disagree_penalty` 2.5；`sequence_excluded_patterns` 由空表变为 5 条
  日期/序号排除正则）。默认包指纹仍为 `ba904db4e059`（与 R10 override
  同源，服务器侧 retoc 指纹不变）。转正后空 override 金集门禁直接
  绿：两例 level_accuracy=1.0、gate.passed=true，不再需要携带 override。
  契约随之翻转的测试：日期节点在默认包下被降级入正文（空 override
  恢复 R8 前基线行为）；front matter 用例中编号信号经全局路径把
  “1 范围/2 规范性引用文件”重挂到前言 L2（排除意图不变）；retoc
  探针改为 pointwise+conf 双规则 override（viterbi 全局路径下单靠
  conf 探针已无法翻转条文说明，pointwise 与 conf 各自单独都是中性）；
  distill 候选在支持度平局时按 rule_id 字母序取
  `levels.inference.mode`，其单规则门禁重放中性→passed。

## 11. R11—R12 实机轮：两本语料外教材与 R12j 回退（2026-11-24）

用《出版学基础》正文（`62cd8942b069425a`，518 页）与《出版学基础教程》
（`bd773f0b78664051`）验证 R10 默认包的外推能力：两本均相对旧包**回归**
（正文 jumps 22→205，教程 18→109；层级铺到 ≤20/≤14 层）。R11a–g 的
节点级规则修补（transition 回调 / disagree / conf / 编号信号变体）全部
失败：VLM 草拟层级在平直教材输入上形成**平滑假楼梯**（草拟深度 >
max_depth 的比例 zw 0.78 / jc 0.89），而威海市志里深草拟的 56% 是
**真实的**（gold 期望深度 13）——节点级证据无法区分两者，文档级深草稿
占比可以。R12j 据此在 `infer_levels_viterbi` 首次 walk 后加文档级守卫：
`levels.viterbi.deep_draft_majority: 0.66`，≥2/3 草稿超限即整本早退到
pointwise 编排器。金集代码路径逐字节≡R10（金集书上守卫不触发），gate
结构性 1.0；两本恢复 817/22 与 528/18，dist {1:40,2:392,3:332,4:48,5:5}
/ {1:3,2:122,3:258,4:131,5:14}。已转正（`40ed2198`，当时指纹
`6c87b295714d`）。

教训（阈值型守卫）：0.66 是文档级统计而非节点证据，真正的深书若
>2/3 草稿偏深会被误平——retoc+gate 调 knob 是预设逃生口，不得改回
节点级或全局回退。

## 12. R13：提取层垃圾清理——页家具不进树（2026-11-23）

观察：两本书（及历轮任何包）的树根 children 里 82%+ 是页家具占位节点
（正文 zw 1932 个 / 教程 jc 575 个：`page_number`/`page_footnote`/
`header`/`footer`/`aside_text`，标题生成为 `Page N - x`，level=-1）；
另有少量孤儿图节点（caption 作标题）落在根。打分器只统计 level≥1 的
text 节点（817/528），故 TOC 指标从未被垃圾污染——问题是**产物纯度**：
后续元数据标准与任何树遍历消费者都得自带过滤。

- R13 修复是规则化的：新开关 `tree.supplement_nodes_in_tree`，默认
  `false`——占位节点只进 result 顶层 `supplements` 列表（内容/位置/
  block_ids 全保留、可追溯），不再写入树；override 回 `true` 即恢复
  旧双写，**不需发版**，与 retoc 的 `use_pack` 重放天然兼容。
- 图表 image/table 节点**留在树里**：它们是内容构件而非 TOC 垃圾
  （`test_no_title_document_images_not_lost` 等契约钉死内容不得丢失），
  TOC 层按 type/level 过滤即可；图题作为 image 节点标题是组件的正当
  标签，不属于本轮清理范围。
- 验证：默认包 479 测试绿（契约测试改为新默认+回滚开关两半）；本地
  重放金集 gate 1.0（新指纹 `ccc1c6785f61`）；两本书文本节点序列
  （含 node_id）与 R12j 树**逐字节一致**（817/528），树内家具节点
  1932/575 → 0。TOC 输出零变化，垃圾只在纯构件层被移除。
- `/result` 契约同步更新：`ProcessResponse` 新增 `supplements` 字段
  （json 分支与 both zip 的 {doc_id}.json 同步携带），R12 经树暴露的
  家具在 HTTP 层改由此字段完整可读（content/location/block_ids）；
  retoc 重放后保留。markdown/EPUB 构件不再渲染树尾家具块。
- retoc 响应里的 `level_diff`（zw 19 / jc 16）为 `_level_diff` 对重复
  标题按首次出现层对每次出现比较的伪报（“∗ 本章术语”等在 R12j 树
  内本就异层重复）；node_id 联接核对真实层级变化 = 0。
