"""Background worker for processing MinerU-Popo tasks from SQLite queue."""

import math
import os
import shutil
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from api.config import (
    get_model_path,
    get_temp_dir,
    SYNC_TIMEOUT,
    TASK_TTL_SECONDS,
)
from api.services.queue import (
    init_db,
    pop_task,
    update_task_status,
    get_task_status,
    save_task_result,
)


def process_task(task_id: str, worker_id: str) -> None:
    """
    Process a single task from the queue.

    Args:
        task_id: The task identifier
        worker_id: The worker identifier
    """
    task = get_task_status(task_id)
    if not task:
        return

    doc_id = task.get("doc_id", "")
    model = task.get("model", "")
    work_dir = task.get("work_dir", "")

    try:
        # Ensure project paths are available
        PROJECT_ROOT = Path(__file__).resolve().parents[2]
        post_processing_dir = PROJECT_ROOT / "post_processing"
        data_engine_dir = PROJECT_ROOT / "data_engine"
        for d in [str(PROJECT_ROOT), str(post_processing_dir), str(data_engine_dir)]:
            if d not in sys.path:
                sys.path.insert(0, d)

        # Folder-source tasks (POST /tasks/folder) read the MinerU output
        # directly from the user-selected directory; ZIP tasks use the
        # extracted copy under the temp work dir.
        source_folder = (task.get("source_folder") or "").strip()
        if source_folder:
            extract_dir = Path(source_folder)
        else:
            extract_dir = Path(work_dir) / "extracted"

        # Step 1: Normalize labels (5% -> 15%)
        update_task_status(task_id, "processing", "[5%] Normalizing labels...")
        from api.services.normalize import normalize_ocr_output
        normalize_dir = extract_dir / "normalized"
        pages = normalize_ocr_output(model, str(extract_dir), str(normalize_dir), doc_id)

        total_pages = len(pages)
        update_task_status(
            task_id, "processing",
            f"[15%] Labels normalized ({total_pages} pages), starting inference..."
        )

        # Step 2: Run inference (15% -> 85%) — the heavy step
        from api.services.infer import run_inference
        pdf_files = sorted(extract_dir.rglob("*.pdf"))
        pdf_path = None
        if pdf_files:
            origin = [p for p in pdf_files if "_origin" in p.stem]
            pdf_path = str(origin[0]) if origin else str(pdf_files[0])

        # Phase ranges for progress calculation (15%–85% for inference)
        # Each phase has a start/end percentage range
        _phase_ranges = {
            "contd": (20, 40),   # Text truncation: 20%-40%
            "title": (40, 60),   # Title hierarchy: 40%-60%
            "image": (60, 75),   # Image-text association: 60%-75%
        }
        # Track chunk counts per phase for fine-grained progress
        _phase_chunk_total = {}
        _phase_chunk_current = {}

        # Token-count scale for the saturating within-chunk progress curve.
        # A chunk generating ~256 tokens fills ~63% of its sub-range, ~512
        # ~86%, ~1024 ~98%. Chunks that finish early (few tokens) fill less
        # before the next chunk's start report snaps forward.
        _TOKEN_PROGRESS_SCALE = 256.0

        def _on_infer_progress(phase: str, message: str) -> None:
            # Handle within-chunk token progress
            # (e.g. "image_chunk_token" with message "1/2:128")
            if phase.endswith("_chunk_token"):
                task_name = phase.replace("_chunk_token", "")
                if task_name in _phase_ranges:
                    start_pct, end_pct = _phase_ranges[task_name]
                    chunk_part, _, count_part = message.partition(":")
                    try:
                        current, total = chunk_part.split("/")
                        current, total = int(current), int(total)
                        count = int(count_part)
                    except (ValueError, AttributeError):
                        current, total, count = 1, 1, 0
                    if total <= 0:
                        total = 1
                    _phase_chunk_current[task_name] = current
                    _phase_chunk_total[task_name] = total
                    # Chunk i occupies phase-progress [(i-1)/total, i/total).
                    # Fill that sub-range with a saturating curve over tokens.
                    chunk_start = (current - 1) / total
                    chunk_span = 1.0 / total
                    within = 1.0 - math.exp(-count / _TOKEN_PROGRESS_SCALE)
                    phase_progress = max(0.0, min(1.0, chunk_start + within * chunk_span))
                    pct = int(start_pct + phase_progress * (end_pct - start_pct))
                    update_task_status(
                        task_id, "processing",
                        f"[{pct}%] {task_name}: chunk {current}/{total} ({count} tok)"
                    )
                return

            # Handle chunk-level progress (e.g., "contd_chunk", "title_chunk", "image_chunk")
            if phase.endswith("_chunk"):
                task_name = phase.replace("_chunk", "")
                if task_name in _phase_ranges:
                    start_pct, end_pct = _phase_ranges[task_name]
                    # Parse "current/total" from message
                    try:
                        current, total = message.split("/")
                        current, total = int(current), int(total)
                        _phase_chunk_current[task_name] = current
                        _phase_chunk_total[task_name] = total
                        # Report the chunk's START position so within-chunk
                        # token progress can fill the rest of its sub-range.
                        progress = (current - 1) / total if total > 0 else 1.0
                        pct = int(start_pct + progress * (end_pct - start_pct))
                    except (ValueError, AttributeError):
                        pct = start_pct
                    update_task_status(
                        task_id, "processing",
                        f"[{pct}%] {task_name}: chunk {message}"
                    )
                return

            # Handle phase start events to capture total chunks
            if phase.endswith("_start"):
                task_name = phase.replace("_start", "")
                if task_name in _phase_ranges:
                    # Extract chunk count from message like "Text truncation analysis (5 chunks)"
                    import re
                    match = re.search(r'\((\d+) chunks\)', message)
                    if match:
                        _phase_chunk_total[task_name] = int(match.group(1))
                        _phase_chunk_current[task_name] = 0
                    start_pct, _ = _phase_ranges[task_name]
                    update_task_status(
                        task_id, "processing",
                        f"[{start_pct}%] {message}"
                    )
                return

            # Handle phase done events
            if phase.endswith("_done"):
                task_name = phase.replace("_done", "")
                if task_name in _phase_ranges:
                    _, end_pct = _phase_ranges[task_name]
                    update_task_status(
                        task_id, "processing",
                        f"[{end_pct}%] {message}"
                    )
                return

            # Default fallback
            update_task_status(task_id, "processing", f"[50%] {message}")

        infer_dir = extract_dir / "inferred"
        elements = run_inference(
            doc_id, pages, str(infer_dir),
            pdf_path=pdf_path,
            progress_callback=_on_infer_progress,
        )

        element_count = len(elements) if isinstance(elements, list) else 0
        update_task_status(
            task_id, "processing",
            f"[85%] Inference done ({total_pages} pages, {element_count} elements), building tree..."
        )

        # Step 3: Build document tree (85% -> 95%)
        from api.services.tree_builder import build_tree
        tree_dir = extract_dir / "tree"
        txt_dir = extract_dir / "txt"
        tree_data = build_tree(elements, str(tree_dir), str(txt_dir), doc_id)

        # Save result (95% -> 100%)
        update_task_status(task_id, "processing", "[95%] Saving result...")
        # Ensure toc is always a valid dict (never None or empty)
        toc_data = tree_data.get("toc")
        if not toc_data:
            toc_data = {"ranges": [], "entries": [], "page_types": {}}
        # Ensure metadata is always a valid dict
        metadata_data = tree_data.get("metadata")
        if not metadata_data:
            metadata_data = {}
        result = {
            "doc_id": doc_id,
            "status": "success",
            "message": "Document processed successfully",
            "tree": tree_data["tree"],
            "toc": toc_data,
            "metadata": metadata_data,
        }
        # Debug: log toc data before saving
        print(f"  [worker] toc data type: {type(toc_data)}")
        print(f"  [worker] toc entries count: {len(toc_data.get('entries', []))}")
        print(f"  [worker] toc ranges: {toc_data.get('ranges', [])}")
        save_task_result(task_id, result)

        update_task_status(task_id, "completed", f"[100%] Processing completed ({total_pages} pages)")

    except Exception as e:
        error_msg = str(e)
        save_task_result(task_id, {
            "doc_id": doc_id,
            "status": "error",
            "message": error_msg,
            "tree": "",
        })
        update_task_status(task_id, "failed", f"Processing failed: {error_msg}", error=error_msg)


