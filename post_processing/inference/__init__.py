"""inference — package split of the former inference.py (docs/refactor_giant_files.md)."""

# Re-exports the names of the former inference.py, split by responsibility.
# Patch/monkeypatch at the defining sub-module, not here.

# data_engine imports (table_merge_filter, table_utils) resolved below need this
# path — must run before the sub-module imports that use them.
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(__file__), "..", "..", "data_engine"))
del _os, _sys

from .chunking import (  # noqa: F401
    BLOCK_CONTENT_CAP,
    BLOCK_CONTENT_FLOOR,
    PEAK_CHARS_PER_TOKEN,
    PEAK_CLASSES,
    PEAK_OUTPUT,
    PEAK_TARGET,
    PEAK_TEMPLATE,
    PROMPT_BUDGET,
    _BLOCK_SCAFFOLD,
    _DEFAULT_GIB_PER_1000_TOKENS,
    _MemoryBudget,
    _PREFLIGHT_SAFETY_FRACTION,
    _get_default_chunk_size,
    _get_default_overlap,
    _grid_snap,
    _mps_efficient_ratio,
    adaptive_chunk,
    budgeted_content_cap,
    cap_block_content,
    class_prompt_budget,
    peak_image_target,
    peak_image_tokens,
    stack_natural_size,
)
from .filters import (  # noqa: F401
    _bbox_to_judge_coords,
    _c1a_fallback_for_pair,
    add_contd,
    add_image,
    add_table_merge,
    add_title,
    check_overlap,
    close_chars,
    collect_title_pairs,
    extract_label1,
    extract_label2,
    extract_label2_all,
    filter_contd,
    filter_image,
    filter_table_merge,
    filter_title,
    get_head_sentence,
    get_tail_sentence,
    is_list_item,
    merge_rules,
    termination_chars,
    termination_pattern,
)
from .mineru_types import (  # noqa: F401
    _MINERU_TO_POPO_PAGE_TYPE,
    _build_toc_ranges_from_page_types,
    _is_page_type,
    _map_mineru_page_type,
    _resolve_page_type,
)
from .parsing import (  # noqa: F401
    parse_string_notype,
    parse_string_type,
)
from .pipeline import (  # noqa: F401
    _maybe_recycle_worker_process,
    main,
)
from .records import (  # noqa: F401
    _try_load_chunk_record,
    safe_doc_stem,
    write_raw_record,
    write_raw_summary,
)
from .rendering import (  # noqa: F401
    PageImageCache,
    _MISSING_PAGES,
    _blank_page_image,
    _missing_pages_note,
    _placeholder_page_image,
    _render_page_image,
    concatenate_page_images,
    concatenate_pdf_pages_with_border,
    missing_pages_summary,
)
