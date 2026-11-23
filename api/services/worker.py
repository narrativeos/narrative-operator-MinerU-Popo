"""Background worker for processing MinerU-Popo tasks from SQLite queue.

The worker is designed to run in its own process: the API process spawns it
(``python -m api.services.worker``, see api/services/worker_supervisor.py)
so it can recycle its own process image (os.execv, same PID) to release the
unreclaimable PyTorch MPS allocator pool while the API process — and any
client polling it — keeps running.
"""

import json
import math
import os
import re
import shutil
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

from api.config import (
    DISABLE_PROCESS_RECYCLE,
    MAX_MID_DOC_RECYCLES,
    MODEL_IDLE_RELEASE_SECONDS,
    MPS_POOL_LIMIT_GB,
    MPS_POOL_LIMIT_RATIO,
    WORKER_RESTART_INTERVAL,
    get_model_path,
    get_temp_dir,
    TASK_TTL_SECONDS,
)
from api.services.queue import (
    init_db,
    pop_task,
    reset_stale_processing_tasks,
    set_task_inferred_path,
    update_task_status,
    get_task_status,
    save_task_result,
)


def _completion_message(total_pages: int, missing: str = "") -> str:
    """The line a finished document leaves in the task's progress field.

    The note about pages the PDF does not have rides here because this is the line the monitor page shows for a
    completed task and the one ``GET /tasks/{id}`` answers with - the log line in post_processing is not where
    anyone looks for the outcome of one document.
    """
    return f"[100%] Processing completed ({total_pages} pages)" + (f" · {missing}" if missing else "")


def _write_structure_sidecars(tree_dir, doc_id: str, tree_data: Dict[str, Any]) -> None:
    """Write the M4-A sidecars: structure spine + rev-1 baseline lineage.

    docs/toc-metadata-schema.md: the baseline run is revision 1 so retoc
    replays append onto a numbered history instead of starting one. Called
    right after build_tree, when the artifact directory and tree are fresh
    on disk.
    """
    from toc_rules import default_pack, pack_info
    from toc_eval.score import extract_title_sequence
    from toc_structure import (
        append_revision,
        build_structure,
        init_revisions,
        revisions_filename,
        structure_filename,
        structure_metrics,
        write_json,
    )

    seq = extract_title_sequence(tree_data["tree"])
    rev_doc = init_revisions(doc_id)
    rev = append_revision(
        rev_doc,
        source="baseline",
        rule_pack=pack_info(default_pack()),
        overrides={},
        level_diff=[],
        metrics=structure_metrics(seq),
    )
    structure = build_structure(doc_id, tree_data["tree"], tree_data.get("toc") or {}, head=rev["rev"])
    write_json(Path(tree_dir) / structure_filename(doc_id), structure)
    write_json(Path(tree_dir) / revisions_filename(doc_id), rev_doc)


