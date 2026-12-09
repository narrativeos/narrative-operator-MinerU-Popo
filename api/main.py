"""FastAPI application for MinerU-Popo post-processing service with SQLite queue."""

import asyncio
import io
import json
import os
import re
import shutil
import sys
import time
import uuid
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from contextlib import asynccontextmanager

# Add project root to path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from api.config import (
    API_SPAWN_WORKER,
    API_VERSION,
    CORS_ORIGINS,
    CORS_ORIGIN_REGEX,
    DISABLE_PROCESS_RECYCLE,
    MAX_EXTRACTED_SIZE,
    MAX_FILE_SIZE,
    MODEL_IDLE_RELEASE_SECONDS,
    MPS_POOL_LIMIT_GB,
    OUTPUT_FORMATS,
    SUPPORTED_MODELS,
    WORKER_RESTART_INTERVAL,
    get_model_path,
    get_temp_dir,
    HOST,
    PORT,
    SYNC_WAIT_TIMEOUT,
)
from api.models import (
    FolderTaskRequest,
    HealthResponse,
    ProcessRequest,
    ProcessResponse,
    RetocRequest,
    TaskCreateResponse,
    TaskResultResponse,
    TaskStatusResponse,
    TocDistillRequest,
    TocEvaluateRequest,
    TreeNode,
)
from api.services import monitor
from api.services.retoc import RetocError, read_lineage, retoc_task
from api.services.queue import (
    create_task,
    get_active_workers,
    get_queue_length,
    get_task_result,
    get_task_status,
    init_db,
    is_db_available,
    list_recent_tasks,
    list_retoc_history,
    pop_task,
    save_task_result,
    update_task_status,
)


# SYNC_WAIT_TIMEOUT (how long a synchronous request waits for its task) lives
# in api/config.py, next to the other POPO_* knobs.


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize the database and start the inference worker child process.

    The worker runs in its own process (api/services/worker_supervisor.py)
    so it can recycle itself via os.execv to release the unreclaimable
    PyTorch MPS allocator pool. The API process never loads the model and
    is never recycled, so clients polling it (progress checks, result
    downloads) keep working across every worker recycle.
    """
    init_db()
    if monitor.enabled():
        host, port = monitor.server_address()
        print(f"[api] request monitor on (/api-monitor): the last {monitor.retention()} calls, with their input and "
              f"output, are kept in this process's memory (nothing on disk; POPO_API_MONITOR=0 turns that off)")
        if host not in ("127.0.0.1", "localhost"):
            print(f"[api] listening on {host}: the monitor page shows document content and this service has no "
                  f"auth, so anyone who can reach port {port} can read it")
    supervisor = None
    if API_SPAWN_WORKER:
        from api.services.worker_supervisor import WorkerSupervisor
        supervisor = WorkerSupervisor()
        supervisor.start()
    else:
        print("[api] POPO_API_SPAWN_WORKER=0 — expecting an external worker process")
    yield
    if supervisor is not None:
        supervisor.stop()

app = FastAPI(
    title="MinerU-Popo API",
    description="Universal Post-Processing Model for Structured Document Parsing",
    version=API_VERSION,
    lifespan=lifespan,
)

# CORS for web/desktop clients (localhost origins + Tauri webview by default).
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_origin_regex=CORS_ORIGIN_REGEX or None,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ========================
# API request monitor (GET /api-monitor)
# ========================

# The paths no record is opened for: the monitor's own page and data (the page
# polls /api/requests every couple of seconds, and recording that would fill the
# buffer with the monitor watching itself), the health endpoint the desktop app
# polls every second, and the built front end's files and docs.
_MONITOR_SKIP = (
    "/monitor", "/api-monitor", "/api/monitor", "/api/requests",
    "/health", "/docs", "/openapi.json", "/redoc", "/assets/", "/favicon",
)


@app.middleware("http")
async def api_monitor_middleware(request: Request, call_next):
    """One record per call of what a middleware can see without touching the body
    (the endpoints add what only they know with ``monitor.annotate()``).

    Nothing is read here, so a 100 MB upload costs what it costs anyway: the
    monitor notes its size from the header, not its content.
    """
    if not monitor.enabled() or request.url.path.startswith(_MONITOR_SKIP):
        return await call_next(request)

    def _size(header):
        return int(header) if header and header.isdigit() else None

    record = monitor.begin(
        request.method,
        request.url.path,
        request.url.query,
        request.client.host if request.client else "",
        _size(request.headers.get("content-length")),
    )
    try:
        response = await call_next(request)
        monitor.finish(record, response.status_code, _size(response.headers.get("content-length")))
        if response.status_code >= 400:
            response = await _watch_error(record, response)
        return response
    except Exception as e:
        # The client is about to get a 500 from the error middleware above this
        # one; the line the log carries goes in the record with it.
        monitor.finish(record, 500, error=f"{type(e).__name__}: {e}")
        raise
    finally:
        monitor.reset()            # so a task handling the next call cannot reach this record


@app.get("/api/requests", tags=["monitor"], summary="Request Monitor Records",
         description="The request monitor's in-memory buffer: the list newest first, or one record with its "
                     "request and response panes via ?id=. The page at /api-monitor reads this; the monitor is "
                     "configured with POPO_API_MONITOR / POPO_API_MONITOR_RETENTION / POPO_API_MONITOR_CAPTURE.")
async def api_request_records(
    request_id: Optional[str] = Query(None, alias="id", description="The id of one record, with its captured panes"),
):
    """The request monitor's buffer: the list newest first, or one record (?id=).

    With the monitor off this answers an empty list plus ``enabled: false``: the
    page then says the monitor is off instead of showing an empty list a reader
    would read as "no traffic".
    """
    if not monitor.enabled():
        return {"requests": [], **monitor.stats()}
    rows = monitor.records(request_id, panes=request_id is not None)
    if rows is None:
        raise HTTPException(status_code=404, detail="Request no longer retained")
    if request_id is not None:
        return rows[0]
    return {"requests": rows, **monitor.stats()}


_API_MONITOR_HTML = Path(__file__).resolve().parent / "web" / "api_monitor.html"


@app.get("/api-monitor", include_in_schema=False)
async def api_monitor_page():
    """The API request monitor page (self-contained HTML, like Strata's /api-monitor)."""
    if not _API_MONITOR_HTML.is_file():
        raise HTTPException(status_code=404, detail="Monitor page not installed")
    return FileResponse(str(_API_MONITOR_HTML), media_type="text/html")


def _monitor_shape(body: Any) -> Any:
    """What a response body looks like to the monitor: the JSON of a model, the
    text of a Markdown document, and a size note for a ZIP (never a copy of it).
    """
    if isinstance(body, JSONResponse):
        return body
    if isinstance(body, Response):
        media = body.media_type or ""
        payload = getattr(body, "body", b"") or b""
        if media.startswith("text/"):
            return payload.decode("utf-8", "replace")
        return {"media_type": media, "bytes": len(payload)}
    if hasattr(body, "model_dump"):
        return body.model_dump(mode="json")
    return body


async def _watch_error(record, response):
    """Show a failed call the answer the client got, and hand that answer on.

    An endpoint that refuses a call does it with ``raise HTTPException``, so it
    never reaches its own ``monitor.capture`` - and the one line the reader of
    the page needs most is the ``detail`` of that refusal. Error bodies are
    bytes, not documents, so reading them here costs nothing; the response is
    rebuilt from what was read, byte for byte.
    """
    body = b"".join([chunk async for chunk in response.body_iterator])
    monitor.capture_record(record, "response", body.decode("utf-8", "replace"))
    try:
        detail = json.loads(body).get("detail")
    except (ValueError, AttributeError):
        detail = None
    if detail:
        monitor.note(record, error=str(detail)[:2000])
    return Response(content=body, status_code=response.status_code,
                    headers=dict(response.headers), media_type=response.media_type)


async def _wait_task_completion(task_id: str) -> Optional[Dict[str, Any]]:
    """
    Wait until a queued task reaches a terminal state in the worker process.

    All inference runs in the worker process; this only polls the SQLite
    queue, so the API process never loads the model and never needs to be
    recycled. Returns the final task row, or None on timeout.
    """
    deadline = time.monotonic() + SYNC_WAIT_TIMEOUT
    while time.monotonic() < deadline:
        task = get_task_status(task_id)
        if task is not None and task.get("status") in ("completed", "failed"):
            return task
        await asyncio.sleep(0.5)
    return None


def _validate_output_format(output_format: Optional[str]) -> str:
    """Validate an output_format value, defaulting to 'json'."""
    fmt = (output_format or "json").strip().lower()
    if fmt not in OUTPUT_FORMATS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported output_format: {output_format!r}. Supported: {OUTPUT_FORMATS}",
        )
    return fmt


