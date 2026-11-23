"""Tests for POST /tasks/{id}/retoc and POST /toc/evaluate (toc-self-learning-loop M1).

As in test_api_monitor.py, the TestClient is used WITHOUT its context manager
so the app lifespan (the worker child process) never runs: these calls only
reach the queue, the tree stage and the gold scorer.

The synthetic corpus (post_processing/toc_eval/synthetics) provides the
inputs; back-matter-precedence is the probe case — under the default pack
(R10: viterbi global path) the tree keeps 条文说明 at 2, and the global
path is not moved by the pattern-confidence probe alone. The FLIP probe
switches levels.inference.mode back to pointwise AND raises
signals.confidence.pattern above the TOC confidence; that combination flips
条文说明 to 1 and ONLY it (gb-standard is neutral in both directions, and
either rule alone is neutral on back matter too).
"""

import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "post_processing"))

import api.main as main  # noqa: E402
import api.services.queue as queue  # noqa: E402
from api.services.tree_builder import build_tree  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from toc_eval import capture_case  # noqa: E402
from toc_eval.capture import approve_case  # noqa: E402
from toc_eval.score import extract_title_sequence  # noqa: E402
from toc_eval.synthetics import build_case  # noqa: E402
from toc_rules import default_pack, pack_info  # noqa: E402

# R10: under the default viterbi pack the global path pins 条文说明 at 2.
# Pointwise + S3 above S2 is what flips it 2 -> 1, in this case only.
FLIP = {"levels": {"inference": {"mode": "pointwise"}},
        "signals": {"confidence": {"pattern": 0.97}}}

DEFAULT_FP = pack_info(default_pack())["fingerprint"]


@pytest.fixture()
def tmp_db(tmp_path, monkeypatch):
    db = tmp_path / "tasks.db"
    monkeypatch.setattr(queue, "SQLITE_DB_PATH", str(db))
    queue.init_db()
    return db


@pytest.fixture()
def client():
    return TestClient(main.app)


# ── Helpers ───────────────────────────────────────────────────────────


def _seed_completed_task(tmp_path, case="back-matter-precedence", with_inferred=True,
                        task_id=None, doc_id="doc-x", extra_blocks=None):
    """A completed task whose stored tree is the default-pack replay."""
    task_id = task_id or "t-" + case
    task_id = queue.create_task(
        task_id=task_id, doc_id=doc_id, model="mineru",
        file_name="x.zip", work_dir=str(tmp_path),
    )["task_id"]
    raw = build_case(case)
    if extra_blocks:
        raw["blocks"].extend(extra_blocks)
    inferred_dir = tmp_path / "inferred"
    inferred_dir.mkdir(exist_ok=True)
    inferred_path = inferred_dir / f"{doc_id}.json"
    inferred_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    if with_inferred:
        queue.set_task_inferred_path(task_id, str(inferred_path))
    tree_data = build_tree(raw, str(tmp_path / "tree"), str(tmp_path / "txt"), doc_id)
    queue.save_task_result(task_id, {
        "doc_id": doc_id,
        "status": "success",
        "message": "ok",
        "tree": tree_data["tree"],
        "toc": tree_data["toc"],
        "supplements": tree_data.get("supplements", []),
        "metadata": tree_data["metadata"],
        "image_dir": "",
        "epub_path": "",
        "markdown_path": tree_data["markdown_path"],
    })
    queue.update_task_status(task_id, "completed", "[100%] Processing completed")
    return task_id, inferred_path


def _levels(tree):
    return {item["title"]: item["level"] for item in extract_title_sequence(tree or {"children": []})}


# ── R13: /result contract — clean tree + supplements field ────────────

_FURNITURE_BLOCKS = [
    {"type": "text", "content": "威海市志", "source_label": "header",
     "bbox": [0.1, 0.02, 0.3, 0.05], "page": 2, "id": 100, "contd": -1, "image": -1},
    {"type": "text", "content": "3", "source_label": "page_number",
     "bbox": [0.45, 0.95, 0.55, 0.98], "page": 2, "id": 101, "contd": -1, "image": -1},
]
_SUPP_TYPES = {"page_title", "page_number", "page_footnote", "header", "aside_text", "footer"}


