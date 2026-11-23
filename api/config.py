"""Configuration management for MinerU-Popo API."""

import os
from pathlib import Path


def get_model_path() -> str:
    """Get the Popo model path from environment or default."""
    return os.environ.get("POPO_MODEL_PATH", str(Path(__file__).resolve().parents[1] / "models" / "Mineru-Popo"))


def get_temp_dir() -> Path:
    """Get temporary directory for processing."""
    temp_dir = Path("/tmp/popo_api")
    temp_dir.mkdir(parents=True, exist_ok=True)
    return temp_dir


# SQLite configuration
SQLITE_DB_PATH = os.environ.get(
    "POPO_SQLITE_PATH",
    str(Path(__file__).resolve().parents[1] / "data" / "popo_tasks.db")
)

# Task TTL in seconds (for cleanup)
TASK_TTL_SECONDS = int(os.environ.get("POPO_TASK_TTL", "86400"))  # 24 hours

# Supported output formats for processing endpoints:
#   json     -> JSON document tree (default)
#   markdown -> Markdown document (text/markdown)
#   both     -> ZIP archive containing {doc_id}.json + {doc_id}.md
#               (plus images/ when embed_images is on, {doc_id}.epub when
#               output_epub is on)
#   epub     -> EPUB 3 archive (application/epub+zip); implies building it
OUTPUT_FORMATS = ["json", "markdown", "both", "epub"]

# Supported OCR models
SUPPORTED_MODELS = [
    "mineru",
    "monkeyocr",
    "PaddleOCR-VL-1.5",
    "dolphin",
    "glm-ocr",
]

# Server settings
HOST = os.environ.get("POPO_API_HOST", "0.0.0.0")
# 端口规划：8410/8411 是 web 的 Vite dev server / HMR，API 默认 8412，
# 8412-8419 是 API 的扫描回退区间（桌面端与 start_popo_local.sh 都不抢占
# 已被监听的端口）。
PORT = int(os.environ.get("POPO_API_PORT", "8412"))
# 512MB: the document-corpus zips TraceView submits carry full-page scans
# (威海市志-卷一 is 165MB compressed / 194MB extracted), well past the old
# 100MB cap that 413'd legitimate projects. Still enforced while streaming
# the upload to disk, and the 1 GiB ZIP-bomb guard below bounds extraction.
MAX_FILE_SIZE = 512 * 1024 * 1024

# ZIP-bomb guard: cap on the total UNCOMPRESSED size an uploaded archive
# declares in its member headers, checked before anything is extracted.
MAX_EXTRACTED_SIZE = 1024 * 1024 * 1024  # 1 GiB

# API version (reported by GET /health, displayed by web/desktop clients)
API_VERSION = "1.1.0"

# CORS settings for web/desktop clients.
# POPO_API_CORS_ORIGINS: comma-separated explicit origins (e.g.
# "http://localhost:8410,http://tauri.localhost"). Empty means rely on the
# default regex below, which covers localhost/127.0.0.1 (any port) and the
# Tauri webview origins. The service is a local processing API without auth,
# so localhost-wide CORS is acceptable by default; tighten via the env var.
CORS_ORIGINS = [o.strip() for o in os.environ.get("POPO_API_CORS_ORIGINS", "").split(",") if o.strip()]
CORS_ORIGIN_REGEX = os.environ.get(
    "POPO_API_CORS_ORIGIN_REGEX",
    r"https?://(localhost|127\.0\.0\.1)(:\d+)?|tauri://localhost|http://tauri\.localhost",
)

# How long a synchronous request (POST /process, /process/json) waits for its
# task to reach a terminal state. Generous on purpose: a single large document
# can take a long time, and the worker may be busy with other queued documents
# first. The worker processes one document at a time — there is no upload-time
# concurrency knob.
SYNC_WAIT_TIMEOUT = int(os.environ.get("POPO_SYNC_WAIT_TIMEOUT", "21600"))  # 6 hours

# Process recycling (MPS backend only).
#
# The PyTorch MPS caching allocator never returns memory to the OS once its
# pool has grown (pytorch/pytorch#145374): in a long-running service the pool
# accumulates to the peak of the heaviest document and the next document
# OOMs. No in-process call (synchronize/empty_cache) can shrink it, so the
# worker re-execs its own process (os.execv keeps the PID, so the Tauri
# desktop app / shell supervisor keeps a valid handle, and the SQLite task
# queue is on disk) when either trigger fires:
#   * POPO_WORKER_RESTART_INTERVAL documents processed (default: 5; 0 = off), or
#   * the MPS pool exceeds the effective limit: the smaller of
#     POPO_MPS_POOL_LIMIT_GB (default: 40 GiB; 0 = off) and
#     POPO_MPS_POOL_LIMIT_RATIO (default: 0.6) x torch.mps.recommended_max_memory(),
#     so the trigger adapts to the machine's memory.
# Set POPO_DISABLE_RECYCLE=1 to turn recycling off entirely.
# The API process spawns the inference worker as a child process (see
# api/services/worker_supervisor.py) so that the worker can recycle its own
# process (os.execv) to release the unreclaimable MPS allocator pool while
# the API — and any client polling it — stays up. Set to "0" when an
# external supervisor already runs a worker (e.g. start_popo_local.sh all).
API_SPAWN_WORKER = os.environ.get("POPO_API_SPAWN_WORKER", "1").strip() == "1"

