"""records — split from get_json_tree.py (docs/refactor_giant_files.md)."""

import os
import json
from chunk_record import content_hash, load_chunk_record, prune_raw_records
from model_utils import *


def safe_doc_stem(input_label):
    base = os.path.basename(str(input_label))
    stem, ext = os.path.splitext(base)
    return stem if ext else base


def write_raw_record(raw_doc_dir, task, chunk_index, rng, pages, prompt, raw_response, parsed=None, extra=None):
    if not raw_doc_dir:
        return
    os.makedirs(raw_doc_dir, exist_ok=True)
    payload = {
        "task": task,
        "chunk_index": chunk_index,
        "range": rng,
        "pages": pages,
        "prompt": prompt,
        "raw_response": raw_response,
        "parsed": parsed if parsed is not None else [],
    }
    if extra:
        payload.update(extra)
    chash = content_hash(task, prompt)
    output_path = os.path.join(raw_doc_dir, f"{task}_{chash[:12]}.json")
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=4)


def _try_load_chunk_record(raw_doc_dir, task, chunk_index, prompt, chash=None):
    """Load the raw record of a previously completed chunk, if still valid.

    write_raw_record() persists every finished chunk (prompt + raw VLM
    response + parsed pairs) under raw_doc_dir. When a task is retried
    after a mid-document process recycle or a crash, already-inferred
    chunks can be replayed from these records instead of being re-run -
    the expensive part (popo_generate) is skipped and, with it, the MPS
    pool growth those chunks would have caused in the fresh process.

    Records are content-addressed (chunk_record.content_hash over task +
    prompt), NOT index-keyed: a chunk keeps replaying when adaptive sizing
    or a TOC sub-range shift moves it to a different chunk index, while a
    changed document or prompt format still falls through to a fresh
    inference. The chunk index is not part of the acceptance test.
    Returns the record dict or None.
    """
    if chash is None:
        chash = content_hash(task, prompt)
    return load_chunk_record(raw_doc_dir, task, chash, prompt)


def write_raw_summary(raw_doc_dir, payload):
    if not raw_doc_dir:
        return
    os.makedirs(raw_doc_dir, exist_ok=True)
    with open(os.path.join(raw_doc_dir, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=4)
