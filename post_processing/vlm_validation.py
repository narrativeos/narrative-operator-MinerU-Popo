"""Rule-based validation and remediation of VLM title levels.

The VLM assigns a *draft* level to each title block.  That draft is a strong
signal but not the sole basis for the document hierarchy: the tree structure
is built entirely from those levels, so a single mis-assigned level cascades
into a wrong parent-child relationship.

This module cross-validates the VLM draft against rule-based signals and
remediates anomalies.  The overall goal is to *optimize the VLM*: the
correction log produced here measures VLM accuracy and surfaces the error
patterns that should be fed back into VLM training.

Design principles
-----------------
- **VLM is a strong signal, not the sole basis.**  Each rule-based signal
  carries a confidence weight; the highest-confidence available signal wins.
- **Deterministic signals first.**  Numbering depth and text patterns are
  unambiguous and are applied as hard overrides.
- **Consistency as a soft fallback.**  When no deterministic signal applies,
  the VLM's relative offset from the nearest corrected ancestor is preserved
  (the previous ``correct_levels_by_toc`` behaviour).
- **Auditable.**  Every title gets a :class:`LevelDecision`; corrections are
  written to a JSON log for auditing and VLM-accuracy measurement.

Signals (in order of confidence)
--------------------------------
- S2 ``toc``        TOC-inferred depth          (0.95, ground truth)
- S1 ``numbering``  numbering depth → level     (0.90, deterministic)
- S3 ``pattern``    appendix / back-matter / std number (0.85, deterministic)
- S4 ``consistency`` preserve VLM offset from corrected ancestor (0.70)
- S5 ``vlm``        the VLM draft itself        (0.60, fallback)

M2 adds two more signals that are wired but **disabled in the default
pack** (toc_rules switches), so the fused behaviour is unchanged until an
override turns them on:

- S6 ``bookmarks``  PDF outline depth           (0.92, when enabled)
- S7 ``geometry``   title-block height rank     (0.60, when enabled)

Only *title levels* are validated here.  Other VLM tasks (contd / image /
table_merge) are not covered because rule-based signals are weak for them.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, asdict
from typing import Optional

# NOTE: imported from get_json_tree (bare import, matching the package
# convention).  get_json_tree imports THIS module only at function level
# (inside build_tree_from_raw), so there is no circular import: by the time
# vlm_validation is imported, get_json_tree is already fully initialised.
from get_json_tree import _normalize_title, _parse_numbering
from page_type_detect import (resolve_toc_level, _GENERIC_NUMBERING_RE,
                               _numbering_family)
from toc_rules import get_regex, get_rule, get_set

# R46 bisect switch: S1-only 第X章/篇 digit parse (the shared
# _parse_numbering keeps the ② chap-parse switch OFF because its
# numbering string feeds dot-continuity checks).
_R46_S1_CHAP_SIGNAL = True

# R46 bisect switch: when S1 confirms a 第X章/篇 heading depth from the
# rank model, suppress the S2 draft-depth signal — 74324's VLM draft for
# 章 headings wobbles 1/2/4 (第 12章 draft 1 beat S1 2 and dragged the
# whole 12-18章 subtree one level shallow).
_R46_CHAP_HEAD_S2_SUPPRESS = True

# R47 bisect switch: code-fragment FLOOR.  Modelica/C code lines
# ("p=If", "endTwoTanks；") carry no numbering signal and keep a draft
# level 1; inserted into the rebalance stack between two real headings
# they swallow every following same-section heading as their child
# (74324 章 17: 17.3.4-6 under "p=If", 17.3.7-8 under the ③ leader).
# 74324's gold keeps these fragments as TITLES (level 2/3), so the fix
# is a floor raise to 2 for draft-1 fragments — NOT demotion (demotion
# lost 22 expected titles: coverage 0.9979 → 0.974, a regression-channel
# fail at max_regressions=0).  ①-style enumeration leaders need no fix:
# once code fragments stop sitting at level 1 they land correctly.
_R47_CODE_FLOOR = True
_R47_CODE_FLOOR_LEVEL = 2

# R49 bisect switch: dotted-token conflict resolution — when S1
# (scheme-anchored) and S2 (draft TOC depth) disagree on a dotted
# "N.N"/"N.N.N" title, S1 wins.  77552's VLM draft wobbles 节 between
# 1 and 4 (draft 1 for "1. 1", draft 4 for "5. 3"/"6. 4") while the
# rank-confirmed scheme says 2 — 200 of 77552's 222 residual rows are
# this conflict.
_R49_DOTTED_S1_WINS = True


def is_dotted_numbering(title: str) -> bool:
    """True when *title* opens with a dotted "N.N"/"N.N.N" token."""
    m = _GENERIC_NUMBERING_RE.match((title or "").strip())
    return bool(m) and _numbering_family(m.group()) == "dotted"

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _is_code_fragment(t: str) -> bool:
    """A modelica/C/SQL code line mistaken for a heading (no CJK, has an
    assignment/operator or trailing semicolon, no numbering token)."""
    if _CJK_RE.search(t) or len(t) > 40:
        return False
    if _GENERIC_NUMBERING_RE.match(t):
        return False
    return ("=" in t or t.endswith((";", "；"))
            and re.search(r"[A-Za-z_]", t) is not None)



def is_chap_family_title(title: str) -> bool:
    """True when *title* opens with a 第X章/篇/卷 family token."""
    return bool(re.match(
        r"第\s*[一二三四五六七八九十百千\d]+\s*[篇章节部编卷]", (title or "").strip()))

# ── Confidence weights ─────────────────────────────────────────
# Ordered so the fusion picks the most reliable signal.  TOC is the
# document's own description of its structure (ground truth), so it outranks
# the numbering heuristic when the two disagree.
CONF_TOC = 0.95
CONF_NUMBERING = 0.90
CONF_PATTERN = 0.85
CONF_CONSISTENCY = 0.70
CONF_VLM = 0.60

# NOTE: these constants are kept for the import surface (tests import them);
# at runtime every value is read from the TOC rule pack at call time so a
# retoc override takes effect (toc_rules, docs/toc-self-learning-loop.md).
# post_processing/test_toc_rules.py pins constants == default pack.

# ── Dataclasses ────────────────────────────────────────────────


@dataclass
class LevelSignal:
    """A single rule-based signal for a title's level."""

    source: str        # "toc" / "numbering" / "pattern" / "consistency"
    level: int         # the level this signal suggests (-1 = demote to text)
    confidence: float  # 0.0 - 1.0
    detail: str = ""   # human-readable detail (e.g. "depth=3")