def _build_result_zip(
    doc_id: str,
    json_payload: Dict[str, Any],
    markdown: str,
    image_dir: Optional[str] = None,
    epub_path: Optional[str] = None,
) -> bytes:
    """Build an in-memory ZIP containing {doc_id}.json, {doc_id}.md and images.

    When ``image_dir`` is given (embed_images archiving produced copies
    under the artifact directory), its files are included under ``images/``
    so the tree's and Markdown's ``images/...`` references resolve inside
    the archive — the result ZIP is self-contained.  When ``epub_path`` is
    given (output_epub rendering), the EPUB is included as ``{doc_id}.epub``.
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{doc_id}.json", json.dumps(json_payload, ensure_ascii=False, indent=4))
        zf.writestr(f"{doc_id}.md", markdown)
        if epub_path:
            epub_file = Path(epub_path)
            if epub_file.is_file():
                zf.write(epub_file, f"{doc_id}.epub")
        if image_dir:
            images_root = Path(image_dir)
            if images_root.is_dir():
                for img in sorted(images_root.rglob("*")):
                    if img.is_file():
                        rel = img.relative_to(images_root).as_posix()
                        zf.write(img, f"images/{rel}")
    return buf.getvalue()


def _render_process_response(
    result: Dict[str, Any], doc_id: str, output_format: str
) -> Union[ProcessResponse, Response]:
    """
    Render a pipeline result dict according to the requested output format.

    - ``json``:     the usual ProcessResponse (JSON document tree + TOC)
    - ``markdown``: plain Markdown document (text/markdown)
    - ``both``:     ZIP archive with {doc_id}.json + {doc_id}.md (plus
                    images/ and {doc_id}.epub when those options were on)
    - ``epub``:     the rendered EPUB archive (application/epub+zip)
    """
    from api.services.markdown_builder import tree_to_markdown

    tree = result.get("tree")
    if output_format == "json":
        return ProcessResponse(
            doc_id=doc_id,
            status=result.get("status", "success"),
            message=result.get("message", "Document processed successfully"),
            tree=TreeNode.model_validate(tree) if tree else None,
            toc=result.get("toc"),
            supplements=result.get("supplements"),
        )

    markdown = tree_to_markdown(tree or {})
    if output_format == "markdown":
        return Response(content=markdown, media_type="text/markdown; charset=utf-8")

    if output_format == "epub":
        epub_file = Path(result.get("epub_path") or "")
        if not epub_file.is_file():
            raise HTTPException(
                status_code=409,
                detail="EPUB was not generated for this task; submit it with "
                "output_epub=true (or output_format=epub)",
            )
        return Response(
            content=epub_file.read_bytes(),
            media_type="application/epub+zip",
            headers={"Content-Disposition": _epub_content_disposition(doc_id)},
        )

    json_payload = {
        "doc_id": doc_id,
        "status": result.get("status", "success"),
        "message": result.get("message", "Document processed successfully"),
        "tree": tree,
        "toc": result.get("toc") or {},
        "supplements": result.get("supplements") or [],
    }
    zip_bytes = _build_result_zip(
        doc_id,
        json_payload,
        markdown,
        image_dir=result.get("image_dir") or None,
        epub_path=result.get("epub_path") or None,
    )
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": _zip_content_disposition(doc_id)},
    )


def _zip_content_disposition(doc_id: str) -> str:
    """Content-Disposition header for the result ZIP.

    doc_id may contain non-ASCII characters (e.g. Chinese document names),
    which cannot be encoded in HTTP header latin-1. Use an ASCII fallback
    filename plus the RFC 5987 ``filename*`` extension for full fidelity.
    """
    return _attachment_content_disposition(doc_id, "zip")


def _epub_content_disposition(doc_id: str) -> str:
    """Content-Disposition header for the result EPUB."""
    return _attachment_content_disposition(doc_id, "epub")


def _attachment_content_disposition(doc_id: str, ext: str) -> str:
    from urllib.parse import quote

    name = f"{doc_id}_result.{ext}" if ext == "zip" else f"{doc_id}.{ext}"
    ascii_name = re.sub(r"[^A-Za-z0-9._-]", "_", name).strip("_") or f"result.{ext}"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"


def _extract_and_prepare(file: UploadFile, doc_id: Optional[str] = None) -> tuple:
    """
    Upload file, extract zip, return (task_id, work_dir, extract_dir, final_doc_id).
    """
    task_id = uuid.uuid4().hex[:16]

    # Normalize the uploaded filename (may be None); .name guards against path traversal
    filename = Path(file.filename or "upload.zip").name

    work_dir = get_temp_dir() / task_id
    work_dir.mkdir(parents=True, exist_ok=True)

    # Stream the upload to disk under the configured size cap: reading the
    # whole body into memory would let an oversized upload exhaust the API
    # process before it ever reaches the queue.
    zip_path = work_dir / filename
    total = 0
    with zip_path.open("wb") as out:
        while chunk := file.file.read(1024 * 1024):
            total += len(chunk)
            if total > MAX_FILE_SIZE:
                out.close()
                shutil.rmtree(work_dir, ignore_errors=True)
                raise HTTPException(
                    status_code=413,
                    detail=f"Upload exceeds the {MAX_FILE_SIZE // (1024 * 1024)} MB limit",
                )
            out.write(chunk)

    extract_dir = work_dir / "extracted"
    extract_dir.mkdir(parents=True, exist_ok=True)

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            # ZIP-bomb guard: the member headers declare their uncompressed
            # size; refuse before extracting anything when the declared total
            # is beyond what this service unpacks. (extractall itself already
            # sanitizes traversal, e.g. "../" member names.)
            declared = sum(info.file_size for info in zf.infolist())
            if declared > MAX_EXTRACTED_SIZE:
                raise HTTPException(
                    status_code=413,
                    detail=f"Archive declares {declared} uncompressed bytes "
                    f"(limit {MAX_EXTRACTED_SIZE})",
                )
            zf.extractall(extract_dir)
    except zipfile.BadZipFile:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise HTTPException(status_code=400, detail="Uploaded file is not a valid ZIP archive")
    except HTTPException:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise

    # Auto-detect doc_id from top-level directory inside the extracted ZIP
    # (prefer actual directory name over ZIP filename when they differ)
    if not doc_id:
        if (extract_dir / "middle_json.json").exists():
            # MinerU 4.0 self-contained ZIP: flat layout with middle_json.json,
            # markdown.md and images/ at the top level. The doc root is
            # extract_dir itself, so the doc id comes from the ZIP filename.
            doc_id = Path(filename).stem
        else:
            # Legacy 3.x ZIP: a single top-level <doc_id>/ directory.
            # Ignore asset-only directories that are not document roots.
            top_dirs = [
                entry.name.rstrip("/")
                for entry in extract_dir.iterdir()
                if entry.is_dir() and entry.name not in {"images", "uploads"}
            ]
            if len(top_dirs) == 1:
                doc_id = top_dirs[0]
            else:
                doc_id = Path(filename).stem

    return task_id, work_dir, extract_dir, doc_id


def _prepare_folder_source(folder: str, doc_id: Optional[str] = None) -> tuple:
    """
    Validate a MinerU output folder and resolve the document root inside it.

    Returns ``(extract_dir, final_doc_id)`` where ``extract_dir`` is the
    directory the pipeline reads directly (no ZIP extraction involved).

    Supported layouts:
      * MinerU 4.0 self-contained folder: ``middle_json.json`` at the top
        level (doc id defaults to the folder name).
      * Legacy 3.x folder: a single ``<doc_id>/`` subdirectory containing
        ``middle_json.json`` (doc id defaults to that subdirectory name).
      * Explicit ``doc_id``: matched against a ``<doc_id>/`` subdirectory
        first, then accepted as-is for the flat layout.
    """
    folder_path = Path(folder).expanduser()
    if not folder_path.is_dir():
        raise HTTPException(
            status_code=400,
            detail=f"Folder not found or not a directory: {folder}",
        )

    # Explicit doc_id: try a matching subdirectory first (legacy 3.x layout).
    if doc_id:
        candidate = folder_path / doc_id
        if (candidate / "middle_json.json").is_file():
            return candidate, doc_id
        if (folder_path / "middle_json.json").is_file():
            return folder_path, doc_id
        raise HTTPException(
            status_code=400,
            detail=f"No MinerU output found for doc_id '{doc_id}' in {folder} "
            "(expected <folder>/<doc_id>/middle_json.json or <folder>/middle_json.json)",
        )

    # MinerU 4.0 self-contained folder: flat layout at the top level.
    if (folder_path / "middle_json.json").is_file():
        return folder_path, folder_path.name

    # Legacy 3.x layout: exactly one subdirectory holding middle_json.json.
    sub_dirs = [
        d for d in folder_path.iterdir()
        if d.is_dir() and (d / "middle_json.json").is_file()
    ]
    if len(sub_dirs) == 1:
        return sub_dirs[0], sub_dirs[0].name
    if len(sub_dirs) > 1:
        names = ", ".join(sorted(d.name for d in sub_dirs))
        raise HTTPException(
            status_code=400,
            detail=f"Folder {folder} contains multiple MinerU output subdirectories "
            f"({names}); pass doc_id to select one",
        )
    raise HTTPException(
        status_code=400,
        detail=f"No MinerU output found in folder {folder} "
        "(expected middle_json.json at the top level or in a subdirectory)",
    )


# ========================
# Health Check
# ========================

@app.get("/health")
async def health_check():
    """Health check endpoint."""
    db_ok = is_db_available()
    queue_len = get_queue_length() if db_ok else 0
    workers = get_active_workers() if db_ok else 0

    return HealthResponse(
        status="ok" if db_ok else "degraded",
        version=API_VERSION,
        db_connected=db_ok,
        queue_length=queue_len,
        workers_active=workers,
    )


# ========================
# Built-in Monitor (page + data)
# ========================

# A worker heartbeat older than this is treated as a dead worker (the loop
# writes it every ~1 s; see api/services/worker.py::_write_heartbeat).
WORKER_STATE_TTL = 10.0

_MONITOR_HTML = Path(__file__).resolve().parent / "web" / "monitor.html"


def _read_worker_state() -> Optional[Dict[str, Any]]:
    """The worker's heartbeat file, with an ``alive`` verdict; None if absent."""
    try:
        state = json.loads((get_temp_dir() / "worker_state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict):
        return None
    state["alive"] = (time.time() - float(state.get("updated_at") or 0)) <= WORKER_STATE_TTL
    return state


def _count_tree_nodes(nodes: Any) -> int:
    """Total node count of a document tree (for the monitor's summary)."""
    if not isinstance(nodes, list):
        return 0
    total = 0
    for node in nodes:
        total += 1
        if isinstance(node, dict):
            total += _count_tree_nodes(node.get("children"))
    return total


def _result_summary(result: Dict[str, Any]) -> Dict[str, Any]:
    """A compact, page-friendly digest of a task's stored result."""
    tree = result.get("tree")
    toc = result.get("toc") or {}
    entries = toc.get("entries") if isinstance(toc, dict) else None
    return {
        "status": result.get("status", ""),
        "message": result.get("message", ""),
        "tree_nodes": _count_tree_nodes(tree),
        "toc_entries": len(entries) if isinstance(entries, list) else 0,
        "metadata_keys": len(result.get("metadata") or {}),
    }


@app.get("/api/monitor")
async def monitor_data(limit: int = Query(100, ge=1, le=500)):
    """Aggregated state for the built-in monitor page (poll ~2 s)."""
    db_ok = is_db_available()
    return {
        "version": API_VERSION,
        "status": "ok" if db_ok else "degraded",
        "db_connected": db_ok,
        "queue_length": get_queue_length() if db_ok else 0,
        "workers_active": get_active_workers() if db_ok else 0,
        "worker": _read_worker_state(),
        "tasks": list_recent_tasks(limit) if db_ok else [],
        "config": {
            "model_path": get_model_path(),
            "idle_release_seconds": MODEL_IDLE_RELEASE_SECONDS,
            "restart_interval": WORKER_RESTART_INTERVAL,
            "pool_limit_gb": MPS_POOL_LIMIT_GB,
            "recycle_disabled": DISABLE_PROCESS_RECYCLE,
            "spawn_worker": API_SPAWN_WORKER,
        },
    }


@app.get("/api/monitor/tasks/{task_id}")
async def monitor_task_detail(task_id: str):
    """One task's full row plus a compact result digest (monitor detail pane)."""
    task = get_task_status(task_id)
    if not task:
        raise HTTPException(status_code=404, detail=f"Task not found: {task_id}")
    summary = None
    result = get_task_result(task_id)
    if result:
        summary = _result_summary(result)
    task.pop("result", None)
    task["result_summary"] = summary
    return task


@app.get("/monitor", include_in_schema=False)
async def monitor_page():
    """The built-in monitor page (self-contained HTML, like Strata's /monitor)."""
    if not _MONITOR_HTML.is_file():
        raise HTTPException(status_code=404, detail="Monitor page not installed")
    return FileResponse(str(_MONITOR_HTML), media_type="text/html")


# ========================
# Synchronous Processing
# ========================

@app.post("/process")
async def process_ocr_zip(
    file: UploadFile = File(..., description="ZIP file containing OCR output files"),
    model: str = Form(..., description="OCR model name: mineru, monkeyocr, PaddleOCR-VL-1.5, dolphin, glm-ocr"),
    doc_id: str = Form(None, description="Optional document ID, inferred from filename if not provided"),
    output_format: str = Form("json", description="Output format: json (default), markdown, both (zip of json + markdown), epub (EPUB archive)"),
    embed_images: bool = Form(False, description="Archive referenced images into the result artifact (self-contained output); default off keeps referencing the MinerU folder"),
    output_epub: bool = Form(False, description="Also render {doc_id}.epub into the result artifact (included in the both ZIP); default off"),
):
    """
    Synchronously parse uploaded files.

    Submit a ZIP with OCR output, wait for the full pipeline to finish,
    and return the result in the same response.

    ``output_format`` controls the response body:
    - ``json`` (default): JSON document tree + TOC
    - ``markdown``: Markdown document (text/markdown)
    - ``both``: ZIP archive containing {doc_id}.json + {doc_id}.md

    ``embed_images`` (default false): when true, the images the tree
    references are copied into the result artifact (and into the ``both``
    ZIP under ``images/``), making the output self-contained instead of
    pointing back at the MinerU output folder.
    """
    if model not in SUPPORTED_MODELS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported model: {model}. Supported: {SUPPORTED_MODELS}",
        )
    output_format = _validate_output_format(output_format)

    if not is_db_available():
        raise HTTPException(
            status_code=503,
            detail="Database connection failed. Cannot process document.",
        )

    task_id, work_dir, extract_dir, final_doc_id = _extract_and_prepare(file, doc_id)
    monitor.annotate(task_id=task_id, doc_id=final_doc_id, model=model,
                     output_format=output_format, file_name=file.filename or "unknown",
                     source="upload", embed_images=embed_images, epub=output_epub)
    monitor.capture("request", {"model": model, "doc_id": doc_id,
                               "output_format": output_format, "embed_images": embed_images,
                               "output_epub": output_epub,
                               "file": file.filename, "bytes": getattr(file, "size", None)})

    def _reply(body):
        """Answer, and show the monitor the same answer (every return of this
        endpoint goes through here, so a failed one is on the page too)."""
        monitor.capture("response", _monitor_shape(body))
        return body

    try:
        # The inference runs in the worker process: submit the task to the
        # SQLite queue and wait for it to reach a terminal state. The API
        # process never loads the model, so it can stay up indefinitely even
        # while the worker recycles itself to release MPS memory.
        create_task(
            task_id=task_id,
            doc_id=final_doc_id,
            model=model,
            file_name=file.filename or "unknown",
            work_dir=str(work_dir),
            output_format=output_format,
            embed_images=embed_images,
            output_epub=output_epub,
        )

        task = await _wait_task_completion(task_id)
        if task is None:
            return _reply(ProcessResponse(
                doc_id=final_doc_id,
                status="error",
                message=f"Timed out after {int(SYNC_WAIT_TIMEOUT // 60)} minutes waiting for the worker",
            ))
        if task.get("status") == "failed":
            monitor.annotate(status="failed", error=task.get("error") or "")
            return _reply(ProcessResponse(
                doc_id=final_doc_id,
                status="error",
                message=task.get("error") or "Processing failed",
            ))

        result = get_task_result(task_id)
        if not result:
            return _reply(ProcessResponse(
                doc_id=final_doc_id,
                status="error",
                message="Result data missing",
            ))
        body = _render_process_response(result, final_doc_id, output_format)
        return _reply(body)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


# ========================
# Asynchronous Task Management
# ========================

@app.post("/tasks", status_code=202)
async def submit_parse_task(
    file: UploadFile = File(..., description="ZIP file containing OCR output files"),
    model: str = Form(..., description="OCR model name"),
    doc_id: str = Form(None, description="Optional document ID"),
    output_format: str = Form("json", description="Output format: json (default), markdown, both (zip of json + markdown), epub (EPUB archive)"),
    embed_images: bool = Form(False, description="Archive referenced images into the result artifact (self-contained output); default off keeps referencing the MinerU folder"),
    output_epub: bool = Form(False, description="Also render {doc_id}.epub into the result artifact (included in the both ZIP); default off"),
):
    """
    Submit an asynchronous parse task.

    Upload a ZIP with OCR output and receive a task ID immediately.
    Use the task status and result endpoints to check progress and retrieve results.

    ``output_format`` is fixed at submission time and determines the body
    of ``GET /tasks/{task_id}/result`` once the task completes:
    - ``json`` (default): JSON document tree + TOC
    - ``markdown``: Markdown document (text/markdown)
    - ``both``: ZIP archive containing {doc_id}.json + {doc_id}.md
    """
    if model not in SUPPORTED_MODELS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported model: {model}. Supported: {SUPPORTED_MODELS}",
        )
    output_format = _validate_output_format(output_format)

    # Check DB connection
    if not is_db_available():
        raise HTTPException(
            status_code=503,
            detail="Database connection failed. Cannot submit async tasks.",
        )

    task_id, work_dir, extract_dir, final_doc_id = _extract_and_prepare(file, doc_id)

    # Create task in database
    create_task(
        task_id=task_id,
        doc_id=final_doc_id,
        model=model,
        file_name=file.filename or "unknown",
        work_dir=str(work_dir),
        output_format=output_format,
        embed_images=embed_images,
        output_epub=output_epub,
    )
    monitor.annotate(task_id=task_id, doc_id=final_doc_id, model=model,
                     output_format=output_format, file_name=file.filename or "unknown",
                     source="upload", embed_images=embed_images, epub=output_epub)
    monitor.capture("request", {"model": model, "doc_id": doc_id,
                               "output_format": output_format, "embed_images": embed_images,
                               "output_epub": output_epub, "file": file.filename})

    response = TaskCreateResponse(
        task_id=task_id,
        status="pending",
        message="Task submitted successfully",
    )
    monitor.capture("response", response)
    return response


