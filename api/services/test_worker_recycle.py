"""Tests for the mid-document MPS pool check in api/services/worker.py
(maybe_recycle_mid_document and friends, commits dfeb1e3 / dc9e8f6 /
e4e701d).

The real function ends in os.execv when it triggers; the tests substitute
_recycle_process with a sentinel-raising stub so the "never returns"
contract becomes assertable.
"""

import json
import sys
import time
import types
from pathlib import Path

import pytest

# Make api/ importable when running pytest from the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import api.services.worker as worker  # noqa: E402


class Recycled(Exception):
    """Raised by the _recycle_process stub in place of os.execv."""


def _install(monkeypatch, *, mps=True, disabled=False, task_id="t1",
             work_dir=None, driver_gib=66.0, cap_gib=70.0, ratio="1.0"):
    """Point the worker at a fake MPS with a controllable pool size.

    `cap_gib` is the raw recommended_max_memory; `ratio` is the
    PYTORCH_MPS_HIGH_WATERMARK_RATIO the (fake) allocator enforces, so
    the effective wall is cap_gib * ratio. ratio="1.0" keeps the
    recommendation itself as the wall (the historical test semantics).

    Returns (updates, results): the recorded update_task_status and
    save_task_result calls.
    """
    monkeypatch.setattr(worker, "DISABLE_PROCESS_RECYCLE", disabled)
    monkeypatch.setattr(worker, "_is_mps", lambda: mps)
    monkeypatch.setattr(worker, "_last_recycle_check", 0.0)
    monkeypatch.setattr(worker, "_current_task_id", task_id)
    monkeypatch.setattr(worker, "_current_work_dir", work_dir or "")
    monkeypatch.setenv("PYTORCH_MPS_HIGH_WATERMARK_RATIO", ratio)
    # Disable the efficient-zone ratio by default: these tests exercise the
    # hard-cap behavior. Set POPO_MPS_EFFICIENT_RATIO=1.0 so the worker's
    # mps_efficient_ratio() returns 1.0 (no scaling).
    monkeypatch.setenv("POPO_MPS_EFFICIENT_RATIO", "1.0")
    fake_torch = types.ModuleType("torch")
    fake_torch.mps = types.SimpleNamespace(
        recommended_max_memory=lambda: int(cap_gib * 1024 ** 3),
        driver_allocated_memory=lambda: int(driver_gib * 1024 ** 3),
    )
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    updates, results = [], []
    monkeypatch.setattr(
        worker, "update_task_status",
        lambda tid, status, message="", error=None:
        updates.append((tid, status, message, error)))
    monkeypatch.setattr(
        worker, "save_task_result",
        lambda tid, payload: results.append((tid, payload)))
    monkeypatch.setattr(worker, "get_task_status",
                        lambda tid: {"doc_id": "doc-1"})

    def _fake_recycle(wid, reason):
        raise Recycled(reason)

    monkeypatch.setattr(worker, "_recycle_process", _fake_recycle)
    return updates, results


def _write_no_progress_marker(tmp_path, count=1):
    """Write a ``.popo_recycled`` marker whose progress baseline matches the
    (empty) work dir, so the next wall hit is seen as *no forward progress*.
    This is the marker shape that drives the "single chunk too big" fast-fail
    and the actionable error message the tests assert on."""
    (Path(tmp_path) / ".popo_recycled").write_text(
        json.dumps({"count": count, "records": 0, "at": "t"}), encoding="utf-8")


def test_noop_when_not_on_mps(monkeypatch, tmp_path):
    updates, results = _install(monkeypatch, mps=False,
                                work_dir=str(tmp_path))
    worker.maybe_recycle_mid_document()  # must return, must not recycle
    assert updates == [] and results == []


def test_noop_when_recycle_disabled(monkeypatch, tmp_path):
    updates, results = _install(monkeypatch, disabled=True,
                                work_dir=str(tmp_path))
    worker.maybe_recycle_mid_document()
    assert updates == [] and results == []


def test_noop_when_no_task_in_flight(monkeypatch, tmp_path):
    updates, results = _install(monkeypatch, task_id=None,
                                work_dir=str(tmp_path))
    worker.maybe_recycle_mid_document()
    assert updates == [] and results == []


def test_noop_when_throttled(monkeypatch, tmp_path):
    _install(monkeypatch, work_dir=str(tmp_path))
    monkeypatch.setattr(worker, "_last_recycle_check", time.time())
    worker.maybe_recycle_mid_document()
    assert worker.update_task_status is not None  # (stub installed)


