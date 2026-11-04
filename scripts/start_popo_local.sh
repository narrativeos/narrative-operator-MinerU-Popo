#!/usr/bin/env bash
set -euo pipefail

# macOS-compatible case-insensitive comparison (bash 3.2 compatible)
to_lower() {
  echo "$1" | tr '[:upper:]' '[:lower:]'
}

# Usage:
#   bash scripts/start_popo_local.sh [api|worker|all|--help]
# Examples:
#   bash scripts/start_popo_local.sh          # Default: start API server with background worker
#   bash scripts/start_popo_local.sh api
#   bash scripts/start_popo_local.sh worker
#   bash scripts/start_popo_local.sh all

MODE="${1:-api}"

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR"

# Auto-activate virtual environment if it exists
if [[ -d ".venv" ]]; then
  echo "[info] activating virtual environment: .venv"
  source .venv/bin/activate
elif command -v uv &>/dev/null && uv venv --help &>/dev/null; then
  echo "[info] creating uv environment..."
  uv venv
  source .venv/bin/activate
fi

# Detect platform
detect_platform() {
  local arch
  arch=$(uname -m)
  local os_name
  os_name=$(uname -s)

  if [[ "$os_name" == "Darwin" ]]; then
    echo "macos"
  elif [[ "$arch" == "x86_64" || "$arch" == "aarch64" ]]; then
    if command -v nvidia-smi &>/dev/null && nvidia-smi &>/dev/null 2>&1; then
      echo "linux-gpu"
    else
      echo "linux-cpu"
    fi
  fi
}

# Check if core dependencies are available (bash 3.2 compatible - no arrays)
ensure_project_installed() {
  local needs_install=false

  # Check core Python packages
  if ! python -c "import fastapi" 2>/dev/null; then
    needs_install=true
  fi
  if ! python -c "import uvicorn" 2>/dev/null; then
    needs_install=true
  fi
  if ! python -c "import transformers" 2>/dev/null; then
    needs_install=true
  fi

  if [ "$needs_install" = false ]; then
    echo "[ok] All dependencies are already installed"
    return 0
  fi

  echo "[info] Project dependencies not found, installing..."

  local install_cmd=""
  if [[ -d ".venv" ]] && command -v uv &>/dev/null; then
    install_cmd="uv pip install"
  elif command -v pip &>/dev/null; then
    install_cmd="pip install"
  else
    install_cmd="python -m pip install"
  fi

  local platform
  platform="$(detect_platform)"
  echo "[info] Detected platform: $platform"

  # Install API dependencies first (always required)
  echo "[info] Installing API dependencies..."
  $install_cmd -r api/requirements.txt || {
    echo "[error] Failed to install API dependencies." >&2
    echo "        Please install manually: $install_cmd -r api/requirements.txt" >&2
    exit 1
  }

  # Platform-specific main dependencies installation
  if [[ "$platform" == "macos" ]]; then
    echo "[info] macOS detected, filtering out GPU-specific dependencies..."
    local filtered_reqs
    filtered_reqs=$(mktemp)
    # Remove CUDA/NVIDIA/GPU-only packages that don't work on macOS
    grep -v -E '^(cuda-bindings|cuda-pathfinder|cupy-|nvidia-|triton==)' requirements.txt > "$filtered_reqs" 2>/dev/null || cp requirements.txt "$filtered_reqs"
    echo "[info] Installing filtered dependencies (GPU packages excluded)..."
    $install_cmd -r "$filtered_reqs" || {
      echo "[warn] Some dependencies may have failed to install." >&2
      echo "       GPU-related packages are not available on macOS." >&2
      echo "       Core API functionality should still work." >&2
    }
    rm -f "$filtered_reqs"
  else
    echo "[info] Installing full dependencies..."
    $install_cmd -r requirements.txt || {
      echo "[error] Failed to install project dependencies." >&2
      echo "        Please install manually: $install_cmd -r requirements.txt" >&2
      exit 1
    }
  fi

  echo "[ok] Dependencies installed successfully"
}

ensure_project_installed