def _submit_folder_task(
    folder: str,
    model: str,
    doc_id: Optional[str],
    output_format: str,
    embed_images: bool,
    output_epub: bool,
) -> TaskCreateResponse:
    """Shared submission path behind both folder endpoints (multipart and JSON)."""
    if model not in SUPPORTED_MODELS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported model: {model}. Supported: {SUPPORTED_MODELS}",
        )
    output_format = _validate_output_format(output_format)

    # Check DB connection
    if not is_db_available():
        raise HTTPException(
            status_code=503,
            detail="Database connection failed. Cannot submit async tasks.",
        )

    extract_dir, final_doc_id = _prepare_folder_source(folder, doc_id)

    task_id = uuid.uuid4().hex[:16]
    # Create task in database. work_dir is unused for folder-source tasks
    # (the worker reads source_folder directly); the folder path is recorded
    # in file_name for display purposes.
    create_task(
        task_id=task_id,
        doc_id=final_doc_id,
        model=model,
        file_name=folder,
        work_dir="",
        output_format=output_format,
        source_folder=str(extract_dir),
        embed_images=embed_images,
        output_epub=output_epub,
    )
    monitor.annotate(task_id=task_id, doc_id=final_doc_id, model=model,
                     output_format=output_format, file_name=folder, source="folder",
                     source_folder=str(extract_dir), embed_images=embed_images, epub=output_epub)
    monitor.capture("request", {"folder": folder, "model": model, "doc_id": doc_id,
                               "output_format": output_format, "embed_images": embed_images,
                               "output_epub": output_epub})

    response = TaskCreateResponse(
        task_id=task_id,
        status="pending",
        message="Folder task submitted successfully",
    )
    monitor.capture("response", response)
    return response


