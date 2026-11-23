#!/usr/bin/env python3
"""Unit tests for get_json_tree.py - especially image_footnote handling."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(__file__))
from get_json_tree import construct_json_tree


def test_orphan_image_footnote_not_lost():
    """Test that image_footnote blocks without a parent image are still included in the tree.
    
    This tests the fix for the bug where image_footnote blocks with image=-1
    (no parent image linkage) were completely dropped from the output.
    """
    # Create a minimal inference output with:
    # - 1 text block (id=0)
    # - 1 image block (id=1, image=-1, no title before it)
    # - 1 image_footnote (id=2, image=-1, orphan - not linked to any image)
    elements = [
        {
            "type": "text",
            "content": "Hello world",
            "bbox": [0.1, 0.1, 0.5, 0.2],
            "page": 1,
            "id": 0,
            "contd": -1,
            "image": -1,
        },
        {
            "type": "image",
            "content": None,
            "bbox": [0.1, 0.3, 0.5, 0.6],
            "page": 1,
            "id": 1,
            "image": -1,
        },
        {
            "type": "image_footnote",
            "content": "This is a footnote for the image",
            "bbox": [0.1, 0.65, 0.5, 0.7],
            "page": 1,
            "id": 2,
            "image": -1,  # Not linked to any parent image
        },
    ]

    with tempfile.TemporaryDirectory() as tmpdir:
        input_file = os.path.join(tmpdir, "test.json")
        output_dir = os.path.join(tmpdir, "out")
        txt_dir = os.path.join(tmpdir, "txt")
        os.makedirs(output_dir, exist_ok=True)
        os.makedirs(txt_dir, exist_ok=True)

        with open(input_file, "w", encoding="utf-8") as f:
            json.dump(elements, f)

        construct_json_tree(input_file, output_dir, txt_dir)

        # Read output
        output_file = os.path.join(output_dir, "test.json")
        with open(output_file, "r", encoding="utf-8") as f:
            tree = json.load(f)["tree"]

        # Search for image_footnote in tree
        def find_by_type(node, target_type):
            results = []
            if node.get("type") == target_type:
                results.append(node)
            for child in node.get("children", []):
                results.extend(find_by_type(child, target_type))
            return results

        footnotes = find_by_type(tree, "image_footnote")
        images = find_by_type(tree, "image")

        assert len(images) == 1, f"Expected 1 image, got {len(images)}"
        assert len(footnotes) == 1, f"Expected 1 image_footnote, got {len(footnotes)}"
        assert footnotes[0]["content"] == "This is a footnote for the image"
        print("  PASS: orphan image_footnote preserved")


def test_no_title_document_images_not_lost():
    """Test that images are included even when the document has no title blocks.
    
    This tests the fix for the bug where find_former_title returns 0 when
    no titles exist, causing get_node_by_id to return None and all visual
    components to be dropped.
    """
    elements = [
        {
            "type": "text",
            "content": "Some text without any title",
            "bbox": [0.1, 0.1, 0.5, 0.2],
            "page": 1,
            "id": 0,
            "contd": -1,
            "image": -1,
        },
        {
            "type": "image",
            "content": None,
            "bbox": [0.1, 0.3, 0.5, 0.6],
            "page": 1,
            "id": 1,
            "image": -1,
        },
    ]

    with tempfile.TemporaryDirectory() as tmpdir:
        input_file = os.path.join(tmpdir, "test.json")
        output_dir = os.path.join(tmpdir, "out")
        txt_dir = os.path.join(tmpdir, "txt")
        os.makedirs(output_dir, exist_ok=True)
        os.makedirs(txt_dir, exist_ok=True)

        with open(input_file, "w", encoding="utf-8") as f:
            json.dump(elements, f)

        construct_json_tree(input_file, output_dir, txt_dir)

        output_file = os.path.join(output_dir, "test.json")
        with open(output_file, "r", encoding="utf-8") as f:
            tree = json.load(f)["tree"]

        def find_by_type(node, target_type):
            results = []
            if node.get("type") == target_type:
                results.append(node)
            for child in node.get("children", []):
                results.extend(find_by_type(child, target_type))
            return results

        images = find_by_type(tree, "image")
        assert len(images) == 1, f"Expected 1 image, got {len(images)}"
        print("  PASS: image in no-title document preserved")


def test_orphan_table_footnote_not_lost():
    """Test that table_footnote blocks without a parent table are also preserved."""
    elements = [
        {
            "type": "text",
            "content": "Intro text",
            "bbox": [0.1, 0.1, 0.5, 0.2],
            "page": 1,
            "id": 0,
            "contd": -1,
            "image": -1,
        },
        {
            "type": "table_footnote",
            "content": "Source: Company Report 2024",
            "bbox": [0.1, 0.3, 0.5, 0.35],
            "page": 1,
            "id": 1,
            "image": -1,
        },
    ]

    with tempfile.TemporaryDirectory() as tmpdir:
        input_file = os.path.join(tmpdir, "test.json")
        output_dir = os.path.join(tmpdir, "out")
        txt_dir = os.path.join(tmpdir, "txt")
        os.makedirs(output_dir, exist_ok=True)
        os.makedirs(txt_dir, exist_ok=True)

        with open(input_file, "w", encoding="utf-8") as f:
            json.dump(elements, f)

        construct_json_tree(input_file, output_dir, txt_dir)

        output_file = os.path.join(output_dir, "test.json")
        with open(output_file, "r", encoding="utf-8") as f:
            tree = json.load(f)["tree"]

        def find_by_type(node, target_type):
            results = []
            if node.get("type") == target_type:
                results.append(node)
            for child in node.get("children", []):
                results.extend(find_by_type(child, target_type))
            return results

        footnotes = find_by_type(tree, "table_footnote")
        assert len(footnotes) == 1, f"Expected 1 table_footnote, got {len(footnotes)}"
        assert footnotes[0]["content"] == "Source: Company Report 2024"
        print("  PASS: orphan table_footnote preserved")


def test_orphan_image_caption_not_lost():
    """Test that image_caption blocks without a parent image are preserved as standalone components."""
    elements = [
        {
            "type": "text",
            "content": "Intro paragraph",
            "bbox": [0.1, 0.1, 0.5, 0.2],
            "page": 1,
            "id": 0,
            "contd": -1,
            "image": -1,
        },
        {
            "type": "image_caption",
            "content": "Figure: System Architecture",
            "bbox": [0.1, 0.3, 0.5, 0.35],
            "page": 1,
            "id": 1,
            "image": -1,  # Not linked to any parent image
        },
    ]

    with tempfile.TemporaryDirectory() as tmpdir:
        input_file = os.path.join(tmpdir, "test.json")
        output_dir = os.path.join(tmpdir, "out")
        txt_dir = os.path.join(tmpdir, "txt")
        os.makedirs(output_dir, exist_ok=True)
        os.makedirs(txt_dir, exist_ok=True)

        with open(input_file, "w", encoding="utf-8") as f:
            json.dump(elements, f)

        construct_json_tree(input_file, output_dir, txt_dir)

        output_file = os.path.join(output_dir, "test.json")
        with open(output_file, "r", encoding="utf-8") as f:
            tree = json.load(f)["tree"]

        def find_by_type(node, target_type):
            results = []
            if node.get("type") == target_type:
                results.append(node)
            for child in node.get("children", []):
                results.extend(find_by_type(child, target_type))
            return results

        captions = find_by_type(tree, "image_caption")
        assert len(captions) == 1, f"Expected 1 image_caption, got {len(captions)}"
        assert captions[0]["content"] == "Figure: System Architecture"
        assert captions[0]["title"] == "Figure: System Architecture"
        print("  PASS: orphan image_caption preserved")


def test_orphan_table_caption_not_lost():
    """Test that table_caption blocks without a parent table are preserved as standalone components."""
    elements = [
        {
            "type": "text",
            "content": "Some text content",
            "bbox": [0.1, 0.1, 0.5, 0.2],
            "page": 1,
            "id": 0,
            "contd": -1,
            "image": -1,
        },
        {
            "type": "table_caption",
            "content": "Table 1: Revenue by Quarter",
            "bbox": [0.1, 0.3, 0.5, 0.35],
            "page": 1,
            "id": 1,
            "image": -1,  # Not linked to any parent table
        },
    ]

    with tempfile.TemporaryDirectory() as tmpdir:
        input_file = os.path.join(tmpdir, "test.json")
        output_dir = os.path.join(tmpdir, "out")
        txt_dir = os.path.join(tmpdir, "txt")
        os.makedirs(output_dir, exist_ok=True)
        os.makedirs(txt_dir, exist_ok=True)

        with open(input_file, "w", encoding="utf-8") as f:
            json.dump(elements, f)

        construct_json_tree(input_file, output_dir, txt_dir)

        output_file = os.path.join(output_dir, "test.json")
        with open(output_file, "r", encoding="utf-8") as f:
            tree = json.load(f)["tree"]

        def find_by_type(node, target_type):
            results = []
            if node.get("type") == target_type:
                results.append(node)
            for child in node.get("children", []):
                results.extend(find_by_type(child, target_type))
            return results

        captions = find_by_type(tree, "table_caption")
        assert len(captions) == 1, f"Expected 1 table_caption, got {len(captions)}"
        assert captions[0]["content"] == "Table 1: Revenue by Quarter"
        assert captions[0]["title"] == "Table 1: Revenue by Quarter"
        print("  PASS: orphan table_caption preserved")


def test_caption_as_child_of_parent_image():
    """Test that image_caption linked to a parent image is now an independent child node.

    When an image_caption has image=<parent_id>, it is created as an independent
    child node under the parent visual component, preserving its full block structure
    (type, content, title, location, block_index, block_ids, children).
    """
    elements = [
        {
            "type": "text",
            "content": "Introduction",
            "bbox": [0.1, 0.1, 0.5, 0.2],
            "page": 1,
            "id": 0,
            "contd": -1,
            "image": -1,
        },
        {
            "type": "image",
            "content": None,
            "bbox": [0.1, 0.3, 0.5, 0.6],
            "page": 1,
            "id": 1,
            "image": -1,
        },
        {
            "type": "image_caption",
            "content": "Caption for the image above",
            "bbox": [0.1, 0.65, 0.5, 0.7],
            "page": 1,
            "id": 2,
            "image": 1,  # Linked to image id=1
        },
    ]

    with tempfile.TemporaryDirectory() as tmpdir:
        input_file = os.path.join(tmpdir, "test.json")
        output_dir = os.path.join(tmpdir, "out")
        txt_dir = os.path.join(tmpdir, "txt")
        os.makedirs(output_dir, exist_ok=True)
        os.makedirs(txt_dir, exist_ok=True)

        with open(input_file, "w", encoding="utf-8") as f:
            json.dump(elements, f)

        construct_json_tree(input_file, output_dir, txt_dir)

        output_file = os.path.join(output_dir, "test.json")
        with open(output_file, "r", encoding="utf-8") as f:
            tree = json.load(f)["tree"]

        def find_by_type(node, target_type):
            results = []
            if node.get("type") == target_type:
                results.append(node)
            for child in node.get("children", []):
                results.extend(find_by_type(child, target_type))
            return results

        images = find_by_type(tree, "image")
        captions = find_by_type(tree, "image_caption")

        # Image should exist
        assert len(images) == 1, f"Expected 1 image, got {len(images)}"
        # Caption should be a child of the image
        assert len(captions) == 1, f"Expected 1 image_caption as child, got {len(captions)}"
        # The caption should be in the image's children
        assert len(images[0].get("children", [])) >= 1, "Expected image to have children"
        # Find the caption in the image's direct children
        child_caption = None
        for child in images[0].get("children", []):
            if child.get("type") == "image_caption":
                child_caption = child
                break
        assert child_caption is not None, "Expected image_caption as direct child of image"
        assert child_caption["content"] == "Caption for the image above"
        assert child_caption["title"] == "Caption for the image above"
        assert child_caption["block_index"] == [2]
        assert child_caption["children"] == []
        print("  PASS: caption is independent child node of parent image")


def test_split_clauses_into_nodes():
    """Test that clause-level text (X.0.Y) is split into child nodes.

    A chapter text node whose content holds several numbered paragraphs
    (3.0.1, 3.0.2, ...) plus a preamble should be carved into one child node
    per clause, with titles/traceability taken from the linked TOC clause
    entries.  The parent keeps only its preamble, and the operation is
    idempotent.
    """
    from get_json_tree import split_clauses_into_nodes

    chapter_node_id = "chapter-node-1"
    tree = {
        "type": "root",
        "title": "",
        "content": "",
        "level": -1,
        "node_id": "root-node",
        "children": [
            {
                "type": "text",
                "title": "3 基 本 规 定",
                "content": (
                    "本章规定了基本要求。<|txt_split|>"
                    "3 0 1 电气设备应按本标准进行交流耐压试验<|txt_split|>"
                    "1 交流耐压试验持续时间应为1min<|txt_split|>"
                    "3 0 2 进行绝缘试验时宜将设备分离单独试验<|txt_split|>"
                    "3 0 3 油浸式变压器的绝缘试验应在充满合格油后进行"
                ),
                "level": 1,
                "location": [{"bbox": [0.1, 0.1, 0.9, 0.2], "page": 15}],
                "block_index": [1, 2, 3, 4, 5],
                "block_ids": ["s1", "s2", "s3", "s4", "s5"],
                "node_id": chapter_node_id,
                "children": [],
            }
        ],
    }
    toc_data = {
        "entries": [
            {
                "source": "clause",
                "numbering": "3.0.1",
                "title": "3.0.1 电气设备应按本标准进行交流耐压试验",
                "page": 15,
                "block_index": 2,
                "block_id": "s2",
                "bbox": [0.1, 0.2, 0.9, 0.3],
                "node_ids": [chapter_node_id],
            },
            {
                "source": "clause",
                "numbering": "3.0.2",
                "title": "3.0.2 进行绝缘试验时",
                "page": 15,
                "block_index": 4,
                "block_id": "s4",
                "bbox": [0.1, 0.4, 0.9, 0.5],
                "node_ids": [chapter_node_id],
            },
            {
                "source": "clause",
                "numbering": "3.0.3",
                "title": "3.0.3 油浸式变压器的绝缘试验",
                "page": 15,
                "block_index": 5,
                "block_id": "s5",
                "bbox": [0.1, 0.6, 0.9, 0.7],
                "node_ids": [chapter_node_id],
            },
        ]
    }

    split_clauses_into_nodes(tree, toc_data)

    chapter = tree["children"][0]
    # Parent keeps only the preamble.
    assert chapter["content"] == "本章规定了基本要求。", (
        f"Expected preamble only, got {chapter['content']!r}"
    )
    # Three clause children, in order.
    clause_children = [c for c in chapter["children"] if c.get("type") == "text"]
    assert len(clause_children) == 3, f"Expected 3 clause children, got {len(clause_children)}"
    assert [c["title"] for c in clause_children] == [
        "3.0.1 电气设备应按本标准进行交流耐压试验",
        "3.0.2 进行绝缘试验时",
        "3.0.3 油浸式变压器的绝缘试验",
    ]
    # Clause 3.0.1 keeps its ordered-list sub-item in the content.
    assert "1 交流耐压试验持续时间应为1min" in clause_children[0]["content"]
    # Traceability comes from the TOC entry.
    assert clause_children[0]["block_index"] == [2]
    assert clause_children[0]["block_ids"] == ["s2"]
    assert clause_children[0]["location"] == [{"bbox": [0.1, 0.2, 0.9, 0.3], "page": 15}]
    assert clause_children[0]["level"] == 2

    # Idempotency: a second pass must not create more nodes.
    before = len(chapter["children"])
    split_clauses_into_nodes(tree, toc_data)
    assert len(chapter["children"]) == before, "split_clauses_into_nodes is not idempotent"
    print("  PASS: clause-level text split into child nodes (idempotent)")


def test_split_clauses_single_clause_untouched():
    """A text node with fewer than two clause starts is left untouched."""
    from get_json_tree import split_clauses_into_nodes

    chapter_node_id = "chapter-node-2"
    tree = {
        "type": "root",
        "title": "",
        "content": "",
        "level": -1,
        "node_id": "root-node",
        "children": [
            {
                "type": "text",
                "title": "1 总则",
                "content": "1 0 1 为适应电气装置安装工程的需要制定本标准",
                "level": 1,
                "location": [{"bbox": [0.1, 0.1, 0.9, 0.2], "page": 12}],
                "block_index": [1, 2],
                "block_ids": ["s1", "s2"],
                "node_id": chapter_node_id,
                "children": [],
            }
        ],
    }
    toc_data = {
        "entries": [
            {
                "source": "clause",
                "numbering": "1.0.1",
                "title": "1.0.1 为适应电气装置安装工程",
                "page": 12,
                "block_index": 2,
                "block_id": "s2",
                "bbox": [0.1, 0.2, 0.9, 0.3],
                "node_ids": [chapter_node_id],
            }
        ]
    }

    split_clauses_into_nodes(tree, toc_data)

    chapter = tree["children"][0]
    # Only one clause -> no split, content and children unchanged.
    assert chapter["content"] == "1 0 1 为适应电气装置安装工程的需要制定本标准"
    assert chapter["children"] == []
    print("  PASS: single-clause node left untouched")


def test_split_clauses_without_toc_entries():
    """A node with clause starts but no TOC entries is still split.

    Back-matter such as the 修订说明 section references clauses (X.0.Y) that are
    not listed in the TOC.  The split must still happen, with titles synthesized
    from the clause text and no traceability (empty block_ids/location).
    """
    from get_json_tree import split_clauses_into_nodes

    node_id = "revision-node-1"
    tree = {
        "type": "root",
        "title": "",
        "content": "",
        "level": -1,
        "node_id": "root-node",
        "children": [
            {
                "type": "text",
                "title": "3 基 本 规 定",
                "content": (
                    "3 0 1 本条中的进行交流耐压试验是指进行工频交流或直流耐压试验"
                    "<|txt_split|>"
                    "3 0 3 本条对变压器注油后绝缘试验前的静置时间的规定"
                ),
                "level": 2,
                "location": [{"bbox": [0.1, 0.1, 0.9, 0.2], "page": 60}],
                "block_index": [1, 2],
                "block_ids": ["s1", "s2"],
                "node_id": node_id,
                "children": [],
            }
        ],
    }
    # No clause entries at all (e.g. back-matter not covered by the TOC).
    toc_data = {"entries": []}

    split_clauses_into_nodes(tree, toc_data)

    chapter = tree["children"][0]
    assert chapter["content"] == "", "preamble should be empty"
    clause_children = [c for c in chapter["children"] if c.get("type") == "text"]
    assert len(clause_children) == 2, f"Expected 2 clause children, got {len(clause_children)}"
    # Titles are synthesized from the clause text (number + descriptor).
    assert clause_children[0]["title"].startswith("3.0.1")
    assert clause_children[1]["title"].startswith("3.0.3")
    # No TOC entry -> no traceability.
    assert clause_children[0]["block_index"] == []
    assert clause_children[0]["location"] == []
    assert clause_children[0]["level"] == 3  # parent level 2 + 1
    print("  PASS: clause split without TOC entries (content-generated titles)")


def test_front_matter_excluded_from_body_tree():
    """Cover / half-title front matter must not leak into the body tree.

    Regression for Q/GDW 11651: the cover's full title and the half-title's
    standard number ("Q/GDW 11651.1—2017") were captured as spurious top-level
    nodes (the standard number even became a "Default Title" node).  Only toc /
    copyright / cover / half_title pages are front matter; foreword and body
    chapters must be kept.
    """
    from get_json_tree import build_tree_from_raw

    def _blk(btype, content, page, page_type, level=-1):
        return {"id": page * 100 + abs(hash(content)) % 100, "type": btype,
                "content": content, "level": level, "page": page,
                "page_type": page_type, "bbox": [0.1, 0.1, 0.9, 0.2],
                "contd": -1, "image": -1, "block_id": 0}

    elements = [
        _blk("title", "变电站设备验收规范 第1部分：油浸式变压器（电抗器）", 1, "cover", level=1),
        _blk("text", "Q/GDW 11651.1—2017", 2, "half_title"),
        _blk("title", "前 言", 4, "foreword", level=1),
        _blk("text", "为规范变电站内变压器的验收，特制定本部分。", 4, "foreword"),
        _blk("title", "1 范围", 5, "chapter_start", level=1),
        _blk("text", "本部分规定了变电站设备验收的要求。", 5, "chapter_start"),
        _blk("title", "2 规范性引用文件", 5, "chapter_start", level=1),
        _blk("text", "下列文件对于本文件的应用是必不可少的。", 5, "chapter_start"),
    ]
    out = build_tree_from_raw({"blocks": elements,
                               "toc": {"ranges": [], "entries": []}, "metadata": {}})
    top_titles = [c.get("title") for c in out["tree"].get("children", [])]

    assert "Default Title" not in top_titles, top_titles
    assert not any("变电站设备验收规范" in (t or "") for t in top_titles), top_titles
    assert not any("Q/GDW" in (t or "") for t in top_titles), top_titles
    assert "前 言" in top_titles, top_titles
    # R10 转正默认包(全局路径): 编号信号把"1 范围/2 规范性引用文件"按
    # depth=1 归位 L2(嵌套在"前 言"下)而非平铺顶层。回归目标(封面/
    # 半扉页不泄漏、无 Default Title)不变;层级钉在树内而非顶层列表。
    body = out["tree"]["children"][0]["children"]
    assert {c.get("title") for c in body} >= {"1 范围", "2 规范性引用文件"}, body
    print("  PASS: front matter (cover/half_title) excluded from body tree")


def test_plain_chapter_not_merged_with_preceding_title():
    """A plain top-level chapter ("1 范围") must not be merged into the
    preceding title.  Regression for Q/GDW 11651: the full document title on
    the first body page swallowed "1 范围" because the merge regex did not
    recognize a plain "N " chapter as numbered.  Continuation fragments (no
    numbering) and 4-digit years must still merge.
    """
    from get_json_tree import _merge_adjacent_titles

    def _t(content):
        return {"type": "title", "content": content, "level": 1, "page": 4,
                "bbox": [0.1, 0.1, 0.9, 0.2], "block_index": [1], "id": 1}

    # Plain "N " chapter is a new heading -> NOT merged
    r = _merge_adjacent_titles([_t("变电站设备验收规范 第 1部分：油浸式变压器（电抗器）"),
                                _t("1 范围")])
    assert [e["content"] for e in r] == [
        "变电站设备验收规范 第 1部分：油浸式变压器（电抗器）", "1 范围"], r
    # CJK directly after the number (no space) is also a chapter -> NOT merged
    r2 = _merge_adjacent_titles([_t("某某规范"), _t("2 规范性引用文件")])
    assert len(r2) == 2, r2
    # Continuation fragment (no numbering) -> merged
    r3 = _merge_adjacent_titles([_t("第 1篇"), _t("液压技术基础")])
    assert len(r3) == 1 and r3[0]["content"] == "第 1篇 液压技术基础", r3
    # 4-digit year is not a chapter number -> merged
    r4 = _merge_adjacent_titles([_t("GB/T 1234"), _t("2017 版")])
    assert len(r4) == 1, r4
    print("  PASS: plain 'N ' chapter not merged; fragments/years still merge")


def test_document_title_not_leaked_as_body_node():
    """The document's own title must not become a spurious body node.

    Regression for Q/GDW 11651: the full document title reappears as a running
    subtitle on the first body page and is misclassified as a heading by the
    VLM, creating a fake top-level node.  Title blocks that closely match the
    resolved document title are dropped, while real chapters are kept.
    """
    from get_json_tree import build_tree_from_raw

    doc_title = "变电站设备验收规范 第1部分：油浸式变压器（电抗器）"

    def _blk(btype, content, page, page_type, level=-1):
        return {"id": page * 100 + abs(hash(content)) % 100, "type": btype,
                "content": content, "level": level, "page": page,
                "page_type": page_type, "bbox": [0.1, 0.1, 0.9, 0.2],
                "contd": -1, "image": -1, "block_id": 0}

    elements = [
        # Full doc title leaked onto the first body page (VLM mislabels it a title)
        _blk("title", "变电站设备验收规范 第 1部分：油浸式变压器（电抗器）", 5, "chapter_start", level=1),
        _blk("title", "1 范围", 5, "chapter_start", level=1),
        _blk("text", "本部分规定了变电站设备验收的要求。", 5, "chapter_start"),
        _blk("title", "2 规范性引用文件", 5, "chapter_start", level=1),
        _blk("text", "下列文件对于本文件的应用是必不可少的。", 5, "chapter_start"),
    ]
    out = build_tree_from_raw({"blocks": elements,
                               "toc": {"ranges": [], "entries": []},
                               "metadata": {"title": doc_title}})
    top_titles = [c.get("title") for c in out["tree"].get("children", [])]

    assert not any("变电站设备验收规范" in (t or "") for t in top_titles), top_titles
    assert "1 范围" in top_titles, top_titles
    assert "2 规范性引用文件" in top_titles, top_titles
    print("  PASS: document title not leaked as a body node; chapters kept")


def test_supplements_flat_list_default_out_of_tree():
    """R13: supplement (header/footer/page_number) nodes live in the dedicated
    flat list ``supplements`` at the result top level and are NOT written into
    the tree anymore (default pack: tree.supplement_nodes_in_tree=false).

    Regression for the 威海市志 push flow: page furniture was 82% of the
    root's children and every downstream consumer had to filter it itself.
    Setting the knob back to true restores the R12 double-write behavior
    without a code change (retoc rollback switch).
    """
    from get_json_tree import build_tree_from_raw
    from toc_rules import use_pack

    elements = [
        {"type": "title", "content": "第一章 总则", "level": 1, "bbox": [0.1, 0.1, 0.5, 0.2], "page": 3, "id": 0, "contd": -1, "image": -1},
        {"type": "text", "content": "正文内容。", "bbox": [0.1, 0.25, 0.5, 0.4], "page": 3, "id": 1, "contd": -1, "image": -1},
        {"type": "text", "content": "威海市志", "source_label": "header", "bbox": [0.1, 0.02, 0.3, 0.05], "page": 3, "id": 2, "contd": -1, "image": -1},
        {"type": "text", "content": "3", "source_label": "page_number", "bbox": [0.45, 0.95, 0.55, 0.98], "page": 3, "id": 3, "contd": -1, "image": -1},
        {"type": "text", "content": "· 3 ·", "source_label": "footer", "bbox": [0.4, 0.96, 0.6, 0.98], "page": 4, "id": 4, "contd": -1, "image": -1},
    ]
    out = build_tree_from_raw({"blocks": elements, "toc": {"ranges": [], "entries": []}})

    supplements = out["supplements"]
    assert len(supplements) == 3, f"expected 3 supplements, got {len(supplements)}"
    types = sorted(s["type"] for s in supplements)
    assert types == ["footer", "header", "page_number"], types
    header = next(s for s in supplements if s["type"] == "header")
    assert header["content"] == "威海市志", header
    assert header["location"][0]["page"] == 3, header

    # R13 default: no placeholder titles in the tree, but the flat list keeps
    # every node with its content.
    tree_supp = [c for c in out["tree"]["children"] if c.get("type") in ("header", "footer", "page_number")]
    assert tree_supp == [], f"page furniture leaked into the tree: {tree_supp}"
    titles = [c.get("title") or "" for c in out["tree"]["children"]]
    assert not any("Page " in t for t in titles), titles

    # Rollback knob: the R12 double-write is one override away.
    with use_pack({"tree": {"supplement_nodes_in_tree": True}}):
        out2 = build_tree_from_raw({"blocks": elements, "toc": {"ranges": [], "entries": []}})
    tree_supp2 = [c for c in out2["tree"]["children"] if c.get("type") in ("header", "footer", "page_number")]
    assert len(tree_supp2) == 3, f"rollback knob lost tree furniture: {tree_supp2}"
    supp2 = out2["supplements"]
    assert len(supp2) == 3
    tree_ids = {id(n) for n in tree_supp2}
    assert all(id(s) in tree_ids for s in supp2), "supplements list diverged from tree children"


if __name__ == "__main__":
    print("Running get_json_tree tests...")
    test_orphan_image_footnote_not_lost()
    test_no_title_document_images_not_lost()
    test_orphan_table_footnote_not_lost()
    test_orphan_image_caption_not_lost()
    test_orphan_table_caption_not_lost()
    test_caption_as_child_of_parent_image()
    test_split_clauses_into_nodes()
    test_split_clauses_single_clause_untouched()
    test_split_clauses_without_toc_entries()
    test_front_matter_excluded_from_body_tree()
    test_plain_chapter_not_merged_with_preceding_title()
    test_document_title_not_leaked_as_body_node()
    test_supplements_flat_list_default_out_of_tree()
    print("All tests passed!")
