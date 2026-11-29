# R29 侦察 RECON — R28 残余粘连行的行内接缝找回

基线：R28 转正包（`tree.toc_listing_spaced_head` 默认 true，`dd91a736`）。
77552 expected=799 produced=733 matched=702 missing=97 lm=417 la=0.4060。
R28 §四把 on 后残余 27 条 glued missing 留给后续：门槛诊断形如
`match[0,27) tail not head: '9. 11 不锈钢焊条……'`——纯整数编号+引导点
尾巴。复勘发现这类行的病灶不在行首门槛：下一条目的带空格题头**粘在
行中**（'方法…… 21 4. 2. 4 金属锰 …… 51'、'…… 1153附录 A …… 1153
附录 B ……1154'），TOC_LINE_PATTERN 的首个完整匹配已吞掉尾部条目，
R25/R28 的切点（首个完整匹配尾部）够不着行内接缝，行中条目整批丢失。

## 一、目标与边界

- **主目标**：在链式切分循环里额外扫描行内链式题头起点作**候选接缝**，
  两侧自证合法才切：接缝前以引导点+页码结尾或以带空格点号/附录形题头
  开头，接缝后的 tail 是带空格形题头+自有引导点+页码。取最早合法切点；
  接缝不早于 R28 切点时输出逐字节 R28。
- 边界：未触发切点的行即使 on 也逐字节不变，off 逐字节 R28；不碰
  materialize 层与行首门槛。

## 二、勘察证据

- 触发面定位：monkeypatch `_split_glued_toc_line` 打日志（只打印
  `len(parts)>1` 的行），diff off/a 切分行集合；77552 新增切分行即
  编号形/附录形接缝行，74324 双栏交错粘连行（'8.2.1 单向比例电磁铁
  的 …… 9.5 比例方向控制阀 …… 498'，点号**不带空格**）被带空格形
  要求天然排除。
- **xProPneu 漂移定位**（本轮关键反例）：守卫初版 tail 门接受带空格
  第-form，74324 消融出现 produced 995→996、matched 不变的漂移。逐行
  diff 定位到 input.json:16880 的目录行
  `智能选型与仿真软件xProPneu ………………… 1037第 18章 液压数字孪生建模与HyPneu仿真软件……… 1038`：
  a 模式在 `第 18章` 处切开，切出的 `第 18章 液压数字孪生建模与…` 被
  tree builder 按第-form 章条目并入 body 标题锚定（页码取运行页眉
  合并出的 body-merge 页 1060），派生出一条 gold 没有的 level-1 条目
  （gold:6022 形如 `液压数字孪生建模与HyPneu仿真软件`，无第-form 题头
  在 level-1）。即目录条目经 body-merge 锚定时，漂移以「多一条 body
  锚定条目」形式出现，而非行内直接多一条。
- 77552 增益来源核对：gain 只需编号形接缝（e61 '4. 2. 4 金属锰'）与
  附录形接缝（e794 '附录 A 金属材料常用力学性能的符号'）；77552 的
  第-form tail 接缝不在增益集内。

## 三、规则（R29-A，开关 `tree.toc_listing_midline_head`）

- 候选扫描 `_MIDLINE_HEAD_START_PATTERN`：第X章类/附录X/点号题头起点，
  位置 0 跳过（那是本行自己的题头）。
- 接缝前（head side）：以引导点+页码结尾，**或**以带空格点号形/附录形
  题头开头（`_MIDLINE_SPACED_HEAD_START`，形如 `4. 2.`/`附录 A`）。
- 接缝后（tail 门）：`_SPACED_TOC_HEAD_PATTERN` 全形匹配（题头+引导点+
  页码），且题头首形**只接受带空格点号形与附录形**——带空格 第-form
  tail **不**切接缝。xProPneu 消融证据：切该形接缝 +1 produced、+0
  matched（虚构 body 锚定条目）；77552 增益全部来自编号/附录形接缝，
  tail 门弃 第-form 不损失任何 gain。双栏交错行靠不带空格点号形天然
  排除，不依赖 第-form 裁决。
- 边界守卫：接缝前一字符须为空白/数字/')'（页边界），题头不得续以
  '-数字'（拒绝 'GB/T 1222.1-2012' 类标准编号碎片）。

## 四、实现与消融裁决（8 例 × off/a 全新进程，`_r29/one_a.py`）

**实现**（转正前默认 false；`toc_entries.py` + `toc_rules/pack.py` +
`default.yaml`）：`_midline_glued_seam(rest)` 返回最早合法接缝；
`_split_glued_toc_line` 在链式循环中当 R28 切点不可达时尝试该接缝。
off 分支逐字节 R28。

**消融**（off=R28 转正包，a=再加 midline_head，每模式独立 fresh 进程；
missing 集合以文件落盘后 Python 集合运算，勿用 comm/diff 排序）：

| 例 | off | a | missing 集一致 |
|---|---|---|---|
| jixie77552-r22 | 702/97 lm=417 la=0.4060 pdrops=9 | 704/95 lm=417 la=0.4077 pdrops=9 | gained={61,794} lost=∅ |
| jixie74324-r22 | 958/2 lm=845 la=0.1180 pdrops=0 | 同左 | ✓ |
| gb50150-r22 | 266/10 lm=28 la=0.8947 pdrops=4 | 同左 | ✓ |
| jiaoduitong-r22 | 64/8 lm=9 la=0.8594 pdrops=0 | 同左 | ✓ |
| chubanxue_jichu-r19 | 817/0 全对 | 同左 | ✓ |
| chubanxue_jichu_jiaocheng-r19 | 528/0 全对 | 同左 | ✓ |
| shandong_nianjian2019-r19 | 856/0 全对 | 同左 | ✓ |
| weihai_shizhi_v1-r19 | 728/0 全对 | 同左 | ✓ |

77552 gained 恰为 {61: '4. 2. 4 金属锰'（编号形接缝）, 794: '附录 A
金属材料常用力学性能的符号'（附录形接缝）}，lost=∅，la 0.4060→0.4077
净升，lm 不变。74324 在收紧 tail 门后 a==off 逐字节一致，xProPneu
漂移消除。其余 6 例 missing 集 off==a 逐字节一致。

**单测**（`test_toc_line_split.py` §18）：off 基线显式固定 pack
（spaced=True/midline=False）；含真实 xProPneu 行（`_MID_DI`）on 不切
的守卫回归，及编号形/附录形接缝 on 切、双栏交错行 on 不切、标准编号
碎片不切。post_processing 全套 364 passed / 7 xfailed。

**裁决：转正**为默认 true。77552 missing −2（恰 {61,794}）、la +0.0017、
lost=∅、其余 7 例 missing 集逐字节一致；tail 门弃 第-form 有 74324
消融反例支持。逐文档回退 override
`{"tree": {"toc_listing_midline_head": false}}`。
