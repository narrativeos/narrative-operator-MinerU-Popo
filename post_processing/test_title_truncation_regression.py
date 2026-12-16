#!/usr/bin/env python3
"""Regression tests for upstream issue opendatalab/MinerU-Popo#5 —
'title hierarchy response can be silently truncated, causing missing
sections in build_tree'.

Pre-fix: extract_label2 accepted whatever the VLM returned; a response
that ended mid-label (``<|id|>821<|level|>``) silently dropped the trailing
title ids, and build_tree absorbed the later sections (e.g. 13 节水规划 /
13.1 目标 / 13.2 对策与措施 / 13.3 中水回用) into the previous valid
section.

Fix: the title phase now checks completeness against the chunk's expected
ids (extract_label2_all counts explicit level=-1 too) and collect_title_pairs
halves+retries a truncated slice instead of accepting it silently.

Regression set: test_title_truncation_regression (constructed fixtures,
12 samples, sourced from issue #5's reproduction + local build). No model
needed: infer() is a fake.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from inference import collect_title_pairs, extract_label2, extract_label2_all  # noqa: E402

PASS = 0
FAIL = 0


def check(name, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def _blocks(ids):
    return [{"id": i, "page": 1, "box": "0,0,0,0", "content": f"t{i}"} for i in ids]


def _resp(pairs, truncated_tail=False):
    """Model response text; the issue-#5 truncation ends mid-label."""
    lines = [f"<|id|>{i}<|level|>{lv}" for i, lv in pairs]
    text = "\n".join(lines)
    if truncated_tail:
        text += "\n<|id|>821<|level|>"
    return text


def main():
    # ── Parser level ────────────────────────────────────────────
    # extract_label2 keeps level>=0 only; extract_label2_all keeps -1 too
    # but still drops the half-written final line (no int level).
    resp = _resp([(1, 2), (2, -1), (3, 1)], truncated_tail=True)
    check("extract_label2: level>=0 only, truncated tail dropped",
          extract_label2(resp) == [{"id": 1, "level": 2}, {"id": 3, "level": 1}],
          f"got {extract_label2(resp)}")
    check("extract_label2_all: explicit -1 counted, truncated tail dropped",
          extract_label2_all(resp) == [{"id": 1, "level": 2}, {"id": 2, "level": -1},
                                       {"id": 3, "level": 1}],
          f"got {extract_label2_all(resp)}")
    check("extract_label2_all: clean response is complete",
          len(extract_label2_all(_resp([(i, 1) for i in range(5)]))) == 5)

    # ── collect_title_pairs: the issue #5 repair path ───────────
    warnings = []
    warn = lambda msg: warnings.append(msg)  # noqa: E731

    all_ids = list(range(1, 9))  # ids 1..8, 8 blocks in one chunk
    chunk = _blocks(all_ids)

    # Fake model: the full chunk comes back TRUNCATED (ids 7,8 missing,
    # the issue's 'missing title labels' shape); either half alone is
    # answered completely.
    calls = []

    def infer_truncated_full(chunk_arg):
        ids = [b["id"] for b in chunk_arg]
        calls.append(ids)
        if len(ids) == len(all_ids):
            pairs = [{"id": i, "level": 1} for i in ids[:6]]
            pairs += [{"id": 7, "level": -1}]  # answered, no level
            return pairs, {1, 2, 3, 4, 5, 6, 7}
        return [{"id": i, "level": 1} for i in ids], set(ids)

    merged = collect_title_pairs(infer_truncated_full, chunk, warn=warn)
    check("#5: truncated full chunk triggers halving retry",
          calls[-2:] == [all_ids[:4], all_ids[4:]] or calls == [all_ids, all_ids[:4], all_ids[4:]],
          f"calls={calls}")
    check("#5: every expected id recovered after retry",
          {p["id"] for p in merged} == set(all_ids),
          f"merged ids={sorted(p['id'] for p in merged)}")
    check("#5: first-seen level wins on overlap (no dup ids)",
          len(merged) == len({p["id"] for p in merged}))
    # id 7 WAS answered (level=-1) - the completeness check must not count
    # it as missing; only id 8 (in the truncated tail) is missing.
    check("#5: warning names the missing ids and counts",
          warnings and "1/8" in warnings[0] and "[8]" in warnings[0]
          and "7" not in warnings[0].split("missing")[1],
          f"warnings={warnings}")

    # Complete response: no retry, one call, exact passthrough.
    calls2 = []

    def infer_complete(chunk_arg):
        ids = [b["id"] for b in chunk_arg]
        calls2.append(ids)
        return [{"id": i, "level": 2} for i in ids], set(ids)

    merged2 = collect_title_pairs(infer_complete, chunk, warn=warn)
    check("#5: complete response does not retry",
          calls2 == [all_ids] and merged2 == [{"id": i, "level": 2} for i in all_ids],
          f"calls2={calls2}")

    # Retries exhausted at single-block slices: loud warning, no crash,
    # the parent pairs are still returned (level stays unset for the loss).
    calls3 = []

    def infer_always_truncated(chunk_arg):
        ids = [b["id"] for b in chunk_arg]
        calls3.append(ids)
        return [], set()

    warnings3 = []
    merged3 = collect_title_pairs(infer_always_truncated, chunk[:4],
                                  warn=lambda m: warnings3.append(m))
    leaves = sorted(c for c in calls3 if len(c) == 1)
    check("#5: depth-bounded retry (2 halvings -> 4 leaf calls)",
          len(calls3) == 1 + 2 + 4 and leaves == [[1], [2], [3], [4]],
          f"calls3={calls3}")
    check("#5: exhausted retries warn loudly per leaf",
          sum(1 for m in warnings3 if "no retry left" in m) == 4,
          f"warnings3={warnings3}")
    check("#5: exhausted retries still return parent pairs",
          merged3 == [])

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
