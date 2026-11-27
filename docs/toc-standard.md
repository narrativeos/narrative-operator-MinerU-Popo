# TOC 质量标准 — v1.0

> **状态**: 初版定稿。校准基线为四本已批准 gold case（山东年鉴、威海市志、
> 出版学基础、出版学基础教程）；验证器与不变式测试见 `post_processing/toc_standard.py`
> （`test_toc_standard.py`，486 测试全绿）。
>
> **定位**: 回答"一棵目录树要满足什么才算合格的目录"。它不定义数据形状
> （那是 `docs/toc-metadata-schema.md` 的 L0–L4 契约），也不定义闭环机制
> （`docs/toc-self-learning-loop.md`）；它定义**质量本身**，并给闭环的
> `metrics` 字段和 gold 门禁提供口径与校准。
>
> **关联**:
> - `post_processing/toc_standard.py` — 本文 §2/§4 的机器实现
> - `post_processing/toc_eval/score.py` — gold 打分器（coverage/level_accuracy/jump 语义同源）
> - `post_processing/toc_structure.py` — `structure_metrics`（jump 与打分器同源）、`validate_structure`
> - `gold/manifest.json` — 门禁阈值；本文 §5 说明哪些指标进门禁、哪些只报告

---

## 1. 范围与用语

- **对象**: 目录树的标题序列——`toc_eval.score.extract_title_sequence` 的输出、
  gold `expected.json` 的 `entries`、`popo.structure` 的 `nodes` 三者同形
  （`title` / `level` / `page` / `node_id`，结构形态另有 `parent_id`）。
- **两档规范度**:
  - **MUST（硬不变式）**: 违反即 validator 报错；gold 四本全部满足，未来规则
    变更也必须在 replay 后继续满足。
  - **REPORT（校准报告）**: 在四本语料上校准过的观察量；**不进 gold 门禁**。
    门禁由 `coverage_min` 与 `max_regressions` 驱动（R22 C1；
    level_accuracy 降为趋势指标，见 toc-self-learning-loop §2.3）。
- 目录树的 `level` 是**推断结果**（viterbi 全局路径），不是文档声明；本标准评价
  的是推断出的结构是否自洽、可寻址、可挂接。

## 2. 结构不变式（MUST）

| # | 不变式 | 依据与校准 |
|---|---|---|
| V1 | **纯净**: 每条目 title 非空；页面装饰（page_number/footer/header/aside_text/page_footnote/page_title）与 `Default Title` 哨兵不得出现在树序列 | R13 契约：装饰在 `supplements`，不在树内；`test_no_title_document_images_not_lost` 钉住图片/表格组件不是装饰 |
| V2 | **可寻址**: `node_id` 存在时全树唯一 | R14 修复：条款切分（X.Y.Z）子节点继承父块集导致 山东年鉴 23 个 id 重复 142 次；`build_tree_from_raw` 在终树重跑 `finalize_node_ids`，唯一 id 字节不变，碰撞按文档序 `#k` 重哈希。元数据层以 node_id 为主键，此项是硬前提 |
| V3 | **层级域**: level 为正整数 | 四本语料无违例 |
| V4 | **层级致密**: 达到深度 L 的树，1..L 每层至少有一个节点 | 四本全过：年鉴/教材 1–5，市志 1–13。空洞（如跳过 L3）意味着某层的归属判断整层丢失 |
| V5 | **类型与级别解绑**: 编号家族（含第X编/第X卷）只决定**类型**；类型名永远不得作为**级别**的直接依据，级别一律由结构证据（重启/嵌套/辖区广度）判定 | R19（用户裁决）：旧实现把编/卷挡在编号正则外并用静态 章→级 表，级别靠 viterbi 漂移；`_discover_numbering_scheme` 的章族排序与 `chapter_rank` 已改为重启证据排序，类型→级别的静态绑定只残留在无模型降级 `fallback_depth_table`（待 gold 轮治理） |
| V6 | **层级连续**（目标契约）: 子节点 level = 父节点 level + 1，禁止 L2→L5 跳层；《大事记》编—年—条目按同一树深度重编号 | R19，已转正：实现为 `levels.contiguous`（默认 true）。gold 四例按修订契约重 capture 为 `-r19` 并人工核准，jump 四例归零；override `{"levels":{"contiguous":false}}` 可逐文档回到旧形状 |

gold 四本的证据测试：`test_gold_cases_pass_the_standard_and_match_the_baseline`。

## 3. 层级语义

- 序列按文档序；**jump** 按打分器语义计：相邻条目 `level` 上升超过一层
  （`cur > prev + 1`），下降与平级不计。`structure_metrics`、打分器与本文
  同源，三处读数必须一致。
- **jump 的合法性（R19 修订）**: 教材/年鉴的正文本就不允许向上跳层（校准
  3 / 3 / 0）；旧立场把志书《大事记》与「章 L2→节 L5」读作「结构本身的
  形状、不是缺陷」，该立场**已修订**——跳层是级别由 viterbi 漂移与类型绑级
  造成的残形，不是合法形状。V6 目标形态下子级=父级+1，《大事记》编—年—
  条目按树深度重编号后同样无跳层。`levels.contiguous` 已于 R19 翻转为
  true，jump 自此为硬检查（`test_toc_standard` GOLD_CASES 按 r19 产品
  校准四例 jump=0），不再只作 REPORT。
