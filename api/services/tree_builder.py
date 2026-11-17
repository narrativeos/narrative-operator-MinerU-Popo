"""Document tree building service wrapping post_processing/get_json_tree.py."""

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict


def build_tree(elements: list[Dict[str, Any]], output_dir: str, txt_dir: str, doc_id: str) -> Dict[str, Any]:
    """
    Build a structured document tree from inference results.

    Args:
        elements: List of processed elements from inference, or a dict
                  with ``blocks`` and ``toc`` keys (inference output format).
        output_dir: Directory to write tree JSON.
        txt_dir: Directory to write text preview.
        doc_id: Document identifier.

    Returns:
        Dict with ``tree`` (nested document tree), ``toc`` (TOC data
        including linked entries) and ``markdown_path`` (the Markdown
        rendering written next to the tree JSON).  When no TOC data is
        available, ``toc`` contains empty ranges/entries.
    """
    # Add post_processing to path for imports. parents[2] is the repo (this file sits three levels below it), which
    # is where post_processing lives - api/services/../.. would land outside the checkout and import nothing.
    repo_root = Path(__file__).resolve().parents[2]
    post_processing_dir = repo_root / "post_processing"
    if str(post_processing_dir) not in sys.path:
        sys.path.insert(0, str(post_processing_dir))

    from get_json_tree import build_tree_from_raw

    os.makedirs(output_dir, exist_ok=True)
    os.makedirs(txt_dir, exist_ok=True)

    # If elements is already a dict with "blocks", pass it directly.
    # Otherwise wrap it as a flat list (legacy format).
    if isinstance(elements, dict) and "blocks" in elements:
        raw_data = elements
    else:
        raw_data = elements  # flat list

    output = build_tree_from_raw(raw_data)

    # Write tree JSON to disk
    tree_path = Path(output_dir) / f"{doc_id}.json"
    tree_path.write_text(json.dumps(output, ensure_ascii=False, indent=4), encoding="utf-8")

    # Write text preview
    def _traverse(node, depth=0, lines=None):
        if lines is None:
            lines = []
        indent = " " * (depth * 4)
        title = node.get("title", "N/A")
        data = node.get("content", "")
        if not data:
            data = ""
        data_preview = data[:30] + ("..." if len(data) > 30 else "")
        lines.append(f"{indent}{title}|{data_preview}")
        for child in node.get("children", []):
            _traverse(child, depth + 1, lines)
        return lines

    txt_path = Path(txt_dir) / f"{doc_id}.txt"
    txt_path.write_text("\n".join(_traverse(output["tree"])) + "\n", encoding="utf-8")

    # Write the Markdown rendering of the restructured tree into the same
    # artifact directory as the tree JSON (MinerU ships its own markdown.md
    # in its own folder; this one follows the hierarchy we rebuilt, so the
    # heading levels come from the tree, not from the OCR's flat Markdown).
    from api.services.markdown_builder import MARKDOWN_FILENAME, write_markdown_file

    markdown_path = write_markdown_file(output["tree"], Path(output_dir) / MARKDOWN_FILENAME)

    # Pass metadata through from inference output (if available).
    metadata = raw_data.get("metadata", {}) if isinstance(raw_data, dict) else {}

    return {
        "tree": output["tree"],
        "toc": output.get("toc") or {},
        # Flat page-furniture list (header/footer/page_number/...) double-written
        # by the tree builder; see OUTPUT_CHANGELOG.md.
        "supplements": output.get("supplements", []),
        "metadata": metadata or output["tree"].get("doc_metadata", {}),
        "markdown_path": str(markdown_path),
    }


def build_tree_from_file(input_path: str, output_dir: str, txt_dir: str) -> Dict[str, Any]:
    """
    Build tree from an existing inference output file.

    Args:
        input_path: Path to inference output JSON.
        output_dir: Directory to write tree JSON.
        txt_dir: Directory to write text preview.

    Returns:
        Dict with ``tree`` and ``toc`` keys.
    """
    input_path_obj = Path(input_path)
    doc_id = input_path_obj.stem

    elements = json.loads(input_path_obj.read_text(encoding="utf-8"))
    return build_tree(elements, output_dir, txt_dir, doc_id)