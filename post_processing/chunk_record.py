"""chunk_record.py - content-addressed identity and bounded retention for the
per-chunk raw record cache (borrowed from strata-mlx's conversation-cache
`victim`, adapted to Popo's cross-page inference unit).

Why content-addressed, and why NOT page-level
----------------------------------------------
Popo's VLM phases (contd / title / image) answer questions whose answers are
inherently cross-page: a truncation continues onto the next page, a heading
governs the pages that follow, a figure is associated with body text that may
sit elsewhere in the chunk. The unit of inference is therefore the *chunk*
(a page range plus its blocks), and the record cache key must be one per
chunk prompt - never one per page. A page-granular key would let a replay
substitute an answer that was produced in a different cross-page context,
which is exactly the class of silent corruption this pipeline guards against.

What this module borrows from strata-mlx is the *mechanism*, not the
granularity:

* strata keys its checkpoints by the conversation prefix they hold and a
  request is replayed from the deepest checkpoint whose prefix still agrees
  with its prompt. Here the analogue is: a record is keyed by the hash of
  (task, prompt) and a chunk is replayed only when its current prompt hashes
  to the same value. The key is *content*, not position - so a chunk keeps
  replaying across retries even when adaptive sizing (chunk_governor) or a
  TOC sub-range shift moves it to a different chunk index, and a document
  re-run whose early pages are unchanged replays those chunks against a
  previous run's records.

* strata's `victim(stamps, cap, tail, pinned)` picks which checkpoint of a
  chain leaves once it holds more than `cap`: the root (the chain's common
  origin) stays, a `pinned` one stays, a `tail` one (taken near a prompt's
  end, for one request only) is the first to go unless it is the newest,
  then the least recently used. `prune_raw_records` below applies exactly
  that rule to a task's record files, where the chain's root is the task's
  first chunk (the document's opening - the part any later re-run of this
  document is most likely to share) and the tail is the most recently
  written record.

Retention is bounded per task by `POPO_CHUNK_RECORD_CAP` (default 48, i.e.
16 chunks per phase); the per-document raw dir is additionally swept by the
work_dir TTL, so this is a second, content-aware line of defence.
"""

import hashlib
import json
import os

from toc_structure import page_attribution

DEFAULT_RECORD_CAP = 48


def content_hash(task, prompt):
    """Stable identity of a chunk record: sha256 over (task, prompt).

    The prompt already encodes the chunk's page range and block content
    (the phase prompt builders emit them), so this hash is the chunk's
    content identity. It is deliberately independent of the chunk index,
    which is a position that adaptive sizing may shift between runs.
    """
    return hashlib.sha256(
        (str(task) + "\x00" + str(prompt)).encode("utf-8")
    ).hexdigest()


def record_path(raw_doc_dir, task, chash):
    """File name of a record inside its raw dir: {task}_{hash12}.json."""
    return os.path.join(raw_doc_dir, f"{task}_{str(chash)[:12]}.json")


def victim(stamps, cap, tail=None, pinned=None):
    """Which of a chain of records leaves once it holds more than `cap`:
    its index. `stamps` are their last uses. The first, the root, stays; a
    `pinned` one stays (a prefix later work keeps branching from); a `tail`
    one, the most recently written for one pass only, is the first to go
    unless it is the newest; then the least recently used. With no room to
    keep root and leaf apart (`cap` under 2) the oldest leaves.

    Ported from strata-mlx conversations.victim (MIT).
    """
    n = len(stamps)
    if cap < 2 or n < 2:
        return 0
    newest = max(range(n), key=lambda i: stamps[i])
    free = [i for i in range(1, n) if not (pinned and pinned[i])]
    for i in free:
        if tail and tail[i] and i != newest:
            return i
    # every other one pinned too: the oldest of them, so the chain keeps to
    # its size
    return min(free or range(1, n), key=lambda i: stamps[i])


def load_chunk_record(raw_doc_dir, task, chash, prompt):
    """Load the raw record of a previously completed chunk, if still valid.

    A record is accepted only when its stored prompt is byte-identical to
    the current one (sha256) and its task agrees. The chunk index is NOT
    part of the acceptance test: the record is content-addressed, so a
    chunk that moved to a different index (adaptive sizing, TOC sub-range)
    still replays. Returns the record dict or None.
    """
    if not raw_doc_dir:
        return None
    path = record_path(raw_doc_dir, task, chash)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            rec = json.load(f)
    except Exception:
        return None
    if rec.get("task") != task:
        return None
    if not rec.get("raw_response"):
        return None
    try:
        stored = hashlib.sha256(str(rec.get("prompt", "")).encode("utf-8")).hexdigest()
        current = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    except Exception:
        return None
    if stored != current:
        return None
    return rec


