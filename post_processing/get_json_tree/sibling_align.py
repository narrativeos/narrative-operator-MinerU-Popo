"""Type-first class level pipeline — deterministic level corrections.

Pointwise fusion and even the Viterbi path infer each title's level mostly
per-point: two titles that belong to the *same* numbering class (both
``第一章``/``第二章``-style 第X章 headings, both ``1.1``-style ``d:2``
headings, …) can still end up on different levels when the local signals
disagree, and two titles of *different* classes can collapse onto one level
they cannot both occupy.  This module decides levels by TYPE FIRST: the
class table is the single source of truth — same class ⇒ siblings that must
share one level (S01), different classes ⇒ a strict rank that decides the
relative level (R01) — then the class-internal sequence is validated against
document order (O01) and scanned for missing members (O02).  A class whose
own sequence is non-monotonic in document order contradicts the ordering
authority and yields no S01 conclusion at all (§2.9 R18).

Stages (each additionally gated by its own rule; every NEW gate defaults
false, and with the new gates off this module behaves exactly like the
§2.8 sibling-alignment pass):

- S01 :func:`align_sibling_levels` — same class → one level
  (decision source ``converge``).
- R01 :func:`assign_class_rank_levels` — different classes → strictly
  ranked levels: rank differs ⇒ level differs (source ``rank``).
- O01 :func:`validate_class_sequence` — a numbering-order inversion inside
  the document-order scan corrects the LEVEL only, never the position
  (source ``seq``).
- O02 :func:`gap_fill_class_sequences` — 第X sequence gaps are detected and
  recorded (source ``gap``); creating the missing body node is deferred to
  a later iteration.

Order invariant: no stage ever reorders or moves nodes — only ``level``
is rewritten, and ``rebalance_tree`` re-nests in document order while
asserting the per-parent sibling order (§2.9 F01, fail-loud).

Contract: docs/toc-self-learning-loop.md §2.9
(design: .design-flow/toc-construction-flow, approved 2026-11-25).

Design notes:

- The class table (:func:`build_class_table`) reuses
  ``_GENERIC_NUMBERING_RE`` + ``_structure_signature`` from
  ``page_type_detect`` — the same canonical signatures the level model
  already uses, 编/卷 included (R19: the shared regex covers 篇章节部编卷;
  the earlier stance that it deliberately stopped at 篇章节部 was revised),
  plus the canonical top-level front/back sections
  (``_is_top_level_section`` → signature ``top``).
- Class scope (R15, refined R16, docs §2.9 "类作用域差距"): the global
  "same class ⇒ same level" axiom is falsified by repeated subtrees — a
  志书 restarts 节 numbering per 编/章, chronology-table year titles land
  in the ``n:1`` class, and the R13 textbooks legitimately place the same
  class at different depths under identical signature chains — so
  S01/O01/O02 operate on the *instance-scoped* table: class identity is
  ``(signature, ancestor-node-instance path)``.  Parallel subtree
  instances are separate classes and convergence only ever happens
  inside one instance (literal siblings under one parent, same-position
  descendants down one identical path); the root chain is the empty
  tuple, so root-level alignment stays the global §2.8 behaviour.  R01
  stays on the global table (it ranks class *families*, default off).
- ``levels.class_excluded_patterns`` (regex list, default empty ⇒ zero
  behaviour change): a matching title loses its class membership in every
  table (S01/R01/O01/O02), so pseudo-titles like bare year-in-table or
  stray fragment headings cannot drag a real class toward their level.
  Exclusion removes membership only — an excluded node's signature still
  counts in its descendants' scope chains, so the context stays identified.
- An unclassifiable token's ``?:…`` fallback signature stays its own
  single-member class and never fires; R01/O01/O02 skip ``?:`` classes.
- Ties in every majority vote are broken by document order: among the tied
  levels, the level of the earliest member wins.
- R01 known behaviour (by design, default off): two classes with the same
  estimated level cannot share it — the one later in document order is
  pushed one level deeper, because their RANK differs.
- O02 known limitation (deferred): gaps are only detected and recorded;
  recovering the missing heading text from body residual blocks into a new
  node is not attempted in this iteration.
"""

