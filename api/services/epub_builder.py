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

Referenced images are resolved against ``images_root``: the artifact
directory when ``embed_images`` archived them there, otherwise the MinerU
document root.  Unresolvable references are skipped in the document and
reported in the returned stats, never fatal.
"""

import html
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
            items.append({"kind": "image", "src": img_path, "alt": alt})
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


def _stage_images(
    items: List[Dict[str, Any]],
    images_root: Optional[Path],
) -> Dict[str, Any]:
    """Read every referenced image once; returns {images, images_missing}.

    ``images`` maps the tree ``img_path`` to ``{id, file, media_type, data}``.
    Absolute or traversing references and unreadable/unknown formats are
    recorded as missing, never fatal.
    """
    images: Dict[str, Dict[str, Any]] = {}
    images_missing: List[str] = []
    for item in items:
        if item["kind"] != "image":
            continue
        rel = item["src"]
        if rel in images or rel in images_missing:
            continue
        src_file = None
        if images_root is not None:
            pure = Path(rel)
            if not pure.is_absolute() and ".." not in pure.parts:
                candidate = images_root / pure
                if candidate.is_file():
                    src_file = candidate
        if src_file is None:
            images_missing.append(rel)
            continue
        media_type = _IMAGE_MEDIA_TYPES.get(src_file.suffix.lower())
        if media_type is None:
            images_missing.append(rel)
            continue
        images[rel] = {
            "id": f"img{len(images) + 1}",
            "file": f"images/{src_file.name}",
            "media_type": media_type,
            "data": src_file.read_bytes(),
        }
    return {"images": images, "images_missing": images_missing}


def build_epub(
    tree: Any,
    images_root: Optional[Path],
    out_path: Path,
    doc_id: str = "",
    title: Optional[str] = None,
    lang: str = "en",
) -> Dict[str, Any]:
    """Build an EPUB 3 archive from a document tree.

    Args:
        tree: document tree root node (dict or list of nodes).
        images_root: directory that resolves the tree's relative ``img_path``
            references (artifact dir when embed_images archived them,
            otherwise the MinerU document root); None or missing files are
            recorded in ``images_missing``.
        out_path: where to write the ``.epub`` file.
        doc_id: document identifier (package id seed and default title).
        title: package title override; defaults to ``doc_id``.
        lang: document language tag for the XHTML packages.

    Returns:
        ``{"chapters": int, "images_embedded": [...], "images_missing": [...]}``
    """
    items: List[Dict[str, Any]] = []
    if isinstance(tree, dict):
        _collect_flow(tree, items)
    elif isinstance(tree, list):
        for node in tree:
            if isinstance(node, dict):
                _collect_flow(node, items)

    chapters = _split_chapters(items, default_title=title or doc_id or "Document")
    staged = _stage_images(items, images_root)
    images = staged["images"]
    image_srcs = {rel: info["file"] for rel, info in images.items()}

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

    package_title = html.escape(title or doc_id or "Document")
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

        for chapter_file in chapter_files:
            doc = (
                _XHTML_HEAD_TEMPLATE.format(
                    lang=lang, title=html.escape(chapter_file["title"])
                )
                + chapter_file["body"]
                + "\n</body>\n</html>\n"
            )
            zf.writestr(f"OEBPS/{chapter_file['file']}", doc)

        # EPUB 3 nav (flat list, indented by heading level).
        nav_items = "\n".join(
            f'<li class="level-{e["level"]}" style="margin-left:'
            f' {(e["level"] - 1) * 1.2}em">'
            f'<a href="{quote(e["file"])}#{e["anchor"]}">{html.escape(e["text"])}</a></li>'
            for e in entries
        )
        zf.writestr(
            "OEBPS/nav.xhtml",
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<!DOCTYPE html>\n'
            '<html xmlns="http://www.w3.org/1999/xhtml" '
            'xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="en">\n'
            '<head>\n<meta charset="utf-8"/>\n'
            "<title>Table of Contents</title>\n</head>\n"
            '<body>\n<nav epub:type="toc">\n<h1>Table of Contents</h1>\n'
            f"<ol>\n{nav_items}\n</ol>\n</nav>\n</body>\n</html>\n",
        )

        # EPUB 2 ncx (flat navMap for legacy readers).
        nav_points = "\n".join(
            f'  <navPoint id="np{i + 1}" playOrder="{i + 1}">\n'
            f"    <navLabel><text>{html.escape(e['text'])}</text></navLabel>\n"
            f'    <content src="{quote(e["file"])}#{e["anchor"]}"/>\n'
            "  </navPoint>"
            for i, e in enumerate(entries)
        )
        zf.writestr(
            "OEBPS/toc.ncx",
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">\n'
            "  <head>\n"
            f'    <meta name="dtb:uid" content="{package_id}"/>\n'
            '    <meta name="dtb:depth" content="6"/>\n'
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
                f' media-type="{info["media_type"]}"/>'
                for info in images.values()
            ]
        )
        spine_items = "\n".join(
            f'    <itemref idref="ch{i + 1}"/>' for i in range(len(chapter_files))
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
            f'    <meta property="dcterms:modified">{modified}</meta>\n'
            "  </metadata>\n"
            "  <manifest>\n"
            f"{manifest_items}\n"
            "  </manifest>\n"
            f'  <spine toc="ncx">\n{spine_items}\n  </spine>\n'
            "</package>\n",
        )

    tmp_path.replace(out_path)
    return {
        "chapters": len(chapter_files),
        "images_embedded": sorted(images),
        "images_missing": staged["images_missing"],
    }