def test_result_exposes_supplements_outside_tree(tmp_db, client, tmp_path):
    """R13: page furniture never enters the tree but the /result JSON still
    carries every placeholder node (content/location) in its supplements
    field — including after a retoc replay."""
    task_id, _ = _seed_completed_task(tmp_path, extra_blocks=_FURNITURE_BLOCKS)

    body = client.get(f"/tasks/{task_id}/result").json()
    assert body["status"] == "completed", body
    result = body["result"]
    supp = result.get("supplements") or []
    assert sorted(s["type"] for s in supp) == ["header", "page_number"], supp
    assert {s["content"] for s in supp} == {"威海市志", "3"}, supp
    assert not [c for c in result["tree"]["children"] if c.get("type") in _SUPP_TYPES], \
        result["tree"]["children"]

    # A retoc replay keeps the contract: clean tree, furniture preserved.
    resp = client.post(f"/tasks/{task_id}/retoc", json={})
    assert resp.status_code == 200, resp.text
    assert not [c for c in resp.json()["tree"]["children"] if c.get("type") in _SUPP_TYPES]
    saved = queue.get_task_result(task_id)
    assert sorted(s["type"] for s in saved["supplements"]) == ["header", "page_number"]
    body2 = client.get(f"/tasks/{task_id}/result").json()["result"]
    assert sorted(s["type"] for s in body2["supplements"]) == ["header", "page_number"]


def _heading(md_text, title):
    m = re.search(rf"^(#*) {re.escape(title)}", md_text, re.M)
    return len(m.group(1)) if m else None


# ── retoc: the flip, the no-op, and the artifacts ─────────────────────


def test_retoc_flip_updates_result_and_artifacts(tmp_db, client, tmp_path):
    task_id, _ = _seed_completed_task(tmp_path)
    md_path = Path(queue.get_task_result(task_id)["markdown_path"])
    assert _heading(md_path.read_text(encoding="utf-8"), "条文说明") == 2  # the stored 2

    resp = client.post(f"/tasks/{task_id}/retoc", json={"overrides": FLIP})
    assert resp.status_code == 200, resp.text
    body = resp.json()

    by_title = {d["title"]: d for d in body["level_diff"]}
    assert set(by_title) == {"条文说明"}
    d = by_title["条文说明"]
    assert d["old"] == 2 and d["new"] == 1 and d["block_index"] == 2
    assert "pattern" in d["reason"]  # attributable to the raised S3 confidence

    assert _levels(body["tree"])["条文说明"] == 1
    assert body["rule_pack"]["fingerprint"] != DEFAULT_FP
    # M4-A grew artifacts past the two original flags (sidecar flags + revision).
    assert {k: body["artifacts"][k] for k in ("tree_json", "markdown")} == {"tree_json": True, "markdown": True}

    # The DB result and both on-disk artifacts now carry the new tree.
    saved = queue.get_task_result(task_id)
    assert _levels(saved["tree"])["条文说明"] == 1
    assert saved["retoc_note"] == "1 level change(s)"
    assert saved["rule_pack"]["fingerprint"] != DEFAULT_FP
    assert _heading(md_path.read_text(encoding="utf-8"), "条文说明") == 1
    tree_json = json.loads((tmp_path / "tree" / "doc-x.json").read_text(encoding="utf-8"))
    assert _levels(tree_json["tree"])["条文说明"] == 1

    # Replaying the flip again changes nothing: idempotent, no diff noise.
    resp2 = client.post(f"/tasks/{task_id}/retoc", json={"overrides": FLIP})
    assert resp2.status_code == 200 and resp2.json()["level_diff"] == []


