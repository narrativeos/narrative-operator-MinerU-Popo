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

# Inference settings
INFERENCE_BACKEND = os.environ.get("POPO_INFERENCE_BACKEND", "transformers")
MAX_NEW_TOKENS = int(os.environ.get("POPO_MAX_NEW_TOKENS", "8192"))
