#!/usr/bin/env python3
"""Regression tests for adaptive_chunk() — the search window must never
reach back to the current boundary.

Pre-fix (commit 02ac902), with small chunk sizes (4 on MPS / 5 on CPU) the
[target-5, target+5] window started at `current_min` itself; a dense page
(e.g. a TOC page with the most entries) then won the frequency vote, the
boundary stayed put, and the chunking loop spun forever (observed: worker
pegged at 100% CPU for 8 hours on a 329-page document).

The fixed window starts strictly after the current boundary, plus a
belt-and-braces check that the chosen boundary always moves forward.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from inference import adaptive_chunk  # noqa: E402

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


def _items_for(page_item_counts):
    """Build chunking items; page_item_counts is [(page, item_count), ...]."""
    items = []
    for page, count in page_item_counts:
        for i in range(count):
            items.append({"page": page, "id": f"p{page}-{i}"})
    return items


def _old_algorithm_stalls(items, chunk_size, max_iters=10000):
    """Reimplementation of the PRE-FIX window (starts at current_min).

    Returns True when the boundary stops advancing before the last page is
    reached (the infinite loop), False when it terminates.
    """
    pages = [it["page"] for it in items]
    unique_pages = sorted(set(pages))
    current_min = unique_pages[0]
    for _ in range(max_iters):
        if current_min >= unique_pages[-1]:
            return False
        target = current_min + chunk_size
        search_range = range(max(unique_pages[0], target - 5),
                             min(unique_pages[-1], target + 5) + 1)
        freq = {}
        for page in search_range:
            if page in unique_pages:
                freq[page] = pages.count(page)
        if freq:
            boundary = max(freq, key=freq.get)
        else:
            boundary = min((x for x in unique_pages if x > target),
                           default=unique_pages[-1])
        if boundary <= current_min:
            return True  # pre-fix: would spin forever here
        current_min = boundary
    return True


def _assert_chunking(name, items, chunk_size):
    ranges, chunks = zip(*list(adaptive_chunk(items, chunk_size=chunk_size, overlap=1)))
    pages = sorted({it["page"] for it in items})
    check(f"{name}: terminates with at least one chunk",
          len(chunks) > 0, f"chunks={len(chunks)}")
    check(f"{name}: all chunks non-empty",
          all(len(c) > 0 for c in chunks),
          f"empty={[i for i, c in enumerate(chunks) if not c]}")
    uncovered = [p for p in pages
                 if not any(s <= p <= e for s, e in ranges)]
    check(f"{name}: every page covered by some chunk range",
          not uncovered, f"uncovered={uncovered}")
    out_of_range = [r for r in ranges
                    if r[0] < pages[0] or r[1] > pages[-1]]
    check(f"{name}: chunk ranges stay within the document",
          not out_of_range, f"ranges={out_of_range}")
    return ranges, chunks


def main():
    # 1. The regression: dense first page (TOC) + small chunk size.
    dense_first = _items_for([(1, 20)] + [(p, 1) for p in range(2, 11)])
    _assert_chunking("dense-first-page chunk=4", dense_first, 4)

    # 2. Dense page in the middle of the document.
    dense_middle = (_items_for([(p, 1) for p in range(1, 5)])
                   + _items_for([(5, 20)])
                   + _items_for([(p, 1) for p in range(6, 11)]))
    _assert_chunking("dense-middle-page chunk=4", dense_middle, 4)

    # 3. Sparse document: the window finds no page at all (else branch).
    sparse = _items_for([(1, 1), (20, 1), (40, 1), (60, 1)])
    _assert_chunking("sparse-long-doc chunk=5", sparse, 5)

    # 4. Larger chunk size: the window start (target-5) is already past
    #    current_min, so the fix must leave this behavior unchanged.
    dense_first_8 = _items_for([(1, 20)] + [(p, 1) for p in range(2, 13)])
    _assert_chunking("dense-first-page chunk=8", dense_first_8, 8)

    # 5. Single page: the while loop body never runs (current_min == last
    #    page) and the trailing-chunk guard (span > 2) adds nothing, so the
    #    outcome is an empty chunk list — assert we terminate cleanly either
    #    way (no hang, no crash).
    single = _items_for([(7, 3)])
    _pairs = list(adaptive_chunk(single, chunk_size=4, overlap=1))
    ranges, chunks = zip(*_pairs) if _pairs else ([], [])
    check("single-page: terminates cleanly",
          isinstance(ranges, list) and isinstance(chunks, list),
          f"ranges={ranges} chunks={chunks}")

    # 6. Two pages.
    two = _items_for([(1, 2), (2, 1)])
    ranges, chunks = zip(*list(adaptive_chunk(two, chunk_size=4, overlap=1)))
    check("two-page: one chunk covering both pages",
          len(chunks) == 1 and len(ranges) == 1
          and ranges[0][0] == 1 and ranges[0][1] == 2,
          f"ranges={ranges}")

    # 7. Every page equally dense (frequency ties everywhere).
    tied = _items_for([(p, 5) for p in range(1, 11)])
    _assert_chunking("all-pages-tied chunk=4", tied, 4)

    # 8. Negative control: the pre-fix algorithm stalls on scenario 1,
    #    while the fixed algorithm (scenario 1 above) terminates.
    check("negative-control: pre-fix window stalls on dense-first-page",
          _old_algorithm_stalls(dense_first, 4),
          "pre-fix algorithm unexpectedly terminated")

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
