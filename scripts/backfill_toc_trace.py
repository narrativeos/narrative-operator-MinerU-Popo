#!/usr/bin/env python3
"""Offline backfill of TOC traceability fields for existing popo_result.json artifacts.

.. deprecated::
    Operates on legacy-format artifacts (``*_content_list.json`` +
    ``*_middle.json``) and legacy tree field names (``mineru_block_ids``,
    int ``block_id`` in TOC entries).  MinerU 4.x outputs use
    ``middle_json.json`` and the new field names (``block_ids``,
    ``block_index``), so this script does NOT apply to them.  Kept for
    backfilling pre-4.x artifacts only.

The pipeline (before the traceability fix) dropped the MinerU block UUID when
building extraction blocks, so clause (X.0.Y) TOC entries carry no
block_id / source_block_id / node_ids and no entries carry origin.  This
script reconstructs the extraction blocks from the persisted MinerU
artifacts (content_list.json + middle.json) and backfills:

  - clause entries: block_id, source_block_id, bbox, origin,
                    node_ids, body_block_ids, orphan_node_ids, page_range
  - all other entries: origin (raw TOC line / raw body heading)

The MinerU UUID (content_list ``block_id``) is the only reliable bridge
between the three ID spaces: content_list items, middle.json para_blocks
and tree ``mineru_block_ids``.

Usage:
    python3 scripts/backfill_toc_trace.py <project_dir> [--dry-run] [--output PATH]

where <project_dir> is a TraceView project directory containing:
    popo/popo_result.json
    mineru/<doc>/<backend>/<doc>_content_list.json
    mineru/<doc>/<backend>/<doc>_middle.json
"""

import argparse
import glob
import json
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "post_processing"))

from page_type_detect import (  # noqa: E402
    PAGE_TYPE_BODY,
    PAGE_TYPE_TOC,
    annotate_blocks_with_page_type,
    extract_clause_entries_from_blocks,
)
from get_json_tree import (  # noqa: E402
    _compute_page_offset,
    _link_clause_entries_to_tree,
)

# ── Replicated from post_processing/inference.py (heavy imports there) ──

_MINERU_TO_POPO_PAGE_TYPE = {
    "cover": "cover", "copyright": "copyright", "preface": "preface",
    "toc": "toc", "body": "body", "appendix": "appendix", "reference": "reference",
    "half_title": "cover", "colophon": "cover", "back_cover": "cover",
    "acknowledgment": "preface", "chapter_start": "body", "image_dominant": "body",
    "blank": "body", "index": "appendix", "glossary": "appendix",
    "title_page": "cover", "announcement": "preface", "publication_info": "copyright",
    "foreword": "preface", "normative_references": "reference",
}


def _map_mineru_page_type(mineru_pt: str) -> str:
    pt = (mineru_pt or "").strip().lower()
    if not pt:
        return PAGE_TYPE_BODY
    return _MINERU_TO_POPO_PAGE_TYPE.get(pt, PAGE_TYPE_BODY)


def _resolve_page_type(mineru_pt: str, mineru_pt_sec: str) -> str:
    pt = (mineru_pt or "").strip().lower()
    pt_sec = (mineru_pt_sec or "").strip().lower()
    if pt == "toc" or pt_sec == "toc":
        return PAGE_TYPE_TOC
    return _map_mineru_page_type(mineru_pt)


def _build_toc_ranges_from_page_types(page_types: dict[int, str]) -> list[tuple[int, int, str]]:
    toc_pages = sorted(pg for pg, pt in page_types.items() if pt == PAGE_TYPE_TOC)
    if not toc_pages:
        return []
    ranges = []
    start = prev = toc_pages[0]
    for pg in toc_pages[1:]:
        if pg == prev + 1:
            prev = pg
        else:
            label = "full_toc" if (prev - start) >= 3 else "brief_toc"
            ranges.append((start, prev, label))
            start = prev = pg
    label = "full_toc" if (prev - start) >= 3 else "brief_toc"
    ranges.append((start, prev, label))
    return ranges


