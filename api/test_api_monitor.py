"""Tests for the API request monitor (api/services/monitor.py, GET /api/requests,
GET /api-monitor) and for the annotations the endpoints add.

As in test_monitor.py, the TestClient is used WITHOUT its context manager so the
app lifespan (the worker child process) never runs: these calls only reach the
queue and the monitor buffer.

The monitor is ON by default, so the tests that want it off set the variable to 0
and the rest only clear the buffer - the module reads the variable at call time for
exactly this.
"""

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api.main as main  # noqa: E402
import api.services.monitor as monitor  # noqa: E402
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


@pytest.fixture()
def on(monkeypatch):
    """The monitor in its default state - on - with an empty buffer to start from."""
    monkeypatch.delenv("POPO_API_MONITOR", raising=False)
    monkeypatch.delenv("POPO_API_MONITOR_RETENTION", raising=False)
    monkeypatch.delenv("POPO_API_MONITOR_CAPTURE", raising=False)
    monitor.clear()
    monitor.reset()
    yield
    monitor.clear()


def test_on_by_default(client, on):
    """Nothing to set up (the fixture only clears the buffer): the page and its
    data are there, and a call is recorded."""
    client.get("/tasks/nope")
    body = client.get("/api/requests").json()
    assert body["enabled"] is True and len(body["requests"]) == 1
    assert client.get("/api-monitor").status_code == 200


def test_turned_off_keeps_nothing(client, monkeypatch):
    monkeypatch.setenv("POPO_API_MONITOR", "0")
    client.get("/tasks/nope")
    body = client.get("/api/requests").json()
    assert body["requests"] == [] and body["enabled"] is False
    assert client.get("/api-monitor").status_code == 200      # the page stays readable and says why


def test_record_of_a_404_with_the_url_split(client, on):
    r = client.get("/tasks/abc?x=1")
    assert r.status_code == 404
    rows = client.get("/api/requests").json()["requests"]
    assert len(rows) == 1
    rec = rows[0]
    assert rec["method"] == "GET" and rec["path"] == "/tasks/abc" and rec["query"] == "x=1"
    assert rec["http_status"] == 404 and rec["state"] == "error"
    assert rec["wallclock_s"] >= 0
    # The bookkeeping key stays in the process.
    assert "_clock" not in rec


def test_the_monitor_does_not_watch_itself(client, on):
    client.get("/api/requests")
    client.get("/api-monitor")
    client.get("/api/monitor")
    client.get("/health")
    client.get("/monitor")
    assert client.get("/api/requests").json()["requests"] == []


def test_submit_annotates_and_captures(client, on, tmp_path, tmp_db):
    """What only the endpoint knows reaches the record: the doc_id it worked out,
    the task it created, the folder the pipeline will read, and the two switches the
    artifact depends on. tmp_db, because a task INSERT must not land in the real queue."""
    folder = tmp_path / "mydoc"
    folder.mkdir()
    (folder / "middle_json.json").write_text("{}", encoding="utf-8")
    r = client.post("/tasks/folder", data={"folder": str(folder), "model": "mineru",
                                          "embed_images": "true"})
    assert r.status_code == 202

    rec = client.get("/api/requests").json()["requests"][0]
    assert rec["path"] == "/tasks/folder" and rec["state"] == "completed"
    assert rec["doc_id"] == "mydoc" and rec["model"] == "mineru" and rec["source"] == "folder"
    assert rec["embed_images"] is True and rec["epub"] is False   # what the artifact will be made of
    assert rec["task_id"] == r.json()["task_id"]
    assert rec["source_folder"] == str(folder)

    # A rejected call is a record too - that is the one a reader came to look for.
    bad = client.post("/tasks/folder", data={"folder": "/no/such/folder", "model": "mineru"})
    assert bad.status_code == 400
    assert client.get("/api/requests").json()["requests"][0]["state"] == "error"


def test_task_poll_shows_the_progress_it_returned(client, on, tmp_db):
    queue.create_task("t1", "doc-1", "mineru", "a.zip", "/tmp/w1")
    queue.update_task_status("t1", "processing", "[60%] Image-text association (1 chunks)")
    assert client.get("/tasks/t1").status_code == 200
    rec = client.get("/api/requests").json()["requests"][0]
    assert rec["task_id"] == "t1" and rec["doc_id"] == "doc-1" and rec["model"] == "mineru"
    assert rec["progress"] == "[60%] Image-text association (1 chunks)"