WORKER_RESTART_INTERVAL = int(os.environ.get("POPO_WORKER_RESTART_INTERVAL", "5"))
MPS_POOL_LIMIT_GB = float(os.environ.get("POPO_MPS_POOL_LIMIT_GB", "40"))
MPS_POOL_LIMIT_RATIO = float(os.environ.get("POPO_MPS_POOL_LIMIT_RATIO", "0.6"))
DISABLE_PROCESS_RECYCLE = os.environ.get("POPO_DISABLE_RECYCLE", "0").strip() == "1"
# How many times a single document may be re-queued through a process
# recycle before it is failed as "too big for this machine". The MPS
# allocator pool is a monotonically-ratcheting high-water mark that no
# in-process call releases, so a large document's pool climbs toward the
# allocator cap over the course of the document; each recycle hands the
# process a clean pool and lets it process the next batch of chunks. A
# document that fits simply needs several such recycles to finish, whereas a
# document whose single largest chunk cannot fit OOMs on a fresh pool and is
# failed fast (no forward progress). 0 disables the mid-document recycle
# entirely (the document then runs to the raw allocator cap and OOMs).
MAX_MID_DOC_RECYCLES = int(os.environ.get("POPO_MAX_MID_DOC_RECYCLES", "8"))

# On-demand model mode (POPO_MODEL_IDLE_RELEASE_SECONDS; ./setup.sh --model-idle SECONDS is the shortcut).
#
# 300 (default: five quiet minutes) is the on-demand deployment mode: the
# model still loads lazily when a task arrives (the task reports "[15%] ...
# loading model (cold start)..." while the first chunk waits on
# from_pretrained), and once a document finishes, the worker keeps the model
# warm for this many idle seconds; after that it recycles its own process
# (os.execv) — the only reliable way to hand the MPS/GPU pool back to the OS —
# so the machine is GPU-free until the next task triggers a fresh lazy load.
# The API process and supervisor keep serving throughout. Set 0 for the
# opposite: the worker loads the model on its first task and then keeps it
# resident forever, so the next document starts at once — worth it on a
# machine whose GPU nothing else wants, where the cold start is the only
# thing a quiet spell would buy.
MODEL_IDLE_RELEASE_SECONDS = int(os.environ.get("POPO_MODEL_IDLE_RELEASE_SECONDS", "300"))

# Efficient-zone ratio (layer 5): scales the MPS hard cap down to the
# ceiling the algorithm targets. The hard cap is where torch refuses
# allocations, but the system degrades (swap + thermal throttle) well
# before that. Default 0.75 keeps total memory in the no-swap zone on
# a 96 GB M2 Max. Set to 1.0 to disable (use the full hard cap).
# Read at call time (not import time) so tests can monkeypatch the env var.


def mps_efficient_ratio() -> float:
    """The efficient-zone ratio: hard_cap * this = algorithm's target cap.

    Read from POPO_MPS_EFFICIENT_RATIO at call time so that tests (and
    runtime env changes) take effect without re-import.
    """
    raw = os.environ.get("POPO_MPS_EFFICIENT_RATIO", "").strip()
    if not raw:
        return 0.85
    try:
        r = float(raw)
    except ValueError:
        return 0.85
    return min(1.0, max(0.3, r))

# Inference settings
INFERENCE_BACKEND = os.environ.get("POPO_INFERENCE_BACKEND", "transformers")
MAX_NEW_TOKENS = int(os.environ.get("POPO_MAX_NEW_TOKENS", "8192"))
# Hard cap on the ENCODED INPUT sequence length (template + image + prompt),
# in tokens. The image is class-quantized and the template is fixed, so only
# the prompt can push the total over this; _transformers_generate truncates
# the prompt (re-encoding) when the cap is exceeded. This bounds the KV peak
# no matter how long a chunk's prompt is, so a single chunk can never drive
# the MPS pool past the machine's headroom. 4800 keeps the largest class
# (image ~936-1472 + template ~160 + prompt) comfortably under the pool cap.
HARD_INPUT_TOKENS = int(os.environ.get("POPO_HARD_INPUT_TOKENS", "4800"))

# ---------------- API request monitor (GET /api-monitor) ----------------
# The request-level monitor - the last calls this API process handled, with what came in and what went out - lives in
# api/services/monitor.py, which reads its own three variables at call time (there is nothing to tune at import:
# turning it off is a restart anyway):
#
#   POPO_API_MONITOR            0 turns it OFF (default: on - the page is the quickest way to see what a running
#                               service actually did, and an empty one while it works is worse than none)
#   POPO_API_MONITOR_RETENTION  how many requests are kept in memory (default: 100)
#   POPO_API_MONITOR_CAPTURE    characters kept of each captured pane (default: 262144)
#
# On means request and response text sits in this process's memory - bounded by the two values above, never written
# to disk, gone on a restart. And since this API has no auth and binds 0.0.0.0 by default, the page is readable by
# anyone who can reach the port: POPO_API_MONITOR=0 hides the content, --host 127.0.0.1 closes the door. The queue and
# worker monitor at GET /monitor holds no document text at all.