def test_retoc_no_override_is_a_noop(tmp_db, client, tmp_path):
    task_id, _ = _seed_completed_task(tmp_path)
    resp = client.post(f"/tasks/{task_id}/retoc", json={})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["level_diff"] == []
    assert body["rule_pack"]["fingerprint"] == DEFAULT_FP
    assert _levels(queue.get_task_result(task_id)["tree"])["条文说明"] == 2


# ── retoc: error mapping ────────────────────────────────────────────────


def test_retoc_inference_mode_round_trips(tmp_db, client, tmp_path):
    # M2: the global-inference switch is a plain rule override, so it replays
    # through retoc and its fingerprint lands in the stored result like any
    # other override. Since R10 转正 the default mode IS viterbi, so the
    # round trip goes to pointwise and back; on this case both modes agree,
    # so the tree never moves while the fingerprints do.
    task_id, _ = _seed_completed_task(tmp_path)
    resp = client.post(f"/tasks/{task_id}/retoc",
                       json={"overrides": {"levels": {"inference": {"mode": "pointwise"}}}})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["rule_pack"]["fingerprint"] != DEFAULT_FP
    assert body["level_diff"] == []  # pointwise and viterbi agree on this case
    arts = body["artifacts"]
    assert {k: arts[k] for k in ("tree_json", "markdown")} == {"tree_json": True, "markdown": True}
    assert arts["structure"] and arts["revisions"]  # the M4-A sidecars ride along
    saved = queue.get_task_result(task_id)
    assert saved["rule_pack"]["fingerprint"] == body["rule_pack"]["fingerprint"]

    # Switching back to the default mode returns the default fingerprint.
    resp2 = client.post(f"/tasks/{task_id}/retoc",
                        json={"overrides": {"levels": {"inference": {"mode": "viterbi"}}}})
    assert resp2.status_code == 200, resp2.text
    assert resp2.json()["rule_pack"]["fingerprint"] == DEFAULT_FP
    assert resp2.json()["level_diff"] == []


def test_retoc_unknown_task_is_404(tmp_db, client):
    resp = client.post("/tasks/nope/retoc", json={})
    assert resp.status_code == 404


def test_retoc_pending_task_is_409(tmp_db, client, tmp_path):
    queue.create_task(task_id="t-pending", doc_id="d", model="mineru",
                      file_name="x.zip", work_dir=str(tmp_path))
    resp = client.post("/tasks/t-pending/retoc", json={})
    assert resp.status_code == 409


def test_retoc_missing_inference_product_is_409(tmp_db, client, tmp_path):
    # Never recorded (task processed before retoc existed): empty column.
    task_id, _ = _seed_completed_task(tmp_path, with_inferred=False)
    resp = client.post(f"/tasks/{task_id}/retoc", json={})
    assert resp.status_code == 409
    assert "no stored inference product" in resp.json()["detail"]

    # Recorded but expired: the file rode the work dir's TTL out.
    task_id2, inferred_path = _seed_completed_task(tmp_path, case="gb-standard")
    inferred_path.unlink()
    resp2 = client.post(f"/tasks/{task_id2}/retoc", json={})
    assert resp2.status_code == 409
    assert "TTL" in resp2.json()["detail"]


def test_retoc_rejects_bad_overrides_and_packs(tmp_db, client, tmp_path):
    task_id, _ = _seed_completed_task(tmp_path)
    resp = client.post(f"/tasks/{task_id}/retoc", json={"overrides": {"alignment": {"made_up_rule": 1}}})
    assert resp.status_code == 400
    assert "unknown rule id" in resp.json()["detail"]
    assert _levels(queue.get_task_result(task_id)["tree"])["条文说明"] == 2  # nothing ran

    resp2 = client.post(f"/tasks/{task_id}/retoc", json={"rule_pack": "custom-v2"})
    assert resp2.status_code == 400

    # M2 enum rules are validated too: a mode outside the enum never runs.
    resp3 = client.post(f"/tasks/{task_id}/retoc",
                        json={"overrides": {"levels": {"inference": {"mode": "global"}}}})
    assert resp3.status_code == 400
    assert "levels.inference.mode" in resp3.json()["detail"]
    assert _levels(queue.get_task_result(task_id)["tree"])["条文说明"] == 2


