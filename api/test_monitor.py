"""Tests for the built-in monitor endpoints (GET /api/monitor, /monitor,
GET /api/monitor/tasks/{id}) and queue.list_recent_tasks.

The TestClient is used WITHOUT its context manager so the app lifespan
(spawning the worker child process) never runs — these endpoints only read
the SQLite queue and the worker heartbeat file.
"""

import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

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


def test_list_recent_tasks_order_and_has_result(tmp_db):
    queue.create_task("t-old", "doc-old", "mineru", "a.zip", "/tmp/w1")
    queue.create_task("t-new", "doc-new", "mineru", "b.zip", "/tmp/w2")
    queue.update_task_status("t-new", "completed", "[100%] done")
    queue.save_task_result("t-new", {"status": "success", "tree": [], "toc": {}})
    rows = queue.list_recent_tasks(limit=10)
    assert [r["task_id"] for r in rows] == ["t-new", "t-old"]
    by_id = {r["task_id"]: r for r in rows}
    assert by_id["t-new"]["has_result"] == 1
    assert by_id["t-old"]["has_result"] == 0
    assert "result" not in by_id["t-new"]


def test_list_recent_tasks_limit(tmp_db):
    for i in range(5):
        queue.create_task(f"t{i}", f"doc{i}", "mineru", "x.zip", "/tmp/w")
    assert len(queue.list_recent_tasks(limit=3)) == 3


def test_monitor_data_shape(client, tmp_db, monkeypatch):
    queue.create_task("t1", "doc-1", "mineru", "a.zip", "/tmp/w1")
    monkeypatch.setattr(main, "get_temp_dir", lambda: tmp_db.parent / "no-such-dir")
    data = client.get("/api/monitor").json()
    assert data["version"]
    assert data["db_connected"] is True
    assert data["worker"] is None  # no heartbeat file
    assert data["tasks"][0]["task_id"] == "t1"
    assert data["config"]["model_path"]


def test_monitor_worker_heartbeat_alive_verdict(client, tmp_db, monkeypatch):
    state_dir = tmp_db.parent / "temp"
    state_dir.mkdir()
    fresh = {"pid": 4242, "updated_at": time.time(), "model_loaded": True,
             "device": "mps", "processed_count": 3, "mps_pool_gib": 12.5}
    (state_dir / "worker_state.json").write_text(json.dumps(fresh))
    monkeypatch.setattr(main, "get_temp_dir", lambda: state_dir)
    w = client.get("/api/monitor").json()["worker"]
    assert w["alive"] is True and w["model_loaded"] is True
    stale = dict(fresh, updated_at=time.time() - main.WORKER_STATE_TTL - 1)
    (state_dir / "worker_state.json").write_text(json.dumps(stale))
    assert client.get("/api/monitor").json()["worker"]["alive"] is False


def test_monitor_task_detail_digest(client, tmp_db):
    queue.create_task("t1", "doc-1", "mineru", "a.zip", "/tmp/w1")
    queue.update_task_status("t1", "completed", "[100%] done")
    queue.save_task_result("t1", {
        "status": "success",
        "message": "Document processed successfully",
        "tree": [{"type": "title", "children": [{"type": "para"}, {"type": "table"}]}],
        "toc": {"entries": [{"title": "A"}, {"title": "B"}], "ranges": []},
        "metadata": {"title": "doc-1"},
    })
    r = client.get("/api/monitor/tasks/t1")
    assert r.status_code == 200
    body = r.json()
    assert "result" not in body
    s = body["result_summary"]
    assert s["tree_nodes"] == 3 and s["toc_entries"] == 2 and s["metadata_keys"] == 1


def test_monitor_task_detail_404(client, tmp_db):
    assert client.get("/api/monitor/tasks/nope").status_code == 404


def test_monitor_page_served(client):
    r = client.get("/monitor")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    assert "任务监控" in r.text
