#!/usr/bin/env python3
"""Regression tests for the chunk-level resume cache
(write_raw_record / _try_load_chunk_record).

Records are content-addressed (chunk_record.content_hash over task +
prompt): a stored record is accepted when its prompt is byte-identical to
the current one, regardless of the chunk index - so a chunk that moved to
a different index (adaptive sizing, TOC sub-range) still replays, while a
changed document or prompt format falls through to a fresh inference. The
key stays at chunk granularity on purpose: Popo's VLM phases answer
cross-page questions (truncation continuation, heading scope, figure
association), so a page-granular key would replay an answer produced in a
different cross-page context.
"""

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from inference import write_raw_record, _try_load_chunk_record  # noqa: E402
from chunk_record import content_hash  # noqa: E402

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

        # 3. Valid hit: same task and prompt -> the record comes back with
        #    its parsed payload.
        rec = _try_load_chunk_record(tmp, "contd", 0, prompt)
        check("valid hit: record returned", rec is not None)
        check("valid hit: parsed payload intact",
              rec is not None and [list(p) for p in rec.get("parsed")]
              == [["b1", "b2"]],
              f"rec={rec}")
        check("valid hit: raw response intact",
              rec is not None and rec.get("raw_response") == "RAW-1")

        # 4. Content-addressed: the record still replays when the chunk
        #    moved to a different index (adaptive sizing or a TOC
        #    sub-range shifted the boundaries between runs).
        check("chunk-index shift: still replays",
              _try_load_chunk_record(tmp, "contd", 7, prompt) is not None)

        # 5. Prompt drift (document content or prompt format changed) ->
        #    the stored hash no longer matches: fresh inference.
        check("changed prompt: no replay",
              _try_load_chunk_record(tmp, "contd", 0, prompt + " more") is None)

        # 6. Task mismatch.
        check("task mismatch: no replay",
              _try_load_chunk_record(tmp, "title", 0, prompt) is None)

        # 7. A different chunk (different prompt) never borrows another
        #    chunk's record, even in the same dir.
        other = prompt + "<|id|>b2<|page|>2<|box|>1<|content|>world"
        check("different prompt: no replay",
              _try_load_chunk_record(tmp, "contd", 1, other) is None)

        # 8. Empty raw response (a crashed generation wrote nothing useful).
        empty_dir = os.path.join(tmp, "empty")
        os.makedirs(empty_dir)
        write_raw_record(empty_dir, "contd", 0, [1, 4], [1], prompt, "",
                         parsed=[])
        check("empty raw response: no replay",
              _try_load_chunk_record(empty_dir, "contd", 0, prompt) is None)

        # 9. Corrupt JSON.
        corrupt_dir = os.path.join(tmp, "corrupt")
        os.makedirs(corrupt_dir)
        with open(os.path.join(corrupt_dir,
                               f"contd_{content_hash('contd', prompt)[:12]}.json"),
                  "w") as f:
            f.write("{not json")
        check("corrupt record: no replay",
              _try_load_chunk_record(corrupt_dir, "contd", 0, prompt) is None)

        # 10. Stored prompt is null (writer failure): must not be accepted.
        null_dir = os.path.join(tmp, "nullprompt")
        os.makedirs(null_dir)
        with open(os.path.join(null_dir,
                                f"contd_{content_hash('contd', prompt)[:12]}.json"),
                  "w") as f:
            json.dump({"task": "contd", "chunk_index": 0, "prompt": None,
                       "raw_response": "X", "parsed": []}, f)
        check("null stored prompt: no replay",
              _try_load_chunk_record(null_dir, "contd", 0, prompt) is None)

        # 11. Source guard: the "Reusing cached chunk" prints inside the
        #     nested chunk functions must reference governor.total (a name
        #     in their enclosing scope). A bare `total` was a NameError on
        #     the first replay after the adaptive-chunking generator refactor
        #     removed the old `total` local - observed in production, where
        #     a resume-after-recycle died with "name 'total' is not
        #     defined" before any chunk could replay.
        import re
        # inference.py is now the inference/ package; the guards below scan
        # the concatenated sources of its modules (pipeline.py holds main()).
        _infer_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "inference")
        src = "".join(
            open(os.path.join(_infer_dir, _fn), encoding="utf-8").read()
            for _fn in sorted(os.listdir(_infer_dir)) if _fn.endswith(".py")
        )
        refs = re.findall(r"Reusing cached chunk \{chunk_index\+1\}/(\S+) \(pages",
                          src)
        check("replay prints use governor.total (3 phases)",
              len(refs) == 3 and all(r == "{governor.total}" for r in refs),
              f"refs={refs}")

        # 12. Source guard: the governor's pool reading must scale the
        #     recommended cap by PYTORCH_MPS_HIGH_WATERMARK_RATIO. The
        #     allocator's actual wall is recommended * ratio; tuning
        #     against the raw recommendation overstates headroom (up to
        #     ~8 GiB at the app's 0.9 default) and keeps the governor
        #     growing chunks past the wall torch actually enforces.
        m = re.search(r"def _pool_reading\(\):.*?(?=\n    \S)", src, re.S)
        body = m.group(0) if m else ""
        check("governor pool reading scales cap by high-watermark ratio",
              "PYTORCH_MPS_HIGH_WATERMARK_RATIO" in body)

    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