@dataclass
class LevelDecision:
    """The final level decision for one title node."""

    block_index: int
    title: str
    vlm_level: int
    final_level: int
    signals: list      # list[LevelSignal]
    corrected: bool
    reason: str


# ── Signal extractors ──────────────────────────────────────────


def extract_numbering_signal(title: str, level_model: dict | None) -> Optional[LevelSignal]:
    """S1: numbering depth → absolute level, anchored to the level model.

    Only numbered titles produce a signal.  The depth is resolved through
    :func:`resolve_toc_level` (the single source of truth shared with the
    TOC-extraction path) so flat GB-standard chapters ("1 范围") anchor at
    level 1 and dotted "N.N.N" anchor at level 3, etc.
    """
    numbering, depth = _parse_numbering(title)
    if not numbering or depth < 1:
        # R46: 第X章/篇 family — _parse_numbering skips 第-prefixed tokens
        # when the ② chap-parse switch is off (its numbering string feeds
        # dot-continuity checks elsewhere).  For the S1 signal ALONE we
        # parse 第X章/篇/卷 locally: without it, 章 9-18 body headings in
        # 74324 get no numbering signal at all and keep a stuck draft level.
        chap = (re.match(r"第\s*([一二三四五六七八九十百千\d]+)\s*[篇章节部编卷]", title)
                if _R46_S1_CHAP_SIGNAL else None)
        if chap and chap.group(1).isdigit():
            numbering, depth = chap.group(1), 1
        else:
            return None
    level = resolve_toc_level(title, level_model)
    return LevelSignal(
        "numbering", level, get_rule("signals.confidence.numbering"), f"depth={depth}"
    )


