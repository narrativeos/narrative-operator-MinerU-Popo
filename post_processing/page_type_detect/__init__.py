"""Page type detection via content/layout heuristics.

This module detects page types using text content and block bbox patterns
from MinerU OCR output. It does NOT use VLM - the Popo model is fine-tuned
for 4 specific document-parsing tasks and cannot perform general classification.

Detection is based on well-established patterns in Chinese technical books:
- TOC pages: distinctive right-aligned page numbers with dot leaders
- Copyright pages: ISBN/CIP standard format
- Cover pages: centered large titles, no header/footer
- etc.
"""

# Re-exports the names of the former page_type_detect.py, split by
# responsibility (docs/refactor_giant_files.md). Patch/monkeypatch at
# the defining sub-module, not here.
from __future__ import annotations

from .clause_rules import (  # noqa: F401
    _clause_entry,
    _extract_clause_number,
    _extract_clauses_by_rule,
    _infer_clauses_from_subitems,
    _iter_body_clause_blocks,
    _leading_chapter,
    _make_clause_title,
    _make_supplemented_title,
    _subitem_number,
    _supplement_clauses_by_continuity,
    extract_clause_entries_from_blocks,
)
from .page_types import (  # noqa: F401
    ALL_PAGE_TYPES,
    APPENDIX_PATTERNS,
    COPYRIGHT_PATTERNS,
    PAGE_TYPE_ANNOUNCEMENT,
    PAGE_TYPE_APPENDIX,
    PAGE_TYPE_BODY,
    PAGE_TYPE_COPYRIGHT,
    PAGE_TYPE_COVER,
    PAGE_TYPE_PREFACE,
    PAGE_TYPE_REFERENCE,
    PAGE_TYPE_TOC,
    PREFACE_TITLE_PATTERNS,
    REFERENCE_PATTERNS,
    TocRange,
    _BODY_HEADING_PATTERN,
    _SECTION_PREFIX,
    _detect_body_start_from_headings,
    _group_blocks_by_page,
    _is_large_centered_title,
    _page_has_pattern,
    _page_has_title,
    annotate_blocks_with_page_type,
    detect_page_types,
)
from .reference_extract import (  # noqa: F401
    _REF_DOI_PATTERN,
    _REF_ENTRY_START,
    _REF_ENTRY_START_LOOSE,
    _REF_ID_PATTERN,
    _REF_PAGES_PATTERN,
    _REF_PUBLISHER_PATTERN,
    _REF_SEGMENT_SEP,
    _REF_TYPE_PATTERN,
    _REF_URL_PATTERN,
    _REF_VOL_ISSUE_PATTERN,
    _REF_YEAR_PATTERN,
    _is_ref_entry_start,
    _line_ends_ref,
    _parse_reference_entry,
    _parse_source_info,
    extract_reference_entries_from_blocks,
)
from .toc_entries import (  # noqa: F401
    _LOCATION_CANDIDATE_PATTERN,
    _MAGAZINE_PAGE_PREFIX_PATTERN,
    _MAGAZINE_SUBTOPIC_PATTERN,
    _MERGED_ENTRY_PATTERNS,
    _SECTION_GAP_THRESHOLD,
    _apply_magazine_rules,
    _clean_math_artifacts,
    _detect_grid_layout,
    _detect_section_boundaries,
    _group_multi_line_articles,
    _improve_magazine_toc_quality,
    _is_location_subheader,
    _is_magazine_section_header,
    _is_merged_entry,
    _is_page_prefix_entry,
    _parse_colon_subtopics,
    _run_is_flat_numbered,
    _split_merged_title,
    _validate_toc_levels,
    detect_layout_orientation,
    extract_toc_entries_from_blocks,
)
from .toc_levels import (  # noqa: F401
    TOP_LEVEL_UNNUMBERED_RE,
    _GENERIC_NUMBERING_RE,
    _cn_num_to_int,
    _discover_numbering_scheme,
    _discover_top_level_scheme,
    _extract_numbering,
    _family_values,
    _fuse_spatial_and_text_levels,
    _infer_level_from_title,
    _infer_levels_from_context,
    _infer_levels_from_spatial,
    _is_top_level_section,
    _numbering_family,
    _score_toc_entries,
    _structure_signature,
    _toc_level_fallback,
    _token_matches_top_family,
    build_toc_level_model,
    resolve_toc_level,
)
from .toc_lines import (  # noqa: F401
    TOC_LINE_PATTERN,
    TOC_LINE_PATTERN_EN,
    TOC_PAGE_NUM_PATTERN,
    _CJK_CHAR_RE,
    _LATIN_WORD_RE,
    _LEADER_TAIL_PATTERN,
    _MAGAZINE_PAGE_PATTERN,
    _PAGE_MONOTONIC_WINDOW,
    _PAGE_REVERSAL_TOLERANCE,
    _TOC_HEADING_TITLE_RE,
    _clean_toc_title,
    _count_toc_lines,
    _detect_line_language,
    _extract_target_page,
    _is_new_toc_line,
    _is_toc_heading_title,
    _is_toc_table_figure_caption,
    _is_toc_title_line,
    _is_valid_toc_entry,
    _line_ends_with_page,
    _page_system_of,
    _roman_to_int,
    _sanitize_page_numbers,
    _sanitize_page_numbers_by_language,
)
from .toc_pages import (  # noqa: F401
    RIGHT_ALIGNED_NUMBER_PATTERN,
    TOC_HEADER_PATTERN,
    _APPENDIX_PREFIX_RE,
    _MIN_TRUSTED_TOC_DENSITY,
    _classify_toc_range,
    _consecutive_page_ranges,
    _filter_toc_ranges,
    _has_toc_header,
    _is_right_aligned_number,
    _is_strong_toc_page,
    _keep_dominant_ranges,
    _toc_line_count,
    cross_validate_toc_pages,
    detect_toc_pages,
)