def test_noop_below_safety_margin(monkeypatch, tmp_path):
    # driver 60 < cap 70 - margin 4 = 66 -> healthy, no action.
    updates, results = _install(monkeypatch, work_dir=str(tmp_path),
                                driver_gib=60.0, cap_gib=70.0)
    worker.maybe_recycle_mid_document()
    assert updates == [] and results == []


def test_first_trigger_requeues_writes_marker_and_recycles(monkeypatch, tmp_path):
    updates, results = _install(monkeypatch, work_dir=str(tmp_path),
                                driver_gib=67.0, cap_gib=70.0)
    with pytest.raises(Recycled):
        worker.maybe_recycle_mid_document()
    marker = Path(tmp_path) / ".popo_recycled"
    assert marker.exists()
    assert results == []  # first chance: not failed yet
    assert any(s == "pending" for _, s, _, _ in updates), updates
    assert not any(s == "failed" for _, s, _, _ in updates), updates


def test_second_trigger_fails_task_with_actionable_error(monkeypatch, tmp_path):
    # A recycle was already spent and the document made no forward progress
    # since (record count unchanged), so the wall is hit again on the same
    # chunk: fail with the actionable error.
    _write_no_progress_marker(tmp_path)
    updates, results = _install(monkeypatch, work_dir=str(tmp_path),
                                 driver_gib=67.0, cap_gib=70.0)
    with pytest.raises(Recycled):
        worker.maybe_recycle_mid_document()
    assert any(s == "failed" for _, s, _, _ in updates), updates
    assert len(results) == 1 and results[0][1].get("status") == "error"
    msg = results[0][1].get("message", "")
    assert "PYTORCH_MPS_HIGH_WATERMARK_RATIO" in msg
    assert "POPO_CHUNK_SIZE" in msg


def test_missing_work_dir_fails_instead_of_requeue_loop(monkeypatch):
    # No work dir -> no place to persist the retry marker -> re-queueing
    # could not bound the retry count, so the task must be failed.
    updates, results = _install(monkeypatch, work_dir="",
                                 driver_gib=67.0, cap_gib=70.0)
    with pytest.raises(Recycled):
        worker.maybe_recycle_mid_document()
    assert any(s == "failed" for _, s, _, _ in updates), updates
    assert not any(s == "pending" for _, s, _, _ in updates), updates
    assert len(results) == 1 and results[0][1].get("status") == "error"


def test_safety_margin_env(monkeypatch):
    monkeypatch.delenv("POPO_MID_DOC_SAFETY_GIB", raising=False)
    assert worker._mid_doc_safety_gib() == 4.0
    monkeypatch.setenv("POPO_MID_DOC_SAFETY_GIB", "8")
    assert worker._mid_doc_safety_gib() == 8.0
    monkeypatch.setenv("POPO_MID_DOC_SAFETY_GIB", "abc")
    assert worker._mid_doc_safety_gib() == 4.0
    monkeypatch.setenv("POPO_MID_DOC_SAFETY_GIB", "-2")
    assert worker._mid_doc_safety_gib() == 4.0


def test_high_watermark_ratio_env(monkeypatch):
    monkeypatch.delenv("PYTORCH_MPS_HIGH_WATERMARK_RATIO", raising=False)
    assert worker._mps_high_watermark_ratio() == 0.75  # torch default
    monkeypatch.setenv("PYTORCH_MPS_HIGH_WATERMARK_RATIO", "0.9")
    assert worker._mps_high_watermark_ratio() == 0.9
    monkeypatch.setenv("PYTORCH_MPS_HIGH_WATERMARK_RATIO", "abc")
    assert worker._mps_high_watermark_ratio() == 0.75
    monkeypatch.setenv("PYTORCH_MPS_HIGH_WATERMARK_RATIO", "0")
    assert worker._mps_high_watermark_ratio() == 0.75
    monkeypatch.setenv("PYTORCH_MPS_HIGH_WATERMARK_RATIO", "1.5")
    assert worker._mps_high_watermark_ratio() == 0.75


def test_alloc_cap_scales_recommended_by_ratio(monkeypatch, tmp_path):
    _install(monkeypatch, work_dir=str(tmp_path), cap_gib=77.8)
    monkeypatch.setenv("PYTORCH_MPS_HIGH_WATERMARK_RATIO", "0.9")
    assert worker._mps_alloc_cap_gib() == pytest.approx(77.8 * 0.9, abs=0.01)
    monkeypatch.setenv("PYTORCH_MPS_HIGH_WATERMARK_RATIO", "1.0")
    assert worker._mps_alloc_cap_gib() == pytest.approx(77.8, abs=0.01)


