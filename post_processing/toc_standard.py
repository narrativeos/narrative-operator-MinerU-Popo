"""toc_standard.py — machine checks for the TOC quality standard.

Contract: docs/toc-standard.md §2 (structural invariants) and §4
(numbering typology). Where ``toc_structure.validate_structure`` checks the
``popo.structure`` document as a file, this module checks a *title sequence*
— the same shape ``toc_eval.score.extract_title_sequence`` emits and the
gold ``expected.json`` files store — so the four gold cases can be
re-validated directly and the checks ride along in every gold replay.

Hard invariants (the standard's MUSTs; any violation is an error):

- every entry carries a non-empty title, page furniture and the
  ``Default Title`` sentinel never reach a tree sequence (R13 contract);
- every level is a positive int and the used levels are dense: a tree that
  reaches depth L has at least one node at every level 1..L (all four gold
  books satisfy this; Weihai shizhi reaches 13);
- node ids, when present, are unique (A2 of the metadata schema).

The rest is calibrated reporting, never gating: level distribution,
``structure_metrics`` (jump semantics shared with the scorer), the
family x level map behind the numbering typology, and sibling numbering
monotonicity under the reconstructed parent. The reconstruction walks the
preorder sequence by level, so level jumps (legitimate in a zhì 大事记)
make the parent approximation coarse; the metric is report-only by design.

Pure functions only: no import-time side effects, no pack access, stdlib.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from toc_structure import structure_metrics

__all__ = [
    "TITLE_FAMILIES",
    "classify_family",
    "level_report",
    "numbering_report",
    "sequence_number",
    "validate_entries",
]

_CN = "一二三四五六七八九十百零〇两"
_SENTINELS = {"", "Default Title"}

# Ordered pattern families; first match wins, so more specific shapes come
# first (第X节 before 第X? is implicit in the suffix). Explicit and static so
# classification is deterministic and greppable (确定性优先).
TITLE_FAMILIES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("year", re.compile(rf"^\d{{4}}\s*(?:年|[.\-])")),
    ("part_pian", re.compile(rf"^第\s*[{_CN}\d]+\s*篇")),
    ("part_bu", re.compile(rf"^第\s*[{_CN}\d]+\s*部")),
    ("bian", re.compile(rf"^第\s*[{_CN}\d]+\s*编")),
    ("zhang", re.compile(rf"^第\s*[{_CN}\d]+\s*章")),
    ("jie_x", re.compile(rf"^第\s*[{_CN}\d]+\s*节")),
    ("tiao", re.compile(rf"^第\s*[{_CN}\d]+\s*条")),
    ("numeric", re.compile(r"^\d+(?:\.\d+)+")),
    ("num_dot", re.compile(r"^\d+\s*[.、]")),
    ("cn_dun", re.compile(rf"^[{_CN}]+\s*、")),
    ("cn_paren", re.compile(rf"^[（(]\s*[{_CN}]+\s*[)）]")),
    ("num_paren", re.compile(r"^[（(]\s*\d+\s*[)）]")),
    ("backmatter", re.compile(r"^(?:序|前言|后记|跋|附录|索引|凡例|编后记|出版说明|内容简介|版权)")),
    ("named", re.compile(r"^(?:目录|总目录|大事记|概述|专记|特载)")),
)
_FAMILY_NAMES = tuple(name for name, _ in TITLE_FAMILIES) + ("plain",)

_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _squash(title: str) -> str:
    """Titles are OCR-shaped: drop every space before matching."""
    return re.sub(r"\s+", "", str(title))


def classify_family(title: str) -> str:
    """Numbering family of one title; one of ``_FAMILY_NAMES``."""
    squashed = _squash(title)
    for name, rx in TITLE_FAMILIES:
        if rx.match(squashed):
            return name
    return "plain"


def _cn_to_int(token: str) -> Optional[int]:
    """Chinese/Arabic ordinal token (``三``, ``二十一``) to int; None if unsure."""
    if token.isdigit():
        return int(token)
    if "百" in token or any(ch not in _DIGITS for ch in token):
        return None
    if "十" in token:
        head, _, tail = token.partition("十")
        tens = _DIGITS.get(head, 1) if head else 1
        ones = _DIGITS.get(tail, 0) if tail else 0
        return tens * 10 + ones
    return _DIGITS.get(token)


def sequence_number(title: str, family: str | None = None) -> Optional[tuple[int, ...]]:
    """Sequence position a title asserts, as a comparable tuple; None if none.

    Families that number their siblings carry a number (``第三编`` → ``(3,)``,
    ``1.2.3`` → ``(1, 2, 3)``, ``1949年`` → ``(1949,)``); ``plain`` /
    ``backmatter`` / ``named`` carry none and take part in no ordering check.
    """
    squashed = _squash(title)
    family = family or classify_family(squashed)
    if family == "plain":
        return None
    m = re.match(rf"^第([{_CN}\d]+)", squashed)
    if family in ("part_pian", "part_bu", "bian", "zhang", "jie_x", "tiao") and m:
        n = _cn_to_int(m.group(1))
        return None if n is None else (n,)
    if family == "year":
        m = re.match(r"^(\d{4})", squashed)
        return None if m is None else (int(m.group(1)),)
    if family == "numeric":
        m = re.match(r"^((?:\d+\.?)+)", squashed)
        return None if m is None else tuple(int(p) for p in m.group(1).rstrip(".").split("."))
    if family in ("num_dot", "cn_dun", "cn_paren", "num_paren"):
        m = re.match(rf"^[（(]?([{_CN}\d]+)", squashed)
        if m is None:
            return None
        n = _cn_to_int(m.group(1))
        return None if n is None else (n,)
    return None


def level_report(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Level distribution, used levels and density of a title sequence."""
    levels = [e["level"] for e in entries if isinstance(e.get("level"), int)]
    used = sorted(set(levels))
    return {
        "dist": {lv: levels.count(lv) for lv in used},
        "used_levels": used,
        "dense": used == list(range(1, used[-1] + 1)) if used else True,
    }


