"""Render a Popo document tree to an EPUB 3 archive (stdlib only).

The document tree (see ``post_processing/get_json_tree.py``) is walked with
the same rules as ``markdown_builder``: heading nodes (``1 <= level <= 6``
with a real title) become headings, ``<|txt_split|>`` splits paragraphs,
table nodes embed their HTML verbatim, image nodes reference their
``img_path``, and layout-noise nodes are skipped.

The archive is a valid EPUB 3 package: ``mimetype`` (stored, first entry),
``META-INF/container.xml``, ``OEBPS/content.opf``, ``OEBPS/nav.xhtml`` plus
a ``toc.ncx`` for EPUB 2 readers, one XHTML file per level-1 section, and
every referenced image copied under ``OEBPS/images/`` — the EPUB is fully
self-contained and never touches the MinerU folder after building.

Two parts of the package readers look for first are built explicitly:

* **Cover** — ``OEBPS/cover.xhtml`` is the first spine item and the manifest
  carries an item with ``properties="cover-image"`` (plus the legacy
  ``<meta name="cover">``), so a reader shows a cover both as its first page
  and as its thumbnail.  Which image that is gets *judged*: an image the tree
  places on a page the TOC stage labeled ``cover``, or one that fills an
  unlabeled first page (a scanned cover), is used as is; anything smaller - a
  logo or a figure on page 1 - is not a cover, and the cover is then a title
  page generated from the document title (SVG, stdlib only).
* **Table of contents** — ``nav.xhtml`` is in the spine (``linear="no"``);
  a nav document that only sits in the manifest is invisible to many
  readers.  Both the EPUB 3 ``<nav>`` and the EPUB 2 ``navMap`` are nested
  by heading level instead of being flat lists, so the outline a reader
  shows mirrors the tree hierarchy.

Referenced images are resolved against ``images_root``: the artifact
directory when ``embed_images`` archived them there, otherwise the MinerU
document root.  Unresolvable references are skipped in the document and
reported in the returned stats, never fatal.
"""

import html
import re
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from api.services.markdown_builder import (
    _SKIP_TYPES,
    _content_to_paragraphs,
    _heading_level,
    _is_real_title,
)

# Image extension to media type (EPUB-registered types only).
_IMAGE_MEDIA_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
}

_XHTML_HEAD_TEMPLATE = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<!DOCTYPE html>\n'
    '<html xmlns="http://www.w3.org/1999/xhtml" '
    'xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="{lang}">\n'
    "<head>\n"
    '<meta charset="utf-8"/>\n'
    "<title>{title}</title>\n"
    "<style>\n"
    "body {{ margin: 1em; }}\n"
    "img {{ max-width: 100%; }}\n"
    "table {{ border-collapse: collapse; }}\n"
    "td, th {{ border: 1px solid #999; padding: 2px 6px; }}\n"
    "</style>\n"
    "</head>\n"
    "<body>\n"
)

# Full-page style for the cover document: no margins, image fills the page.
_COVER_HEAD_TEMPLATE = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<!DOCTYPE html>\n'
    '<html xmlns="http://www.w3.org/1999/xhtml" '
    'xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="{lang}">\n'
    "<head>\n"
    '<meta charset="utf-8"/>\n'
    "<title>{title}</title>\n"
    "<style>\n"
    "html, body {{ margin: 0; padding: 0; }}\n"
    "div.cover {{ margin: 0; text-align: center; }}\n"
    "img.cover {{ display: block; width: 100%; height: auto; }}\n"
    "</style>\n"
    "</head>\n"
    "<body>\n"
)

# --- cover -------------------------------------------------------------------

# The generated cover is a 3:4 title page; the geometry lives here so the
# wrapper, the rule and the baseline all agree on one canvas.
_COVER_WIDTH = 1200
_COVER_HEIGHT = 1600
_COVER_TITLE_SIZE = 68
_COVER_MAX_LINES = 8
_COVER_BG = "#f6f3ec"
_COVER_INK = "#1b2733"
_COVER_ACCENT = "#1f3a5f"
_COVER_FONT = "Georgia, 'Songti SC', 'Noto Serif CJK SC', 'SimSun', serif"