def test_mid_doc_trigger_uses_ratio_scaled_cap(monkeypatch, tmp_path):
    # recommended 77.8 GiB, ratio 0.9 -> allocator wall 70.0, safety 4
    # -> trigger at 66.0. Against the raw recommendation the trigger would
    # sit at 73.8 - *above* the wall the allocator actually enforces, where
    # the chunk-boundary check can never fire before the OOM.
    updates, results = _install(monkeypatch, work_dir=str(tmp_path),
                                driver_gib=65.0, cap_gib=77.8, ratio="0.9")
    worker.maybe_recycle_mid_document()  # 65 < 70.0 - 4: healthy
    assert updates == [] and results == []
    updates, results = _install(monkeypatch, work_dir=str(tmp_path),
                                driver_gib=66.5, cap_gib=77.8, ratio="0.9")
    with pytest.raises(Recycled) as exc_info:
        worker.maybe_recycle_mid_document()  # 66.5 >= 66.0: recycle
    assert any(s == "pending" for _, s, _, _ in updates), updates
    assert "70.0 GiB" in str(exc_info.value)  # real wall, not the 77.8 rec


# ---------------------------------------------------------------------------
# Reactive OOM handling (worker._handle_oom): the pool crossing the cap
# *inside* a chunk, before maybe_recycle_mid_document's chunk-boundary check
# gets a chance to run.
# ---------------------------------------------------------------------------

_OOM_MSG = ("MPS backend out of memory (MPS allocated: 9.42 GiB, other "
            "allocations: 67.07 GiB, max allowed: 69.98 GiB). Tried to "
            "allocate 71.23 MiB on shared pool.")


def test_is_mps_oom_detection(monkeypatch):
    _install(monkeypatch, work_dir=None)
    assert worker._is_mps_oom(RuntimeError(_OOM_MSG))
    assert worker._is_mps_oom(MemoryError("boom"))
    assert not worker._is_mps_oom(RuntimeError("value error"))
    _install(monkeypatch, mps=False, work_dir=None)
    assert not worker._is_mps_oom(RuntimeError(_OOM_MSG))


def test_oom_first_time_requeues_writes_marker_and_recycles(monkeypatch, tmp_path):
    updates, results = _install(monkeypatch, work_dir=str(tmp_path))
    with pytest.raises(Recycled):
        assert worker._handle_oom("t1", str(tmp_path), RuntimeError(_OOM_MSG))
    assert (Path(tmp_path) / ".popo_recycled").exists()
    assert results == []
    requeued = [m for _, s, m, _ in updates if s == "pending"]
    assert requeued and "out of memory" in requeued[0], updates
    assert not any(s == "failed" for _, s, _, _ in updates), updates


def test_oom_second_time_fails_with_actionable_error(monkeypatch, tmp_path):
    _write_no_progress_marker(tmp_path)
    updates, results = _install(monkeypatch, work_dir=str(tmp_path))
    with pytest.raises(Recycled):
        worker._handle_oom("t1", str(tmp_path), RuntimeError(_OOM_MSG))
    assert any(s == "failed" for _, s, _, _ in updates), updates
    assert len(results) == 1 and results[0][1].get("status") == "error"
    msg = results[0][1].get("message", "")
    assert "PYTORCH_MPS_HIGH_WATERMARK_RATIO" in msg
    assert "POPO_CHUNK_SIZE" in msg


def test_oom_message_reports_actual_max_allowed(monkeypatch, tmp_path):
    # The allocator printed the wall it enforced (69.98, formatted as
    # 70.0); the message must quote it, not the raw 77.8 recommendation
    # the fake reports (which the fallback would print as 77.8).
    _write_no_progress_marker(tmp_path)
    updates, results = _install(monkeypatch, work_dir=str(tmp_path),
                                cap_gib=77.8)
    with pytest.raises(Recycled):
        worker._handle_oom("t1", str(tmp_path), RuntimeError(_OOM_MSG))
    msg = results[0][1].get("message", "")
    assert "cap 70.0 GiB" in msg, msg
    assert "cap 77.8" not in msg, msg


def test_oom_message_falls_back_to_scaled_recommended(monkeypatch, tmp_path):
    # No "max allowed" figure in the message: fall back to the
    # ratio-scaled recommendation (77.8 x 0.9 = 70.0).
    _write_no_progress_marker(tmp_path)
    updates, results = _install(monkeypatch, work_dir=str(tmp_path),
                                cap_gib=77.8, ratio="0.9")
    raw = ("MPS backend out of memory (MPS allocated: 9.42 GiB, other "
           "allocations: 67.07 GiB). Tried to allocate 71.23 MiB on "
           "shared pool.")
    with pytest.raises(Recycled):
        worker._handle_oom("t1", str(tmp_path), RuntimeError(raw))
    msg = results[0][1].get("message", "")
    assert "cap 70.0 GiB" in msg, msg


