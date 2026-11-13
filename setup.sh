#!/usr/bin/env sh
# MinerU-Popo for Linux/macOS: the first run makes the environment, installs the packages, fetches the model and
# starts the API; every later run just starts it - a second service while one is running is refused (./stop.sh
# stops it; --background starts it detached, its output in logs/service.log). Everything else (what is installed,
# which model, which port) is in
# popo_setup.py, so this file only has to find a Python that can build a virtual environment.
# Needs Python 3.10+ (apt/dnf/pacman install it when it is missing - sudo will ask for your password).
# Run ./setup.sh --help for the options; ./update.sh pulls the new code and then runs this file; ./stop.sh stops a
# service that was started in the background (Ctrl+C in the terminal that ran this file does the same job).
cd "$(dirname "$0")" || exit 1
# A Python that can make a venv WITH pip: Debian/Ubuntu ship `venv` without `ensurepip` (that is the separate
# python3-venv package), and a venv made without it has no pip, so every later pip install would fail.
ok_py() { "$1" -c 'import sys, venv, ensurepip; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; }
# A .venv from a run that stopped half-way has a python but no pip: make it again.
if [ -x .venv/bin/python ] && ! .venv/bin/python -m pip --version >/dev/null 2>&1; then
  rm -rf .venv
fi
if [ ! -x .venv/bin/python ]; then
  PY=""
  # 3.12 first: the pinned torch/transformers of requirements.txt are tested there (3.10 still works, 3.13+ may not).
  for c in python3.12 python3.11 python3.10 python3 python; do
    if command -v $c >/dev/null 2>&1 && ok_py $c; then
      PY=$c; break
    fi
  done
  if [ -z "$PY" ] && command -v uv >/dev/null 2>&1; then
    # No usable system Python but uv is here (NixOS, a bare container, the desktop app's runtime): uv brings its own
    # interpreter and --seed puts a pip into the venv, which popo_setup.py installs with.
    echo "No system Python 3.10+ found; making the environment with uv ..."
    uv venv --seed --python 3.12 .venv || uv venv --seed .venv || {
      echo "could not make .venv with uv"; exit 1; }
  else
    if [ -z "$PY" ]; then
      echo "Python 3.10+ with venv is needed; installing it (sudo will ask for your password) ..."
      if command -v apt-get >/dev/null 2>&1; then
        sudo apt-get update && sudo apt-get install -y python3 python3-venv python3-pip
      elif command -v dnf >/dev/null 2>&1; then
        sudo dnf install -y python3 python3-pip
      elif command -v pacman >/dev/null 2>&1; then
        sudo pacman -S --noconfirm python python-pip
      elif command -v zypper >/dev/null 2>&1; then
        sudo zypper install -y python3 python3-pip
      fi
      PY=python3
      if ! ok_py $PY; then
        echo "Please install Python 3.10 or newer with venv (Ubuntu/Debian: sudo apt install python3-venv), then run"
        echo "./setup.sh again. On NixOS, add uv to environment.systemPackages."
        exit 1
      fi
    fi
    # A private environment inside this folder: the system Python stays untouched, which newer distros require anyway
    # (they refuse a global pip install).
    $PY -m venv .venv || { rm -rf .venv; echo "could not create .venv: sudo apt install python3-venv"; exit 1; }
  fi
fi
exec .venv/bin/python popo_setup.py "$@"