def extract_toc_signal(
    title: str,
    toc_level_map: dict,
    node_page: int | None,
    canonical_pages: dict,
) -> Optional[LevelSignal]:
    """S2: TOC-inferred depth → absolute level.

    A back-matter duplicate (same title as a TOC entry but on a page far from
    the entry's real body page) yields no signal, so it keeps its VLM level
    instead of being wrongly promoted to top level.
    """
    norm = _normalize_title(title)
    if norm not in toc_level_map:
        return None
    canonical_page = canonical_pages.get(norm)
    if (
        canonical_page is not None
        and node_page is not None
        and abs(node_page - canonical_page) > get_rule("alignment.back_matter_page_tolerance")
    ):
        return None
    return LevelSignal("toc", toc_level_map[norm], get_rule("signals.confidence.toc"))


def extract_pattern_signal(title: str) -> Optional[LevelSignal]:
    """S3: text pattern → level (appendix / back-matter / standard number)."""
    t = title.strip()
    if not t:
        return None
    conf_pattern = get_rule("signals.confidence.pattern")
    # Appendix headings ("附 录 A", "附录B") are top-level sections.
    if get_regex("signals.pattern.appendix_re").match(t):
        return LevelSignal("pattern", 1, conf_pattern, "appendix")
    # Canonical back-matter sections are top-level.
    if t in get_set("signals.pattern.back_matter_titles"):
        return LevelSignal("pattern", 1, conf_pattern, "back_matter")
    # A bare standard number ("Q/GDW 11651.1") is metadata, not a heading.
    if _is_standard_number(t):
        return LevelSignal("pattern", -1, get_rule("signals.confidence.demote"), "demote_to_text")
    return None


def _is_standard_number(t: str) -> bool:
    """Whether *t* is ONLY a standard number (e.g. ``Q/GDW 11651.1``).

    Requires the whole string to be letters + optional slash + digits, so a
    real heading that merely *starts* with a standard number is not matched.
    """
    return bool(get_regex("signals.pattern.standard_number_re").match(t))


# ── M2 signal extractors: S6 bookmarks / S7 geometry ─────────────


def build_bookmark_level_map(bookmarks: list | None) -> dict:
    """Normalised title → outline level, from raw ``raw_data["bookmarks"]``.

    Each entry is ``{"title", "page", "level"}`` (persisted by the inference
    stage from the PDF outline).  The first occurrence of a duplicated title
    wins, and levels are clamped to >= 1.
    """
    level_map: dict[str, int] = {}
    for entry in bookmarks or []:
        if not isinstance(entry, dict):
            continue
        title = str(entry.get("title") or "").strip()
        if not title:
            continue
        try:
            level = int(entry.get("level", 0))
        except (TypeError, ValueError):
            continue
        if level < 1:
            continue
        norm = _normalize_title(title)
        if norm and norm not in level_map:
            level_map[norm] = level
    return level_map


def extract_bookmark_signal(title: str, bookmark_level_map: dict) -> Optional[LevelSignal]:
    """S6: PDF outline entry for *title* → its outline level.

    Disabled by default (``signals.bookmarks.enabled``); returns None when
    off or when the outline does not mention the title.
    """
    if not get_rule("signals.bookmarks.enabled") or not bookmark_level_map:
        return None
    level = bookmark_level_map.get(_normalize_title(title))
    if level is None:
        return None
    return LevelSignal("bookmark", level, get_rule("signals.confidence.bookmarks"), "outline")


