"""Same-type sibling level alignment — a deterministic cleanup pass.

Pointwise fusion and even the Viterbi path infer each title's level mostly
per-point: two titles that belong to the *same* numbering class (both
``第一章``/``第二章``-style 第X章 headings, both ``1.1``-style ``d:2``
headings, …) can still end up on different levels when the local signals
disagree.  This pass collapses such drift: for every class with at least
two members, all members are forced onto the class's majority level.

Contract: docs/toc-self-learning-loop.md §2.8.

Design notes:

- The class signature reuses ``_GENERIC_NUMBERING_RE`` +
  ``_structure_signature`` from ``page_type_detect`` — the same canonical
  signatures the level model already uses — so the grouping is consistent
  with every other level signal.  ``第X编``/``第X卷`` are NOT classified by
  the shared signature function (its Chinese-family regex is pinned by the
  gold captures and deliberately covers only 篇章节部); the aligner extends
  it *locally* with 编/卷 instead of touching the shared regex.
- An unclassifiable token's ``?:…`` fallback signature is kept as-is: the
  same odd token repeated still forms a class, and a one-off token is its
  own single-member class and never fires.
- Ties are broken by reading order: among the tied levels, the level of the
  earliest member in document order wins.
- Known limitation (left for gold observation): alignment does NOT enforce
  cross-class rank constraints.  If two classes' majorities land on the
  same level, the pass leaves both; inter-class ordering is still decided
  by the upstream inference.
- Moved nodes are recorded as :class:`LevelDecision` (signal source
  ``sibling``) so the retoc level-diff and the TraceView compare overlay
  show the fix exactly like a viterbi correction.
"""

from __future__ import annotations

import re

from page_type_detect import _GENERIC_NUMBERING_RE, _structure_signature
from toc_rules import get_rule

# 第X编 / 第X卷 headings carry a chapter-family structure the shared
# _structure_signature does not classify (see module docstring); group them
# into their own classes here, inside the aligner only.
_BIAN_JUAN_RE = re.compile(r"^第[一二三四五六七八九十百千\d]+([编卷])")


def _class_signature(title: str) -> str | None:
    """Numbering-class signature for one title, or None if unnumbered."""
    m = _GENERIC_NUMBERING_RE.match(title)
    if m:
        return _structure_signature(m.group(1))
    m = _BIAN_JUAN_RE.match(title)
    if m:
        return f"c:{m.group(1)}"
    return None


def align_sibling_levels(tree: dict) -> tuple[dict, list]:
    """Force same-class sibling titles onto one level (in-place).

    Gated by the ``levels.sibling_align`` rule (default true; override it
    false to roll the pass back without a code change).

    Returns:
        ``(tree, decisions)`` where ``decisions`` is a list of
        ``LevelDecision`` for every node whose level was moved.
    """
    if not get_rule("levels.sibling_align"):
        return tree, []

    # Lazy import: vlm_validation lives at the post_processing root and is
    # only importable once that root is on sys.path (same as tree_build's
    # own lazy ``from vlm_validation import validate_title_levels``).
    from vlm_validation import LevelDecision, LevelSignal

    # 1. Collect candidate nodes in DFS reading order — the same collection
    #    rule rebalance_tree uses (titled text nodes; level > 0 so demoted
    #    or placeholder nodes are skipped).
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

    # 2. Group members by class signature.
    classes: dict[str, list[dict]] = {}
    for node in nodes:
        sig = _class_signature(node["title"])
        if sig is None:
            continue
        classes.setdefault(sig, []).append(node)

    # 3. Majority level per class; ties → the level that appears first in
    #    reading order among the tied levels.
    decisions: list = []
    for sig, members in classes.items():
        if len(members) < 2:
            continue
        counts: dict[int, int] = {}
        for node in members:
            counts[node["level"]] = counts.get(node["level"], 0) + 1
        if len(counts) < 2:
            continue
        top = max(counts.values())
        tied = {lvl for lvl, n in counts.items() if n == top}
        if len(tied) == 1:
            target = next(iter(tied))
        else:
            target = next(n["level"] for n in members if n["level"] in tied)
        for node in members:
            if node["level"] == target:
                continue
            block_index = node.get("block_index") or []
            decisions.append(LevelDecision(
                block_index=block_index[0] if block_index else -1,
                title=node["title"],
                vlm_level=node["level"],
                final_level=target,
                signals=[LevelSignal(
                    source="sibling",
                    level=target,
                    confidence=1.0,
                    detail=f"class={sig} majority {counts[target]}/{len(members)}",
                )],
                corrected=True,
                reason=f"sibling align ({sig})",
            ))
            node["level"] = target

    return tree, decisions
