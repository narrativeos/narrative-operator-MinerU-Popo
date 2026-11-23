"""Deterministic synthetic inference products for the gold corpus.

These stand in until real captures arrive via
``toc_eval.capture`` (pipeline output) or TraceView agent patches.  Each
case is a minimal ``{blocks, toc, metadata}`` product shaped exactly like
``inference.pipeline.main`` output, exercising one rule path each:

- ``gb-standard``: a TOC-linked flat GB-style document.  Every body level
  is pinned by the S2 TOC signal; a neutral pack override must show ZERO
  regression here.
- ``back-matter-precedence``: 条文说明 listed at level 2 by the document's
  own (wrong) TOC while the canonical back-matter pattern says 1.  Under
  the default pack S2 (0.95) outranks S3 (0.85) so the tree keeps 2;
  raising ``signals.confidence.pattern`` above the TOC confidence flips
  it deterministically without touching 总则 (no pattern signal there) —
  a built-in regression probe for the gate.
"""

from __future__ import annotations

from typing import Any


def _text(content: str, page: int, block_id: int, page_type: str | None = None) -> dict[str, Any]:
    block: dict[str, Any] = {
        "type": "text",
        "content": content,
        "page": page,
        "bbox": [0.1, 0.1, 0.9, 0.2],
        "id": block_id,
        "contd": -1,
        "image": -1,
    }
    if page_type:
        block["page_type"] = page_type
    return block


def _title(content: str, page: int, block_id: int, level: int,
           page_type: str | None = None) -> dict[str, Any]:
    block = _text(content, page, block_id, page_type)
    block["type"] = "title"
    block["level"] = level
    return block


def build_case(case_name: str) -> dict[str, Any]:
    if case_name == "gb-standard":
        return _gb_standard()
    if case_name == "back-matter-precedence":
        return _back_matter_precedence()
    raise KeyError(f"unknown synthetic case: {case_name}")


def synthetic_case_names() -> list[str]:
    return ["gb-standard", "back-matter-precedence"]


def _gb_standard() -> dict[str, Any]:
    blocks: list[dict[str, Any]] = [
        _text("GB/T 50001 示例标准", 1, 0, page_type="cover"),
        _text("目 次\n1 总则 3\n2 术语 4\n2.1 定义 4\n3 技术要求 5\n"
              "3.1 一般规定 5\n附录A 试验方法 8\n前言 9", 2, 1, page_type="toc"),
        _title("1 总则", 3, 2, 1),
        _text("为统一技术要求，制定本标准。", 3, 3),
        # VLM drafts one level too deep; S2 must pull them back.
        _title("2 术语", 4, 4, 2),
        _text("下列术语适用于本标准。", 4, 5),
        _title("2.1 定义", 4, 6, 3),
        _text("采用通用定义。", 4, 7),
        _title("3 技术要求", 5, 8, 1),
        _text("技术要求如下。", 5, 9),
        _title("3.1 一般规定", 5, 10, 3),
        _text("一般规定内容。", 5, 11),
        _title("附录A 试验方法", 8, 12, 2),
        _text("试验方法正文。", 8, 13),
        _title("前言", 9, 14, 2),
        _text("本标准由标准化委员会提出。", 9, 15),
    ]
    return {
        "blocks": blocks,
        "toc": {
            "ranges": [{"start": 2, "end": 2, "type": "toc"}],
            "entries": [
                {"title": "1 总则", "page": 3, "level": 1},
                {"title": "2 术语", "page": 4, "level": 1},
                {"title": "2.1 定义", "page": 4, "level": 2},
                {"title": "3 技术要求", "page": 5, "level": 1},
                {"title": "3.1 一般规定", "page": 5, "level": 2},
                {"title": "附录A 试验方法", "page": 8, "level": 1},
                {"title": "前言", "page": 9, "level": 1},
            ],
            "page_types": {"1": "cover", "2": "toc"},
        },
        "metadata": {"title": "GB/T 50001 示例标准"},
    }


def _back_matter_precedence() -> dict[str, Any]:
    blocks: list[dict[str, Any]] = [
        _title("1 总则", 1, 0, 1),
        _text("正文内容。", 1, 1),
        # The document's own TOC misplaces the canonical back matter at L2.
        _title("条文说明", 2, 2, 2),
        _text("条文说明正文。", 2, 3),
    ]
    return {
        "blocks": blocks,
        "toc": {
            "ranges": [],
            "entries": [
                {"title": "1 总则", "page": 1, "level": 1},
                {"title": "条文说明", "page": 2, "level": 2},
            ],
            "page_types": {},
        },
        "metadata": {"title": "示例规程"},
    }
