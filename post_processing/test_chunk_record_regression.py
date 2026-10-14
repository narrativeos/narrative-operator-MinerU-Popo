#!/usr/bin/env python3
"""Regression tests for the chunk-level resume cache
(write_raw_record / _try_load_chunk_record) added so that, after a
mid-document process recycle or a crash, already-inferred chunks are
replayed from disk instead of being re-run (commit a4f6656).

A stored record is accepted only when its prompt is byte-identical to the
current one (sha256); anything else must fall through to a fresh
inference.
"""

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from inference import write_raw_record, _try_load_chunk_record  # noqa: E402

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


def main():
    prompt = ("<image>\nTruncation Detection: "
              "<|id|>b1<|page|>1<|box|>0<|content|>hello")
    with tempfile.TemporaryDirectory() as tmp:
        # 1. No raw dir at all -> no replay.
        check("None dir: no replay",
              _try_load_chunk_record(None, "contd", 0, prompt) is None)

        # 2. Dir exists but the record file is missing.
        os.makedirs(tmp, exist_ok=True)
        check("missing record file: no replay",
              _try_load_chunk_record(tmp, "contd", 0, prompt) is None)

        write_raw_record(tmp, "contd", 0, [1, 4], [1, 2, 3, 4], prompt,
                         "RAW-1", parsed=[("b1", "b2")])

        # 3. Valid hit: same task, index and prompt -> the record comes
        #    back with its parsed payload.
        rec = _try_load_chunk_record(tmp, "contd", 0, prompt)
        check("valid hit: record returned", rec is not None)
        check("valid hit: parsed payload intact",
              rec is not None and [list(p) for p in rec.get("parsed")]
              == [["b1", "b2"]],
              f"rec={rec}")
        check("valid hit: raw response intact",
              rec is not None and rec.get("raw_response") == "RAW-1")

        # 4. Prompt drift (document content or prompt format changed) ->
        #    the stored hash no longer matches: fresh inference.
        check("changed prompt: no replay",
              _try_load_chunk_record(tmp, "contd", 0, prompt + " more") is None)

        # 5. Task mismatch.
        check("task mismatch: no replay",
              _try_load_chunk_record(tmp, "title", 0, prompt) is None)

        # 6. Chunk-index mismatch.
        check("chunk-index mismatch: no replay",
              _try_load_chunk_record(tmp, "contd", 1, prompt) is None)

        # 7. Empty raw response (a crashed generation wrote nothing useful).
        empty_dir = os.path.join(tmp, "empty")
        os.makedirs(empty_dir)
        write_raw_record(empty_dir, "contd", 0, [1, 4], [1], prompt, "",
                         parsed=[])
        check("empty raw response: no replay",
              _try_load_chunk_record(empty_dir, "contd", 0, prompt) is None)

        # 8. Corrupt JSON.
        corrupt_dir = os.path.join(tmp, "corrupt")
        os.makedirs(corrupt_dir)
        with open(os.path.join(corrupt_dir, "contd_chunk_0000.json"), "w") as f:
            f.write("{not json")
        check("corrupt record: no replay",
              _try_load_chunk_record(corrupt_dir, "contd", 0, prompt) is None)

        # 9. Stored prompt is null (writer failure): must not be accepted.
        null_dir = os.path.join(tmp, "nullprompt")
        os.makedirs(null_dir)
        with open(os.path.join(null_dir, "contd_chunk_0000.json"), "w") as f:
            json.dump({"task": "contd", "chunk_index": 0, "prompt": None,
                       "raw_response": "X", "parsed": []}, f)
        check("null stored prompt: no replay",
              _try_load_chunk_record(null_dir, "contd", 0, prompt) is None)

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
