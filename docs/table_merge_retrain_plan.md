# 跨页表格合并 — 重训方案与数据标准

> 配套文档：`docs/table_merge_followup_training.md`（背景 §1、标注规范 §3、
> 格式一致性 §4.5、E2E 验证 §4.7、评估方案 §6）。
> 本文聚焦**重训方案**与**重训数据标准**，并交付基于洛口案例的第一批重训数据。
>
> **当前状态（2026-08-29）**：方案与数据标准已定，第一批数据（洛口 5 对）已生成
> 并通过"prompt 与推理字节级一致"校验。**暂不重训**，等待更多案例积累。

---

## 1. 目标与范围

修复线上模型对跨页表格合并的误判，重点是 **C1a（行组边界分页、无跨页单元格）**
类——洛口 p6→p7 即此类，模型曾输出 `[]` 拒绝。

- **本轮交付**：重训方案 + 数据标准 + 第一批数据（洛口 5 对，含 1 个 C1a 正例、
  1 个 C3c 负例）。
- **不交付**：实际重训（等案例积累到阈值，见 §4 触发条件）。

**重要前提**：block 拆分（followup §5）已上线并验证。E2E 显示拆分后模型对
p6→p7 **自主判对**（无需 C1a 兜底）。因此重训的目标是**巩固**这一能力并泛化到
更多 C1a 案例，而非从零教会模型 C1a。

---

## 2. 重训数据标准（核心）

### 2.1 格式：与推理侧完全对齐（文本-only，单对，裸列表）

依据 §4.5 的核验结论：线上模型工作在**文本-only 的 markdown 单对 prompt + 裸列表
输出**格式，**不是** legacy 的 token 批量格式（`<|src_id|>...<|merge|>...`）。
因此重训数据必须采用推理侧格式，且**不带图片**（推理时 `popo_generate(prompt, None)`）。

**单一事实源**：prompt 模板与响应格式定义在 `data_engine/table_utils.py`：
- `build_table_merge_prompt(...)` — prompt 模板（inference 与数据生成共用）
- `format_cell_list_response(...)` — 裸列表响应格式
- `build_table_merge_sample(...)` — 样本组装

`post_processing/inference.py::add_table_merge` 已重构为委托调用
`build_table_merge_prompt`，**保证训练/推理 prompt 字节级一致**（已校验，见 §2.5）。

### 2.2 样本 Schema

```json
{
  "conversations": [
    {"from": "human", "value": "<build_table_merge_prompt 的输出>"},
    {"from": "gpt",   "value": "[0, 0, 0, 0, 0, 0]"}
  ],
  "type": "table_merge",
  "category": "C1a",
  "doc_id": "洛口主变试验报告",
  "meta": {
    "pair": "p6->p7",
    "table1_id": "洛口主变试验报告:22",
    "table2_id": "洛口主变试验报告:24",
    "page1": 6, "page2": 7,
    "merge": 1,
    "cell_list": [0, 0, 0, 0, 0, 0],
    "pre_filter": true,
    "col_count1": 14, "col_count2": 10,
    "visual_last_row_cells": 6,
    "source": "luokou_e2e_normalized_2026-08-29 (post block-splitting)"
  }
}
```

字段约定：
- **无 `image` 字段**（文本-only 任务）。
- `conversations[1].value`：`merge=1` 时为裸列表 `"[a, b, c]"`（逗号+空格）；
  `merge=0`（拒绝）时为 `"[]"`。
- `category`：样本类别（见 §2.3），用于分层评估与配比。
- `meta`：审计与分层用，不参与训练输入。

### 2.3 类别定义（与 followup §4.1 对齐）

| 类别 | 含义 | merge | cell_list 特征 |
|------|------|-------|----------------|
| **C1a** | 同一表在**行/行组边界**分页，无跨页单元格 | 1 | **全 0**，长度 = table1 末行视觉格数 |
| C1b | 同一表普通行边界分页，序号连续 | 1 | 全 0 或极少 1 |
| C1c | 同一表跨页，含少量跨页单元格 | 1 | 少量 1 |
| **C2** | 同一表，首列/大单元格（rowspan）跨页延续 | 1 | 含 1（延续格） |
| **C3a** | 硬负例：结构相似但实为不同表 | 0 | `[]` |
| C3b | 负例：列结构明显不匹配 | 0 | `[]` |
| C3c | 负例：table2 首行为表头/整行标题（新表起点） | 0 | `[]` |

