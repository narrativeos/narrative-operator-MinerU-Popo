"""Render a Popo document tree to a Markdown string.

The document tree (see ``post_processing/get_json_tree.py``) is the single
source of truth: every node carries ``type``, ``title``, ``level`` and
``content``.  This module walks the tree and emits Markdown:

* ``text`` nodes with ``1 <= level <= 6`` and a real title become ATX
  headings (``#`` * level); their ``content`` is rendered as paragraphs.
* ``content`` paragraphs are split on ``<|txt_split|>``; ``<|txt_contd|>``
  marks a continuation of the same paragraph and is removed.
* ``table`` nodes embed their ``content`` (an HTML table) verbatim —
  Markdown allows inline HTML.
* ``image`` nodes render as ``![alt](img_path)`` when ``img_path`` is set,
  otherwise fall back to an italic caption when a title exists.
* ``page_number`` / ``header`` / ``footer`` / ``page_footnote`` nodes are
  layout noise and are skipped.
"""

from typing import Any, Dict, List

# Separators used inside text node content (see get_json_tree.py).
_SPLIT = "<|txt_split|>"
_CONTD = "<|txt_contd|>"

# Node types that never appear in the rendered document body.
_SKIP_TYPES = {"page_number", "header", "footer", "page_footnote"}

# Titles that are placeholders, not real headings/captions.
_NON_REAL_TITLES = {"", "Default Title"}


def _is_real_title(title: Any) -> bool:
    return (title or "").strip() not in _NON_REAL_TITLES


def _heading_level(node: Dict[str, Any]) -> int:
    """Return the ATX heading level (1-6) for a node, or 0 if not a heading."""
    level = node.get("level", -1)
    try:
        level = int(level)
    except (TypeError, ValueError):
        return 0
    if 1 <= level <= 6:
        return level
    return 0


def _content_to_paragraphs(content: Any) -> List[str]:
    """Split node content into clean Markdown paragraphs."""
    if not content or content == "None":
        return []
    paragraphs: List[str] = []
    for seg in str(content).split(_SPLIT):
        seg = seg.replace(_CONTD, "").strip()
        if seg:
            paragraphs.append(seg)
    return paragraphs


def _render_node(node: Dict[str, Any], lines: List[str]) -> None:
    ntype = node.get("type", "")
    if ntype in _SKIP_TYPES:
        return

    title = (node.get("title") or "").strip()
    level = _heading_level(node)

    if ntype == "text" and level and _is_real_title(title):
        lines.append("#" * level + " " + title)
        lines.append("")

    if ntype == "table":
        if _is_real_title(title):
            lines.append(f"**{title}**")
            lines.append("")
        content = (node.get("content") or "").strip()
        if content:
            lines.append(content)
            lines.append("")
        for child in node.get("children", []):
            _render_node(child, lines)
        return

    if ntype == "image":
        img_path = (node.get("img_path") or "").strip()
        if img_path:
            alt = title if _is_real_title(title) else ""
            lines.append(f"![{alt}]({img_path})")
            lines.append("")
        elif _is_real_title(title):
            lines.append(f"*{title}*")
            lines.append("")
        for child in node.get("children", []):
            _render_node(child, lines)
        return

    # text / aside_text / anything else: render content paragraphs.
    for para in _content_to_paragraphs(node.get("content")):
        lines.append(para)
        lines.append("")

    for child in node.get("children", []):
        _render_node(child, lines)


def tree_to_markdown(tree: Dict[str, Any]) -> str:
    """Render a document tree dict to a Markdown string.

    Args:
        tree: The root node of the document tree (``{"type": "root", ...}``).

    Returns:
        Markdown text ending with a single trailing newline (empty string
        when the tree is empty or ``None``).
    """
    if not isinstance(tree, dict):
        return ""
    lines: List[str] = []
    _render_node(tree, lines)

    # Collapse runs of blank lines down to a single blank line.
    out: List[str] = []
    blank_run = 0
    for line in lines:
        if line == "":
            blank_run += 1
            if blank_run == 1:
                out.append(line)
        else:
            blank_run = 0
            out.append(line)
    text = "\n".join(out).strip()
    return text + "\n" if text else ""

