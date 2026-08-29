# 跨页表格合并 · 后续训练指导文档

> **目标问题**：LLM 将"无跨页单元格的续表"误判为不可合并（洛口主变试验报告 p6→p7 案例）。
> **关联代码**：
> - `data_engine/add_link.py` — 训练数据生成（`table_merge_prompt` / `table_merge_format` / `add_linkings_table_merge`）
> - `data_engine/table_merge_filter.py` — 预筛（`filter_table_merge_candidates`）
> - `post_processing/inference.py` — 推理（`filter_table_merge` / `add_table_merge` / `extract_last_coordinates`）
> - `post_processing/table_merge_utils.py` — 合并管线（`merge_table_html` / `merge_row_cells_by_cell_list`）
>
> **数据来源**：本文所有示例均来自"洛口主变试验报告"（7 页）真实推理记录
> （`table_merge_chunk_0000~0003.json`）与归一化中间结果，非虚构数据。

---

## 1. 背景

洛口主变试验报告端到端验证中，跨页表格合并共 5 个相邻页表对，4 个正确处理，1 个误判：

| 页对 | 块 ID | T1 列数 | T2 列数 | 模型输出 | Ground Truth | 结果 |
|------|-------|:------:|:------:|----------|--------------|:----:|
| p2→p3 | 4→6 | 8 | 8 | `[1,0,0,0,0,0,0,0]` | 合并，第 0 列跨页（"高压侧" rowspan=27 延续） | ✅ |
| p3→p4 | 6→8 | 8 | 9 | `[0,0,0,0,0]` | 合并，全 0（第 7 行→第 8 行普通行边界） | ✅ |
| p4→p5 | 8→10 | 9 | 9 | `[1,1]` | 合并，"规程要求"单元格跨页延续 | ✅ |
| p5→p6 | 10→12 | 9 | 14 | （预筛拦截，未送 LLM） | 不合并（第 9 节表 → 第 10 节新表） | ✅ |
| **p6→p7** | **12→14** | **14** | **10** | **`[]`（拒绝）** | **合并，全 0（10 列双栏续表，无跨页单元格）** | ❌ |

p6→p7 是"有载调压切换装置的检查和试验"（第 11 节）表的跨页续表：p6 末尾分接位置到 `08-09`，
p7 开头从 `09-10` 继续，序号严格连续，两页为同一 10 列双栏结构（`分接位置|项目|A相|B相|C相` × 2 组），
**分页恰好落在"行组边界"**——p6 末行是 `07-08`/`08-09` 两个 4 行组的最后一行（过渡同期），
p7 首行是 `09-10`/`10-11` 两个新 4 行组的第一行（过渡时间）。没有任何单元格被分页切断。

---

## 2. 案例分析：p6→p7 为什么被误判

### 2.1 实际边界数据（推理 prompt 原文）

```
## Table 1 (Previous Page - Last Table)
**Last Row(s) Data:**
[['rowspan=4, 07-08', 'colspan=2, 过渡同期/ms', 'colspan=4, 1.2',
  'rowspan=4, 08-09', 'colspan=2, 过渡同期/ms', 'colspan=4, 1.4']]

## Table 2 (Current Page - First Table)
**First Data Row(s):**
[['rowspan=4, 09-10', '过渡时间/ms', '76.9', '75.5', '76.8',
  'rowspan=4, 10-11', '过渡时间/ms', '76.8', '75.4', '76.9']]
```

模型输出 `[]`（拒绝）。**正确输出应为 `[0,0,0,0,0,0]`**（6 个 0，见 §3.2 长度规范）。

### 2.2 与成功的全 0 案例 p3→p4 对比

| | p3→p4（✅ 输出全 0） | p6→p7（❌ 输出 `[]`） |
|---|---|---|
| 分页位置 | 普通行边界（第 7 行 → 第 8 行） | **重复行组边界**（4 行组末行 → 下一组首行） |
| 边界行类型 | 相同（都是"序号+数值"数据行） | **不同**（过渡同期行 vs 过渡时间行） |
| 边界行视觉单元格数 | 5 / 5（一致） | 6 / 10（不一致，colspan 模式不同） |
| 续表信号 | 序号 7→8 连续 | 序号 08-09→09-10 连续（信号更强但更隐蔽） |

结论：模型学到的（隐式）判据接近"**边界行结构相似 → 合并**"。当边界行类型不同
（行组边界分页）时，模型回退到保守拒绝。这不是"模型不会输出全 0"（p3→p4 已证明会），
而是**训练数据中缺少"行组边界分页 + 无跨页单元格"这一子类的正样本**。