### 2.4 标注规则（cell_list 口径，与 followup §3.2 一致）

- `cell_list` 长度 = **table1 末行的视觉单元格数**（含 rowspan 向下延伸的格）。
  用 `count_visual_last_row_cells(soup1)` 计算。
- 每位取值：`1` = 该格需与 table2 首行对应格**语义合并**（连字符、断句/断数、
  rowspan 延续）；`0` = 独立行内容。
- **C1a 必须全 0**（纯行拼接，无格合并）。
- 拒绝（merge=0）时 `cell_list = []`。

> **注意**：训练响应用**标注规范口径**（如 p6→p7 用 6 个 0），**不是**模型历史
> 输出（模型曾输出 10 个 0，长度偏长但全 0 无害）。训练数据以规范为准。

### 2.5 质量校验（每条样本必须通过）

1. **prompt 一致性**：`build_table_merge_prompt` 生成的 prompt 与推理侧
   `add_table_merge` 输出字节级一致（同一函数保证；洛口 4 对已校验 ✓）。
2. **长度一致性**：`len(cell_list) == count_visual_last_row_cells(soup1)`
   （merge=1 时）；merge=0 时 `cell_list == []`。
3. **可解析性**：`extract_last_coordinates(response) == cell_list`（响应能被
   推理侧解析器正确还原）。
4. **HTML 有效性**：table1/table2 均为合法 `<table>`，含 ≥1 个 `<tr>`。
5. **类别-标签自洽**：C1a ⇒ 全 0；C3* ⇒ merge=0 且 `[]`。

### 2.6 新增案例的标准流程（可扩展管线）

每积累一个新文档案例，按以下三步纳入重训集：

```bash
# 1. 归一化（含 block 拆分），得到 normalized JSON
python post_processing/label_normalization.py --model mineru \
  --input-dir <mineru根>/mineru --doc-id <doc> \
  --output-dir <out>/label_normalization --pdf-map-json <doc->origin.pdf>

# 2. 提取该文档的边界对 fixture（真实拆分后 HTML + 人工 GT 标签）
#    （洛口用 extract_luokou_fixture.py；新文档需先人工标注 GT）
python data_engine/table_merge_retrain/extract_luokou_fixture.py <normalized.json>

# 3. 生成样本（prompt 自动与推理对齐）
python data_engine/table_merge_retrain/build_samples.py \
  --fixture <fixture.json> --out data_engine/table_merge_retrain/samples/<doc>_batch.json
```

**人工环节**：GT 标签（merge / cell_list / category）必须人工确认，尤其是
C1a（正例）与 C3a（硬负例）——这两类是模型最易错、也最影响指标的类型。

---

## 3. 第一批数据（洛口，已生成）

- **文件**：`data_engine/table_merge_retrain/samples/luokou_batch1.json`（5 样本）
- **fixture**：`data_engine/table_merge_retrain/fixtures/luokou_real_tables.json`
  （真实拆分后 HTML + GT 标签，来源：2026-08-29 E2E 归一化 + `luokou_pairs.py`）

| pair | 类别 | merge | cell_list | 说明 |
|------|------|-------|-----------|------|
| p2→p3 | C2 | 1 | `[1,0,0,0,0,0,0,0]` | 首列"高压侧"rowspan 跨页延续 |
| p3→p4 | C1b | 1 | `[0,0,0,0,0]` | 普通行边界，序号连续 |
| p4→p5 | C2 | 1 | `[1,1]` | "规程要求"大单元格跨页延续 |
| p5→p6 | C3c | 0 | `[]` | table2 首行为第 10 节标题（新表）→ 拒绝 |
| **p6→p7** | **C1a** | 1 | `[0,0,0,0,0,0]` | **行组边界分页，全 0（目标案例）** |

**校验结果**：4 个模型送检对的 prompt 与 E2E raw 记录**字节级一致** ✓；
负样本 p5→p6（预筛拦截，无 raw 记录）prompt 亦正确生成 ✓。

**配比现状**：C1a 仅 1 条、C3a 0 条——**远未达到重训阈值**（见 §4）。

---

## 4. 重训触发条件与方案

### 4.1 何时重训（触发条件，全部满足才启动）