def process_task(task_id: str, worker_id: str) -> None:
    """
    Process a single task from the queue.

    Args:
        task_id: The task identifier
        worker_id: The worker identifier
    """
    global _current_task_id, _current_work_dir
    task = get_task_status(task_id)
    if not task:
        return

    doc_id = task.get("doc_id", "")
    model = task.get("model", "")
    work_dir = task.get("work_dir", "")
    # embed_images: archive the images the tree references into the result
    # artifact so it is self-contained (default: off, keep referencing the
    # MinerU folder).
    embed_images = bool(int(task.get("embed_images") or 0))
    # output_epub: render {doc_id}.epub into the artifact after tree
    # building (default off). output_format == "epub" implies it too.
    output_epub = bool(int(task.get("output_epub") or 0))
    output_format = (task.get("output_format") or "json").strip().lower()

    # Expose the in-flight task to maybe_recycle_mid_document() (called from
    # the inference chunk loop): if the MPS pool grows past the machine's
    # headroom mid-document, it re-queues (or fails) THIS task.
    _current_task_id = task_id
    _current_work_dir = work_dir or ""

    try:
        # Ensure project paths are available
        PROJECT_ROOT = Path(__file__).resolve().parents[2]
        post_processing_dir = PROJECT_ROOT / "post_processing"
        data_engine_dir = PROJECT_ROOT / "data_engine"
        for d in [str(PROJECT_ROOT), str(post_processing_dir), str(data_engine_dir)]:
            if d not in sys.path:
                sys.path.insert(0, d)

        # Three input shapes:
        #   * JSON-source tasks (POST /process/json): pre-normalized pages
        #     saved at work_dir/input_pages.json by the API process.
        #   * Folder-source tasks (POST /tasks/folder): read the MinerU
        #     output directly from the user-selected directory.
        #   * ZIP tasks (POST /tasks): the extracted copy under the temp
        #     work dir.
        json_input_path = None
        if work_dir:
            candidate = Path(work_dir) / "input_pages.json"
            if candidate.is_file():
                json_input_path = candidate
        source_folder = (task.get("source_folder") or "").strip()
        source_root = None
        if json_input_path is None and source_folder:
            extract_dir = source_root = Path(source_folder)
        elif json_input_path is None:
            extract_dir = source_root = Path(work_dir) / "extracted"
        # Where this run's intermediates go. A JSON-source task has no extract_dir at all - it arrived as pages, not
        # as files - and its work_dir is the API's to delete, so the run stages there; the other two shapes keep
        # staging beside the files they were given (folder tasks next to the user's own directory, as before).
        stage_dir = extract_dir if json_input_path is None else Path(work_dir)

        # Step 1: Normalize labels (5% -> 15%)
        update_task_status(task_id, "processing", "[5%] Normalizing labels...")
        if json_input_path is not None:
            from api.services.normalize import normalize_from_json
            pages = json.loads(json_input_path.read_text(encoding="utf-8"))
            normalize_dir = Path(work_dir) / "normalized"
            pages = normalize_from_json(model, pages, str(normalize_dir), doc_id)
        else:
            from api.services.normalize import normalize_ocr_output
            normalize_dir = extract_dir / "normalized"
            pages = normalize_ocr_output(model, str(extract_dir), str(normalize_dir), doc_id)

        total_pages = len(pages)
        if _model_loaded():
            update_task_status(
                task_id, "processing",
                f"[15%] Labels normalized ({total_pages} pages), starting inference..."
            )
        else:
            # Cold worker: the first chunk of inference will block on
            # from_pretrained (minutes). Say so in the task status instead of
            # letting the client watch a silent "[15%] starting inference".
            update_task_status(
                task_id, "processing",
                f"[15%] Labels normalized ({total_pages} pages); "
                "loading model (cold start)..."
            )

        # Step 2: Run inference (15% -> 85%) — the heavy step
        from api.services.infer import run_inference_with_path
        pdf_path = None
        if json_input_path is None:
            # JSON-source tasks carry no PDF; VLM page rendering is skipped.
            pdf_files = sorted(extract_dir.rglob("*.pdf"))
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

        def _on_infer_progress(phase: str, message: str,
                               data: Optional[Dict[str, Any]] = None) -> None:
            # Keep the monitor heartbeat fresh while the loop is blocked
            # in this document (writes are coalesced to ~1/s).
            _write_heartbeat(_worker_id)
            # Handle within-chunk token progress
            # (e.g. "image_chunk_token" with message "1/2:128")
            if phase.endswith("_chunk_token"):
                task_name = phase.replace("_chunk_token", "")
                if task_name in _phase_ranges:
                    start_pct, end_pct = _phase_ranges[task_name]
                    # Structured data first (see inference._report); the
                    # "i/n:tok" parse is the fallback for two-parameter
                    # callbacks that never see the data dict.
                    if data and "current" in data and "total" in data:
                        current, total = int(data["current"]), int(data["total"])
                        count = int(data.get("tokens", 0))
                    else:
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
                    # Structured data first, "current/total" parse as fallback
                    try:
                        if data and "current" in data and "total" in data:
                            current, total = int(data["current"]), int(data["total"])
                        else:
                            current, total = message.split("/")
                            current, total = int(current), int(total)
                        _phase_chunk_current[task_name] = current
                        _phase_chunk_total[task_name] = total
                        # Report the chunk's START position so within-chunk
                        # token progress can fill the rest of its sub-range.
                        progress = (current - 1) / total if total > 0 else 1.0
                        pct = int(start_pct + progress * (end_pct - start_pct))
                    except (ValueError, AttributeError, TypeError):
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

        infer_dir = stage_dir / "inferred"
        elements, inferred_path = run_inference_with_path(
            doc_id, pages, str(infer_dir),
            pdf_path=pdf_path,
            progress_callback=_on_infer_progress,
        )
        # Keep the elements JSON addressable for POST /tasks/{id}/retoc
        # until the work dir's TTL removes it (toc-self-learning-loop §2.4).
        set_task_inferred_path(task_id, str(inferred_path))

        element_count = len(elements) if isinstance(elements, list) else 0
        # A part of a book: pages the OCR numbered that the PDF does not contain were rendered as numbered blanks.
        # Ask while this document's count is what inference just recorded, and let it ride to the end.
        try:
            from inference import missing_pages_summary
            missing_pages = missing_pages_summary()
        except Exception:
            missing_pages = ""
        update_task_status(
            task_id, "processing",
            f"[85%] Inference done ({total_pages} pages, {element_count} elements), building tree..."
        )

        # Step 3: Build document tree (85% -> 95%)
        from api.services.tree_builder import build_tree
        tree_dir = stage_dir / "tree"
        txt_dir = stage_dir / "txt"
        tree_data = build_tree(elements, str(tree_dir), str(txt_dir), doc_id)

        # TOC metadata standard structure (docs/toc-metadata-schema.md M4-A):
        # the structure spine + a baseline revision ride beside the tree
        # artifact so later retoc replays extend a lineage instead of
        # overwriting history. A sidecar failure is I/O noise and never
        # fails an otherwise completed document.
        try:
            _write_structure_sidecars(tree_dir, doc_id, tree_data)
        except Exception as e:
            print(f"  [worker] toc structure sidecar skipped: {e}")

        # Optional image archiving (embed_images): copy the images the tree
        # references out of the MinerU folder into the artifact directory so
        # the popo result is self-contained. References that cannot be
        # resolved locally are reported in the result, never fatal.
        image_dir = ""
        images_archived: list = []
        images_missing: list = []
        if embed_images:
            from api.services.image_archiver import archive_images
            stats = archive_images(tree_data["tree"], source_root, tree_dir)
            images_archived = stats["archived"]
            images_missing = stats["missing"] + stats["rejected"]
            if images_archived:
                image_dir = str(tree_dir / "images")

        # Optional EPUB rendering (output_epub, implied by output_format
        # "epub"): build the self-contained EPUB 3 archive into the artifact
        # directory. Images resolve from the archived copies when present,
        # otherwise straight from the MinerU folder.
        epub_path = ""
        if output_epub or output_format == "epub":
            from api.services.epub_builder import build_epub, pick_cover_from_blocks
            page_types = (tree_data.get("toc") or {}).get("page_types") or {}
            epub_stats = build_epub(
                tree_data["tree"],
                Path(image_dir).parent if image_dir else source_root,
                tree_dir / f"{doc_id}.epub",
                doc_id=doc_id,
                # The cover judgement reads MinerU's page-type annotation:
                # cover-page images are dropped before the tree is built, so
                # the hint comes from the inference blocks and page_types
                # covers the images that did make it into the tree.
                page_types=page_types,
                cover_src_hint=pick_cover_from_blocks(elements, page_types),
            )
            epub_path = str(tree_dir / f"{doc_id}.epub")
            print(
                f"  [worker] epub: {epub_stats['chapters']} chapters, "
                f"{epub_stats['toc_entries']} toc entries, "
                f"cover {epub_stats['cover']}, "
                f"{len(epub_stats['images_embedded'])} images embedded, "
                f"{len(epub_stats['images_missing'])} missing"
            )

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
            # Flat page-furniture list double-written by the tree builder
            # (header/footer/page_number nodes; see OUTPUT_CHANGELOG.md).
            "supplements": tree_data.get("supplements", []),
            "metadata": metadata_data,
            # Image archiving (embed_images): directory of the archived
            # copies inside the artifact, plus per-reference statistics.
            # Empty/0 when archiving is off or nothing could be archived.
            "image_dir": image_dir,
            "images_archived": len(images_archived),
            "images_missing": len(images_missing),
            # EPUB rendering (output_epub): path of the generated archive
            # inside the artifact; empty when EPUB output is off.
            "epub_path": epub_path,
            # Markdown rendering of the restructured tree: always written
            # beside the tree JSON in the artifact directory (markdown.md),
            # so the artifact mirrors MinerU's own output layout.
            "markdown_path": tree_data.get("markdown_path", ""),
        }
        # Debug: log toc data before saving
        print(f"  [worker] toc data type: {type(toc_data)}")
        print(f"  [worker] toc entries count: {len(toc_data.get('entries', []))}")
        print(f"  [worker] toc ranges: {toc_data.get('ranges', [])}")
        save_task_result(task_id, result)

        update_task_status(task_id, "completed", _completion_message(total_pages, missing_pages))

        # The document finished: drop the mid-document recycle marker (left
        # behind if a first-chance recycle re-queued it earlier) so a later
        # re-run of this same work dir gets a fresh first-chance re-queue
        # instead of failing immediately on the stale marker.
        if work_dir:
            try:
                _recycled_marker = Path(work_dir) / ".popo_recycled"
                if _recycled_marker.exists():
                    _recycled_marker.unlink()
            except Exception:
                pass

        # Release MPS memory back to the OS between documents.
        # Without this, the PyTorch MPS allocator's internal pool grows to the
        # peak allocation of the heaviest document and never shrinks, causing
        # "other allocations" to accumulate until the next document OOMs.
        try:
            from model_utils import clean_memory
            clean_memory()
        except Exception:
            pass

    except Exception as e:
        # An MPS out-of-memory that beat the chunk-boundary check (the
        # unreclaimable pool crossed the machine's cap inside a chunk) is
        # handled like the proactive mid-document wall: one bounded
        # fresh-process retry - the fresh process replays the completed
        # chunks from their cached records - then an actionable failure,
        # with a process recycle either way so the next document starts
        # from a clean pool. Any other error falls through to the plain
        # failure recording below.
        handled = _handle_oom(task_id, work_dir, e)
        if not handled:
            error_msg = str(e)
            save_task_result(task_id, {
                "doc_id": doc_id,
                "status": "error",
                "message": error_msg,
                "tree": "",
            })
            update_task_status(task_id, "failed", f"Processing failed: {error_msg}", error=error_msg)
    finally:
        # Clear the in-flight task so a later mid-document check (from
        # another code path) can never act on a finished task.
        _current_task_id = None
        _current_work_dir = ""