### 2.3 根因分解（三层）

1. **训练数据缺口（主因，本文档解决）**
   现有训练数据缺少 C1a 类样本：续表、无跨页单元格、分页落在重复行组边界。
   模型对该子类没有学过"应输出全 0 的 merge=1"，遇到结构差异即拒绝。

2. **上游 block 污染（次因，本案例的前置修复项，见 §5）**
   p6 的 table block 实际包含**两个逻辑表**：第 10 节"套管的介质损耗角正切值 tanδ 和电容量"
   （14 列 grid，row 0–22）+ 第 11 节"有载调压切换装置的检查和试验"（row 23–40）。
   MinerU 将相邻两表合成了一个 block，导致：
   - `calculate_table_total_columns` 对 p6 返回 14（与 p7 的 10 不一致）；
   - 训练侧 prompt 的 `col_count` 字段为 14 vs 10，触发 prompt 规则 (1)
     "列数不同 → 输出 []"——**模型按规则拒绝反而是"合规"的**；
   - 若不拆分该 block，即使模型判对 merge=1，合并管线也会把第 10 节的行并入第 11 节表，
     且 `adjust_table_rows_colspan` 会把 p7 的 10 列行拉伸到 14 列，产出错误表格。
   - 另注意：同一逻辑表跨页的 grid 宽度也不一致（p6 第 11 节部分为 14 列 grid、
     colspan 不规则；p7 为干净的 10 列 grid），这是 MinerU HTML 抽取的跨页不一致性，
     合并管线目前只能 best-effort 处理。

3. **Prompt 规则与标注口径不一致（随数据一并修正，见 §4.4）**
   - 规则 (1) 用"整表列数"判断，应改为"边界行列结构"判断；
   - 规则 (3) 说"judgement 长度 = 表列数"，但管线实际按**边界行视觉单元格数**消费
     （`merge_row_cells_by_cell_list` 中 `max_idx = min(len(visual_last_row_cells), len(cells2), len(cell_list))`），
     3 个判对的真实案例输出长度全部等于 table1 末行视觉单元格数（8/5/2），
     p6→p7 的正确长度应为 6，均不等于表列数（8/9/9/10）。
     标注口径必须统一为前者，否则训练标签与管线行为错位。

---

## 3. 标注规范（生成数据前必须先统一）

### 3.1 `merge` 判定

- **merge=1**：两片段属于同一逻辑表。判据（满足任一强信号 + 无冲突信号）：
  - 行号/序号/编号严格连续（如 `08-09 → 09-10`、`7 → 8`）；
  - 同节标题/caption 延续，列结构（列数、列语义）一致；
  - 存在跨页单元格（rowspan 延续、文字/数字被截断）——此时必然 merge=1。
- **merge=0**：满足任一冲突信号：
  - table2 首行是**表头行或标题行**（出现"序号/项目/A相"等表头词，或整行 colspan 标题）；
  - 分属不同章节（caption/节号变化）；
  - 边界行列结构明显不匹配且无连续编号信号。

### 3.2 `cell_list` 规范（重要，与管线对齐）

- **长度 = table1 末行（视觉末行，含 rowspan 延伸下来的单元格）的视觉单元格数**。
  不是表列数。管线消费逻辑：`max_idx = min(len(visual_last_row_cells), len(cells2), len(cell_list))`，
  多标的位被忽略，少标的位会导致跨页单元格漏合并。
- **第 i 位 = 1**：table1 末行第 i 个视觉单元格与 table2 首行第 i 个单元格是**同一个逻辑单元格**
  被分页切断（rowspan 延续、文字截断、数字/日期拆分），需语义合并。
- **第 i 位 = 0**：两单元格是各自独立的内容，**即使内容相似或相同**（如两行都是"过渡同期/ms"）。
- **全 0 是合法且常见的正样本输出**（分页恰好在行边界/行组边界时），不得当作"拒绝"处理。
- merge=0 时 `cell_list` 为空。

### 3.3 边界情况

- table2 首行是**重复表头**（续表但次页重印了表头）：merge=1，cell_list 全 0
  （表头行由管线 `detect_table_headers` 去重，不参与 cell_list 对齐）。
- table1 末行存在未消费的 rowspan（单元格被切断）：对应列必须标 1。
- 空单元格：结合整行上下文与 caption 判断，不因空而默认 0。

---

## 4. 训练数据设计

### 4.1 样本类别与规模建议