def content_list_to_blocks(cl_data: list[dict]) -> list[dict]:
    """Mirror of inference._content_list_to_blocks (incl. source_block_id)."""
    blocks = []
    for i, item in enumerate(cl_data):
        if not isinstance(item, dict):
            continue
        page = item.get("page_idx", 0) + 1
        bbox_raw = item.get("bbox", [0, 0, 0, 0])
        bbox = [v / 1000 for v in bbox_raw] if bbox_raw else [0, 0, 0, 0]
        blocks.append({
            "id": i,
            "type": str(item.get("type", "text")),
            "content": str(item.get("text", item.get("content", ""))),
            "page": page,
            "bbox": bbox,
            "contd": -1,
            "level": item.get("text_level") or -1,
            "image": -1,
            "mineru_page_type": item.get("page_type", "") or "",
            "mineru_page_type_secondary": item.get("page_type_secondary", "") or "",
            "source_block_id": item.get("block_id") or None,
            "source_block_ids": item.get("block_ids") or (
                [item["block_id"]] if item.get("block_id") else []
            ),
        })
    return blocks


def find_artifacts(project_dir: str) -> tuple[str, str, str]:
    """Locate popo_result.json, content_list.json and middle.json."""
    result_path = os.path.join(project_dir, "popo", "popo_result.json")
    if not os.path.isfile(result_path):
        raise FileNotFoundError(f"popo_result.json not found: {result_path}")

    def _find(patterns: list[str]) -> str:
        for pat in patterns:
            cands = glob.glob(os.path.join(project_dir, "mineru", pat), recursive=True)
            if cands:
                cands.sort(key=lambda p: (0 if "hybrid_auto" in p else 1, len(p)))
                return cands[0]
        raise FileNotFoundError(f"no match for {patterns} under {project_dir}/mineru")

    cl_path = _find(["**/hybrid_auto/*_content_list.json",
                     "**/vlm/*_content_list.json", "**/*_content_list.json"])
    mid_path = _find(["**/hybrid_auto/*_middle.json", "**/*_middle.json"])
    return result_path, cl_path, mid_path


def build_extraction_blocks(cl_data: list[dict]) -> tuple[list[dict], int | None]:
    """Reconstruct extraction blocks exactly as the pipeline does.

    Returns (blocks, back_matter_start): blocks have page_type annotated
    and sub-TOC (back-matter) pages removed.
    """
    blocks = content_list_to_blocks(cl_data)
    cl_page_types: dict[int, str] = {}
    for blk in blocks:
        pg = blk.get("page", 0)
        if pg in cl_page_types:
            continue
        if blk.get("mineru_page_type") or blk.get("mineru_page_type_secondary"):
            cl_page_types[pg] = _resolve_page_type(
                blk.get("mineru_page_type", ""), blk.get("mineru_page_type_secondary", "")
            )
    annotate_blocks_with_page_type(blocks, cl_page_types)

    toc_ranges = _build_toc_ranges_from_page_types(cl_page_types)
    back_matter_start = None
    if len(toc_ranges) > 1:
        main_end = toc_ranges[0][1]
        sub_ranges = [r for r in toc_ranges[1:]
                      if r[2] == "brief_toc" and r[0] > main_end + 10]
        if sub_ranges:
            back_matter_start = min(r[0] for r in sub_ranges)
            sub_pages = {pg for r in sub_ranges for pg in range(r[0], r[1] + 1)}
            blocks = [b for b in blocks if b.get("page", 0) not in sub_pages]
    return blocks, back_matter_start


