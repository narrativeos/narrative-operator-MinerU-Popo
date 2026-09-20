#!/usr/bin/env python3
"""Normalize major OCR/layout outputs into a Popo-compatible block schema.

The adapter keeps one canonical label space for cross-model comparison:
``title``, ``text``, ``image``, ``table``, and ``caption``.  Each block also
keeps a ``popo_type`` so the same output can be converted into the input shape
expected by ``post_processing/inference.py`` and downstream tree construction.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
from typing import Any, Iterable

from bs4 import BeautifulSoup


DEFAULT_MODELS = [
    "mineru",
    "monkeyocr",
    "PaddleOCR-VL-1.5",
    "dolphin",
    "glm-ocr",
]
DEFAULT_PDF_DIR_CANDIDATES = [
    Path("eval_pdf_dir"),
]

CANONICAL_TYPES = {"title", "text", "image", "table", "caption"}
SKIP_TYPE = "__skip__"
SUPPLEMENT_LABEL_MAP = {
    "page_title": "page_title",
    "page_number": "page_number",
    "page_footnote": "page_footnote",
    "header": "header",
    "aside_text": "aside_text",
    "footer": "footer",
    "number": "page_number",
    "footnote": "page_footnote",
}


@dataclass
class NormalizedBlock:
    block_id: str
    page: int
    bbox: list[float]
    type: str
    content: str
    order: int
    popo_type: str
    title_level: int | None = None
    source_label: str | None = None
    source_block_id: str | None = None
    source_block_ids: list[str] = field(default_factory=list)
    mineru_page_type: str | None = None
    mineru_page_type_secondary: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        return {key: value for key, value in payload.items() if value is not None}

    def to_popo_block(self) -> dict[str, Any]:
        block = {
            "type": self.popo_type,
            "content": self.content,
            "bbox": self.bbox,
        }
        if self.title_level is not None:
            block["title_level"] = self.title_level
        if self.source_label is not None:
            block["source_label"] = self.source_label
        block["id"] = self.block_id
        # Preserve source_block_id (original MinerU UUID) for full traceability
        if self.source_block_id:
            block["source_block_id"] = self.source_block_id
        if self.source_block_ids:
            block["source_block_ids"] = self.source_block_ids
        # Preserve image path when available (from MinerU content_list)
        img_path = self.meta.get("img_path")
        if img_path:
            block["img_path"] = img_path
        # Preserve the deterministic parent link for captions/footnotes that
        # were embedded in the parent table/image item (see _read_content_list).
        parent_sbid = self.meta.get("parent_source_block_id")
        if parent_sbid:
            block["parent_source_block_id"] = parent_sbid
        # Preserve MinerU page_type for downstream consumption
        if self.mineru_page_type:
            block["mineru_page_type"] = self.mineru_page_type
        # Preserve MinerU page_type_secondary for mixed-page detection (e.g. toc+copyright)
        if self.mineru_page_type_secondary:
            block["mineru_page_type_secondary"] = self.mineru_page_type_secondary
        return block


@dataclass
class ReaderResult:
    model_name: str
    doc_id: str
    status: str
    blocks: list[NormalizedBlock] = field(default_factory=list)
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_name": self.model_name,
            "doc_id": self.doc_id,
            "status": self.status,
            "message": self.message,
            "blocks": [block.to_dict() for block in self.blocks],
        }


class BaseReader:
    model_name: str

    def __init__(self, model_root: str | Path, bbox_scale: str = "source") -> None:
        self.model_root = Path(model_root)
        self.bbox_scale = bbox_scale

    def read_doc(self, doc_id: str) -> ReaderResult:
        raise NotImplementedError

    def make_block(
        self,
        doc_id: str,
        order: int,
        page: int,
        bbox: Iterable[float],
        canonical_type: str,
        content: str,
        popo_type: str | None = None,
        title_level: int | None = None,
        source_label: str | None = None,
        source_block_id: str | None = None,
        source_block_ids: list[str] | None = None,
        page_width: float | int | None = None,
        page_height: float | int | None = None,
        mineru_page_type: str | None = None,
        mineru_page_type_secondary: str | None = None,
        meta: dict[str, Any] | None = None,
    ) -> NormalizedBlock:
        if canonical_type not in CANONICAL_TYPES:
            canonical_type = "text"
        return NormalizedBlock(
            block_id=f"{doc_id}:{order}",
            page=int(page),
            bbox=convert_bbox(bbox, page_width, page_height, self.bbox_scale),
            type=canonical_type,
            content=normalize_text(content),
            order=int(order),
            popo_type=popo_type or canonical_type,
            title_level=title_level,
            source_label=source_label,
            source_block_id=source_block_id,
            source_block_ids=source_block_ids or [],
            mineru_page_type=mineru_page_type,
            mineru_page_type_secondary=mineru_page_type_secondary,
            meta=meta or {},
        )


# OCR garbled-character fixes.
# Some OCR engines misrecognize Chinese fullwidth punctuation as Yi Syllables
# (U+A000–U+A4CF). Verified against 出版学基础正文 (hundreds of occurrences):
#   ꎬ (U+A3AC) -> ， (fullwidth comma)
#   ꎮ (U+A3AE) -> 。 (ideographic full stop)
#   ꎻ (U+A3BB) -> ； (fullwidth semicolon)
# Extend this table if more Yi-syllable punctuation garbling is observed.
_GARBLED_CHAR_FIXES = {
    "\uA3AC": "\uFF0C",  # ꎬ -> ，
    "\uA3AE": "\u3002",  # ꎮ -> 。
    "\uA3BB": "\uFF1B",  # ꎻ -> ；
}


def normalize_text(text: Any) -> str:
    text = "" if text is None else str(text)
    for garbled, correct in _GARBLED_CHAR_FIXES.items():
        text = text.replace(garbled, correct)
    text = text.replace("\u3000", " ").replace("\n", " ")
    return re.sub(r"\s+", " ", text).strip()


def safe_json_load(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def doc_id_from_path(value: str | Path) -> str:
    doc_id = Path(value).stem
    if not doc_id:
        raise ValueError(f"Cannot resolve doc id from: {value}")
    return doc_id


def convert_bbox(
    bbox: Iterable[float],
    page_width: float | int | None = None,
    page_height: float | int | None = None,
    bbox_scale: str = "source",
) -> list[float]:
    values = [float(value) for value in list(bbox)[:4]]
    if len(values) != 4:
        return [0.0, 0.0, 0.0, 0.0]
    left, top, right, bottom = values

    if bbox_scale == "source":
        return [left, top, right, bottom]

    width = float(page_width or 0)
    height = float(page_height or 0)
    max_value = max(abs(left), abs(top), abs(right), abs(bottom))

    if bbox_scale == "relative":
        if width > 0 and height > 0 and max_value > 1.5:
            return [left / width, top / height, right / width, bottom / height]
        return [left, top, right, bottom]

    if bbox_scale == "thousand":
        if max_value <= 1.5:
            return [left * 1000.0, top * 1000.0, right * 1000.0, bottom * 1000.0]
        if width > 0 and height > 0:
            return [
                left * 1000.0 / width,
                top * 1000.0 / height,
                right * 1000.0 / width,
                bottom * 1000.0 / height,
            ]
        return [left, top, right, bottom]

    raise ValueError(f"Unsupported bbox_scale: {bbox_scale}")


def normalize_bbox_to_unit(
    bbox: Iterable[float],
    page_width: float | int | None = None,
    page_height: float | int | None = None,
    assumed_scale: float | int | None = None,
) -> list[float]:
    """Return xyxy bbox normalized to 0..1 when size information is available."""
    values = [float(value) for value in list(bbox)[:4]]
    if len(values) != 4:
        return [0.0, 0.0, 0.0, 0.0]
    def clamp_unit(items: list[float]) -> list[float]:
        return [min(1.0, max(0.0, value)) for value in items]

    max_value = max(abs(value) for value in values)
    if max_value <= 1.5:
        return clamp_unit(values)
    if assumed_scale:
        scale = float(assumed_scale)
        if scale > 0:
            return clamp_unit([value / scale for value in values])
    width = float(page_width or 0)
    height = float(page_height or 0)
    if width > 0 and height > 0:
        return clamp_unit([
            values[0] / width,
            values[1] / height,
            values[2] / width,
            values[3] / height,
        ])
    return values


def sort_blocks(blocks: Iterable[NormalizedBlock]) -> list[NormalizedBlock]:
    return sorted(blocks, key=lambda block: (block.page, block.order, block.bbox[1], block.bbox[0]))


def reassign_block_ids(blocks: Iterable[NormalizedBlock], doc_id: str) -> list[NormalizedBlock]:
    reassigned = []
    for order, block in enumerate(sort_blocks(blocks)):
        block.block_id = f"{doc_id}:{order}"
        block.order = order
        reassigned.append(block)
    return reassigned


def optional_int_sort_key(item: dict[str, Any], key: str) -> tuple[int, int]:
    value = item.get(key)
    if value is None:
        return (1, 0)
    try:
        return (0, int(value))
    except (TypeError, ValueError):
        return (1, 0)


def page_sort_key(path: Path) -> tuple[int, str]:
    match = re.search(r"_(\d+)(?:_res)?$", path.stem)
    if not match:
        return (10**9, path.name)
    return (int(match.group(1)), path.name)


def _iter_middle_lines(block: dict[str, Any]) -> Iterable[dict[str, Any]]:
    """Yield line dicts from a middle.json block, recursing into nested sub-blocks.

    Newer MinerU versions store table HTML in nested ``blocks[].lines[].spans[].html``
    (sub-block type ``table_body``) instead of a top-level text field.
    """
    for line in block.get("lines", []):
        if isinstance(line, dict):
            yield line
    for sub in block.get("blocks", []):
        if isinstance(sub, dict):
            yield from _iter_middle_lines(sub)


def extract_middle_text(block: dict[str, Any]) -> str:
    html_parts = []
    line_texts = []
    for line in _iter_middle_lines(block):
        spans = line.get("spans", [])
        for span in spans:
            html = span.get("html")
            if html:
                html_parts.append(str(html))
        text = "".join(str(span.get("content", "")) for span in spans)
        text = normalize_text(text)
        if text:
            line_texts.append(text)
    if html_parts:
        # Table HTML must be returned as-is (normalize_text would collapse whitespace)
        return "".join(html_parts)
    return " ".join(line_texts)


def extract_block_content(block: dict[str, Any]) -> str:
    for key in ("content", "text", "html", "words"):
        if block.get(key):
            return normalize_text(block.get(key))
    table_body = block.get("table_body")
    if table_body:
        # content_list.json stores table HTML under "table_body"; keep it raw
        return str(table_body)
    return extract_middle_text(block)


def iter_model_pages(data: Any) -> Iterable[tuple[int, list[dict[str, Any]]]]:
    if isinstance(data, list):
        for index, page in enumerate(data, start=1):
            if isinstance(page, list):
                yield index, [item for item in page if isinstance(item, dict)]
            elif isinstance(page, dict):
                items = page.get("blocks") or page.get("items") or page.get("elements")
                if isinstance(items, list):
                    if page.get("page") is not None:
                        page_index = int(page["page"])
                    elif page.get("page_idx") is not None:
                        page_index = int(page["page_idx"]) + 1
                    else:
                        page_index = index
                    yield page_index, [item for item in items if isinstance(item, dict)]
                else:
                    yield index, [page]
        return
    if isinstance(data, dict):
        pages = data.get("pages") or data.get("pdf_info")
        if isinstance(pages, list):
            yield from iter_model_pages(pages)


class PaddleReader(BaseReader):
    model_name = "PaddleOCR-VL-1.5"
    render_scale = 2.0

    def read_doc(self, doc_id: str) -> ReaderResult:
        doc_root = self.model_root / doc_id
        json_path = doc_root / "layout_parsing.json"
        if json_path.exists():
            return self._read_layout_parsing(doc_id, doc_root, json_path)

        page_paths = sorted(doc_root.glob(f"{doc_id}_*_res.json"), key=page_sort_key)
        if page_paths:
            return self._read_per_page_results(doc_id, doc_root, page_paths)

        return ReaderResult(self.model_name, doc_id, "missing", message=f"Missing {json_path} or per-page *_res.json")

    def _read_layout_parsing(self, doc_id: str, doc_root: Path, json_path: Path) -> ReaderResult:
        data = safe_json_load(json_path)
        blocks: list[NormalizedBlock] = []
        order = 0
        pages = data.get("result", {}).get("layoutParsingResults", [])
        for page_index, page in enumerate(pages, start=1):
            pruned = page.get("prunedResult", {})
            page_width = pruned.get("width")
            page_height = pruned.get("height")
            items = sorted(pruned.get("parsing_res_list", []), key=lambda item: optional_int_sort_key(item, "block_order"))
            for item in items:
                canonical, popo_type = map_paddle_label(str(item.get("block_label", "text")))
                content = normalize_text(item.get("block_content", ""))
                if not content and canonical in {"text", "title", "caption"}:
                    continue
                blocks.append(
                    self.make_block(
                        doc_id,
                        order,
                        page_index,
                        normalize_bbox_to_unit(item.get("block_bbox", [0, 0, 0, 0]), page_width, page_height),
                        canonical,
                        content,
                        popo_type=popo_type,
                        source_label=str(item.get("block_label", "")),
                        page_width=page_width,
                        page_height=page_height,
                    )
                )
                order += 1
        return finalize_reader_result(self.model_name, doc_id, blocks)

    def _read_per_page_results(self, doc_id: str, doc_root: Path, page_paths: list[Path]) -> ReaderResult:
        page_payloads = [safe_json_load(path) for path in page_paths]
        pdf_path = self._resolve_pdf_path(doc_id, page_payloads)
        page_sizes = self._load_pdf_page_sizes(pdf_path)
        if not page_sizes:
            return ReaderResult(
                self.model_name,
                doc_id,
                "missing",
                message=f"Cannot resolve source PDF page sizes for Paddle doc: {doc_id}",
            )

        blocks: list[NormalizedBlock] = []
        order = 0
        for path, data in zip(page_paths, page_payloads):
            page_index = self._page_index_from_payload_or_path(data, path)
            page_width, page_height = page_sizes.get(page_index, (None, None))
            if not page_width or not page_height:
                return ReaderResult(
                    self.model_name,
                    doc_id,
                    "invalid",
                    message=f"Cannot resolve Paddle page size: doc={doc_id} page={page_index}",
                )
            items = sorted(data.get("parsing_res_list", []), key=lambda item: optional_int_sort_key(item, "block_order"))
            for item in items:
                canonical, popo_type = map_paddle_label(str(item.get("block_label", "text")))
                content = normalize_text(item.get("block_content", ""))
                if not content and canonical in {"text", "title", "caption"}:
                    continue
                blocks.append(
                    self.make_block(
                        doc_id,
                        order,
                        page_index,
                        normalize_bbox_to_unit(item.get("block_bbox", [0, 0, 0, 0]), page_width, page_height),
                        canonical,
                        content,
                        popo_type=popo_type,
                        source_label=str(item.get("block_label", "")),
                        meta={"source": "per_page_res_json", "file": path.name},
                    )
                )
                order += 1
        return finalize_reader_result(self.model_name, doc_id, blocks)

    def _resolve_pdf_path(self, doc_id: str, page_payloads: list[dict[str, Any]]) -> Path | None:
        for payload in page_payloads:
            input_path = payload.get("input_path")
            if input_path:
                path = Path(str(input_path))
                if path.exists():
                    return path
        for candidate_dir in DEFAULT_PDF_DIR_CANDIDATES:
            candidate = candidate_dir / f"{doc_id}.pdf"
            if candidate.exists():
                return candidate
        return None

    def _load_pdf_page_sizes(self, pdf_path: Path | None) -> dict[int, tuple[float, float]]:
        if pdf_path is None or not pdf_path.exists():
            return {}
        try:
            import fitz

            sizes = {}
            doc = fitz.open(str(pdf_path))
            for index, page in enumerate(doc, start=1):
                # Paddle per-page *_res.json bbox is on the 2x-rendered page image.
                sizes[index] = (
                    float(page.rect.width) * self.render_scale,
                    float(page.rect.height) * self.render_scale,
                )
            doc.close()
            return sizes
        except Exception:
            return {}

    def _page_index_from_payload_or_path(self, data: dict[str, Any], path: Path) -> int:
        if data.get("page_index") is not None:
            return int(data["page_index"]) + 1
        match = re.search(r"_(\d+)_res$", path.stem)
        if match:
            return int(match.group(1)) + 1
        return 1

def map_paddle_label(label: str) -> tuple[str, str]:
    text_labels = {
        "text",
        "reference_content",
        "abstract",
        "content",
        "formula_number",
        "algorithm",
        "vertical_text",
    }
    if label in {"paragraph_title", "doc_title"}:
        return "title", "title"
    if label in SUPPLEMENT_LABEL_MAP:
        return "text", SUPPLEMENT_LABEL_MAP[label]
    if label in {"image", "chart", "footer_image", "header_image", "seal"}:
        return "image", "image"
    if label == "table":
        return "table", "table"
    if label == "figure_title":
        return "caption", "image_caption"
    if label == "vision_footnote":
        return "caption", "image_footnote"
    if label in {"inline_formula", "display_formula"}:
        return "text", "equation"
    if label in text_labels:
        return "text", "text"
    return "text", "text"


class MineruReader(BaseReader):
    model_name = "mineru"
    # Candidate subdirectories for MinerU output, tried in order.
    # Newer MinerU uses "hybrid_auto", older versions use "vlm".
    _INNER_DIR_CANDIDATES = ["hybrid_auto", "vlm", ""]
    # MinerU 4.0 self-contained ZIP marker: middle_json.json (docvortex
    # MiddleJson) sits at the top level next to images/ and markdown.md.
    _NEW_MIDDLE_NAME = "middle_json.json"

    def _find_doc_root(self, doc_id: str) -> Path | None:
        """Find the first existing doc root among candidate inner directories."""
        # MinerU 4.0 flat layout: the doc root is the input dir itself and
        # carries middle_json.json at its top level (no <doc_id>/ wrapper).
        if (self.model_root / self._NEW_MIDDLE_NAME).exists():
            return self.model_root
        doc_base = self.model_root / doc_id
        for candidate in self._INNER_DIR_CANDIDATES:
            candidate_root = doc_base / candidate if candidate else doc_base
            if (
                (candidate_root / f"{doc_id}_model.json").exists()
                or (candidate_root / f"{doc_id}_middle.json").exists()
                or (candidate_root / f"{doc_id}_content_list.json").exists()
                or (candidate_root / self._NEW_MIDDLE_NAME).exists()
            ):
                return candidate_root
        return None

    def read_doc(self, doc_id: str) -> ReaderResult:
        doc_root = self._find_doc_root(doc_id)
        if doc_root is None:
            return ReaderResult(
                self.model_name, doc_id, "missing",
                message=f"Missing model files under {self.model_root / doc_id}",
            )

        # MinerU 4.0 self-contained middle_json.json (docvortex MiddleJson)
        # takes priority: it is the only file with full text in the new layout.
        new_middle_path = doc_root / self._NEW_MIDDLE_NAME
        if new_middle_path.exists():
            return self._read_new_middle(doc_id, new_middle_path)

        model_path = doc_root / f"{doc_id}_model.json"
        middle_path = doc_root / f"{doc_id}_middle.json"
        content_list_path = doc_root / f"{doc_id}_content_list.json"

        # Priority: middle.json (has text in lines[].spans[].content + levels)
        #           > content_list.json (flat text + text_level)
        #           > model.json (bbox-only layout, no text — last resort)
        # In non-OCR mode, model.json contains only layout coordinates without text.
        # The actual text resides in middle.json (via lines/spans) and content_list.json.
        result = None
        if middle_path.exists():
            result = self._read_middle(doc_id, middle_path)
        elif content_list_path.exists():
            content_items = []
            loaded = safe_json_load(content_list_path)
            if isinstance(loaded, list):
                content_items = loaded
            result = self._read_content_list(doc_id, content_items)
        elif model_path.exists():
            result = self._read_model(doc_id, model_path)
        else:
            return ReaderResult(
                self.model_name, doc_id, "missing",
                message=f"Missing model files under {self.model_root / doc_id}",
            )

        # Enrich image blocks with img_path from middle.json or content_list.json
        # (model.json lacks img_path, so we supplement from whichever is available)
        result = self._enrich_img_paths(result, doc_root, doc_id)
        return result

    def _enrich_img_paths(
        self, result: ReaderResult, doc_root: Path, doc_id: str
    ) -> ReaderResult:
        """Supplement image blocks with img_path from middle.json.

        New MinerU formats may use preproc_blocks instead of para_blocks,
        and img_path may be a bare filename (without images/ prefix).
        """
        middle_path = doc_root / f"{doc_id}_middle.json"
        if not middle_path.exists():
            return result

        data = safe_json_load(middle_path)
        img_path_map: dict[tuple[int, tuple[float, ...]], str] = {}
        for page in data.get("pdf_info", []):
            page_index = int(page.get("page_idx", 0)) + 1
            page_size = page.get("page_size") or [None, None]
            page_width = page_size[0] if len(page_size) > 0 else None
            page_height = page_size[1] if len(page_size) > 1 else None

            def _collect_img_paths(block_list: list[dict[str, Any]]) -> None:
                for item in block_list:
                    if item.get("type") != "image":
                        continue
                    img_path = item.get("img_path", "")
                    if not img_path:
                        continue
                    # Normalize: ensure img_path has images/ prefix for consistency
                    if not img_path.startswith("images/"):
                        img_path = f"images/{img_path}"
                    norm_bbox = tuple(
                        normalize_bbox_to_unit(
                            item.get("bbox", [0, 0, 0, 0]),
                            page_width,
                            page_height,
                        )
                    )
                    # Don't overwrite an existing entry from a higher-priority source
                    img_path_map.setdefault((page_index, norm_bbox), img_path)

            # Prioritize para_blocks, then fall back to preproc_blocks
            _collect_img_paths(page.get("para_blocks", []))
            _collect_img_paths(page.get("preproc_blocks", []))

        if not img_path_map:
            return result

        # Match blocks to img_path by fuzzy bbox comparison
        for block in result.blocks:
            if block.type != "image" or block.meta.get("img_path"):
                continue
            for (page, ref_bbox), img_path in img_path_map.items():
                if page != block.page:
                    continue
                diff = sum(abs(a - b) for a, b in zip(ref_bbox, block.bbox))
                if diff < 0.05:
                    block.meta["img_path"] = img_path
                    break

        return result

    # MinerU 4.0 (docvortex MiddleJson) visual parent blocks:
    # parent type -> (accepted body types, caption popo_type, footnote popo_type).
    # Chart captions/footnotes reuse the table_* popo types so the deterministic
    # caption pre-linking in inference.py (which recognizes table_caption /
    # image_caption / table_footnote / image_footnote) can attach them.
    _NEW_VISUAL_PARENTS: dict[str, tuple[tuple[str, ...], str | None, str | None]] = {
        "image": (("image_body",), "image_caption", "image_footnote"),
        "table": (("table_body",), "table_caption", "table_footnote"),
        "chart": (("chart_body",), "table_caption", "table_footnote"),
        "code": (("code_body", "algorithm_body"), None, None),
    }

    @staticmethod
    def _new_inline_text(content: Any) -> str:
        """Extract plain text from a docvortex inline span list.

        Spans are contiguous fragments of the same line, so they are joined
        without separators. Hyperlink spans recurse into their children.
        """
        if isinstance(content, str):
            return content
        if not isinstance(content, list):
            return ""
        parts: list[str] = []
        for span in content:
            if not isinstance(span, dict):
                continue
            if span.get("type") == "hyperlink":
                parts.append(MineruReader._new_inline_text(span.get("content")))
            else:
                text = span.get("content")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)

    def _new_block_text(self, item: dict[str, Any]) -> str:
        """Extract plain text from a docvortex block (recurses into list/index)."""
        btype = str(item.get("type", ""))
        if btype in {"list", "index"}:
            children = [c for c in (item.get("content") or []) if isinstance(c, dict)]
            return " ".join(
                text for text in (self._new_block_text(child) for child in children) if text
            )
        return self._new_inline_text(item.get("content"))

    @staticmethod
    def _new_source_block_id(page_index: int, item: dict[str, Any]) -> str | None:
        """Deterministic block id for the new format (no UUIDs, only per-page index)."""
        index = item.get("index")
        if index is None:
            return None
        return f"{page_index - 1}:{index}"

    def _read_new_middle(self, doc_id: str, middle_path: Path) -> ReaderResult:
        """Read MinerU 4.0 self-contained middle_json.json (docvortex MiddleJson).

        Differences from the legacy MinerU middle.json:
        - top-level ``pages[]`` with 0-based ``page_idx`` and ``blocks[]``
        - bbox values are already normalized to 0..1
        - text content is a list of inline spans (``{type, content}``)
        - visual objects (image/table/chart/code) are parent blocks whose
          ``content`` holds one body child plus caption/footnote children
        """
        data = safe_json_load(middle_path)
        blocks: list[NormalizedBlock] = []
        order = 0
        for page in data.get("pages", []):
            if not isinstance(page, dict):
                continue
            page_index = int(page.get("page_idx", 0)) + 1
            for item in page.get("blocks", []):
                if not isinstance(item, dict):
                    continue
                order += self._read_new_block(doc_id, order, page_index, item, blocks)
        return finalize_reader_result(self.model_name, doc_id, blocks)

    def _read_new_block(
        self,
        doc_id: str,
        order: int,
        page_index: int,
        item: dict[str, Any],
        blocks: list[NormalizedBlock],
    ) -> int:
        """Emit popo blocks for one docvortex block; returns how many were added."""
        btype = str(item.get("type", "text"))
        bbox = normalize_bbox_to_unit(item.get("bbox") or [0, 0, 0, 0])
        source_block_id = self._new_source_block_id(page_index, item)

        # ── Visual parent blocks (image/table/chart/code) ─────────────
        if btype in self._NEW_VISUAL_PARENTS:
            body_types, cap_popo, foot_popo = self._NEW_VISUAL_PARENTS[btype]
            children = [c for c in (item.get("content") or []) if isinstance(c, dict)]
            body = next((c for c in children if c.get("type") in body_types), None)
            body_content = ""
            img_path = ""
            if body is not None:
                raw = body.get("content")
                if isinstance(raw, str):
                    body_content = raw
                elif isinstance(raw, list):
                    body_content = self._new_inline_text(raw)
                img_path = str(body.get("image_path") or "")
            if img_path and not img_path.startswith("images/"):
                img_path = f"images/{img_path}"

            if btype == "image":
                canonical, popo_type, content = "image", "image", ""
            elif btype == "table" or (btype == "chart" and body_content.strip()):
                # Table and chart bodies carry HTML content like legacy tables.
                canonical, popo_type, content = "table", "table", body_content
            elif btype == "chart":
                canonical, popo_type, content = "image", "image", ""
            else:  # code
                canonical, popo_type, content = "text", "text", body_content

            meta: dict[str, Any] = {"source": "middle_json_v2"}
            if img_path:
                meta["img_path"] = img_path
            blocks.append(
                self.make_block(
                    doc_id,
                    order,
                    page_index,
                    bbox,
                    canonical,
                    content,
                    popo_type=popo_type,
                    source_label=btype,
                    source_block_id=source_block_id,
                    meta=meta,
                )
            )
            emitted = 1
            order += 1

            # Caption / footnote children (linked to the parent for the
            # deterministic pre-linking in inference.py).
            for child in children:
                if child is body:
                    continue
                ctype = str(child.get("type", ""))
                if cap_popo and ctype == f"{btype}_caption":
                    child_canonical, child_popo = "caption", cap_popo
                elif foot_popo and ctype == f"{btype}_footnote":
                    child_canonical, child_popo = "caption", foot_popo
                else:
                    # code_caption / code_footnote stay plain text, matching
                    # the legacy map_mineru_label behavior.
                    child_canonical, child_popo = "text", "text"
                cap_text = self._new_block_text(child)
                if not cap_text.strip():
                    continue
                child_meta: dict[str, Any] = {"source": "middle_json_v2"}
                if child_canonical == "caption" and source_block_id:
                    child_meta["parent_source_block_id"] = source_block_id
                blocks.append(
                    self.make_block(
                        doc_id,
                        order,
                        page_index,
                        normalize_bbox_to_unit(child.get("bbox") or bbox),
                        child_canonical,
                        cap_text,
                        popo_type=child_popo,
                        source_label=ctype,
                        source_block_id=self._new_source_block_id(page_index, child),
                        meta=child_meta,
                    )
                )
                emitted += 1
                order += 1
            return emitted

        # ── Text-like blocks ───────────────────────────────────────────
        title_level: int | None = None
        if btype == "doc_title":
            canonical, popo_type, title_level = "title", "title", 1
        elif btype == "paragraph_title":
            canonical, popo_type = "title", "title"
            try:
                title_level = int(item.get("level") or 2)
            except (TypeError, ValueError):
                title_level = 2
        elif btype == "equation":
            canonical, popo_type = "text", "equation"
        elif btype == "list":
            canonical, popo_type = "text", "list_item"
        elif btype == "ref_text":
            canonical, popo_type = "text", "ref_text"
        elif btype in SUPPLEMENT_LABEL_MAP:
            # header / footer / page_number / aside_text / page_footnote
            canonical, popo_type = "text", SUPPLEMENT_LABEL_MAP[btype]
        else:  # text, index and anything unknown
            canonical, popo_type = "text", "text"

        content = self._new_block_text(item)
        if not content and canonical in {"text", "title", "caption"}:
            return 0
        blocks.append(
            self.make_block(
                doc_id,
                order,
                page_index,
                bbox,
                canonical,
                content,
                popo_type=popo_type,
                title_level=title_level,
                source_label=btype,
                source_block_id=source_block_id,
                meta={"source": "middle_json_v2"},
            )
        )
        return 1

    def _read_model(self, doc_id: str, model_path: Path) -> ReaderResult:
        data = safe_json_load(model_path)
        blocks: list[NormalizedBlock] = []
        order = 0
        for page_index, items in iter_model_pages(data):
            for item in items:
                canonical, popo_type = map_mineru_label(str(item.get("type", "text")))
                if popo_type == SKIP_TYPE:
                    continue
                content = extract_block_content(item)
                if not content and canonical in {"text", "title", "caption"}:
                    continue
                # Preserve original MinerU block_id for traceability
                source_block_id = item.get("block_id")
                source_block_ids = item.get("block_ids")
                # New MinerU model.json uses relative (0-1) bbox coordinates directly.
                # Old format used absolute pixel coordinates (assumed_scale=1000).
                # Detect format: if max bbox value <= 1.0, treat as already-normalized.
                bbox_raw = list(item.get("bbox", [0, 0, 0, 0]))
                max_bbox = max(abs(v) for v in bbox_raw) if bbox_raw else 0
                if max_bbox <= 1.0:
                    # New format: relative coordinates, pass directly
                    bbox = normalize_bbox_to_unit(bbox_raw)
                else:
                    # Old format: absolute pixel coordinates
                    bbox = normalize_bbox_to_unit(bbox_raw, assumed_scale=1000)
                # Capture img_path from model.json when present (new format includes it)
                meta: dict[str, Any] = {"source": "model_json"}
                item_img_path = item.get("img_path", "")
                if item_img_path:
                    # Normalize: ensure img_path has images/ prefix for consistency
                    if not item_img_path.startswith("images/"):
                        item_img_path = f"images/{item_img_path}"
                    meta["img_path"] = item_img_path
                blocks.append(
                    self.make_block(
                        doc_id,
                        order,
                        page_index,
                        bbox,
                        canonical,
                        content,
                        popo_type=popo_type,
                        source_label=str(item.get("type", "")),
                        source_block_id=str(source_block_id) if source_block_id else None,
                        source_block_ids=[str(sid) for sid in source_block_ids] if source_block_ids else None,
                        meta=meta,
                    )
                )
                order += 1
        return finalize_reader_result(self.model_name, doc_id, blocks)

    def _read_middle(self, doc_id: str, middle_path: Path) -> ReaderResult:
        data = safe_json_load(middle_path)
        blocks: list[NormalizedBlock] = []
        order = 0
        for page in data.get("pdf_info", []):
            page_index = int(page.get("page_idx", 0)) + 1
            page_size = page.get("page_size") or [None, None]
            page_width = page_size[0] if len(page_size) > 0 else None
            page_height = page_size[1] if len(page_size) > 1 else None
            # MinerU page_type is per-page (added by page_type_classifier)
            mineru_pt = page.get("page_type", "") or ""
            # page_type_secondary: mixed-page detection (e.g. toc+copyright, toc+body)
            mineru_pt_sec = page.get("page_type_secondary", "") or ""
            # New MinerU may use preproc_blocks instead of para_blocks
            page_blocks = page.get("para_blocks") or page.get("preproc_blocks", [])
            for item in page_blocks:
                canonical, popo_type = map_mineru_label(str(item.get("type", "text")))
                if popo_type == SKIP_TYPE:
                    continue
                content = extract_block_content(item)
                if not content and canonical in {"text", "title", "caption"}:
                    continue
                # Extract title level from middle.json (non-OCR mode has 'level' on title blocks)
                title_level = None
                if canonical == "title":
                    raw_level = item.get("level")
                    if raw_level is not None:
                        try:
                            title_level = int(raw_level)
                        except (TypeError, ValueError):
                            pass
                meta: dict[str, Any] = {}
                img_path = item.get("img_path", "")
                if img_path:
                    meta["img_path"] = img_path
                # Preserve original MinerU block_id for traceability
                source_block_id = item.get("block_id")
                source_block_ids = item.get("block_ids")
                blocks.append(
                    self.make_block(
                        doc_id,
                        order,
                        page_index,
                        normalize_bbox_to_unit(item.get("bbox", [0, 0, 0, 0]), page_width, page_height),
                        canonical,
                        content,
                        popo_type=popo_type,
                        title_level=title_level,
                        source_label=str(item.get("type", "")),
                        source_block_id=str(source_block_id) if source_block_id else None,
                        source_block_ids=[str(sid) for sid in source_block_ids] if source_block_ids else None,
                        page_width=page_width,
                        page_height=page_height,
                        mineru_page_type=mineru_pt if mineru_pt else None,
                        mineru_page_type_secondary=mineru_pt_sec if mineru_pt_sec else None,
                        meta=meta if meta else None,
                    )
                )
                order += 1
        return finalize_reader_result(self.model_name, doc_id, blocks)

    def _read_content_list(self, doc_id: str, content_items: list[dict[str, Any]]) -> ReaderResult:
        blocks: list[NormalizedBlock] = []
        order = 0
        for item in content_items:
            if not isinstance(item, dict) or item.get("bbox") is None:
                continue
            canonical, popo_type = map_mineru_label(str(item.get("type", "text")))
            if popo_type == SKIP_TYPE:
                continue
            level = None
            if item.get("text_level") is not None:
                canonical, popo_type = "title", "title"
                level = int(item["text_level"])
            content = extract_block_content(item)
            if not content and canonical in {"text", "title", "caption"}:
                continue
            # Capture MinerU page_type from content_list (per-block, same value per page)
            mineru_pt = item.get("page_type", "") or ""
            # Capture page_type_secondary for mixed-page detection (e.g. toc+copyright)
            mineru_pt_sec = item.get("page_type_secondary", "") or ""
            # Preserve original MinerU block_id for traceability
            source_block_id = item.get("block_id")
            source_block_ids = item.get("block_ids")
            blocks.append(
                self.make_block(
                    doc_id,
                    order,
                    int(item.get("page_idx", 0)) + 1,
                    normalize_bbox_to_unit(item.get("bbox", [0, 0, 0, 0]), assumed_scale=1000),
                    canonical,
                    content,
                    popo_type=popo_type,
                    title_level=level,
                    source_label=str(item.get("type", "")),
                    source_block_id=str(source_block_id) if source_block_id else None,
                    source_block_ids=[str(sid) for sid in source_block_ids] if source_block_ids else None,
                    mineru_page_type=mineru_pt if mineru_pt else None,
                    mineru_page_type_secondary=mineru_pt_sec if mineru_pt_sec else None,
                    meta={"source": "content_list"},
                )
            )
            order += 1
            # MinerU content_list stores table/image captions and footnotes
            # INSIDE the table/image item ("table_caption" / "image_caption" /
            # "table_footnote" / "image_footnote" fields) instead of as
            # separate entries.  Emit them as separate caption/footnote blocks
            # so the tree can title the table/image node and attach the
            # caption as a child.  ``parent_source_block_id`` records the
            # deterministic parent link (the VLM image task may still refine
            # it); without it the table node is left untitled.
            if canonical in {"table", "image", "chart"}:
                cap_popo = "table_caption" if canonical in {"table", "chart"} else "image_caption"
                foot_popo = "table_footnote" if canonical in {"table", "chart"} else "image_footnote"
                for field, popo in ((item.get("table_caption"), cap_popo),
                                    (item.get("image_caption"), cap_popo),
                                    (item.get("table_footnote"), foot_popo),
                                    (item.get("image_footnote"), foot_popo)):
                    if not field:
                        continue
                    if isinstance(field, str):
                        field = [field]
                    for cap in field:
                        cap_text = str(cap).strip()
                        if not cap_text:
                            continue
                        blocks.append(
                            self.make_block(
                                doc_id,
                                order,
                                int(item.get("page_idx", 0)) + 1,
                                normalize_bbox_to_unit(item.get("bbox", [0, 0, 0, 0]), assumed_scale=1000),
                                "caption",
                                cap_text,
                                popo_type=popo,
                                source_label=popo,
                                source_block_id=str(source_block_id) if source_block_id else None,
                                source_block_ids=[str(sid) for sid in source_block_ids] if source_block_ids else None,
                                mineru_page_type=mineru_pt if mineru_pt else None,
                                mineru_page_type_secondary=mineru_pt_sec if mineru_pt_sec else None,
                                meta={
                                    "source": "content_list",
                                    "parent_source_block_id": str(source_block_id) if source_block_id else None,
                                },
                            )
                        )
                        order += 1
        return finalize_reader_result(self.model_name, doc_id, blocks)


class MonkeyOCRReader(MineruReader):
    model_name = "monkeyocr"
    inner_dir = ""

    def read_doc(self, doc_id: str) -> ReaderResult:
        doc_root = self.model_root / doc_id
        middle_path = doc_root / f"{doc_id}_middle.json"
        if not middle_path.exists():
            return ReaderResult(self.model_name, doc_id, "missing", message=f"Missing {middle_path}")

        return self._read_middle(doc_id, middle_path)


def map_mineru_label(label: str) -> tuple[str, str]:
    if label in {"title", "paragraph_title", "doc_title", "section_title", "section-title"}:
        return "title", "title"
    if label in SUPPLEMENT_LABEL_MAP:
        return "text", SUPPLEMENT_LABEL_MAP[label]
    if label == "image":
        return "image", "image"
    if label == "table":
        return "table", "table"
    if label in {"image_caption", "table_caption", "image_footnote", "table_footnote"}:
        return "caption", label
    if label in {"equation", "interline_equation", "inline_equation"}:
        return "text", "equation"
    if label == "list":
        return "text", "list_item"
    if label == "ref_text":
        return "text", "ref_text"
    if label in {"discarded", "image_body", "table_body", "ocr_text"}:
        return SKIP_TYPE, SKIP_TYPE
    return "text", "text"


class DolphinReader(BaseReader):
    model_name = "dolphin"

    def read_doc(self, doc_id: str) -> ReaderResult:
        json_path = self.model_root / doc_id / "recognition_json" / f"{doc_id}.json"
        if not json_path.exists():
            return ReaderResult(self.model_name, doc_id, "missing", message=f"Missing {json_path}")

        data = safe_json_load(json_path)
        page_sizes = self._load_page_sizes(data.get("source_file"), doc_id)
        blocks: list[NormalizedBlock] = []
        order = 0
        for fallback_page_index, page in enumerate(data.get("pages", []), start=1):
            page_number = page.get("page_number")
            page_index = int(page_number) if page_number is not None and int(page_number) > 0 else fallback_page_index
            page_width, page_height = page_sizes.get(page_index, (None, None))
            items = sorted(page.get("elements", []), key=lambda item: optional_int_sort_key(item, "reading_order"))
            for item in items:
                canonical, popo_type, level = map_dolphin_label(item)
                content = normalize_text(item.get("text", ""))
                if not content and canonical in {"text", "title", "caption"}:
                    continue
                blocks.append(
                    self.make_block(
                        doc_id,
                        order,
                        page_index,
                        normalize_bbox_to_unit(item.get("bbox", [0, 0, 0, 0]), page_width, page_height),
                        canonical,
                        content,
                        popo_type=popo_type,
                        title_level=level,
                        source_label=str(item.get("label", "")),
                    )
                )
                order += 1
        return finalize_reader_result(self.model_name, doc_id, blocks)

    def _load_page_sizes(self, source_file: Any, doc_id: str) -> dict[int, tuple[float, float]]:
        pdf_path = Path(str(source_file)) if source_file else None
        if pdf_path is None or not pdf_path.exists():
            for candidate_dir in DEFAULT_PDF_DIR_CANDIDATES:
                candidate = candidate_dir / f"{doc_id}.pdf"
                if candidate.exists():
                    pdf_path = candidate
                    break
        if pdf_path is None or not pdf_path.exists():
            return {}
        try:
            import fitz

            sizes = {}
            doc = fitz.open(str(pdf_path))
            for index, page in enumerate(doc, start=1):
                sizes[index] = (float(page.rect.width), float(page.rect.height))
            doc.close()
            return sizes
        except Exception:
            return {}


def map_dolphin_label(item: dict[str, Any]) -> tuple[str, str, int | None]:
    label = str(item.get("label", ""))
    if re.fullmatch(r"sec_[1-9]\d*", label):
        level = int(label.split("_", 1)[1])
        return "title", "title", level
    if label == "catalogue":
        return "title", "title", 1
    if label == "header":
        return "text", "header", None
    if label == "foot":
        return "text", "footer", None
    if label == "fnote":
        return "text", "page_footnote", None
    if label == "fig":
        return "image", "image", None
    if label == "tab":
        return "table", "table", None
    if label == "cap":
        return "caption", "image_caption", None
    if label == "list":
        return "text", "list_item", None
    if label == "equ":
        return "text", "equation", None
    return "text", "text", None


class GlmOCRReader(BaseReader):
    model_name = "glm-ocr"

    def read_doc(self, doc_id: str) -> ReaderResult:
        doc_root = self.model_root / doc_id
        model_path = doc_root / f"{doc_id}_model.json"
        merged_path = doc_root / "glm_ocr.json"
        page_paths = sorted(doc_root.glob("page_*.json"))
        if model_path.exists():
            return finalize_reader_result(self.model_name, doc_id, self._load_model_json(doc_id, model_path))
        if merged_path.exists():
            data = safe_json_load(merged_path)
            pages = data.get("pages", [])
            if pages:
                try:
                    return finalize_reader_result(self.model_name, doc_id, self._load_pages(doc_id, pages))
                except ValueError as exc:
                    return ReaderResult(self.model_name, doc_id, "invalid", message=str(exc))
        if page_paths:
            pages = [safe_json_load(path) for path in page_paths]
            try:
                return finalize_reader_result(self.model_name, doc_id, self._load_pages(doc_id, pages))
            except ValueError as exc:
                return ReaderResult(self.model_name, doc_id, "invalid", message=str(exc))
        return ReaderResult(self.model_name, doc_id, "missing", message=f"Missing GLM OCR output under {doc_root}")

    def _load_model_json(self, doc_id: str, model_path: Path) -> list[NormalizedBlock]:
        data = safe_json_load(model_path)
        blocks: list[NormalizedBlock] = []
        order = 0
        for page_index, items in iter_model_pages(data):
            for item in items:
                canonical, popo_type = map_glm_label(str(item.get("label", "text")))
                content = extract_block_content(item)
                if not content and canonical in {"text", "title", "caption"}:
                    continue
                blocks.append(
                    self.make_block(
                        doc_id,
                        order,
                        page_index,
                        normalize_bbox_to_unit(item.get("bbox_2d", item.get("bbox", [0, 0, 0, 0])), assumed_scale=1000),
                        canonical,
                        content,
                        popo_type=popo_type,
                        source_label=str(item.get("label", "")),
                        meta={"source": "model_json"},
                    )
                )
                order += 1
        return blocks

    def _load_pages(self, doc_id: str, pages: list[dict[str, Any]]) -> list[NormalizedBlock]:
        blocks: list[NormalizedBlock] = []
        order = 0
        for page_index, page in enumerate(pages, start=1):
            page_width, page_height = self._load_fallback_page_size(page)
            response = page.get("response", page)
            for item in response.get("words_result", []):
                content = normalize_text(item.get("words", ""))
                if not content:
                    continue
                location = item.get("location", {})
                bbox = [
                    float(location.get("left", 0)),
                    float(location.get("top", 0)),
                    float(location.get("left", 0)) + float(location.get("width", 0)),
                    float(location.get("top", 0)) + float(location.get("height", 0)),
                ]
                blocks.append(
                    self.make_block(
                        doc_id,
                        order,
                        page_index,
                        normalize_bbox_to_unit(bbox, page_width, page_height),
                        "text",
                        content,
                        popo_type="text",
                        source_label="words_result",
                    )
                )
                order += 1
        return blocks

    def _load_fallback_page_size(self, page: dict[str, Any]) -> tuple[float | None, float | None]:
        response = page.get("response", page)
        for holder in (page, response):
            for width_key, height_key in (
                ("width", "height"),
                ("image_width", "image_height"),
                ("page_width", "page_height"),
            ):
                if holder.get(width_key) and holder.get(height_key):
                    return float(holder[width_key]), float(holder[height_key])

        image_path = page.get("image_path") or page.get("img_path") or response.get("image_path") or response.get("img_path")
        if image_path:
            path = Path(str(image_path))
            if path.exists():
                try:
                    from PIL import Image

                    with Image.open(path) as image:
                        return float(image.width), float(image.height)
                except Exception:
                    return None, None
        return None, None


def map_glm_label(label: str) -> tuple[str, str]:
    if label in {"doc_title", "paragraph_title"}:
        return "title", "title"
    if label in {"image", "chart", "seal"}:
        return "image", "image"
    if label == "table":
        return "table", "table"
    if label == "figure_title":
        return "caption", "image_caption"
    if label == "vision_footnote":
        return "caption", "image_footnote"
    if label in {"display_formula", "inline_formula", "formula"}:
        return "text", "equation"
    return "text", "text"


_TABLE_SECTION_TITLE_RE = re.compile(r"^\s*\d{1,2}[\.、．]\s*\S")


def _table_grid_width(table) -> int:
    """Max columns occupied by any row (colspan/rowspan aware)."""
    max_cols = 0
    occupied: dict[int, set[int]] = {}
    for row_idx, row in enumerate(table.find_all("tr")):
        if row_idx not in occupied:
            occupied[row_idx] = set()
        col_idx = 0
        for cell in row.find_all(["td", "th"]):
            while col_idx in occupied[row_idx]:
                col_idx += 1
            colspan = int(cell.get("colspan", 1) or 1)
            rowspan = int(cell.get("rowspan", 1) or 1)
            for r in range(row_idx, row_idx + rowspan):
                occupied.setdefault(r, set()).update(range(col_idx, col_idx + colspan))
            col_idx += colspan
            max_cols = max(max_cols, col_idx)
    return max_cols


def split_table_html_at_section_titles(html: str) -> list[tuple[str, int, int]] | None:
    """Split a table HTML at numbered full-width section title rows.

    Returns a list of ``(segment_html, first_row, last_row)`` tuples (2+
    segments) when the table contains multiple logical tables, else None.
    A boundary row is a single-cell row spanning the full grid width whose
    text looks like a numbered section title (e.g. "10.套管的介质损耗角正切值
    tanδ和电容量"). The table's first row is its own title — never a split
    point.
    """
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table")
    if table is None:
        return None
    rows = table.find_all("tr")
    if len(rows) < 3:
        return None

    grid_width = _table_grid_width(table)
    if grid_width <= 0:
        return None

    boundaries = []
    for idx, row in enumerate(rows[1:], start=1):
        cells = row.find_all(["td", "th"])
        if len(cells) != 1:
            continue
        if int(cells[0].get("colspan", 1) or 1) != grid_width:
            continue
        if not _TABLE_SECTION_TITLE_RE.match(cells[0].get_text(strip=True)):
            continue
        boundaries.append(idx)

    if not boundaries:
        return None

    segments: list[tuple[str, int, int]] = []
    start = 0
    for idx in boundaries:
        if idx > start:
            segment = BeautifulSoup("", "html.parser").new_tag("table")
            for row in rows[start:idx]:
                segment.append(row.__copy__())
            segments.append((str(segment), start, idx - 1))
        start = idx
    if start < len(rows):
        segment = BeautifulSoup("", "html.parser").new_tag("table")
        for row in rows[start:]:
            segment.append(row.__copy__())
        segments.append((str(segment), start, len(rows) - 1))

    if len(segments) < 2:
        return None
    return segments


def split_polluted_table_blocks(blocks: list[NormalizedBlock]) -> list[NormalizedBlock]:
    """Split table blocks that contain multiple logical tables.

    MinerU sometimes merges consecutive section tables into one block (e.g.
    Luokou p6: section 10 table + section 11 table in a single block). The
    downstream cross-page merge then sees a polluted block with inconsistent
    column structure. Each segment becomes its own block with a
    row-proportional bbox slice; block ids are reassigned by the caller.
    """
    result: list[NormalizedBlock] = []
    for block in blocks:
        if block.type != "table" or "<table" not in (block.content or ""):
            result.append(block)
            continue
        segments = split_table_html_at_section_titles(block.content)
        if not segments:
            result.append(block)
            continue
        x0, y0, x1, y1 = block.bbox
        height = y1 - y0
        total_rows = segments[-1][2] + 1
        for seg_html, r0, r1 in segments:
            result.append(
                NormalizedBlock(
                    block_id=block.block_id,  # reassigned by finalize_reader_result
                    page=block.page,
                    bbox=[x0, y0 + height * r0 / total_rows, x1, y0 + height * (r1 + 1) / total_rows],
                    type=block.type,
                    content=seg_html,
                    order=block.order,
                    popo_type=block.popo_type,
                    title_level=block.title_level,
                    source_label=block.source_label,
                    source_block_id=block.source_block_id,
                    source_block_ids=[block.block_id],
                    mineru_page_type=block.mineru_page_type,
                    mineru_page_type_secondary=block.mineru_page_type_secondary,
                    meta=dict(block.meta),
                )
            )
    return result


def finalize_reader_result(model_name: str, doc_id: str, blocks: list[NormalizedBlock]) -> ReaderResult:
    blocks = split_polluted_table_blocks(blocks)
    blocks = reassign_block_ids(blocks, doc_id)
    return ReaderResult(model_name=model_name, doc_id=doc_id, status="ok", blocks=blocks)


def build_reader_from_input_dir(model_name: str, input_dir: str | Path, bbox_scale: str = "source") -> BaseReader:
    root = Path(input_dir)
    if model_name == "mineru":
        return MineruReader(root, bbox_scale=bbox_scale)
    if model_name == "monkeyocr":
        return MonkeyOCRReader(root, bbox_scale=bbox_scale)
    if model_name == "PaddleOCR-VL-1.5":
        return PaddleReader(root, bbox_scale=bbox_scale)
    if model_name == "dolphin":
        return DolphinReader(root, bbox_scale=bbox_scale)
    if model_name == "glm-ocr":
        return GlmOCRReader(root, bbox_scale=bbox_scale)
    raise ValueError(f"Unsupported model: {model_name}")


def build_reader(model_name: str, model_outputs_root: str | Path, bbox_scale: str = "source") -> BaseReader:
    return build_reader_from_input_dir(model_name, Path(model_outputs_root) / model_name, bbox_scale=bbox_scale)


def resolve_doc_ids(args: argparse.Namespace) -> list[str]:
    doc_ids: list[str] = []
    if args.doc_id:
        doc_ids.extend(args.doc_id)
    if args.dataset_json:
        data = safe_json_load(args.dataset_json)
        for item in data:
            if isinstance(item, dict) and item.get("image"):
                doc_ids.append(doc_id_from_path(item["image"]))
    if not doc_ids:
        doc_ids.extend(infer_doc_ids_from_input_dir(args.input_dir))
    unique_doc_ids = sorted(dict.fromkeys(doc_ids))
    if args.doc_limit:
        unique_doc_ids = unique_doc_ids[: args.doc_limit]
    return unique_doc_ids


def infer_doc_ids_from_input_dir(input_dir: str | Path) -> list[str]:
    root = Path(input_dir)
    if not root.exists():
        raise FileNotFoundError(f"Input directory does not exist: {root}")
    doc_ids: list[str] = []
    for path in sorted(root.iterdir()):
        doc_ids.append(doc_id_from_path(path))
    return sorted(dict.fromkeys(doc_ids))


def load_pdf_map(path: str | Path) -> dict[str, str]:
    if not path:
        return {}
    raw = safe_json_load(path)
    if not isinstance(raw, dict):
        raise ValueError(f"PDF map must be a JSON object: {path}")
    return {str(key): str(value) for key, value in raw.items()}


def resolve_pdf_dir(explicit_dir: str = "") -> Path | None:
    if explicit_dir:
        path = Path(explicit_dir)
        if not path.exists():
            raise FileNotFoundError(f"PDF directory does not exist: {path}")
        return path
    for path in DEFAULT_PDF_DIR_CANDIDATES:
        if path.exists():
            return path
    return None


def resolve_post_processing_key(doc_id: str, pdf_map: dict[str, str], pdf_dir: Path | None) -> str:
    if doc_id in pdf_map:
        return pdf_map[doc_id]
    if pdf_dir is not None:
        pdf_path = pdf_dir / f"{doc_id}.pdf"
        if pdf_path.exists():
            return str(pdf_path)
    return doc_id


def to_popo_pages(blocks: Iterable[NormalizedBlock]) -> dict[str, list[dict[str, Any]]]:
    pages: dict[str, list[dict[str, Any]]] = {}
    for block in sort_blocks(blocks):
        pages.setdefault(str(block.page), []).append(block.to_popo_block())
    return pages


def title_blocks(blocks: Iterable[NormalizedBlock]) -> list[NormalizedBlock]:
    return [block for block in sort_blocks(blocks) if block.type == "title"]


def serialize_output(result: ReaderResult, output_format: str) -> dict[str, Any]:
    base = {
        "status": result.status,
        "message": result.message,
        "doc_id": result.doc_id,
        "model_name": result.model_name,
    }
    if output_format == "normalized":
        base["blocks"] = [block.to_dict() for block in result.blocks]
    elif output_format == "popo-pages":
        base["pages"] = to_popo_pages(result.blocks)
    elif output_format == "title-blocks":
        base["blocks"] = [block.to_dict() for block in title_blocks(result.blocks)]
    else:
        raise ValueError(f"Unsupported output format: {output_format}")
    return base


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Normalize OCR outputs into Popo-compatible blocks.")
    parser.add_argument("--model", required=True, choices=DEFAULT_MODELS, help="Model name to normalize.")
    parser.add_argument("--input-dir", required=True, help="Directory containing this model's OCR/layout outputs.")
    parser.add_argument("--doc-id", nargs="*", default=[], help="Document ids to normalize.")
    parser.add_argument("--dataset-json", default="", help="Optional benchmark JSON used to extract doc ids from image paths.")
    parser.add_argument("--doc-limit", type=int, default=0, help="Optional debugging limit after doc-id resolution.")
    parser.add_argument("--output-dir", required=True, help="Output root. Writes <model>/<doc_id>.json files.")
    parser.add_argument("--pdf-dir", default="", help="Directory containing source PDFs. Auto-detected in repo-relative eval paths.")
    parser.add_argument("--pdf-map-json", default="", help="Optional JSON mapping doc_id to source PDF path.")
    parser.add_argument("--format", choices=["post-processing", "normalized", "popo-pages", "title-blocks"], default="post-processing")
    parser.add_argument("--bbox-scale", choices=["source", "relative", "thousand"], default="source")
    return parser.parse_args()


def default_output_json(args: argparse.Namespace) -> Path:
    safe_model = re.sub(r"[^0-9A-Za-z_.-]+", "_", args.model)
    return Path(args.output_dir) / f"{safe_model}.post_processing.json"


def default_model_output_dir(args: argparse.Namespace) -> Path:
    safe_model = re.sub(r"[^0-9A-Za-z_.-]+", "_", args.model)
    return Path(args.output_dir) / safe_model


def write_per_doc_output(
    args: argparse.Namespace,
    doc_id: str,
    input_label: str,
    result: ReaderResult,
    output_dir: Path,
) -> Path:
    if args.format == "post-processing":
        payload = {
            "model": args.model,
            "doc_id": doc_id,
            "input_label": input_label,
            "pages": to_popo_pages(result.blocks),
        }
    else:
        payload = {
            "model": args.model,
            "doc_id": doc_id,
            "input_label": input_label,
            "format": args.format,
            **serialize_output(result, args.format),
        }

    output_path = output_dir / f"{doc_id}.json"
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return output_path


def main() -> None:
    args = parse_args()
    doc_ids = resolve_doc_ids(args)
    if not doc_ids:
        raise ValueError("Cannot resolve any doc ids from --input-dir. Pass --doc-id or --dataset-json explicitly.")

    reader = build_reader_from_input_dir(args.model, args.input_dir, bbox_scale=args.bbox_scale)
    pdf_map = load_pdf_map(args.pdf_map_json)
    pdf_dir = resolve_pdf_dir(args.pdf_dir)

    output_dir = default_model_output_dir(args)
    output_dir.mkdir(parents=True, exist_ok=True)

    written: list[str] = []
    skipped: list[dict[str, str]] = []
    for doc_id in doc_ids:
        result = reader.read_doc(doc_id)
        if result.status != "ok":
            skipped.append({"doc_id": doc_id, "status": result.status, "message": result.message})
            continue
        input_label = resolve_post_processing_key(doc_id, pdf_map, pdf_dir)
        output_path = write_per_doc_output(args, doc_id, input_label, result, output_dir)
        written.append(str(output_path))

    print(
        f"[label-normalization] model={args.model} docs={len(written)}/{len(doc_ids)} "
        f"format={args.format} output_dir={output_dir}",
        flush=True,
    )
    if skipped:
        print(f"[label-normalization] skipped={len(skipped)} first={skipped[0]}", flush=True)


if __name__ == "__main__":
    main()
