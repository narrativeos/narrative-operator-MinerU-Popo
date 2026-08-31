#!/usr/bin/env python3
"""Extract ordered lists from leaf-level text node content.

In multi-level document trees, the deepest text nodes (those that cannot be
further split into sub-headings) often contain ordered lists written inline
in the content field.  The list items are consecutive segments that start
with a sequential number (1, 2, 3 ...).

This module detects those runs and attaches them to the owning text node as a
structured ordered_lists field, without modifying the original content.

Design notes
------------
* Segments carry a leading > prefix on every line except the first (an
  OCR/layout artifact).  We strip a leading > before matching.
* GB-standard clause numbers look like 4 0 24 (i.e. 4.0.24 with spaces).
  They must NOT be treated as list items.  Because a clause number is
  followed by another digit, the list-item regex (number + space + non-digit)
  naturally rejects them.
* A run only counts as a list when it starts at 1 and has at least two
  strictly consecutive items (1, 2, 3 ...).

The extraction is pure and idempotent: it only adds the ordered_lists key and
never touches content.
"""

from __future__ import annotations

import re

# --- Patterns ---------------------------------------------------------------

# A list item: 1-2 digit number, whitespace, then a NON-digit character.
# The trailing non-digit is what distinguishes a real list item ("1 测量...")
# from a clause number ("4 0 24" -- the char after "4 " is a digit).
_LIST_ITEM_RE = re.compile(r"^(\d{1,2})\s+(\D.*)$")

# Segment separator used in the content field.
_SEG_SPLIT = "<|txt_split|>"

# Minimum number of consecutive items for a run to be considered a list.
_MIN_ITEMS = 2


# --- Segment helpers --------------------------------------------------------

def _clean_segment(segment: str) -> str:
    """Strip the leading > layout artifact and surrounding whitespace."""
    return segment.lstrip(">").strip()


def _parse_segments(content: str) -> list[str]:
    """Split a content field into cleaned, non-empty segments."""
    if not content:
        return []
    return [s for s in (_clean_segment(x) for x in content.split(_SEG_SPLIT)) if s]


def _match_list_item(segment: str):
    """Return (number, text) if segment is an ordered-list item, else None."""
    m = _LIST_ITEM_RE.match(segment)
    if not m:
        return None
    return int(m.group(1)), m.group(2).strip()


# --- List detection ---------------------------------------------------------

def _find_lists(segments: list[str]) -> list[dict]:
    """Find runs of consecutive numbered list items in segments.

    Returns a list of dicts, each describing one ordered list:

        {
            "items": [{"num": 1, "text": "..."}, ...],
            "segment_range": [start_idx, end_idx],  # inclusive, into segments
            "starts_at_one": bool,
        }

    A run qualifies when it has at least _MIN_ITEMS items whose numbers are
    strictly increasing by one (n, n+1, n+2 ...).
    """
    lists: list[dict] = []
    i = 0
    n = len(segments)
    while i < n:
        matched = _match_list_item(segments[i])
        if matched is None or matched[0] != 1:
            i += 1
            continue

        start = i
        num, text = matched
        items = [{"num": num, "text": text}]
        j = i + 1
        while j < n:
            nxt = _match_list_item(segments[j])
            if nxt is not None and nxt[0] == num + 1:
                num, text = nxt
                items.append({"num": num, "text": text})
                j += 1
            else:
                break

        if len(items) >= _MIN_ITEMS:
            lists.append({
                "items": items,
                "segment_range": [start, j - 1],
                "starts_at_one": items[0]["num"] == 1,
            })
        i = j
    return lists


def extract_ordered_lists_from_content(content: str) -> list[dict]:
    """Extract ordered lists from a single content string.

    Returns a list of ordered-list dicts (see _find_lists).  Empty list
    when no qualifying run is found.
    """
    return _find_lists(_parse_segments(content))


# --- Tree walk --------------------------------------------------------------

def extract_ordered_lists(tree: dict) -> dict:
    """Walk tree and attach ordered_lists to every text node that has one.

    Mutates tree in place and returns it.  Nodes without a qualifying list
    get ordered_lists = [] so downstream code can rely on the key existing.
    """
    def walk(node: dict) -> None:
        if node.get("type") == "text" and node.get("content"):
            node["ordered_lists"] = extract_ordered_lists_from_content(node["content"])
        for child in node.get("children", []):
            walk(child)

    walk(tree)
    return tree
