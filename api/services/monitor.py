"""The API request monitor: what came in, what went out, how long it took.

Strata's way of looking at a server: keep the last N requests in memory and show
them on a page (``GET /api-monitor``, the sibling of ``GET /monitor``, which is
about the queue and the worker). Nothing is written to disk - a restart clears
the buffer.

It is ON by default: a page that says "no requests yet" while the service is
working is worse than no page, and both monitor pages are what makes a local
service readable without a log tail. Two things to know about that choice:

  * request and response text is kept in this process's memory - bounded twice
    over (RETENTION records, CAPTURE characters each, and every pane is a
    truncated copy of something the endpoint already built), but memory;
  * the API listens on ``0.0.0.0`` by default and has no auth, so so does this
    page: anyone who can reach the port reads the documents. ``POPO_API_MONITOR=0``
    keeps the content out (the rows stay), ``--host 127.0.0.1`` closes the door.

Who fills a record:

  * the middleware in ``api/main.py`` opens one per call and closes it with the
    status and the size the client saw;
  * the endpoints add what only they know - ``doc_id``, ``model``, ``task_id``,
    ``output_format``, the page count, the error - with :func:`annotate`, which
    finds the record of the request being handled and does nothing at all when
    the monitor is off.

The pipeline itself runs in the worker process and reports through the SQLite
queue, so the stage-by-stage progress belongs to ``/monitor``; this page is the
HTTP layer: who asked, for what, and what the answer was.

A call the endpoint refuses before its first line (an unsupported model, a folder
that does not exist) has no pane of its own - the middleware records the envelope
and reads the one-line refusal the client got, which is the part worth reading.

Each API process (``uvicorn --workers N``) keeps a buffer of its own, so a
multi-process deployment needs ``/api-monitor`` per process or a reverse proxy
sticky enough to keep one browser on one process. The task rows live in SQLite
and every process sees the same ones, so a record whose ``task_id`` is set can be
followed up in ``/monitor`` no matter which process served it.
"""

import contextvars
import json
import os
import threading
import time
import uuid
from collections import deque
from typing import Any, Dict, List, Optional

# Read at call time, so a test (or a shell that exports the variable) can change
# the answer without re-importing this module. On unless someone says 0: see the
# note at the top of this file about the memory and the open port.
def enabled() -> bool:
    return os.environ.get("POPO_API_MONITOR", "1").strip() != "0"


def retention() -> int:
    """How many requests are kept (Strata keeps 100; the page shows them all)."""
    try:
        return max(1, int(os.environ.get("POPO_API_MONITOR_RETENTION", "100")))
    except ValueError:
        return 100


def capture_limit() -> int:
    """Characters kept of each captured pane; the rest is marked as truncated."""
    try:
        return max(1024, int(os.environ.get("POPO_API_MONITOR_CAPTURE", str(256 * 1024))))
    except ValueError:
        return 256 * 1024


_records: deque = deque(maxlen=retention())
_lock = threading.Lock()
_current: contextvars.ContextVar = contextvars.ContextVar("popo_api_monitor", default=None)


def _resize() -> None:
    """Honour a POPO_API_MONITOR_RETENTION that changed after this module was imported."""
    global _records
    want = retention()
    with _lock:
        if _records.maxlen != want:
            _records = deque(_records, maxlen=want)