| 条件 | 阈值 | 当前 |
|------|------|------|
| C1a 正例（人工确认） | ≥ 200 | 1 |
| C3a 硬负例（人工确认） | ≥ 150 | 0 |
| 其余类别（C1b/C1c/C2/C3b/C3c） | 各 ≥ 50 | C2=2, C1b=1, C3c=1 |
| 覆盖文档数 | ≥ 30 份不同文档 | 1 |
| 格式一致性 | 已对齐推理侧（§2.1） | ✓ 已对齐 |

> 在满足上述阈值前，**不重训**。继续用 §2.6 流程积累案例。
> 过渡期由 C1a 规则兜底（followup §4.6）+ block 拆分保证线上正确。

### 4.2 训练方案（触发后执行）

- **基座**：当前线上 Popo 模型（`models/MinerU-Popo`，Qwen3-VL 系）做 SFT。
- **数据混合**：新增 table_merge 样本占混训集 **≥ 30%**（followup §7-W3），
  其余为存量任务数据（contd/title/image 等），防止灾难性遗忘。
- **格式**：全部采用 §2 标准（文本-only、单对、裸列表）。**不得**混入 legacy
  token 格式样本（§4.5 已确认二者不一致）。
- **超参**：沿用现有 SFT 配置；首轮小 lr 验证 C1a Recall 提升，再放大。
- **负例平衡**：C3a 硬负例与 C1a 正例按 ≥ 3:4 配比，避免从"漏合并"摆向"过拒绝"。

### 4.3 评估与验收（followup §6.2）

| 指标 | 验收标准 |
|------|----------|
| 合并决策 Accuracy（pair 级） | ≥ 95% |
| **C1a Recall** | **≥ 90%**（当前线上 0/1 误判） |
| C3 Precision（拒绝侧） | ≥ 95%，不低于基线 |
| cell_list Exact Match（merge=1） | ≥ 90% |
| cell_list 列级 Accuracy | ≥ 95% |
| 端到端（洛口） | 第 11 节表 36 行、第 3 节表 59 行，grid 校验通过 |

评估集：洛口 5 对（固定回归）+ 分层评测集（每类 ≥ 50 对，人工冻结，不参与训练）。

### 4.4 上线与兜底回收

1. 灰度：新模型先小流量，对比 C1a Recall / C3 Precision / 端到端表格数。
2. 兜底回收：若 C1a Recall ≥ 90%，将 C1a 规则兜底（followup §4.6）**降级为仅告警**
   （记录 `rule_override` 但不覆盖），观察一个周期后移除。
3. 回滚预案：保留旧模型 + 兜底组合，指标回退即回滚。

---

## 5. 目录与文件清单

```
data_engine/table_merge_retrain/
├── build_samples.py              # 样本生成器（prompt 与推理共用同一函数）
├── extract_luokou_fixture.py     # 洛口 fixture 提取（真实拆分后 HTML + GT）
├── fixtures/
│   └── luokou_real_tables.json   # 洛口 5 对 fixture（HTML + GT 标签）
└── samples/
    └── luokou_batch1.json        # 第一批重训数据（5 样本）

data_engine/table_utils.py        # build_table_merge_prompt / format_cell_list_response
                                  # / build_table_merge_sample（单一事实源）
post_processing/inference.py      # add_table_merge 委托 build_table_merge_prompt
eval/table_merge_gt/luokou_pairs.py  # GT 标签源（已加 category 字段）
```

---

## 6. 风险与注意事项

- **C1a 样本稀缺**：C1a 是"行组边界恰好分页"的特定模式，自然占比低，需定向挖掘
  （`is_c1a_candidate` 启发式 + 人工确认）。这是重训进度的主要瓶颈。
- **C3a 硬负例不足**：若硬负例不够，模型可能过拒绝。挖掘时优先找"结构相似但
  不同表"的边界（如相邻两节表列数相同）。
- **cell_list 长度边界**：模型历史输出偶有长度偏长（p6→p7 输出 10 个 0 vs 规范 6）。
  合并管线用 `min()` 取长，全 0 场景无害；但"部分 1"且长度不匹配的变体需关注
  （followup §4.7 备注）。
- **格式纪律**：任何新样本必须经 `build_samples.py` 生成（保证 prompt 对齐），
  禁止手写 prompt 或混入 token 格式。
