# P2 设计稿：TOC 骨架物化（`tree.toc_skeleton_materialize`）

状态：**设计待裁决**。目标是把「切片书的目录骨架」物化进正文树，使树结构对齐人工参照稿
（`weihai-toc-manual-reference.md`：卷4 / 编41 / 章267+节290），并借骨架锚点顺带修复编层级漂移。
输入依据是 `weihai-toc-tree-comparison.md`（048997bf）的对照结论。

## 1. 目标与非目标

**目标**

1. 目录中真实存在、但正文不在本 PDF 切片内的条目（卷二~四、编12~41、卷二~四的章）在树中生成
   骨架节点——目录是整书事实，这不是编造。
2. 卷一骨架锚定到其 linked 后代的正文页，编1~11 重新挂到卷一下，修复「编7~11 嵌在编6 子树」等
   层级漂移（58 章中 40 条父链≠文档序编）。
3. 严格遵守 R19 修订后的解耦契约：类型只用于**骨架内的父子归属**（谁挂谁下面），
   **级别一律 = 父节点级别 + 1**，不存在任何 类型→级别 映射表。

**非目标**

- 不补卷一缺的 7 章 / 3 节——gold blocks 无干净题头证据，属抽取链路（P3），树层补即编造。
- 不处理节骨架——weihai 的 TOC 页**不列节**（实测 856 条 material 中「第X节」条目为 0），
  P2 的 material 边界就是 卷/编/章。
- 不动 sibling_align / R01 class_rank（前者设计上只管兄弟，后者已实测证伪）。
- 不做 TOC 条目的反向题头注回（P3）。

## 2. 现状链路（代码锚点）

`build_tree_from_raw`（tree_build.py）：

```
文本树构建 → _clean_tree_noise(310) → add_special_elements → finalize_node_ids
→ [有 TOC 分支 553] align_toc_and_body
    → validate_title_levels / infer_levels_viterbi
    → apply_back_matter_toc → run_class_level_pipeline → rebalance_tree   ← 物化 hook 落点
→ [无 TOC 分支 601] align_toc_and_body（不做物化）
```

`align_toc_and_body`（toc_align.py:638）内部：

```
link → _backfill_body_heading_numbers → _clean_garbage → promote
→ _normalize_toc_pages → _filter_out_of_slice_entries(716) → assign → _align_toc_order
```

`_filter_out_of_slice_entries` 有**两条删除路径**（material 都要收）：

1. 页码双重越界删除（632）；
2. R20-b `alignment.out_of_slice_numbering` 编号越档删除（627-629）——weihai 编12 的
   `page=712` 在 slice 内但编号类 `c:编` 已链接成员 span=1..11，走的是这条。

两个关键集成事实：

- **rebalance_tree 会按文档序重新嵌套既有节点**（§2.9「Nodes are never moved」指 pipeline
  不动节点，rebalance 会重挂）。所以物化必须发生在 rebalance **之后**，否则骨架被重排。
- `_clean_tree_noise` 在 align 之前跑，物化节点天然不经过它；garbage 清理也在 filter 之前，
  stash 的 material 必是过了 garbage 清洗的 original 条目。

## 3. gold 实测事实（本设计的 material 依据）

- TOC material 856 条：卷 5 条（「第一卷」~「第四卷」`page=0, level=2`，另有「第一卷」p81
  重复一条）；编 52 条（编1-11 双份 + 编12-41 单份，`level=1`）；章 271 条（`level=2`）；**节 0 条**。
- `entry.level` 字段不可靠（卷=2、编=1、节缺），骨架层级不能取自它。
- P1 后树现状：卷 0、编 12（1 实体 + 11 具名）、编1-5 lvl2 / 编6 lvl1 / 编7 lvl3 / 编8-10 lvl4 /
  编11 lvl3、章 58。

## 4. 算法

### 4.1 触发条件（保证对非切片书惰性）

仅当**文档被判定为切片书**才激活：`metadata.slice_page_range` 存在且本次 align 实际发生过
out-of-slice / 编号越档删除（removed>0）。其余文档整条规则 no-op——gate 另外三个 case 即使在
override 下也应为 1.0。

### 4.2 material 取数（两条路径）

- **路径 A**：`_filter_out_of_slice_entries` 删除的条目不再丢弃，stash 到
  `toc_data["_skeleton_material"]`（私有键；物化 hook 消费后 pop，不外泄到输出）。覆盖编12-41、
  卷二~四章（两条删除路径都进 stash）。
- **路径 B**：留在最终 entries 里的 `page≤0` 且未链接（无 `linked_body_page`）的 original 条目。
  覆盖卷条目（gold 里 page=0 被保留）。
- **排除项**：`page>0` 在 slice 内但未链接的条目（卷一缺的 7 章）**不物化**——内容在切片内、
  只是题头没被识别，属 P3；物化会把节点插进别人章节的正文中间。

### 4.3 骨架装配

按 `_toc_sort_key` 文档序扫 material ∪ 保留的 linked 条目，维护**按编号类的栈**：

