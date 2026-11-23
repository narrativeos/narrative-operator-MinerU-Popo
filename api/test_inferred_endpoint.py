"""Tests for GET /tasks/{id}/inferred (gold-set capture source, §2.2).

Like test_retoc.py, the TestClient runs WITHOUT its context manager so the
app lifespan (the worker child process) never starts; these calls only hit
the queue and the filesystem.

Semantics pinned: 200 + byte-identical JSON for a completed task with a
stored product; 409 (TTL wording) when the file has since been removed;
409 when the task never recorded an inferred_path; 404 for unknown tasks.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "post_processing"))

import api.main as main  # noqa: E402
import api.services.queue as queue  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture()
def tmp_db(tmp_path, monkeypatch):
    db = tmp_path / "tasks.db"
    monkeypatch.setattr(queue, "SQLITE_DB_PATH", str(db))
    queue.init_db()
    return db


@pytest.fixture()
def client():
    return TestClient(main.app)


def _seed(tmp_path, task_id="t-inf", doc_id="doc-inf", with_inferred=True,
          payload=None):
    task_id = queue.create_task(
        task_id=task_id, doc_id=doc_id, model="mineru",
        file_name="x.zip", work_dir=str(tmp_path),
    )["task_id"]
    if with_inferred:
        inferred_dir = tmp_path / "inferred"
        inferred_dir.mkdir(exist_ok=True)
        inferred_path = inferred_dir / f"{doc_id}.json"
        inferred_path.write_text(
            json.dumps(payload or {"blocks": []}, ensure_ascii=False), encoding="utf-8",
        )
        queue.set_task_inferred_path(task_id, str(inferred_path))
    queue.update_task_status(task_id, "completed", "[100%] Processing completed")
    return task_id


def test_returns_stored_product(client, tmp_db, tmp_path):
    payload = {"blocks": [{"type": "text", "content": "正文"}], "toc": {"ranges": []}}
    _seed(tmp_path, payload=payload)
    resp = client.get("/tasks/t-inf/inferred")
    assert resp.status_code == 200
    assert resp.json() == payload


def test_ttl_gone_is_409(client, tmp_db, tmp_path):
    _seed(tmp_path)
    stored = Path(queue.get_task_status("t-inf")["inferred_path"])
    stored.unlink()
    resp = client.get("/tasks/t-inf/inferred")
    assert resp.status_code == 409
    assert "TTL" in resp.json()["detail"]


def test_no_product_recorded_is_409(client, tmp_db, tmp_path):
    _seed(tmp_path, task_id="t-noinf", with_inferred=False)
    resp = client.get("/tasks/t-noinf/inferred")
    assert resp.status_code == 409


def test_unknown_task_is_404(client, tmp_db):
    resp = client.get("/tasks/nope/inferred")
    assert resp.status_code == 404
