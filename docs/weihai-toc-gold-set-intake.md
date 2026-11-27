# 金标集收录规范（TOC Gold-Set Intake）

> 适用范围：`gold/` 目录与 `post_processing/toc_eval/` 工具链。
> 上位文档：`docs/toc-self-learning-loop.md`（飞轮契约 §2.2）。
> 背景：R21 核查发现四个 approved 案例在默认管线下全部 EDS/coverage=1.0，
> 评测已饱和，无法为规则迭代提供梯度信号。本规范规定如何扩充金标集，
> 使评测重新具有区分力。**核心原则：新增会失败的案例，不改指标迁就规则。**

## 1. 收录动机与优先级

一个案例值得收录，当且仅当它携带当前管线**拿不到满分**的真实信号。按优先级：

| 优先级 | 来源 | 说明 |
|---|---|---|
| P0 | 生产/验收失败书目 | 人工判定输出目录确实不对的真实书，未被 `gold/` 覆盖 |
| P1 | 规则分歧类型 | 能区分现有规则分支的输入形态：部分卷题头（卷行在、其章行缺失）、越界切片残留、重复行、跨页标题——对应 `test_toc_skeleton_matrix.py` 的切片×重复×跨度×缺题头四个维度 |
| P2 | TraceView 采纳的补丁 | 客户端以 `origin="promoted-agent-patch"` 回填（capture.py 契约第 3 条） |
| — | 与现有案例同构且默认管线已 1.0 | **不收**。只增加跑分时间，不增加信号 |

每批收录后必须验证评测未饱和：`evaluate_gold()` 在默认包下至少有一个案例
`eds < 1.0` 或 `level_accuracy < 1.0`（approved 与 candidate 合计）。若全绿，
说明这批案例没有带来新信号，回到第 1 节重新选例。

## 2. 案例格式

沿用 `capture_case` 产物，目录 `gold/<case_id>/`，五件套：

| 文件 | 内容 | 谁写 |
|---|---|---|
| `input.json` | 推理产物原样（`blocks` + `toc` + `metadata`），capture 时逐字节冻结，规则改动不得刷新它 | `capture_case` |
| `expected.json` | `{"entries": [{title, level, page, node_id}, ...]}`，人工确认的唯一真值 | 人工审阅修订 |
| `source.json` | 溯源：`origin`、`doc_id`、`captured_by` | `capture_case` |
| `structure.json` | 默认包重放导出的脊骨（M4-B），expected 补丁不污染它 | `capture_case` |
| `revisions.json` | 基线台账（M4-B） | `capture_case` |

`case_id` 命名：`<书名拼音或短名>-<规则代次>-<序号>`，如 `weihai_shizhi_v1-r19`、
`weihai_shizhi_v1-r22-2`。代次后缀表示捕获时的规则包；同一书目在规则大改后
重新捕获时开新 id，不改老目录——`input.json` 冻结是重放可信的前提。

`origin` 取值：`capture`（默认包直录）/ `recapture-rNN`（代次重录）/
`promoted-agent-patch`（TraceView 补丁）。

## 3. 标注规范（expected.json 的人工修订）

1. **完整目录原则**：expected 是该书**应有的完整目录**，不是当前管线的输出。
   越界条目、垃圾行应删除；层级以书页实际结构为准，不以识别结果为准。
2. `node_id` 允许缺省（scorer 会退化为标题序列对齐，M4-A 语义）；能从
   脊骨对上的条目保留 id，纯人工补入的条目不带 id 即可。
3. `level` 用真实层级（根为 -1，正文条目从 1 起），与 `level_accuracy`、
   `level_jump_violations` 的口径一致。
4. 修订必须留痕：expected.json 的改动在 PR 描述中逐条列出「删/改/补了什么、
   依据哪一页」，禁止「对齐当前输出」式修订——那是把考题改成答案。
5. 涉及结构修复目标（如壳物化、编归位）的案例，验收断言**必须**以 strict-xfail
   测试前置写入（模式参考 `test_toc_skeleton_design_acceptance.py`），不得只在
   实现同批提交里补不变量。

## 4. 状态生命周期

```
capture_case(status="candidate")
        │  人工审 expected.json + PR 留痕
        ▼
   approved ──── evaluate_gold 门禁生效（gold-role 聚合 coverage ≥
        │        coverage_min；max_regressions: 0；coverage 或
        │        level_accuracy 任何下降即回归；sentinel 只报警不入门禁）
        │  证明饱和且无新信号 / 书目下线
        ▼
   archived（archive_case 标记 manifest；目录保留；不再进门禁）
```

- **candidate**：不进门禁，只出信息分。新案例一律先 candidate。
- **approved**：仅经 `approve_case` 或人工改 `manifest.json`，且第 3 节留痕完成。
- 反例门禁：**没有任何 candidate 处于失败态时禁止 approve 新批次**——
  先确认本批至少一例当前失败，否则按第 1 节末段处理。
- 退役（archived）已落地：`archive_case`（或 `python -m toc_eval archive
  --case-id <id>`）把 manifest 状态改为 `archived`；`evaluate_gold` 对
  archived 案例**不打分、不进门禁**（目录缺失也不算回归），案例目录保留，
  `revisions.json` 台账是历史证据。distill 只认 approved，archived 书目
  自动退出保护集。

## 5. 与规则迭代的衔接流程

每轮 TOC 规则改动（R22 起）按此顺序，顺序不可颠倒：

1. 从候选案例中挑出**当前失败**者作为本轮靶子，写明预期失败指标。
2. 为该靶子写 strict-xfail 验收测试（前置，红灯即本轮目标）；若属于新交互
   维度，扩充 `test_toc_skeleton_matrix.py` 的格点而非另起文件。
3. 改规则。通过标准：靶子案例转绿 **且** `evaluate_gold` 对全部 approved
   案例零回归。xfail 转 XPASS 即验收达成，必须删标记并同步 manifest 状态。
4. 规则包有语义变化时，新捕获案例的 `case_id` 用当代次后缀，老案例不动。

## 6. 禁止事项

- 禁止为了让某条规则「有收益」而修改既有案例的 expected。
- 禁止用 `overrides` 打分结果反写 expected——expected 只来自人工真值。
- 禁止在实现提交的同一批里补「从观察行为倒推」的不变量（R21 教训）。
- 禁止刷新既有 `input.json`；重录开新 case_id。
- 禁止把结构性验收塞进 gold 指标；结构不变量归验收测试与矩阵，gold 只
  度量 title 序列与层级。

## 7. 工具入口速查

```python
from toc_eval.capture import capture_case, approve_case, archive_case, list_cases
from toc_eval.score import score_case, evaluate_gold

capture_case(Path("task.json"), "some_book-r22", origin="capture")   # 默认 candidate
approve_case("some_book-r22")                                        # 人工确认
archive_case("some_book-r22")                                        # 退役：退出门禁，目录保留
evaluate_gold()                                                      # 门禁跑全集
score_case(Path("gold/some_book-r22"), overrides)                    # 单例带包打分
```

命令均从 `post_processing/` 目录或以仓库根为 CWD 经 `.venv/bin/python` 执行。