def _parents(entries: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
    """Ancestor key per entry: true ``parent_id`` when the sequence carries
    it (the ``popo.structure`` node form), else the preorder level walk.

    The level walk is approximate by design where the sequence jumps
    levels; see the module docstring.
    """
    if all("parent_id" in entry for entry in entries):
        return [entry["parent_id"] for entry in entries]
    stack: list[tuple[int, int]] = []  # (index, level)
    parents: list[tuple[Any, ...]] = []
    for i, entry in enumerate(entries):
        level = entry.get("level")
        if not isinstance(level, int):
            parents.append(tuple(idx for idx, _ in stack))
            continue
        while stack and stack[-1][1] >= level:
            stack.pop()
        parents.append(tuple(idx for idx, _ in stack))
        stack.append((i, level))
    return parents


# Which families take part in the monotonicity check: every family under
# true parents; in the flat approximation only the unambiguous ordinals
# (numbered parts/chapters of a zhì or textbook and chronological years),
# because restart-style families (1.x lists, 一、/（一） items) legitimately
# restart under siblings the level walk cannot always separate.
_ORDINAL_FAMILIES = frozenset({"year", "part_pian", "part_bu", "bian", "zhang", "jie_x", "tiao"})


def numbering_report(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Sibling numbering monotonicity under the reconstructed parent.

    Two entries share a check-group when they have the same parent, level
    and family; within a group the asserted sequence numbers must strictly
    increase. Resets under a *new* parent are legal and not counted. The
    mode is reported so a flat-corpus number and a structure-corpus number
    are never read as the same measure.
    """
    structural = bool(entries) and all("parent_id" in entry for entry in entries)
    families = _FAMILY_NAMES if structural else _ORDINAL_FAMILIES
    parents = _parents(entries)
    groups: dict[tuple[Any, ...], list[tuple[int, tuple[int, ...]]]] = {}
    for i, entry in enumerate(entries):
        title = str(entry.get("title") or "")
        family = classify_family(title)
        if family not in families:
            continue
        number = sequence_number(title, family)
        if number is None:
            continue
        groups.setdefault((parents[i], entry.get("level"), family), []).append((i, number))
    checked = 0
    violations: list[dict[str, Any]] = []
    for key, items in groups.items():
        best: Optional[tuple[int, ...]] = None
        for i, number in items:
            if best is not None:
                checked += 1
                if number <= best:
                    violations.append({
                        "index": i,
                        "title": str(entries[i].get("title") or ""),
                        "node_id": entries[i].get("node_id"),
                        "family": key[2],
                        "level": key[1],
                    })
            if best is None or number > best:
                best = number
    return {"mode": "structure" if structural else "flat", "checked": checked,
            "violations": violations}


def family_level_map(entries: list[dict[str, Any]]) -> dict[str, dict[int, int]]:
    """family -> {level: count}: the raw material behind the typology."""
    mapping: dict[str, dict[int, int]] = {}
    for entry in entries:
        family = classify_family(str(entry.get("title") or ""))
        level = entry.get("level")
        if isinstance(level, int):
            levels = mapping.setdefault(family, {})
            levels[level] = levels.get(level, 0) + 1
    return {family: dict(sorted(levels.items())) for family, levels in sorted(mapping.items())}


def validate_entries(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Run the standard against one title sequence.

    ``errors`` lists hard-invariant violations ([] means the sequence is
    conformant); the rest of the report is the calibrated observation the
    quality standard is stated against.
    """
    errors: list[str] = []
    seen_ids: set[str] = set()
    for i, entry in enumerate(entries):
        title = str(entry.get("title") or "").strip()
        if title in _SENTINELS:
            errors.append(f"entries[{i}]: empty or sentinel title {title!r}")
        level = entry.get("level")
        if not isinstance(level, int) or level < 1:
            errors.append(f"entries[{i}]: level must be a positive int, got {level!r}")
        node_id = entry.get("node_id")
        if node_id is not None:
            if not isinstance(node_id, str) or not node_id:
                errors.append(f"entries[{i}]: node_id present but not a non-empty string")
            elif node_id in seen_ids:
                errors.append(f"entries[{i}]: node_id {node_id!r} duplicated")
            else:
                seen_ids.add(node_id)

    levels = level_report(entries)
    if entries and not levels["dense"]:
        missing = sorted(set(range(1, levels["used_levels"][-1] + 1)) - set(levels["used_levels"]))
        errors.append(f"levels not dense: {missing} never appear though the tree reaches depth {levels['used_levels'][-1]}")

    return {
        "ok": not errors,
        "errors": errors,
        "titles": len(entries),
        "levels": levels,
        "metrics": structure_metrics(entries),
        "families": family_level_map(entries),
        "numbering": numbering_report(entries),
    }