# Counter for tracking processed documents (for periodic restart)
_processed_count = 0

# Throttle for the recycle check (the worker loop spins every second while
# idle; reading the pool is cheap, but we still avoid doing it every tick).
_last_recycle_check = 0.0

# The task currently being processed, so the mid-document pool check
# (maybe_recycle_mid_document, called from the inference chunk loop) can
# re-queue or fail it. Cleared when process_task finishes.
_current_task_id: Optional[str] = None
_current_work_dir: str = ""
_worker_id: str = ""

# When the last document finished in THIS process image (0.0 = none yet).
# Drives the idle model release (POPO_MODEL_IDLE_RELEASE_SECONDS, 300 by
# default): the model stays warm this long after the last task, then the
# process recycles itself to hand the GPU back to the OS.
_last_task_done = 0.0

# Cached torch device name for the monitor heartbeat ("mps"/"cuda"/"cpu", plus the card when one was picked).
_device_cached: Optional[str] = None

# Last heartbeat write (1 s coalescing window; see _write_heartbeat).
_last_heartbeat = 0.0


def _model_loaded() -> bool:
    """True when this process image has the Popo weights resident.

    Checks model_utils' module-level cache without importing anything heavy:
    before the first inference call the module is not even imported, which
    itself means nothing is loaded.
    """
    mod = sys.modules.get("model_utils") or sys.modules.get("post_processing.model_utils")
    return mod is not None and getattr(mod, "_TRANSFORMERS_MODEL", None) is not None


def _device_name() -> str:
    """The torch device this process would use (cached; for the monitor).

    On a multi-card machine a masked process sees exactly one device, so the mask is the only thing that says which
    card the work is really on - worth the one word in the page. ``cuda (card 1)`` is the physical card, not a
    torch device string: inside this process that card is cuda:0.
    """
    global _device_cached
    if _device_cached is None:
        try:
            import torch
            if torch.backends.mps.is_available():
                _device_cached = "mps"
            elif torch.cuda.is_available():
                mask = os.environ.get("CUDA_VISIBLE_DEVICES", "").strip()
                _device_cached = f"cuda (card {mask})" if mask.isdigit() else "cuda"
            else:
                _device_cached = "cpu"
        except Exception:
            _device_cached = "none"
    return _device_cached


def _write_heartbeat(worker_id: str) -> None:
    """Publish this worker's live state for the API's monitor endpoints.

    The API process never loads the model and survives every worker recycle,
    so it reads this small file instead of poking the worker process. The
    API treats a heartbeat older than WORKER_STATE_TTL (see api/main.py) as
    a dead worker. Written atomically; failures are ignored (monitoring must
    never break processing). Calls closer than 1 s apart are coalesced so the
    inference progress callback can keep the heartbeat fresh while the loop is
    blocked inside a long document.
    """
    global _last_heartbeat
    now = time.time()
    if now - _last_heartbeat < 1.0:
        return
    _last_heartbeat = now
    state = {
        "pid": os.getpid(),
        "worker_id": worker_id,
        "updated_at": now,
        "device": _device_name(),
        "model_loaded": _model_loaded(),
        "current_task_id": _current_task_id,
        "processed_count": _processed_count,
        "last_task_done": _last_task_done,
        "idle_release_seconds": MODEL_IDLE_RELEASE_SECONDS,
        "mps_pool_gib": round(_mps_pool_gib(), 2) if _is_mps() else 0.0,
    }
    try:
        path = get_temp_dir() / "worker_state.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def _idle_release_reason(now: Optional[float] = None) -> Optional[str]:
    """Why the idle model should be released now, or None.

    Triggers only in the on-demand mode (POPO_MODEL_IDLE_RELEASE_SECONDS > 0),
    with the model actually loaded, nothing in flight, and the warm window
    expired. The release itself is the existing process recycle (os.execv):
    no in-process call shrinks the MPS allocator pool
    (pytorch/pytorch#145374), so re-exec is the only way to return the GPU.
    """
    if MODEL_IDLE_RELEASE_SECONDS <= 0:
        return None
    if _current_task_id is not None:
        return None
    if _last_task_done <= 0 or not _model_loaded():
        return None
    idle = (time.time() if now is None else now) - _last_task_done
    if idle >= MODEL_IDLE_RELEASE_SECONDS:
        return (f"model idle for {idle:.0f}s "
                f"(POPO_MODEL_IDLE_RELEASE_SECONDS={MODEL_IDLE_RELEASE_SECONDS})")
    return None