| 类别 | 定义 | 标签 | 现状 | 建议新增量 |
|------|------|------|------|-----------|
| **C1a** | 续表，无跨页单元格，**分页在重复行组边界**（边界行类型不同） | merge=1，cell_list 全 0 | **缺失（本次误判根因）** | **≥ 200 对** |
| C1b | 续表，无跨页单元格，分页在普通行边界（边界行类型相同） | merge=1，cell_list 全 0 | 少量（p3→p4 型） | ≥ 150 对 |
| C1c | 续表，次页重复表头 | merge=1，cell_list 全 0 | 少量 | ≥ 100 对 |
| C2 | 续表，有跨页单元格（rowspan 延续/文字截断） | merge=1，cell_list 含 1 | 已有主力 | ≥ 300 对（保持） |
| C3a | **硬负例**：结构相似但不同表（同域、同列结构，table2 以表头/标题行开头） | merge=0 | 缺失 | **≥ 150 对** |
| C3b | 负例：列结构明显不同 | merge=0 | 已有 | ≥ 100 对 |
| C3c | 负例：上一节表尾（含"规程要求/备注"行）+ 下一节新表头 | merge=0 | 少量（p5→p6 型） | ≥ 100 对 |

配比建议：C1 : C2 : C3 ≈ 4 : 3 : 3，其中 C1a 占 C1 的 40% 以上；
与存量数据混合时，新增样本占比建议 ≥ 30%，避免被存量分布淹没。

### 4.2 数据示例（`table_merge_format` 格式，真实数据）

以下示例严格遵循 `data_engine/add_link.py::table_merge_format` 的输入/输出格式。
输入为 human 侧（`<image>` + 两个 block 的 `<|id|>...<|last_rows|>...<|first_rows|>...`），
输出为 gpt 侧（`<|src_id|>...<|merge|>...<|cell_list|>...`）。

#### 示例 1 · C1a 核心新样本（真实 p6→p7，上游拆分后的干净版本）

分接序号 08-09 → 09-10 连续，行组边界分页，无跨页单元格。
cell_list 6 个 0 = table1 末行 6 个视觉单元格（`07-08`、`过渡同期/ms`、`1.2`、`08-09`、`过渡同期/ms`、`1.4`）。

```
<image>
Table Merge Detection: <|id|>12<|page|>6<|col_count|>10<|caption|><|last_rows|>[["rowspan=4, 07-08", "colspan=2, 过渡同期/ms", "colspan=4, 1.2", "rowspan=4, 08-09", "colspan=2, 过渡同期/ms", "colspan=4, 1.4"]]<|first_rows|>[]
<|id|>14<|page|>7<|col_count|>10<|caption|><|last_rows|>[]<|first_rows|>[["rowspan=4, 09-10", "过渡时间/ms", "76.9", "75.5", "76.8", "rowspan=4, 10-11", "过渡时间/ms", "76.8", "75.4", "76.9"]]
```

```
<|src_id|>12<|tgt_id|>14<|merge|>1<|cell_list|>0,0,0,0,0,0
```

> 注：`col_count` 使用上游拆分后 p6 第 11 节表的列数（10）。若使用未拆分 block 的原始值
> （14 vs 10），与 prompt 规则 (1) 冲突，**不应**作为 C1a 训练样本（见 §5）。

#### 示例 2 · C1b（真实 p3→p4，普通行边界，全 0）

序号 7 → 8 连续，边界行类型相同。cell_list 5 个 0 = table1 末行 5 个视觉单元格。

```
<image>
Table Merge Detection: <|id|>6<|page|>3<|col_count|>8<|caption|><|last_rows|>[["colspan=2, 7", "colspan=2, 10.738", "0.03", "colspan=2, 0.05", "0.05"]]<|first_rows|>[]
<|id|>8<|page|>4<|col_count|>9<|caption|><|last_rows|>[]<|first_rows|>[["8", "colspan=2, 10.608", "colspan=2, 0.11", "colspan=2, 0.13", "colspan=2, 0.14"]]
```

```
<|src_id|>6<|tgt_id|>8<|merge|>1<|cell_list|>0,0,0,0,0
```

#### 示例 3 · C2（真实 p2→p3，第 0 列跨页单元格）

"高压侧" rowspan=27 从 p2 延续到 p3，第 0 列标 1；其余 7 列独立标 0。

