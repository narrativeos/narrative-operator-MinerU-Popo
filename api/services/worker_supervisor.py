"""
Worker process supervisor (runs inside the API process).

The API process and the inference worker are separate processes:

  * The API process (this supervisor's host) only serves HTTP. It never
    loads the model, so its memory stays flat and it is never recycled —
    clients that poll it (e.g. the TraceView desktop app) never see a
    connection drop, no matter how many times the worker re-execs.
  * The worker process (``python -m api.services.worker``) runs the
    inference pipeline from the SQLite task queue. It may replace its own
    process image via os.execv to release the unreclaimable PyTorch MPS
    allocator pool; the PID is preserved, so this supervisor keeps a valid
    handle and simply keeps watching the same process.
  * If the worker crashes (OOM kill, bug), the monitor thread respawns it
    with backoff, and the fresh worker re-queues any task the dead worker
    left in 'processing' (queue.reset_stale_processing_tasks).

Set POPO_API_SPAWN_WORKER=0 to disable the in-process supervisor (used by
start_popo_local.sh "all" mode, which manages its own worker process).
"""

import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import List, Optional

# The repo root (this file lives in <root>/api/services/).
PROJECT_ROOT = Path(__file__).resolve().parents[2]


class WorkerSupervisor:
    """Spawn and monitor the inference worker child process."""

    MAX_RESTARTS = 5        # respawns allowed within RESTART_WINDOW
    RESTART_WINDOW = 600.0  # seconds

    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen] = None
        self._monitor: Optional[threading.Thread] = None
        self._stopping = False
        self._restart_times: List[float] = []

    @property
    def pid(self) -> Optional[int]:
        """The worker's PID while it is alive, else None."""
        if self._proc is not None and self._proc.poll() is None:
            return self._proc.pid
        return None

    def start(self) -> None:
        """Spawn the worker and start the monitor thread."""
        self._stopping = False
        self._spawn()
        self._monitor = threading.Thread(
            target=self._monitor_loop, name="worker-supervisor", daemon=True
        )
        self._monitor.start()

    def stop(self) -> None:
        """Terminate the worker (called on API shutdown)."""
        self._stopping = True
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        if self._monitor is not None:
            self._monitor.join(timeout=5)

    def _spawn(self) -> None:
        # Inherit the environment (POPO_*, PYTORCH_MPS_*) and stdio, so the
        # worker's logs flow into the API process's log — the same stream
        # the desktop app / shell script captures. The child stays in the
        # API process's process group, so killing that group (Tauri
        # shutdown, script cleanup) takes both processes down together.
        self._proc = subprocess.Popen(
            [sys.executable, "-m", "api.services.worker"],
            cwd=str(PROJECT_ROOT),
            env=os.environ,
        )
        print(
            f"[supervisor] worker process started (pid {self._proc.pid}); "
            f"it may re-exec itself (same PID) to release MPS memory",
            flush=True,
        )

    def _monitor_loop(self) -> None:
        while not self._stopping:
            time.sleep(5)
            proc = self._proc
            if proc is None or proc.poll() is None:
                continue
            if self._stopping:
                return
            # The worker exited on its own (crash, OOM kill, ...).
            now = time.time()
            self._restart_times = [
                t for t in self._restart_times if now - t < self.RESTART_WINDOW
            ]
            if len(self._restart_times) >= self.MAX_RESTARTS:
                print(
                    f"[supervisor] worker exited (code {proc.returncode}) "
                    f"{self.MAX_RESTARTS} times within {int(self.RESTART_WINDOW)}s; "
                    f"not respawning. Check the worker log above.",
                    flush=True,
                )
                self._proc = None
                return
            self._restart_times.append(now)
            print(
                f"[supervisor] worker exited (code {proc.returncode}); "
                f"respawning (its in-flight task, if any, will be re-queued)...",
                flush=True,
            )
            self._spawn()
