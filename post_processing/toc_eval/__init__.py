"""TOC gold-set evaluation: replay the tree stage, score, gate rule changes.

Contract: docs/toc-self-learning-loop.md §2.2–2.3.  Public surface:

- :func:`capture_case` / :func:`approve_case` / :func:`list_cases` — gold
  corpus growth (capture -> human approval -> gate).
- :func:`score_case` / :func:`evaluate_gold` — replay + metrics + the
  zero-regression gate that every rule change must pass before it can take
  effect anywhere.
"""

from __future__ import annotations

from .capture import approve_case, capture_case, list_cases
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
    "align_and_score",
    "approve_case",
    "capture_case",
    "default_gold_dir",
    "evaluate_gold",
    "extract_title_sequence",
    "list_cases",
    "load_manifest",
    "replay_case",
    "save_manifest",
    "score_case",
]