# Ranges treated as CJK for both the language sniff and the text metrics.
_CJK_RANGES = (
    (0x2E80, 0x9FFF),
    (0x3000, 0x303F),
    (0xF900, 0xFAFF),
    (0xFF00, 0xFFEF),
    (0x20000, 0x2FA1F),
)

# Outline heading of the nav document, by package language (English / 中文).
_TOC_LABELS = {"en": "Table of Contents", "zh-CN": "\u76ee\u5f55"}


def _is_cjk(char: str) -> bool:
    code = ord(char)
    return any(low <= code <= high for low, high in _CJK_RANGES)


def _visible_text(items: List[Dict[str, Any]]) -> str:
    """Plain text of every rendered item (tags stripped) for text metrics."""
    chunks: List[str] = []
    for item in items:
        text = item.get("text")
        if not text:
            text = re.sub(r"<[^>]+>", " ", html.unescape(item.get("html") or ""))
        chunks.append(text)
    return " ".join(chunks)


def _detect_lang(items: List[Dict[str, Any]]) -> str:
    """``zh-CN`` when CJK characters dominate the rendered text, else ``en``.

    The language tag rides on every XHTML part and picks the wording of the
    outline heading; guessing it from the tree beats shipping a Chinese book
    tagged ``en`` (readers then set it in a Latin font).
    """
    letters = [c for c in _visible_text(items) if c.isalpha()]
    if not letters:
        return "en"
    cjk = sum(1 for c in letters if _is_cjk(c))
    return "zh-CN" if cjk * 2 >= len(letters) else "en"


def _text_width(text: str, font_size: int) -> float:
    """Rough advance width: fullwidth for CJK, ~0.55em for the rest."""
    return sum(font_size if _is_cjk(c) else font_size * 0.55 for c in text)


def _wrap_lines(text: str, font_size: int, width: int, max_lines: int) -> List[str]:
    """Greedy wrap for the cover: latin words stay whole, CJK wraps per char."""
    tokens: List[str] = []
    for word in str(text).split():
        tokens.extend(re.findall(r"[A-Za-z0-9][A-Za-z0-9'\u2019\-]*|.", word))
    lines: List[str] = []
    current = ""
    for token in tokens:
        joiner = "" if (_is_cjk(token[0]) or (current and _is_cjk(current[-1]))) else " "
        candidate = current + joiner + token
        if current and _text_width(candidate, font_size) > width:
            lines.append(current)
            current = token
        else:
            current = candidate
    if current:
        lines.append(current)
    lines = [line.strip() for line in lines if line.strip()]
    if len(lines) > max_lines:
        kept = lines[: max_lines - 1]
        remainder = "".join(lines[max_lines - 1:])
        while remainder and _text_width(remainder + "\u2026", font_size) > width:
            remainder = remainder[:-1]
        lines = kept + [remainder + "\u2026"]
    return lines or [str(text).strip()[:40]]


# How much of a page an image has to cover to pass as the document's cover:
# a cover-page image may share its page with a title or publisher line, while
# an unlabeled page 1 only counts when it is essentially a full-page scan.
_COVER_AREA_ON_COVER_PAGE = 0.35
_COVER_AREA_ON_FIRST_PAGE = 0.6


def _bbox_area(bbox: Any) -> float:
    """Normalized area a ``bbox`` covers on its page; 0.0 when unknowable.

    A ``bbox`` is ``[x0, y0, x1, y1]``.  An area above 1.0 means the
    coordinates are in pixels rather than page fractions, which tells us
    nothing about how much of the page the box fills, so it is reported as
    0.0 (unknown) instead of guessed at.
    """
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return 0.0
    try:
        width = max(0.0, float(bbox[2]) - float(bbox[0]))
        height = max(0.0, float(bbox[3]) - float(bbox[1]))
    except (TypeError, ValueError):
        return 0.0
    covered = width * height
    return covered if covered <= 1.0 else 0.0


