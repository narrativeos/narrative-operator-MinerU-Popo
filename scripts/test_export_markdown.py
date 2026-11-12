"""Tests for scripts/export_markdown.py (offline markdown.md backfill).

Artifacts written before the pipeline emitted markdown.md - or edited by the
backfill scripts afterwards - get the file regenerated from the tree already
in ``popo_result.json``, with no inference re-run.
"""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))                      # the api package it renders with
sys.path.insert(0, str(ROOT / "scripts"))          # the script itself

import export_markdown                              # noqa: E402
from api.services.markdown_builder import MARKDOWN_FILENAME  # noqa: E402

TREE = {
    "type": "root",
    "title": "",
    "content": "",
    "level": 0,
    "children": [
        {
            "type": "text",
            "title": "3.2 技术要求",
            "content": "设备应满足下列要求。",
            "level": 3,
            "children": [
                {"type": "text", "title": "3.2.1 一般要求", "content": "应符合 GB/T 1.1。",
                 "level": 4, "children": []},
            ],
        }
    ],
}


def _write_result(path: Path, payload: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _run(monkeypatch, capsys, argv):
    monkeypatch.setattr(sys, "argv", ["export_markdown.py", *argv])
    export_markdown.main()
    return capsys.readouterr()


class TestTargets:
    def test_project_dir_finds_popo_result(self, tmp_path, monkeypatch, capsys):
        result = _write_result(tmp_path / "popo" / "popo_result.json",
                               {"doc_id": "demo", "tree": TREE, "toc": {}})

        out = _run(monkeypatch, capsys, [str(tmp_path)])

        markdown = result.parent / MARKDOWN_FILENAME
        assert markdown.is_file()
        assert markdown.read_text(encoding="utf-8") == (
            "### 3.2 技术要求\n\n设备应满足下列要求。\n\n"
            "#### 3.2.1 一般要求\n\n应符合 GB/T 1.1。\n"
        )
        assert "Wrote:" in out.out

    def test_result_file_written_next_to_itself(self, tmp_path, monkeypatch, capsys):
        result = _write_result(tmp_path / "artifacts" / "popo_result.json",
                               {"result": {"tree": TREE}})

        _run(monkeypatch, capsys, [str(result)])

        assert (result.parent / MARKDOWN_FILENAME).is_file()

    def test_tree_file_from_the_build_tree_step(self, tmp_path, monkeypatch, capsys):
        tree_file = _write_result(tmp_path / "tree" / "demo.json",
                                  {"tree": TREE, "toc": {"ranges": []}})

        _run(monkeypatch, capsys, [str(tree_file)])

        assert (tree_file.parent / MARKDOWN_FILENAME).is_file()

    def test_output_option_overrides_the_destination(self, tmp_path, monkeypatch, capsys):
        result = _write_result(tmp_path / "popo" / "popo_result.json", {"tree": TREE})
        target = tmp_path / "out" / "doc.md"

        _run(monkeypatch, capsys, [str(result), "--output", str(target)])

        assert target.is_file()
        assert not (result.parent / MARKDOWN_FILENAME).exists()


class TestModes:
    def test_stdout_prints_and_writes_nothing(self, tmp_path, monkeypatch, capsys):
        result = _write_result(tmp_path / "popo" / "popo_result.json", {"tree": TREE})

        out = _run(monkeypatch, capsys, [str(result), "--stdout"])

        assert out.out.startswith("### 3.2 技术要求")
        assert not (result.parent / MARKDOWN_FILENAME).exists()

    def test_dry_run_reports_without_writing(self, tmp_path, monkeypatch, capsys):
        result = _write_result(tmp_path / "popo" / "popo_result.json", {"tree": TREE})

        out = _run(monkeypatch, capsys, [str(result), "--dry-run"])

        assert not (result.parent / MARKDOWN_FILENAME).exists()
        assert "Would write:" in out.out
        assert "Headings: 2" in out.out

    def test_rerun_is_idempotent(self, tmp_path, monkeypatch, capsys):
        result = _write_result(tmp_path / "popo" / "popo_result.json", {"tree": TREE})
        markdown = result.parent / MARKDOWN_FILENAME

        _run(monkeypatch, capsys, [str(result)])
        first = markdown.read_text(encoding="utf-8")
        _run(monkeypatch, capsys, [str(result)])

        assert markdown.read_text(encoding="utf-8") == first

    def test_renders_the_restructured_levels_not_the_ocr_ones(
        self, tmp_path, monkeypatch, capsys
    ):
        """A node the restructuring demoted renders at its new level."""
        demoted = json.loads(json.dumps(TREE))
        demoted["children"][0]["level"] = 1
        demoted["children"][0]["children"][0]["level"] = 2
        result = _write_result(tmp_path / "popo" / "popo_result.json", {"tree": demoted})

        out = _run(monkeypatch, capsys, [str(result), "--stdout"])

        md = out.out
        assert md.startswith("# 3.2 技术要求")
        assert "\n## 3.2.1 一般要求\n" in md


class TestErrors:
    def test_missing_file(self, tmp_path, monkeypatch, capsys):
        with pytest.raises(FileNotFoundError):
            _run(monkeypatch, capsys, [str(tmp_path / "nope" / "popo_result.json")])

    def test_file_without_a_tree(self, tmp_path, monkeypatch, capsys):
        result = _write_result(tmp_path / "popo" / "popo_result.json", {"doc_id": "demo"})

        with pytest.raises(ValueError, match="No document tree"):
            _run(monkeypatch, capsys, [str(result)])