@app.post("/tasks/folder", status_code=202)
async def submit_folder_task(
    folder: str = Form(..., description="Absolute path to a folder containing MinerU output (middle_json.json)"),
    model: str = Form(..., description="OCR model name: mineru, monkeyocr, PaddleOCR-VL-1.5, dolphin, glm-ocr"),
    doc_id: str = Form(None, description="Optional document ID, inferred from the folder layout if not provided"),
    output_format: str = Form("json", description="Output format: json (default), markdown, both (zip of json + markdown), epub (EPUB archive)"),
    embed_images: bool = Form(False, description="Archive referenced images into the result artifact (self-contained output); default off keeps referencing the MinerU folder"),
    output_epub: bool = Form(False, description="Also render {doc_id}.epub into the result artifact (included in the both ZIP); default off"),
):
    """
    Submit an asynchronous parse task from a local MinerU output folder.

    Instead of uploading a ZIP, point the service at a directory that
    already contains MinerU output (e.g. a MinerU 4.0 self-contained folder
    with ``middle_json.json`` at the top level, or a legacy 3.x folder with a
    single ``<doc_id>/`` subdirectory). The pipeline reads that folder
    directly — no copying or extraction is performed.

    The folder must be accessible to the API server process (e.g. a local
    path when the desktop app manages the service, or a shared mount when
    the service runs elsewhere).

    ``output_format`` is fixed at submission time, exactly like ``POST /tasks``.
    """
    return _submit_folder_task(folder, model, doc_id, output_format, embed_images, output_epub)


