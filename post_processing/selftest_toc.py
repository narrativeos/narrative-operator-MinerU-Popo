#!/usr/bin/env python3
"""Integration test: full pipeline from label_normalization through TOC linking.

.. deprecated::
    This selftest targets legacy MinerU artifacts (``*_content_list.json``
    / ``*_middle.json``) and ``inference._find_content_list``, all removed
    with the MinerU 4.x (docvortex middle_json.json) switch.  It will fail
    on MinerU 4.x outputs.  Kept for reference only — do not run.

Usage:
    .venv/bin/python3 post_processing/selftest_toc.py
"""

import json, os, sys, tempfile, re
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

PASS = 0; FAIL = 0
def check(name, condition, detail=""):
    global PASS, FAIL
    if condition: PASS += 1; print(f"  {'✓' if condition else '✗'} {name}")
    else: FAIL += 1; print(f"  ✗ {name}  {detail}")

# ── Config ────────────────────────────────────────────────────
INPUT_DIR = os.path.expanduser(
    "~/.TraceView/978-7-111-74324-8_1-1_2/mineru"
)
DOC_ID = "978-7-111-74324-8_1-1_2"

print("=" * 60)
print("  Integration Test: TOC Pipeline")
print("=" * 60)

# ── 1. Label Normalization ────────────────────────────────────
print("\n1. Label Normalization")
from post_processing.label_normalization import main as norm_main