def _title_block_height(node: dict) -> float | None:
    """Tallest rendered line of a text node (its blocks' bbox height).

    A proxy for the title's font size: bigger height -> shallower level.
    Bboxes are in source coordinates (label_normalization ``bbox_scale=
    source``), so heights are comparable across the whole document when the
    page size is stable, which is the normal case.
    """
    best: float | None = None
    for loc in node.get("location") or []:
        bbox = loc.get("bbox") if isinstance(loc, dict) else None
        if not isinstance(bbox, (list, tuple)) or len(bbox) < 4:
            continue
        try:
            height = float(bbox[3]) - float(bbox[1])
        except (TypeError, ValueError):
            continue
        if height > 0 and (best is None or height > best):
            best = height
    return best


def build_geometry_level_map(heights: list[float]) -> dict[float, int]:
    """Distinct title heights → level, biggest font at the shallowest level.

    Heights are clustered with a 15% relative tolerance (same cluster ==
    same rendered style) and clusters ranked by descending size.  Pure
    function of the input list; deterministic.
    """
    unique = sorted({round(h, 4) for h in heights if h and h > 0}, reverse=True)
    level_map: dict[float, int] = {}
    level = 0
    ref: float | None = None
    for h in unique:
        if ref is None or h < ref * 0.85:
            level += 1
            ref = h
        level_map[h] = level
    return level_map


def extract_geometry_signal(height: float | None, geometry_level_map: dict) -> Optional[LevelSignal]:
    """S7: title-block height rank → level.  Disabled by default."""
    if not get_rule("signals.geometry.enabled") or not geometry_level_map or height is None:
        return None
    level = geometry_level_map.get(round(height, 4))
    if level is None:
        return None
    return LevelSignal("geometry", level, get_rule("signals.confidence.geometry"), f"h={height:.2f}")


# ── Signal fusion ──────────────────────────────────────────────


def fuse_signals(signals: list[LevelSignal], vlm_level: int) -> LevelDecision:
    """Fuse the available signals into a single level decision.

    The highest-confidence signal wins.  When several signals agree on the
    winning level the decision is noted as multi-signal-confirmed (a useful
    VLM-accuracy metric).  With no signals the VLM draft is kept unchanged.

    ``toc`` and ``numbering`` are NOT independent confirmations of each
    other: a TOC entry's level is itself usually derived from the same
    numbering heuristics, so their agreement is not counted as
    multi-signal-confirmed (it would inflate the VLM-accuracy metric).
    """
    if not signals:
        return LevelDecision(
            block_index=-1, title="", vlm_level=vlm_level,
            final_level=vlm_level, signals=[], corrected=False,
            reason="no signals (kept VLM level)",
        )
    ordered = sorted(signals, key=lambda s: s.confidence, reverse=True)
    best = ordered[0]
    agreeing = [s for s in ordered if s.level == best.level]
    if best.source == "toc":
        agreeing = [s for s in agreeing if s.source != "numbering"]
    elif best.source == "numbering":
        agreeing = [s for s in agreeing if s.source != "toc"]
    final_level = best.level
    corrected = final_level != vlm_level
    reason = f"{best.source} (confidence {best.confidence:.2f})"
    if best.detail:
        reason += f" [{best.detail}]"
    if len(agreeing) > 1:
        others = ", ".join(s.source for s in agreeing[1:])
        reason += f", confirmed by {others}"
    return LevelDecision(
        block_index=-1, title="", vlm_level=vlm_level,
        final_level=final_level, signals=ordered,
        corrected=corrected, reason=reason,
    )



# ── Orchestrator ───────────────────────────────────────────────