@app.post("/tasks/folder/json", status_code=202)
async def submit_folder_task_json(request: FolderTaskRequest):
    """JSON-body variant of ``POST /tasks/folder``.

    Same fields, same behaviour — only the wire format differs (a JSON
    request body instead of a multipart form). Exists for callers that post
    JSON and cannot build multipart uploads: the stackctl gateway's HTTP
    dispatch (``/v1/jobs`` → ``POST /tasks/folder/json``) among them.
    """
    return _submit_folder_task(
        request.folder, request.model, request.doc_id,
        request.output_format, request.embed_images, request.output_epub,
    )


@app.get("/tasks/{task_id}")
async def get_async_task_status(task_id: str):
    """Get async task status."""
    task = get_task_status(task_id)
    if not task:
        raise HTTPException(status_code=404, detail=f"Task not found: {task_id}")

    # The progress line is what a reader of the request monitor wants from a
    # poll: which stage of which document the client was watching.
    monitor.annotate(task_id=task_id, doc_id=task.get("doc_id", ""),
                     model=task.get("model", ""), status=task.get("status", ""),
                     progress=task.get("progress", ""))

    return TaskStatusResponse(
        task_id=task.get("task_id", task_id),
        status=task.get("status", "unknown"),
        progress=task.get("progress", ""),
        created_at=task.get("created_at", ""),
        updated_at=task.get("updated_at", ""),
        doc_id=task.get("doc_id", ""),
        model=task.get("model", ""),
        error=task.get("error") or None,
        source_folder=(task.get("source_folder") or None),
    )