from __future__ import annotations

import re

from page_type_detect import (
    _GENERIC_NUMBERING_RE,
    _is_top_level_section,
    _roman_to_int,
    _structure_signature,
)
from toc_rules import get_list, get_rule

from .node_ids import _normalize_title

# Legacy compatibility path only: the shared _GENERIC_NUMBERING_RE +
# _structure_signature now classify 第X编 / 第X卷 themselves (c:编 / c:卷),
# so this branch is unreachable for regular titles and stays as a fallback
# for the shared regex missing a malformed token (R19 revised stance).
_BIAN_JUAN_RE = re.compile(r"^第[一二三四五六七八九十百千\d]+([编卷])")

# 第X sequence numbers above this span are treated as pathological noise and
# the gap scan skips the class (guards against bogus min..max ranges).
_GAP_MAX_SPAN = 50

_CN_NUM_CHARS = "一二三四五六七八九十百千零两"
_CN_DIGITS = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3,
    "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_CN_UNITS = {"千": 1000, "百": 100, "十": 10}


def _cn_to_int(token: str) -> int | None:
    """Parse a 第X sequence number (arabic or Chinese numerals) to int."""
    if not token:
        return None
    if token.isdigit():
        value = int(token)
        return value if value > 0 else None
    total = num = 0
    for ch in token:
        if ch in _CN_DIGITS:
            num = _CN_DIGITS[ch]
        elif ch in _CN_UNITS:
            total += (num if num else 1) * _CN_UNITS[ch]
            num = 0
        else:
            return None
    value = total + num
    return value if value > 0 else None


def _class_signature(title: str) -> str | None:
    """Numbering-class signature for one title, or None if classless."""
    m = _GENERIC_NUMBERING_RE.match(title)
    if m:
        return _structure_signature(m.group(1))
    m = _BIAN_JUAN_RE.match(title)
    if m:
        return f"c:{m.group(1)}"
    if _is_top_level_section(title):
        return "top"
    return None


def _sequence_value(sig: str, title: str):
    """Comparable sequence value of one class member, or None if the
    member's numbering cannot be ordered deterministically.  Same class ⇒
    comparable type, so cross-class comparison never happens."""
    title = title or ""
    if sig.startswith("c:"):
        m = re.match(rf"^第([{_CN_NUM_CHARS}\d]+){re.escape(sig[2:])}", title)
        if not m:
            m = re.match(rf"^第([{_CN_NUM_CHARS}\d]+)", title)
        return _cn_to_int(m.group(1)) if m else None
    if sig.startswith("d:"):
        m = re.match(r"^(\d+(?:\.\d+)+)", title)
        return tuple(int(p) for p in m.group(1).split(".")) if m else None
    if sig.startswith("n:"):
        m = re.match(r"^(\d+)", title)
        return int(m.group(1)) if m else None
    if sig.startswith("l:"):
        m = re.match(r"^([A-Za-z])", title)
        return ord(m.group(1).upper()) if m else None
    if sig.startswith("r:"):
        m = re.match(r"^([IVXivx]+)", title)
        return _roman_to_int(m.group(1)) if m else None
    return None


def build_class_table(tree: dict) -> dict[str, list[dict]]:
    """Class signature → member nodes, both keyed and ordered by document
    (DFS) order — R01's class-family table (§2.9 R01; S01/O01/O02 use the
    scoped table below since R15).  Same collection rule rebalance_tree
    uses: titled text nodes with level > 0, so demoted or placeholder
    nodes are skipped; titles matching ``levels.class_excluded_patterns``
    hold no membership here either."""
    nodes: list[dict] = []

    def _collect(node: dict) -> None:
        for child in node.get("children", []):
            if (
                child.get("type") == "text"
                and child.get("title")
                and child.get("level", 0) > 0
            ):
                nodes.append(child)
            _collect(child)

    _collect(tree)

    table: dict[str, list[dict]] = {}
    for node in nodes:
        sig = _class_signature(node["title"])
        if sig is None or _is_excluded(node["title"]):
            continue
        table.setdefault(sig, []).append(node)
    return table