with tempfile.TemporaryDirectory() as tmpdir:
    out_dir = os.path.join(tmpdir, "norm")
    sys.argv = ["x", "--model", "mineru", "--input-dir", INPUT_DIR,
                "--doc-id", DOC_ID, "--output-dir", out_dir,
                "--format", "post-processing"]
    try: norm_main()
    except SystemExit: pass

    nf = list(Path(out_dir).glob("mineru/*.json"))[0]
    with open(nf) as f:
        norm = json.load(f)
    pages_data = norm.get("pages", {})
    check("Pages loaded", len(pages_data) > 0, f"{len(pages_data)} pages")

    blocks = []; idx = 1
    for pn, pbs in sorted(pages_data.items(), key=lambda x: int(x[0])):
        for b in pbs:
            b["page"] = int(pn); b["id"] = idx; idx += 1
            if b.get("type") == "title" and b.get("title_level") is not None:
                b["level"] = b["title_level"]
            else: b.setdefault("level", -1)
            b.setdefault("contd", -1); b.setdefault("image", -1)
            blocks.append(b)
    check("Blocks flattened", len(blocks) > 1000, f"{len(blocks)}")

    cl_path = os.path.join(INPUT_DIR, DOC_ID, "hybrid_auto",
                           DOC_ID + "_content_list.json")
    cl_blocks = []
    with open(cl_path) as f:
        cl_data = json.load(f)
    for i, item in enumerate(cl_data):
        if not isinstance(item, dict): continue
        p = item.get("page_idx", 0) + 1
        bb = item.get("bbox", [0, 0, 0, 0])
        cl_blocks.append(dict(
            id=i, type=str(item.get("type", "text")),
            content=str(item.get("text", "")),
            page=p, bbox=[v / 1000 for v in bb],
            contd=-1, level=item.get("text_level") or -1, image=-1,
        ))
    check("content_list.json", len(cl_blocks) > 1000, f"{len(cl_blocks)}")

    # ── 2. TOC Detection ────────────────────────────────────
    print("\n2. TOC Page Detection")
    from post_processing.page_type_detect import *

    toc_ranges = detect_toc_pages(cl_blocks)
    check("TOC detected", len(toc_ranges) >= 1)
    if toc_ranges:
        r = toc_ranges[0]
        check("TOC start page", r.start_page == 12, f"got {r.start_page}")
        check("TOC end page", r.end_page == 22, f"got {r.end_page}")
        check("TOC type", r.toc_type == "full", f"got {r.toc_type}")
    check("Empty input", detect_toc_pages([]) == [])
    check("Non-TOC page", detect_toc_pages([
        {"id": 0, "type": "text", "content": "hello", "page": 1, "bbox": [0,0,1,1]}
    ]) == [])

    # ── 3. Page Types ───────────────────────────────────────
    print("\n3. Page Type Classification")
    page_types = detect_page_types(blocks, toc_ranges)
    annotate_blocks_with_page_type(blocks, page_types)
    annotate_blocks_with_page_type(cl_blocks, page_types)

    gt = {1: PAGE_TYPE_COVER, 5: PAGE_TYPE_COPYRIGHT,
          6: PAGE_TYPE_PREFACE, 12: PAGE_TYPE_TOC,
          21: PAGE_TYPE_TOC, 23: PAGE_TYPE_BODY, 100: PAGE_TYPE_BODY}
    for p, expected in gt.items():
        got = page_types.get(p, "?")
        check(f"Page {p} = {expected}", got == expected, f"got {got}")

    non_body = {str(k): v for k, v in sorted(page_types.items())
                if v != PAGE_TYPE_BODY}
    check("Non-body count", 10 <= len(non_body) <= 50, f"got {len(non_body)}")
    check("page_types excludes body",
          not any(v == PAGE_TYPE_BODY for v in non_body.values()))

    # ── 4. TOC Entries ──────────────────────────────────────
    print("\n4. TOC Entry Extraction")
    entries = extract_toc_entries_from_blocks(cl_blocks)
    check("Entry count", 350 <= len(entries) <= 550, f"got {len(entries)}")

    with_page = sum(1 for e in entries if e["page"] > 0)
    check("Page numbers", with_page / len(entries) > 0.95,
          f"{with_page}/{len(entries)} = {with_page/len(entries)*100:.1f}%")

    garbage = [e for e in entries if len(e["title"].strip()) < 4]
    check("No garbage entries", len(garbage) == 0,
          f"{len(garbage)} found: {[e['title'] for e in garbage[:3]]}")

    must = ["第1篇 液压技术基础",
            "1.1 液压流体力学常用公式", "1.1.1 流体静力学基本方程"]
    titles_set = {e["title"] for e in entries}
    for t in must:
        check(f"Contains '{t[:40]}'", t in titles_set or any(t in ts for ts in titles_set))

    levels = Counter(e["level"] for e in entries)
    # Numbering / spatial produce 1-based depths; text fallback
    # produces 3–7.  Adapt thresholds based on the level source.
    max_level = max(levels.keys()) if levels else 0
    is_1based = any(
        e.get("level_source") in ("spatial", "numbering") for e in entries
    ) or max_level <= 4

    if is_1based and max_level <= 6:
        check("L1 (top)", levels.get(1, 0) >= 1, f"got {levels.get(1, 0)}")
        if max_level >= 2:
            check("L2", levels.get(2, 0) >= 5, f"got {levels.get(2, 0)}")
        if max_level >= 3:
            check("L3", levels.get(3, 0) >= 10, f"got {levels.get(3, 0)}")
        if max_level >= 4:
            check("L4", levels.get(4, 0) >= 10, f"got {levels.get(4, 0)}")
    else:
        # Text-only fallback (original expectations)
        check("L3 (篇)", levels.get(3, 0) >= 1, f"got {levels.get(3, 0)}")
        check("L4 (章)", levels.get(4, 0) >= 10, f"got {levels.get(4, 0)}")
        check("L5 (节)", levels.get(5, 0) >= 30, f"got {levels.get(5, 0)}")
        check("L6 (小节)", levels.get(6, 0) >= 50, f"got {levels.get(6, 0)}")

    # ── 5. TOC-Body Linking ─────────────────────────────────
    print("\n5. TOC-Body Linking")
    os.chdir("post_processing")

    inf_out = dict(blocks=blocks, toc=dict(
        ranges=[dict(start=r.start_page, end=r.end_page, type=r.toc_type)
                for r in toc_ranges],
        entries=entries, page_types=non_body,
    ))
    ti = os.path.join(tmpdir, "inf.json")
    with open(ti, "w") as f:
        json.dump(inf_out, f, ensure_ascii=False)
    tod = os.path.join(tmpdir, "trees")
    ttd = os.path.join(tmpdir, "txt")
    os.makedirs(tod, exist_ok=True); os.makedirs(ttd, exist_ok=True)

    from get_json_tree import construct_json_tree
    construct_json_tree(ti, tod, ttd)
    os.chdir("..")

    rp = os.path.join(tod, "inf.json")
    with open(rp) as f:
        result = json.load(f)

    linked = result["toc"]["entries"]
    lc = sum(1 for e in linked if e.get("linked_body_title"))
    link_rate = lc / len(linked) * 100 if linked else 0
    check("Link rate >= 98%", link_rate >= 98.0,
          f"{lc}/{len(linked)} = {link_rate:.1f}%")

    low_confidence = [e for e in linked
                      if e.get("linked_body_title")
                      and e.get("linked_score", 0) < 0.75]
    check("No low-confidence links", len(low_confidence) == 0,
          f"{len(low_confidence)} found")

    for e in linked[:5]:
        if e.get("linked_body_title"):
            def nt(t): return re.sub(r"\s+", "", t)
            ok = (nt(e["title"])[:8] == nt(e["linked_body_title"])[:8]
                  or nt(e["title"]) in nt(e["linked_body_title"])
                  or nt(e["linked_body_title"]) in nt(e["title"]))
            check(f"Link '{e['title'][:30]}' correct", ok,
                  f"body='{e['linked_body_title'][:30]}'")

    # ── 6. Output Format ────────────────────────────────────
    print("\n6. Output Format")
    check("Has 'tree'", "tree" in result)
    check("Has 'toc'", "toc" in result)
    check("TOC has 'ranges'", "ranges" in result["toc"])
    check("TOC has 'entries'", "entries" in result["toc"])
    check("TOC has 'page_types'", "page_types" in result["toc"])

    # ── 7. Edge Cases ───────────────────────────────────────
    print("\n7. Edge Cases")
    from post_processing.inference import _find_content_list
    result_cl = _find_content_list(DOC_ID)
    check("_find_content_list no crash",
          isinstance(result_cl, (str, type(None))))
    check("_find_content_list with empty",
          isinstance(_find_content_list(""), (str, type(None))))

# ── Summary ───────────────────────────────────────────────────
print(f"\n{'='*60}")
print(f"  RESULTS: {PASS} passed, {FAIL} failed, {PASS+FAIL} total")
print(f"  Rate: {PASS/(PASS+FAIL)*100:.1f}%" if PASS+FAIL > 0 else "")
print("=" * 60)
if FAIL > 0:
    sys.exit(1)