@app.get("/tasks/{task_id}/result")
async def get_async_task_result(
    task_id: str,
    format: Optional[str] = Query(
        None,
        description="Optional result format override: json, markdown, both, epub "
        "(defaults to the format fixed at submission time)",
    ),
):
    """Get async task result.

    ``format`` overrides the output format fixed at submission time, letting
    clients preview markdown while also retrieving the JSON tree without
    re-running the pipeline.
    """
    task = get_task_status(task_id)
    if not task:
        raise HTTPException(status_code=404, detail=f"Task not found: {task_id}")

    status = task.get("status", "")
    monitor.annotate(task_id=task_id, doc_id=task.get("doc_id", ""), model=task.get("model", ""),
                     status=status, output_format=(task.get("output_format") or "json"))

    def _reply(body):
        """Answer, and show the monitor the same answer (every branch ends here)."""
        monitor.capture("response", _monitor_shape(body))
        return body

    if status == "pending":
        return _reply(TaskResultResponse(
            task_id=task_id,
            status="pending",
            error="Task is still pending",
        ))
    elif status == "processing":
        return _reply(TaskResultResponse(
            task_id=task_id,
            status="processing",
            error="Task is still processing",
        ))
    elif status == "failed":
        result_data = get_task_result(task_id)
        return _reply(TaskResultResponse(
            task_id=task_id,
            status="failed",
            result=ProcessResponse(
                doc_id=task.get("doc_id", ""),
                status="error",
                message=result_data.get("message", task.get("error", "")) if result_data else task.get("error", ""),
            ),
            error=task.get("error"),
        ))
    elif status == "completed":
        result_data = get_task_result(task_id)
        if not result_data:
            raise HTTPException(status_code=500, detail="Result data missing")

        doc_id = result_data.get("doc_id", task.get("doc_id", ""))
        tree_data = result_data.get("tree", {})
        if isinstance(tree_data, str):
            # Handle legacy double-serialized tree (json.dumps'd inside result).
            try:
                tree_data = json.loads(tree_data)
            except json.JSONDecodeError:
                tree_data = {}

        # Output format was fixed at submission time (defaults to 'json'
        # for tasks created before output_format existed); the ``format``
        # query parameter overrides it for this request.
        if format:
            output_format = _validate_output_format(format)
        else:
            output_format = (task.get("output_format") or "json").strip().lower()

        if output_format in ("markdown", "both", "epub"):
            return _reply(_render_process_response(
                {
                    "tree": tree_data,
                    "toc": result_data.get("toc"),
                    "status": result_data.get("status", "success"),
                    "message": result_data.get("message", "Document processed successfully"),
                    "image_dir": result_data.get("image_dir", ""),
                    "epub_path": result_data.get("epub_path", ""),
                },
                doc_id,
                output_format,
            ))

        tree_node = None
        tree_error = None
        try:
            tree_node = TreeNode.model_validate(tree_data)
        except Exception as e:
            tree_error = f"Tree serialization failed: {e}"

        return _reply(TaskResultResponse(
            task_id=task_id,
            status="completed",
            result=ProcessResponse(
                doc_id=doc_id,
                status=result_data.get("status", "success"),
                message=result_data.get("message", "Document processed successfully"),
                tree=tree_node,
                toc=result_data.get("toc"),
                supplements=result_data.get("supplements"),
            ),
            error=tree_error,
        ))
    else:
        raise HTTPException(status_code=500, detail=f"Unknown task status: {status}")


