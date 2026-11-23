#!/usr/bin/env python3
"""toc_structure: structure spine, revision lineage, node-id diff (M4-A).

Contract: docs/toc-metadata-schema.md §2–§4. The behavioural pins:
- build_structure walks title nodes in document order with the nearest
  title-node ancestor as parent_id and the linked TOC entry as anchors.
- id_level_diff speaks in node identity: the same node re-levelled or
  reparented is a level change, never a remove+add; ids come from the
  deterministic block-addressed scheme in get_json_tree.node_ids.
- append_revision is append-only and numbers monotonically; load_revisions
  raises on a corrupt or wrong-doc ledger instead of restarting numbering.
- structure_metrics' jump count equals the scorer's adjacency semantics.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

from toc_eval.score import align_and_score
from toc_structure import (
    SCHEMA_STRUCTURE,
    append_revision,
    build_structure,
    id_level_diff,
    init_revisions,
    load_revisions,
    structure_metrics,
    validate_structure,
)


def _node(nid, title, level, page=1, block_ids=(), children=()):
    return {
        "type": "text",
        "title": title,
        "level": level,
        "node_id": nid,
        "block_ids": list(block_ids),
        "location": [{"page": page}],
        "children": list(children),
    }


def _tree():
    # root > 编 > 章 > paragraph(non-title) > 节, plus a Default Title container
    jie = _node("n:cc", "节一", 3, page=9, block_ids=["b9"])
    para = {"type": "text", "title": "", "level": -1, "node_id": "n:pp",
            "location": [{"page": 8}], "children": [jie]}
    zhang = _node("n:bb", "章一", 2, page=5, block_ids=["b5"], children=[para])
    bian = _node("n:aa", "编一", 1, page=3, block_ids=["b1", "b2"], children=[zhang])
    container = {"type": "text", "title": "Default Title", "level": 1,
                 "node_id": "n:zz", "children": [bian]}
    return {"type": "root", "children": [container]}


def _toc():
    return {"entries": [
        {"title": "编一", "level": 1, "page": 3, "origin": "编 一 …… 3",
         "page_system": "arabic", "node_ids": ["n:aa"]},
        {"title": "章一", "level": 2, "page": 5, "node_ids": []},
    ]}


def test_build_structure_walks_titles_with_parents_and_anchors():
    structure = build_structure("doc-x", _tree(), _toc(), head=1)
    assert structure["schema"] == SCHEMA_STRUCTURE
    assert structure["head"] == 1
    assert validate_structure(structure) == []

    by_id = {n["node_id"]: n for n in structure["nodes"]}
    assert [n["node_id"] for n in structure["nodes"]] == ["n:aa", "n:bb", "n:cc"]
    assert by_id["n:aa"]["parent_id"] is None
    assert by_id["n:bb"]["parent_id"] == "n:aa"
    assert by_id["n:cc"]["parent_id"] == "n:bb"  # nearest title ancestor; the untitled node is transparent
    assert by_id["n:aa"]["anchors"]["page"] == 3
    assert by_id["n:aa"]["anchors"]["block_ids"] == ["b1", "b2"]
    assert by_id["n:aa"]["anchors"]["toc_entry"]["origin"] == "编 一 …… 3"
    assert "toc_entry" not in by_id["n:bb"]["anchors"]


def test_validate_structure_rejects_broken_documents():
    structure = build_structure("doc-x", _tree(), _toc(), head=1)
    structure["nodes"][1]["parent_id"] = structure["nodes"][2]["node_id"]  # forward ref
    assert any("not a preceding node" in e for e in validate_structure(structure))
    structure["nodes"][2]["node_id"] = structure["nodes"][0]["node_id"]
    assert any("duplicated" in e for e in validate_structure(structure))


def test_id_level_diff_is_stable_under_levelling_and_reparenting():
    old = [
        {"title": "编一", "level": 1, "node_id": "n:aa"},
        {"title": "章一", "level": 2, "node_id": "n:bb"},
        {"title": "节一", "level": 3, "node_id": "n:cc"},
    ]
    # Viterbi flattening: same nodes, levels moved; 章一 reparented under 编一
    # at a different level — identity is the node, not its place.
    new = [
        {"title": "编一", "level": 1, "node_id": "n:aa"},
        {"title": "章一", "level": 1, "node_id": "n:bb"},
        {"title": "新增节", "level": 2, "node_id": "n:dd"},
    ]
    diff = id_level_diff(old, new)
    by_id = {d["node_id"]: d for d in diff}
    assert by_id["n:bb"] == {
        "node_id": "n:bb", "title": "章一", "old": 2, "new": 1, "reason": "level changed",
    }
    assert by_id["n:dd"]["reason"] == "new node under this pack"
    assert by_id["n:cc"] == {
        "node_id": "n:cc", "title": "节一", "old": 3, "new": None,
        "reason": "no longer in the tree under this pack",
    }
    assert "n:aa" not in by_id  # unchanged nodes are not in the diff


def test_append_revision_numbers_monotonically_and_keeps_history():
    doc = init_revisions("doc-x")
    r1 = append_revision(doc, source="baseline", rule_pack={"fingerprint": "fp0"},
                         overrides={}, level_diff=[], metrics={"level_jump_violations": 9})
    r2 = append_revision(doc, source="agent", rule_pack={"fingerprint": "fp1"},
                         overrides={"levels.inference.mode": "viterbi"},
                         level_diff=[{"node_id": "n:bb", "old": 2, "new": 3,
                                      "title": "章一", "reason": "level changed"}],
                         metrics={"level_jump_violations": 2}, at="2026-11-25T00:00:00+00:00")
    assert (r1["rev"], r2["rev"]) == (1, 2)
    assert doc["revisions"][0] is r1 and doc["revisions"][1] is r2
    assert r2["at"] == "2026-11-25T00:00:00+00:00"
    assert r1["source"] == "baseline" and "at" in r1


def test_load_revisions_initializes_or_raises(tmp_path):
    doc = init_revisions("doc-x")
    path = tmp_path / "doc-x.revisions.json"
    assert load_revisions(path, "doc-x") == doc  # missing file initializes
    path.write_text('{"schema": "popo.revisions", "doc_id": "other", "revisions": []}')
    try:
        load_revisions(path, "doc-x")
        raise AssertionError("doc_id mismatch must raise")
    except ValueError:
        pass


def test_structure_metrics_jump_matches_the_scorer():
    seq = [
        {"title": "a", "level": 1},
        {"title": "b", "level": 3},   # upward jump of 2 -> violation
        {"title": "c", "level": 1},   # downward: fine
        {"title": "d", "level": 2},
    ]
    metrics = structure_metrics(seq)
    assert metrics["level_jump_violations"] == align_and_score([], seq)["level_jump_violations"]
    assert metrics["l1_share"] == 0.5
    assert metrics["max_depth"] == 3
    assert structure_metrics([]) == {"level_jump_violations": 0, "l1_share": 0.0, "max_depth": 0}