```
<image>
Table Merge Detection: <|id|>4<|page|>2<|col_count|>8<|caption|><|last_rows|>[["rowspan=27, 高压侧", "rowspan=3, 9", "C-0", "0.2972", "0.2978", "0.2977", "0.21", "rowspan=3, 0.57"]]<|first_rows|>[]
<|id|>6<|page|>3<|col_count|>8<|caption|><|last_rows|>[]<|first_rows|>[["rowspan=24, ", "rowspan=3, 10", "A-0", "0.3025", "0.3084", "0.3033", "0.30", "rowspan=3, 1.18"]]
```

```
<|src_id|>4<|tgt_id|>6<|merge|>1<|cell_list|>1,0,0,0,0,0,0,0
```

#### 示例 4 · C2（真实 p4→p5，"规程要求"大单元格跨页延续）

"规程要求"单元格与右侧说明文字均跨页（第 1 条 → 第 2 条续文），2 列全标 1。

```
<image>
Table Merge Detection: <|id|>8<|page|>4<|col_count|>9<|caption|><|last_rows|>[["规程要求", "colspan=8, 1被测绕组的tanδ值不宜大于产品出厂试验值的130%,当大于130%时,可结合其他绝缘试验结果综合分析判断;"]]<|first_rows|>[]
<|id|>10<|page|>5<|col_count|>9<|caption|><|last_rows|>[]<|first_rows|>[["", "colspan=8, 2换算至同一温度进行比较70°C时介质损耗因数要求330kV及以上: tgδ≤0.5%;110(66)kV-220kV: tgδ≤0.8%;35kV及以下≤1.5%3绕组电容量与出厂试验值相超过±3%,应予以注意。"]]
```

```
<|src_id|>8<|tgt_id|>10<|merge|>1<|cell_list|>1,1
```

#### 示例 5 · C3c 负例（真实 p5→p6，上一节表尾 + 下一节新表）

table1 末行是第 9 节表的"规程要求"收尾行；table2 首行是第 10 节新表的整行标题
（`colspan=14` 的节标题）+ 新表头。节号 9→10 变化、table2 以标题行开头 → 拒绝。

```
<image>
Table Merge Detection: <|id|>10<|page|>5<|col_count|>9<|caption|><|last_rows|>[["colspan=4, 规程要求", "colspan=5, 采用2500V兆欧表测量,持续时间1min,绝缘电阻值不小于1000MΩ,应无闪络及击穿现象。"]]<|first_rows|>[]
<|id|>12<|page|>6<|col_count|>14<|caption|><|last_rows|>[]<|first_rows|>[["colspan=14, 10.套管的介质损耗角正切值tanδ和电容量"], ["colspan=3, 相别/项目", "colspan=2, tanδ(%)出厂值", "colspan=2, tanδ(%)实测值", "电容量铭牌值(pF)", "colspan=2, 电容量实测值(pF)", "colspan=2, 电容量互差(%)", "colspan=2, 绝缘电阻(GΩ)"]]
```

```
<|src_id|>10<|tgt_id|>12<|merge|>0<|cell_list|>
```

#### 示例 6 · C3a 硬负例（合成：同结构不同表，table2 以表头行开头）

与示例 1 同域同列结构（10 列双栏），但 table2 是**另一张新表**：首行是表头行
（`分接位置|项目|A相|...`），且无序号连续信号。用于压制"结构相同就合并"的过拟合。

```
<image>
Table Merge Detection: <|id|>20<|page|>7<|col_count|>10<|caption|><|last_rows|>[["rowspan=4, 15-16", "colspan=2, 过渡同期/ms", "colspan=4, 1.5", "rowspan=4, 16-17", "colspan=2, 过渡同期/ms", "colspan=4, 1.5"]]<|first_rows|>[]
<|id|>21<|page|>8<|col_count|>10<|caption|><|last_rows|>[]<|first_rows|>[["分接位置", "项目", "A相", "B相", "C相", "分接位置", "项目", "A相", "B相", "C相"]]
```

```
<|src_id|>20<|tgt_id|>21<|merge|>0<|cell_list|>
```

> 示例 6 为按真实表结构合成的教学样本；批量合成 C3a 时，可取语料中"同文档相邻两表"
> （table1 末行 + table2 表头行）自动构造，无需人工编写。

### 4.3 数据采集管线（`data_engine/add_link.py` 改造点）

**现状**：`add_linkings_table_merge` 只对**通过** `filter_table_merge_candidates` 的表对
调用 LLM 标注并生成训练样本；被预筛拦截的表对（如 p5→p6）不产生任何样本。
因此负样本（C3）与"预筛放行但 LLM 应拒绝"的样本天然稀缺。

改造建议（按优先级）：