# ========================
# TOC Replay & Rule Gate (docs/toc-self-learning-loop.md)
# ========================

@app.post("/tasks/{task_id}/retoc", summary="Replay the TOC/tree stage under rule overrides")
async def retoc_stored_task(task_id: str, request: RetocRequest):
    """
    Re-run the deterministic tree stage for one completed task with a
    (possibly overridden) TOC rule pack, update the stored result, and
    return ``{tree, toc, level_diff, rule_pack}``.

    Reads the task's persisted inference product; once the work dir's TTL
    has removed it the endpoint answers 409 (re-process the document).
    Override rule ids are validated against the rule schema before the
    replay runs; unknown ids or out-of-range values answer 400.

    Since M4-A every replay also appends a revision to the document's
    lineage sidecar (``<doc_id>.revisions.json``) and refreshes
    ``<doc_id>.structure.json`` beside the tree artifacts; the appended
    revision and the persistence flags ride in ``artifacts``
    (docs/toc-metadata-schema.md).
    """
    try:
        report = retoc_task(
            task_id,
            overrides=request.overrides,
            rule_pack=request.rule_pack,
            source=request.source or "user",
        )
    except RetocError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
    monitor.annotate(task_id=task_id, doc_id=report["doc_id"],
                     rule_pack=report["rule_pack"]["fingerprint"],
                     level_changes=len(report["level_diff"]))
    return report


@app.get("/tasks/{task_id}/inferred", summary="Download a task's stored inference product")
async def get_task_inferred(task_id: str):
    """
    Serve the persisted inference product — the exact input ``retoc`` replays.

    The gold-set capture flywheel (docs/toc-self-learning-loop.md §2.2)
    snapshots this file to ``gold/<case_id>/input.json``, so a captured case
    re-scores byte-identically to the task it came from.  404 for unknown
    tasks; 409 when the product is missing (processed before retoc existed,
    or the work dir's TTL has passed).
    """
    task = get_task_status(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"unknown task: {task_id}")
    inferred = str(task.get("inferred_path") or "").strip()
    if not inferred:
        raise HTTPException(
            status_code=409,
            detail="task has no stored inference product "
            "(processed before retoc existed; re-process the document)",
        )
    input_path = Path(inferred)
    if not input_path.exists():
        raise HTTPException(
            status_code=409,
            detail=f"inference product no longer readable ({input_path.name}): the work dir's TTL has passed",
        )
    return FileResponse(str(input_path), media_type="application/json")


@app.get("/tasks/{task_id}/toc/revisions", summary="Read a task's TOC revision lineage sidecar")
async def get_task_toc_revisions(task_id: str):
    """
    Serve ``<doc_id>.revisions.json`` as stored (docs/toc-metadata-schema.md M4-C).

    The consumption side (TraceView TOC panel, ``get_toc_quality``) reads the
    document's revision lineage — head revision, per-revision pack fingerprint,
    level diff and quality metrics — without replaying anything. Read-only:
    404 unknown task; 409 when the task predates M4-A sidecars or its work
    dir has expired; 500 on a corrupt ledger (never silently re-initialized).
    """
    try:
        return read_lineage(task_id, "revisions")
    except RetocError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))


@app.get("/tasks/{task_id}/toc/structure", summary="Read a task's TOC structure sidecar")
async def get_task_toc_structure(task_id: str):
    """
    Serve ``<doc_id>.structure.json`` as stored (docs/toc-metadata-schema.md M4-C).

    The node-keyed structure document (spine of the metadata schema): node_id,
    title, level, parent_id and anchors for every TOC node. Read-only, with the
    same status contract as ``/tasks/{task_id}/toc/revisions``.
    """
    try:
        return read_lineage(task_id, "structure")
    except RetocError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))


@app.post("/toc/evaluate", summary="Gold-set regression gate for a TOC rule override")
async def evaluate_toc_rules(request: TocEvaluateRequest):
    """
    Score the whole gold corpus under the candidate pack and apply the
    anti-regression gate. The HTTP call answers 200 with the report even
    when the gate fails (``gate.passed`` is the answer); 400 only for an
    invalid override, 404 for an unreadable corpus.

    This is the channel through which any TOC rule change must pass
    before it may take effect on a document (docs contract §4).
    """
    post_processing_dir = PROJECT_ROOT / "post_processing"
    if str(post_processing_dir) not in sys.path:
        sys.path.insert(0, str(post_processing_dir))
    from toc_eval import evaluate_gold
    from toc_rules import validate_overrides

    errors = validate_overrides(request.overrides or {}) + validate_overrides(request.baseline or {})
    if errors:
        raise HTTPException(status_code=400, detail="invalid TOC rule overrides: " + "; ".join(errors))

    gold_dir = Path(request.gold_dir) if request.gold_dir else None
    try:
        return evaluate_gold(gold_dir, request.overrides, request.baseline)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=f"gold corpus unreadable: {exc}")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/toc/distill", summary="Distill the retoc override ledger into rule-pack candidates")
