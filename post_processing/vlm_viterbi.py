"""Global Viterbi level inference for document titles (M2).

Contract: docs/toc-self-learning-loop.md §2.5.

Pointwise fusion (:func:`vlm_validation.validate_title_levels`) decides
each title from its own signals, so a locally best pick can contradict a
neighbour and produce level skips or wrongly flattened children.  This
module re-scores the *whole* title sequence in document order with a
Viterbi pass:

- **emission** for a candidate level = agreement of the title's signals
  (S1 numbering, S2 TOC, S3 pattern, S5 VLM draft, and the M2 S6 bookmarks /
  S7 geometry when their pack switches are on); a disagreeing signal pays
  ``-confidence * levels.viterbi.disagree_penalty``;
- **transition** between consecutive titles: same level neutral, descending
  by exactly one level earns ``transition.deeper_one``, descending further
  pays ``transition.deep_jump``, ascending any number of levels is free
  (the document structure allows returning to any shallower ancestor).

Demotes (S3 level < 0, e.g. a bare standard number) are applied up front
with exactly the pointwise semantics and leave the sequence — the global
pass never promotes metadata back into a heading.

The function returns the same ``(tree, decisions)`` shape as the pointwise
orchestrator so the correction log, the retoc level diff and the audit
trail are unchanged; each decision's ``reason`` records the Viterbi source
and the path score.

Wired through ``levels.inference.mode: "viterbi"`` — the default pack keeps
``pointwise``, so this code only runs when a gate-verified override asks
for it.
"""

from __future__ import annotations

import os
from typing import Any

from toc_rules import get_rule
from page_type_detect import _GENERIC_NUMBERING_RE, _numbering_family
from vlm_validation import (
    LevelDecision,
    LevelSignal,
    _title_block_height,
    build_bookmark_level_map,
    build_geometry_level_map,
    extract_bookmark_signal,
    extract_geometry_signal,
    extract_numbering_signal,
    extract_pattern_signal,
    extract_toc_signal,
    fuse_signals,
    is_chap_family_title,
    is_dotted_numbering,
    validate_title_levels,
    _R46_CHAP_HEAD_S2_SUPPRESS,
    _R47_CODE_FLOOR,
    _R47_CODE_FLOOR_LEVEL,
    _R49_DOTTED_S1_WINS,
    _is_code_fragment,
)


# R46 bisect switch: list-context level — a numdelim list item ("1.X")
# nests one level below the nearest preceding non-list heading signal,
# instead of the first-appearance scheme depth that puts every "1." item
# at level 2 and lets list junk swallow following 9.x section headings
# (74324 章 9: 108 list rows + 89 dotted rows regressed).
_R46_LIST_CONTEXT_SIGNAL = True


def _is_numdelim_title(title: str) -> bool:
    m = _GENERIC_NUMBERING_RE.match((title or "").strip())
    return bool(m) and _numbering_family(m.group()) == "numdelim"


def _emission(signals: list[LevelSignal], level: int, disagree: float) -> float:
    """Score one title's signals against one candidate level."""
    score = 0.0
    for s in signals:
        score += s.confidence if s.level == level else -s.confidence * disagree
    return score


def _transition(prev: int, cur: int, deeper_one: float, deep_jump: float) -> float:
    """Nesting prior between two consecutive titles."""
    if cur > prev + 1:
        return deep_jump
    if cur == prev + 1:
        return deeper_one
    return 0.0  # same level, or any upward jump back to an ancestor


