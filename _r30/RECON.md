# R30 recon：77552 残余 missing 找回（special-block materialize 站点）

## 任务

R29 转正包（HEAD=`09a0c01b`，`tree.toc_listing_midline_head: true`）下
77552（case `jixie77552-r22`）matched=704 / missing=95 / la=0.4077。
R30 找回其中可修的部分。基线文件：`/tmp/r29_missing_jixie77552-r22_a.txt`。

## 取证：95 条的分类

1. **12 条顺序类**（recon1/recon2，`/tmp/r30_recon1_77552.log`、
   `/tmp/r30_recon2_77552.log`）：题头已在序列中出现，但与邻条顺序倒置，
   LCS 只能舍其一。属对齐层顺序问题，非 materialize 缺口，**R30 不动**。
2. **83 条无 node_id 类**：条目从未被 aligner 锚定，正文题头行也不在
   R23 站点流里。其中 **14 条 dirty-gold**——正文根本不含题头原文，
   **永远 missing，勿追**；其余 69 条本 R 可修。

## 机理（83 条为什么进不了 R23 站点流）

题头原文印在**表格/图块内部**（表格内容行），build 后这些行在树里属于
table-typed 节点的内容，R23 的 `_iter_text_sites` 按**树序**遍历时其
last_chain 上下文取的是树序最近题头。77552 p76 实证
（`/tmp/r30_recon4_tree.log`）：表格块（block_index 1002，bbox
(76, y=0.121)）在树序里排在 R29 站点流插出的 `4. 2. 27 硅钙钡铝合金`
之后被访问，于是 4.2.26 的 last_chain 已是 4.2.27 → `_continues`
拒绝 → 83 条整类丢失。

## 原型迭代（`_r30/proto_a.py`，日志 `/tmp/r30_proto_a{4,5,6b,7}.log`）

- **a4**（纯链门 + 位置基 last_chain）：matched=713 missing=86，
  gained=[76,79,83,201,295,460,531,597,628,695] **lost=[84]**——p76 形
  反序 tie 把 e84（4.2.27）从序列里挤掉（part 落点排在 N 之后，LCS
  舍一）。必须加 tie 门。
- **a5**（位置盲严格 tie 门：同位置有 N==cand+1 即拒）：matched=711
  gained 仅 7 **误杀 e531/e597**——p917/p974 的 N 恰与 part 同位置且落点
  在 part 之前是**正常**的（见下），不能一律拒。
- **a6b**（「N 是直接孩子」判别式）：matched=711 gained 7——p974 形
  （N 是直接孩子但 min==pos_b）被推翻。children 序 dump 证据
  （`/tmp/r30_proto_a6b.log`）：
  - p76：children `[4.2.27(=(76,0.121)), ''(=(76,0.121)), 表4-39(=(76,0.103)<pos)]`
    → place_into 落点在表4-39 之下，**排在 N 之后** → 必须拒；
  - p917/p974：N 的 subtree min == pos_b，**不严格小于** → 不下钻，
    part 插到 N 之前 → 序列序=题号序 → 必须放行。
- **e201 反例**（p237 `7. 4. 24低碳钢冷轧钢带`）：同位置 tie 是
  table-caption 的 `('x',)` 不可解析链，tie 门若依赖链可解析性会误杀；
  `_successor` 对 `('x',)` 天然返回 False，放行。
- **a7（定形）**：tie 门 = 同族 N==cand+1 **且** 按 place_into 落点模拟
  N 会排在 part **之前**（路径回放：走到 N 所在 children 列表，取子树
  min 严格小于 pos_b 的最末孩子 k；k>n_idx→拒，k<n_idx/None→放行，
  k==n_idx 下钻）。结果 **matched=713 missing=86
  gained=[76,79,201,295,460,531,597,628,695] lost=[]**；p76 的
  4226硅钡铝合金 `[skip-tie]` 正确拒绝（tie 即 R29 part `('i',4,2,27)`）。
  leave-one-out（loo-0..12，逐条抽掉 13 个 special 站点行）：lost 恒
  `[]`，每站点只贡献自己的 gained，序稳定。

## 生产移植

- `toc_line_split.py`：R23 站点循环后、R26-A 排序前加
  `_materialize_special_sites` 独立 pass；块文本先 `_TAG.sub(" ")` 剥
  markup 再过 inline/`_site_cut`（'<' 排除失效、markup 边界成真分隔）；
  coverage 对 R23 更新后的树重扫（含 R23 parts）；counts=book_counts+
  special 行预扫；按块文档序处理；last_chain 用**位置基**（树内题头按
  (page,y) 位置序 + 已插 parts 位置序）——若并进 R23 树序流会复刻 p76
  误拒；gate 序：listing 页豁免 → counts==1 或题头页框 → `_continues`
  → tie 序门；part 落点用 `_special_place`（place_into 同款下钻）。
- `tree_build.py:689`：把 build 的原地块列表（`raw_data["blocks"]`）传
  给 `materialize_toc_lines_in_tree(special_blocks=…)`——本地 `elements`
  已被类型过滤/merge_cross_page_tables 重绑定，原型扫的正是 build 后的
  raw 列表，二者等价（689 之后无人再改块 dict）。
- 生产与原型的已知微差：counts 用 R23 站点预扫+special 预扫（原型逐行
  即时计数）、消融走 merged elements。以消融为准。

## 消融矩阵（8 例 ×{off,a}，每 mode fresh 进程，`_r30/one_a.py`）

off = HEAD 默认包（`/tmp/r30_missing_*_off.txt` 与
`/tmp/r29_missing_*_a.txt` 逐字节一致，已验证）。

| case | off matched/missing | a matched/missing | off==a missing 集 |
|---|---|---|---|
| chubanxue_jichu-r19 | 817/0 | 817/0 | ✓ 逐字节 |
| chubanxue_jichu_jiaocheng-r19 | 528/0 | 528/0 | ✓ 逐字节 |
| gb50150-r22 | 266/10 | 266/10 | ✓ 逐字节 |
| jiaoduitong-r22 | 64/8 | 64/8 | ✓ 逐字节 |
| jixie74324-r22 | 958/2 | 958/2 | ✓ 逐字节 |
| shandong_nianjian2019-r19 | 856/0 | 856/0 | ✓ 逐字节 |
| weihai_shizhi_v1-r19 | 728/0 | 728/0 | ✓ 逐字节 |
| **jixie77552-r22** | **704/95** (la 0.4077) | **713/86** (la 0.4123) | gained=[76,79,201,295,460,531,597,628,695] **lost=[]** |

77552 gained 与原型 a7 **完全一致**，lost=∅；lm 417→419（找回的 2 条
level 与 gold 有差，la 净升 +0.0046）；pdrops 9→9（R26-A 页序不受扰动）。
转正后（默认包含 special_sites true）fresh 进程重跑 77552：matched=713
missing=86 la=0.4123，missing 集与消融 a 逐字节一致。

## 裁决

77552 missing 95→86（找回 9，恰为 69 可修条中 special 站点覆盖的 9 条
锚点位），lost=∅；其余 7 例逐字节不变；off 与 HEAD 逐字节一致。
转正 `tree.toc_materialize_special_sites: true`。

## 遗留

- 剩余 missing=86：12 顺序类（R31 候选：对齐层）+ 14 dirty-gold +
  其余 special 站点未覆盖的 none 类（题头行不在表格族块内，如图片行、
  跨页块）。
- a4 教训保留：链门必备且落点序必须显式检查（tie 序门不可省）。