async def distill_toc_rules(request: TocDistillRequest):
    """
    Aggregate per-document retoc overrides into global rule candidates and
    run the gold gate over the top promotable ones. This endpoint is a
    read-only proposal machine: it never writes the rule pack, and a
    candidate reaches documents only through a human code review that
    edits the pack and passes the gate (docs contract §2.7/§4).

    Returns ``{ledger_size, docs, candidates}``; the first ``top``
    promotable candidates additionally carry a compact ``gate`` block
    (passed / reasons / regressions / level_accuracy) from replaying the
    gold corpus under that single-rule override.
    """
    if not is_db_available():
        raise HTTPException(status_code=503, detail="Database connection failed.")
    post_processing_dir = PROJECT_ROOT / "post_processing"
    if str(post_processing_dir) not in sys.path:
        sys.path.insert(0, str(post_processing_dir))
    from toc_eval import OverrideRecord, approved_gold_doc_ids, distill, evaluate_gold
    from toc_rules import nest_overrides

    records = [
        OverrideRecord(
            doc_id=str(row.get("doc_id") or ""),
            overrides=row.get("overrides") or {},
            level_changes=int(row.get("level_changes") or 0),
        )
        for row in list_retoc_history()
    ]
    gold_dir = Path(request.gold_dir) if request.gold_dir else None
    report = distill(records, approved_gold_doc_ids(gold_dir))

    gate_runs = 0
    for candidate in report["candidates"]:
        if gate_runs >= max(0, min(request.top, 5)) or not candidate["promotable"]:
            continue
        gate_runs += 1
        try:
            gate_report = evaluate_gold(
                gold_dir, nest_overrides({candidate["rule_id"]: candidate["value"]}), None
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=f"gold corpus unreadable: {exc}")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        candidate["gate"] = {
            "passed": gate_report["gate"]["passed"],
            "reasons": gate_report["gate"]["reasons"],
            "regressions": gate_report["aggregate"]["regressions"],
            "level_accuracy": gate_report["aggregate"]["level_accuracy"],
        }
    return report


# ========================
# JSON Input (Synchronous)
# ========================

@app.post("/process/json")
async def process_json_data(request: ProcessRequest):
    """
    Process OCR output from direct JSON input.

    Submit already-normalized pages data for inference and tree building.

    ``output_format`` (in the JSON body) controls the response body:
    - ``json`` (default): JSON document tree + TOC
    - ``markdown``: Markdown document (text/markdown)
    - ``both``: ZIP archive containing {doc_id}.json + {doc_id}.md
    """
    if request.model not in SUPPORTED_MODELS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported model: {request.model}. Supported: {SUPPORTED_MODELS}",
        )
    output_format = _validate_output_format(request.output_format)

    if not is_db_available():
        raise HTTPException(
            status_code=503,
            detail="Database connection failed. Cannot process document.",
        )

    task_id = uuid.uuid4().hex[:16]
    work_dir = get_temp_dir() / task_id
    work_dir.mkdir(parents=True, exist_ok=True)
    monitor.annotate(task_id=task_id, doc_id=request.doc_id, model=request.model,
                     output_format=output_format, file_name="json", source="json",
                     embed_images=request.embed_images, epub=request.output_epub)
    # The pages themselves stay out of the pane (they are the payload, and a
    # document's worth of blocks is a megabyte of text the endpoint already
    # handed to the worker): what is kept is their shape, block counts by page.
    monitor.capture("request", {
        "doc_id": request.doc_id,
        "model": request.model,
        "output_format": output_format,
        "embed_images": request.embed_images,
        "output_epub": request.output_epub,
        "pages": {p: len(b or []) for p, b in (request.pages or {}).items()},
    })

    try:
        # Hand the pre-normalized pages to the worker process via a file in
        # its work dir; the worker's process_task() picks up
        # input_pages.json and runs the pipeline there. The API process
        # never loads the model.
        (work_dir / "input_pages.json").write_text(
            json.dumps(request.pages, ensure_ascii=False), encoding="utf-8"
        )
        create_task(
            task_id=task_id,
            doc_id=request.doc_id,
            model=request.model,
            file_name="json",
            work_dir=str(work_dir),
            output_format=output_format,
            embed_images=request.embed_images,
            output_epub=request.output_epub,
        )

        task = await _wait_task_completion(task_id)
        if task is None:
            raise HTTPException(
                status_code=504,
                detail=f"Timed out after {int(SYNC_WAIT_TIMEOUT // 60)} minutes waiting for the worker",
            )
        if task.get("status") == "failed":
            raise HTTPException(
                status_code=500,
                detail=f"Processing failed: {task.get('error') or 'unknown error'}",
            )

        result = get_task_result(task_id)
        if not result:
            raise HTTPException(status_code=500, detail="Result data missing")
        body = _render_process_response(result, request.doc_id, output_format)
        monitor.capture("response", _monitor_shape(body))
        return body

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Processing failed: {str(e)}")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)


def run_server():
    """Run the FastAPI server with uvicorn."""
    import uvicorn
    uvicorn.run(app, host=HOST, port=PORT)


# Optional web frontend: serve web/dist (built by `cd web && npm run build`)
# at the site root when present. API routes are registered above and take
# precedence; the mount is added last so it only handles unmatched paths.
_WEB_DIST = PROJECT_ROOT / "web" / "dist"
if _WEB_DIST.is_dir() and (_WEB_DIST / "index.html").is_file():
    app.mount("/", StaticFiles(directory=str(_WEB_DIST), html=True), name="web")


if __name__ == "__main__":
    run_server()