1. 类身份复用 sibling_align 的 `_class_signature` / `_sequence_value`（如 `c:编`,值 12）。
2. **去重**：同类同 sequence 值 → 同一节点（处理全书 TOC 与编内 TOC 双列的编1-11、p81 重复的卷一）。
3. **父归属**：类的 rank 按 TOC 文档序首次出现顺序（weihai：卷→编→章）。遇到类 X 时弹出
   栈中 rank≥X 的类，父=栈顶。linked 条目 → 锚到其已链接正文节点；未链接 material →
   新建 `cp_init(cp_type="text", title=…)` 骨架节点，`metadata["toc_skeleton"]=true`。
4. **级别**：新节点 `level = 父.level + 1`；类型不参与级别计算（解耦契约）。
5. **location**：骨架子树内有 linked 后代 → 取 TOC 序最先出现的 linked 正文页（卷一→编1 的页）；
   纯 out-of-slice 骨架 → 无 location，按 TOC 序追加到树尾。绝不用 TOC 页做 location
   （p1/p68 会毁掉文档序嵌套）。

### 4.4 重锚（re-home，修复层级漂移）

对每个**已链接**条目 E，其 TOC 父条目 P 已有节点 N_P，且 E 的节点 N_E 当前父 ≠ N_P 时，
把 N_E（含子树）移入 N_P.children：

- 守卫：E 的 `linked_score ≥ 0.7`；N_P 是 N_E 后代则跳过（防自环，R20-a 同类 bug 的教训）；
- 移动保持父内文档序（按 location 页排序；无 location 者按 TOC 序，参考 R20-a 的
  A.children 先于 B.children 的落位手法）；
- **level 平移**：整棵被移动子树按 `新父.level+1 − 旧 level` 的 delta 平移，保证 +1 阶梯不被
  移动破坏（编6 lvl1→卷一(lvl1)下 lvl2，其章子树整体 +1）。

对 weihai 的预期效果：卷一 lvl1（锚编1 页）、编1-11 全部 lvl2 归位、编7-11 出编6 子树；
卷二-四 lvl1 空壳在树尾，编12-41 空壳 + 其下 202 条章骨架；节维持现状（缺节是 P3 缺章下游症状）。

### 4.5 与 entries 输出的关系

P2 不改 TOC 输出条目集：stash 条目**不回灌** `toc_data["entries"]`（它们已被判越界，回灌会重新
污染定级）。物化只作用于树。骨架节点的 node_ids 回填进对应条目留作可选增强（决策点④）。

## 5. 挂点与注册

- 新函数 `materialize_toc_skeleton(tree, toc_data)` 放 `back_matter.py`（与 `_clean_tree_noise`
  同层）或独立 `toc_skeleton.py`；**在 tree_build.py TOC 分支 `rebalance_tree` 之后**调用。
- `_filter_out_of_slice_entries` 增加 stash（返回签名不变，写 `toc_data`）。
- 开关 `tree.toc_skeleton_materialize`，默认 false；注册照 R20 风格：
  `pack.py RULE_SCHEMA` 加 `"tree.toc_skeleton_materialize": {"type": "bool"}`，
  `toc_rules/default.yaml` tree 节加 `toc_skeleton_materialize: false` + 注释说明触发条件。
- 开关关闭 → 全链路零行为变化。

## 6. 测试与验收

1. 单元测试（脚本风格，默认关时 343 基线不变）：
   合成切片树：越界删除物化、page=0 卷物化+后代锚页、纯空壳树尾追加、双列去重、
   in-slice 未链接跳过、re-home 平移、防自环、开关关 no-op。
2. override 下 weihai 重放断言：卷节点 4、编节点 41（11 实体+30 骨架）、章骨架 202、
   编1-11 父=卷一、编7 lvl2。
3. gate override 重放：另外三 case 必须仍 1.0（非切片 no-op）；weihai 相对冻结快照出现
   预期结构偏差。
4. 形式化轮：与 R20 的 weihai 0.9085 偏差一并靠 gold 重采消化（R13/R19/R20 同模式）。

## 7. 待裁决的决策点

| # | 问题 | 建议 |
|---|------|------|
| ① | re-home 范围：只挂「父是骨架节点」的条目，还是凡 TOC 父链有节点且当前父错位就移动（后者同时修编7-11 这类「父是真实但错位节点」的漂移） | 后者（带 score/自环守卫），漂移主场景就是它 |
| ② | re-home 时是否整树 level 平移 | 平移；不平移直接违反 +1 阶梯契约 |
| ③ | 骨架父序 rank 用「TOC 首次出现序」还是「序列递增间嵌套统计」 | 先首次出现序+去重（weihai 够用），失败 case 出现再升级 |
| ④ | 骨架 node_ids 是否回填进条目 | P2 不回填（少改输出面），留给增强轮 |

## 8. 风险清单

- 错误 re-home 会整树搬家——靠 score≥0.7 + 自环守卫 + 三 case 1.0 回归兜底。
- page=0 条目在 `_toc_sort_key` 排序靠最前，卷 rank=1 恰正确属巧合；③ 的升级项针对此。
- 第二个 align 调用点（无 TOC 分支）不物化；back-matter 条目 `source != original` 不会进 material。
- 若未来某切片书的 TOC 双列且双列间编号冲突，去重键（类+值）合并后取首个 location，需在测试矩阵覆盖。