- **深度无上限**: 标准不设 `max_depth`。威海市志《大事记》在旧捕获里到 L13
  （编>年>条目 的深层投影）；V6 连续重编号落地后，同一子树按树深度重编号，
  深度值收缩但语义（编>年>条目）不变。规则包中 `levels.viterbi.max_depth=5`
  是**推断参数**（约束一次推断的搜索空间），不是结构契约；显示层的深度截断是
  TraceView 消费端（L3 切面/展示）的事。（裁决 metadata-schema §7.1）
- 首条目不必是 L1：年鉴/教材的版权页、序言等 back matter 会以深层级出现在
  文档序开头，V4 只约束"每层都存在"，不约束出现顺序。

## 4. 编号体系类型学

### 4.1 家族分类

`classify_family` 对去空白后的标题做**有序正则**匹配（首个命中即家族，确定性优先、
显式映射可 grep）：

| 家族 | 形态 | 示例 |
|---|---|---|
| year | `^\d{4}(年\|.\|-)` | 1949年、1949.10 |
| part_pian / part_bu / bian / zhang / jie_x / tiao | 第X 篇/部/编/章/节/条 | 第三编、第21节 |
| numeric | 层级数字 | 1.2.3 |
| num_dot | 数字+点/顿号 | 3、 |
| cn_dun / cn_paren / num_paren | 中文顿号/括号序号 | 一、、（四）、(1) |
| backmatter | 序/前言/后记/附录/索引/凡例/出版说明/版权… | 前言 |
| named | 目录/大事记/概述/专记/特载 | 大事记 |
| plain | 其余 | 中国特色社会主义出版学的形成 |

### 4.2 家族 × 层级（四本校准）

### 4.2 家族 × 层级（四本校准）

每格为 `层级·条数`（仅列 ≥2 条的层）；— 表示未出现。**本表是旧捕获立场下的
校准记录**（含跳层形状与类型绑级漂移，见 §2 V5/V6），只用于类型学统计，
不得再被引为「某家族合法落在某层」的依据；R19 后级别的正确来源是重启证据
（`_discover_numbering_scheme` 章族排序）与树深度（`levels.contiguous`）。

| 家族 | 山东年鉴 | 威海市志 | 出版学基础 | 教程 |
|---|---|---|---|---|
| bian 编 | — | L1·1,L2·4,L3·3,L4·5,L5·2,L6·2,L10·2,L11·2 | — | — |
| zhang 章 | — | L1·5,L2·30,L4·4,L6·9,L11·3 | L1·16 | L1·2,L2·4,L3·3 |
| jie_x 节 | — | L5·216,L12·27 | L2·58 | L2·37 |
| year 年 | L1·9,L2·130,L4·13,L5·2 | L2·46,L3·13,L5·87,L7·61 | — | — |
| numeric | L1·87,L2·273,L3·140 | — | — | — |
| num_dot | L1·28,L2·19 | — | L1·21,L2·300 | L3·63 |
| cn_dun 一、 | — | — | L2·5,L3·166 | L1·1,L2·75,L3·49 |
| cn_paren （一） | — | — | — | L3·108,L4·98,L5·7 |
| num_paren (1) | — | — | L2·9,L3·157,L4·8 | L4·17 |
| backmatter | L2·2 | L2·3 | L2·1 | L2·1 |
| plain | L1·80,L2·44 | L2·13,L3·20,L7·95 | L4·37 | L3·35 |

### 4.3 类型结论

1. **家族→层级不是函数**。同一家族在不同文档类型、甚至同书的《正文》与
   《大事记》两个子树里落在不同层（市志的"节"：正文 L5、大事记 L12；教程的
   "（一）" L3 与 L4 并用）。标准**不规定**家族必须等于某层；只规定 §4.4 的
   兄弟单调性。
2. **三种类型骨架**（挖掘结论，供消费端做类型推断参考，不是校验规则）：
   - **教材**：章（L1–2）→ 第X节 / 一、 / (1) 双轨编号并存（L2–4）→
     （一）与 num_paren 收尾（L3–5）；正文/教程两本结构一致，仅轨别偏移一层。
   - **年鉴**：类目 L1（plain + num_dot 混用）→ 条目 numeric `1.x`（L1–3，
     **跨类目必然重启**）→《大事记》year（L2 为主）。numeric 的重启是年鉴的
     固有形态，flat 模式对它不做单调性检查（§4.4）。
   - **志**：编 > 章 > 节 > 条目是**类型（辖区广度）骨架**，不是级别骨架：
     旧捕获把编 L1 → 章 L2 → 节 L5 记作校准值，《大事记》编/年/条目投影到
     L10–13——该「跳级=形状」读法已按 R19 修订。级别由结构证据定：编跨
     全档整轮递增不重启（0 次重启）⇒ 高于按编重启的章、高于按章重启的节；
     V6 重编号后同一骨架呈 编→章→节 逐级 +1。节编号跨编重启仍是重启证据
     的输入，不再直接换算成级别。