# Counter for tracking processed documents (for periodic restart)
_processed_count = 0


def cleanup_old_work_dirs(max_age_seconds: Optional[int] = None) -> int:
    """Remove work directories that are no longer needed.

    Each task extracts a full ZIP plus inference output under
    ``get_temp_dir()/{task_id}``. The async worker path never deletes these, so
    the temp dir grows without bound and can eventually fill the disk (which
    would make inference writes fail). This reclaims that space.

    A directory is removed only when BOTH hold:
      * its task is NOT pending/processing (active work is never touched), AND
      * it is older than *max_age_seconds* (default TASK_TTL_SECONDS) by mtime.

    Returns the number of directories removed.
    """
    if max_age_seconds is None:
        max_age_seconds = TASK_TTL_SECONDS
    temp_dir = get_temp_dir()
    if not temp_dir.exists():
        return 0
    now = time.time()
    removed = 0
    for entry in temp_dir.iterdir():
        if not entry.is_dir():
            continue
        # Never remove a dir whose task is still pending/processing.
        try:
            task = get_task_status(entry.name)
        except Exception:
            task = None
        if task is not None and task.get("status") in ("pending", "processing"):
            continue
        try:
            age = now - entry.stat().st_mtime
        except OSError:
            continue
        if age < max_age_seconds:
            continue
        try:
            shutil.rmtree(entry, ignore_errors=True)
            removed += 1
            print(f"[cleanup] removed old work dir: {entry.name}")
        except Exception:
            pass
    return removed


