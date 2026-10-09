#!/usr/bin/env bash
# MinerU-Popo Desktop build (macOS / Linux).
#
# Steps:
#   1. Generate requirements-desktop.txt from requirements.txt (strip Linux-only CUDA pins).
#   2. Stage app sources (api/ post_processing/ data_engine/) into src-tauri/resources/app.
#   3. Regenerate icons if Pillow is available.
#   4. npm install + tauri build (web build runs via beforeBuildCommand).
#
# Usage:
#   desktop/build.sh                 # full build
#   SKIP_TAURI_BUILD=1 desktop/build.sh   # only stage resources (for `npm run tauri dev`)
set -euo pipefail

DESKTOP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$DESKTOP_DIR/.." && pwd)"
TAURI_DIR="$DESKTOP_DIR/src-tauri"

echo "[build] repo root: $ROOT_DIR"

# 1. requirements-desktop.txt -------------------------------------------------
PYTHON_BIN="${PYTHON_BIN:-}"
if [ -z "$PYTHON_BIN" ]; then
  for candidate in "$ROOT_DIR/.venv/bin/python" python3 python; do
    if command -v "$candidate" >/dev/null 2>&1 || [ -x "$candidate" ]; then
      PYTHON_BIN="$candidate"
      break
    fi
  done
fi

if [ -f "$ROOT_DIR/requirements-desktop.txt" ] && [ ! -x "$PYTHON_BIN" ]; then
  echo "[build] using committed requirements-desktop.txt"
else
  echo "[build] generating requirements-desktop.txt"
  ROOT_DIR="$ROOT_DIR" "$PYTHON_BIN" - <<'EOF'
import os
from pathlib import Path
root = Path(os.environ["ROOT_DIR"])
src = (root / "requirements.txt").read_text().splitlines()
# Exclude Linux-only CUDA runtime pins and non-API extras
# (ray/vllm-style inference backends, gradio UI). Desktop runs the
# transformers backend through the FastAPI service only.
skip_prefix = ("nvidia-", "cuda", "cupy", "triton", "ray==", "gradio")
keep = [l for l in src if l.strip() and not l.strip().startswith(skip_prefix)]
header = (
    "# Desktop dependency set: repo requirements.txt minus Linux-only CUDA runtime pins\n"
    "# and non-API extras (ray/vllm-style inference backends, gradio UI). The desktop\n"
    "# app runs the transformers backend through the FastAPI service only.\n"
)
(root / "requirements-desktop.txt").write_text(header + "\n".join(keep) + "\n")
print(f"[build] wrote requirements-desktop.txt ({len(keep)} pins)")
EOF
fi

# 2. Stage app sources into tauri resources ------------------------------------
echo "[build] staging app sources -> src-tauri/resources/app"
mkdir -p "$TAURI_DIR/resources/app"
rsync -a --delete \
  --exclude '__pycache__' \
  --exclude 'test_*.py' \
  --exclude 'fixtures' \
  "$ROOT_DIR/api" "$ROOT_DIR/post_processing" "$ROOT_DIR/data_engine" \
  "$TAURI_DIR/resources/app/"
cp "$ROOT_DIR/requirements-desktop.txt" "$TAURI_DIR/resources/requirements-desktop.txt"

# 3. Icons (best-effort) --------------------------------------------------------
if [ ! -f "$TAURI_DIR/icons/icon.icns" ] && "$PYTHON_BIN" -c "import PIL" >/dev/null 2>&1; then
  echo "[build] generating icons"
  "$PYTHON_BIN" "$DESKTOP_DIR/tools/make_icons.py"
fi

if [ "${SKIP_TAURI_BUILD:-0}" = "1" ]; then
  echo "[build] SKIP_TAURI_BUILD=1, resources staged; run 'npm install && npm run tauri dev' in desktop/ for development"
  exit 0
fi

# 4. Frontend + tauri build ------------------------------------------------------
echo "[build] npm install (desktop)"
cd "$DESKTOP_DIR"
npm install --no-audit --no-fund

echo "[build] tauri build"
npx tauri build

echo "[build] done. Bundles under $TAURI_DIR/target/release/bundle/"