def _record_pages(rec, lo, hi):
    """The chunk's in-spine pages: the recorded page list if it carries one,
    otherwise its page-range field, clamped to the spine's observed pages."""
    pages = rec.get("pages")
    if isinstance(pages, list) and pages and all(isinstance(p, int) for p in pages):
        return [p for p in sorted(set(pages)) if lo <= p <= hi]
    rng = rec.get("range")
    if isinstance(rng, list) and len(rng) == 2 and all(isinstance(p, int) for p in rng):
        return [p for p in range(max(rng[0], lo), min(rng[1], hi) + 1)]
    return []


def annotate_chunk_records(raw_doc_dir, structure):
    """Attach to every chunk record the node_ids it covers (M4-B, L3).

    Two axes stay apart (docs/toc-metadata-schema.md §3 L3): the record's
    identity - (task, prompt hash) - is the cache-replay axis and is NOT
    touched here, so annotated records still replay exactly as before;
    what is added is the structural address: the node_ids of the spine
    nodes whose L2 coverage overlaps the chunk's pages. Purely additive -
    :func:`load_chunk_record` ignores the field. Idempotent: a record whose
    annotation already agrees is not rewritten. Returns the number of
    record files rewritten.
    """
    if not raw_doc_dir or not os.path.isdir(raw_doc_dir):
        return 0
    attribution = page_attribution(structure)
    if not attribution:
        return 0
    lo, hi = min(attribution), max(attribution)
    updated = 0
    for name in os.listdir(raw_doc_dir):
        if not name.endswith(".json") or name == "summary.json":
            continue
        path = os.path.join(raw_doc_dir, name)
        try:
            with open(path, "r", encoding="utf-8") as f:
                rec = json.load(f)
        except Exception:
            continue
        if not isinstance(rec, dict):
            continue
        node_ids = []
        for page in _record_pages(rec, lo, hi):
            nid = attribution.get(page)
            if nid and nid not in node_ids:
                node_ids.append(nid)
        if rec.get("node_ids") == node_ids:
            continue
        rec["node_ids"] = node_ids
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(rec, f, ensure_ascii=False, indent=4)
            updated += 1
        except OSError:
            pass
    return updated


def prune_raw_records(raw_doc_dir, cap=None):
    """Bound each task's raw record files in `raw_doc_dir` to `cap`.

    For every task present, once it holds more than `cap` records the
    strata `victim` rule picks the one that leaves: the task's first chunk
    (the chain's root - the document's opening, the part a re-run is most
    likely to share) is pinned, the most recently written record is the
    first to go unless it is the newest, otherwise the least recently used
    (file mtime). Returns the list of removed file names.
    """
    if not raw_doc_dir or not os.path.isdir(raw_doc_dir):
        return []
    if cap is None:
        try:
            cap = int(os.environ.get("POPO_CHUNK_RECORD_CAP", str(DEFAULT_RECORD_CAP)))
        except ValueError:
            cap = DEFAULT_RECORD_CAP
    if cap < 2:
        return []

    removed = []
    by_task = {}
    for name in os.listdir(raw_doc_dir):
        if not name.endswith(".json") or name == "summary.json":
            continue
        task = name.rsplit("_", 1)[0]
        by_task.setdefault(task, []).append(name)

    for task, names in by_task.items():
        if len(names) <= cap:
            continue
        # Chain order: oldest first (the root is the first chunk written for
        # this task); stamps: file mtime as the last-use proxy.
        entries = sorted(names, key=lambda n: os.path.getmtime(os.path.join(raw_doc_dir, n)))
        stamps = [os.path.getmtime(os.path.join(raw_doc_dir, n)) for n in entries]
        newest = max(range(len(entries)), key=lambda i: stamps[i])
        tail = [i == len(entries) - 1 for i in range(len(entries))]
        pinned = [i == 0 for i in range(len(entries))]
        i = victim(stamps, cap, tail, pinned)
        try:
            os.remove(os.path.join(raw_doc_dir, entries[i]))
            removed.append(entries[i])
        except OSError:
            pass
    return removed