def run_worker(worker_id: Optional[str] = None) -> None:
    """
    Run the worker loop, continuously processing tasks from the queue.

    Supports automatic restart after processing N documents to prevent
    memory leaks from accumulating over time. Set POPO_WORKER_RESTART_INTERVAL
    environment variable to enable (e.g., POPO_WORKER_RESTART_INTERVAL=10).

    Args:
        worker_id: Optional worker identifier, generated if not provided
    """
    global _processed_count
    if not worker_id:
        worker_id = f"worker-{uuid.uuid4().hex[:8]}"

    # Get restart interval from environment (0 or not set = disabled)
    restart_interval = int(os.environ.get("POPO_WORKER_RESTART_INTERVAL", "0"))

    # Ensure database is initialized (important when running standalone)
    init_db()

    # Reclaim temp space left by old finished/failed tasks on startup.
    try:
        _removed = cleanup_old_work_dirs()
        if _removed:
            print(f"[{worker_id}] Startup cleanup removed {_removed} old work dir(s)")
    except Exception as e:
        print(f"[{worker_id}] Startup work-dir cleanup failed: {e}")

    print(f"[{worker_id}] Starting worker...")
    if restart_interval > 0:
        print(f"[{worker_id}] Auto-restart enabled after {restart_interval} documents")

    try:
        while True:
            task_id = pop_task()
            if task_id:
                print(f"[{worker_id}] Processing task: {task_id}")
                process_task(task_id, worker_id)
                print(f"[{worker_id}] Task {task_id} completed")
                _processed_count += 1

                # Periodically reclaim temp space from finished/failed tasks.
                try:
                    cleanup_old_work_dirs()
                except Exception as e:
                    print(f"[{worker_id}] work-dir cleanup failed: {e}")

                # Check if restart is needed
                if restart_interval > 0 and _processed_count >= restart_interval:
                    print(f"[{worker_id}] Restarting after {_processed_count} documents "
                          f"(interval: {restart_interval}) to free memory...")
                    # Re-initialize database connection after restart
                    init_db()
                    _processed_count = 0
                    # Note: We don't actually exit here because the model is a global
                    # singleton. Instead, we trigger a deep GC to help free memory.
                    import gc
                    gc.collect()
            else:
                # No task available, sleep briefly before polling again
                time.sleep(1)
    except KeyboardInterrupt:
        print(f"[{worker_id}] Shutting down...")
    finally:
        print(f"[{worker_id}] Worker stopped.")


def run_worker_async() -> None:
    """
    Run worker in a background thread.

    This is used when starting the worker alongside the FastAPI server.
    """
    import threading

    worker_id = f"worker-{uuid.uuid4().hex[:8]}"
    thread = threading.Thread(target=run_worker, args=(worker_id,), daemon=True)
    thread.start()
    print(f"Background worker {worker_id} started in thread.")