# Configure environment variables
export POPO_MODEL_PATH="${POPO_MODEL_PATH:-$ROOT_DIR/models/Mineru-Popo}"
export POPO_SQLITE_PATH="${POPO_SQLITE_PATH:-$ROOT_DIR/data/popo_tasks.db}"
export POPO_API_HOST="${POPO_API_HOST:-0.0.0.0}"
export POPO_API_PORT="${POPO_API_PORT:-8412}"
# macOS MPS has limited memory, reduce concurrency to avoid OOM
if [[ "$(detect_platform)" == "macos" ]]; then
  export POPO_WORKER_CONCURRENCY="${POPO_WORKER_CONCURRENCY:-1}"
else
  export POPO_WORKER_CONCURRENCY="${POPO_WORKER_CONCURRENCY:-4}"
fi
export POPO_SYNC_TIMEOUT="${POPO_SYNC_TIMEOUT:-300}"
export POPO_TASK_TTL="${POPO_TASK_TTL:-86400}"
export POPO_INFERENCE_BACKEND="${POPO_INFERENCE_BACKEND:-transformers}"
export POPO_MAX_NEW_TOKENS="${POPO_MAX_NEW_TOKENS:-2048}"

# Memory optimization settings
# POPO_QUANTIZATION: Model quantization level to reduce GPU memory usage.
#   - "8bit":  ~50% memory reduction (recommended, CUDA only, not supported on MPS)
#   - "4bit":  ~75% memory reduction (CUDA only, not supported on MPS)
#   - "none":  No quantization, full precision (highest quality, most memory)
#   Default: "8bit" (on MPS/CPU it falls back to standard loading with conservative settings)
export POPO_QUANTIZATION="${POPO_QUANTIZATION:-8bit}"

# POPO_JPEG_QUALITY: JPEG compression quality for PDF page images sent to the VLM.
#   Range: 1-100. Default 85 reduces base64 data by ~30% compared to 95,
#   with negligible impact on document analysis accuracy.
#   Keep at 85+ for best results with text-heavy documents.
export POPO_JPEG_QUALITY="${POPO_JPEG_QUALITY:-85}"

# POPO_IMAGE_MAX_DIM: Maximum dimension (width or height) for rendered PDF images.
#   Images larger than this are scaled down to prevent MPS buffer overflow.
#   Default: 2048 (keeps good quality for double-page spreads)
export POPO_IMAGE_MAX_DIM="${POPO_IMAGE_MAX_DIM:-2048}"

# POPO_CHUNK_SIZE: Number of pages per inference chunk.
#   Smaller chunks = less peak memory, more frequent progress updates, slower total time.
#   MPS (macOS): default 8 (small chunks for memory efficiency)
#   CPU: default 5 (smallest, CPU is slowest)
#   CUDA: default 50 (large chunks for throughput)
if [[ "$(detect_platform)" == "macos" ]]; then
  export POPO_CHUNK_SIZE="${POPO_CHUNK_SIZE:-8}"
else
  export POPO_CHUNK_SIZE="${POPO_CHUNK_SIZE:-50}"
fi

# Optional: restart worker after N documents to prevent memory leak accumulation
# Set to 0 to disable (default), or set to a number like 10 to restart every 10 docs
export POPO_WORKER_RESTART_INTERVAL="${POPO_WORKER_RESTART_INTERVAL:-0}"

# Disable .pyc caching to avoid stale bytecode issues
export PYTHONDONTWRITEBYTECODE=1

# HuggingFace mirror & offline mode (avoid SSL timeout when loading model)
export HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}"
export TRANSFORMERS_OFFLINE="${TRANSFORMERS_OFFLINE:-1}"
export HF_HUB_DISABLE_SYMLINKS_WARNING="1"

