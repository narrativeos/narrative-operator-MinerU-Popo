#!/usr/bin/env bash
# Dev entry point for the local service: the same thing ./setup.sh starts, kept for the mode words the docs and the
# old command lines use. Everything - the .venv, the packages, the model, the port and the tuning per platform -
# lives in popo_setup.py, so this file only maps api|worker|all onto it and hands the environment of this shell
# through unchanged.
#
# Usage:
#   bash scripts/start_popo_local.sh                     # the API server, with the inference worker as its child
#   bash scripts/start_popo_local.sh api                 # the same
#   bash scripts/start_popo_local.sh worker              # only the inference worker
#   bash scripts/start_popo_local.sh all                 # the API plus a standalone worker, Ctrl+C stops both
#   bash scripts/start_popo_local.sh all --model-idle 60 # a mode word and ./setup.sh's options, in any order
#   bash scripts/start_popo_local.sh --help              # the options of ./setup.sh (--port, --host, --gpu, ...)
#
# Anything that is not the mode word is passed to ./setup.sh: dropping it here would be a flag silently not taken.
# Ctrl+C stops it; a service left running in the background is stopped with ./stop.sh.
#
# Environment variables still work exactly as before: POPO_MODEL_PATH, POPO_API_PORT, POPO_CHUNK_SIZE, ... set one of
# them in front of the command and it wins over the default, which ./setup.sh --help lists.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SETUP="$ROOT_DIR/setup.sh"

MODE="${1:-api}"
case "$MODE" in
  --help | -h) exec sh "$SETUP" --help ;;
  api | worker | all) shift ;;
  -*) MODE=api ;;                  # an option where the mode word usually stands: the API, with that option
  *)
    echo "Unknown mode: $MODE (api, worker, all)" >&2
    echo >&2
    exec sh "$SETUP" --help
    ;;
esac

ARGS=("$@")
case "$MODE" in
  api)    exec sh "$SETUP" ${ARGS[@]+"${ARGS[@]}"} ;;
  worker) exec sh "$SETUP" --worker ${ARGS[@]+"${ARGS[@]}"} ;;
  all)    exec sh "$SETUP" --all ${ARGS[@]+"${ARGS[@]}"} ;;
esac
