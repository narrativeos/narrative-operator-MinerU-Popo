#!/usr/bin/env python3
"""MinerU-Popo: set this copy up, then start the API.

./setup.sh runs this file with the project's own Python (.venv next to it). The first run installs the packages,
fetches the model and starts the API server; every later run finds everything already done and starts right away -
unless a service of this checkout is already running, which is refused instead of started a second time.
./update.sh does a git pull and then runs ./setup.sh --update, so the same steps run again after new code arrives.

The steps are idempotent by design: each one checks what it is about to do, keeps what is already there and says why
it skipped it, so a run that stopped half-way is simply started again. Nothing here imports a package outside the
standard library: this file also has to run before the packages of step 2 exist.
"""

import argparse
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# The post-processing model (README: Download Model). A vllm deployment (POPO_INFERENCE_BACKEND=vllm) takes it from a
# server elsewhere instead, in which case these files are not needed at all.
MODEL_REPO = "DreamEternal/MinerU-Popo"
MODEL_DIR = ROOT / "models" / "Mineru-Popo"        # the name api/config.py and the desktop app look for

DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "popo_tasks.db"
STAMP = DATA_DIR / "setup.json"           # what the last run installed (see done()/mark())

# 8412 is the API's port (api/config.py); 8412-8419 is the range the desktop app scans too, so a busy 8412 never
# makes this refuse to start.
API_PORT = 8412
PORT_SCAN_SPAN = int(os.environ.get("POPO_PORT_SCAN_SPAN", "7"))

# Five quiet minutes and the worker hands the GPU back to the OS (api/config.py: MODEL_IDLE_RELEASE_SECONDS); 0 keeps
# the weights resident once loaded. A default the service reads from the environment, so it is set here too and the
# start line can say which of the two modes this service runs.
MODEL_IDLE_DEFAULT = "300"

# What a working install must import: the API server, its worker and the pipeline behind them. Checked instead of
# running pip over requirements.txt at every start (api/requirements.txt + requirements.txt).
CORE_IMPORTS = [
    ("fastapi", "fastapi"),
    ("uvicorn", "uvicorn"),
    ("multipart", "python-multipart"),
    ("pydantic", "pydantic"),
    ("torch", "torch"),
    ("transformers", "transformers"),
    ("fitz", "PyMuPDF"),
    ("networkx", "networkx"),
    ("zss", "zss"),
]

# requirements.txt is one pinned lockfile for every platform, and it is a dump of two environments: some of its
# lines contradict each other for the resolver (see requirements_subset). The subset that installs is built there.

ENV_HELP = """environment - ./setup.sh keeps whatever the shell already sets, so these still override:
  POPO_MODEL_PATH                the model folder (default: models/Mineru-Popo)
  POPO_SQLITE_PATH               the task queue (default: data/popo_tasks.db)
  POPO_API_HOST / POPO_API_PORT  where the API listens (default: 0.0.0.0:8412, 8412-8419 scanned; --host 127.0.0.1
                                keeps it to this machine)
  POPO_INFERENCE_BACKEND         transformers (default) or vllm (a model served over an URL)
  POPO_CHUNK_SIZE                pages per inference chunk (CUDA 50, MPS 8, CPU 5)
  POPO_QUANTIZATION              none / 8bit / 4bit (CUDA none, MPS and CPU 8bit)
  POPO_MODEL_IDLE_RELEASE_SECONDS  idle seconds after which the GPU goes back to the OS (default: 300; 0 keeps the
                                weights resident once loaded; the shortcut for it is ./setup.sh --model-idle SECONDS)
  CUDA_VISIBLE_DEVICES           which NVIDIA card to use (with more than one card the service takes the second one,
                                so the card everyone else reaches for stays theirs; --gpu says which one)
  POPO_API_MONITOR              0 turns the /api-monitor page off (default: on). On means the last calls, with their
                                input and output, sit in this process's memory - nothing on disk, gone on a restart.
                                /monitor, the queue and worker page, keeps no document text and needs nothing.
  HF_ENDPOINT                    a Hugging Face mirror for the model download (e.g. https://hf-mirror.com)
"""


# ----------------------------------------------------------------------------------------------- output
def say(msg=""):
    print(msg, flush=True)


def step(n, title):
    say()
    say(f"=== Step {n}: {title} ===")


def ok(msg):
    say(f"  [ok] {msg}")


def warn(msg):
    say(f"  [!]  {msg}")


def fail(msg, hint=None):
    say(f"\n  [X]  {msg}")
    if hint:
        say(f"       {hint}")
    say("\nSetup stopped. Fix the item above and run it again - everything already done is kept and skipped.")
    sys.exit(1)


def run(cmd):
    """A command of setup itself: shown before it runs, and its output stays on the terminal."""
    say(f"  $ {' '.join(str(c) for c in cmd)}")
    return subprocess.call(cmd, cwd=str(ROOT))


def done(key, text):
    """True when mark() recorded this same text for key (a requirements file that has not changed)."""
    try:
        return json.loads(STAMP.read_text(encoding="utf-8")).get(key) == text
    except (OSError, ValueError):
        return False