1. **收集被预筛拦截的表对作为 C3 负样本**（P0）
   在 `filter_table_merge_candidates` 返回 `can_merge=False` 的分支，
   同样构造 `judge_blocks` 与拼接页图，以 `merge=0, cell_list=[]` 自动生成样本
   （预筛规则本身即负信号），并按 10%~20% 抽样送人工复核，防止预筛误杀污染负样本。

2. **C1a 候选挖掘启发式**（P0，已实现于 `data_engine/table_utils.py::is_c1a_candidate`）
   在语料上批量扫描相邻页表对，满足以下条件者进入 C1a 候选池：
   ```python
   def is_c1a_candidate(soup1, soup2, header_rows2=0, grid_tolerance=5):
       rows1 = soup1.find_all("tr")
       # (1) table1 无跨页单元格：所有 rowspan 在表内消费完毕
       for r, row in enumerate(rows1):
           for cell in row.find_all(["td", "th"]):
               if r + int(cell.get("rowspan", 1) or 1) > len(rows1):
                   return False
       first_row2 = soup2.find_all("tr")[header_rows2]
       cells2 = first_row2.find_all(["td", "th"])
       # (2) table2 首个数据行开启新行组：存在 rowspan>1 的单元格
       if not any(int(c.get("rowspan", 1) or 1) > 1 for c in cells2):
           return False
       # (3) 边界行同属一个 grid：两行的有效列数（grid 宽度）差在容差内
       #     注意 MinerU 跨页 colspan 不规则，用 grid 宽度而非视觉单元格数比较；
       #     容差放宽到 5（洛口 p6 第 11 节表 14 列 grid vs p7 10 列 grid，差 4）
       if abs(eff_cols(last_row1) - eff_cols(first_row2)) > grid_tolerance:
           return False
       # (4) table2 首行不是延续行：与 table1 末行非空单元格对齐的空格
       #     表示 C2 rowspan 延续（如洛口 p2->p3 高压侧），不是 C1a 行组边界
       for c1, c2 in zip(rows1[-1].find_all(["td", "th"]), cells2):
           if not c2.get_text(strip=True) and c1.get_text(strip=True):
               return False
       return True
   ```
   洛口真实数据验证：p6(第11节)→p7 命中，p2→p3（C2）/p3→p4（C1b）/p5→p6（C3c）均排除。
   候选池再经强 LLM 预标注 + 人工复核产出最终标签。

3. **标注流程**（P1）
   强 LLM（GPT-4o/Claude 级别）按 §3 标注规范预标注 → 人工全量复核 C1a/C3a、
   抽样复核其余类别。标注界面必须同时展示拼接页图（`concatenate_pdf_pages_with_border`
   已支持）与边界行文本，避免纯文本标注漏看版式。

4. **样本元数据**（P1）
   `table_merge_format` 产出的 item 增加 `"category"` 字段（C1a/C1b/C1c/C2/C3a/C3b/C3c）
   与 `"doc_id"`，用于分层评估与数据配比控制；不改变 conversations 结构，向后兼容。

5. **格式一致性校验**（P0，风险项）
   当前**训练输出格式**（`<|src_id|>...<|merge|>...<|cell_list|>...`）与
   **推理侧实际模型输出**（裸列表 `[1, 0, 0, 0, 0, 0, 0, 0]`，由
   `extract_last_coordinates` 宽松解析）不一致；训练 prompt（`table_merge_prompt`，
   JSON + `<|col_count|>`）与推理 prompt（`add_table_merge`，markdown、无列数）也不一致。
   说明线上模型并非由当前 `table_merge_format` 数据直接训练，或格式经历过变更。
   **重训前必须确认**：新数据格式与推理 prompt/解析器对齐（二选一统一），
   否则新样本的格式信号会与线上行为冲突。建议以推理侧格式为准回改训练格式，
   或保留训练格式并同步升级推理 prompt 与解析器。

### 4.4 Prompt 同步优化（`table_merge_prompt`）

随新数据同步修改 `data_engine/add_link.py::table_merge_prompt`：

1. **规则 (1)**：`If the two table fragments have different column counts ...`
   → 改为按**边界行列结构**判断：
   "If the column structure of the boundary rows (last row of Table 1 vs first data row of
   Table 2) clearly does not match and there is no continuous numbering, output []."
   （整表列数受上游 block 污染影响，不可靠；边界行结构才是判据。）
2. **规则 (3)**：`The length of judgment must be equal to the number of columns in the table.`
   → 改为："The length of judgment must equal the number of visual cells in the last row of
   Table 1 (including cells extended by rowspan)."（与管线消费逻辑对齐，见 §3.2。）