def test_oom_missing_work_dir_fails_instead_of_requeue_loop(monkeypatch):
    updates, results = _install(monkeypatch, work_dir="")
    with pytest.raises(Recycled):
        worker._handle_oom("t1", "", RuntimeError(_OOM_MSG))
    assert any(s == "failed" for _, s, _, _ in updates), updates
    assert not any(s == "pending" for _, s, _, _ in updates), updates


def test_oom_recycle_disabled_fails_in_place(monkeypatch, tmp_path):
    updates, results = _install(monkeypatch, disabled=True, work_dir=str(tmp_path))
    handled = worker._handle_oom("t1", str(tmp_path), RuntimeError(_OOM_MSG))
    assert handled
    assert any(s == "failed" for _, s, _, _ in updates), updates
    assert not any(s == "pending" for _, s, _, _ in updates), updates
    assert len(results) == 1 and results[0][1].get("status") == "error"
    msg = results[0][1].get("message", "")
    assert "PYTORCH_MPS_HIGH_WATERMARK_RATIO" in msg


def test_oom_non_mps_not_handled(monkeypatch, tmp_path):
    _install(monkeypatch, mps=False, work_dir=str(tmp_path))
    assert worker._handle_oom("t1", str(tmp_path), RuntimeError(_OOM_MSG)) is False


# ---------------------------------------------------------------------------
# Bounded multi-recycle (POPO_MAX_MID_DOC_RECYCLES): a large but fitting
# document needs several fresh-process recycles to finish; a document whose
# single largest chunk cannot fit is failed fast on no forward progress.
# ---------------------------------------------------------------------------

def _add_record(tmp_path, name):
    raw = Path(tmp_path) / "extracted" / "inferred" / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / name).write_text("{}", encoding="utf-8")


def test_first_recycle_marker_records_progress_snapshot(monkeypatch, tmp_path):
    _add_record(tmp_path, "contd_a.json")
    _add_record(tmp_path, "contd_b.json")
    _install(monkeypatch, work_dir=str(tmp_path), driver_gib=67.0, cap_gib=70.0)
    with pytest.raises(Recycled):
        worker.maybe_recycle_mid_document()
    marker = json.loads((Path(tmp_path) / ".popo_recycled").read_text())
    assert marker["count"] == 1
    assert marker["records"] == 2  # the two completed chunks are the baseline


def test_multi_recycle_allows_progress_until_budget_exhausted(monkeypatch, tmp_path):
    monkeypatch.setattr(worker, "MAX_MID_DOC_RECYCLES", 3)
    _add_record(tmp_path, "contd_a.json")
    # Recycle 1: no marker -> re-queue (count 1, records 1).
    updates, results = _install(monkeypatch, work_dir=str(tmp_path),
                                 driver_gib=67.0, cap_gib=70.0)
    with pytest.raises(Recycled):
        worker.maybe_recycle_mid_document()
    assert any(s == "pending" for _, s, _, _ in updates), updates
    assert not any(s == "failed" for _, s, _, _ in updates), updates
    # The fresh process completes a new chunk (record count grows) -> progress.
    _add_record(tmp_path, "contd_b.json")
    # Recycle 2: baseline 1, current 2 -> progress -> re-queue (count 2).
    updates, results = _install(monkeypatch, work_dir=str(tmp_path),
                                 driver_gib=67.0, cap_gib=70.0)
    with pytest.raises(Recycled):
        worker.maybe_recycle_mid_document()
    assert any(s == "pending" for _, s, _, _ in updates), updates
    _add_record(tmp_path, "contd_c.json")
    # Recycle 3: baseline 2, current 3 -> progress -> re-queue (count 3).
    updates, results = _install(monkeypatch, work_dir=str(tmp_path),
                                 driver_gib=67.0, cap_gib=70.0)
    with pytest.raises(Recycled):
        worker.maybe_recycle_mid_document()
    assert any(s == "pending" for _, s, _, _ in updates), updates
    # Recycle 4: budget (3) exhausted -> fail, even though progress was made.
    updates, results = _install(monkeypatch, work_dir=str(tmp_path),
                                 driver_gib=67.0, cap_gib=70.0)
    with pytest.raises(Recycled):
        worker.maybe_recycle_mid_document()
    assert any(s == "failed" for _, s, _, _ in updates), updates
    assert len(results) == 1 and results[0][1].get("status") == "error"