def _pick_cover_image(
    items: List[Dict[str, Any]],
    images: Dict[str, Dict[str, Any]],
    page_types: Optional[Dict[Any, Any]] = None,
) -> str:
    """Pick the tree's own cover image, or ``""`` when there is nothing to use.

    Page types come from the TOC stage (``toc.page_types``, e.g.
    ``{"1": "cover"}``).  An image on a page the pipeline labeled ``cover``
    wins; with no such label the only candidate is a first page that is
    essentially one full-page image (a scanned cover).  Anything smaller - a
    logo or a chemical scheme on page 1 of an article - is deliberately not
    treated as a cover, because a wrong cover is worse than a generated title
    page.  Only images that actually resolved to a file can be picked.

    The tree alone rarely carries a cover-page image: the tree builder drops
    visual elements sitting on cover/toc/copyright pages
    (``add_special_elements``), which is why :func:`pick_cover_from_blocks`
    reads the same MinerU annotation off the inference blocks as well.
    """
    cover_pages = {
        str(page)
        for page, page_type in (page_types or {}).items()
        if str(page_type).strip().lower() == "cover"
    }
    candidates = [
        item
        for item in items
        if item["kind"] == "image" and item["src"] in images
    ]

    def on_cover_page(item: Dict[str, Any]) -> bool:
        return str(item.get("page")) in cover_pages

    on_labelled = [
        item
        for item in candidates
        if on_cover_page(item) and item.get("area", 0.0) >= _COVER_AREA_ON_COVER_PAGE
    ]
    if on_labelled:
        return max(on_labelled, key=lambda item: item.get("area", 0.0))["src"]

    on_first = [
        item
        for item in candidates
        if str(item.get("page")) == "1"
        and item.get("area", 0.0) >= _COVER_AREA_ON_FIRST_PAGE
    ]
    if on_first:
        return max(on_first, key=lambda item: item.get("area", 0.0))["src"]
    return ""


def pick_cover_from_blocks(
    blocks: Any,
    page_types: Optional[Dict[Any, Any]] = None,
) -> str:
    """Pick the cover image MinerU's page-type annotation points at.

    ``blocks`` is the inference output: a list of blocks, or the ``{"blocks":
    [...]}`` wrapper.  Each block carries the ``page_type`` of its page - that
    is MinerU's own page annotation, mapped onto the pipeline's types - plus
    ``img_path``, ``page`` and a normalized ``bbox``.  This is the one place
    the cover annotation still has an image attached to it, because the tree
    builder drops visual elements sitting on cover pages.

    Returns the tree-relative ``img_path`` of the largest image that sits on
    a cover page (the block's own or secondary ``page_type`` is ``cover``, or
    its page is labeled ``cover`` in ``toc.page_types``) and covers at least
    ``_COVER_AREA_ON_COVER_PAGE`` of that page; ``""`` when there is none.
    """
    if isinstance(blocks, dict):
        blocks = blocks.get("blocks") or []
    cover_pages = {
        str(page)
        for page, page_type in (page_types or {}).items()
        if str(page_type).strip().lower() == "cover"
    }

    labelled: List[tuple] = []
    for block in blocks or []:
        if not isinstance(block, dict):
            continue
        src = str(block.get("img_path") or "").strip()
        if not src:
            continue
        area = _bbox_area(block.get("bbox"))
        if area < _COVER_AREA_ON_COVER_PAGE:
            continue
        block_types = {
            str(block.get(key) or "").strip().lower()
            for key in ("page_type", "mineru_page_type_secondary")
        }
        if "cover" in block_types or str(block.get("page")) in cover_pages:
            labelled.append((area, src))
    if labelled:
        return max(labelled)[1]
    return ""