3. **新增规则 (7)**：明确全 0 正样本：
   "If the two fragments are the same table split exactly at a row or row-group boundary
   (no cell is cut across the page break), output a judgment list of all 0s.
   An all-zero list means MERGE, not rejection."
4. **新增规则 (8)**：表头/标题行拒绝信号：
   "If the first data row of Table 2 is a header row or a full-width section title,
   the two fragments are different tables; output []."
5. **Few-shot**：在 prompt 中附 2 个示例（示例 1 的 C1a + 示例 6 的 C3a），
   与训练数据同源，防止 prompt 与数据口径漂移。
6. 推理侧 `add_table_merge` 同步上述规则要点（保持两侧语义一致）。

### 4.5 Upstream 对比结论：训练/推理格式一致性核验（2026-08-29）

**对比方法**：`git diff upstream/master 837da33`（upstream = `opendatalab/MinerU-Popo`，
837da33 = 本轮修改前的本地状态），覆盖全部表格合并相关文件；并用洛口报告真实推理记录
（`table_merge_chunk_0000~0003.json` 的 `raw_response`）交叉验证线上模型实际输出。

**发现**：

| 文件 | 本地 vs upstream 差异 | 说明 |
|------|----------------------|------|
| `data_engine/add_link.py` | **零 diff** | 训练数据生成与 upstream 完全一致 |
| `data_engine/table_utils.py` | **零 diff**（本轮修改前） | `extract_last_coordinates` 等与 upstream 一致 |
| `data_engine/table_merge_filter.py` | **零 diff** | 预筛与 upstream 一致 |
| `post_processing/inference.py` | +502 / -43 行 | 本地改动为 async→顺序执行、内存清理、caption/col_count 接线等；**表格合并 prompt（`add_table_merge`）与解析器（`extract_last_coordinates`）调用不在 diff 中** |
| `post_processing/table_merge_utils.py` | +39 / -64 行 | 合并管线重构，不涉及输入输出格式 |

**结论**：

1. **训练/推理格式不一致是 upstream 继承的，非本地修改引入**：
   - 训练数据格式（`table_merge_format`）：批量 token 格式，输入
     `<|id|>...<|col_count|>...<|caption|>...<|last_rows|>...<|first_rows|>...`，
     输出 `<|src_id|>...<|tgt_id|>...<|merge|>...<|cell_list|>...`；
   - 推理 prompt（`add_table_merge`）：markdown 单对格式；
   - 推理解析器（`extract_last_coordinates`）：宽松解析模型输出中最后一个 `[...]` 裸列表。
2. **线上模型实际输出为裸列表**（洛口真实记录）：`[1,0,0,0,0,0,0,0]` / `[0,0,0,0,0]` /
   `[1,1]` / `[]`，与训练数据的 token 输出格式完全不符。说明线上模型并非由当前
   `table_merge_format` 数据直接训练（或训练数据格式经历过变更、与推理侧未同步）。
3. **p6→p7 误判是内容级问题，不是格式问题**：其余 3 对模型输出格式全部正确（裸列表），
   仅 p6→p7 的合并决策错误（缺 C1a 样本，见 §2）。

**对计划的影响**：

- 保留既有风险项：格式一致性确认前，新数据不得直接混入存量训练集（§7）；
  重训前必须统一格式（§4.3-5 的二选一方案）。
- **规则级兜底（本轮已实现，见 §4.6）**：不依赖重训，用 `is_c1a_candidate` 启发式
  兜住 C1a 误判模式，先保证洛口报告端到端正确。

### 4.6 规则级兜底：C1a 误判救援（已实现，不依赖重训）

**问题**：线上模型对 C1a 对（行组边界分页、无跨页单元格）输出 `[]` 拒绝
（洛口 p6→p7）。重训完成前需要规则级兜底保证端到端正确。

**实现**（本轮）：

- `data_engine/table_utils.py::c1a_fallback_cell_list(soup1, soup2, header_rows2, grid_tolerance)`：
  `is_c1a_candidate` 四条件全中时，返回长度 = table1 末行视觉单元格数的全 0 cell_list；
  否则返回 None。配套 `count_visual_last_row_cells`（含 rowspan 延伸格计数，与 §3.2 口径一致）。
- `post_processing/inference.py::_process_table_merge_pair`：模型输出为空（拒绝）时调用
  `_c1a_fallback_for_pair`；命中则覆盖为全 0 合并，block 标记
  `cell_list_source: "c1a_rule_fallback"`，raw 记录写入 `rule_override: true`（可审计）。

