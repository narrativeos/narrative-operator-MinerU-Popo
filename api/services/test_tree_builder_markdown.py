"""Tests for the markdown.md the tree step writes into the artifact.

``build_tree`` renders the restructured tree to Markdown next to the tree
JSON, so a result artifact carries the same pair of files MinerU ships
(a structured JSON and a Markdown) - with the Markdown following the
hierarchy we rebuilt instead of the OCR's flat one.

``get_json_tree`` is stubbed out: this test is about where the Markdown
lands and what it is rendered from, not about tree building.
"""

import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from api.services.tree_builder import build_tree, build_tree_from_file  # noqa: E402

TREE = {
    "type": "root",
    "title": "",
    "content": "",
    "level": 0,
    "children": [
        {
            "type": "text",
            "title": "第1章 总则",
            "content": "",
            "level": 1,
            "children": [
                {
                    "type": "text",
                    "title": "1.1 适用范围",
                    "content": "本文件适用于<|txt_split|>全部章节。",
                    "level": 2,
                    "children": [],
                }
            ],
        }
    ],
}
EXPECTED_MD = "# 第1章 总则\n\n## 1.1 适用范围\n\n本文件适用于\n\n全部章节。\n"


@pytest.fixture()
def stub_tree(monkeypatch):
    """Make build_tree_from_raw return TREE without importing the pipeline."""
    module = types.ModuleType("get_json_tree")
    module.build_tree_from_raw = lambda raw: {"tree": TREE, "toc": {"ranges": [], "entries": []}}
    monkeypatch.setitem(sys.modules, "get_json_tree", module)
    return TREE


def test_build_tree_writes_markdown_next_to_tree_json(tmp_path, stub_tree):
    result = build_tree({"blocks": []}, str(tmp_path / "tree"), str(tmp_path / "txt"), "demo")

    tree_json = tmp_path / "tree" / "demo.json"
    markdown = tmp_path / "tree" / "markdown.md"
    assert tree_json.is_file()
    assert markdown.is_file()
    assert markdown.read_text(encoding="utf-8") == EXPECTED_MD
    assert Path(result["markdown_path"]) == markdown


def test_build_tree_markdown_matches_the_tree_on_disk(tmp_path, stub_tree):
    """The Markdown and the tree JSON describe the same document."""
    from api.services.markdown_builder import tree_to_markdown

    build_tree({"blocks": []}, str(tmp_path / "tree"), str(tmp_path / "txt"), "demo")
    payload = json.loads((tmp_path / "tree" / "demo.json").read_text(encoding="utf-8"))
    written = (tmp_path / "tree" / "markdown.md").read_text(encoding="utf-8")
    assert written == tree_to_markdown(payload["tree"])


def test_build_tree_from_file_reports_markdown_path(tmp_path, stub_tree):
    source = tmp_path / "inference.json"
    source.write_text(json.dumps({"blocks": [], "toc": {}}), encoding="utf-8")

    result = build_tree_from_file(str(source), str(tmp_path / "tree"), str(tmp_path / "txt"))

    markdown = tmp_path / "tree" / "markdown.md"
    assert Path(result["markdown_path"]) == markdown
    assert markdown.read_text(encoding="utf-8").startswith("# 第1章 总则")


def test_build_tree_creates_the_markdown_for_an_empty_tree(tmp_path, monkeypatch):
    module = types.ModuleType("get_json_tree")
    module.build_tree_from_raw = lambda raw: {
        "tree": {"type": "root", "title": "", "content": "", "level": 0, "children": []},
        "toc": {},
    }
    monkeypatch.setitem(sys.modules, "get_json_tree", module)

    result = build_tree([], str(tmp_path / "tree"), str(tmp_path / "txt"), "empty")

    assert Path(result["markdown_path"]).is_file()
    assert Path(result["markdown_path"]).read_text(encoding="utf-8") == ""
