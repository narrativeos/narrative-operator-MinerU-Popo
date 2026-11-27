"""TOC gold-set evaluation: replay the tree stage, score, gate rule changes.

Contract: docs/toc-self-learning-loop.md §2.2–2.3.  Public surface:

- :func:`capture_case` / :func:`approve_case` / :func:`archive_case` /
  :func:`list_cases` — gold corpus growth (capture -> human approval ->
  gate; archived cases leave the gate while the directory stays).
- :func:`score_case` / :func:`evaluate_gold` — replay + metrics + the
  zero-regression gate that every rule change must pass before it can take
  effect anywhere.
- :func:`distill` / :func:`approved_gold_doc_ids` — read-only corpus
  distillation of the retoc override ledger into rule-pack candidate
  proposals (docs contract §2.7); promotion stays a human code review.
"""

from __future__ import annotations

from .capture import archive_case, approve_case, capture_case, list_cases
from .distill import OverrideRecord, approved_gold_doc_ids, distill
from .score import (
    ALIGN_TITLE_LCS_MIN,
    DEFAULT_MANIFEST,
    align_and_score,
    default_gold_dir,
    evaluate_gold,
    extract_title_sequence,
    load_manifest,
    replay_case,
    save_manifest,
    score_case,
)

__all__ = [
    "ALIGN_TITLE_LCS_MIN",
    "DEFAULT_MANIFEST",
    "OverrideRecord",
    "align_and_score",
    "approve_case",
    "approved_gold_doc_ids",
    "archive_case",
    "capture_case",
    "default_gold_dir",
    "distill",
    "evaluate_gold",
    "extract_title_sequence",
    "list_cases",
    "load_manifest",
    "replay_case",
    "save_manifest",
    "score_case",
]