def test_oom_no_progress_fails_fast_below_budget(monkeypatch, tmp_path):
    # Budget is far from exhausted (default 8), but a recycle was already
    # spent and the document completed no new chunk since: the chunk that OOMed
    # is too big for this machine, so fail immediately rather than burn recycles.
    _write_no_progress_marker(tmp_path, count=1)
    updates, results = _install(monkeypatch, work_dir=str(tmp_path))
    with pytest.raises(Recycled):
        worker._handle_oom("t1", str(tmp_path), RuntimeError(_OOM_MSG))
    assert any(s == "failed" for _, s, _, _ in updates), updates
    assert not any(s == "pending" for _, s, _, _ in updates), updates
    assert len(results) == 1 and results[0][1].get("status") == "error"


def test_oom_with_progress_requeues_and_snapshots_baseline(monkeypatch, tmp_path):
    # A recycle was spent (baseline 0) and the document completed a new chunk
    # since (current 1 > 0): allow another bounded recycle and record the new
    # progress baseline in the marker.
    (Path(tmp_path) / ".popo_recycled").write_text(
        json.dumps({"count": 1, "records": 0, "at": "t"}), encoding="utf-8")
    _add_record(tmp_path, "contd_a.json")
    updates, results = _install(monkeypatch, work_dir=str(tmp_path))
    with pytest.raises(Recycled):
        worker._handle_oom("t1", str(tmp_path), RuntimeError(_OOM_MSG))
    assert any(s == "pending" for _, s, _, _ in updates), updates
    assert not any(s == "failed" for _, s, _, _ in updates), updates
    assert results == []
    marker = json.loads((Path(tmp_path) / ".popo_recycled").read_text())
    assert marker["count"] == 2 and marker["records"] == 1


# ── Idle model release (POPO_MODEL_IDLE_RELEASE_SECONDS) ──────────────────

def _install_idle(monkeypatch, *, seconds=600, loaded=True,
                  task_done_ago=0.0, in_flight=None):
    """Point the idle-release check at a controllable warm/idle state."""
    monkeypatch.setattr(worker, "MODEL_IDLE_RELEASE_SECONDS", seconds)
    monkeypatch.setattr(worker, "_model_loaded", lambda: loaded)
    monkeypatch.setattr(worker, "_last_task_done",
                        time.time() - task_done_ago if task_done_ago > 0 else 0.0)
    monkeypatch.setattr(worker, "_current_task_id", in_flight)


def test_idle_release_off_when_the_window_is_zero(monkeypatch):
    _install_idle(monkeypatch, seconds=0, loaded=True, task_done_ago=10 ** 6)
    assert worker._idle_release_reason() is None


def test_idle_release_warm_window_not_expired(monkeypatch):
    _install_idle(monkeypatch, seconds=600, loaded=True, task_done_ago=60)
    assert worker._idle_release_reason() is None


def test_idle_release_fires_after_window(monkeypatch):
    _install_idle(monkeypatch, seconds=600, loaded=True, task_done_ago=601)
    reason = worker._idle_release_reason()
    assert reason and "idle" in reason and "600" in reason


def test_idle_release_skips_when_model_not_loaded(monkeypatch):
    _install_idle(monkeypatch, seconds=1, loaded=False, task_done_ago=10 ** 6)
    assert worker._idle_release_reason() is None


def test_idle_release_skips_when_task_in_flight(monkeypatch):
    _install_idle(monkeypatch, seconds=1, loaded=True, task_done_ago=10 ** 6,
                  in_flight="t-running")
    assert worker._idle_release_reason() is None


def test_idle_release_skips_before_first_task(monkeypatch):
    # Fresh process image: nothing has finished yet (_last_task_done == 0),
    # so there is no warm window to expire.
    _install_idle(monkeypatch, seconds=1, loaded=True, task_done_ago=0)
    assert worker._idle_release_reason() is None


def test_model_loaded_reflects_model_utils_cache(monkeypatch):
    fake = types.ModuleType("model_utils")
    fake._TRANSFORMERS_MODEL = None
    monkeypatch.setitem(sys.modules, "model_utils", fake)
    assert worker._model_loaded() is False
    fake._TRANSFORMERS_MODEL = object()
    assert worker._model_loaded() is True
    monkeypatch.setitem(sys.modules, "model_utils", None)
    monkeypatch.setitem(sys.modules, "post_processing.model_utils", None)
    assert worker._model_loaded() is False