def validate_title_levels(
    tree: dict,
    toc_level_map: dict,
    canonical_pages: dict,
    level_model: dict | None,
    bookmarks: list | None = None,
) -> tuple[dict, list[LevelDecision]]:
    """Validate and remediate every title node's level in the tree.

    Walks the tree in document (DFS) order.  For each text-title node it
    extracts the S1/S2/S3 signals, fuses them, and overrides the VLM level
    when a signal wins.  Nodes with no deterministic signal fall back to S4
    (preserve the VLM's relative offset from the nearest corrected ancestor).

    The M2 signals S6/S7 are consulted only when their rule-pack switches are
    on; in the default pack they contribute nothing and the fusion reduces
    exactly to the M1 behaviour.

    Args:
        tree: The document tree (root node), mutated in place.
        toc_level_map: normalized title → TOC depth (from ``_build_toc_level_map``).
        canonical_pages: normalized title → canonical body page
            (from ``_build_toc_canonical_pages``).
        level_model: TOC level model (from ``build_toc_level_model``), or None.
        bookmarks: optional ``raw_data["bookmarks"]`` outline entries for S6.

    Returns:
        ``(tree, decisions)`` — the (mutated) tree and one LevelDecision per
        title node, in document order.
    """
    decisions: list[LevelDecision] = []

    bookmark_level_map = (
        build_bookmark_level_map(bookmarks) if get_rule("signals.bookmarks.enabled") else {}
    )
    geometry_level_map: dict[float, int] = {}
    if get_rule("signals.geometry.enabled"):
        heights: list[float] = []

        def collect_heights(node: dict) -> None:
            if node.get("type") == "text" and node.get("title"):
                h = _title_block_height(node)
                if h is not None:
                    heights.append(h)
            for child in node.get("children", []):
                collect_heights(child)

        collect_heights(tree)
        geometry_level_map = build_geometry_level_map(heights)

    def walk(node: dict, inherited_depth: int = 0, inherited_vlm_level: int = 0) -> None:
        if node.get("type") == "text" and node.get("title"):
            vlm_level = node.get("level", -1)
            loc = node.get("location") or []
            node_page = loc[0].get("page") if loc else None

            # S1 / S2 / S3 — deterministic signals from the title text.
            signals: list[LevelSignal] = []
            s = extract_numbering_signal(node["title"], level_model)
            if s:
                signals.append(s)
            s = extract_toc_signal(node["title"], toc_level_map, node_page, canonical_pages)
            # R46: S2 draft depth loses to a model-confirmed 第X章/篇 S1.
            # R49: same for dotted "N.N" tokens when S1/S2 disagree.
            _s1 = signals[-1] if signals else None
            if (s and _s1 is not None and _s1.source == "numbering"
                    and s.level != _s1.level
                    and ((_R46_CHAP_HEAD_S2_SUPPRESS and
                          is_chap_family_title(node["title"]))
                         or (_R49_DOTTED_S1_WINS and
                             is_dotted_numbering(node["title"])))):
                s = None
            if s:
                signals.append(s)
            s = extract_pattern_signal(node["title"])
            if s:
                signals.append(s)
            # R47: code-fragment floor — a draft-1 modelica/C code line
            # gets raised to level 2 so it stops interrupting the rebalance
            # stack at depth 1 (keeps its title: 74324's gold counts these
            # fragments as expected titles).
            if (_R47_CODE_FLOOR and not signals
                    and 0 < vlm_level < _R47_CODE_FLOOR_LEVEL
                    and _is_code_fragment(node["title"])):
                signals.append(LevelSignal(
                    "pattern", _R47_CODE_FLOOR_LEVEL,
                    get_rule("signals.confidence.pattern"), "code_floor"))
            # M2 signals — no-ops unless their pack switches are on.
            s = extract_bookmark_signal(node["title"], bookmark_level_map)
            if s:
                signals.append(s)
            s = extract_geometry_signal(_title_block_height(node), geometry_level_map)
            if s:
                signals.append(s)

            decision = fuse_signals(signals, vlm_level)
            block_index = node.get("block_index") or []
            decision.block_index = block_index[0] if block_index else -1
            decision.title = node["title"]

            # S4 — no deterministic signal: preserve the VLM's relative offset
            # from the nearest corrected ancestor (previous behaviour).
            if not signals and inherited_depth > 0 and vlm_level > 0:
                delta = vlm_level - inherited_vlm_level
                corrected = inherited_depth + max(delta, 1)
                final_level = max(corrected, inherited_depth + 1)
                decision = LevelDecision(
                    block_index=decision.block_index,
                    title=node["title"],
                    vlm_level=vlm_level,
                    final_level=final_level,
                    signals=[],
                    corrected=final_level != vlm_level,
                    reason=f"consistency (offset from ancestor at depth {inherited_depth})",
                )

            decisions.append(decision)

            # Apply the decision.  A demote signal (final_level < 0) means the
            # "title" is metadata text (e.g. a bare standard number), not a
            # heading: merge the heading text into the node's content and
            # strip its title so every downstream pass (rebalance_tree, TOC
            # promotion, rendering) treats it as plain body text.
            if decision.final_level < 0:
                head = node["title"]
                body = node.get("content", "")
                node["content"] = f"{head}<|txt_split|>{body}" if body else head
                node["title"] = ""
                node["level"] = -1
            elif decision.corrected and decision.final_level > 0:
                node["level"] = decision.final_level

            # Update the inherited context for descendants.
            if decision.final_level > 0:
                inherited_depth = decision.final_level
                inherited_vlm_level = vlm_level if vlm_level > 0 else decision.final_level

        for child in node.get("children", []):
            walk(child, inherited_depth, inherited_vlm_level)

    walk(tree)
    return tree, decisions