**安全性论证**：C1a 对的全 0 合并是纯行拼接（无单元格文本拼接、无 rowspan 延伸），
最坏假阳性（两张不同表被拼接）也不丢数据，仅逻辑表边界错误；触发条件是
预筛（6 条件）∩ 模型拒绝 ∩ C1a（4 条件）的三重交集，范围极窄。

**验证**：

- 单测：`post_processing/test_table_merge.py`（C1a 命中返回 6 个 0 且与 GT 长度一致；
  C2/C1b/C3c 均返回 None；全 0 合并管线行为 = 纯行拼接）。
- 真实数据：洛口归一化数据（block 拆分后）p6→p7 命中，p2→p3（C2）/p3→p4（C1b）不命中。

**局限**：这是重训前的过渡措施。C1a 样本混训、模型重训后应重新评估兜底
（若模型 C1a Recall ≥ 90%，可移除兜底或降级为仅告警模式）。

### 4.7 完整 E2E 验证结果（2026-08-29，洛口主变试验报告真实数据）

使用真实 MinerU 输出（`~/.TraceView/洛口主变试验报告/mineru/.../hybrid_auto`）+
仓库内 Popo 模型（`models/MinerU-Popo`，17GB）跑通全管线：
`label_normalization`（含 block 拆分）→ `run_inference`（真实模型）→ `get_json_tree`。

**1. Block 拆分生效**：p6 由 1 个 41 行污染表拆为 2 个 block——
第 10 节表（23 行，独立）+ 第 11 节表 part 1（18 行，分接 01-02~07-08）。

**2. 模型推理：4 对全部自主判对，兜底未触发**（`rule_override` 全 False）：

| 表对 | 模型输出 | 类别 | 结果 |
|------|----------|------|------|
| p2→p3 | `[1,0,0,0,0,0,0,0]` | C2（首格合并） | ✓ 正确 |
| p3→p4 | `[0,0,0,0,0]` | 全 0 | ✓ 正确 |
| p4→p5 | `[1,1]` | 双格合并 | ✓ 正确 |
| **p6→p7** | `[0,0,0,0,0,0,0,0,0,0]` | **C1a 全 0** | **✓ 正确（原误判案例）** |
| p5→p6 | （未送模型） | 预筛拦截 | ✓ 正确 |

**关键结论**：p6→p7 的误判在 block 拆分后**被模型自主修正**——拆分前 p6 是
41 行污染表（第 10/11 节混排，grid 14 列与 10 列交替），拆分后 p6 末表是干净的
第 11 节表（18 行），模型正确输出全 0。这印证了 §5 的判断：**block 拆分是
p6→p7 误判的主因**，C1a 兜底（§4.6）作为安全网保留但本次未触发。

**3. 最终树验证**（`get_json_tree` 输出）：
- 第 11 节表 = **36 行**（18+18 合并），8 个分接位置 01-02~15-16 顺序完整，
  无丢失无重复，p6 部分（01-02~07-08）与 p7 部分（09-10~15-16）无缝衔接；
- 第 3 节表 = 59 行（p2→p3 C2 合并，首格跨页拼接正确）；
- 第 10 节表 = 23 行（独立，未被误并入第 11 节）；
- 全文 16 张表，各节边界正确。

**4. 细节备注**：p6→p7 模型输出 10 个 0，而 `count_visual_last_row_cells` = 6
（末行视觉格数）。合并管线 `merge_row_cells_by_cell_list` 用
`min(len(visual_last_row_cells), len(cells2), len(cell_list))` 取长度，
全 0 场景下长度不匹配无害（仅消费前 6 位）。若未来出现"部分 1"且长度不匹配
的 C1a 变体，需关注此边界。

**复现命令**：

```bash
# 1. 归一化（含 block 拆分）
python post_processing/label_normalization.py --model mineru \
  --input-dir <mineru输出根>/mineru --doc-id 洛口主变试验报告 \
  --output-dir <out>/label_normalization --pdf-map-json <doc_id->origin.pdf映射>

# 2. 推理（真实模型）
PYTHONPATH=<repo> POPO_INFERENCE_BACKEND=transformers POPO_MAX_NEW_TOKENS=8192 \
  python post_processing/run_inference.py --input-dir <out>/label_normalization/mineru \
  --model-path models/MinerU-Popo --output-dir <out>/inference \
  --raw-output-root <out>/inference_raw --limit 1

# 3. 建树
python post_processing/get_json_tree.py --input-dir <out>/inference \
  --output-dir <out>/tree --txt-dir <out>/txt
```

---