def mark(key, text):
    try:
        stamp = json.loads(STAMP.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stamp = {}
    stamp[key] = text
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        STAMP.write_text(json.dumps(stamp, indent=1), encoding="utf-8")
    except OSError as e:                                # a read-only copy: nothing fatal, the work is redone next time
        warn(f"could not record what is installed ({e})")


def ask(question, yes):
    """One setup question. --yes answers it with the recommended value; a run without a terminal gets no question at
    all, so a script that pipes setup's output cannot be stopped by one - the caller then does the quiet thing."""
    if yes:
        return True
    if not sys.stdin.isatty():
        return None
    while True:
        try:
            a = input(f"{question} [y]: ").strip().lower()
        except EOFError:
            return None
        if not a:
            return True
        if a in ("y", "yes"):
            return True
        if a in ("n", "no"):
            return False
        say("  please answer y or n")


def set_default(key, value):
    """An environment default: what the shell already set wins, an empty value counts as unset."""
    if not os.environ.get(key):
        os.environ[key] = str(value)


# ------------------------------------------------------------------------------------------- this machine
def machine():
    return os.uname().machine if hasattr(os, "uname") else "unknown"


def has_nvidia():
    """Best effort: nvidia-smi is there and answers within 5 s (the desktop app probes it the same way)."""
    try:
        return subprocess.run(["nvidia-smi", "--version"], capture_output=True,
                              timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def backend():
    """The inference backend this machine gets: the explicit mapping of desktop/src-tauri/src/platform.rs."""
    if sys.platform == "darwin":
        return "mps" if machine() == "arm64" else "cpu"      # Apple Silicon: Metal; an Intel Mac: CPU
    return "cuda" if has_nvidia() else "cpu"


def cuda_works():
    return subprocess.call([sys.executable, "-c",
                            "import torch; raise SystemExit(0 if torch.cuda.is_available() else 1)"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0


def nvidia_cards():
    """The NVIDIA cards as ``[(index, name, memory_mib)]``. nvidia-smi names the physical cards and ignores
    CUDA_VISIBLE_DEVICES, which is what makes the index usable as the number to put in that variable."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=index,name,memory.total",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return []
    cards = []
    for line in out.stdout.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 3 and parts[0].isdigit():
            try:
                cards.append((parts[0], parts[1], int(float(parts[2]))))
            except ValueError:
                continue                      # a driver that prints something odd for the size
    return cards


def pick_gpu(cards, wanted=None):
    """Which card the inference gets, as ``(index or None, why)``.

    A process that says nothing about the device lands on cuda:0 - and cuda:0 is the card every other job on a
    multi-GPU machine is told to use. A document run holds a card for minutes at a time, so this one moves one over
    to the second card and leaves the crowded one alone. One card means no decision; an explicit ``--gpu`` or a
    CUDA_VISIBLE_DEVICES already in the environment always wins, because both were said on purpose.
    """
    if wanted:
        return str(wanted), "asked for with --gpu"
    seen = os.environ.get("CUDA_VISIBLE_DEVICES", "").strip()
    if seen:
        return seen, "already set in the environment"
    if len(cards) > 1:
        return str(cards[1][0]), (f"{len(cards)} cards here and this service takes the second one - card 0 is "
                                   f"where every job that says nothing ends up (say --gpu 0 to use it)")
    return (None, "the only card here") if cards else (None, "no NVIDIA card answered")


def gpu_label(cards, gpu):
    """The card in words: its number, name and size, or the mask as it was written when it is not one index."""
    if gpu is None:
        return cards[0][1] if len(cards) == 1 else "none"
    return next((f"card {i} - {name}, {mib} MB" for i, name, mib in cards if i == str(gpu)),
                f"CUDA_VISIBLE_DEVICES={gpu}")


def apply_gpu(cards, wanted=None):
    """Decide the card, hand it to the processes about to start, and say what was picked (``--check`` says it too,
    since it says everything else about this machine)."""
    gpu, why = pick_gpu(cards, wanted)
    if gpu:
        # Not set_default: this is not a value to keep out of the way of the shell, it is this service's choice,
        # and both the API and the worker it spawns inherit it.
        os.environ["CUDA_VISIBLE_DEVICES"] = gpu
    say(f"  gpu:     {gpu_label(cards, gpu)}  ({why})")
    return gpu


def lan_ip():
    """The address the rest of the network sees this machine by (nothing is sent: an unconnected UDP socket only
    asks the routing table)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def free_port(host, preferred, span=PORT_SCAN_SPAN):
    """The first free port from preferred to preferred+span, or None. A busy 8412 is normal: a second copy of the
    service, the desktop app, or yesterday's server that nobody stopped."""
    for p in range(preferred, preferred + span + 1):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, p))
        except OSError:
            continue
        finally:
            s.close()
        return p
    return None


def gpu_note(wanted=None):
    """Say and set the card for the local inference. With the vllm backend the model answers over an URL, so there is
    no card here to choose and saying so is the whole line."""
    if os.environ.get("POPO_INFERENCE_BACKEND") == "vllm":
        say("  gpu:     none picked - the model runs on a vllm server elsewhere")
    else:
        apply_gpu(nvidia_cards(), wanted)


# ------------------------------------------------------------------------------------------------ step 1
def step_machine():
    step(1, "this machine")
    if sys.version_info < (3, 10):
        fail(f"this Python is {sys.version.split()[0]} - 3.10 or newer is needed",
             "run ./setup.sh from a shell with a newer python3, or install one (sudo apt install python3 python3-venv)")
    be = backend()
    say(f"  python:  {sys.version.split()[0]} ({sys.executable})")
    say(f"  system:  {sys.platform} / {machine()}")
    say(f"  repo:    {ROOT}")
    say(f"  backend: {be} - " + {"cuda": "NVIDIA GPU: full precision, large chunks",
                                 "mps": "Apple Silicon: Metal, 8-bit, small chunks, memory guard on",
                                 "cpu": "no GPU: 8-bit, small chunks"}[be])
    if be == "cuda":
        cards = nvidia_cards()
        if cards:
            say("  gpus:    " + ", ".join(f"{i}: {name} ({mib} MB)" for i, name, mib in cards))
    if be == "cuda" and not cuda_works():
        warn("an NVIDIA card is here but torch does not use it yet: step 2 installs it, and a driver older than "
             "that torch build is not something setup can fix")
    return be


# ------------------------------------------------------------------------------------------------ step 2
def missing_packages():
    """Which of CORE_IMPORTS this interpreter cannot import. A separate python run: this file must not import them
    itself, since step 2 is exactly about them not being there."""
    code = ("import importlib.util as u\nbad = []\n" +
            "".join(f"if u.find_spec({m!r}) is None: bad.append({n!r})\n" for m, n in CORE_IMPORTS) +
            "print(','.join(bad))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    if out.returncode != 0:
        # A package that is installed but fails to import (a broken torch build, a half-installed wheel) is the one
        # case pip cannot be blamed for: say what the interpreter said rather than guess a name.
        last = out.stderr.strip().splitlines()[-1] if out.stderr.strip() else "the interpreter did not answer"
        return [f"(an import fails, not only misses: {last})"]
    return [m for m in out.stdout.strip().split(",") if m]


def install(files):
    """pip install of these requirement files: uv when it is around (several times faster, and the desktop app
    installs with it too), otherwise the venv's own pip."""
    uv = shutil.which("uv")
    args = sum([["-r", str(f)] for f in files], [])
    if uv:
        return run([uv, "pip", "install", "--python", sys.executable] + args)
    return run([sys.executable, "-m", "pip", "install"] + args)


def requirements_subset(be):
    """requirements.txt minus what this service never loads: ray and the gradio UI, and off a CUDA machine also the
    Linux CUDA runtime pins (torch brings them as its own dependencies).

    The full lockfile is a dump of two environments and no longer resolves as a whole (ray wants click<8.3 while it
    is pinned at 8.3.1; gradio_pdf wants pillow<12 while it is pinned at 12.1.1), whereas this subset is what the
    desktop build generates, ships and installs with the same resolver: it is the one that is known to solve.
    """
    skip = ("ray==", "gradio") if be == "cuda" else ("nvidia-", "cuda", "cupy", "triton", "ray==", "gradio")
    committed = ROOT / "requirements-desktop.txt"
    if skip[0] == "nvidia-" and committed.is_file():       # exactly this filter, written by desktop/build.sh
        return committed
    keep = [ln.strip() for ln in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith(skip)]
    fd, tmp = tempfile.mkstemp(prefix="requirements-subset-", suffix=".txt", text=True)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(keep) + "\n")
    return Path(tmp)


def subset_note(be):
    """What the subset above leaves out, said the way a person reads it once."""
    return ("without ray, the gradio UI and the CUDA runtime pins - torch brings those as its own dependencies"
            if be != "cuda" else "without ray and the gradio UI, which this service never loads")


def step_packages(be, update, skip):
    step(2, "packages")
    api_req, main_req = ROOT / "api" / "requirements.txt", ROOT / "requirements.txt"
    missing = missing_packages()
    # requirements.txt is a pinned lockfile, so "everything imports" is the whole check. After a git pull (--update)
    # the pins themselves may have moved while the old set still imported: the digest of both files says whether that
    # install has to run again.
    digest = hashlib.sha256(b"".join(p.read_bytes() for p in (api_req, main_req) if p.is_file())).hexdigest()[:16]
    if missing:
        say(f"  missing: {', '.join(missing)}")
    elif skip:
        warn("--skip-deps: nothing is installed, only the import check runs")
        return
    elif update and done("requirements", digest):
        ok("requirements did not change since the last install - the import check is enough")
        return
    elif update:
        say("  --update: the new code has other pins, installing them ...")
    else:
        ok(f"all {len(CORE_IMPORTS)} core packages import - nothing to install")
        return
    if skip:
        warn("--skip-deps: the ones above stay missing")
    else:
        files = [p for p in (api_req, main_req) if p.is_file()]
        for req in (api_req, main_req):
            if not req.is_file():
                warn(f"{req} is not here - skipped (an incomplete checkout?)")
        if install(files) != 0:
            # Two tries, and the second one explained out loud: the full lockfile first, because it is the
            # environment the README pins and the Docker image has; the subset second, because it is the same pins
            # without what makes the resolver give up.
            warn("requirements.txt does not resolve as a whole - its own pins contradict each other "
                 "(ray wants click<8.3, gradio_pdf wants pillow<12); trying the same pins without the extras this "
                 "service never loads ...")
            subset = requirements_subset(be)
            files = [api_req, subset]
            if install(files) != 0:
                fail("neither the full lockfile nor that subset installs",
                     f"by hand: {sys.executable} -m pip install -r api/requirements.txt -r requirements.txt")
            ok("installed the subset " + subset_note(be))
        for p in files:                       # a generated subset lives in /tmp: do not leave it behind
            if p not in (api_req, main_req, ROOT / "requirements-desktop.txt"):
                try:
                    os.unlink(p)
                except OSError:
                    pass
        mark("requirements", digest)
    missing = missing_packages()
    if missing:
        fail("these packages still cannot be imported: " + ", ".join(missing),
             f"{sys.executable} -m pip install " + " ".join(missing))
    ok(f"import check passed ({', '.join(m for m, _ in CORE_IMPORTS)})")


# ------------------------------------------------------------------------------------------------ step 3
def model_ready(path):
    """The weights and the config: enough for transformers to load the model out of that folder."""
    try:
        return path.is_dir() and (path / "config.json").is_file() and any(path.glob("*.safetensors"))
    except OSError:
        return False


def download_model(dest):
    """hf download inside this venv (huggingface_hub comes from requirements.txt). HF_ENDPOINT is kept, so a mirror
    is used when the shell asks for one; the offline marks are dropped for this call."""
    env = {k: v for k, v in os.environ.items() if k not in ("TRANSFORMERS_OFFLINE", "HF_HUB_OFFLINE")}
    say(f"  downloading {MODEL_REPO} into {dest} ... (~18 GB: four safetensors shards)")
    code = ("import sys\nfrom huggingface_hub import snapshot_download\n"
            f"try:\n    snapshot_download(repo_id={MODEL_REPO!r}, local_dir={str(dest)!r})\n"
            "except Exception as e:\n    print('  the hub said:', e)\n    sys.exit(1)")
    return subprocess.call([sys.executable, "-c", code], cwd=str(ROOT), env=env) == 0


def step_model(path, a):
    step(3, "the model")
    if os.environ.get("POPO_INFERENCE_BACKEND") == "vllm":
        ok("vllm: a server elsewhere runs the model, so no weights are needed here "
           "(post_processing/model_utils.py holds its url and key)")
        return
    if model_ready(path):
        gb = sum(f.stat().st_size for f in path.glob("*.safetensors")) / 1024 ** 3
        ok(f"{path.name}: {gb:.1f} GiB of weights at {path}")
        return
    say(f"  {path} does not hold the post-processing model yet.")
    if path.is_dir() and any(path.iterdir()):
        warn("the folder is there but incomplete - the download below only fetches what is missing")
    if a.no_download:
        warn("--no-download: the API starts, but every task fails until the model is there")
        return
    # ~18 GB is not something a run nobody can answer starts by itself: with --yes that was the order, without a
    # terminal at all the hint is enough.
    if ask(f"Download {MODEL_REPO} now? (~18 GB; a part downloaded before is resumed)", a.yes) is not True:
        warn(f"skipped: get it later with  hf download {MODEL_REPO} --local-dir {path}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    # Two tries, both said out loud. A mirror is set on machines the hub itself cannot reach - and the same mirror
    # happily answers a version call while its file CDN stays unreachable, which is exactly the failure seen here.
    # So the hub without the mirror is the second try, not a guess the reader has to make at 2 a.m.
    mirror = os.environ.get("HF_ENDPOINT")
    if not (download_model(path) and model_ready(path)):
        if not mirror:
            fail("the download did not finish",
                 "check the network and run ./setup.sh again: what is already downloaded is kept")
        warn(f"{mirror} would not deliver the files - trying {MODEL_REPO} from huggingface.co instead")
        os.environ.pop("HF_ENDPOINT", None)
        if not (download_model(path) and model_ready(path)):
            fail("the download did not finish", f"both {mirror} and huggingface.co failed; "
                 f"check the network (a proxy needs HTTP(S)_PROXY visible to this shell) and run ./setup.sh again: "
                 f"what is already downloaded is kept")
    ok(f"model at {path}")


# ------------------------------------------------------------------------------------------------ step 4
def step_settings(be, gpu=None):
    """The environment the API and its worker run with. Every value keeps what the shell already set, so
    POPO_CHUNK_SIZE=2 ./setup.sh still overrides whatever is below."""
    step(4, "settings")
    set_default("POPO_API_HOST", "0.0.0.0")               # the service is a local one; --host 127.0.0.1 closes it
    set_default("POPO_API_PORT", API_PORT)
    set_default("PYTHONUNBUFFERED", "1")                  # a Ctrl+C must not leave the log in a buffer
    set_default("PYTHONDONTWRITEBYTECODE", "1")           # a checkout that is updated in place must not keep old .pyc

    # One place for the tuning per backend: the same numbers as the desktop app (src-tauri/src/services.rs), which
    # is what scripts/start_popo_local.sh hands over to this file.
    if be == "cuda":
        gpu_note(gpu)                                       # which card the worker will be told to use
        set_default("POPO_CHUNK_SIZE", 50)                # the throughput a data-center GPU wants
        set_default("POPO_QUANTIZATION", "none")          # its memory is big enough for the full weights
    elif be == "mps":
        set_default("POPO_CHUNK_SIZE", 8)                 # the unified memory is shared with the whole machine
        set_default("POPO_QUANTIZATION", "8bit")
        # The MPS allocator never hands a pool back in-process (pytorch/pytorch#145374): the worker recycles itself
        # when the pool grows, and these keep it inside the zone where macOS neither swaps nor throttles the GPU.
        set_default("PYTORCH_MPS_HIGH_WATERMARK_RATIO", "0.9")
        set_default("PYTORCH_MPS_LOW_WATERMARK_RATIO", "0.3")
        set_default("PYTORCH_ENABLE_MPS_FALLBACK", "1")
        set_default("POPO_MPS_EFFICIENT_RATIO", "0.85")
    else:
        set_default("POPO_CHUNK_SIZE", 5)
        set_default("POPO_QUANTIZATION", "8bit")
    set_default("POPO_MAX_NEW_TOKENS", 2048)
    set_default("POPO_JPEG_QUALITY", "85")

    # A model that is on disk needs no hub: without this a start can wait on a network a firewall never answers.
    if model_ready(Path(os.environ["POPO_MODEL_PATH"])):
        set_default("TRANSFORMERS_OFFLINE", "1")

    try:
        (ROOT / "data").mkdir(parents=True, exist_ok=True)
        (ROOT / "outputs").mkdir(parents=True, exist_ok=True)
    except OSError as e:
        warn(f"could not make the working folders: {e}")
    say(f"  model:   {os.environ['POPO_MODEL_PATH']}")
    say(f"  queue:   {os.environ['POPO_SQLITE_PATH']}")
    say(f"  listen:  {os.environ['POPO_API_HOST']}:{os.environ['POPO_API_PORT']}")
    say(f"  inference: {os.environ['POPO_INFERENCE_BACKEND']}, {os.environ['POPO_CHUNK_SIZE']} pages per chunk, "
        f"{os.environ['POPO_QUANTIZATION']}")
    idle = os.environ.get("POPO_MODEL_IDLE_RELEASE_SECONDS", MODEL_IDLE_DEFAULT)
    say("  model:   " + ("stays loaded on the GPU" if idle == "0"
                         else f"loaded on demand, the GPU goes back to the OS after {idle}s idle"))


# ------------------------------------------------------------------------------------------------ step 5
def spawn(mod, label):
    """A member of the service as its own process: python -m api.main / api.services.worker, the two entry points the
    desktop app uses as well."""
    say(f"  $ {sys.executable} -m {mod}   ({label})")
    return subprocess.Popen([sys.executable, "-m", mod], cwd=str(ROOT), env=os.environ.copy())


def wait(procs):
    """Run until the service ends. Ctrl+C reaches every one of them (they are in this process group), and so does a
    server that dies on its own: a worker with no API, or an API with no worker, would only sit on the queue."""
    try:
        while all(p.poll() is None for p in procs):
            time.sleep(0.5)
        say("\n  a process of the service ended - stopping the rest")
    except KeyboardInterrupt:
        say("\n  stopping ...")
    code = max([p.poll() for p in procs if p.poll() is not None] or [0])
    for p in procs:
        if p.poll() is None:
            p.terminate()
    for p in procs:
        try:
            p.wait(timeout=15)
        except subprocess.TimeoutExpired:
            p.kill()
    say("  stopped.")
    return code


def spawn_detached(mod, label, log):
    """spawn() without a parent terminal: the SSH session that ran ./update.sh must not take the service down
    when it ends. The console output goes to the log file instead."""
    say(f"  $ {sys.executable} -m {mod}   ({label}, detached)")
    if sys.platform == "win32":
        return subprocess.Popen([sys.executable, "-m", mod], cwd=str(ROOT), env=os.environ.copy(),
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                creationflags=0x00000008)     # DETACHED_PROCESS
    return subprocess.Popen([sys.executable, "-m", mod], cwd=str(ROOT), env=os.environ.copy(),
                            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                            start_new_session=True)


def start_detached(want):
    """Bring the service up detached - --background and ./update.sh's restart share this: the terminal that
    asked for it is usually SSH and must not become the parent. ``want`` is "api" (the API, with its own
    spawned worker), "worker" (a standalone one) or "both" (--all: the API spawns none, the worker is its own
    process)."""
    log_dir = ROOT / "logs"
    log_dir.mkdir(exist_ok=True)
    with open(log_dir / "service.log", "ab") as log:
        procs = []
        if want in ("api", "both"):
            if want == "both":
                os.environ["POPO_API_SPAWN_WORKER"] = "0"        # two workers would each load the model
            procs.append(spawn_detached("api.main", "the API and its worker" if want == "api" else "the API", log))
        if want in ("worker", "both"):
            procs.append(spawn_detached("api.services.worker", "the worker", log))
        deadline = time.time() + 5                    # a service that dies at once (a bad import of the new code
        while time.time() < deadline and all(p.poll() is None for p in procs):
            time.sleep(0.5)                           # say so here, not three SSH hops later)
        if any(p.poll() is not None for p in procs):
            fail("the service died at once",
                 f"the reason is in {log_dir / 'service.log'}; ./stop.sh sweeps away whatever is left")
    say("  detached: the service runs without this terminal, its output: logs/service.log")
    return 0


def restart_in_background(running):
    """What --update --restart does with a service that was running: bring back what was there - the API
    (which spawns its own worker), or a standalone worker when there was no API. What was not running stays
    stopped; an update never starts a service nobody asked for. A stopped --all comes back as the API with its
    worker: service_pids cannot tell the two shapes apart and this is the safe one."""
    labels = {w for _, w in running}
    rc = start_detached("api" if "the API" in labels else "worker")
    say(f"  running again: {', '.join(w for _, w in running)}")
    if "the API" in labels:
        say(f"      http://127.0.0.1:{os.environ['POPO_API_PORT']}/docs   stop it with ./stop.sh")
    return rc


# ------------------------------------------------------------------------------------------- stopping
SERVICE_MODULES = [("api.main", "the API"), ("api.services.worker", "the worker")]


def _cwd_of(pid):
    """The working directory of a pid, or None when this OS does not say."""
    link = Path(f"/proc/{pid}/cwd")
    if link.is_dir():
        try:
            return link.resolve()
        except OSError:
            return None
    if sys.platform != "win32":                   # macOS has no /proc; lsof knows, when it is installed
        try:
            out = subprocess.run(["lsof", "-a", "-d", "cwd", "-p", str(pid), "-Fn"],
                                 capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.TimeoutExpired):
            return None
        for line in out.splitlines():
            if line.startswith("n/"):
                return Path(line[1:]).resolve()
    return None


def _processes():
    """Every process this machine shows as ``[(pid, argv, executable)]``.

    /proc on Linux (one read per pid, no fork); one PowerShell call on Windows, where wmic is gone from recent
    builds; ``ps`` everywhere else, because forking once beats walking a directory of a few hundred pids.
    """
    if sys.platform == "win32":
        script = ("Get-CimInstance -ClassName Win32_Process | ForEach-Object "
                  "{ '{0}|{1}|{2}' -f $_.ProcessId, $_.ExecutablePath, $_.CommandLine }")
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-Command", script],
                                 capture_output=True, text=True, timeout=30).stdout
        except (OSError, subprocess.TimeoutExpired):
            return []
        rows = []
        for line in out.splitlines():
            parts = line.split("|", 2)
            if len(parts) == 3 and parts[0].strip().isdigit():
                rows.append((int(parts[0]), parts[2].split(), Path(parts[1])))
        return rows
    proc = Path("/proc")
    if proc.is_dir():
        rows = []
        for entry in proc.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                argv = (entry / "cmdline").read_bytes().split(b"\0")
            except OSError:
                continue
            argv = [a.decode("utf-8", "replace") for a in argv if a]
            if argv:
                rows.append((int(entry.name), argv, Path(argv[0])))
        return rows
    try:
        out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    rows = []
    for line in out.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[0].isdigit():
            argv = parts[1].split()
            rows.append((int(parts[0]), argv, Path(argv[0]) if argv else Path()))
    return rows


def service_pids():
    """The processes of the service THIS checkout started, as ``[(pid, what)]``, API first.

    Two things make a process one of ours: it runs ``-m api.main`` / ``-m api.services.worker``, and it runs it from
    this checkout - either the interpreter is the .venv in this folder or the process works in this folder (someone
    who ran ``python -m api.main`` by hand). Both conditions matter: this machine runs other services out of other
    checkouts, and a stop script that swept them away would be a hostile piece of software.
    """
    ours = []
    for pid, argv, exe in _processes():
        if len(argv) < 3 or argv[1] != "-m":
            continue
        what = next((w for mod, w in SERVICE_MODULES if argv[2] == mod), None)
        if what is None or pid == os.getpid():
            continue
        from_here = str(exe).startswith(str(ROOT)) or _cwd_of(pid) == ROOT
        if from_here:
            ours.append((pid, what))
    order = [w for _, w in SERVICE_MODULES]
    return sorted(ours, key=lambda pw: order.index(pw[1]))


def stop_service(grace=15, announce=True):
    """Stop this checkout's service. Nothing running is not an error: a stop that fails for a quiet machine teaches
    people to add ``|| true`` to it, which then hides the times it mattered."""
    pids = service_pids()
    if not pids:
        say("  nothing of this service is running.")
        return 0
    for pid, what in pids:
        say(f"  stopping {what} (pid {pid})" + (" - it takes the worker it spawned with it" if what == "the API" else ""))
        try:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True)
            else:
                os.kill(pid, signal.SIGTERM)
        except OSError as e:
            warn(f"pid {pid} would not take the signal: {e}")
    # The API's own shutdown terminates its worker (api/services/worker_supervisor.py), so the pair usually leaves
    # together; what is still there after the grace is a worker nobody owns anymore and gets asked harder.
    deadline = time.time() + grace
    left = {pid for pid, _ in pids}
    while left and time.time() < deadline:
        time.sleep(0.5)
        left = {pid for pid in left if _alive(pid)}
    for pid in sorted(left):
        warn(f"pid {pid} is still there after {grace}s - sending the forced stop")
        try:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
            else:
                os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    say(f"  stopped: {', '.join(w for _, w in pids)}.")
    if announce:                                        # a restart says this itself, one line later
        say("  start it again with ./setup.sh")
    return 0


def _alive(pid):
    if sys.platform == "win32":
        return any(pid == p for p, _, _ in _processes())
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:                        # someone else's pid: not ours to wait for
        return False
    return True


def refuse_double_start(running, worker_only=False):
    """A second start of this checkout is the silent failure free_port was made for: it would answer on the next
    free port while the first service keeps working - two model loads and two workers on one queue. The one
    documented combination stays open: a standalone worker next to an API that spawns none
    (POPO_API_SPAWN_WORKER=0) - then the API is running but no worker is, and --worker is what fits."""
    if running and not (worker_only and not any(w == "the worker" for _, w in running)):
        fail("the service of this checkout is already running: "
             + ", ".join(f"{w} pid {pid}" for pid, w in running),
             "./stop.sh stops it (Ctrl+C in the terminal that started it does the same); a second service of "
             "its own wants a second checkout")


# --------------------------------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(prog="./setup.sh", description=__doc__, epilog=ENV_HELP,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, help=f"the API's port (default: {API_PORT}, then the first free up to "
                                             f"+{PORT_SCAN_SPAN})")
    ap.add_argument("--host", help="where the API listens: 127.0.0.1 this machine only, 0.0.0.0 every interface "
                                   "(default; there is no auth, so anyone on the network can use it)")
    ap.add_argument("--model-path", help=f"the model folder (default: {MODEL_DIR.relative_to(ROOT)})")
    ap.add_argument("--db", help=f"the SQLite task queue (default: {DB_PATH.relative_to(ROOT)})")
    ap.add_argument("--backend", choices=["transformers", "vllm"], default=None,
                    help="vllm: a server elsewhere runs the model, no local weights needed (default: transformers)")
    ap.add_argument("--model-idle", type=int, metavar="SECONDS", default=None,
                    help="the on-demand model window: the weights load with the first task and the GPU goes back to "
                         f"the OS after this many idle seconds (default: {MODEL_IDLE_DEFAULT}; 0 keeps them loaded "
                         "once loaded, which is what a machine nothing else wants the GPU on wants)")
    ap.add_argument("--gpu", help="which NVIDIA card the local inference gets (default: with more than one card "
                                  "here, the second one - card 0 is what a process that says nothing gets); sets "
                                  "CUDA_VISIBLE_DEVICES for the API and its worker")
    ap.add_argument("--update", action="store_true",
                    help="what ./update.sh runs: check the packages and the model of the new code, start nothing")
    ap.add_argument("--restart", action="store_true",
                    help="with --update (what ./update.sh runs now): a service that was running is stopped and "
                         "started again in the background with the new code; nothing running is nothing started")
    ap.add_argument("--check", action="store_true", help="only say what this machine has; install and start nothing")
    ap.add_argument("--no-start", action="store_true", help="install everything, start nothing")
    ap.add_argument("--background", action="store_true",
                    help="start detached: the service runs without this terminal, its output goes to "
                         "logs/service.log and ./stop.sh stops it")
    ap.add_argument("--skip-deps", action="store_true", help="install nothing, only check the imports")
    ap.add_argument("--no-download", action="store_true", help="never download the model, only check it")
    ap.add_argument("--yes", action="store_true", help="accept the recommended answers")
    ap.add_argument("--worker", action="store_true", help="only the inference worker, no HTTP server")
    ap.add_argument("--all", action="store_true", help="the API plus a standalone worker (the API spawns none)")
    ap.add_argument("--stop", action="store_true", help="what ./stop.sh runs: stop the service started from this "
                                                       "checkout (the API, then any worker still waiting for it)")
    a = ap.parse_args()
    if a.stop:
        return stop_service()
    if a.worker and a.all:
        fail("--worker and --all mean different things: pick one")
    if a.restart and not a.update:
        fail("--restart goes with --update (./update.sh passes both): without new code there is nothing to restart "
             "over - ./stop.sh && ./setup.sh does that on its own")
    if a.background and (a.update or a.check or a.no_start):
        fail("--background starts the service detached; --update, --check and --no-start start nothing - "
             "drop one of them")

    say("MinerU-Popo - the post-processing service")
    be = step_machine()
    # An option said twice (in the shell and on the command line) means the command line: pushed into the
    # environment here, step 3 and step 4 only have to look at one place. The paths and the backend are set before
    # step 3 because a vllm deployment needs no model files here at all.
    for key, value in [("POPO_MODEL_PATH", a.model_path), ("POPO_SQLITE_PATH", a.db),
                       ("POPO_API_HOST", a.host), ("POPO_API_PORT", a.port),
                       ("POPO_INFERENCE_BACKEND", a.backend),
                       ("POPO_MODEL_IDLE_RELEASE_SECONDS", a.model_idle)]:
        if value is not None:                      # --model-idle 0 is a word, not the absence of one
            os.environ[key] = str(value)
    set_default("POPO_MODEL_PATH", str(MODEL_DIR))
    set_default("POPO_SQLITE_PATH", str(DB_PATH))
    set_default("POPO_INFERENCE_BACKEND", "transformers")
    set_default("POPO_MODEL_IDLE_RELEASE_SECONDS", MODEL_IDLE_DEFAULT)

    if a.check:                                           # nothing installed, nothing started
        step(2, "packages")
        missing = missing_packages()
        if missing:
            warn("not installed: " + ", ".join(missing) + "  (./setup.sh installs them)")
        else:
            ok(f"all {len(CORE_IMPORTS)} core packages import")
        step(3, "the model")
        if model_ready(Path(os.environ["POPO_MODEL_PATH"])):
            ok(os.environ["POPO_MODEL_PATH"])
        else:
            warn(f"{os.environ['POPO_MODEL_PATH']} has no model  (hf download {MODEL_REPO})")
        if be == "cuda":
            gpu_note(a.gpu)                                 # the card a real start would take
        say("\nNothing was installed and nothing was started (--check).")
        return 0

    step_packages(be, a.update, a.skip_deps)
    # Only now can torch be trusted: a driver older than this torch build must not leave the CUDA tuning (50 pages at
    # a time, no quantization) in place for a run that will happen on the CPU.
    if be == "cuda" and not cuda_works():
        warn("torch cannot use the NVIDIA card after all - the memory settings below are the CPU ones")
        be = "cpu"
    step_model(Path(os.environ["POPO_MODEL_PATH"]), a)
    step_settings(be, a.gpu)

    if a.update:
        say()
        say("Updated. The model, the queue and the documents already processed were not touched.")
        running = service_pids()
        if a.restart:
            if running:
                # The running process runs the code it was started with - so stop it, and bring it back detached
                # with what is on disk now. Detached because the terminal that ran ./update.sh is usually SSH.
                say(f"  a service of this checkout is running ({', '.join(w for _, w in running)}) - stopping it"
                    f" and")
                say("  starting it again in the background with the new code ...")
                stop_service(announce=False)
                return restart_in_background(running)
            say("  nothing was running, so nothing is started:  ./setup.sh  starts the API")
            return 0
        if running:
            # The running process runs the code it was started with, not what is on disk now. Saying this is the
            # point: an update that leaves the old server answering quietly is the kind of silence nobody wants.
            say(f"  a service of this checkout is running ({', '.join(w for _, w in running)}) - it runs the code it "
                f"was started with,")
            say("      not what is on disk now:  ./stop.sh && ./setup.sh     to pick the new code up")
        else:
            say("  Start the API with:  ./setup.sh")
        return 0
    if a.no_start:
        say()
        say("Installed. Start the API with:  ./setup.sh")
        return 0

    step(5, "start")
    refuse_double_start(service_pids(), a.worker)
    host, wanted = os.environ["POPO_API_HOST"], int(os.environ["POPO_API_PORT"])
    port = free_port(host, wanted)
    if port is None:
        fail(f"ports {wanted}-{wanted + PORT_SCAN_SPAN} are all busy",
             f"stop the other service, or take one that is free: ./setup.sh --port {wanted + PORT_SCAN_SPAN + 1}")
    if port != wanted:
        warn(f"port :{wanted} is busy - the API takes :{port}")
    os.environ["POPO_API_PORT"] = str(port)

    if os.environ["POPO_INFERENCE_BACKEND"] == "vllm":
        ok("the model runs on the vllm server of the configuration")
    elif model_ready(Path(os.environ["POPO_MODEL_PATH"])):
        ok("the model loads on the first task and stays loaded")
    else:
        warn(f"no model yet: /health answers but every task fails until ./setup.sh has downloaded {MODEL_REPO}")

    say()
    ip = lan_ip() if host not in ("127.0.0.1", "localhost") else None
    if ip:
        say(f"  This PC:   http://127.0.0.1:{port}/docs   (the OpenAPI page; /health is the quickest check)")
        say(f"  Network:   http://{ip}:{port}  on {host} - no auth: anyone who can reach this port uses the service "
            f"and reads both monitor pages")
    else:
        say(f"  API:       http://127.0.0.1:{port}/docs   (the OpenAPI page; /health is the quickest check)")
    say(f"  Queue:     {os.environ['POPO_SQLITE_PATH']}")
    if os.environ.get("CUDA_VISIBLE_DEVICES"):
        say(f"  GPU:       CUDA_VISIBLE_DEVICES={os.environ['CUDA_VISIBLE_DEVICES']} "
            f"(the other cards stay free; --gpu 0 for the first card)")
    off = "" if os.environ.get("POPO_API_MONITOR", "1") != "0" \
        else "   (POPO_API_MONITOR=0 was in the environment: the request page says so and keeps nothing)"
    say(f"  Monitors:  http://127.0.0.1:{port}/monitor (queue and worker) · "
        f"http://127.0.0.1:{port}/api-monitor (requests, on by default){off}")
    say("  Frontend:  " + (f"http://127.0.0.1:{port}/ (web/dist is served by the API itself)"
                           if (ROOT / "web" / "dist" / "index.html").is_file()
                           else "not built (cd web && npm install && npm run build, then start again)"))
    say("  Next time: just ./setup.sh - Ctrl+C stops it, ./stop.sh stops a background one, ./update.sh pulls the newest code")
    say()

    if a.background:
        return start_detached("both" if a.all else ("worker" if a.worker else "api"))
    if a.all:
        # This mode owns the worker process, so the API must not spawn a second one: two workers would each load the
        # model and fight over the GPU (api/services/worker_supervisor.py).
        os.environ["POPO_API_SPAWN_WORKER"] = "0"
        say(f"  the API on :{port} and one worker of its own - Ctrl+C stops both")
        return wait([spawn("api.services.worker", "the worker"), spawn("api.main", "the API")])
    if a.worker:
        say("  only the worker: run the API next to it with  POPO_API_SPAWN_WORKER=0 ./setup.sh")
        return wait([spawn("api.services.worker", "the worker")])
    return wait([spawn("api.main", "the API and its worker")])


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        say("\nstopped.")
        sys.exit(1)