# ── Correction log ─────────────────────────────────────────────


def write_correction_log(decisions: list[LevelDecision], path: str) -> None:
    """Write the per-title level decisions to a JSON log.

    The log is the primary artifact for VLM-accuracy measurement: it records
    every title, the VLM draft, the rule-based decision, the signals that
    drove it, and whether the VLM was corrected.
    """
    if not decisions:
        return
    corrected = [d for d in decisions if d.corrected]
    log = {
        "total_titles": len(decisions),
        "corrected": len(corrected),
        "correction_rate": round(len(corrected) / len(decisions), 4),
        "decisions": [asdict(d) for d in decisions],
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(log, f, ensure_ascii=False, indent=2)


def summarize_corrections(decisions: list[LevelDecision]) -> dict:
    """Aggregate the decisions into a compact VLM-accuracy summary.

    Returns a dict with the total/corrected counts, the correction rate, and
    a per-signal breakdown of how often each signal source drove a correction.
    """
    if not decisions:
        return {"total_titles": 0, "corrected": 0, "correction_rate": 0.0, "by_signal": {}}
    corrected = [d for d in decisions if d.corrected]
    by_signal: dict[str, int] = {}
    for d in corrected:
        key = d.signals[0].source if d.signals else "consistency"
        by_signal[key] = by_signal.get(key, 0) + 1
    return {
        "total_titles": len(decisions),
        "corrected": len(corrected),
        "correction_rate": round(len(corrected) / len(decisions), 4),
        "by_signal": by_signal,
    }



def write_correction_log_dicts(decisions: list[dict], path: str) -> None:
    """Write pre-serialized (dict) level decisions to a JSON log.

    This is the dict-twin of :func:`write_correction_log` for callers that
    already hold the decisions as plain dicts (e.g. the CLI, which reads them
    back out of the JSON-serializable output of ``build_tree_from_raw``).
    """
    if not decisions:
        return
    corrected = [d for d in decisions if d.get("corrected")]
    log = {
        "total_titles": len(decisions),
        "corrected": len(corrected),
        "correction_rate": round(len(corrected) / len(decisions), 4),
        "decisions": decisions,
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(log, f, ensure_ascii=False, indent=2)