3. **backmatter 集中在 L2**：四本一致（版权页/序言挂 root 的深层投影），
   说明 R12 的 back matter 定位规则行为稳定。

### 4.4 编号单调性

- 同一**父节点**、同层、同家族的兄弟条目，其声明的序号必须严格递增；
  **新父下的重启合法**（年鉴跨类目、志跨编、教材跨章）。
- **结构模式**（`popo.structure` nodes，有真 `parent_id`）：全部家族检查，读数精确。
- **flat 模式**（只有 title+level 序列，如 gold `expected.json`）：父节点按层序
  重建，跳层处会误并组，因此只对无歧义的**序数家族**（第X 篇/部/编/章/节/条、year）
  检查，并报告 `mode: flat`。flat 与 structure 的读数不可互相解释。

## 5. 指标与校准

| 指标 | 定义 / 来源 | 年鉴 | 市志 | 正文 | 教程 | 档位 |
|---|---|---|---|---|---|---|
| coverage | 打分器：命中 gold 标题比例 | 1.0 | 1.0 | 1.0 | 1.0 | 硬门 ≥coverage_min（R22 C1） |
| level_accuracy | 打分器：对齐条目层级正确率 | 1.0 | 1.0 | 1.0 | 1.0 | 趋势指标；gold role 零回归 |
| level_jump_violations | 打分器同源（§3） | 3 | 43 | 3 | 0 | REPORT |
| l1_share | L1 条目占比（压平哨兵） | 0.2383 | 0.0124 | 0.049 | 0.0057 | REPORT |
| max_depth | 树最大层级 | 5 | 13 | 5 | 5 | REPORT |
| numbering.monotonic violations | validator §4.4 | 29 | 65 | 2 | 23 | REPORT |
| noise_rate | 打分器（需 gold 对照） | — | — | — | — | REPORT（需 gold 输入） |

flat 模式读数（序数家族、重建父）。这些数里混着父重建噪声：年鉴《大事记》
表格版式让年序列跨页重建失准；教程的“章”“节”同在 L2，重建父必然粗。
真实值待 sidecar 落盘后的 structure 模式复核；两模式的差就是 §4.4 说的
“不可互读”，故只在 structure 模式下才考虑晋升门禁。
l1_share 的直觉校准：年鉴类目多所以 L1 占 24%，其余书 L1 稀少——**低 l1_share
不是缺陷**；只有异常升高（树被压平）才值得看。

**阈值晋升规则**（裁决 metadata-schema §7.2）：REPORT 指标默认不进 gold 门禁；
当某 REPORT 指标连续两次在 `level_accuracy` 未失守时抓到了真实退化，晋升它进
`gold/manifest.json` thresholds（并同步晋升其校准基线进
`test_toc_standard.GOLD_CASES`）。

## 6. 验证器用法

```bash
# 对四本 gold 跑不变式 + 校准基线（即标准的一致性检查）
.venv/bin/python -m pytest post_processing/test_toc_standard.py -q

# 对任意标题序列（gold entries / structure nodes / retoc 序列）
from toc_standard import validate_entries
report = validate_entries(entries)   # ok/errors + 校准报告
```

- 与 `/toc/evaluate` 的分工：evaluate **重放并打分**（规则变更门禁）；validator
  **刻画一棵已定型的序列**（发布前检查、TraceView 徽章、revision metrics 的
  补充观察）。jump 语义两边同源，读数必须一致。
- `structure_metrics` 已进 revisions 的 `metrics`；validator 的 numbering 报告
  已随 M4-B 挂入每条 revision 的 `metrics.numbering`（retoc 重放时生成，
  见 toc-metadata-schema §10）。

## 7. 与 metadata schema 开放问题的对账

- §7.1 深度上限 — **已裁决**（本文 §3：不设上限，REPORT）。
- §7.2 metrics 完备集 — **已裁决**（本文 §5 校准表 + 晋升规则）。
- §7.3 旧 `level_diff` 退役 — 仍开放，等 C# 工具面切到 revision 内 node_id diff。
- §7.4 gold 与 revisions 联动（pinned 快照） — **已裁决：不做 pinned 快照**。
  同包+同输入 replay 字节决定（R10→R13 实测成立）；R14 的 id 迁移说明：规则
  变更时 gold 的**机器字段**（node_id）随 commit 迁移，**人工核准字段**
  （title/level）永不迁移。双保险改记为流程纪律：每轮规则变更必须附四本
  gold 门禁读数。
- §7.5 多语/双语树 — 仍开放，等 bilingual 语料；anchors 设计已允许跨树共享。

## 8. 校准复现

```bash
# 四本 gold 的家族×层级与校准统计
.venv/bin/python /tmp/popo-rerun2/mine4.py        # 挖掘脚本（/tmp，一次性）
# 或直接用 validator：
# .venv/bin/python -c "… from toc_standard import validate_entries …"
# 见 test_toc_standard.GOLD_CASES 的基线常量
```

新增 gold case 的流程不变：`capture_case` → 人工核准 title/level → 按本文 §5
补一行校准 → 进门禁。
