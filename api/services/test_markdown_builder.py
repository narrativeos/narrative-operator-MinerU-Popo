"""Tests for api/services/markdown_builder.py (tree -> Markdown rendering)."""

import io
import json
import sys
import zipfile
from pathlib import Path

import pytest

# Make api/ importable when running pytest from the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from api.services.markdown_builder import tree_to_markdown  # noqa: E402


def _node(**kw):
    base = {
        "type": "text",
        "title": "",
        "metadata": "",
        "content": "",
        "level": -1,
        "location": [],
        "block_ids": [],
        "block_index": [],
        "children": [],
    }
    base.update(kw)
    return base


def _root(*children):
    return _node(type="root", level=0, children=list(children))


class TestHeadings:
    def test_heading_levels_1_to_6(self):
        tree = _root(
            _node(title="Chapter One", level=1, content=""),
            _node(title="Section 1.1", level=2, content=""),
            _node(title="Subsection", level=6, content=""),
        )
        md = tree_to_markdown(tree)
        assert "# Chapter One" in md
        assert "## Section 1.1" in md
        assert "###### Subsection" in md

    def test_level_out_of_range_is_not_a_heading(self):
        tree = _root(_node(title="Weird", level=7, content="body"))
        md = tree_to_markdown(tree)
        assert "#" not in md.splitlines()[0]
        assert "body" in md

    def test_placeholder_title_is_not_a_heading(self):
        tree = _root(_node(title="Default Title", level=1, content="body"))
        md = tree_to_markdown(tree)
        assert "Default Title" not in md
        assert "body" in md

    def test_string_level_is_coerced(self):
        # Legacy trees may carry level as a numeric string.
        tree = _root(_node(title="Chapter", level="2", content=""))
        md = tree_to_markdown(tree)
        assert "## Chapter" in md

    def test_heading_with_body_content(self):
        tree = _root(
            _node(title="Authors", level=2, content="Alice Smith<|txt_split|>Bob Jones")
        )
        md = tree_to_markdown(tree)
        lines = md.splitlines()
        assert lines[0] == "## Authors"
        assert "Alice Smith" in md
        assert "Bob Jones" in md


class TestParagraphs:
    def test_txt_split_becomes_paragraphs(self):
        tree = _root(_node(content="para one<|txt_split|>para two<|txt_split|>para three"))
        md = tree_to_markdown(tree)
        assert "para one\n\npara two\n\npara three" in md

    def test_txt_contd_is_joined(self):
        tree = _root(_node(content="first part<|txt_contd|>second part<|txt_split|>next"))
        md = tree_to_markdown(tree)
        assert "first partsecond part" in md
        assert "next" in md

    def test_empty_and_none_content(self):
        assert tree_to_markdown(_root(_node(content=""))) == ""
        assert tree_to_markdown(_root(_node(content="None"))) == ""


class TestTables:
    def test_table_html_embedded_verbatim(self):
        html = "<table><tr><td>a</td><td>b</td></tr></table>"
        tree = _root(_node(type="table", title="Table 1", content=html))
        md = tree_to_markdown(tree)
        assert "**Table 1**" in md
        assert html in md

    def test_table_without_title(self):
        html = "<table><tr><td>x</td></tr></table>"
        tree = _root(_node(type="table", content=html))
        md = tree_to_markdown(tree)
        assert html in md
        assert "**" not in md


class TestImages:
    def test_image_with_path_and_caption(self):
        tree = _root(_node(type="image", title="Fig. 1 A cell.", img_path="images/fig1.jpg"))
        md = tree_to_markdown(tree)
        assert "![Fig. 1 A cell.](images/fig1.jpg)" in md

    def test_image_without_path_falls_back_to_caption(self):
        tree = _root(_node(type="image", title="Fig. 1 A cell."))
        md = tree_to_markdown(tree)
        assert "*Fig. 1 A cell.*" in md

    def test_image_without_path_or_title_is_skipped(self):
        assert tree_to_markdown(_root(_node(type="image"))) == ""


class TestSkippedNodes:
    @pytest.mark.parametrize("n_type", ["page_number", "header", "footer", "page_footnote"])
    def test_layout_noise_is_skipped(self, n_type):
        tree = _root(_node(type=n_type, title="Page 1 - header", content="noise"))
        md = tree_to_markdown(tree)
        assert md == ""


class TestStructure:
    def test_nested_children(self):
        tree = _root(
            _node(title="Chapter", level=1, content=""),
            _node(title="Section", level=2, content="body text"),
            _node(title="Chapter Two", level=1, content=""),
        )
        md = tree_to_markdown(tree)
        assert md.index("# Chapter") < md.index("## Section") < md.index("body text") < md.index("# Chapter Two")

    def test_blank_lines_collapsed(self):
        tree = _root(
            _node(content="a"),
            _node(content=""),
            _node(content="b"),
        )
        md = tree_to_markdown(tree)
        assert "\n\n\n" not in md
        assert md.endswith("\n")

    def test_real_tree_smoke(self):
        """Render a real captured tree without crashing and with headings."""
        sample = Path(__file__).resolve().parents[2] / "output_cases" / "trees" / "6.json"
        if not sample.exists():
            pytest.skip("sample tree not available")
        tree = json.loads(sample.read_text(encoding="utf-8"))
        if isinstance(tree, dict) and "tree" in tree:
            tree = tree["tree"]
        md = tree_to_markdown(tree)
        assert md.startswith("#")
        assert "<|txt_split|>" not in md
        assert "<|txt_contd|>" not in md


class TestResultZip:
    def test_build_result_zip_contents(self):
        from api.main import _build_result_zip

        payload = {"doc_id": "demo", "status": "success", "tree": {"type": "root"}}
        md = "# Demo\n\nbody\n"
        data = _build_result_zip("demo", payload, md)

        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = sorted(zf.namelist())
            assert names == ["demo.json", "demo.md"]
            assert json.loads(zf.read("demo.json"))["doc_id"] == "demo"
            assert zf.read("demo.md").decode("utf-8") == md

