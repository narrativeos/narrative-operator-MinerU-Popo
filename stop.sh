#!/usr/bin/env sh
# MinerU-Popo for Linux/macOS: stop the service that was started from THIS checkout - the API and, through it, the
# worker it spawned; a worker started on its own (--worker, --all, POPO_API_SPAWN_WORKER=0) is stopped too.
#
# Nothing is asked of the machine: stopping needs no .venv and no packages, only a Python to run popo_setup.py with.
# A machine running a second service out of a different checkout is not touched - see service_pids in popo_setup.py.
#
# Ctrl+C in the terminal that started ./setup.sh does the same job; this file is for the service that was started in
# the background, and it says so and exits 0 when nothing is running.
cd "$(dirname "$0")" || exit 1
if [ -x .venv/bin/python ]; then
  PY=.venv/bin/python
elif command -v python3 >/dev/null 2>&1; then
  PY=python3
elif command -v python >/dev/null 2>&1; then
  PY=python
else
  echo "stop.sh needs any python3 to run popo_setup.py with (it imports nothing from the project)."
  exit 1
fi
exec "$PY" popo_setup.py --stop "$@"
