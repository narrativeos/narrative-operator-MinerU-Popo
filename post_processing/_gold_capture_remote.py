"""R22 gold intake: capture candidates via the remote .100 Popo service.

Flow (docs/toc-self-learning-loop.md §2.2 flywheel):
  zip mineru output -> POST /tasks -> poll -> GET /tasks/<id>/inferred
  -> capture_case(gold/<case_id>).

Usage: python post_processing/_gold_capture_remote.py <pid8> <case_id> [--submit-only]
"""
import json
import sys
import time
import urllib.request
import uuid
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

BASE = "http://192.168.1.100:8412"
STORE = Path.home() / ".TraceView" / "store-index.json"
WORK = Path("/tmp/gold_cap")


def find_project(pid8: str) -> tuple[str, str]:
    idx = json.loads(STORE.read_text())
    best = None
    for p in idx["Projects"]:
        pid = p["ProjectId"]
        if pid.startswith(pid8):
            if best is None or (p.get("CreatedAt") or "") > (best.get("CreatedAt") or ""):
                best = p
    if best is None:
        raise SystemExit(f"no project with pid prefix {pid8}")
    return best["ProjectId"], best["PdfFileName"], best["ProjectPath"]


def mineru_zip(pid32: str, project_path: str, pdf_name: str) -> Path:
    """Prefer the TraceView-made flat submission zip; fall back to rebuilding."""
    md = Path(project_path) / "mineru"
    for cand in sorted(md.glob("*.zip"), key=lambda z: (pid32 not in z.name, z.name)):
        if cand.exists():
            return cand
    for src in md.iterdir():
        if src.is_dir() and (src / "middle_json.json").exists():
            zip_path = WORK / f"{pid32}.zip"
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.write(src / "middle_json.json", "middle_json.json")
                images = src / "images"
                if images.is_dir():
                    for img in sorted(images.iterdir()):
                        if img.is_file():
                            zf.write(img, f"images/{img.name}")
            return zip_path
    raise SystemExit(f"no mineru zip or middle_json under {md}")


def post_multipart(zip_path: Path, model: str, doc_id: str) -> str:
    boundary = "----GoldBoundary" + uuid.uuid4().hex
    fields = [("model", model), ("doc_id", doc_id)]
    with open(zip_path, "rb") as fh:
        file_bytes = fh.read()
    body = b""
    for name, value in fields:
        body += (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n"
        ).encode()
    body += (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"{zip_path.name}\"\r\nContent-Type: application/zip\r\n\r\n"
    ).encode()
    body += file_bytes + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        f"{BASE}/tasks",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read())["task_id"]


def get_json(path: str) -> dict:
    with urllib.request.urlopen(f"{BASE}{path}", timeout=60) as resp:
        return json.loads(resp.read())


def poll(task_id: str, total_pages: int) -> None:
    deadline = time.time() + 5400
    last = ""
    while time.time() < deadline:
        status = get_json(f"/tasks/{task_id}")
        line = f"{status['status']} {status.get('progress', '')}"
        if line != last:
            print(line, flush=True)
            last = line
        if status["status"] in ("completed", "failed"):
            if status["status"] == "failed":
                raise SystemExit(f"task failed: {status.get('error')}")
            return
        time.sleep(20)
    raise SystemExit("poll deadline exceeded")


def download_inferred(task_id: str, out: Path) -> None:
    with urllib.request.urlopen(f"{BASE}/tasks/{task_id}/inferred", timeout=300) as resp:
        data = resp.read()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    print(f"inferred saved: {out} ({len(data)} bytes)", flush=True)


def main() -> None:
    pid8, case_id = sys.argv[1], sys.argv[2]
    submit_only = "--submit-only" in sys.argv
    pid32, pdf_name, project_path = find_project(pid8)
    zip_path = mineru_zip(pid32, project_path, pdf_name)
    print(f"{pdf_name}: zip {zip_path} ({zip_path.stat().st_size} bytes)", flush=True)
    task_id = post_multipart(zip_path, "mineru", pid32)
    print(f"submitted {pid8} -> task {task_id}", flush=True)
    if submit_only:
        return
    poll(task_id, 0)
    download_inferred(task_id, WORK / pid8 / "input.json")
    from toc_eval.capture import capture_case

    capture_case(
        input_path=WORK / pid8 / "input.json",
        case_id=case_id,
        origin="capture",
        doc_id=pid32,
    )
    print(f"captured candidate {case_id}", flush=True)


if __name__ == "__main__":
    main()