def _norm(s: str) -> str:
    """Normalize for fuzzy line matching.

    Drops LaTeX math segments (``$...$``) first — OCR/cleaning may mangle or
    drop them differently in the title vs the raw line (e.g. title
    ``$\\mathrm_6$`` vs line ``$\\mathrm{SF}_6$``) — then spaces and dots.
    """
    s = re.sub(r"\$[^$]*\$", "", s or "")
    return re.sub(r"[\s\u3000·．.]", "", s)


def backfill_origin_for_entry(entry: dict, blocks: list[dict]) -> bool:
    """Fill ``origin`` on a non-clause entry.  Returns True if filled."""
    if entry.get("origin"):
        return False
    source = entry.get("source", "")
    if source in ("body_promoted", "toc_supplement", "toc_extension"):
        entry["origin"] = entry.get("title", "")
        return True
    if source == "original":
        # Find the raw TOC line: the entry's block (content_list index)
        # contains the line the title was cleaned from.
        bid = entry.get("block_id")
        title = _norm(entry.get("title", ""))
        candidates = []
        if isinstance(bid, int) and 0 <= bid < len(blocks):
            candidates = [blocks[bid]]
        for b in candidates:
            for line in str(b.get("content", "")).splitlines():
                if title and title in _norm(line):
                    entry["origin"] = line.strip()
                    return True
        # Fallback: any TOC block line containing the title.
        for b in blocks:
            if b.get("page_type") != PAGE_TYPE_TOC:
                continue
            for line in str(b.get("content", "")).splitlines():
                if title and title in _norm(line):
                    entry["origin"] = line.strip()
                    return True
    return False


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("project_dir", help="TraceView project directory")
    ap.add_argument("--dry-run", action="store_true",
                    help="report what would change without writing")
    ap.add_argument("--output", default=None,
                    help="write to this path instead of in place")
    args = ap.parse_args()

    result_path, cl_path, mid_path = find_artifacts(args.project_dir)
    print(f"popo_result : {result_path}")
    print(f"content_list: {cl_path}")
    print(f"middle.json : {mid_path}")

    with open(result_path, encoding="utf-8") as f:
        result = json.load(f)
    with open(cl_path, encoding="utf-8") as f:
        cl_data = json.load(f)
    with open(mid_path, encoding="utf-8") as f:
        mid_data = json.load(f)

    tree = result["result"]["tree"]
    entries = result["result"]["toc"]["entries"]

    # Old artifacts predate the node field renames.  Two generations exist:
    #   - pre-5bdb8ee: MinerU UUIDs under ``source_block_ids``, int ids under
    #     ``block_ids``
    #   - 5bdb8ee..:   MinerU UUIDs under ``block_ids``, int ids under
    #     ``popo_block_ids``
    # Current schema: ``mineru_block_ids`` (UUIDs) + ``block_index`` (ints).
    # Migrate in memory so _link_clause_entries_to_tree can resolve UUIDs
    # (node_ids are left untouched — TOC entries still reference the
    # original ids).
    def _migrate_node_fields(node):
        if "source_block_ids" in node:
            node["block_index"] = node.get("block_ids", [])
            node["mineru_block_ids"] = node.pop("source_block_ids")
            node.pop("block_ids", None)
        elif "popo_block_ids" in node:
            node["block_index"] = node.pop("popo_block_ids")
            node["mineru_block_ids"] = node.get("block_ids", [])
            node.pop("block_ids", None)
        for child in node.get("children", []):
            _migrate_node_fields(child)
    _migrate_node_fields(tree)

    blocks, back_matter_start = build_extraction_blocks(cl_data)
    print(f"extraction blocks: {len(blocks)}, back_matter_start: {back_matter_start}")

    # ── Re-extract clauses with traceability (same code as pipeline) ──
    fresh = extract_clause_entries_from_blocks(blocks, max_page=back_matter_start)
    fresh_by_num = {e["numbering"]: e for e in fresh}
    print(f"fresh clause entries: {len(fresh)}")

    # ── Backfill clause entries ──────────────────────────────────
    clause_entries = [e for e in entries if e.get("source") == "clause"]
    matched = unmatched = 0
    for ce in clause_entries:
        fe = fresh_by_num.get(ce.get("numbering", ""))
        if fe is None:
            unmatched += 1
            continue
        ce["block_id"] = fe["block_id"]
        ce["source_block_id"] = fe.get("source_block_id")
        ce["bbox"] = fe.get("bbox")
        ce["origin"] = fe.get("origin")
        if fe.get("clause_supplemented"):
            ce["clause_supplemented"] = True
        if fe.get("clause_inferred"):
            ce["clause_inferred"] = True
        matched += 1
    print(f"clause entries: {len(clause_entries)}, matched: {matched}, unmatched: {unmatched}")

    # ── Link clauses to tree nodes (node_ids / body_block_ids / page_range) ──
    offset = _compute_page_offset([e for e in entries if e.get("source") != "clause"])
    print(f"page offset (printed -> pdf): {offset}")
    _link_clause_entries_to_tree(tree, entries, offset)
    linked = sum(1 for ce in clause_entries if ce.get("node_ids"))
    print(f"clause entries linked to tree nodes: {linked}/{len(clause_entries)}")

    # ── Backfill origin on all other entries ─────────────────────
    origin_filled = 0
    for e in entries:
        if e.get("source") != "clause" and backfill_origin_for_entry(e, blocks):
            origin_filled += 1
    no_origin = [e.get("title", "") for e in entries if not e.get("origin")]
    print(f"origin filled on non-clause entries: {origin_filled}; still missing: {len(no_origin)}")
    if no_origin:
        for t in no_origin[:10]:
            print(f"  - {t}")

    # ── Write back ───────────────────────────────────────────────
    if args.dry_run:
        print("\n[dry-run] no files written")
    else:
        out_path = args.output or result_path
        if out_path == result_path:
            shutil.copy2(result_path, result_path + ".bak")
            print(f"backup: {result_path}.bak")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(f"wrote: {out_path}")

    # ── Verification: full traceability chain for clause 3.0.1 ───
    print("\n=== verification: clause 3.0.1 ===")
    ce = next((e for e in clause_entries if e.get("numbering") == "3.0.1"), None)
    if ce is None:
        print("clause 3.0.1 not found")
        return 1
    print(f"toc entry      : {json.dumps(ce, ensure_ascii=False)}")
    sid = ce.get("source_block_id")
    cl_item = next((c for c in cl_data if c.get("block_id") == sid), None)
    if cl_item:
        print(f"content_list   : idx={cl_data.index(cl_item)} page_idx={cl_item.get('page_idx')} "
              f"bbox={cl_item.get('bbox')} text={str(cl_item.get('text'))[:60]!r}")
    else:
        print("content_list   : NOT FOUND")
    mid_block = None
    for page in mid_data.get("pdf_info", []):
        for b in page.get("para_blocks", []):
            if b.get("block_id") == sid:
                mid_block = (page.get("page_idx"), b)
                break
        if mid_block:
            break
    if mid_block:
        pg, b = mid_block
        print(f"middle.json    : page_idx={pg} bbox={b.get('bbox')} type={b.get('type')}")
    else:
        print("middle.json    : NOT FOUND")
    node = next((n for n in _iter_nodes(tree) if n.get("node_id") in ce.get("node_ids", [])), None)
    if node:
        print(f"tree node      : {node.get('node_id')} title={node.get('title')!r} "
              f"mineru_block_ids={node.get('mineru_block_ids')} "
              f"block_index={node.get('block_index')} "
              f"page={ (node.get('location') or [{}])[0].get('page') }")
    else:
        print("tree node      : NOT FOUND")
    return 0


def _iter_nodes(tree: dict):
    yield tree
    for c in tree.get("children", []):
        yield from _iter_nodes(c)


if __name__ == "__main__":
    sys.exit(main())
