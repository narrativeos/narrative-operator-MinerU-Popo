"""Archive MinerU-referenced images into the popo result artifact.

The document tree references images through relative ``img_path`` values
(``images/<name>``) that only resolve inside the MinerU output folder the
pipeline read.  When a task requests ``embed_images``, this module copies
every referenced image into the popo artifact directory (next to the tree
JSON), preserving the relative path so the tree and the Markdown rendering
keep working unchanged and the artifact stands on its own — a prerequisite
for downstream renderers (e.g. an EPUB builder) that must not depend on the
MinerU folder staying around.
"""

import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional


def collect_image_paths(tree: Any) -> List[str]:
    """Collect unique relative image paths referenced anywhere in the tree.

    Walks ``children`` recursively and deduplicates while preserving first-seen
    order.  Accepts a node dict or a list of nodes at any level.
    """
    found: List[str] = []
    seen: set = set()

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            path = node.get("img_path")
            if isinstance(path, str):
                path = path.strip()
                if path and path not in seen:
                    seen.add(path)
                    found.append(path)
            for child in node.get("children") or []:
                _walk(child)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(tree)
    return found


def archive_images(
    tree: Any,
    source_root: Optional[Path],
    dest_dir: Path,
) -> Dict[str, List[str]]:
    """Copy every image the tree references into ``dest_dir``.

    Args:
        tree: document tree (node dict or list of nodes).
        source_root: MinerU document root folder holding ``images/`` (None
            when the task has no local MinerU folder, e.g. JSON-source
            tasks — every reference is then reported as missing).
        dest_dir: artifact directory to archive into (the tree dir).  Files
            land at ``dest_dir/<img_path>`` so ``images/...`` references in
            the tree and Markdown resolve against the artifact directory.

    Returns a dict with:
        ``archived``: relative paths successfully copied,
        ``missing``:  references with no file under ``source_root``,
        ``rejected``: references that are absolute or try to escape
            ``source_root`` (``..`` components) and are never copied.
    """
    stats: Dict[str, List[str]] = {"archived": [], "missing": [], "rejected": []}
    for rel in collect_image_paths(tree):
        pure = Path(rel)
        if pure.is_absolute() or ".." in pure.parts:
            stats["rejected"].append(rel)
            continue
        if source_root is None:
            stats["missing"].append(rel)
            continue
        src = source_root / pure
        if not src.is_file():
            stats["missing"].append(rel)
            continue
        dst = dest_dir / pure
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        stats["archived"].append(rel)
    return stats