# macOS MPS memory optimization
if [[ "$(detect_platform)" == "macos" ]]; then
  # PYTORCH_MPS_HIGH_WATERMARK_RATIO: caps how much unified memory MPS will request.
  #   0.0 = disable upper limit entirely (risky, may starve the OS)
  #   0.9 = allow up to 90% of unified memory (recommended for 128GB+ machines)
  #   Default 0.75 in PyTorch assumes isolated GPU memory and is too conservative
  #   for Apple Silicon's unified memory architecture.
  export PYTORCH_MPS_HIGH_WATERMARK_RATIO="${PYTORCH_MPS_HIGH_WATERMARK_RATIO:-0.9}"

  # PYTORCH_MPS_LOW_WATERMARK_RATIO: when the allocator's usage drops below this
  #   fraction, it releases cached blocks back to the OS. This is the key setting
  #   that prevents the "other allocations" from growing unboundedly in long-running
  #   services. Without it, freed tensor memory stays in the allocator's internal
  #   pool forever.
  #   0.3 = release memory when usage drops below 30% of peak (aggressive cleanup)
  #   0.5 = release when below 50% (more conservative, less OS interaction)
  export PYTORCH_MPS_LOW_WATERMARK_RATIO="${PYTORCH_MPS_LOW_WATERMARK_RATIO:-0.3}"

  # PYTORCH_ENABLE_MPS_FALLBACK: allow ops not yet implemented on MPS to run on
  #   CPU instead of hard-failing. Prevents a single missing kernel from crashing
  #   the entire inference pipeline.
  export PYTORCH_ENABLE_MPS_FALLBACK="${PYTORCH_ENABLE_MPS_FALLBACK:-1}"

  # PYTORCH_MPS_ALLOC_CONF: use expandable segments for better memory management
  export PYTORCH_MPS_ALLOC_CONF="${PYTORCH_MPS_ALLOC_CONF:-expandable_segments:True}"

  # POPO_MPS_EFFICIENT_RATIO: scales the hard cap down to the "efficient zone"
  #   ceiling. The algorithm (governor + pre-flight) targets this lower cap so
  #   it proactively shrinks chunks and compresses images BEFORE the pool
  #   reaches the zone where macOS starts swapping and the SoC thermally
  #   throttles the GPU (observed: 96 GB M2 Max swaps at ~80 GB total, GPU
  #   drops from 1400 MHz to 684 MHz under sustained memory bandwidth load).
  #   0.85 = balanced: enough headroom for large VL-model KV caches while
  #         staying in the no-swap zone (recommended)
  #   0.75 = more aggressive (for smaller models or when other apps need RAM)
  #   1.0  = disable (use the full hard cap as target — old behavior)
  export POPO_MPS_EFFICIENT_RATIO="${POPO_MPS_EFFICIENT_RATIO:-0.85}"

  echo "[info] MPS memory: high=${PYTORCH_MPS_HIGH_WATERMARK_RATIO}, low=${PYTORCH_MPS_LOW_WATERMARK_RATIO}, fallback=${PYTORCH_ENABLE_MPS_FALLBACK}, efficient=${POPO_MPS_EFFICIENT_RATIO}"
fi

# Port configuration
PORT_SCAN_SPAN="${POPO_PORT_SCAN_SPAN:-7}"

find_free_port() {
  local start_port="$1"
  local span="$2"
  local end_port=$((start_port + span))
  local port

  for ((port = start_port; port <= end_port; port++)); do
    if python - "$port" <<'PY' >/dev/null 2>&1
import socket
import sys

port = int(sys.argv[1])
sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try:
    sock.bind(("0.0.0.0", port))
    print(port)
except OSError:
    sys.exit(1)
finally:
    sock.close()
PY
    then
      echo "$port"
      return 0
    fi
  done

  return 1
}

pick_port() {
  local preferred_port="$1"
  local service_name="$2"
  local selected_port

  selected_port="$(find_free_port "$preferred_port" "$PORT_SCAN_SPAN")" || {
    echo "[error] no free port found for ${service_name} in range ${preferred_port}-$((preferred_port + PORT_SCAN_SPAN))" >&2
    exit 1
  }

  if [[ "$selected_port" != "$preferred_port" ]]; then
    echo "[warn] ${service_name} preferred port :${preferred_port} is busy, using :${selected_port}" >&2
  fi

  echo "$selected_port"
}

start_api() {
  local selected_port
  selected_port="$(pick_port "$POPO_API_PORT" "api")"
  export POPO_API_PORT="$selected_port"
  echo "[start] api on :${selected_port}"
  echo "[info] docs: http://localhost:${selected_port}/docs"
  python -m api.main
}

start_worker() {
  echo "[start] worker (concurrency: ${POPO_WORKER_CONCURRENCY})"
  python -c "from api.services.worker import run_worker; run_worker()"
}

