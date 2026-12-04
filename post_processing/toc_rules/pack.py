"""Declarative TOC rule pack: load, merge, validate, and read rules as data.

Contract: docs/toc-self-learning-loop.md §2.1.

Design rules (AGENTS.md):

- **Deterministic**: the pack is a plain nested dict loaded from
  ``default.yaml`` next to this file.  No runtime registry, no reflection;
  consumers read it by stable dot-path rule ids at *call time* (never at
  import time) so a :func:`use_pack` override actually takes effect for the
  duration of one build.
- **Single default**: :data:`DEFAULT_PACK_PATH` is the only source of default
  values for the *runtime-tunable* surface; the legacy module constants that
  stay in place for import-surface compatibility are pinned equal to it by
  ``post_processing/test_toc_rules.py``.
- **Overrides are validated, never guessed**: :func:`validate_overrides`
  rejects unknown rule ids and out-of-range values before a build runs, so a
  bad edit fails loudly at the gate instead of silently skewing levels.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import yaml

DEFAULT_PACK_PATH: Path = Path(__file__).resolve().parent / "default.yaml"

# ── Schema: the whitelist an override may touch ─────────────────────
# rule_id (dot-path) → constraint spec.  ``validate_overrides`` walks this;
# ids absent from it are rejected (an override may not invent rules).
RULE_SCHEMA: dict[str, dict[str, Any]] = {
    "signals.confidence.toc": {"type": "number", "min": 0.0, "max": 1.0},
    "signals.confidence.numbering": {"type": "number", "min": 0.0, "max": 1.0},
    "signals.confidence.pattern": {"type": "number", "min": 0.0, "max": 1.0},
    "signals.confidence.consistency": {"type": "number", "min": 0.0, "max": 1.0},
    "signals.confidence.vlm": {"type": "number", "min": 0.0, "max": 1.0},
    "signals.confidence.demote": {"type": "number", "min": 0.0, "max": 1.0},
    "signals.pattern.appendix_re": {"type": "regex"},
    "signals.pattern.back_matter_titles": {"type": "string_list", "min_items": 1},
    "signals.pattern.standard_number_re": {"type": "regex"},
    "alignment.linked_score_min": {"type": "number", "min": 0.0, "max": 1.0},
    "alignment.lcs_threshold": {"type": "number", "min": 0.0, "max": 1.0},
    "alignment.numbering_assist_floor": {"type": "number", "min": 0.0, "max": 1.0},
    "alignment.numbering_assist_score": {"type": "number", "min": 0.0, "max": 1.0},
    "alignment.max_toc_depth": {"type": "int", "min": 1, "max": 12},
    "alignment.back_matter_page_tolerance": {"type": "int", "min": 0, "max": 1000},
    # R20-b slice 越界编号盲区(docs/toc-standard.md §4;类型-级别解绑轮):
    # 页码判不了(page<=0)的未链接 original 条目,若其编号类在本 slice 内有
    # linked 成员且本条目编号值超出该类 linked 成员 min..max,按越界删除。
    # 默认 false:保留现状(钳位保留),转正须经 /toc/evaluate gold 门禁。
    "alignment.out_of_slice_numbering": {"type": "bool"},
    "levels.top_level_unnumbered_re": {"type": "regex"},
    "levels.top_level_unnumbered_flags": {"type": "string_list"},
    "levels.fallback_depth_table": {"type": "fallback_table"},
    "levels.fallback_default_level": {"type": "int", "min": 1, "max": 12},
    "levels.sequence_excluded_patterns": {"type": "regex_list"},
    # ── 同类型同级对齐（docs/toc-self-learning-loop.md §2.8）──
    # true(默认):同一编号类型类的兄弟标题收敛到多数层级;
    # false:回滚该确定性 pass。回滚开关,不改代码即可通过 retoc 生效。
    "levels.sibling_align": {"type": "bool"},
    # R19 类型-级别解绑与层级连续性(docs/toc-standard.md §4 修订,V5/V6)。
    "levels.contiguous": {"type": "bool"},
    # ── 类型优先层级管线（docs/toc-self-learning-loop.md §2.9）──
    # 增量开关,默认全部 false = 现状(§2.8 行为);转正须经 /toc/evaluate
    # gold 门禁。次序不变量:任何一级只改 level,绝不动节点位置。
    # S01 锚点优先:类成员命中 TOC 层级映射时,锚点多数(平票文档序)优先于正文多数。
    "levels.sibling_anchor": {"type": "bool"},
    # R01 类间 rank:不同类型按(估计层级,首次出现文档序)严格排序;rank 不同则层级必不同。
    "levels.class_rank": {"type": "bool"},
    # O01 序列校验:文档序扫描中编号序回退的成员收敛到类内估计层级;位置绝不动。
    "levels.seq_level": {"type": "bool"},
    # O02 缺号检测:第X类 min..max 内缺号仅记录决策(本迭代不创建节点)。
    "levels.gap_fill": {"type": "bool"},
    # 类排除模式:命中标题退出一切类表(S01/R01/O01/O02),伪标题(表内年份题、
    # 碎数字题)不得把真实类拖向自己的层级。默认空列表=零行为变化。
    "levels.class_excluded_patterns": {"type": "regex_list"},
    "linking.excluded_title_patterns": {"type": "regex_list"},
    "linking.garbage_keywords": {"type": "string_list"},
    "linking.structural_headings": {"type": "string_list"},
    # ── M2: global (Viterbi) level inference and S6/S7 signal switches ──
    # The default pack must reproduce M1 pointwise fusion exactly; Viterbi
    # and the new signals are off in the default and only take effect via
    # overrides gated by the gold-set evaluator (docs/toc-self-learning-loop.md §2.5).
    "levels.inference.mode": {"type": "enum", "values": ["pointwise", "viterbi"]},
    "levels.viterbi.max_depth": {"type": "int", "min": 1, "max": 8},
    "levels.viterbi.transition.deeper_one": {"type": "number", "min": -5.0, "max": 5.0},
    "levels.viterbi.transition.deep_jump": {"type": "number", "min": -5.0, "max": 5.0},
    "levels.viterbi.disagree_penalty": {"type": "number", "min": 0.0, "max": 5.0},
    "levels.viterbi.deep_draft_majority": {"type": "number", "min": 0.0, "max": 2.0},
    "signals.bookmarks.enabled": {"type": "bool"},
    "signals.confidence.bookmarks": {"type": "number", "min": 0.0, "max": 1.0},
    "signals.geometry.enabled": {"type": "bool"},
    "signals.confidence.geometry": {"type": "number", "min": 0.0, "max": 1.0},
    # ── R13: 树形状 ──
    # false(默认): supplement 占位节点不进树,只进 result.supplements 列表;
    # true: 恢复旧双写。回滚开关,不改代码即可通过 retoc 生效。
    "tree.supplement_nodes_in_tree": {"type": "bool"},
    # R20-a 编号题头片段合并:编内目录页的裸「第X编」题头与正文
    # 「第X编 名称」节点是同一编的两个 text 节点,把裸片段折进带名节点。
    # 默认 false:保留现状,转正须经 /toc/evaluate gold 门禁。
    "tree.numbered_fragment_merge": {"type": "bool"},
    "tree.toc_skeleton_materialize": {"type": "bool"},
    "tree.toc_line_text_split": {"type": "bool"},
    "tree.toc_inline_title_split": {"type": "bool"},
    "tree.toc_body_page_offset": {"type": "bool"},
    "tree.toc_line_site_expand": {"type": "bool"},
    "tree.toc_listing_salvage": {"type": "bool"},
    # R26-A 物化节点页序修正:含物化节点的 children 列表按页稳定排序。
    "tree.toc_materialize_page_order": {"type": "bool"},
    # R26-B 物化题头落页修正:题头 part 的 location 改为携带正文框页。
    "tree.toc_materialize_site_page": {"type": "bool"},
    # R27-A 题头行「第」字容错:题头行去第 wsn 精确命中未带「第」的条目键。
    "tree.toc_materialize_di_alias": {"type": "bool"},
    # R28-A 粘连行带空格行首容错:粘连切分接受带空格第/附录行首并归一。
    "tree.toc_listing_spaced_head": {"type": "bool"},
    # R29-A 粘连行行内接缝容错:切点扩为链式题头在行内的最早合法起点。
    "tree.toc_listing_midline_head": {"type": "bool"},
    # R30-A special-block materialize 站点:表格族块内的题头行按块文档序
    # 重新进站，位置基上下文 + 序列序 tie 门。
    "tree.toc_materialize_special_sites": {"type": "bool"},
    # R31-A 跨 children 列表页序修正：R26-A 排序触发扩到子树含物化节点的
    # 列表，首个页序反转的带旗一侧按 (页, 旧展平序) 移入对侧 children 列表。
    "tree.toc_materialize_page_lift": {"type": "bool"},
    # R32-B 同页 tie 修正：点分节号与 ekey 双重一致的题头按 (页, ekey,
    # 旧展平序) 移入对侧 children 列表。
    "tree.toc_materialize_page_tie": {"type": "bool"},
    # R33-A special-site tie 门 ekey 解封：同位置后继 N 仅因序列序 tie
    # 拒绝插入时，两侧都有 TOC 条目且 ekey(cand)<ekey(N) 则放行，
    # 序由 R32-B 树 tie 在构建尾重落。
    "tree.toc_materialize_special_tie": {"type": "bool"},
    # R34-A special-site 多题头粘连 run：R30 行扫描无题头时，允许边界
    # 处题头的 rest 直接以另一 wanted 题头开头（R24/R25 多题头守卫为
    # TOC 目录行而设、在正文表格内误伤）；整条 run 逐个过 R23/R30 门，
    # 后续成员落进前一同位兄弟之后。
    "tree.toc_materialize_special_multihit": {"type": "bool"},
    # R35-A 页平局 run 串序回补：同页极大 run 乱序且去掉最大 tiekey 成员
    # x 后有序时，把 x 滑回串序槽位；x 限第N章族或 ≥三节带点号（守卫书
    # 散文/统计行不触发），子树内成员先提升，跨页成员钉住 x。
    "tree.toc_materialize_tie_string": {"type": "bool"},
    # R36-A special 块整键行中扫描：正文/前言表头行把题头粘在 prose/
    # 数据之后（'…载流子迁移率19. 7. 4锗粒…' p988），R25-A 边界裁按设计
    # 拒；整条完整键（深层点分编号+全题）在 special 行中部即题头逐字印
    # 出，p==0 仍归 R24/R25，rest 粘连第二键仍拒，后续门与 R30 相同。
    "tree.toc_materialize_special_midcell": {"type": "bool"},
    # R37-A 错挂解除：original 条目 node_ids 锚到的节点标题均不含键原文
    # （错挂非覆盖），清锚回 wanted 走既有 R23-R36 门控；id 解析不到或
    # 锚题含键原文时不动。
    "tree.toc_materialize_misanchor_unanchor": {"type": "bool"},
    # R38-A 页平局串序带旗成员滑回补：run 乱序而最大成员移除不去序、
    # 恰一个 toc_line_split 成员移除后有序时，把该成员滑回 tiekey 槽位；
    # 旗门与 R35-A 的 x 相同，只动 materialize 节点（in-tree 序不变），
    # ekey 不参与判定（supplement 回补使 ekey 与编号倒挂的 e22 类）。
    "tree.toc_materialize_tie_mat_slide": {"type": "bool"},
    # R39-A 章尾页行搭页：materialize 行页 p 而后一页 p+1 有 in-tree 第N章
    # 题头时，该行是压到题头页开章的章尾行，报页改 p+1，由既有 R31-A 页
    # 提升与 R35-A 串序 tie 落进 p+1 run（e282 p448→449：第9章章尾表行，
    # 正文帧最大 448，gold 序在第9章后、9.1 前）。只动 toc_line_split 行，
    # in-tree 节点不碰；题头页集先快照，搭页不成链。
    "tree.toc_materialize_frame_site_page": {"type": "bool"},
    # R40-A 粘连行被吞接缝尾巴放行：R28 单一匹配已把接缝条目吞进自己标题
    # （父条目丢页码的行首带空格链式题头行）时，输出整行 join（与 pass-2
    # absorb 今日结果逐字节一致，父条目载体不动）+ 尾巴行独立进站，尾巴
    # 由既有 R24-A salvage / R36 special-site 机械落到内容页。
    "tree.toc_listing_midline_tail_entry": {"type": "bool"},
    # R40-B 覆盖片段严格化：numbered 条目仅经 other-in-wsn 单向包含被 x 链
    # 纯文本题头判覆盖时改按 LCS 底线（'续' ⊄ '11.4.5铝及铝合金连续挤压管'
    # 的片段覆盖）；wsn-in-other 方向（weihai 第三章节点后缀）不经底线不变。
    "tree.toc_materialize_coverage_numbered_strict": {"type": "bool"},
    # R41-A 碎块并题：TOC 键的正文行在 raw 块流里碎成同页多条短块（数头
    # '10.'+'8. 3 …'p603；章门 第/章/裸编号/题头 四块 p526 等）时，按编号值
    # 序在框架页 raw 非 table 块上找唯一簇并合成站点，走 R30 门族落位。
    "tree.toc_materialize_fragment_join": {"type": "bool"},
    # R41-C raw 行回访：框架页 raw 非 table 块行首即完整键但从未进站
    # （错页块不入树 p77/p1171，或 rest 以脚注号 '1)' 开头被 _inline_hit
    # 拒收 p1168）时按该行回访建站点；rest 须为空或脚注形且其后非编号。
    "tree.toc_materialize_rawline_revisit": {"type": "bool"},
    # R42-B 物化落位条目身份门：tie 释放裁决从 ekey 文本反查切换为
    # manifest 条目身份（wowner entry_id + node_ref/anchored 反查）；
    # 无全局 cand<last 序门——清单行号跨清单区不可比（77552 双区取证，
    # _r42/DESIGN.md），e490/e759/e796 类 tie 残余 LCS 结构性不可恢复，
    # R42-D 已关闭。
    "tree.toc_materialize_entry_order_gate": {"type": "bool"},
}

_DEFAULT: dict[str, Any] | None = None
_STACK: list[dict[str, Any]] = []


# ── Loading / merging ───────────────────────────────────────────────


def default_pack() -> dict[str, Any]:
    """Return the repo-default pack (loaded once, deep-frozen semantics)."""
    global _DEFAULT
    if _DEFAULT is None:
        if not DEFAULT_PACK_PATH.exists():
            raise FileNotFoundError(f"TOC rule pack missing: {DEFAULT_PACK_PATH}")
        with open(DEFAULT_PACK_PATH, "r", encoding="utf-8") as f:
            _DEFAULT = yaml.safe_load(f)
        if not isinstance(_DEFAULT, dict) or "schema_version" not in _DEFAULT:
            raise ValueError(f"invalid TOC rule pack file: {DEFAULT_PACK_PATH}")
    return _DEFAULT


def deep_merge(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge *overrides* into a deep copy of *base*.

    Dicts merge key-by-key; every other value (including lists) replaces.
    """
    merged = copy.deepcopy(base)
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def pack_fingerprint(pack: dict[str, Any]) -> str:
    """Short content hash of a pack — recorded on every rerun for attribution."""
    blob = json.dumps(pack, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def pack_info(pack: dict[str, Any]) -> dict[str, Any]:
    """The provenance block attached to build outputs and retoc responses."""
    return {
        "pack": pack.get("pack", "default"),
        "schema_version": pack.get("schema_version"),
        "fingerprint": pack_fingerprint(pack),
    }


# ── Runtime activation (scoped) ─────────────────────────────────────


@contextmanager
def use_pack(overrides: dict[str, Any] | None) -> Iterator[dict[str, Any]]:
    """Activate *overrides* (merged over the default) for the ``with`` block.

    ``build_tree_from_raw`` / the retoc service are the intended entry
    points; the build itself runs synchronously inside the block, so every
    signal and threshold read during one tree build sees exactly one pack.
    Raises :class:`ValueError` on an invalid override before anything runs.
    """
    errors = validate_overrides(overrides or {})
    if errors:
        raise ValueError("invalid TOC rule overrides: " + "; ".join(errors))
    merged = deep_merge(default_pack(), overrides) if overrides else default_pack()
    _STACK.append(merged)
    try:
        yield merged
    finally:
        _STACK.pop()


def active_pack() -> dict[str, Any]:
    """The pack in effect right now (default when no :func:`use_pack`)."""
    return _STACK[-1] if _STACK else default_pack()


# ── Read accessors (call-time, so overrides take effect) ────────────


def get_rule(dotpath: str) -> Any:
    """Read one rule value by dot-path id; raises KeyError on a bad id."""
    node: Any = active_pack()
    for part in dotpath.split("."):
        if not isinstance(node, dict) or part not in node:
            raise KeyError(f"unknown TOC rule id: {dotpath}")
        node = node[part]
    return node


def get_list(dotpath: str) -> list[Any]:
    """Read a list-valued rule as a shallow copy (callers must not mutate)."""
    return list(get_rule(dotpath))


def get_set(dotpath: str) -> frozenset[str]:
    """Read a membership-list rule as a frozenset."""
    return frozenset(str(x) for x in get_rule(dotpath))


def get_regex(dotpath: str, *, flags: int = 0) -> re.Pattern[str]:
    """Compile a regex rule (re.compile's internal cache keeps this cheap).

    *flags* must come from the call site (matching the code the rule
    externalized), not from the pack, so an override cannot smuggle flags.
    """
    return re.compile(str(get_rule(dotpath)), flags)


def get_flags(dotpath: str) -> int:
    """Map a ``[IGNORECASE, ...]`` list to re flags (used by levels.* rules)."""
    value = 0
    for name in get_rule(dotpath):
        flag = getattr(re, str(name), None)
        if not isinstance(flag, int):
            raise ValueError(f"unknown re flag: {name}")
        value |= flag
    return value


# ── Override validation ─────────────────────────────────────────────


def validate_overrides(overrides: dict[str, Any]) -> list[str]:
    """Return human-readable errors for a (possibly empty) override dict.

    An override is a nested dict keyed by the same paths as the pack; every
    leaf rule id must exist in :data:`RULE_SCHEMA` and match its constraint.
    Empty list / list type errors are collected (not raised) so the caller —
    the gate endpoint or the agent tool — can report every problem at once.
    """
    errors: list[str] = []
    flat = _flatten(overrides)
    for rule_id, value in sorted(flat.items()):
        spec = RULE_SCHEMA.get(rule_id)
        if spec is None:
            known = ", ".join(sorted(RULE_SCHEMA))
            errors.append(f"unknown rule id {rule_id!r} (known: {known})")
            continue
        errors.extend(_validate_value(rule_id, value, spec))
    return errors


def flatten_overrides(overrides: dict[str, Any] | None) -> dict[str, Any]:
    """Public normalizer: rule-id -> value for a nested or flat-dotted dict.

    The retoc ledger stores every override set in this flattened form so a
    later distillation pass can group records by rule id without re-walking
    trees.
    """
    return _flatten(overrides or {})


def nest_overrides(flat: dict[str, Any]) -> dict[str, Any]:
    """Inverse of :func:`flatten_overrides` for dotted rule ids.

    :func:`use_pack` merges nested dicts; a dotted key must be expanded
    before merging or it would sit beside the group instead of inside it.
    """
    nested: dict[str, Any] = {}
    for rule_id, value in flat.items():
        node = nested
        parts = rule_id.split(".")
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                child = {}
                node[part] = child
            node = child
        node[parts[-1]] = value
    return nested


def _flatten(node: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for key, value in node.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.update(_flatten(value, path + "."))
        else:
            flat[path] = value
    return flat


def _validate_value(rule_id: str, value: Any, spec: dict[str, Any]) -> list[str]:
    kind = spec["type"]
    if kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return [f"{rule_id}: expected number, got {type(value).__name__}"]
        if not (spec["min"] <= float(value) <= spec["max"]):
            return [f"{rule_id}: {value!r} outside [{spec['min']}, {spec['max']}]"]
        return []
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            return [f"{rule_id}: expected int, got {type(value).__name__}"]
        if not (spec["min"] <= value <= spec["max"]):
            return [f"{rule_id}: {value!r} outside [{spec['min']}, {spec['max']}]"]
        return []
    if kind in ("regex",):
        try:
            re.compile(str(value))
        except re.error as exc:
            return [f"{rule_id}: does not compile ({exc})"]
        return []
    if kind in ("string_list", "regex_list"):
        if not isinstance(value, list):
            return [f"{rule_id}: expected list, got {type(value).__name__}"]
        if spec.get("min_items") and len(value) < spec["min_items"]:
            return [f"{rule_id}: needs at least {spec['min_items']} items"]
        if kind == "regex_list":
            return [
                f"{rule_id}[{i}]: does not compile ({exc})"
                for i, item in enumerate(value)
                for exc in _compile_errors(item)
            ]
        return [] if all(isinstance(x, str) for x in value) else [f"{rule_id}: all items must be strings"]
    if kind == "bool":
        return [] if isinstance(value, bool) else [f"{rule_id}: expected bool, got {type(value).__name__}"]
    if kind == "enum":
        allowed = spec["values"]
        if not isinstance(value, str) or value not in allowed:
            return [f"{rule_id}: {value!r} not one of {allowed}"]
        return []
    if kind == "fallback_table":
        if not isinstance(value, list) or not value:
            return [f"{rule_id}: expected non-empty list"]
        errors: list[str] = []
        for i, item in enumerate(value):
            if not isinstance(item, dict) or item.get("mode") not in ("search", "match") \
                    or "pattern" not in item or not isinstance(item.get("level"), int) or item["level"] < 1:
                errors.append(f"{rule_id}[{i}]: expected {{mode: search|match, pattern, level>=1}}")
                continue
            errors.extend(f"{rule_id}[{i}]: pattern invalid ({exc})" for exc in _compile_errors(item["pattern"]))
        return errors
    return [f"{rule_id}: unknown schema type {kind!r}"]


def _compile_errors(pattern: Any) -> list[str]:
    try:
        re.compile(str(pattern))
        return []
    except re.error as exc:
        return [str(exc)]
