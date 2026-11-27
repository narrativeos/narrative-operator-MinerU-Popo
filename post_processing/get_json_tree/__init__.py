"""get_json_tree — package split (docs/refactor_giant_files.md)."""

# Re-exports the names of the former get_json_tree.py, split by
# responsibility. Patch/monkeypatch at the defining sub-module, not here.

from .back_matter import (  # noqa: F401
    _BACK_MATTER_PAGE_TOLERANCE,
    _clean_tree_noise,
    _find_parent_node,
    _is_running_header_dup,
    _merge_node_into,
    _node_first_page,
    _node_last_page,
    _node_y0,
    apply_back_matter_toc,
    rebalance_tree,
)
from .clause_split import (  # noqa: F401
    _CLAUSE_NUMBERING_RE,
    _CLAUSE_SEG_SPLIT,
    _split_node_clauses,
    split_clauses_into_nodes,
)
from .node_ids import (  # noqa: F401
    NODE_ID_NAMESPACE,
    _lcs_ratio,
    _normalize_title,
    _strip_latex,
    compute_node_id,
    cp_init,
    finalize_node_ids,
)
from .numbering import (  # noqa: F401
    _extract_numbering,
    _is_subsection,
    _matches_top_family,
    _normalize_numbering,
    _parse_numbering,
    _toc_numbering_depth,
)
from .sibling_align import (  # noqa: F401
    align_sibling_levels,
    assign_class_rank_levels,
    build_class_table,
    gap_fill_class_sequences,
    run_class_level_pipeline,
    validate_class_sequence,
)
from .toc_line_split import materialize_toc_lines_in_tree  # noqa: F401
from .toc_skeleton import materialize_toc_skeleton  # noqa: F401
from .toc_align import (  # noqa: F401
    _ALIGN_PAGE_OUTLIER_MARGIN,
    _align_num_tuple,
    _align_page_anchor,
    _align_toc_order,
    _build_toc_canonical_pages,
    _build_toc_level_map,
    _compute_page_offset,
    _correct_mislinked_chapters,
    _filter_out_of_slice_entries,
    _link_clause_entries_to_tree,
    _normalize_toc_pages,
    _tree_page_range,
    align_toc_and_body,
)
from .toc_linking import (  # noqa: F401
    EXCLUDED_TITLE_PATTERNS,
    MAX_TOC_DEPTH,
    MAX_TOC_ENTRIES_PER_PAGE,
    _GARBAGE_KEYWORDS,
    _STRUCTURAL_HEADINGS,
    _backfill_body_heading_numbers,
    _check_numbering_conflict,
    _clean_garbage_toc_entries,
    _collect_body_titles,
    _compute_page_ranges,
    _count_entries_on_page,
    _find_parent_toc_entry,
    _get_max_existing_level,
    _is_bare_numbered_heading,
    _is_excluded_title,
    _is_garbage_toc_entry,
    _is_vertical_block,
    _matches_existing_level_pattern,
    _max_body_page,
    _toc_promotion_score,
    _toc_sort_key,
    _try_supplement_or_extend,
    assign_nodes_to_entries,
    is_promoted_source,
    link_toc_to_body,
    promote_body_to_toc,
)
from .tree_build import (  # noqa: F401
    _make_page_of_row,
    _merge_adjacent_titles,
    _subtable_locations,
    build_tree_from_raw,
    construct_json_tree,
    large_block_types,
    main,
    parse_args,
    special_types,
    supplement_source_label_map,
    supplement_types,
)

if __name__ == "__main__":  # preserve CLI entry of the former module
    from .tree_build import main as _main
    _main()