print_usage() {
  echo "Usage: bash scripts/start_popo_local.sh [api|worker|all]"
  echo ""
  echo "Modes:"
  echo "  api     - Start FastAPI server (spawns the inference worker as a child process, default)"
  echo "  worker  - Start a standalone inference worker (pair with an API started with POPO_API_SPAWN_WORKER=0)"
  echo "  all     - Start API + independent worker in the foreground (the API does not spawn its own)"
  echo ""
  echo "Environment Variables:"
  echo "  POPO_MODEL_PATH         - Model path (default: ./models/Mineru-Popo)"
  echo "  POPO_SQLITE_PATH        - SQLite database path (default: ./data/popo_tasks.db)"
  echo "  POPO_API_HOST           - Server host (default: 0.0.0.0)"
  echo "  POPO_API_PORT           - Server port (default: 8412)"
  echo "  POPO_WORKER_CONCURRENCY - Worker concurrency (default: 4)"
  echo "  POPO_SYNC_TIMEOUT       - Sync timeout in seconds (default: 300)"
  echo "  POPO_TASK_TTL           - Task TTL in seconds (default: 86400)"
  echo "  POPO_API_SPAWN_WORKER   - API spawns the worker child process (default: 1; set 0 for a standalone worker)"
  echo ""
  echo "Memory Optimization:"
  echo "  POPO_QUANTIZATION       - Model quantization: 8bit/4bit/none (default: 8bit)"
  echo "  POPO_JPEG_QUALITY       - JPEG quality 1-100 (default: 85)"
  echo "  POPO_IMAGE_MAX_DIM      - Max image dimension in px (default: 2048)"
  echo "  POPO_CHUNK_SIZE         - Pages per chunk (MPS:8, CPU:5, CUDA:50)"
  echo ""
  echo "  Process recycling (MPS only; the MPS allocator pool never shrinks in-process):"
  echo "  POPO_WORKER_RESTART_INTERVAL - Recycle the process after N documents (default: 5)"
  echo "  POPO_MPS_POOL_LIMIT_GB       - Recycle when the MPS pool exceeds N GiB (default: 40)"
  echo "  POPO_DISABLE_RECYCLE         - Set to 1 to disable process recycling"
  echo ""
  echo "  On-demand model mode:"
  echo "  POPO_MODEL_IDLE_RELEASE_SECONDS - Release the GPU by recycling the worker"
  echo "                                    after N idle seconds with the model loaded"
  echo "                                    (default: 0 = keep the model resident)"
}

if [[ "$MODE" == "--help" || "$MODE" == "-h" ]]; then
  print_usage
  exit 0
fi

if [[ -z "${CONDA_DEFAULT_ENV:-}" ]]; then
  echo "[warn] No conda env detected in this shell."
  echo "       Recommended: conda activate popo"
fi

echo "[info] working dir: $ROOT_DIR"
echo "[info] python: $(command -v python)"
echo "[info] model path: $POPO_MODEL_PATH"
echo "[info] sqlite path: $POPO_SQLITE_PATH"
echo "[info] api host: $POPO_API_HOST"
echo "[info] worker concurrency: $POPO_WORKER_CONCURRENCY"

case "$MODE" in
  api)
    start_api
    ;;
  worker)
    start_worker
    ;;
  all)
    selected_port="$(pick_port "$POPO_API_PORT" "api")"
    export POPO_API_PORT="$selected_port"

    pids=()

    cleanup() {
      echo
      echo "[info] stopping all services..."
      for pid in "${pids[@]}"; do
        if kill -0 "$pid" 2>/dev/null; then
          kill "$pid" 2>/dev/null || true
        fi
      done
      wait || true
      echo "[ok] all services stopped"
    }

    trap cleanup INT TERM

    echo "[start] worker (concurrency: ${POPO_WORKER_CONCURRENCY})"
    python -c "from api.services.worker import run_worker; run_worker()" &
    pids+=("$!")

    echo "[start] api on :${selected_port}"
    # This mode manages its own worker process, so the API must not spawn
    # a second one (two workers would load the model twice).
    POPO_API_SPAWN_WORKER=0 python -m api.main &
    pids+=("$!")

    echo "[ok] started all services in foreground-managed mode"
    echo "[info] docs: http://localhost:${selected_port}/docs"
    echo "[info] press Ctrl+C to stop all"

    wait
    ;;
  *)
    echo "Unknown mode: $MODE"
    print_usage
    exit 1
    ;;
esac