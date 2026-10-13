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
OUTPUT_FORMATS = ["json", "markdown", "both"]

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
PORT = int(os.environ.get("POPO_API_PORT", "8440"))
MAX_FILE_SIZE = 100 * 1024 * 1024  # 100MB

# API version (reported by GET /health, displayed by web/desktop clients)
API_VERSION = "1.1.0"

# CORS settings for web/desktop clients.
# POPO_API_CORS_ORIGINS: comma-separated explicit origins (e.g.
# "http://localhost:1420,http://tauri.localhost"). Empty means rely on the
# default regex below, which covers localhost/127.0.0.1 (any port) and the
# Tauri webview origins. The service is a local processing API without auth,
# so localhost-wide CORS is acceptable by default; tighten via the env var.
CORS_ORIGINS = [o.strip() for o in os.environ.get("POPO_API_CORS_ORIGINS", "").split(",") if o.strip()]
CORS_ORIGIN_REGEX = os.environ.get(
    "POPO_API_CORS_ORIGIN_REGEX",
    r"https?://(localhost|127\.0\.0\.1)(:\d+)?|tauri://localhost|http://tauri\.localhost",
)

# Worker settings
WORKER_CONCURRENCY = int(os.environ.get("POPO_WORKER_CONCURRENCY", "4"))
SYNC_TIMEOUT = int(os.environ.get("POPO_SYNC_TIMEOUT", "300"))  # 5 minutes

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

# Inference settings
INFERENCE_BACKEND = os.environ.get("POPO_INFERENCE_BACKEND", "transformers")
MAX_NEW_TOKENS = int(os.environ.get("POPO_MAX_NEW_TOKENS", "8192"))
