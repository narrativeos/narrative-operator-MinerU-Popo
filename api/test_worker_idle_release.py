"""Tests for the idle model release - the on-demand mode of
POPO_MODEL_IDLE_RELEASE_SECONDS (api/services/worker.py:
_idle_release_reason).

Releasing the model is the worker recycling its own process image (os.execv),
because no in-process call shrinks the allocator pool. So what matters is the
decision of when that happens, and the four cases it must get right: never in
the middle of a document, never in a worker that holds no model, not before the
warm window after the last document has passed, and not at all while the mode
is off.

No worker loop runs here. The globals the decision reads are set directly, the
way test_monitor.py writes a fake heartbeat.
"""

import importlib
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import api.config as config  # noqa: E402
import api.services.worker as worker  # noqa: E402


@pytest.fixture()
def fresh_config():
    """api.config the way an import would see it, with the env back afterwards."""
    saved = os.environ.get("POPO_MODEL_IDLE_RELEASE_SECONDS")
    yield importlib.reload(config)
    if saved is None:
        os.environ.pop("POPO_MODEL_IDLE_RELEASE_SECONDS", None)
    else:
        os.environ["POPO_MODEL_IDLE_RELEASE_SECONDS"] = saved
    importlib.reload(config)


def test_the_shipped_default_is_the_five_minute_window(fresh_config):
    """The service runs the on-demand mode unless told otherwise (popo_setup.py: MODEL_IDLE_DEFAULT)."""
    assert fresh_config.MODEL_IDLE_RELEASE_SECONDS == 300


@pytest.fixture()
def loaded(monkeypatch):
    """A worker image with the weights resident and one document finished 100 s ago."""
    monkeypatch.setattr(worker, "_model_loaded", lambda: True)
    monkeypatch.setattr(worker, "_current_task_id", None)
    monkeypatch.setattr(worker, "_last_task_done", time.time() - 100)
    return monkeypatch


def test_the_model_stays_when_the_mode_is_off(loaded):
    """--model-idle 0: a loaded model is a warm model, whatever the idle clock says."""
    loaded.setattr(worker, "MODEL_IDLE_RELEASE_SECONDS", 0)
    assert worker._idle_release_reason() is None


def test_the_gpu_goes_back_once_the_window_expired(loaded):
    loaded.setattr(worker, "MODEL_IDLE_RELEASE_SECONDS", 60)
    why = worker._idle_release_reason()
    assert why is not None and "60" in why and "idle" in why


def test_the_warm_window_is_honoured(loaded):
    """Two documents a minute apart should not pay for a reload in between."""
    loaded.setattr(worker, "MODEL_IDLE_RELEASE_SECONDS", 600)
    assert worker._idle_release_reason() is None


def test_a_document_in_flight_is_never_interrupted(loaded):
    loaded.setattr(worker, "MODEL_IDLE_RELEASE_SECONDS", 60)
    loaded.setattr(worker, "_current_task_id", "t1")
    assert worker._idle_release_reason() is None


def test_a_worker_without_the_model_has_nothing_to_release(loaded):
    """Re-execting an idle worker that never loaded anything would just churn."""
    loaded.setattr(worker, "MODEL_IDLE_RELEASE_SECONDS", 60)
    loaded.setattr(worker, "_model_loaded", lambda: False)
    assert worker._idle_release_reason() is None


def test_a_worker_that_never_had_a_task_is_left_alone(loaded):
    loaded.setattr(worker, "MODEL_IDLE_RELEASE_SECONDS", 60)
    loaded.setattr(worker, "_last_task_done", 0.0)
    assert worker._idle_release_reason() is None
