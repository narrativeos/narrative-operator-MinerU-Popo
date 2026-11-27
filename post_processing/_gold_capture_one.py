"""One-off: inference re-run + gold capture for one TraceView project.

Usage: _gold_capture_one.py <pid8> <case_id>
Reuses the production path (normalize_ocr_output + run_inference_with_path),
then capture_case as a candidate. Prints metrics; logs to /tmp/gold_cap/<pid>.log
"""

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / "post_processing"), str(ROOT / "api"), str(ROOT / "data_engine")):
    if p not in sys.path:
        sys.path.insert(0, p)

pid8, case_id = sys.argv[1], sys.argv[2]
idx = json.load(open(os.path.expanduser("~/.TraceView/store-index.json")))
proj = next(p for p in idx["Projects"] if p["ProjectId"][:8] == pid8)
proj_path = Path(proj["ProjectPath"])
pdf_path = proj["PdfPath"]
assert os.path.isfile(pdf_path), pdf_path

# pick the mineru output dir that carries middle_json.json + images
mineru_root = proj_path / "mineru"
cand = [d for d in mineru_root.iterdir() if d.is_dir() and (d / "middle_json.json").exists()]
assert cand, f"no mineru output with middle_json under {mineru_root}"
extract_dir = cand[0]
print(f"[cap] extract_dir={extract_dir}", flush=True)

work = Path("/tmp/gold_cap") / pid8
(work / "normalized").mkdir(parents=True, exist_ok=True)

from api.services.normalize import normalize_ocr_output
pages = normalize_ocr_output("mineru", str(extract_dir), str(work / "normalized"), pid8)
print(f"[cap] normalized pages={len(pages)}", flush=True)

from api.services.infer import run_inference_with_path
elements, inferred_path = run_inference_with_path(
    pid8, pages, str(work / "inferred"), pdf_path=pdf_path,
    progress_callback=lambda phase, msg: print(f"[infer] {phase}: {msg}", flush=True),
)
print(f"[cap] inferred_path={inferred_path}", flush=True)

from toc_eval.capture import capture_case
result = capture_case(Path(inferred_path), case_id, origin="capture", doc_id=pid8)
print(f"[cap] captured: {result}", flush=True)

from toc_eval.score import score_case
gold = ROOT / "gold" / case_id
m = score_case(gold)
print(f"[score] eds={m['eds']} cov={m['coverage']} lev={m['level_accuracy']} "
      f"jump={m['level_jump_violations']} titles={len(m['produced_titles'])}", flush=True)
print("[cap] DONE", flush=True)
