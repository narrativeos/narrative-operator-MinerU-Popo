#!/usr/bin/env python3
"""Tests for the strata-borrowed victim() eviction and prune_raw_records()
bounded retention of the per-task raw record cache (chunk_record.py).

The victim rule (ported from strata-mlx conversations.victim, MIT): once a
chain holds more than `cap`, the root (index 0, the chain's common origin)
stays, a pinned one stays, a tail one (the most recently written, for one
pass only) is the first to go unless it is the newest, then the least
recently used. In prune_raw_records the chain is one task's record files,
ordered by write time: the root is the task's first chunk (the document's
opening - the part a re-run is most likely to share) and the tail is the
most recently written record.
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from chunk_record import victim, prune_raw_records, content_hash  # noqa: E402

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


def test_victim():
    # The root (index 0) is never the answer while cap >= 2 and n >= 2.
    check("root never leaves", victim([1, 2, 3, 4], 3) != 0)
    # Not the root, though it is the oldest.
    check("oldest non-root leaves", victim([1, 2, 3, 4], 3) == 1)
    check("lru", victim([1, 5, 2, 4], 3) == 2)
    check("lru 2", victim([9, 5, 2, 4], 3) == 2)
    # No room to keep root and leaf apart: the oldest leaves.
    check("cap<2: oldest", victim([1, 2, 3], 1) == 0)
    check("single: oldest", victim([4], 3) == 0)
    # A tail one goes first unless it is the newest.
    check("tail first",
          victim([1, 2, 3, 4], 3, tail=[False, False, True, False]) == 2)
    check("tail is newest: lru instead",
          victim([1, 2, 3, 4], 3, tail=[False, False, False, True]) == 1)
    # Pinned ones stay; the lru of the rest leaves.
    check("pinned stays",
          victim([1, 2, 3, 4], 3, pinned=[False, True, False, False]) == 2)
    check("pinned + tail",
          victim([1, 2, 3, 4], 3, tail=[False, True, False, False],
                 pinned=[False, True, False, False]) == 2)
    # All pinned: the oldest of them, so the chain keeps to its size.
    check("all pinned: oldest",
          victim([1, 3, 2, 4], 3, pinned=[False, True, True, True]) == 2)


def _mk(dir, prompt, mtime, task="contd"):
    path = os.path.join(dir, f"{task}_{content_hash(task, prompt)[:12]}.json")
    with open(path, "w") as f:
        f.write("{}")
    os.utime(path, (mtime, mtime))
    return path


def test_prune():
    with tempfile.TemporaryDirectory() as tmp:
        # Under the cap: nothing is removed.
        for i in range(3):
            _mk(tmp, f"prompt {i}", 1000 + i)
        check("under cap: nothing removed", prune_raw_records(tmp, cap=4) == [])

        # Over the cap: exactly one leaves, by the strata victim rule.
        # mtime order == write order; the newest (i=5) is also the tail,
        # so the LRU of the rest leaves: i=1.
        for i in range(3, 6):
            _mk(tmp, f"prompt {i}", 1000 + i)
        removed = prune_raw_records(tmp, cap=4)
        check("over cap: one removed", len(removed) == 1, f"removed={removed}")
        check("victim is lru (tail is newest)",
              bool(removed) and
              removed[0] == f"contd_{content_hash('contd', 'prompt 1')[:12]}.json",
              f"removed={removed}")
        # The root (first written) survives.
        names = os.listdir(tmp)
        check("root pinned",
              any(n == f"contd_{content_hash('contd', 'prompt 0')[:12]}.json"
                  for n in names))

        # A second task in its own dir is pruned independently.
        tmp2 = os.path.join(tmp, "t2")
        os.makedirs(tmp2)
        for i in range(4):
            _mk(tmp2, f"t2 {i}", 2000 + i, task="title")
        removed = prune_raw_records(tmp2, cap=3)
        check("per-task cap", len(removed) == 1, f"removed={removed}")
        check("per-task: title record removed",
              bool(removed) and removed[0].startswith("title_"))

        # cap < 2 disables pruning (nothing is ever removed).
        for i in range(6, 10):
            _mk(tmp, f"prompt {i}", 3000 + i)
        check("cap<2: disabled", prune_raw_records(tmp, cap=1) == [])

        # Non-record files are ignored.
        with open(os.path.join(tmp, "summary.json"), "w") as f:
            f.write("{}")
        check("summary.json ignored", prune_raw_records(tmp, cap=100) == [])

        # Missing dir: no-op.
        check("missing dir: no-op", prune_raw_records(os.path.join(tmp, "nope"), cap=4) == [])


def main():
    test_victim()
    test_prune()
    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())