## 5. 上游前置项：表格 block 拆分（与训练并行推进）

p6→p7 案例中，模型误判只是表象之一；**即使模型判对，未拆分的 p6 block 也会产出错误合并结果**
（第 10 节表行被并入第 11 节表）。因此需在上游（`post_processing/label_normalization.py`
归一化阶段或 MinerU 后处理）增加表格 block 拆分：

- **拆分规则**：同一 table block 内，当相邻行的 grid 宽度发生不可调和的变化
  （如 14 列 grid 行与 10 列 grid 行交替，且变化处存在整行 colspan 标题行）时，
  在变化处拆分为两个 table block。
- **标题行信号**：整行单单元格且 colspan 等于全表宽度的行（如 `10.套管的介质损耗角正切值...`）
  通常是新逻辑表的起点，优先作为拆分点。
- **验收**：拆分后 p6 产生两个 block（第 10 节表 / 第 11 节表），
  p6→p7 表对变为 10 列 vs 10 列的干净 C1a 对；洛口报告端到端产出
  **两张**合并大表（p2–p5 链 + p6–p7 链），而非一张。
- **对训练数据的影响**：C1a 样本的 `col_count` 字段必须使用拆分后的值；
  拆分逻辑上线前，C1a 样本采集需人工确认 block 边界。

---

## 6. 评估方案

### 6.1 回归集

- **固定回归集**（每轮必跑）：洛口报告 5 个表对（§1 表格），其中 p6→p7 为本次目标案例；
- **分层评测集**：从新增数据中按类别各抽 ≥ 50 对（C1a/C1b/C1c/C2/C3a/C3b/C3c），
  人工确认标签后冻结为 eval set，不参与训练。

### 6.2 指标

| 指标 | 定义 | 验收标准 |
|------|------|----------|
| 合并决策 Accuracy | pair 级 merge 0/1 判对比例 | ≥ 95% |
| **C1a Recall** | C1a 类被正确判为 merge=1 的比例 | **≥ 90%（当前 0/1）** |
| C3 Precision（拒绝侧） | 判为 merge=0 中真负例比例（防过合并） | ≥ 95%，不低于基线 |
| cell_list Exact Match | merge=1 样本中 cell_list 完全一致比例 | ≥ 90% |
| cell_list 列级 Accuracy | 逐位 0/1 判对比例 | ≥ 95% |
| 端到端 | 洛口报告合并后表格数 = 2，且 HTML grid 校验通过 | 必须通过 |

### 6.3 端到端验证

重跑洛口主变试验报告全管线，检查：
1. p6→p7 被判为合并，`cell_list` 全 0；
2. 最终文档含两张跨页合并大表（p2–p5：148 行 9 列；p6–p7：约 70 行 10 列）；
3. 渲染截图与 PDF 原页逐节比对（重点：第 11 节分接位置 01-02 → 16-17 完整连续）。

> **状态（2026-08-29）：已通过**，详见 §4.7。p6→p7 全 0 合并 ✓；第 11 节表
> 36 行（8 分接位置完整连续）✓；第 3 节表 59 行 ✓。注：实际行数为拆分后口径
> （第 11 节 36 行 = 18+18），与上表"约 70 行"的拆分前估算不同，以 §4.7 为准。

---

## 7. 执行计划

| 阶段 | 内容 | 产出 |
|------|------|------|
| W1 | 上游 block 拆分（§5）+ 洛口报告回归验证 | 拆分逻辑 PR；p6→p7 变为干净 10v10 对 |
| W1–W2 | C1a/C3a 候选挖掘（§4.3-2）+ 强 LLM 预标注 + 人工复核 | C1a ≥ 200、C3a ≥ 150 已标注样本 |
| W2 | 其余类别（C1b/C1c/C2/C3b/C3c）采集；`add_link.py` 改造（§4.3）；prompt 修订（§4.4） | 全量新数据 + 代码 PR |
| W3 | 混训（新增占比 ≥ 30%）+ 分层评估（§6.2） | 评估报告；C1a Recall ≥ 90% |
| W4 | 端到端验证（§6.3）+ 灰度上线 | 洛口报告 2 张大表；线上指标无回退 |

**风险与依赖**：
- 格式一致性（§4.3-5）未确认前，新数据不得直接混入存量训练集；
- 上游拆分（§5）未完成前，C1a 样本中 `col_count` 不一致的样本需剔除；
- C3a 硬负例不足时，模型可能从"漏合并"摆向"过拒绝"，评估时必须同时盯 C1 Recall 与 C3 Precision。
