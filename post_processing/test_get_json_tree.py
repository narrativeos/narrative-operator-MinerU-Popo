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
    (type, content, title, location, block_ids, source_block_ids, children).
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
        assert child_caption["block_ids"] == [2]
        assert child_caption["children"] == []
        print("  PASS: caption is independent child node of parent image")


if __name__ == "__main__":
    print("Running get_json_tree tests...")
    test_orphan_image_footnote_not_lost()
    test_no_title_document_images_not_lost()
    test_orphan_table_footnote_not_lost()
    test_orphan_image_caption_not_lost()
    test_orphan_table_caption_not_lost()
    test_caption_as_child_of_parent_image()
    print("All tests passed!")