_excluded_cache: list[re.Pattern] | None = None
_excluded_src: tuple = ()


def _excluded_res() -> list[re.Pattern]:
    """Compiled ``levels.class_excluded_patterns`` (cache invalidates when
    the rule list changes, so overrides and use_pack swaps apply)."""
    global _excluded_cache, _excluded_src
    src = tuple(get_list("levels.class_excluded_patterns"))
    if _excluded_cache is None or _excluded_src != src:
        _excluded_cache = [re.compile(p) for p in src]
        _excluded_src = src
    return _excluded_cache


def _is_excluded(title: str) -> bool:
    """Whether a title loses class membership via the exclusion patterns."""
    return any(rx.search(title or "") for rx in _excluded_res())


def _sequence_inversions(members: list, sig: str) -> int:
    """Out-of-order numeric beats in a group's document-order scan.

    Mirrors the ``validate_class_sequence`` walk (O01): every member with a
    sequence value whose value is below the running maximum is an
    inversion; ``None`` members neither count nor raise the maximum
    (§2.9 R18).  Same class ⇒ comparable type, so cross-class comparison
    never happens.
    """
    inversions = 0
    max_seen = None
    for node in members:
        value = _sequence_value(sig, node["title"])
        if value is None:
            continue
        if max_seen is not None and value < max_seen:
            inversions += 1
        elif max_seen is None or value > max_seen:
            max_seen = value
    return inversions


def build_scoped_class_table(
    tree: dict,
) -> tuple[dict[tuple[str, tuple], list[dict]], dict[tuple, tuple[str, ...]]]:
    """``(class signature, ancestor-instance path)`` → member nodes in
    document (DFS) order, plus ``instance path → render chain`` for the
    detail strings — the R16 instance-scoped class table (§2.9).

    R16 supersedes the R15 signature-chain scope (the R13 textbooks place
    the same class at different depths under *identical* signature
    chains, which a signature-based merge cannot honour): the chain is
    the tuple of ancestor NODE identities, so parallel subtree instances
    never share a class and convergence happens only inside one instance.
    Every titled ancestor counts, typed or not (``?`` in the render
    chain); excluded nodes keep their signature token in the render chain
    so the context stays identifiable.  The root chain is the empty
    tuple: root-level members form the global class and the §2.8 detail
    strings stay verbatim.  Excluded titles are omitted from every group.
    """
    table: dict[tuple[str, tuple], list[dict]] = {}
    scopes: dict[tuple, tuple[str, ...]] = {}

    def _collect(node: dict, chain: tuple, rchain: tuple) -> None:
        for child in node.get("children", []):
            if (
                child.get("type") == "text"
                and child.get("title")
                and child.get("level", 0) > 0
            ):
                sig = _class_signature(child["title"])
                if sig is not None and not _is_excluded(child["title"]):
                    table.setdefault((sig, chain), []).append(child)
                    scopes.setdefault(chain, rchain)
                _collect(
                    child,
                    chain + (id(child),),
                    rchain + (sig if sig is not None else "?",),
                )
            else:
                _collect(child, chain, rchain)

    _collect(tree, (), ())
    return table, scopes


def _scope_suffix(rchain: tuple) -> str:
    """Detail suffix for an instance-scoped class; empty at the root chain
    so the §2.8 detail strings stay verbatim (§2.9 S01/O01/O02)."""
    return f" scope={'>'.join(rchain)}" if rchain else ""


def _majority_level(levels: list) -> int | None:
    """Majority level; ties → the level of the earliest member in
    document order."""
    counts: dict[int, int] = {}
    for level in levels:
        if level is None:
            continue
        counts[level] = counts.get(level, 0) + 1
    if not counts:
        return None
    top = max(counts.values())
    for level in levels:
        if counts.get(level) == top:
            return level
    return None