def _is_mps() -> bool:
    """True when this process runs on the Apple Silicon MPS backend."""
    try:
        import torch
        return torch.backends.mps.is_available()
    except Exception:
        return False


def _stat_to_bytes(value, counterpart=None) -> float:
    """Normalize an MPS memory stat to bytes.

    torch.mps memory stats are byte counts, but other PyTorch releases may
    report GiB floats. Resolve the unit from magnitude: values >= 1024 are
    bytes (a GiB-denominated value would never be this large); a small value
    is bytes when its counterpart stat is in bytes, otherwise it is treated
    as GiB.
    """
    try:
        if isinstance(value, (tuple, list)):
            value = value[0]
        import torch as _torch
        tensor_cls = getattr(_torch, "Tensor", None)
        if tensor_cls is not None and isinstance(value, tensor_cls):
            value = value.item()
        value = float(value)
    except (TypeError, ValueError, AttributeError, ImportError):
        return 0.0
    if value >= 1024:
        return value
    if counterpart is not None:
        try:
            c = counterpart[0] if isinstance(counterpart, (tuple, list)) else counterpart
            c = float(c)
        except (TypeError, ValueError):
            c = 0.0
        if c >= 1024:
            return value  # counterpart is in bytes, so this one is too
    return value * (1024 ** 3)  # small with no byte counterpart: assume GiB


def _to_gib(value) -> float:
    """Convert a standalone memory stat (bytes or GiB) to GiB."""
    return _stat_to_bytes(value, None) / (1024 ** 3)


def _mps_pool_gib() -> float:
    """Return the PyTorch MPS allocator's *pool* size in GiB.

    The pool is the memory the driver holds on our behalf beyond what the
    allocator currently has live tensors in:
        pool = driver_allocated_memory() - current_allocated_memory()
    This is the quantity that accumulates over documents and is never
    returned to the OS by any in-process call (pytorch/pytorch#145374).
    Returns 0.0 when stats are unavailable.
    """
    try:
        import torch
        if not torch.backends.mps.is_available():
            return 0.0
        driver = getattr(torch.mps, "driver_allocated_memory", None)
        current = getattr(torch.mps, "current_allocated_memory", None)
        if driver is None or current is None:
            return 0.0
        d, c = driver(), current()
        d_bytes = _stat_to_bytes(d, c)
        c_bytes = _stat_to_bytes(c, d)
        return max(0.0, (d_bytes - c_bytes) / (1024 ** 3))
    except Exception:
        return 0.0


def _mps_pool_limit_gib() -> float:
    """Effective pool-size trigger, in GiB.

    The smaller of the fixed POPO_MPS_POOL_LIMIT_GB and a fraction
    (POPO_MPS_POOL_LIMIT_RATIO) of torch.mps.recommended_max_memory(), so the
    limit adapts to the machine. A fixed limit of 0 disables the pool trigger
    (the document-count trigger still applies).
    """
    limit = MPS_POOL_LIMIT_GB
    if limit <= 0:
        return 0.0
    try:
        import torch
        rec = getattr(torch.mps, "recommended_max_memory", None)
        if rec is not None:
            rec_gib = _to_gib(rec())
            if rec_gib > 0:
                limit = min(limit, rec_gib * MPS_POOL_LIMIT_RATIO)
    except Exception:
        pass
    return limit


def _mps_high_watermark_ratio() -> float:
    """The PYTORCH_MPS_HIGH_WATERMARK_RATIO the MPS allocator enforces.

    The allocator's hard wall is recommended_max_memory() * this ratio
    (torch default 0.75; the desktop app pushes 0.9 for MPS), so this is
    the figure to use when comparing the pool against the machine's actual
    cap. The raw recommendation alone overstates the headroom: on a 96 GiB
    machine it read 77.8 GiB while the allocator refused at 69.98.
    """
    raw = os.environ.get("PYTORCH_MPS_HIGH_WATERMARK_RATIO", "").strip()
    if not raw:
        return 0.75
    try:
        ratio = float(raw)
    except ValueError:
        return 0.75
    if not (0.0 < ratio <= 1.0):
        return 0.75
    return ratio


def _mps_alloc_cap_gib() -> float:
    """The MPS allocator's actual hard cap, in GiB.

    recommended_max_memory() * PYTORCH_MPS_HIGH_WATERMARK_RATIO - the
    value torch's allocator compares allocations against ("max allowed"
    in its out-of-memory message). 0.0 when the stats are unavailable.
    """
    try:
        import torch
        rec = getattr(torch.mps, "recommended_max_memory", None)
        if rec is None:
            return 0.0
        rec_gib = _to_gib(rec())
        if rec_gib <= 0:
            return 0.0
        return rec_gib * _mps_high_watermark_ratio()
    except Exception:
        return 0.0


def _parse_max_allowed_gib(raw: str) -> float:
    """Parse 'max allowed: N GiB' out of a raw torch MPS OOM message.

    The allocator prints the wall it actually enforced, which is more
    honest than recomputing it (the recommendation fluctuates between
    checks). 0.0 when the message carries no such figure.
    """
    m = re.search(r"max allowed:\s*([\d.]+)\s*GiB", raw)
    return float(m.group(1)) if m else 0.0


def _recycle_reason() -> Optional[str]:
    """Decide whether the process should be recycled; return why (or None).

    Triggers (MPS backend only):
      * the document-count interval (POPO_WORKER_RESTART_INTERVAL) reached, or
      * the MPS pool grew past POPO_MPS_POOL_LIMIT_GB.
    """
    if not _is_mps():
        return None
    if WORKER_RESTART_INTERVAL > 0 and _processed_count >= WORKER_RESTART_INTERVAL:
        return (f"processed {_processed_count} documents "
                f"(interval: {WORKER_RESTART_INTERVAL})")
    limit = _mps_pool_limit_gib()
    if limit > 0:
        pool_gib = _mps_pool_gib()
        if pool_gib >= limit:
            return f"MPS pool at {pool_gib:.1f} GiB (limit: {limit:.0f} GiB)"
    return None


