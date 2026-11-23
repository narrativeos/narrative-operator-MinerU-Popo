"""TOC rule pack — all tunable TOC/tree rules externalized as data.

Contract: docs/toc-self-learning-loop.md §2.1.  The default pack
(``default.yaml``) must equal the pre-extraction code constants value for
value; ``post_processing/test_toc_rules.py`` pins that equivalence.

Consumers MUST read values at call time via :func:`get_rule` /
:func:`get_list` / :func:`get_set` / :func:`get_regex` / :func:`get_flags`
(never at import time), so a :func:`use_pack` override applied for a single
retoc run takes effect immediately.
"""

from __future__ import annotations

from .pack import (
    DEFAULT_PACK_PATH,
    RULE_SCHEMA,
    active_pack,
    default_pack,
    deep_merge,
    flatten_overrides,
    get_flags,
    get_list,
    get_regex,
    get_rule,
    get_set,
    nest_overrides,
    pack_fingerprint,
    pack_info,
    use_pack,
    validate_overrides,
)

__all__ = [
    "DEFAULT_PACK_PATH",
    "RULE_SCHEMA",
    "active_pack",
    "default_pack",
    "deep_merge",
    "flatten_overrides",
    "get_flags",
    "get_list",
    "get_regex",
    "get_rule",
    "get_set",
    "nest_overrides",
    "pack_fingerprint",
    "pack_info",
    "use_pack",
    "validate_overrides",
]