def _anchor_levels(members: list[dict], level_anchor: dict[str, int]) -> list:
    """TOC-anchored level per member (None when the member has no TOC
    entry in the level map), in document order."""
    return [
        level_anchor.get(_normalize_title(node["title"])) for node in members
    ]


def _class_level_estimate(
    members: list[dict],
    level_anchor: dict[str, int] | None = None,
) -> int | None:
    """Best level estimate for a class: the TOC anchor majority when the
    class has anchored members, else the current level majority; ties →
    document order."""
    if level_anchor:
        anchored = [lv for lv in _anchor_levels(members, level_anchor) if lv is not None]
        estimate = _majority_level(anchored)
        if estimate is not None:
            return estimate
    return _majority_level([node["level"] for node in members])


def _make_decision(node, LevelDecision, LevelSignal, source, final_level, reason, detail, corrected=True):
    """Record one level move (or one detection-only finding) as a
    LevelDecision so the retoc level-diff and the TraceView compare overlay
    show it exactly like a viterbi correction."""
    block_index = node.get("block_index") or []
    return LevelDecision(
        block_index=block_index[0] if block_index else -1,
        title=node["title"],
        vlm_level=node["level"],
        final_level=final_level,
        signals=[LevelSignal(
            source=source,
            level=final_level,
            confidence=1.0,
            detail=detail,
        )],
        corrected=corrected,
        reason=reason,
    )


def align_sibling_levels(tree: dict, level_anchor: dict[str, int] | None = None) -> tuple[dict, list]:
    """S01: force same-class sibling titles onto one level (in-place).

    Gated by the ``levels.sibling_align`` rule (default **true** since
    R17, §2.9; override it false to roll back per document).

    R16: convergence runs per instance-scoped class — ``(signature,
    ancestor-node path)`` (§2.9 "类作用域差距").  A class that restarts in
    a repeated subtree (节 per 编/章, in-table 节 titles, 一、 per 章) is a
    separate class per instance and never flattens across subtree
    instances; the root chain reproduces the global §2.8 behaviour,
    detail strings at the root unchanged.

    R18: a group whose own numeric sequence is non-monotonic in document
    order — typically body-text fragments that joined the class by name
    shape, not by sequence membership — yields no decision at all: the
    ordering authority (document order) contradicts itself, so no level
    conclusion can be drawn and the class must not converge (§2.9 R18).

    With ``levels.sibling_anchor`` also true and a TOC *level_anchor* map
    (normalized title → TOC level, see ``toc_align._build_toc_level_map``)
    given, the class's anchored majority — the level the TOC itself assigns
    — takes priority over the body-level majority; ties inside the anchors
    break by document order as always (§2.9 S01).

    Returns:
        ``(tree, decisions)`` where ``decisions`` is a list of
        ``LevelDecision`` (signal source ``converge``) for every node whose
        level was moved.
    """
    if not get_rule("levels.sibling_align"):
        return tree, []

    # Lazy import: vlm_validation lives at the post_processing root and is
    # only importable once that root is on sys.path (same as tree_build's
    # own lazy ``from vlm_validation import validate_title_levels``).
    from vlm_validation import LevelDecision, LevelSignal

    use_anchor = bool(level_anchor) and bool(get_rule("levels.sibling_anchor"))

    decisions: list = []
    table, scopes = build_scoped_class_table(tree)
    for (sig, chain), members in table.items():
        if len(members) < 2:
            continue
        if _sequence_inversions(members, sig):
            # R18 §2.9: non-monotonic sequence in this group — the ordering
            # authority contradicts itself, so membership is unreliable and
            # the group is skipped silently, exactly like a non-sequence
            # class: no level moves, no decision is recorded.
            continue
        scope = _scope_suffix(scopes[chain])

        target = detail = None
        if use_anchor:
            anchored = _anchor_levels(members, level_anchor)
            target = _majority_level(anchored)
            if target is not None:
                votes = sum(1 for lv in anchored if lv == target)
                detail = f"class={sig} anchor=toc {votes}/{len(members)}{scope}"
        if target is None:
            counts: dict[int, int] = {}
            for node in members:
                counts[node["level"]] = counts.get(node["level"], 0) + 1
            if len(counts) < 2:
                continue
            target = _majority_level([node["level"] for node in members])
            detail = f"class={sig} majority {counts[target]}/{len(members)}{scope}"

        for node in members:
            if node["level"] == target:
                continue
            decisions.append(_make_decision(
                node, LevelDecision, LevelSignal,
                source="converge", final_level=target,
                reason=f"sibling align ({sig})", detail=detail,
            ))
            node["level"] = target

    return tree, decisions