def _recycle_process(worker_id: str, reason: str) -> None:
    """Replace this process image via os.execv to release ALL MPS memory.

    The PyTorch MPS allocator pool grows monotonically and is never returned
    to the OS (pytorch/pytorch#145374: MPSStream::commit() reuses one
    command buffer and never releases it; synchronize()/empty_cache() cannot
    shrink the pool). Re-execing is the only way to hand the Metal
    command-buffer memory back to the system.

    Safety properties:
      * The PID is preserved, so the supervisor that spawned us (the Tauri
        desktop app or a shell script) keeps a valid handle; its process
        group, log pipes and PID file all stay valid.
      * The SQLite task queue lives on disk, so pending tasks survive and are
        re-popped by the fresh process.
      * Environment is inherited, so POPO_* and PYTORCH_MPS_* settings carry
        over unchanged.
    """
    print(f"[{worker_id}] Recycling process to release MPS memory: {reason}", flush=True)
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    # No manual fd cleanup is needed: CPython marks the fds it creates
    # (sockets, kqueue) CLOEXEC, so execv closes uvicorn's listening socket
    # and the port is free for the new process image to rebind. (Closing
    # them explicitly would instead yank the kqueue out from under the
    # running event loop and crash the process before execv runs.)
    # Re-exec with the same entry point we were started with.
    if sys.argv and sys.argv[0].endswith("api/services/worker.py"):
        # Started as `python -m api.services.worker` — the normal case: the
        # API process spawns the worker this way (worker_supervisor.py).
        argv = [sys.executable, "-m", "api.services.worker"]
    elif sys.argv and sys.argv[0].endswith("api/main.py"):
        # Started as `python -m api.main` (sys.argv[0] is main.py's path).
        argv = [sys.executable] + list(sys.argv)
    elif "uvicorn" in sys.modules:
        # Started as `uvicorn api.main:app ...` — replay the original
        # arguments (sys.argv[0] is the uvicorn program name).
        argv = [sys.executable, "-m", "uvicorn"] + list(sys.argv[1:])
    else:
        # Standalone worker (e.g. `python -c "from api.services.worker
        # import run_worker; run_worker()"`).
        argv = [sys.executable, "-c",
                "from api.services.worker import run_worker; run_worker()"]
    os.execv(sys.executable, argv)


def maybe_recycle_process(worker_id: str) -> None:
    """Recycle the process when the MPS memory pool has grown too large.

    Called from the worker loop between documents (and while idle). When a
    recycle is triggered this function replaces the process image via
    os.execv and never returns; otherwise it is a cheap no-op.

    The worker is a dedicated process (the API process never loads the
    model), and the recycle only ever runs at the top of the loop,
    so there is never in-flight work to defer for.
    """
    global _last_recycle_check
    if DISABLE_PROCESS_RECYCLE:
        return
    now = time.time()
    if now - _last_recycle_check < 5.0:
        return
    _last_recycle_check = now

    reason = _recycle_reason()
    if reason:
        _recycle_process(worker_id, reason)


# How close the MPS driver may get to the machine's cap before a
# mid-document recycle is triggered (GiB). When the driver is within this
# margin of the cap, the next chunk's transient allocation is likely to
# OOM (the allocator refuses new allocations once
# driver + requested > cap), so we recycle now — a clean re-queue — instead
# of dying mid-inference. 4 GiB covers typical per-chunk transient
# allocations while still leaving large documents a chance to finish.
#
# Read from POPO_MID_DOC_SAFETY_GIB so the margin can be made more
# conservative at runtime (e.g. 8 when other memory-hungry apps run
# alongside): the pool then tops out at cap - margin, leaving more headroom
# for the OS — at the cost of large documents hitting the "too big for this
# machine" failure path sooner.
def _mid_doc_safety_gib() -> float:
    try:
        v = float(os.environ.get("POPO_MID_DOC_SAFETY_GIB", "4.0"))
    except (TypeError, ValueError):
        return 4.0
    return v if v > 0 else 4.0


def _is_mps_oom(exc) -> bool:
    """True when an exception is the MPS backend running out of memory.

    The torch MPS allocator raises a RuntimeError whose message carries the
    pool accounting ("MPS backend out of memory (MPS allocated: ..., other
    allocations: ..., max allowed: ...)"). Note the 'other allocations'
    figure is this process's own driver-held MPS pool (freed-but-
    unreturned blocks and Metal command buffers, pytorch/pytorch#145374),
    not memory used by other programs.
    """
    if not _is_mps():
        return False
    if isinstance(exc, MemoryError):
        return True
    return "out of memory" in str(exc).lower()


def _count_chunk_records(work_dir: str) -> int:
    """Number of per-chunk raw records persisted under ``work_dir``.

    The inference pipeline writes one ``contd_*`` / ``title_*`` / ``image_*``
    JSON record per completed chunk (see inference.write_raw_record). A fresh
    process that resumes a recycled document REPLAYS already-completed chunks
    from these records without rewriting them, so the count only grows when
    genuinely new chunks finish. That makes it a monotonic forward-progress
    signal across process recycles: if a recycle is followed by an OOM with
    the record count unchanged, the very chunk that OOMed is too big for this
    machine and no further recycling can help.
    """
    if not work_dir:
        return 0
    raw = Path(work_dir) / "extracted" / "inferred" / "raw"
    if not raw.is_dir():
        return 0
    n = 0
    for p in raw.rglob("*.json"):
        if p.name.startswith(("contd_", "title_", "image_")):
            n += 1
    return n


def _read_recycle_marker(work_dir: str):
    """Read the ``.popo_recycled`` marker as ``(count, records)``.

    ``count`` is how many fresh-process recycles this document has already
    spent; ``records`` is the chunk-record count snapshotted when the last
    recycle was taken (the forward-progress baseline). A marker that is not
    the JSON form (e.g. the legacy plain-timestamp content) is read as
    ``(1, None)``: one recycle was spent but no progress baseline exists, so
    the caller assumes forward progress and allows the next bounded recycle.
    Returns ``(0, None)`` when there is no marker at all.
    """
    marker = Path(work_dir) / ".popo_recycled" if work_dir else None
    if marker is None or not marker.exists():
        return 0, None
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return int(data.get("count", 1)), data.get("records")
    except Exception:
        pass
    return 1, None