# ── evaluate: the gate over the whole corpus ──────────────────────────


def _make_gold(tmp_path):
    gold = tmp_path / "gold"
    for name in ("gb-standard", "back-matter-precedence"):
        case_dir = tmp_path / "inputs" / name
        case_dir.mkdir(parents=True)
        input_path = case_dir / "input.json"
        input_path.write_text(json.dumps(build_case(name), ensure_ascii=False), encoding="utf-8")
        capture_case(input_path, name, gold, origin="curated")
        approve_case(name, gold)
    return gold


def test_evaluate_endpoint_reports_the_gate(tmp_db, client, tmp_path):
    gold = _make_gold(tmp_path)

    resp = client.post("/toc/evaluate", json={"gold_dir": str(gold)})
    assert resp.status_code == 200, resp.text
    report = resp.json()
    assert report["gate"]["passed"], report["gate"]
    assert report["aggregate"]["regressions"] == []

    resp2 = client.post("/toc/evaluate", json={"gold_dir": str(gold), "overrides": FLIP})
    assert resp2.status_code == 200
    flipped = resp2.json()
    assert not flipped["gate"]["passed"]
    assert flipped["aggregate"]["regressions"] == ["back-matter-precedence"]


def test_evaluate_endpoint_rejects_bad_overrides(tmp_db, client, tmp_path):
    resp = client.post("/toc/evaluate", json={"overrides": {"levels": {"fallback_default_level": 99}}})
    assert resp.status_code == 400
    assert "outside" in resp.json()["detail"]


# ── M3: retoc ledger + /toc/distill ─────────────────────────────────────────


def test_retoc_records_one_ledger_row_per_adopted_override(tmp_db, client, tmp_path):
    task_id, _ = _seed_completed_task(tmp_path)
    resp = client.post(f"/tasks/{task_id}/retoc", json={"overrides": FLIP})
    assert resp.status_code == 200

    rows = queue.list_retoc_history()
    assert len(rows) == 1
    row = rows[0]
    assert row["task_id"] == task_id
    assert row["doc_id"] == "doc-x"
    # Flattened rule-id -> value, whatever nesting the caller used.
    assert row["overrides"] == {"levels.inference.mode": "pointwise",
                                "signals.confidence.pattern": 0.97}
    assert row["fingerprint"] == resp.json()["rule_pack"]["fingerprint"]
    assert row["level_changes"] == 1


def test_retoc_without_overrides_records_nothing(tmp_db, client, tmp_path):
    task_id, _ = _seed_completed_task(tmp_path)
    assert client.post(f"/tasks/{task_id}/retoc", json={}).status_code == 200
    assert client.post(f"/tasks/{task_id}/retoc", json={"overrides": {}}).status_code == 200
    assert queue.list_retoc_history() == []


def test_distill_endpoint_aggregates_and_gates(tmp_db, client, tmp_path):
    for name in ("a", "b", "c"):
        task_id, _ = _seed_completed_task(tmp_path, task_id=f"t-doc-{name}", doc_id=f"doc-{name}")
        assert client.post(f"/tasks/{task_id}/retoc", json={"overrides": FLIP}).status_code == 200

    gold = _make_gold(tmp_path)
    resp = client.post("/toc/distill", json={"gold_dir": str(gold), "top": 3})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ledger_size"] == 3 and body["docs"] == 3
    cand = body["candidates"][0]
    # R10 转正: the FLIP ledger row flattens to two rule ids, both with
    # support 3; on the support tie the lower rule_id sorts first.
    assert cand["rule_id"] == "levels.inference.mode"
    assert cand["value"] == "pointwise" and cand["support"] == 3 and cand["promotable"]
    assert cand["docs"] == ["doc-a", "doc-b", "doc-c"]
    assert cand["mean_level_changes"] == 1.0
    # The gate reruns the gold corpus under exactly this one-rule override.
    # Alone the mode switch is neutral (the global path is what pins 条文
    # 说明 at 2), so this candidate gates clean; the flip only lands when
    # both rules move together, which is exactly what the ledger recorded.
    assert cand["gate"]["passed"] is True
    assert cand["gate"]["regressions"] == []

    # top=0 skips the gate reruns entirely.
    resp2 = client.post("/toc/distill", json={"gold_dir": str(gold), "top": 0})
    assert resp2.status_code == 200
    assert "gate" not in resp2.json()["candidates"][0]