def assign_class_rank_levels(tree: dict, level_anchor: dict[str, int] | None = None) -> tuple[dict, list]:
    """R01: decide the RELATIVE level between different classes (in-place).

    Gated by ``levels.class_rank`` (default false).  Every typed class
    (``?:`` unknown-signature classes excluded) gets a level estimate —
    the TOC anchor majority when available, else its current level majority
    (§2.9 R01).  Classes are then ranked by (estimate, first appearance in
    document order) and assigned strictly increasing levels:
    ``level = max(estimate, previous + 1)``.  Different rank ⇒ different
    level — two classes cannot share an estimated level; the one later in
    document order is pushed one level deeper (by design, default off).

    R01 ranks class *families* and stays on the global table; the R14 gold
    evidence (weihai level accuracy 0.4423 under global rank) is documented
    in §2.9 — a scoped rank would need its own gate decision.
    ``levels.class_excluded_patterns`` members are excluded here too.
    """
    if not get_rule("levels.class_rank"):
        return tree, []

    from vlm_validation import LevelDecision, LevelSignal

    typed = {
        sig: members
        for sig, members in build_class_table(tree).items()
        if not sig.startswith("?:")
    }
    if len(typed) < 2:
        return tree, []

    ranked: list[tuple[int, int, str, list[dict]]] = []
    for pos, (sig, members) in enumerate(typed.items()):
        estimate = _class_level_estimate(members, level_anchor)
        if estimate is not None:
            ranked.append((estimate, pos, sig, members))
    ranked.sort(key=lambda item: (item[0], item[1]))

    decisions: list = []
    previous = 0
    for estimate, _pos, sig, members in ranked:
        level = max(estimate, previous + 1)
        detail = f"class={sig} estimate={estimate} assigned={level}"
        for node in members:
            if node["level"] == level:
                continue
            decisions.append(_make_decision(
                node, LevelDecision, LevelSignal,
                source="rank", final_level=level,
                reason=f"class rank ({sig})", detail=detail,
            ))
            node["level"] = level
        previous = level

    return tree, decisions


def validate_class_sequence(tree: dict, level_anchor: dict[str, int] | None = None) -> tuple[dict, list]:
    """O01: reconcile numbering order with document order — at the LEVEL
    only (in-place).

    Gated by ``levels.seq_level`` (default false).  Scanning each
    *instance-scoped* class (R16 — a class whose numbering restarts in a
    repeated subtree restarts the inversion scan too, removing the
    cross-instance inversion noise; the root chain reproduces the global
    behaviour) in document order, a member whose sequence value falls back
    below the
    maximum value already seen is an inversion: it is converged onto the
    class level estimate (anchor majority when available, else current
    majority; §2.9 O01).  When the member already sits at the target level
    the finding is recorded with ``corrected=False`` and nothing changes.
    **Positions are never moved** — document order is the only position
    authority (the rebalance F01 assertion re-verifies this).
    """
    if not get_rule("levels.seq_level"):
        return tree, []

    from vlm_validation import LevelDecision, LevelSignal

    decisions: list = []
    table, scopes = build_scoped_class_table(tree)
    for (sig, chain), members in table.items():
        if len(members) < 2:
            continue
        scope = _scope_suffix(scopes[chain])
        values = [_sequence_value(sig, node["title"]) for node in members]
        if sum(1 for v in values if v is not None) < 2:
            continue
        max_seen = None
        for node, value in zip(members, values):
            if value is None:
                continue
            if max_seen is not None and value < max_seen:
                target = _class_level_estimate(members, level_anchor)
                if target is None:
                    break
                at_target = node["level"] == target
                decisions.append(_make_decision(
                    node, LevelDecision, LevelSignal,
                    source="seq", final_level=target,
                    reason=f"sequence check ({sig})",
                    detail=(
                        f"class={sig} value={value} inversion max={max_seen}"
                        f" target={target}{scope}"
                    ),
                    corrected=not at_target,
                ))
                if not at_target:
                    node["level"] = target
            if max_seen is None or value > max_seen:
                max_seen = value

    return tree, decisions


