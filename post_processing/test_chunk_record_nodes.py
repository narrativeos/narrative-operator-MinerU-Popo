#!/usr/bin/env python3
"""chunk_record node_id annotation: the structural axis rides along (M4-B).

Contract: docs/toc-metadata-schema.md §3 L3. The two axes stay apart:

- the replay axis is untouched: an annotated record still passes
  ``load_chunk_record`` exactly as before (same task, byte-identical prompt);
- the structural axis is additive: ``node_ids`` lists the spine nodes whose
  L2 page attribution overlaps the chunk's recorded pages, in reading order.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from chunk_record import annotate_chunk_records, content_hash, load_chunk_record


def _structure():
    # A(L1, p1-7) > B(L2, p2-4), C(L2, p5-7); D(L1, p8+ open).
    return {
        "schema": "popo.structure",
        "doc_id": "d",
        "head": 1,
        "nodes": [
            {"node_id": "A", "title": "篇一", "level": 1, "parent_id": None,
             "anchors": {"page": 1, "block_ids": []}},
            {"node_id": "B", "title": "章一", "level": 2, "parent_id": "A",
             "anchors": {"page": 2, "block_ids": []}},
            {"node_id": "C", "title": "章二", "level": 2, "parent_id": "A",
             "anchors": {"page": 5, "block_ids": []}},
            {"node_id": "D", "title": "篇二", "level": 1, "parent_id": None,
             "anchors": {"page": 8, "block_ids": []}},
        ],
    }


def _record(raw_doc_dir, name, task, prompt, pages=None, rng=None):
    rec = {"task": task, "prompt": prompt, "raw_response": "ok", "parsed": []}
    if pages is not None:
        rec["pages"] = pages
    if rng is not None:
        rec["range"] = rng
    path = os.path.join(raw_doc_dir, name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, indent=4)
    return path


def test_annotation_follows_pages_and_range_fields(tmp_path):
    _record(str(tmp_path), "title_aaa.json", "title", "p-one",
            pages=[3, 1, 5, 3])                       # de-dup + sort: p1,p3,p5
    _record(str(tmp_path), "contd_bbb.json", "contd", "p-two", rng=[6, 9])
    updated = annotate_chunk_records(str(tmp_path), _structure())
    assert updated == 2

    rec = json.loads((tmp_path / "title_aaa.json").read_text())
    assert rec["node_ids"] == ["A", "B", "C"]         # p1→A, p3→B, p5→C, reading order
    rec = json.loads((tmp_path / "contd_bbb.json").read_text())
    assert rec["node_ids"] == ["C", "D"]              # p6→C, p7→C, p8→D (open end clamps)


def test_annotation_is_idempotent(tmp_path):
    _record(str(tmp_path), "title_aaa.json", "title", "p-one", pages=[2])
    struct = _structure()
    assert annotate_chunk_records(str(tmp_path), struct) == 1
    assert annotate_chunk_records(str(tmp_path), struct) == 0


def test_annotated_records_still_replay(tmp_path):
    """The replay axis must survive the annotation untouched."""
    prompt = "Title Level Analysis: <|id|>b1<|page|>2…"
    name = f"title_{content_hash('title', prompt)[:12]}.json"  # content-addressed name
    _record(str(tmp_path), name, "title", prompt, pages=[2, 3])
    annotate_chunk_records(str(tmp_path), _structure())
    rec = load_chunk_record(str(tmp_path), "title", content_hash("title", prompt), prompt)
    assert rec is not None and rec["raw_response"] == "ok"
    assert rec["node_ids"] == ["B"]


def test_missing_pages_field_and_non_records_are_left_alone(tmp_path):
    _record(str(tmp_path), "title_aaa.json", "title", "p-one")          # no pages/range
    with open(tmp_path / "summary.json", "w", encoding="utf-8") as f:
        json.dump({"note": "summary never annotated"}, f)
    (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
    # only the page-less record is rewritten (empty coverage); broken and
    # summary are skipped outright.
    assert annotate_chunk_records(str(tmp_path), _structure()) == 1
    rec = json.loads((tmp_path / "title_aaa.json").read_text())
    assert rec["node_ids"] == []                                       # covered: nothing
    assert "node_ids" not in json.loads((tmp_path / "summary.json").read_text())
    assert (tmp_path / "broken.json").read_text() == "{not json"


def test_empty_or_absent_dirs_and_spine(tmp_path):
    assert annotate_chunk_records("", _structure()) == 0
    assert annotate_chunk_records(None, _structure()) == 0
    assert annotate_chunk_records(str(tmp_path / "absent"), _structure()) == 0
    _record(str(tmp_path), "title_aaa.json", "title", "p", pages=[1])
    empty_spine = {"schema": "popo.structure", "doc_id": "d", "head": 1, "nodes": []}
    assert annotate_chunk_records(str(tmp_path), empty_spine) == 0
    rec = json.loads((tmp_path / "title_aaa.json").read_text(encoding="utf-8"))
    assert "node_ids" not in rec