# ── M4-A: structure + revision lineage sidecars (docs/toc-metadata-schema.md) ──


def test_retoc_writes_structure_and_appends_revisions(tmp_db, client, tmp_path):
    task_id, _ = _seed_completed_task(tmp_path)
    tree_dir = tmp_path / "tree"
    structure_path = tree_dir / "doc-x.structure.json"
    revisions_path = tree_dir / "doc-x.revisions.json"
    # The seeded task came from build_tree, not the worker completion path:
    # no sidecars exist until a replay starts the lineage.
    assert not structure_path.exists() and not revisions_path.exists()

    resp = client.post(f"/tasks/{task_id}/retoc", json={"overrides": FLIP, "source": "agent"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    arts = body["artifacts"]
    assert arts["structure"] is True and arts["revisions"] is True
    assert arts["chunks_annotated"] == 0  # fixture has no raw record dir
    rev = arts["revision"]
    assert rev["rev"] == 1 and rev["source"] == "agent" and "at" in rev
    assert rev["rule_pack"]["fingerprint"] == body["rule_pack"]["fingerprint"]

    structure = json.loads(structure_path.read_text(encoding="utf-8"))
    revisions = json.loads(revisions_path.read_text(encoding="utf-8"))
    assert structure["schema"] == "popo.structure" and structure["head"] == 1
    assert structure["doc_id"] == "doc-x"
    titles = {n["title"] for n in structure["nodes"]}
    assert "条文说明" in titles and any("总则" in t for t in titles)
    assert all(n["node_id"] for n in structure["nodes"])  # ids ride from the tree

    # The revision's level diff is node-id aligned: the flip names the node,
    # not the title, and carries the node's deterministic id.
    rev_diff = revisions["revisions"][0]["level_diff"]
    assert {d["title"] for d in rev_diff} == {"条文说明"}
    flipped = rev_diff[0]
    assert flipped["old"] == 2 and flipped["new"] == 1 and flipped["node_id"]
    assert flipped["node_id"] in {n["node_id"] for n in structure["nodes"]}

    # A second replay appends onto the lineage; rev 1 is untouched (A4).
    resp2 = client.post(f"/tasks/{task_id}/retoc", json={})
    assert resp2.status_code == 200, resp2.text
    revisions2 = json.loads(revisions_path.read_text(encoding="utf-8"))
    assert [r["rev"] for r in revisions2["revisions"]] == [1, 2]
    assert revisions2["revisions"][0] == revisions["revisions"][0]
    assert revisions2["revisions"][1]["source"] == "user"  # default attribution
    assert revisions2["revisions"][1]["overrides"] == {}
    assert revisions2["revisions"][1]["metrics"]["level_jump_violations"] >= 0
    assert json.loads(structure_path.read_text(encoding="utf-8"))["head"] == 2


def test_lineage_endpoints_serve_the_stored_sidecars(tmp_db, client, tmp_path):
    task_id, _ = _seed_completed_task(tmp_path)
    resp = client.post(f"/tasks/{task_id}/retoc", json={})
    assert resp.status_code == 200, resp.text

    rev_resp = client.get(f"/tasks/{task_id}/toc/revisions")
    assert rev_resp.status_code == 200, rev_resp.text
    rev_doc = rev_resp.json()
    assert rev_doc["schema"] == "popo.revisions" and rev_doc["doc_id"] == "doc-x"
    assert [r["rev"] for r in rev_doc["revisions"]] == [1]
    assert rev_doc["revisions"][0]["rule_pack"]["fingerprint"] == resp.json()["rule_pack"]["fingerprint"]
    assert "numbering" in rev_doc["revisions"][0]["metrics"]  # M4-B report rides the ledger

    struct_resp = client.get(f"/tasks/{task_id}/toc/structure")
    assert struct_resp.status_code == 200, struct_resp.text
    struct_doc = struct_resp.json()
    assert struct_doc["schema"] == "popo.structure" and struct_doc["head"] == 1
    assert all(n["node_id"] for n in struct_doc["nodes"])

    # Reading never replays: the ledger stays at one revision (M4-C read-only).
    client.get(f"/tasks/{task_id}/toc/revisions")
    assert len(client.get(f"/tasks/{task_id}/toc/revisions").json()["revisions"]) == 1


def test_lineage_missing_before_first_retoc_is_409(tmp_db, client, tmp_path):
    task_id, _ = _seed_completed_task(tmp_path)
    for kind in ("revisions", "structure"):
        resp = client.get(f"/tasks/{task_id}/toc/{kind}")
        assert resp.status_code == 409, resp.text
        assert "before M4-A" in resp.json()["detail"]


def test_lineage_unknown_task_is_404(tmp_db, client):
    for kind in ("revisions", "structure"):
        assert client.get(f"/tasks/nope/toc/{kind}").status_code == 404


def test_lineage_corrupt_ledger_is_500_not_silently_reinitialized(tmp_db, client, tmp_path):
    task_id, _ = _seed_completed_task(tmp_path)
    assert client.post(f"/tasks/{task_id}/retoc", json={}).status_code == 200
    ledger = tmp_path / "tree" / "doc-x.revisions.json"
    ledger.write_text("{\"schema\": \"popo.revisions\", \"doc_id\": \"other\"}", encoding="utf-8")
    resp = client.get(f"/tasks/{task_id}/toc/revisions")
    assert resp.status_code == 500, resp.text


def test_retoc_backfills_chunk_records_with_node_ids(tmp_db, client, tmp_path):
    task_id, inferred_path = _seed_completed_task(tmp_path)
    # The worker's layout: records live under the inference product's raw/.
    raw_dir = inferred_path.parent / "raw" / "doc-x"
    raw_dir.mkdir(parents=True)
    prompt = "Title Level Analysis: <|id|>b1<|page|>1…"
    record = raw_dir / "title_deadbeef.json"
    record.write_text(json.dumps(
        {"task": "title", "prompt": prompt, "raw_response": "ok", "parsed": [],
         "range": [1, 12], "pages": [1, 2, 3]}, ensure_ascii=False, indent=4),
        encoding="utf-8",
    )

    resp = client.post(f"/tasks/{task_id}/retoc", json={})
    assert resp.status_code == 200, resp.text
    assert resp.json()["artifacts"]["chunks_annotated"] == 1

    annotated = json.loads(record.read_text(encoding="utf-8"))
    structure = json.loads(
        (tmp_path / "tree" / "doc-x.structure.json").read_text(encoding="utf-8"))
    spine_ids = {n["node_id"] for n in structure["nodes"]}
    assert annotated["node_ids"]  # a 12-page chunk covers at least one node
    assert set(annotated["node_ids"]) <= spine_ids
    # The replay axis is untouched: prompt and task still agree byte-for-byte.
    assert annotated["task"] == "title" and annotated["prompt"] == prompt
    # The lineage gains the standard's numbering report with the metrics.
    revisions = json.loads(
        (tmp_path / "tree" / "doc-x.revisions.json").read_text(encoding="utf-8"))
    assert "numbering" in revisions["revisions"][0]["metrics"]


def test_retoc_bad_source_is_rejected(tmp_db, client, tmp_path):
    task_id, _ = _seed_completed_task(tmp_path)
    resp = client.post(f"/tasks/{task_id}/retoc", json={"source": "distill"})
    assert resp.status_code == 422  # revisions are attributed to user or agent only