def test_result_endpoint_captures_the_response(client, on, tmp_db):
    queue.create_task("t1", "doc-1", "mineru", "a.zip", "/tmp/w1")
    queue.update_task_status("t1", "completed", "[100%] done")
    queue.save_task_result("t1", {"status": "success", "tree": {"type": "root", "children": []}})
    assert client.get("/tasks/t1/result").status_code == 200
    rec = client.get("/api/requests").json()["requests"][0]
    assert rec["state"] == "completed" and rec["output_format"] == "json"
    # The list carries no captured text; the detail call brings it.
    assert "response" not in rec
    full = client.get(f"/api/requests?id={rec['id']}").json()
    assert '"task_id": "t1"' in full["response"] and full["response_truncated"] is False


def test_detail_of_a_dropped_record_is_404(client, on):
    assert client.get("/api/requests?id=nope").status_code == 404


def test_retention_keeps_the_newest(client, on, monkeypatch):
    monkeypatch.setenv("POPO_API_MONITOR_RETENTION", "3")
    for i in range(5):
        client.get(f"/tasks/i{i}")
    rows = client.get("/api/requests").json()["requests"]
    assert len(rows) == 3
    assert [r["path"] for r in rows] == ["/tasks/i4", "/tasks/i3", "/tasks/i2"]


def test_capture_is_bounded_and_says_so(client, on, tmp_db, monkeypatch):
    monkeypatch.setenv("POPO_API_MONITOR_CAPTURE", "1024")
    queue.create_task("t1", "doc-1", "mineru", "a.zip", "/tmp/w1")
    queue.update_task_status("t1", "completed", "[100%] done")
    # A tree of a few hundred nodes: far past the 1 KB an operator asked for.
    tree = {"type": "root", "children": [{"type": "text", "content": "x" * 200} for _ in range(50)]}
    queue.save_task_result("t1", {"status": "success", "tree": tree})
    assert client.get("/tasks/t1/result").status_code == 200
    rec = client.get(f"/api/requests?id={client.get('/api/requests').json()['requests'][0]['id']}").json()
    assert len(rec["response"]) <= 1024 and rec["response_truncated"] is True


def test_a_refused_call_shows_why(client, on):
    """An endpoint that raises HTTPException never reaches its own capture, so
    the middleware reads the one-line error body - and the client still gets it
    byte for byte."""
    r = client.post("/tasks/folder", data={"folder": "/no/such", "model": "mineru"})
    assert r.status_code == 400 and "Folder not found" in r.json()["detail"]

    rec = client.get(f"/api/requests?id={client.get('/api/requests').json()['requests'][0]['id']}").json()
    assert "Folder not found" in rec["response"] and rec["error"].startswith("Folder not found")


def test_an_unhandled_error_is_recorded_as_one(client, on, monkeypatch):
    def explode(task_id):                     # the queue call the endpoint makes first
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(main, "get_task_status", explode)
    with pytest.raises(RuntimeError):
        client.get("/tasks/boom")
    rec = client.get("/api/requests").json()["requests"][0]
    assert rec["state"] == "error" and rec["http_status"] == 500
    assert "disk on fire" in rec["error"]


def test_stats_and_clear(on):
    monitor.clear()
    assert monitor.records() == []
    record = monitor.begin("POST", "/process", "", "127.0.0.1", 12)
    monitor.note(record, doc_id="d")
    monitor.capture_record(record, "request", {"a": 1})
    monitor.finish(record, 200, 34)
    assert record["state"] == "completed" and record["doc_id"] == "d"
    assert monitor.stats()["kept"] == 1
    monitor.clear()
    assert monitor.stats()["kept"] == 0


def test_stats_say_where_this_process_listens(client, on):
    """A page that shows documents has to be able to say it is reachable from
    outside - which is the case with the default 0.0.0.0 bind."""
    body = client.get("/api/requests").json()
    assert body["host"] and body["port"]


def test_begin_returns_nothing_when_off(monkeypatch):
    monkeypatch.setenv("POPO_API_MONITOR", "0")
    assert monitor.begin("GET", "/x") is None
    monitor.annotate(doc_id="nothing")        # must not raise: no record, no work
    monitor.finish(None, 200)
    monitor.capture("request", {"still": "fine"})