def _write_recycle_marker(work_dir: str, count: int, records) -> None:
    """Persist the recycle marker as JSON ``{count, records, at}``."""
    marker = Path(work_dir) / ".popo_recycled"
    try:
        marker.write_text(
            json.dumps({
                "count": count,
                "records": records,
                "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }),
            encoding="utf-8",
        )
    except Exception:
        pass


def _fail_task(task_id: str, fail_msg: str, reason: str) -> None:
    """Record an actionable failure for ``task_id`` (shared by the memory-wall
    handlers). Never recycles on its own; the caller decides whether to also
    recycle the process so the next document starts from a clean pool."""
    try:
        task = get_task_status(task_id)
        save_task_result(task_id, {
            "doc_id": task.get("doc_id", "") if task else "",
            "status": "error",
            "message": fail_msg,
            "tree": "",
        })
        update_task_status(task_id, "failed",
                           f"Processing failed: {fail_msg}", error=fail_msg)
    except Exception as e:
        print(f"[{_worker_id}] Warning: could not mark task {task_id} failed: {e}")
    print(f"[{_worker_id}] Task {task_id} failed: {fail_msg}")


def _wall_tail(task_id, work_dir, fail_msg, requeue_msg, reason,
               noop_when_disabled):
    """The bounded multi-recycle retry shared by the memory-wall handlers.

    The unreclaimable MPS pool has grown past what this machine can give in
    this process image, so the in-flight document cannot finish here. The
    pool is a monotonically-ratcheting high-water mark that no in-process
    call releases, so a *large but fitting* document simply needs several
    fresh-process recycles to finish (each recycle hands the process a clean
    pool and it processes the next batch of chunks, replaying the ones
    already done from their cached records). The retry is therefore bounded
    by a *counter* (MAX_MID_DOC_RECYCLES), not a single first-chance marker:

      * recycle disabled and ``noop_when_disabled``: return without acting
        (the proactive pool check only warns; the document may still fit
        under the cap);
      * recycle disabled, or no work dir to persist a marker in (the retry
        count could not be bounded): fail the task with ``fail_msg``; with
        recycle enabled the process then recycles to release the pool for
        the next task;
      * a recycle was already spent and the document made NO forward
        progress since (its chunk-record count is unchanged): the very chunk
        that hit the wall is too big for this machine, so more recycling
        cannot help - fail the task with ``fail_msg`` and recycle;
      * the retry budget (MAX_MID_DOC_RECYCLES) is exhausted: fail the task
        with ``fail_msg`` and recycle;
      * otherwise: snapshot the current chunk-record count in the marker,
        bump the counter, re-queue the task with ``requeue_msg`` (the fresh
        process restarts the document from a clean pool and replays its
        completed chunks from the cached records), then recycle.

    Never returns when process recycle is enabled and the wall is hit
    (os.execv replaces the process image).
    """
    marker = Path(work_dir) / ".popo_recycled" if work_dir else None
    if noop_when_disabled and DISABLE_PROCESS_RECYCLE:
        return
    if DISABLE_PROCESS_RECYCLE or marker is None:
        _fail_task(task_id, fail_msg, reason)
        if not DISABLE_PROCESS_RECYCLE:
            print(f"[{_worker_id}] Recycling process to release MPS memory: {reason}")
            _recycle_process(_worker_id, reason)
        return

    count, prev_records = _read_recycle_marker(work_dir)
    cur_records = _count_chunk_records(work_dir)
    made_progress = prev_records is None or cur_records > prev_records

    if (count > 0 and not made_progress) or count >= MAX_MID_DOC_RECYCLES:
        # Either a recycle was already spent and the document made no
        # forward progress since (the chunk that hit the wall is too big
        # for this machine - more recycling cannot help), or the bounded
        # retry budget is exhausted. Fail with the actionable message and
        # recycle so the next document starts from a clean pool.
        _fail_task(task_id, fail_msg, reason)
        print(f"[{_worker_id}] Recycling process to release MPS memory: {reason}")
        _recycle_process(_worker_id, reason)
        return

    # Spend one more bounded recycle: snapshot the current progress in the
    # marker, re-queue the task, and replace the process image.
    _write_recycle_marker(work_dir, count + 1, cur_records)
    try:
        update_task_status(task_id, "pending", requeue_msg)
    except Exception as e:
        print(f"[{_worker_id}] Warning: could not re-queue task {task_id}: {e}")
    print(f"[{_worker_id}] {reason}; re-queued task {task_id} "
          f"(recycle {count + 1}/{MAX_MID_DOC_RECYCLES}) and recycling process")
    _recycle_process(_worker_id, reason)


def _handle_oom(task_id, work_dir, exc) -> bool:
    """Reactive twin of maybe_recycle_mid_document for an OOM that beat the
    chunk-boundary check.

    maybe_recycle_mid_document only runs at chunk boundaries; when the
    unreclaimable pool crosses the machine's cap *inside* a chunk, torch
    raises an out-of-memory error mid-generation and the exception
    propagates to process_task. Without this handler the task fails with
    the raw allocator message and the pool stays at its peak in this
    process, so the next document - or the user's retry of this one -
    OOMs the same way: a loop of raw failures with no diagnosis.

    The response mirrors the proactive path and is bounded by
    MAX_MID_DOC_RECYCLES: a fresh-process recycle re-queues the document
    (the fresh process restarts it from a clean pool and replays its
    completed chunks from the cached records). The task is failed with an
    actionable message - and the process recycled either way, so the next
    document starts from a clean pool - when the document made no forward
    progress after a recycle (its single largest chunk is too big for this
    machine) or the bounded retry budget is exhausted.

    Returns True when the failure was handled here (the process recycled
    and this call never returns, or recycling is disabled and the task was
    failed in place); False when this is not an MPS out-of-memory error
    and the caller should record its own failure.
    """
    if not _is_mps_oom(exc):
        return False
    try:
        import torch
        driver = _to_gib(torch.mps.driver_allocated_memory())
    except Exception:
        driver = 0.0
    raw = " ".join(str(exc).split())
    # Prefer the wall the allocator actually enforced, as printed in
    # torch's own message ("max allowed: N GiB"); fall back to the
    # ratio-scaled recommendation, then to the driver figure (the OOM
    # itself proves the cap was hit).
    max_allowed = _parse_max_allowed_gib(raw)
    if max_allowed <= 0:
        max_allowed = _mps_alloc_cap_gib()
    if max_allowed <= 0:
        max_allowed = driver
    if driver <= 0:
        driver = max_allowed
    if len(raw) > 160:
        raw = raw[:160] + "..."
    fix = ("To process this document, raise PYTORCH_MPS_HIGH_WATERMARK_RATIO "
           "(e.g. 1.0) for more headroom, lower POPO_CHUNK_SIZE for smaller "
           "per-chunk peaks, or use a machine with more memory.")
    marker = Path(work_dir) / ".popo_recycled" if work_dir else None
    if DISABLE_PROCESS_RECYCLE:
        fail_msg = (
            f"Document out of memory on the MPS backend (driver {driver:.1f} "
            f"GiB vs cap {max_allowed:.1f} GiB): {raw} Process recycle is "
            f"disabled, so no fresh-process retry is possible. {fix}"
        )
    elif marker is not None and marker.exists():
        fail_msg = (
            f"Document out of memory on the MPS backend (driver {driver:.1f} "
            f"GiB vs cap {max_allowed:.1f} GiB): it ran out of memory again "
            f"after a process recycle restarted it without completing any new "
            f"chunk, so its single largest chunk exceeds what this machine can "
            f"provide (its bounded retry budget is also exhausted). {raw} {fix}"
        )
    elif marker is None:
        fail_msg = (
            f"Document out of memory on the MPS backend (driver {driver:.1f} "
            f"GiB vs cap {max_allowed:.1f} GiB): {raw} This task has no work "
            f"dir to track a bounded retry in, so it is failed instead of "
            f"being re-queued in a loop. {fix}"
        )
    else:
        fail_msg = (
            f"Document out of memory on the MPS backend (driver {driver:.1f} "
            f"GiB vs cap {max_allowed:.1f} GiB): {raw} {fix}"
        )
    reason = (f"MPS out of memory mid-document (driver {driver:.1f} GiB vs "
              f"cap {max_allowed:.1f} GiB)")
    requeue_msg = ("Re-queued: out of memory mid-document, resuming document "
                   "in a fresh process (completed chunks replayed from "
                   "cached records)")
    _wall_tail(task_id, work_dir, fail_msg, requeue_msg, reason,
               noop_when_disabled=False)
    return True


def maybe_recycle_mid_document() -> None:
    """Recycle the process when the MPS pool grows too large *inside* a document.

    The between-document check (maybe_recycle_process) only runs between
    documents, but a single large document can grow the unreclaimable MPS
    pool from under the limit all the way past the machine's cap
    (pytorch/pytorch#145374) — the observed failure mode was a 329-page
    document whose pool reached ~64 GiB mid-flight and then OOMed on a tiny
    allocation. This function is called from the inference chunk loop after
    every chunk.

    When the driver is within the safety margin (POPO_MID_DOC_SAFETY_GIB,
    default 4 GiB) of the cap - the allocator's *actual* wall, i.e.
    recommended_max_memory() scaled by PYTORCH_MPS_HIGH_WATERMARK_RATIO,
    not the raw recommendation, which overstates the headroom the
    allocator will grant - the task is re-queued and the process recycles
    (bounded by MAX_MID_DOC_RECYCLES; the fresh process restarts the
    document from a clean pool and replays its completed chunks from the
    cached records). The task is failed with an actionable error - and the
    process recycled to release the pool for the next task - when the
    document made no forward progress after a recycle, or its bounded retry
    budget is exhausted. With no work dir to persist a retry marker in, the
    task is failed immediately (re-queueing could not bound the retry count
    and would loop forever on a too-big document).

    No-op when not on MPS, when recycling is disabled, or when no task is
    in flight. When it triggers, this function never returns (os.execv).

    The marker/re-queue/fail decision is shared with the reactive
    out-of-memory handler (_handle_oom) in _wall_tail.
    """
    global _last_recycle_check
    if DISABLE_PROCESS_RECYCLE or not _is_mps():
        return
    if _current_task_id is None:
        return
    now = time.time()
    if now - _last_recycle_check < 5.0:
        return
    _last_recycle_check = now

    max_allowed = _mps_alloc_cap_gib()
    # Layer 5: scale to the efficient-zone ceiling so the mid-document
    # recycle triggers before the system enters swap + thermal territory.
    from api.config import mps_efficient_ratio
    max_allowed *= mps_efficient_ratio()
    try:
        import torch
        driver = _to_gib(torch.mps.driver_allocated_memory())
    except Exception:
        return
    if max_allowed <= 0:
        return
    safety = _mid_doc_safety_gib()
    if driver < max_allowed - safety:
        return

    reason = (f"MPS driver at {driver:.1f} GiB is within "
              f"{safety:.0f} GiB of the {max_allowed:.1f} GiB cap "
              f"mid-document")
    task_id = _current_task_id
    work_dir = _current_work_dir
    marker = Path(work_dir) / ".popo_recycled" if work_dir else None
    if marker is not None and marker.exists():
        error_msg = (
            f"Document memory peak exceeds this machine's MPS capacity "
            f"(driver {driver:.1f} GiB vs cap {max_allowed:.1f} GiB): it "
            f"reached the mid-document memory wall again after a process "
            f"recycle restarted it without completing any new chunk, so its "
            f"single largest chunk exceeds what this machine can provide. To "
            f"process this document, raise PYTORCH_MPS_HIGH_WATERMARK_RATIO "
            f"(e.g. 1.0) for more headroom, lower POPO_CHUNK_SIZE for smaller "
            f"per-chunk peaks, or use a machine with more memory."
        )
    else:
        error_msg = (
            f"Document memory peak exceeds this machine's MPS capacity "
            f"(driver {driver:.1f} GiB vs cap {max_allowed:.1f} GiB): it "
            f"reached the mid-document memory wall and this task has no "
            f"work dir to track a bounded retry in, so it is failed "
            f"instead of being re-queued in a loop. To process this "
            f"document, raise PYTORCH_MPS_HIGH_WATERMARK_RATIO (e.g. "
            f"1.0) for more headroom, lower POPO_CHUNK_SIZE for smaller "
            f"per-chunk peaks, or use a machine with more memory."
        )
    _wall_tail(task_id, work_dir, error_msg,
                "Re-queued: MPS pool too large mid-document, resuming "
                "document (completed chunks replayed from cached records)",
                reason, noop_when_disabled=True)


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

    On the MPS backend the process recycles itself (os.execv, same PID) once
    the PyTorch MPS memory pool grows past POPO_MPS_POOL_LIMIT_GB or after
    POPO_WORKER_RESTART_INTERVAL documents. The recycle is the only reliable
    way to return Metal command-buffer memory to the OS (the MPS allocator
    pool never shrinks in-process, see pytorch/pytorch#145374); the SQLite
    queue is on disk, so pending tasks survive the recycle.

    Args:
        worker_id: Optional worker identifier, generated if not provided
    """
    global _processed_count, _worker_id
    if not worker_id:
        worker_id = f"worker-{uuid.uuid4().hex[:8]}"
    _worker_id = worker_id

    # Ensure database is initialized (important when running standalone)
    init_db()

    # Pick up any document a previous worker process died mid-flight
    # (crash, or the process being replaced). After a normal execv recycle
    # no task is in 'processing', so this is a no-op in the common case.
    try:
        reset = reset_stale_processing_tasks()
        if reset:
            print(f"[{worker_id}] Re-queued {reset} orphaned task(s)")
    except Exception as e:
        print(f"[{worker_id}] Warning: could not reset stale tasks: {e}")

    # Reclaim temp space left by old finished/failed tasks on startup.
    try:
        _removed = cleanup_old_work_dirs()
        if _removed:
            print(f"[{worker_id}] Startup cleanup removed {_removed} old work dir(s)")
    except Exception as e:
        print(f"[{worker_id}] Startup work-dir cleanup failed: {e}")

    print(f"[{worker_id}] Starting worker...")
    if not DISABLE_PROCESS_RECYCLE:
        _limit = _mps_pool_limit_gib()
        _pool_msg = f" or MPS pool > {_limit:.0f} GiB" if _limit > 0 else ""
        print(f"[{worker_id}] Process recycle: after {WORKER_RESTART_INTERVAL} documents"
              f"{_pool_msg}")
    if MODEL_IDLE_RELEASE_SECONDS > 0:
        print(f"[{worker_id}] On-demand model mode: model loads lazily per task "
              f"and the GPU is released after {MODEL_IDLE_RELEASE_SECONDS}s idle")
        if DISABLE_PROCESS_RECYCLE:
            # The release IS a process re-exec (no in-process call shrinks the allocator pool), so the switch that
            # forbids recycling forbids this too. Saying it beats a service that quietly keeps the weights
            # resident.
            print(f"[{worker_id}] NOTE: POPO_DISABLE_RECYCLE=1 also switches the idle release off - the model stays "
                  f"loaded; unset one of the two")

    try:
        while True:
            # Recycle the process (os.execv) when the MPS pool has grown too
            # large or the document-count interval was reached. When a recycle
            # happens this call never returns (the process image is replaced);
            # otherwise it is a cheap no-op. It runs BEFORE pop_task() so
            # queued-but-unstarted tasks are never lost: they live in SQLite
            # and the fresh process re-pops them.
            maybe_recycle_process(worker_id)

            # Publish live state for GET /api/monitor (the API process
            # cannot see this process's model/memory any other way).
            _write_heartbeat(worker_id)

            task_id = pop_task()
            if task_id:
                print(f"[{worker_id}] Processing task: {task_id}")
                process_task(task_id, worker_id)
                # process_task catches its own exceptions and records the
                # final status in the queue; report it honestly (a document
                # that OOMed is "failed", not "completed").
                _final = get_task_status(task_id)
                _status = _final.get("status", "unknown") if _final else "unknown"
                print(f"[{worker_id}] Task {task_id} finished (status: {_status})")
                _processed_count += 1
                # Restart the warm window for the idle model release.
                global _last_task_done
                _last_task_done = time.time()

                # Periodically reclaim temp space from finished/failed tasks.
                try:
                    cleanup_old_work_dirs()
                except Exception as e:
                    print(f"[{worker_id}] work-dir cleanup failed: {e}")

                # Light between-document cleanup: synchronize() releases
                # in-flight Metal command-buffer scratch and gc.collect()
                # frees Python-side objects (PIL images, base64 strings,
                # intermediate dicts). The allocator pool itself is never
                # shrunk by any in-process call; that is what the process
                # recycle at the top of the loop is for.
                try:
                    from model_utils import clean_memory
                    clean_memory()
                except Exception:
                    pass
                import gc
                gc.collect()
            else:
                # Idle. In the on-demand mode, release the GPU once the
                # warm window after the last document has expired: the
                # process recycles itself (os.execv) and the next task
                # triggers a fresh lazy load. Runs after pop_task() returned
                # nothing, so queued work is never interrupted.
                if not DISABLE_PROCESS_RECYCLE:
                    _idle_reason = _idle_release_reason()
                    if _idle_reason:
                        _recycle_process(worker_id, _idle_reason)
                # No task available, sleep briefly before polling again
                time.sleep(1)
    except KeyboardInterrupt:
        print(f"[{worker_id}] Shutting down...")
    finally:
        print(f"[{worker_id}] Worker stopped.")


if __name__ == "__main__":
    # `python -m api.services.worker` — the standalone worker process.
    #
    # The API process spawns it (api/services/worker_supervisor.py) and
    # monitors it; this process may replace its own image via os.execv
    # (same PID) to release the unreclaimable MPS allocator pool, which
    # the supervisor does not even notice.
    #
    # `python -m api.services.worker` executes this module as `__main__`, a
    # SEPARATE module object from `api.services.worker`. The inference chunk
    # loop (post_processing/inference.py::_maybe_recycle_worker_process) calls
    # `from api.services.worker import maybe_recycle_mid_document`; without the
    # alias below that import creates a second module instance whose globals
    # (_current_task_id / _current_work_dir, set by process_task) are never
    # populated, so the mid-document recycle check would always see
    # _current_task_id is None and silently no-op. Registering the canonical
    # name to point at __main__ makes that import resolve to THIS module, so
    # the globals are shared. os.execv re-runs this block, re-establishing the
    # alias after every process recycle.
    import sys as _sys
    _sys.modules.setdefault("api.services.worker", _sys.modules["__main__"])
    run_worker()
