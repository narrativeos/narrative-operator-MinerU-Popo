#!/usr/bin/env python3
"""Compatibility-surface guard for the giant-file split (docs/refactor_giant_files.md).

Every name imported from page_type_detect / get_json_tree / inference anywhere
in this repo (tests, scripts, api, data_engine) must remain resolvable from
the original module path, including private names. Lists below were generated
by an AST scan of all import statements + module-attribute accesses.

If a split moves a definition into a sub-module, the package __init__ must
re-export it here; this test fails otherwise.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import importlib
import pytest

# Names imported via `from <module> import <name>` somewhere in the repo.
IMPORT_SURFACE = {
    "page_type_detect": [
        "PAGE_TYPE_BODY", "PAGE_TYPE_COPYRIGHT", "PAGE_TYPE_COVER",
        "PAGE_TYPE_PREFACE", "PAGE_TYPE_REFERENCE", "PAGE_TYPE_TOC",
        "TOC_LINE_PATTERN", "TocRange",
        "_clause_entry", "_clean_toc_title", "_count_toc_lines",
        "_detect_line_language", "_discover_numbering_scheme",
        "_discover_top_level_scheme", "_extract_numbering", "_extract_target_page",
        "_improve_magazine_toc_quality", "_infer_level_from_title",
        "_is_magazine_section_header", "_is_new_toc_line", "_is_ref_entry_start",
        "_is_toc_table_figure_caption", "_is_toc_title_line", "_is_top_level_section",
        "_is_valid_toc_entry", "_line_ends_ref", "_page_system_of",
        "_parse_reference_entry", "_roman_to_int", "_run_is_flat_numbered",
        "_sanitize_page_numbers", "_sanitize_page_numbers_by_language",
        "_score_toc_entries", "_validate_toc_levels",
        "annotate_blocks_with_page_type", "build_toc_level_model",
        "cross_validate_toc_pages", "detect_page_types", "detect_toc_pages",
        "extract_clause_entries_from_blocks", "extract_reference_entries_from_blocks",
        "extract_toc_entries_from_blocks", "resolve_toc_level",
    ],
    "get_json_tree": [
        "_BACK_MATTER_PAGE_TOLERANCE", "_build_toc_canonical_pages",
        "_build_toc_level_map", "_clean_garbage_toc_entries", "_clean_tree_noise",
        "_collect_body_titles", "_compute_page_offset", "_compute_page_ranges",
        "_correct_mislinked_chapters", "_is_bare_numbered_heading",
        "_is_excluded_title", "_is_garbage_toc_entry", "_is_running_header_dup",
        "_lcs_ratio", "_link_clause_entries_to_tree", "_max_body_page",
        "_merge_adjacent_titles", "_normalize_title", "_normalize_toc_pages",
        "_parse_numbering", "_strip_latex", "_toc_sort_key",
        "align_toc_and_body", "apply_back_matter_toc", "assign_nodes_to_entries",
        "build_tree_from_raw", "construct_json_tree", "is_promoted_source",
        "link_toc_to_body", "promote_body_to_toc", "rebalance_tree",
        "split_clauses_into_nodes",
    ],
    "inference": [
        "PageImageCache", "_try_load_chunk_record", "adaptive_chunk",
        "add_table_merge", "concatenate_pdf_pages_with_border", "main",
        "missing_pages_summary", "write_raw_record",
    ],
}

# Additional names accessed as module attributes (module.attr) in tests.
ATTR_SURFACE = {
    "get_json_tree": [
        "_align_toc_order", "_backfill_body_heading_numbers",
        "_build_toc_level_map", "_matches_top_family", "_normalize_title",
        "_toc_numbering_depth", "align_toc_and_body", "build_tree_from_raw",
    ],
    "inference": [
        "BLOCK_CONTENT_CAP", "BLOCK_CONTENT_FLOOR", "PEAK_CHARS_PER_TOKEN",
        "PEAK_CLASSES", "PEAK_OUTPUT", "PEAK_TARGET", "PEAK_TEMPLATE",
        "PROMPT_BUDGET", "_BLOCK_SCAFFOLD", "_MISSING_PAGES",
        "_blank_page_image", "_missing_pages_note", "_render_page_image",
        "adaptive_chunk", "budgeted_content_cap", "cap_block_content",
        "class_prompt_budget", "concatenate_page_images",
        "concatenate_pdf_pages_with_border", "missing_pages_summary",
        "peak_image_target", "peak_image_tokens", "stack_natural_size",
    ],
}


@pytest.mark.parametrize("module_name,name", sorted(
    (m, n) for m, names in IMPORT_SURFACE.items() for n in names
))
def test_import_surface_resolves(module_name, name):
    mod = importlib.import_module(module_name)
    assert hasattr(mod, name), f"{module_name}.{name} missing"


@pytest.mark.parametrize("module_name", sorted(ATTR_SURFACE))
def test_attr_surface(module_name):
    mod = importlib.import_module(module_name)
    missing = [n for n in ATTR_SURFACE[module_name] if not hasattr(mod, n)]
    assert not missing, f"{module_name} missing attrs: {missing}"


def test_missing_pages_is_mutable_set():
    # api/services/test_partial_document_pages.py relies on in-place
    # .clear()/.add()/iteration of the SAME set object inference uses.
    import inference
    assert hasattr(inference._MISSING_PAGES, "add")
    assert hasattr(inference._MISSING_PAGES, "clear")
