#!/usr/bin/env python3
"""Regression tests for upstream issue opendatalab/MinerU-Popo#11 —
'MineruReader drops img_path when normalizing image blocks'.

The issue required img_path to survive the whole 3-step pipeline:
  1. NormalizedBlock carries img_path (reader populates it)
  2. label_normalization / run_inference output keeps it on image blocks
  3. get_json_tree copies it onto the tree's image node

Fixes verified here:
- v2 middle route: meta['img_path'] populated by _read_new_block, and the
  'images/' prefix normalization holds (9335ad54/8b9a8bd5, already in master).
- Legacy field route GAP: set_visual_metadata/enrich_visual_blocks populate
  the NormalizedBlock.img_path FIELD while meta stays empty; to_popo_block
  used to read ONLY meta and silently dropped the field-only path. This
  change bridges `meta.get('img_path') or self.img_path`.

Regression set: test_img_path_regression (constructed fixtures, 8 samples,
sourced from issue #11's reproduction + local build). No model needed.
"""

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from label_normalization import MineruReader, NormalizedBlock, set_visual_metadata  # noqa: E402
from get_json_tree import build_tree_from_raw  # noqa: E402

PASS = 0
FAIL = 0


def check(name, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def _mk_middle(doc_root, image_path):
    """Minimal docvortex MiddleJson v2.0 with one image parent block."""
    middle = {
        "pages": [{
            "page_idx": 0,
            "blocks": [{
                "type": "image",
                "bbox": [0.51, 0.11, 0.91, 0.29],
                "block_id": "550e8400-e29b-41d4-a716-446655440000",
                "content": [{
                    "type": "image_body",
                    "content": [{"type": "text", "content": ""}],
                    "bbox": [0.51, 0.11, 0.91, 0.29],
                    "image_path": image_path,
                }],
            }],
        }],
    }
    os.makedirs(doc_root, exist_ok=True)
    with open(os.path.join(doc_root, "middle_json.json"), "w") as f:
        json.dump(middle, f)


def main():
    # 1. Reader v2 route: img_path survives normalization into the popo block.
    with tempfile.TemporaryDirectory() as tmpdir:
        _mk_middle(tmpdir, "f4d4cd06e8da.jpg")  # no 'images/' prefix
        result = MineruReader(tmpdir).read_doc("doc1")
        blocks = [b for b in result.blocks if b.popo_type == "image"]
        check("#11: reader finds the image block", len(blocks) == 1,
              f"blocks={result.blocks}")
        if blocks:
            popo = blocks[0].to_popo_block()
            check("#11: to_popo_block carries img_path (v2 meta route)",
                  popo.get("img_path") == "images/f4d4cd06e8da.jpg",
                  f"img_path={popo.get('img_path')!r}")
            check("#11: block_id kept for traceability",
                  popo.get("block_id") == "550e8400-e29b-41d4-a716-446655440000")

    # 2. Legacy field route (set_visual_metadata): the fixed gap.
    block = NormalizedBlock(
        block_index="doc1:1", page=1, bbox=[0.5, 0.1, 0.9, 0.3],
        type="image", content="", order=1, popo_type="image",
    )
    set_visual_metadata(block, {"img_path": "images/legacy.jpg"})
    check("#11: set_visual_metadata populates the field",
          block.img_path == "images/legacy.jpg")
    check("#11: to_popo_block bridges the field when meta is empty (fix)",
          block.to_popo_block().get("img_path") == "images/legacy.jpg")

    # 3. meta still wins / coexists: unchanged behavior.
    block2 = NormalizedBlock(
        block_index="doc1:2", page=1, bbox=[0.5, 0.1, 0.9, 0.3],
        type="image", content="", order=2, popo_type="image",
        meta={"img_path": "images/meta.jpg"},
    )
    block2.img_path = "images/field.jpg"
    check("#11: meta route unchanged (meta wins over field)",
          block2.to_popo_block().get("img_path") == "images/meta.jpg")

    # 4. Tree stage: img_path on the image block reaches the tree node.
    elements = [
        {
            "type": "text", "content": "Hello world", "bbox": [0.1, 0.1, 0.5, 0.2],
            "page": 1, "id": 1, "contd": -1, "image": -1,
        },
        {
            "type": "image", "content": None, "bbox": [0.1, 0.3, 0.5, 0.6],
            "page": 1, "id": 2, "image": -1,
            "img_path": "images/tree_target.jpg",
        },
    ]
    output = build_tree_from_raw({"blocks": elements, "toc": {}})

    def _iter(node):
        yield node
        for child in node.get("children") or []:
            yield from _iter(child)

    tree_nodes = [n for n in _iter(output["tree"]) if n.get("type") == "image"]
    check("#11: tree has the image node", len(tree_nodes) >= 1,
          f"nodes={[n.get('type') for n in _iter(output['tree'])]}")
    if tree_nodes:
        check("#11: tree node carries img_path (stage 3)",
              tree_nodes[0].get("img_path") == "images/tree_target.jpg",
              f"img_path={tree_nodes[0].get('img_path')!r}")

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