def _cover_svg(title: str) -> bytes:
    """Render the title page as a standalone SVG (no external references)."""
    title = (title or "Document").strip()
    lines = _wrap_lines(title, _COVER_TITLE_SIZE, _COVER_WIDTH - 200, _COVER_MAX_LINES)
    line_height = int(_COVER_TITLE_SIZE * 1.35)
    first_baseline = (
        _COVER_HEIGHT // 2 - (len(lines) - 1) * line_height // 2 + _COVER_TITLE_SIZE // 2
    )
    rule_y = max(120, first_baseline - _COVER_TITLE_SIZE - 46)
    texts = "\n".join(
        f'  <text x="{_COVER_WIDTH // 2}" y="{first_baseline + i * line_height}"'
        f' font-family="{_COVER_FONT}" font-size="{_COVER_TITLE_SIZE}"'
        f' fill="{_COVER_INK}" text-anchor="middle">{html.escape(line)}</text>'
        for i, line in enumerate(lines)
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{_COVER_WIDTH}"'
        f' height="{_COVER_HEIGHT}" viewBox="0 0 {_COVER_WIDTH} {_COVER_HEIGHT}">\n'
        f"  <title>{html.escape(title)}</title>\n"
        f'  <rect width="{_COVER_WIDTH}" height="{_COVER_HEIGHT}" fill="{_COVER_BG}"/>\n'
        f'  <rect x="0" y="0" width="{_COVER_WIDTH}" height="18" fill="{_COVER_ACCENT}"/>\n'
        f'  <rect x="0" y="{_COVER_HEIGHT - 18}" width="{_COVER_WIDTH}" height="18"'
        f' fill="{_COVER_ACCENT}"/>\n'
        f'  <rect x="{_COVER_WIDTH // 2 - 70}" y="{rule_y}" width="140" height="6"'
        f' fill="{_COVER_ACCENT}"/>\n'
        f"{texts}\n"
        "</svg>\n"
    ).encode("utf-8")


# --- table of contents -------------------------------------------------------