def begin(method: str, path: str, query: str = "", client: str = "",
          request_bytes: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """Open a record for a call, or None when the monitor is off (then nothing at
    all is kept, not even the timings)."""
    if not enabled():
        return None
    _resize()
    record = {
        "id": uuid.uuid4().hex[:12],
        "method": method,
        "path": path,
        "query": query,
        "client": client,
        "started_at": time.time(),
        "state": "in flight",
        "http_status": None,
        "wallclock_s": None,
        "request_bytes": request_bytes,
        "response_bytes": None,
        "error": None,
        "_clock": time.perf_counter(),
    }
    with _lock:
        _records.append(record)
    _current.set(record)                     # the endpoints find it again with annotate()
    return record


def current() -> Optional[Dict[str, Any]]:
    return _current.get()


def reset() -> None:
    """Forget the record of the call that just ended, so a task that handles the
    next one cannot annotate the wrong row."""
    _current.set(None)


def annotate(**values: Any) -> None:
    """Add what only the endpoint knows to the record of the request it is handling."""
    record = _current.get()
    if record is None:
        return
    with _lock:
        record.update(values)


def note(record: Optional[Dict[str, Any]], **values: Any) -> None:
    """:func:`annotate` for a record held in hand (a background task, a callback)."""
    if record is None:
        return
    with _lock:
        record.update(values)


def capture(pane: str, value: Any) -> None:
    """Keep a bounded copy of what came in or went out under ``pane``, in the
    record of the request being handled.

    The value is what the endpoint already has in hand (the parsed form fields,
    the response object), never a second copy of an upload: a 100 MB ZIP stays a
    100 MB ZIP, and the pane says how big it was instead of holding it.
    """
    _capture(_current.get(), pane, value)


def capture_record(record: Optional[Dict[str, Any]], pane: str, value: Any) -> None:
    """:func:`capture` for a record held in hand."""
    _capture(record, pane, value)


def _capture(record: Optional[Dict[str, Any]], pane: str, value: Any) -> None:
    if record is None:
        return
    if hasattr(value, "model_dump"):        # a response model: its JSON, not its repr
        value = value.model_dump(mode="json")
    try:
        text = value if isinstance(value, str) else json.dumps(
            value, ensure_ascii=False, indent=2, default=str)
    except (TypeError, ValueError) as e:            # a response object that will not serialize
        text = f"<not serializable: {e}>"
    limit = capture_limit()
    with _lock:
        record[pane] = text[:limit]
        record[pane + "_truncated"] = len(text) > limit


def finish(record: Optional[Dict[str, Any]], http_status: int,
           response_bytes: Optional[int] = None, error: Any = None) -> None:
    """Close a record with what the client got back."""
    if record is None:
        return
    with _lock:
        record["http_status"] = http_status
        record["response_bytes"] = response_bytes
        record["wallclock_s"] = round(time.perf_counter() - record["_clock"], 3)
        record["state"] = "completed" if http_status < 400 else "error"
        if error is not None:
            record["error"] = str(error)[:2000]


def records(request_id: Optional[str] = None, panes: bool = True) -> Optional[List[Dict[str, Any]]]:
    """The buffer, newest first; one record by id; None when that id is gone.

    The copies leave out the underscore keys, which are this module's own
    bookkeeping (a perf_counter start) and mean nothing to a browser.

    A LIST also leaves out the captured panes (:func:`slim`): the page polls the
    list every couple of seconds, and 100 records x their full text would be a
    megabyte-scale answer to "what requests were there". The detail call
    (``?id=``) brings them back.
    """
    with _lock:
        rows = [{k: v for k, v in r.items() if not k.startswith("_")} for r in reversed(_records)]
    if request_id is not None:
        one = [r for r in rows if r.get("id") == request_id]
        return one or None
    return rows if panes else [slim(r) for r in rows]


def slim(record: Dict[str, Any]) -> Dict[str, Any]:
    """A record without its captured text: enough to draw one row of the list."""
    return {k: v for k, v in record.items() if k not in ("request", "response")}


def stats() -> Dict[str, Any]:
    """What the page's footer says about the buffer itself, and about where this
    process listens: a page that shows documents has to say when it is reachable
    from outside this machine."""
    with _lock:
        kept = len(_records)
    host, port = server_address()
    return {"enabled": enabled(), "kept": kept, "retention": retention(),
            "capture_chars": capture_limit(), "persistent": False,
            "host": host, "port": port}


def server_address() -> tuple:
    """The address the API was told to listen on (uvicorn takes it from the same
    two variables; the worker process never serves HTTP, hence the fallbacks)."""
    try:
        from api.config import HOST, PORT
        return HOST, PORT
    except ImportError:                     # a bare interpreter running this file alone
        return os.environ.get("POPO_API_HOST", "0.0.0.0"), int(os.environ.get("POPO_API_PORT", "8412"))


def clear() -> None:
    """Empty the buffer (a test's idea of a restart)."""
    with _lock:
        _records.clear()
