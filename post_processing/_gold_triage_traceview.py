"""One-off triage: rank ~/.TraceView books as gold-intake candidates (spec P0/P1).

The store keeps PROCESSED trees (popo_result.json), not the raw inference
product, so this pass is triage only: it flags structurally suspicious TOCs
to pick capture targets. Actual candidates still go through the inference
re-run + capture_case path (docs/weihai-toc-gold-set-intake.md §1-2).
"""

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from toc_eval.score import extract_title_sequence
from toc_standard import numbering_report
from toc_structure import structure_metrics

GOLD_BOOKS = ("山东年鉴2019", "威海市志", "出版学基础正文", "出版学基础教程")

idx = json.load(open(os.path.expanduser("~/.TraceView/store-index.json")))
books: dict[str, dict] = {}
for p in idx["Projects"]:
    name = p["PdfFileName"].strip()
    cur = books.get(name)
    if cur is None or (p.get("CreatedAt") or "") > (cur["CreatedAt"] or ""):
        books[name] = p

rows = []
for name, p in books.items():
    pr = Path(p["ProjectPath"]) / "popo" / "popo_result.json"
    in_gold = any(g in name for g in GOLD_BOOKS)
    if not pr.exists():
        rows.append((name, p["ProjectId"][:8], in_gold, None, "no product"))
        continue
    try:
        d = json.load(open(pr))
        result = d.get("result") or {}
        tree = result.get("tree")
        if d.get("status") != "completed" or not tree:
            rows.append((name, p["ProjectId"][:8], in_gold, None, d.get("status")))
            continue
        seq = extract_title_sequence(tree)
        sm = structure_metrics(seq)
        nr = numbering_report(seq)
        rows.append((name, p["ProjectId"][:8], in_gold, {
            "titles": len(seq),
            "jump": sm["level_jump_violations"],
            "l1": sm["l1_share"],
            "depth": sm["max_depth"],
            "numviol": nr["violations_count"] if "violations_count" in nr else len(nr.get("violations", [])),
            "toc_entries": len((result.get("toc") or {}).get("entries") or []),
        }, "ok"))
    except Exception as e:  # noqa: BLE001
        rows.append((name, p["ProjectId"][:8], in_gold, None, f"err {type(e).__name__}"))


def key(r):
    m = r[3]
    return -(m["jump"] * 3 + m["numviol"]) if m else -1


rows.sort(key=key)
print(f"{len(rows)} unique books")
print(f"{'titles':>6} {'jump':>5} {'l1':>7} {'dep':>4} {'numv':>5} {'toc':>5}  {'gold':4} {'pid':9} name")
for name, pid, in_gold, m, status in rows:
    if m is None:
        print(f"{'-':>6} {'-':>5} {'-':>7} {'-':>4} {'-':>5} {'-':>5}  {'GOLD' if in_gold else '':4} {pid:9} {name[:52]} [{status}]")
    else:
        print(f"{m['titles']:>6} {m['jump']:>5} {m['l1']:>7.3f} {m['depth']:>4} {m['numviol']:>5} {m['toc_entries']:>5}  {'GOLD' if in_gold else '':4} {pid:9} {name[:52]}")