def _nest_entries(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Turn the flat heading list into a hierarchy keyed by heading level."""
    roots: List[Dict[str, Any]] = []
    stack: List[Dict[str, Any]] = []
    for entry in entries:
        node = {"entry": entry, "children": []}
        while stack and stack[-1]["entry"]["level"] >= entry["level"]:
            stack.pop()
        if stack:
            stack[-1]["children"].append(node)
        else:
            roots.append(node)
        stack.append(node)
    return roots


def _render_nav_list(nodes: List[Dict[str, Any]], depth: int = 1) -> str:
    """Nested ``<ol>`` list for the EPUB 3 nav document."""
    items: List[str] = []
    for node in nodes:
        entry = node["entry"]
        item = (
            f'<li class="lvl{entry["level"]}">'
            f'<a href="{quote(entry["file"])}#{entry["anchor"]}">'
            f'{html.escape(entry["text"])}</a>'
        )
        if node["children"]:
            item += "\n" + _render_nav_list(node["children"], depth + 1) + "\n"
        items.append(item + "</li>")
    return f'<ol class="depth-{depth}">\n' + "\n".join(items) + "\n</ol>"


def _nest_depth(nodes: List[Dict[str, Any]], depth: int = 1) -> int:
    """How many levels deep the nested outline actually goes."""
    return max(
        [_nest_depth(node["children"], depth + 1) if node["children"] else depth
         for node in nodes] or [depth]
    )


def _render_nav_map(nodes: List[Dict[str, Any]], counter: List[int], depth: int = 1) -> str:
    """Nested ``navMap`` for the EPUB 2 ncx; ``counter`` carries the playOrder."""
    indent = "    " + "  " * (depth - 1)
    parts: List[str] = []
    for node in nodes:
        entry = node["entry"]
        counter[0] += 1
        parts.append(
            f'{indent}<navPoint id="np{counter[0]}" playOrder="{counter[0]}">\n'
            f"{indent}  <navLabel><text>{html.escape(entry['text'])}</text></navLabel>\n"
            f'{indent}  <content src="{quote(entry["file"])}#{entry["anchor"]}"/>'
        )
        if node["children"]:
            parts.append(_render_nav_map(node["children"], counter, depth + 1))
        parts.append(f"{indent}</navPoint>")
    return "\n".join(parts)


def _page_and_area(node: Dict[str, Any]):
    """First page the node appears on and the largest normalized area it covers.

    ``location`` entries carry a normalized ``bbox`` (``[x0, y0, x1, y1]`` in
    page fractions) and a ``page``.  An area above 1.0 means the coordinates
    are not normalized, which tells us nothing about how much of the page the
    node fills, so it is reported as 0.0 (unknown) rather than guessed at.
    """
    page: Any = None
    area = 0.0
    for loc in node.get("location") or []:
        if not isinstance(loc, dict):
            continue
        if page is None and loc.get("page") is not None:
            page = loc["page"]
        bbox = loc.get("bbox")
        area = max(area, _bbox_area(bbox))
    return page, area


def _collect_flow(node: Dict[str, Any], items: List[Dict[str, Any]]) -> None:
    """Flatten one tree node into renderable flow items (same rules as markdown)."""
    ntype = node.get("type", "")
    if ntype in _SKIP_TYPES:
        return

    title = (node.get("title") or "").strip()
    level = _heading_level(node)

    if ntype == "text" and level and _is_real_title(title):
        items.append({"kind": "heading", "level": level, "text": title})

    if ntype == "table":
        if _is_real_title(title):
            items.append({"kind": "raw", "html": f"<p><strong>{html.escape(title)}</strong></p>"})
        content = (node.get("content") or "").strip()
        if content:
            items.append({"kind": "raw", "html": content})
        for child in node.get("children") or []:
            _collect_flow(child, items)
        return

    if ntype == "image":
        img_path = (node.get("img_path") or "").strip()
        if img_path:
            alt = title if _is_real_title(title) else ""
            # Page and covered area ride along for the cover judgement below;
            # the renderer ignores them.
            page, area = _page_and_area(node)
            items.append(
                {"kind": "image", "src": img_path, "alt": alt, "page": page, "area": area}
            )
        elif _is_real_title(title):
            items.append({"kind": "raw", "html": f"<p><em>{html.escape(title)}</em></p>"})
        for child in node.get("children") or []:
            _collect_flow(child, items)
        return

    # text / aside_text / anything else: render content paragraphs.
    for para in _content_to_paragraphs(node.get("content")):
        items.append({"kind": "para", "html": html.escape(para)})

    for child in node.get("children") or []:
        _collect_flow(child, items)


def _split_chapters(items: List[Dict[str, Any]], default_title: str) -> List[Dict[str, Any]]:
    """Split the flow at level-1 headings; each becomes one chapter file."""
    chapters: List[Dict[str, Any]] = []
    current: Dict[str, Any] = {"title": default_title, "items": []}
    for item in items:
        if item["kind"] == "heading" and item["level"] == 1:
            if current["items"]:
                chapters.append(current)
                current = {"title": item["text"], "items": []}
        current["items"].append(item)
    if current["items"] or not chapters:
        chapters.append(current)
    return chapters



def _render_chapter_body(
    items: List[Dict[str, Any]],
    anchor_start: int,
    image_srcs: Dict[str, str],
):
    """Render chapter flow items to XHTML body fragments.

    ``image_srcs`` maps a tree ``img_path`` to the in-EPUB path; images not
    in the map (missing on disk) are skipped.  Returns ``(body, next_anchor)``
    with heading anchors numbered from ``anchor_start`` in document order —
    the TOC walk in :func:`build_epub` mirrors this order exactly.
    """
    parts: List[str] = []
    anchor = anchor_start
    for item in items:
        kind = item["kind"]
        if kind == "heading":
            parts.append(
                f'<h{item["level"]} id="h{anchor}">{html.escape(item["text"])}</h{item["level"]}>'
            )
            anchor += 1
        elif kind == "para":
            parts.append(f"<p>{item['html']}</p>")
        elif kind == "raw":
            parts.append(item["html"])
        elif kind == "image":
            src = image_srcs.get(item["src"])
            if src:
                alt = html.escape(item.get("alt") or "")
                parts.append(f'<p><img src="{quote(src)}" alt="{alt}"/></p>')
    return "\n".join(parts), anchor


def _stage_one(
    rel: str,
    images_root: Optional[Path],
    images: Dict[str, Dict[str, Any]],
    images_missing: List[str],
) -> None:
    """Resolve one tree-relative image reference into the staged ``images``.

    Absolute or traversing references and unreadable/unknown formats are
    recorded in ``images_missing``, never fatal.
    """
    if rel in images or rel in images_missing:
        return
    src_file = None
    if images_root is not None:
        pure = Path(rel)
        if not pure.is_absolute() and ".." not in pure.parts:
            candidate = images_root / pure
            if candidate.is_file():
                src_file = candidate
    if src_file is None:
        images_missing.append(rel)
        return
    media_type = _IMAGE_MEDIA_TYPES.get(src_file.suffix.lower())
    if media_type is None:
        images_missing.append(rel)
        return
    images[rel] = {
        "id": f"img{len(images) + 1}",
        "file": f"images/{src_file.name}",
        "media_type": media_type,
        "data": src_file.read_bytes(),
    }


def _stage_images(
    items: List[Dict[str, Any]],
    images_root: Optional[Path],
) -> Dict[str, Any]:
    """Read every referenced image once; returns {images, images_missing}.

    ``images`` maps the tree ``img_path`` to ``{id, file, media_type, data}``.
    """
    images: Dict[str, Dict[str, Any]] = {}
    images_missing: List[str] = []
    for item in items:
        if item["kind"] != "image":
            continue
        _stage_one(item["src"], images_root, images, images_missing)
    return {"images": images, "images_missing": images_missing}


def build_epub(
    tree: Any,
    images_root: Optional[Path],
    out_path: Path,
    doc_id: str = "",
    title: Optional[str] = None,
    lang: Optional[str] = None,
    page_types: Optional[Dict[Any, Any]] = None,
    cover_src_hint: Optional[str] = None,
) -> Dict[str, Any]:
    """Build an EPUB 3 archive from a document tree.

    Args:
        tree: document tree root node (dict or list of nodes).
        images_root: directory that resolves the tree's relative ``img_path``
            references (artifact dir when embed_images archived them,
            otherwise the MinerU document root); None or missing files are
            recorded in ``images_missing``.
        out_path: where to write the ``.epub`` file.
        doc_id: document identifier (package id seed and title fallback).
        title: package title override; falls back to the first level-1
            heading, then to ``doc_id``, then to ``"Document"``.  The title
            is also what the generated cover shows.
        lang: document language tag for the XHTML packages; None sniffs it
            from the rendered text (``zh-CN`` for CJK, ``en`` otherwise).
        page_types: the TOC stage's page labels (``toc.page_types``, e.g.
            ``{"1": "cover"}``); the pages labeled ``cover`` decide whether the
            document ships a cover image of its own.
        cover_src_hint: cover image the caller judged from the inference blocks
            (:func:`pick_cover_from_blocks`), as a tree-relative ``img_path``.
            Cover-page images never reach the tree, so this is how MinerU's
            cover annotation still reaches the package.  An unusable hint
            falls back to the tree-based judgement.

    Returns:
        ``{"chapters": int, "toc_entries": int, "cover": str,
        "images_embedded": [...], "images_missing": [...]}`` where ``cover``
        is ``"generated"`` or the in-package path of the cover image used.
    """
    items: List[Dict[str, Any]] = []
    if isinstance(tree, dict):
        _collect_flow(tree, items)
    elif isinstance(tree, list):
        for node in tree:
            if isinstance(node, dict):
                _collect_flow(node, items)

    # The package title is the document title readers see on the cover: an
    # explicit override wins, then the first level-1 heading the tree
    # carries, then the identifier the task was submitted under.
    if not title:
        title = next(
            (
                item["text"]
                for item in items
                if item["kind"] == "heading" and item["level"] == 1
            ),
            "",
        )
    title = title or doc_id or "Document"
    lang = lang or _detect_lang(items)
    toc_label = _TOC_LABELS.get(lang, _TOC_LABELS["en"])

    chapters = _split_chapters(items, default_title=title)
    staged = _stage_images(items, images_root)
    images = staged["images"]
    image_srcs = {rel: info["file"] for rel, info in images.items()}

    # Cover judgement: the document's own cover image when it has one, the
    # generated title page otherwise.  An existing image is not copied twice -
    # its manifest item simply carries the cover-image property.  A cover-page
    # image judged from the inference blocks is not referenced by the tree at
    # all, so it is staged here just to be on the cover; failing to read it is
    # not a missing body image and is not reported as one.
    cover_src = ""
    if cover_src_hint:
        if cover_src_hint not in images:
            _stage_one(cover_src_hint, images_root, images, [])
        if cover_src_hint in images:
            cover_src = cover_src_hint
    if not cover_src:
        cover_src = _pick_cover_image(items, images, page_types)
    cover_image = images.get(cover_src)
    cover_file = cover_image["file"] if cover_image else "cover-image.svg"
    cover_id = cover_image["id"] if cover_image else "cover-image"

    # Render chapters, assigning heading anchors in document order; the TOC
    # entries below are collected in the exact same order so anchors line up.
    chapter_files: List[Dict[str, Any]] = []
    entries: List[Dict[str, Any]] = []
    anchor = 1
    for index, chapter in enumerate(chapters, start=1):
        file_name = f"chapter-{index}.xhtml"
        entry_anchor = anchor
        for item in chapter["items"]:
            if item["kind"] == "heading":
                entries.append(
                    {
                        "level": item["level"],
                        "text": item["text"],
                        "file": file_name,
                        "anchor": f"h{entry_anchor}",
                    }
                )
                entry_anchor += 1
        body, anchor = _render_chapter_body(chapter["items"], anchor, image_srcs)
        chapter_files.append({"file": file_name, "title": chapter["title"], "body": body})

    # A document without a single heading still has to ship an outline: both
    # the nav list and the ncx navMap are invalid when empty, so give the
    # outline one entry pointing at the top of the first chapter.
    if not entries:
        entries.append(
            {
                "level": 1,
                "text": chapters[0]["title"] if chapters else title,
                "file": "chapter-1.xhtml",
                "anchor": "top",
            }
        )
    outline = _nest_entries(entries)

    package_title = html.escape(title)
    package_id = (
        f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, f'popo:{doc_id or package_title}').hex}"
    )
    modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(out_path.suffix + ".tmp")

    with zipfile.ZipFile(tmp_path, "w") as zf:
        # The mimetype entry must come first and be stored uncompressed.
        zf.writestr(
            zipfile.ZipInfo("mimetype"),
            "application/epub+zip",
            compress_type=zipfile.ZIP_STORED,
        )
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
            "  <rootfiles>\n"
            '    <rootfile full-path="OEBPS/content.opf"'
            ' media-type="application/oebps-package+xml"/>\n'
            "  </rootfiles>\n"
            "</container>\n",
        )

        # Cover: the cover image (the document's own or a generated title
        # page) is what readers thumbnail, the cover page is the first page
        # they turn to.
        if cover_image is None:
            zf.writestr(
                f"OEBPS/{cover_file}",
                _cover_svg(title),
                compress_type=zipfile.ZIP_DEFLATED,
            )
        zf.writestr(
            "OEBPS/cover.xhtml",
            _COVER_HEAD_TEMPLATE.format(lang=lang, title=package_title)
            + '<section epub:type="cover" class="cover">\n'
            + f'<img class="cover" src="{quote(cover_file)}" alt="{package_title}"/>\n'
            + "</section>\n</body>\n</html>\n",
        )

        for chapter_file in chapter_files:
            doc = (
                _XHTML_HEAD_TEMPLATE.format(
                    lang=lang, title=html.escape(chapter_file["title"])
                )
                + '<section epub:type="chapter" id="top">\n'
                + chapter_file["body"]
                + "\n</section>\n</body>\n</html>\n"
            )
            zf.writestr(f"OEBPS/{chapter_file['file']}", doc)

        # EPUB 3 nav: the outline nested by heading level.
        nav_list = _render_nav_list(outline)
        zf.writestr(
            "OEBPS/nav.xhtml",
            (
                '<?xml version="1.0" encoding="utf-8"?>\n'
                '<!DOCTYPE html>\n'
                '<html xmlns="http://www.w3.org/1999/xhtml" '
                'xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="{lang}">\n'
                '<head>\n<meta charset="utf-8"/>\n'
                "<title>{label}</title>\n<style>\n"
                "ol {{ list-style: none; margin: 0; padding: 0 0 0 1.2em; }}\n"
                "li {{ margin: 0.2em 0; }}\n"
                "ol.depth-1 {{ padding-left: 0; }}\n"
                "</style>\n</head>\n"
                '<body>\n<nav epub:type="toc">\n<h1>{label}</h1>\n'
                "{list}\n</nav>\n</body>\n</html>\n"
            ).format(lang=lang, label=toc_label, list=nav_list),
        )

        # EPUB 2 ncx: the same outline as a nested navMap for legacy readers.
        nav_points = _render_nav_map(outline, [0])
        depth = _nest_depth(outline)
        zf.writestr(
            "OEBPS/toc.ncx",
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n'
            "  <head>\n"
            f'    <meta name="dtb:uid" content="{package_id}"/>\n'
            f'    <meta name="dtb:depth" content="{depth}"/>\n'
            '    <meta name="dtb:totalPageCount" content="0"/>\n'
            '    <meta name="dtb:maxPageNumber" content="0"/>\n'
            "  </head>\n"
            f"  <docTitle><text>{package_title}</text></docTitle>\n"
            f"  <navMap>\n{nav_points}\n  </navMap>\n"
            "</ncx>\n",
        )

        # Images.
        for info in images.values():
            zf.writestr(
                f"OEBPS/{info['file']}", info["data"], compress_type=zipfile.ZIP_DEFLATED
            )

        # Package document.
        manifest_items = "\n".join(
            [
                '    <item id="cover" href="cover.xhtml"'
                ' media-type="application/xhtml+xml"/>',
            ]
            + (
                []
                if cover_image is not None
                else [
                    '    <item id="cover-image" href="cover-image.svg"'
                    ' media-type="image/svg+xml" properties="cover-image"/>',
                ]
            )
            + [
                '    <item id="nav" href="nav.xhtml"'
                ' media-type="application/xhtml+xml" properties="nav"/>',
                '    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
            ]
            + [
                f'    <item id="ch{i + 1}" href="{cf["file"]}"'
                ' media-type="application/xhtml+xml"/>'
                for i, cf in enumerate(chapter_files)
            ]
            + [
                f'    <item id="{info["id"]}" href="{info["file"]}"'
                f' media-type="{info["media_type"]}"'
                + (' properties="cover-image"' if info is cover_image else "")
                + "/>"
                for info in images.values()
            ]
        )
        # The cover leads, the outline follows it out of the reading order
        # (linear="no" keeps it a navigation page, not a chapter), then the
        # chapters in document order.
        spine_items = "\n".join(
            ['    <itemref idref="cover"/>', '    <itemref idref="nav" linear="no"/>']
            + [f'    <itemref idref="ch{i + 1}"/>' for i in range(len(chapter_files))]
        )
        zf.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0"'
            ' unique-identifier="pub-id">\n'
            '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
            f'    <dc:identifier id="pub-id">{package_id}</dc:identifier>\n'
            f"    <dc:title>{package_title}</dc:title>\n"
            f"    <dc:language>{lang}</dc:language>\n"
            f"    <dc:date>{modified}</dc:date>\n"
            f'    <meta property="dcterms:modified">{modified}</meta>\n'
            f'    <meta name="cover" content="{cover_id}"/>\n'
            "  </metadata>\n"
            "  <manifest>\n"
            f"{manifest_items}\n"
            "  </manifest>\n"
            f'  <spine toc="ncx">\n{spine_items}\n  </spine>\n'
            "  <guide>\n"
            '    <reference type="cover" title="Cover" href="cover.xhtml"/>\n'
            f'    <reference type="toc" title="{toc_label}" href="nav.xhtml"/>\n'
            "  </guide>\n"
            "</package>\n",
        )

    tmp_path.replace(out_path)
    return {
        "chapters": len(chapter_files),
        "toc_entries": len(entries),
        "cover": cover_file if cover_image is not None else "generated",
        "images_embedded": sorted(images),
        "images_missing": staged["images_missing"],
    }