def gap_fill_class_sequences(tree: dict, toc_entries: list[dict] | None = None) -> tuple[dict, list]:
    """O02: detect missing members in a 第X class sequence — record only.

    Gated by ``levels.gap_fill`` (default false).  For every 第X-style
    *instance-scoped* class (R16 — the gap scan runs per subtree instance,
    which is also where 第X numbering restarts; the root chain reproduces
    the global behaviour and the root detail strings stay verbatim) with
    integer sequence values, a missing number between the smallest and the
    largest seen value (span capped at :data:`_GAP_MAX_SPAN` against
    pathological noise) is recorded as a ``corrected=False`` decision with
    source ``gap``: ``in TOC but no body node`` when a TOC entry carries
    the same class and the missing value, ``no evidence`` otherwise.  This
    iteration creates no node — recovering the missing heading from body
    residual blocks is deferred (§2.9 O02).
    """
    if not get_rule("levels.gap_fill"):
        return tree, []

    from vlm_validation import LevelDecision, LevelSignal

    decisions: list = []
    table, scopes = build_scoped_class_table(tree)
    for (sig, chain), members in table.items():
        if not sig.startswith("c:") or len(members) < 2:
            continue
        scope = _scope_suffix(scopes[chain])
        values = [
            value for value in (_sequence_value(sig, node["title"]) for node in members)
            if isinstance(value, int)
        ]
        if len(values) < 2:
            continue
        low, high = min(values), max(values)
        if high - low > _GAP_MAX_SPAN:
            continue
        unit = sig[2:]
        for missing in range(low + 1, high):
            if missing in values:
                continue
            in_toc = any(
                _class_signature(entry.get("title", "") or "") == sig
                and _sequence_value(sig, entry.get("title", "") or "") == missing
                for entry in (toc_entries or [])
            )
            note = "in TOC but no body node" if in_toc else "no evidence in TOC or body"
            decisions.append(LevelDecision(
                block_index=-1,
                title=f"第{missing}{unit}",
                vlm_level=0,
                final_level=0,
                signals=[LevelSignal(
                    source="gap",
                    level=0,
                    confidence=1.0,
                    detail=f"missing {sig} #{missing}: {note}{scope}",
                )],
                corrected=False,
                reason=f"sequence gap ({sig})",
            ))

    return tree, decisions


def run_class_level_pipeline(
    tree: dict,
    level_anchor: dict[str, int] | None = None,
    toc_entries: list[dict] | None = None,
) -> tuple[dict, list]:
    """Run the type-first level stages in S01 → R01 → O01 → O02 order and
    concatenate their decisions (§2.9).

    ``level_anchor`` is the TOC level map (normalized body title → TOC
    level) used by the anchor-priority paths; ``toc_entries`` are the
    linked TOC entries consulted by the gap detector.  With every new gate
    off this is exactly the §2.8 pass (S01 with body-majority only).
    """
    decisions: list = []
    tree, moved = align_sibling_levels(tree, level_anchor=level_anchor)
    decisions.extend(moved)
    tree, moved = assign_class_rank_levels(tree, level_anchor=level_anchor)
    decisions.extend(moved)
    tree, moved = validate_class_sequence(tree, level_anchor=level_anchor)
    decisions.extend(moved)
    tree, moved = gap_fill_class_sequences(tree, toc_entries=toc_entries)
    decisions.extend(moved)
    return tree, decisions