def infer_levels_viterbi(
    tree: dict,
    toc_level_map: dict,
    canonical_pages: dict,
    level_model: dict | None,
    bookmarks: list | None = None,
) -> tuple[dict, list[LevelDecision]]:
    """Assign every title node's level by the globally best level path.

    Walks the tree in document (DFS) order, applies demotes immediately
    (same mutation as pointwise), scores the remaining titles, runs the
    Viterbi DP over levels 1..max_depth (widened when a signal proposes a
    deeper level), and writes the path back onto the nodes.

    Returns ``(tree, decisions)`` in the pointwise shape: one LevelDecision
    per title node in document order.
    """
    conf_vlm = float(get_rule("signals.confidence.vlm"))
    disagree = float(get_rule("levels.viterbi.disagree_penalty"))
    deeper_one = float(get_rule("levels.viterbi.transition.deeper_one"))
    deep_jump = float(get_rule("levels.viterbi.transition.deep_jump"))
    max_depth = int(get_rule("levels.viterbi.max_depth"))
    deep_draft_majority = float(get_rule("levels.viterbi.deep_draft_majority"))
    bookmarks_on = bool(get_rule("signals.bookmarks.enabled"))
    geometry_on = bool(get_rule("signals.geometry.enabled"))

    bookmark_level_map = build_bookmark_level_map(bookmarks) if bookmarks_on else {}

    # ── Pass 1: collect titles in document order ────────────────────
    entries: list[dict[str, Any]] = []
    prev_heading_level: int | None = None  # R46 list-context chain

    def walk(node: dict) -> None:
        nonlocal prev_heading_level
        if node.get("type") == "text" and node.get("title"):
            vlm_level = node.get("level", -1)
            loc = node.get("location") or []
            node_page = loc[0].get("page") if loc else None

            # R46: list-context signal for numdelim items when a preceding
            # non-list heading level is known (document order).  The list
            # signal REPLACES s1/s2/s3/s6 — a draft TOC depth for a "1.X"
            # list item is not a hierarchy signal (74324 章 9: the 0.95 S2
            # draft depth kept list junk one level shallower than its real
            # body position).
            is_list_item = (_R46_LIST_CONTEXT_SIGNAL
                            and _is_numdelim_title(node["title"]))
            if is_list_item and prev_heading_level is not None:
                signals = [LevelSignal(
                    "numbering", prev_heading_level + 1,
                    get_rule("signals.confidence.numbering"), "list-context")]
                s1 = None
            else:
                s1 = extract_numbering_signal(node["title"], level_model)
                s2 = extract_toc_signal(node["title"], toc_level_map, node_page, canonical_pages)
                # R46: S2 draft depth loses to a model-confirmed 第X章/篇 S1;
                # R49: same when S1/S2 disagree on dotted "N.N" tokens.
                if (s2 is not None and s1 is not None
                        and s2.level != s1.level
                        and ((_R46_CHAP_HEAD_S2_SUPPRESS and
                              is_chap_family_title(node["title"]))
                             or (_R49_DOTTED_S1_WINS and
                                 is_dotted_numbering(node["title"])))):
                    s2 = None
                s3 = extract_pattern_signal(node["title"])
                # R47: code-fragment floor (see vlm_validation for the
                # rationale) — raised only when no deterministic signal
                # exists and the draft sits above the floor.
                if (_R47_CODE_FLOOR and s3 is None
                        and 0 < vlm_level < _R47_CODE_FLOOR_LEVEL
                        and _is_code_fragment(node["title"])):
                    s3 = LevelSignal(
                        "pattern", _R47_CODE_FLOOR_LEVEL,
                        get_rule("signals.confidence.pattern"), "code_floor")
                s6 = extract_bookmark_signal(node["title"], bookmark_level_map)
                signals = [s for s in (s1, s2, s3, s6) if s is not None]
            # Track the nearest preceding non-list heading level: only
            # signal-bearing, non-list entries with a REAL generic-numbering
            # token update it — caption fragments like "1—阀座 2—锥阀芯"
            # parse a bare '1' via _parse_numbering (S1 fallback 2) but are
            # not headings and must not reset the chain (74324 章 9).
            if (not is_list_item and s1 is not None and s1.level > 0
                    and _GENERIC_NUMBERING_RE.match((node["title"] or "").strip())):
                prev_heading_level = s1.level
            if vlm_level > 0:
                signals.append(LevelSignal("vlm", vlm_level, conf_vlm, "draft"))
            entries.append({
                "node": node,
                "title": node["title"],
                "vlm_level": vlm_level,
                "signals": signals,
                "height": _title_block_height(node),
            })

        for child in node.get("children", []):
            walk(child)

    walk(tree)
    if not entries:
        return tree, []

    # Systematic deep-draft artifact guard: when the overwhelming majority
    # of drafts sit deeper than the configured cap, the draft depth is an
    # inference artifact (flat textbook inputs make the VLM hallucinate a
    # nested outline the page never shows). The global pass would inherit
    # that artifact into 15+ level trees, so the document falls back to the
    # pointwise orchestrator, whose inherited-delta walk and demote gate
    # ignore draft depth. Genuine deep nesting drafted by a minority of
    # titles (local gazetteers) never trips the threshold and keeps the
    # full Viterbi path.
    draft_levels = [e["vlm_level"] for e in entries if e["vlm_level"] > 0]
    frac_deep = sum(1 for v in draft_levels if v > max_depth) / max(1, len(draft_levels))
    if draft_levels and frac_deep >= deep_draft_majority:
        if os.environ.get("TOC_VITERBI_DEBUG"):
            import sys

            print(
                f"[viterbi-debug] deep-draft artifact: deep_frac={frac_deep:.2f} "
                f"titles={len(entries)} -> pointwise fallback",
                file=sys.stderr,
            )
        return validate_title_levels(
            tree, toc_level_map, canonical_pages, level_model, bookmarks=bookmarks
        )

    geometry_level_map: dict[float, int] = {}
    if geometry_on:
        geometry_level_map = build_geometry_level_map(
            [e["height"] for e in entries if e["height"] is not None]
        )

    # ── Pass 2: demote gate, then the Viterbi DP over candidates ──────
    for e in entries:
        if geometry_on:
            s7 = extract_geometry_signal(e["height"], geometry_level_map)
            if s7:
                e["signals"].append(s7)
        # Demote gate identical to pointwise: the highest-confidence signal
        # must win the demotion (a TOC mention at 0.95 keeps the title in
        # the tree over the 0.90 pattern demote).  A demoted node has its
        # heading text merged into the content — the global pass never
        # promotes metadata back into a heading.
        if fuse_signals(e["signals"], e["vlm_level"]).final_level < 0:
            node = e["node"]
            head = e["title"]
            body = node.get("content", "")
            node["content"] = f"{head}<|txt_split|>{body}" if body else head
            node["title"] = ""
            node["level"] = -1
            e["demoted"] = True
        else:
            e["demoted"] = False

    candidates = [e for e in entries if not e["demoted"]]

    # ── Pass 2: Viterbi DP over the candidate sequence ────────────────
    if candidates:
        cap = max(
            max_depth,
            max((s.level for e in candidates for s in e["signals"] if s.level > 0), default=1),
        )
        cap = max(cap, 1)
        emission_rows: list[list[float]] = [
            [_emission(e["signals"], level, disagree) for level in range(1, cap + 1)]
            for e in candidates
        ]
        dp: list[list[float]] = [emission_rows[0]]
        backptr: list[list[int]] = [[-1] * cap]
        for i in range(1, len(candidates)):
            prev_row, cur_row, bp_row = dp[-1], [], []
            for level in range(cap):
                best_score = float("-inf")
                best_prev = 0
                for prev in range(cap):
                    score = prev_row[prev] + _transition(
                        prev + 1, level + 1, deeper_one, deep_jump
                    )
                    if score > best_score:
                        best_score, best_prev = score, prev
                cur_row.append(best_score + emission_rows[i][level])
                bp_row.append(best_prev)
            dp.append(cur_row)
            backptr.append(bp_row)

        # Backtrace from the best final level.
        final = max(range(cap), key=lambda p: dp[-1][p])
        path: list[int] = [final + 1]
        for i in range(len(candidates) - 1, 0, -1):
            final = backptr[i][final]
            path.append(final + 1)
        path.reverse()
        path_score = max(dp[-1])
        for e, level, row in zip(candidates, path, emission_rows):
            e["final"] = level
            e["emission"] = row[level - 1]
    else:
        path_score = 0.0
    for e in entries:
        e.setdefault("final", e["vlm_level"])
        e.setdefault("emission", 0.0)

    # ── Pass 3: write back and build decisions in document order ──────
    decisions: list[LevelDecision] = []
    for e in entries:
        node = e["node"]
        block_index = node.get("block_index") or []
        title = e["title"]
        signals_sorted = sorted(e["signals"], key=lambda s: s.confidence, reverse=True)
        if e["demoted"]:
            decisions.append(LevelDecision(
                block_index=block_index[0] if block_index else -1,
                title=title,
                vlm_level=e["vlm_level"],
                final_level=-1,
                signals=signals_sorted,
                corrected=True,
                reason="viterbi: demoted to text [pattern demote]",
            ))
            continue
        final_level = e["final"]
        if final_level > 0:
            node["level"] = final_level
        reason = (
            f"viterbi level {final_level}, path score {path_score:.2f}"
            f", emission {e['emission']:.2f}"
            if candidates else "viterbi (no candidates; kept VLM level)"
        )
        decisions.append(LevelDecision(
            block_index=block_index[0] if block_index else -1,
            title=title,
            vlm_level=e["vlm_level"],
            final_level=final_level,
            signals=signals_sorted,
            corrected=final_level != e["vlm_level"],
            reason=reason,
        ))

    return tree, decisions
