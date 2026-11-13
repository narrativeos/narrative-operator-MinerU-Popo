"""mineru types — split from get_json_tree.py (docs/refactor_giant_files.md)."""

from model_utils import *
from post_processing.page_type_detect import annotate_blocks_with_page_type, cross_validate_toc_pages, extract_toc_entries_from_blocks, extract_clause_entries_from_blocks, extract_reference_entries_from_blocks, PAGE_TYPE_TOC, PAGE_TYPE_BODY, PAGE_TYPE_COPYRIGHT, PAGE_TYPE_COVER, PAGE_TYPE_REFERENCE, PAGE_TYPE_ANNOUNCEMENT


# ── MinerU page_type → Popo page_type mapping ────────────────────
# MinerU outputs 16 page types (PageType enum); Popo uses 7.
# This function maps the richer MinerU set into Popo's coarser categories.

_MINERU_TO_POPO_PAGE_TYPE: dict[str, str] = {
    # Direct 1:1 mappings
    "cover": "cover",
    "copyright": "copyright",
    "preface": "preface",
    "toc": "toc",
    "body": "body",
    "appendix": "appendix",
    "reference": "reference",
    # MinerU-specific → Popo coarse categories
    "half_title": "cover",
    "colophon": "cover",
    "back_cover": "cover",
    "acknowledgment": "preface",
    "chapter_start": "body",
    "image_dominant": "body",
    "blank": "body",
    "index": "appendix",
    "glossary": "appendix",
    # v2.2 new page types (standard documents: GB/JB national/industry standards)
    "title_page": "cover",            # 扉页: standard name + number + structured fields
    "announcement": PAGE_TYPE_ANNOUNCEMENT,        # 发布公告页: "第X号" announcement
    "publication_info": "copyright",  # 出版信息页: publisher/address/price metadata
    "foreword": "preface",            # 前言页: foreword + revision notes + drafting units
    "normative_references": "reference",  # 引用标准页: "规范性引用文件" list
}


def _map_mineru_page_type(mineru_pt: str) -> str:
    """Map a MinerU page_type string to the corresponding Popo page type.

    Unknown values default to PAGE_TYPE_BODY with a warning.
    Empty strings are treated as missing and also default to PAGE_TYPE_BODY.
    """
    pt = (mineru_pt or "").strip().lower()
    if not pt:
        return PAGE_TYPE_BODY
    mapped = _MINERU_TO_POPO_PAGE_TYPE.get(pt)
    if mapped is None:
        print(f"  [page_type] WARNING: unknown MinerU page_type={pt!r}, defaulting to body")
        return PAGE_TYPE_BODY
    return mapped


def _resolve_page_type(mineru_pt: str, mineru_pt_sec: str) -> str:
    """Resolve the final Popo page type considering both primary and secondary MinerU types.

    For mixed pages (e.g. toc+copyright), MinerU sets page_type to the dominant type
    and page_type_secondary to the secondary type. If either indicates "toc", the page
    should be treated as TOC for proper directory extraction.

    Priority order:
    1. If primary is "toc" → toc
    2. If secondary is "toc" → toc (mixed page containing TOC)
    3. Otherwise use the primary page type
    """
    pt = (mineru_pt or "").strip().lower()
    pt_sec = (mineru_pt_sec or "").strip().lower()
    
    # If primary is toc, use it directly
    if pt == "toc":
        return PAGE_TYPE_TOC
    
    # If secondary is toc, this is a mixed page containing TOC content
    if pt_sec == "toc":
        return PAGE_TYPE_TOC
    
    # Otherwise use the primary page type
    return _map_mineru_page_type(mineru_pt)


def _is_page_type(block: dict, target_type: str) -> bool:
    """Check if a block's page matches target_type, considering both primary and secondary types.

    For mixed pages (e.g. toc+copyright), MinerU may set page_type to the dominant type
    and page_type_secondary to the secondary type. This function checks both so that
    copyright metadata can be extracted from mixed pages like toc+copyright.
    """
    pt = (block.get("page_type") or "").strip().lower()
    pt_sec = (block.get("mineru_page_type_secondary") or "").strip().lower()
    target = target_type.strip().lower()
    return pt == target or pt_sec == target


def _build_toc_ranges_from_page_types(page_types: dict[int, str]) -> list[tuple[int, int, str]]:
    """Derive TOC page ranges from per-page type annotations.

    Groups consecutive pages whose type starts with "toc" into contiguous ranges.
    Returns list of (start_page, end_page, range_label) tuples.
    """
    toc_pages = sorted(pg for pg, pt in page_types.items() if pt == PAGE_TYPE_TOC)
    if not toc_pages:
        return []

    ranges: list[tuple[int, int, str]] = []
    start = toc_pages[0]
    prev = start

    for pg in toc_pages[1:]:
        if pg == prev + 1:
            prev = pg
        else:
            label = "full_toc" if (prev - start) >= 3 else "brief_toc"
            ranges.append((start, prev, label))
            start = pg
            prev = pg
    label = "full_toc" if (prev - start) >= 3 else "brief_toc"
    ranges.append((start, prev, label))
    return ranges
