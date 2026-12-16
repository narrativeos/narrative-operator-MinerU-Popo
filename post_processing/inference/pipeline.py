"""pipeline — split from get_json_tree.py (docs/refactor_giant_files.md)."""

import gc
import inspect
import os
import json
from tqdm import tqdm
import fitz
import time
from chunk_record import content_hash, load_chunk_record, prune_raw_records
from model_utils import *
from table_utils import detect_table_headers, get_visual_last_row_cells_content_with_span_info, get_table_first_data_row_cells_with_span_info, extract_last_coordinates, calculate_table_total_columns, c1a_fallback_cell_list, build_table_merge_prompt
from post_processing.page_type_detect import annotate_blocks_with_page_type, cross_validate_toc_pages, extract_toc_entries_from_blocks, extract_clause_entries_from_blocks, extract_reference_entries_from_blocks, PAGE_TYPE_TOC, PAGE_TYPE_BODY, PAGE_TYPE_COPYRIGHT, PAGE_TYPE_COVER, PAGE_TYPE_REFERENCE, PAGE_TYPE_ANNOUNCEMENT
from post_processing.metadata_extract import extract_copyright_metadata, extract_cover_title, extract_toc_header_title, resolve_document_title
from .chunking import BLOCK_CONTENT_CAP, PEAK_CHARS_PER_TOKEN, PEAK_CLASSES, PEAK_OUTPUT, PEAK_TEMPLATE, _MemoryBudget, _get_default_chunk_size, _mps_efficient_ratio, adaptive_chunk, budgeted_content_cap, cap_block_content, class_prompt_budget, peak_image_target, peak_image_tokens, stack_natural_size
from .filters import _c1a_fallback_for_pair, add_contd, add_image, add_table_merge, add_title, collect_title_pairs, extract_label1, extract_label2, extract_label2_all, filter_contd, filter_image, filter_table_merge, filter_title
from .mineru_types import _build_toc_ranges_from_page_types, _is_page_type, _resolve_page_type
from .parsing import parse_string_notype, parse_string_type
from .records import _try_load_chunk_record, safe_doc_stem, write_raw_record, write_raw_summary
from .rendering import PageImageCache, _MISSING_PAGES, _missing_pages_note, _placeholder_page_image, _render_page_image, concatenate_pdf_pages_with_border


def _maybe_recycle_worker_process() -> None:
    """Let the API worker check the MPS pool between chunks.

    When inference runs inside the worker process (api/services/worker.py),
    the unreclaimable MPS allocator pool can grow past the machine's cap
    *inside* a single large document; the worker then recycles its own
    process (os.execv) so the document restarts from a clean pool — or fails
    it with an actionable error if a restart already proved the document is
    too big for this machine. See worker.maybe_recycle_mid_document().

    No-op (and cheap) when inference runs outside the worker: standalone
    scripts, the desktop app's bundled code copy, test harnesses.
    """
    try:
        from api.services.worker import maybe_recycle_mid_document
    except Exception:
        return
    try:
        maybe_recycle_mid_document()
    except Exception:
        pass


def _extract_pdf_bookmarks(input_label) -> list[dict]:
    """S6 data source: persist the PDF outline into the elements JSON.

    The tree stage (and every retoc replay of this product) reads bookmarks
    from ``raw_data["bookmarks"]`` — one dict per outline entry with the
    title, 1-based destination page and outline level.  Returns [] for
    JSON-source tasks, missing files and PDFs without an outline, so the
    output contract is unchanged when there is nothing to add
    (docs/toc-self-learning-loop.md §2.5).
    """
    path = str(input_label or "")
    if not path.lower().endswith(".pdf") or not os.path.isfile(path):
        return []
    try:
        with fitz.open(path) as doc:
            raw_toc = doc.get_toc(simple=True)
    except Exception:
        return []
    entries: list[dict] = []
    for level, title, page in raw_toc:
        text = str(title).strip()
        if not text:
            continue
        try:
            page_no = int(page)
            level_no = int(level)
        except (TypeError, ValueError):
            continue
        if page_no < 1 or level_no < 1:
            continue
        entries.append({"title": text, "page": page_no, "level": level_no})
    return entries


def main(input_label, ocr_res, output_dir, raw_output_dir=None, progress_callback=None):
    """
    Post-Processing the OCR result of each document

    Args:
        input_label: Document label / PDF path
        ocr_res: OCR results dict keyed by page number
        output_dir: Directory for final output JSON
        raw_output_dir: Optional directory for raw intermediate records
        progress_callback: Optional callable(phase, message) for progress reporting.
            Called at each inference phase boundary with chunk counts.
    """
    # Structured progress: when the callback takes a third parameter it gets a
    # machine-readable data dict alongside the human-readable message (chunk
    # events carry {"current", "total", "tokens"}), so it never has to parse
    # the prose back. Two-parameter callbacks (older callers) keep receiving
    # just phase and message.
    try:
        _callback_params = len(inspect.signature(progress_callback).parameters)
    except (TypeError, ValueError):
        _callback_params = 2

    def _report(phase, message, data=None):
        if not progress_callback:
            return
        if _callback_params >= 3:
            progress_callback(phase, message, data)
        else:
            progress_callback(phase, message)
    doc_stem = safe_doc_stem(input_label)
    raw_doc_dir = os.path.join(raw_output_dir, doc_stem) if raw_output_dir else None

    # One call is one document, so "which pages did this PDF not have" is this document's list rather than every
    # document's since the process started (the process is recycled between documents, but the call is the unit).
    _MISSING_PAGES.clear()

    # Page render cache (borrowed from strata-mlx bylayer: a resource the
    # 2-D workload touches on every row is read once per outer pass). The
    # contd/title/image phases re-walk the same physical pages; without this
    # each phase re-renders every page with fitz.get_pixmap. Rendered pages
    # are stored under output_dir and cleaned with the work dir's TTL.
    page_cache_dir = os.path.join(output_dir, "pages") if output_dir else None
    page_cache = PageImageCache(page_cache_dir, input_label) if page_cache_dir else None

    # Peak quantization (layer 3): a chunk's image class is a pure function
    # of its page span and the rendered page size, so it is known before the
    # prompt is built; the prompt budget is then derived from the class
    # (class_prompt_budget) so every chunk's KV peak lands at PEAK_TARGET
    # (see the PEAK_* block above).
    def _peak_class(span_pages, first_page):
        if page_cache is not None:
            p0 = page_cache.get(first_page)
        elif os.path.isfile(input_label):
            doc = fitz.open(input_label)
            try:
                p0 = _render_page_image(doc, first_page)
            finally:
                doc.close()
        else:
            p0 = _placeholder_page_image()
        natural = stack_natural_size(span_pages, p0.width, p0.height)
        target = peak_image_target(*natural)
        return target, peak_image_tokens(*target)

    def _compressed_peak_class(span_pages, first_page, level):
        """Return a smaller image class for a chunk that needs compression.

        ``level`` 1: drop one class from the natural target (e.g. 736->384).
        ``level`` 2: drop two classes (e.g. 736->160).
        The resulting class has fewer vision tokens, reducing the KV peak
        at the cost of local visual detail in that chunk.
        """
        if page_cache is not None:
            p0 = page_cache.get(first_page)
        elif os.path.isfile(input_label):
            doc = fitz.open(input_label)
            try:
                p0 = _render_page_image(doc, first_page)
            finally:
                doc.close()
        else:
            p0 = _placeholder_page_image()
        natural = stack_natural_size(span_pages, p0.width, p0.height)
        # Walk PEAK_CLASSES descending; drop `level` classes from the one
        # the natural size would land in.
        natural_target = peak_image_target(*natural)
        natural_short = min(natural_target[0], natural_target[1])
        # Find the index of the class the natural size maps to.
        start_idx = len(PEAK_CLASSES) - 1  # default: smallest
        for i, (cs, cl) in enumerate(PEAK_CLASSES):
            if natural_short >= cs:
                start_idx = i
                break
        target_idx = min(start_idx + level, len(PEAK_CLASSES) - 1)
        target = PEAK_CLASSES[target_idx]
        # Ensure the canvas orientation matches the stack orientation.
        if natural_target[0] >= natural_target[1]:
            # landscape: (long, short)
            target = (max(target), min(target))
        else:
            # portrait: (short, long)
            target = (min(target), max(target))
        return target, peak_image_tokens(*target)


    # Measured adaptive chunk sizing (strata-mlx borrow B): the pool
    # headroom and the per-chunk pool growth are measured after every chunk
    # and the next chunk's page count is tuned continuously — shrink when the
    # pool nears the cap, grow when it is sparse — instead of one fixed size
    # with the discrete recycle as the only response. The worker's
    # mid/after-chunk pool checks stay as the backstop.
    def _pool_reading():
        """(headroom GiB, driver GiB) of the MPS pool, or None off MPS /
        when torch cannot answer.

        The cap returned is the EFFICIENT-ZONE ceiling (layer 5):
        recommended_max_memory() * PYTORCH_MPS_HIGH_WATERMARK_RATIO *
        POPO_MPS_EFFICIENT_RATIO. The first factor is the torch allocator's
        hard wall; the second scales it down to the zone where the system
        still runs at full GPU clock without swap or thermal throttling.
        The governor and pre-flight budget use this lower target so they
        shrink/compress BEFORE the pool reaches the degradation zone.
        """
        try:
            import torch
            if not torch.backends.mps.is_available():
                return None
            cap = torch.mps.recommended_max_memory() / 2 ** 30
            raw = os.environ.get("PYTORCH_MPS_HIGH_WATERMARK_RATIO", "").strip()
            try:
                ratio = float(raw) if raw else 0.75
            except ValueError:
                ratio = 0.75
            if not (0.0 < ratio <= 1.0):
                ratio = 0.75
            cap *= ratio
            # Layer 5: scale to the efficient-zone ceiling.
            cap *= _mps_efficient_ratio()
            driver = torch.mps.driver_allocated_memory() / 2 ** 30
        except Exception:
            return None
        if cap <= 0:
            return None
        return cap - driver, driver

    from chunk_governor import ChunkSizeGovernor
    governor = ChunkSizeGovernor(_get_default_chunk_size(), pool_fn=_pool_reading)

    # Pre-flight memory budget (layer 4): before each chunk, estimate whether
    # its KV peak will push the MPS pool past the machine's cap. When it will,
    # the chunk gets a compressed image class (smaller canvas, fewer vision
    # tokens) at the cost of local visual detail.
    memory_budget = _MemoryBudget(_pool_reading)

    _pool_driver = [None]
    _last_peak_tokens = [0]  # set by chunk processors; read by _govern for calibration

    def _govern(gov, rng, t0, phase, over_budget=False):
        """Feed one finished chunk to the size governor.

        The pool growth of the chunk is the driver-memory delta between
        this chunk's end and the previous one (the MPS pool is
        unreclaimable, so consecutive end-of-chunk readings bracket each
        chunk's growth). Without a pool reading (CPU boxes, torch
        unavailable) the governor simply holds its size.
        """
        reading = None
        if gov.pool_fn is not None:
            try:
                reading = gov.pool_fn()
            except Exception:
                reading = None
        headroom = reading[0] if reading else None
        growth = None
        if reading is not None:
            if _pool_driver[0] is not None:
                growth = reading[1] - _pool_driver[0]
            _pool_driver[0] = reading[1]
        pages = max(1, rng[1] - rng[0] + 1)
        prev = gov.size
        gov.observe(pages, time.monotonic() - t0, headroom, growth,
                   force_shrink=over_budget)
        # Calibrate the pre-flight memory budget from this chunk's measured
        # growth and peak token count (layer 4).
        if growth is not None and _last_peak_tokens[0] > 0:
            old_rate = memory_budget._gib_per_1000
            memory_budget.calibrate(_last_peak_tokens[0], growth)
            if memory_budget._gib_per_1000 != old_rate:
                print(f"  [{phase}] Budget calibrated: peak={_last_peak_tokens[0]}tok, "
                      f"growth={growth:.2f}GiB -> rate={memory_budget._gib_per_1000:.2f}GiB/1k "
                      f"(max_peak={memory_budget._max_peak_tokens}tok, "
                      f"headroom={headroom:.1f}GiB)")
        if gov.size != prev:
            msg = (f"chunk size {prev} -> {gov.size}"
                   + (f" (headroom {headroom:.1f} GiB, growth {growth:.1f} GiB)"
                      if headroom is not None else " (no pool reading)"))
            _report(f"{phase}_chunk_size", msg)
            print(f"  [{phase}] {msg}")

    def _chunk_image(pages, target_size=None):
        """The chunk's page image: through the render cache when one is
        active, direct PDF rendering otherwise (standalone callers).
        `target_size` is the peak-quantization class canvas for this chunk."""
        if page_cache is not None:
            return page_cache.concat(pages, target_size=target_size)
        return concatenate_pdf_pages_with_border(input_label, pages,
                                                  target_size=target_size)

    print(os.path.join(output_dir, f"{doc_stem}.json"))
    item = ocr_res
    doc_blocks = []
    doc_pages = []
    title_pages = []
    
    idx = 1
    for page_num, blocks in item.items():
        for block in blocks:
            block['page'] = int(page_num)
            block['id'] = idx
            idx += 1
        doc_blocks.extend(blocks)
    
    for block in doc_blocks:
        block["contd"] = -1
        block["level"] = -1
        block["image"] = -1

    # ── Deterministic caption/footnote pre-linking ──────────────
    # MinerU content_list stores table/image captions inside the table/image
    # item; the reader emits them as separate blocks carrying
    # ``parent_block_id``.  Link them to their parent here so the tree
    # can title the table/image node even if the VLM image task misses the
    # pair.  The VLM task may still override the link afterwards.
    _parent_id_by_sbid: dict[str, int] = {}
    for block in doc_blocks:
        if block.get("type") in ("table", "image", "chart") and block.get("block_id"):
            _parent_id_by_sbid.setdefault(str(block["block_id"]), block["id"])
    for block in doc_blocks:
        psbid = block.get("parent_block_id")
        if (psbid
                and block.get("type") in ("table_caption", "image_caption",
                                          "table_footnote", "image_footnote")):
            parent_id = _parent_id_by_sbid.get(str(psbid))
            if parent_id is not None:
                block["image"] = parent_id

    # ── Page Type Detection (from MinerU page_type annotations) ──
    _report("page_type", "Reading MinerU page_type annotations...")
    
    # Build page_types dict (page → Popo type) from MinerU page_type on each block.
    # MinerU page_type is per-page, so all blocks on the same page share the same value.
    # Also considers page_type_secondary for mixed pages (e.g. toc+copyright).
    page_types: dict[int, str] = {}
    missing_count = 0
    for block in doc_blocks:
        pg = block.get("page", 0)
        if pg in page_types:
            continue
        mineru_pt = block.get("mineru_page_type", "")
        mineru_pt_sec = block.get("mineru_page_type_secondary", "")
        if mineru_pt or mineru_pt_sec:
            page_types[pg] = _resolve_page_type(mineru_pt, mineru_pt_sec)
        else:
            missing_count += 1
    
    if missing_count:
        _report("page_type", f"WARNING: {missing_count} pages have no MinerU page_type (block 0 sampled)")

    # MinerU sometimes mislabels TOC pages (e.g. a single-page GB-standard
    # "目 次" page as "half_title", or table-heavy body pages as "toc").
    # Cross-validate MinerU's annotations against the layout/content heuristic:
    # add strong TOC pages MinerU missed, demote sparse header-less toc ranges.
    # Falls back to full heuristic detection when MinerU labelled no toc page.
    if cross_validate_toc_pages(doc_blocks, page_types):
        _report("page_type", "TOC page cross-validation applied (MinerU annotations refined by heuristic)")

    annotate_blocks_with_page_type(doc_blocks, page_types)

    # Derive TOC page ranges from pages marked as "toc" by MinerU.
    # Group consecutive toc pages into ranges (preserving dual-TOC logic).
    toc_ranges = _build_toc_ranges_from_page_types(page_types)

    # TOC entry extraction runs on the normalized blocks (MinerU 4.x
    # middle_json.json is the only input; there is no content_list.json).
    toc_blocks_for_extraction = doc_blocks
    # ── Split off sub-TOC ranges (e.g. 条文说明 section TOC) ─────────
    # A short TOC range appearing well after the main TOC belongs to a
    # back-matter section (条文说明/附录), not the document's main TOC.
    # Its entries duplicate the main chapters at later pages, so they must
    # NOT be merged into the main TOC (that would pollute it).  Instead we
    # keep those blocks aside and extract them separately into
    # ``back_matter_toc_entries`` so the back-matter section's own TOC is
    # still captured (stored in toc["back_matter_toc"] downstream).
    back_matter_start = None  # first page of the back-matter section (if any)
    back_matter_toc_blocks: list[dict] = []
    if len(toc_ranges) > 1:
        main_end = toc_ranges[0][1]
        sub_ranges = [
            r for r in toc_ranges[1:]
            if r[2] == "brief_toc" and r[0] > main_end + 10
        ]
        if sub_ranges:
            back_matter_start = min(r[0] for r in sub_ranges)
            sub_pages = {pg for r in sub_ranges for pg in range(r[0], r[1] + 1)}
            before = len(toc_blocks_for_extraction)
            # Keep the sub-TOC blocks aside for separate extraction, then
            # drop them from the main TOC extraction set.
            back_matter_toc_blocks = [
                b for b in toc_blocks_for_extraction
                if b.get("page", 0) in sub_pages
            ]
            toc_blocks_for_extraction = [
                b for b in toc_blocks_for_extraction
                if b.get("page", 0) not in sub_pages
            ]
            _report(
                "page_type",
                "Splitting sub-TOC range(s) "
                + ", ".join(f"p{r[0]}-{r[1]}" for r in sub_ranges)
                + f" out of main TOC extraction "
                f"({before - len(toc_blocks_for_extraction)} blocks set aside)",
            )

    if toc_ranges:
        toc_info = ", ".join(f"p{r[0]}-{r[1]}({r[2]})" for r in toc_ranges)
        _report("page_type", f"TOC detected: {toc_info}")
    else:
        _report("page_type", "No TOC detected")

    # ── Existing VLM tasks ──────────────────────────────────────
    contd = add_contd(filter_contd(doc_blocks))
    title = add_title(filter_title(doc_blocks))

    image_judge_blocks, large_block_linking = filter_image(doc_blocks)
    image = add_image(image_judge_blocks)
    
    # Text Truncation Analysis with Dynamic Chunking
    chunk_iter = adaptive_chunk(parse_string_notype(contd),
            size_provider=governor.next_size)
    contd_over = [False]   # set by _process_chunk_contd when the budget floor is hit
    _report("contd_start", "Text truncation analysis (adaptive chunking)")
    results = []

    def _process_chunk_contd(chunk_index, rng, chunk, input_label, results):
        """Process a single chunk sequentially to avoid OOM from concurrent GPU inference."""
        pages = list(set([block['page'] for block in chunk]))
        pages = sorted([page for page in pages if rng[0] <= page <= rng[1]])
        target_size, img_tokens = _peak_class(len(pages), pages[0])

        # Pre-flight memory budget check (layer 4): estimate whether this
        # chunk's KV peak will push the MPS pool past the machine's cap.
        # If it will, compress the image class (smaller canvas, fewer
        # vision tokens) at the cost of local visual detail.
        est_peak = PEAK_TEMPLATE + img_tokens + PEAK_OUTPUT["contd"]
        # Add a rough text token estimate (the actual text is built below,
        # but the image+template+output dominate the peak for most chunks).
        est_text_tokens = int(len(chunk) * BLOCK_CONTENT_CAP / PEAK_CHARS_PER_TOKEN)
        est_peak += est_text_tokens
        fits, _headroom, _est_growth, compress_level = memory_budget.check(est_peak)
        if not fits and compress_level > 0:
            target_size, img_tokens = _compressed_peak_class(len(pages), pages[0], compress_level)
            print(f"  [contd] Pre-flight: chunk {chunk_index+1} COMPRESSED "
                  f"(peak~{est_peak}tok, headroom={_headroom:.1f}GiB, "
                  f"est_growth={_est_growth:.1f}GiB) -> "
                  f"level {compress_level}, image {target_size[0]}x{target_size[1]} "
                  f"({img_tokens} vision tok)")
        else:
            status = "OK" if fits else "SKIP(no pool)"
            hr = f"{_headroom:.1f}GiB" if _headroom is not None else "n/a"
            print(f"  [contd] Pre-flight: chunk {chunk_index+1} {status} "
                  f"(peak~{est_peak}tok, headroom={hr}, "
                  f"est_growth={_est_growth:.1f}GiB, "
                  f"max_seen={memory_budget._max_peak_tokens}tok, "
                  f"rate={memory_budget._gib_per_1000:.1f}GiB/1k)")

        cap, over = budgeted_content_cap(chunk,
                                         budget=class_prompt_budget(img_tokens, "contd"))
        contd_over[0] = over
        texts = []
        for block in chunk:
            texts.append(f"<|id|>{block['id']}<|page|>{block['page']}<|box|>{block['box']}<|content|>{cap_block_content(block['content'], cap)}")
        text = '\n'.join(texts)
        text = '<image>\nTruncation Detection: ' + text

        # Resume support: if this chunk was already inferred by a previous
        # attempt of this task (e.g. before a mid-document process recycle),
        # replay its stored result instead of re-running the VLM.
        chash = content_hash("contd", text)
        cached = _try_load_chunk_record(raw_doc_dir, "contd", chunk_index, text, chash)
        if cached is not None:
            print(f"  [contd] Reusing cached chunk {chunk_index+1}/{governor.total} (pages {rng[0]}-{rng[1]})")
            for pair in cached.get("parsed") or []:
                if pair not in results:
                    results.append(pair)
            return

        base64_image = _chunk_image(pages, target_size=target_size)

        # Record the actual peak token count for memory budget calibration.
        actual_text_tokens = int(len(text) / PEAK_CHARS_PER_TOKEN)
        _last_peak_tokens[0] = PEAK_TEMPLATE + actual_text_tokens + img_tokens + PEAK_OUTPUT["contd"]

        def _token_cb(count):
            _report("contd_chunk_token", f"{chunk_index+1}/{governor.total}:{count}",
                    {"current": chunk_index + 1, "total": governor.total, "tokens": count})
            # Mid-chunk pool check: a single chunk can grow the MPS pool
            # faster than the 4 GiB boundary margin (observed: +7 GiB in one
            # chunk), so the after-chunk check alone cannot catch a
            # mid-generation OOM. The hook is throttled to one real check per
            # 5 s inside the worker; no-op outside the worker.
            _maybe_recycle_worker_process()
        raw_response = popo_generate(text, base64_image, token_progress_callback=_token_cb,
                                     max_new_tokens=PEAK_OUTPUT["contd"])
        id_pairs = extract_label1(raw_response.replace('<|from|>','<|src_id|>').replace('<|to|>','<|tgt_id|>'))
        write_raw_record(raw_doc_dir, "contd", chunk_index, rng, pages, text, raw_response, id_pairs)
        for pair in id_pairs:
            if pair not in results:
                results.append(pair)
        
        # Clean up memory after each chunk to prevent OOM
        del base64_image, text, raw_response
        clean_memory()
        gc.collect()

    # Process chunks sequentially (not concurrently) to prevent GPU memory exhaustion
    for idx, (rng, chunk) in enumerate(chunk_iter):
        governor.total = max(governor.total, idx + 1)
        _report("contd_chunk", f"{idx+1}/{governor.total}",
                {"current": idx + 1, "total": governor.total})
        print(f"  [contd] Processing chunk {idx+1} (pages {rng[0]}-{rng[1]})")
        t0 = time.monotonic()
        _process_chunk_contd(idx, rng, chunk, input_label, results)
        _govern(governor, rng, t0, "contd", over_budget=contd_over[0])
        prune_raw_records(raw_doc_dir)
        _maybe_recycle_worker_process()

    texts = []
    for pair in results:
        texts.append(f"<|src_id|>{pair['src_id']}<|tgt_id|>{pair['tgt_id']}")
    contd_output = '\n'.join(texts)
    
    _report("contd_done", "Text truncation complete")

    # Title Hierarchy Analysis with Dynamic Chunking
    chunk_iter = adaptive_chunk(parse_string_notype(title),
            size_provider=governor.next_size)
    title_over = [False]   # set by _process_chunk_title when the budget floor is hit
    _report("title_start", "Title hierarchy analysis (adaptive chunking)")
    order_res = {}
    results = []

    def _run_title_slice(chunk_index, chunk, input_label):
        """One title VLM call for a block slice (upstream issue #5 split into
        its own unit so the truncation retry can call it on halves).

        Returns ``(id_pairs, returned_ids)``: extract_label2's pairs plus
        extract_label2_all's id set for the completeness check.
        """
        pages = list(set([block['page'] for block in chunk]))
        pages = sorted([page for page in pages if rng[0] <= page <= rng[1]])
        target_size, img_tokens = _peak_class(len(pages), pages[0])

        # Pre-flight memory budget check (layer 4) for the title phase.
        est_peak = PEAK_TEMPLATE + img_tokens + PEAK_OUTPUT["title"]
        est_text_tokens = int(len(chunk) * BLOCK_CONTENT_CAP / PEAK_CHARS_PER_TOKEN)
        est_peak += est_text_tokens
        fits, _headroom, _est_growth, compress_level = memory_budget.check(est_peak)
        if not fits and compress_level > 0:
            target_size, img_tokens = _compressed_peak_class(len(pages), pages[0], compress_level)
            print(f"  [title] Pre-flight: chunk {chunk_index+1} COMPRESSED "
                  f"(peak~{est_peak}tok, headroom={_headroom:.1f}GiB, "
                  f"est_growth={_est_growth:.1f}GiB) -> "
                  f"level {compress_level}, image {target_size[0]}x{target_size[1]} "
                  f"({img_tokens} vision tok)")
        else:
            status = "OK" if fits else "SKIP(no pool)"
            hr = f"{_headroom:.1f}GiB" if _headroom is not None else "n/a"
            print(f"  [title] Pre-flight: chunk {chunk_index+1} {status} "
                  f"(peak~{est_peak}tok, headroom={hr}, "
                  f"est_growth={_est_growth:.1f}GiB, "
                  f"max_seen={memory_budget._max_peak_tokens}tok, "
                  f"rate={memory_budget._gib_per_1000:.1f}GiB/1k)")

        cap, over = budgeted_content_cap(chunk,
                                         budget=class_prompt_budget(img_tokens, "title"))
        title_over[0] = title_over[0] or over
        texts = []
        for block in chunk:
            texts.append(f"<|id|>{block['id']}<|page|>{block['page']}<|box|>{block['box']}<|content|>{cap_block_content(block['content'], cap)}")
        text = '\n'.join(texts)
        text = '<image>\nTitle Level Analysis: ' + text

        # Resume support: replay a previously completed title chunk instead of
        # re-running the VLM (see _process_chunk_contd).
        chash = content_hash("title", text)
        cached = _try_load_chunk_record(raw_doc_dir, "title", chunk_index, text, chash)
        if cached is not None:
            print(f"  [title] Reusing cached chunk {chunk_index+1}/{governor.total} (pages {rng[0]}-{rng[1]})")
            cached_pairs = cached.get("parsed") or []
            cached_ids = {p["id"] for p in extract_label2_all(cached.get("raw_response") or "")}
            if not cached_ids:
                cached_ids = {p["id"] for p in cached_pairs}
            return cached_pairs, cached_ids

        base64_image = _chunk_image(pages, target_size=target_size)

        # Record the actual peak token count for memory budget calibration.
        actual_text_tokens = int(len(text) / PEAK_CHARS_PER_TOKEN)
        _last_peak_tokens[0] = PEAK_TEMPLATE + actual_text_tokens + img_tokens + PEAK_OUTPUT["title"]

        def _token_cb(count):
            _report("title_chunk_token", f"{chunk_index+1}/{governor.total}:{count}",
                    {"current": chunk_index + 1, "total": governor.total, "tokens": count})
            # Mid-chunk pool check (see _process_chunk_contd): a single chunk
            # can push the MPS pool past the boundary margin mid-generation.
            _maybe_recycle_worker_process()
        raw_response = popo_generate(text, base64_image, token_progress_callback=_token_cb,
                                     max_new_tokens=PEAK_OUTPUT["title"])
        id_pairs = extract_label2(raw_response)
        all_parsed = extract_label2_all(raw_response)
        # Issue #5 metadata: make an incomplete response identifiable on disk.
        _expected_ids = {block["id"] for block in chunk}
        _missing_ids = sorted(_expected_ids - {p["id"] for p in all_parsed})
        write_raw_record(raw_doc_dir, "title", chunk_index, rng, pages, text, raw_response, id_pairs,
                         extra={"complete": not _missing_ids,
                                "expected_count": len(_expected_ids),
                                "returned_count": len(all_parsed),
                                "missing_ids": _missing_ids})

        # Clean up memory after each chunk to prevent OOM
        del base64_image, text, raw_response
        clean_memory()
        gc.collect()
        return id_pairs, {p["id"] for p in all_parsed}

    def _process_chunk_title(chunk_index, rng, chunk, input_label, order_res):
        """Process a single chunk sequentially to avoid OOM from concurrent GPU inference.

        A truncated title response (issue #5: raw output ends mid-label,
        e.g. '<|id|>821<|level|>') used to be accepted silently and the
        missing titles were absorbed into the previous section by
        build_tree. collect_title_pairs now detects the incompleteness
        against the chunk's expected ids and halves+retries the slice.
        """
        order_res[rng[0]+rng[1]] = collect_title_pairs(
            lambda sub: _run_title_slice(chunk_index, sub, input_label), chunk)

    # Process chunks sequentially (not concurrently) to prevent GPU memory exhaustion
    for idx, (rng, chunk) in enumerate(chunk_iter):
        governor.total = max(governor.total, idx + 1)
        _report("title_chunk", f"{idx+1}/{governor.total}",
                {"current": idx + 1, "total": governor.total})
        print(f"  [title] Processing chunk {idx+1} (pages {rng[0]}-{rng[1]})")
        t0 = time.monotonic()
        _process_chunk_title(idx, rng, chunk, input_label, order_res)
        _govern(governor, rng, t0, "title", over_budget=title_over[0])
        prune_raw_records(raw_doc_dir)
        _maybe_recycle_worker_process()
    
    # Chunk level Synchronization
    order_res = dict(sorted(order_res.items()))
    for key, id_pairs in order_res.items():
        bias = []
        for pair in id_pairs:
            idx = pair['id']
            for exist in results:
                if idx == exist["id"]:
                    if pair['level'] < 0 or exist['level'] < 0:
                        pair['level'] = -1
                        exist['level'] = -1
                    else:
                        bias.append(pair['level'] - exist['level'])
                        pair['level'] = exist['level']
                    break
        
        avg_bias = round(sum(bias) / len(bias)) if len(bias) > 0 else 0
        for pair in id_pairs:
            idx = pair['id']
            ext_flag = False
            for exist in results:
                if idx == exist["id"]:
                    ext_flag =True
                    if pair['level'] != exist['level']:
                        print(f"Level Alert!!!")
                        print(id_pairs)
                    break
            if not ext_flag:
                pair['level'] = pair['level'] - avg_bias if pair['level'] > 0 else pair['level']
                results.append(pair)

    texts = []
    for pair in results:
        texts.append(f"<|id|>{pair['id']}<|level|>{pair['level']}")      
    title_output = '\n'.join(texts)
    
    _report("title_done", "Title hierarchy complete")

    # Association Analysis with Dynamic Chunking
    chunk_iter = adaptive_chunk(parse_string_type(image),
            size_provider=governor.next_size)
    image_over = [False]   # set by _process_chunk_image when the budget floor is hit
    _report("image_start", "Image-text association (adaptive chunking)")
    results = []

    def _process_chunk_image(chunk_index, rng, chunk, input_label, results):
        """Process a single chunk sequentially to avoid OOM from concurrent GPU inference."""
        pages = list(set([block['page'] for block in chunk]))
        pages = sorted([page for page in pages if rng[0] <= page <= rng[1]])
        target_size, img_tokens = _peak_class(len(pages), pages[0])
        cap, over = budgeted_content_cap(chunk,
                                         budget=class_prompt_budget(img_tokens, "image"))
        image_over[0] = over
        texts = []
        for block in chunk:
            texts.append(f"<|id|>{block['id']}<|type|>{block['type']}<|page|>{block['page']}<|box|>{block['box']}<|content|>{cap_block_content(block['content'], cap)}")
        text = '\n'.join(texts)
        text = '<image>\nImage-Text Correlation Analysis: ' + text

        # Resume support: replay a previously completed image chunk instead of
        # re-running the VLM (see _process_chunk_contd).
        chash = content_hash("image", text)
        cached = _try_load_chunk_record(raw_doc_dir, "image", chunk_index, text, chash)
        if cached is not None:
            print(f"  [image] Reusing cached chunk {chunk_index+1}/{governor.total} (pages {rng[0]}-{rng[1]})")
            for pair in cached.get("parsed") or []:
                if pair not in results:
                    results.append(pair)
            return

        base64_image = _chunk_image(pages, target_size=target_size)

        def _token_cb(count):
            _report("image_chunk_token", f"{chunk_index+1}/{governor.total}:{count}",
                    {"current": chunk_index + 1, "total": governor.total, "tokens": count})
            # Mid-chunk pool check (see _process_chunk_contd): a single chunk
            # can push the MPS pool past the boundary margin mid-generation.
            _maybe_recycle_worker_process()
        raw_response = popo_generate(text, base64_image, token_progress_callback=_token_cb,
                                     max_new_tokens=PEAK_OUTPUT["image"])
        id_pairs = extract_label1(raw_response)
        write_raw_record(raw_doc_dir, "image", chunk_index, rng, pages, text, raw_response, id_pairs)
        for pair in id_pairs:
            if pair not in results:
                results.append(pair)
        
        # Clean up memory after each chunk to prevent OOM
        del base64_image, text, raw_response
        clean_memory()
        gc.collect()

    # Process chunks sequentially (not concurrently) to prevent GPU memory exhaustion
    for idx, (rng, chunk) in enumerate(chunk_iter):
        governor.total = max(governor.total, idx + 1)
        _report("image_chunk", f"{idx+1}/{governor.total}",
                {"current": idx + 1, "total": governor.total})
        print(f"  [image] Processing chunk {idx+1} (pages {rng[0]}-{rng[1]})")
        t0 = time.monotonic()
        _process_chunk_image(idx, rng, chunk, input_label, results)
        _govern(governor, rng, t0, "image", over_budget=image_over[0])
        prune_raw_records(raw_doc_dir)
        _maybe_recycle_worker_process()

    texts = []
    for pair in results:
        texts.append(f"<|src_id|>{pair['src_id']}<|tgt_id|>{pair['tgt_id']}")
        
    image_output = '\n'.join(texts)
    
    _report("image_done", "Image-text association complete")

    contd_label = extract_label1(contd_output)
    title_label = extract_label2(title_output)
    image_label = extract_label1(image_output)
    
    for label_pair in contd_label:
        try:
            doc_blocks[label_pair["src_id"]]["contd"] = label_pair["tgt_id"] + 1
        except Exception as e:
            print(e)
    for label_pair in image_label:
        try:
            doc_blocks[label_pair["src_id"]]["image"] = label_pair["tgt_id"] + 1
        except Exception as e:
            print(e)
    for label_pair in title_label:
        try:
            doc_blocks[label_pair["id"]]["level"] = label_pair["level"]
        except Exception as e:
            print(e)

    for src, tgt in large_block_linking.items():
        doc_blocks[src]["image"] = tgt + 1

    # ============================================================
    # Table Merge Detection (text-only, EVAL-style prompt)
    # ============================================================
    for block in doc_blocks:
        if block["type"] == "table":
            block["table_merge"] = -1

    def _process_table_merge_pair(chunk_index, mi):
        """Process a single table merge pair sequentially."""
        prompt = add_table_merge(
            mi["upper_row_ss"], mi["lower_row_ss"],
            caption1=mi.get("caption1", ""), caption2=mi.get("caption2", ""),
            col_count1=mi.get("col_count1", 0), col_count2=mi.get("col_count2", 0),
        )
        raw_output = ""
        try:
            raw_output = popo_generate(prompt, None)
            cell_list = extract_last_coordinates(raw_output)
            rule_override = False
            if not (cell_list and isinstance(cell_list, list) and len(cell_list) > 0):
                # Rule-level fallback (Luokou p6->p7): the model rejected a
                # pair that is structurally a C1a row-group boundary split.
                # An all-zero merge is safe for this pattern (pure row
                # concatenation), so override the rejection.
                fallback = _c1a_fallback_for_pair(doc_blocks, mi)
                if fallback is not None:
                    cell_list = fallback
                    rule_override = True
                    print(f"  [table_merge] C1a rule fallback: model rejected but pair is a "
                          f"strong row-group-boundary candidate; overriding with all-zero "
                          f"cell_list ({len(cell_list)} cells)")
            write_raw_record(
                raw_doc_dir,
                "table_merge",
                chunk_index,
                None,
                [],
                prompt,
                raw_output,
                cell_list,
                extra={
                    "table1_idx": mi["table1_idx"],
                    "table2_idx": mi["table2_idx"],
                    "rule_override": rule_override,
                },
            )
            if cell_list and isinstance(cell_list, list) and len(cell_list) > 0:
                doc_blocks[mi["table1_idx"]]["table_merge"] = doc_blocks[mi["table2_idx"]]["id"]
                doc_blocks[mi["table2_idx"]]["table_merge"] = doc_blocks[mi["table1_idx"]]["id"]
                doc_blocks[mi["table1_idx"]]["cell_list"] = cell_list
                doc_blocks[mi["table2_idx"]]["cell_list"] = cell_list
                if rule_override:
                    doc_blocks[mi["table1_idx"]]["cell_list_source"] = "c1a_rule_fallback"
                    doc_blocks[mi["table2_idx"]]["cell_list_source"] = "c1a_rule_fallback"
        except Exception as e:
            print(f"Table merge error: {e}")
        finally:
            # Clean up memory
            del prompt, raw_output
            clean_memory()
            gc.collect()

    merge_inputs = filter_table_merge(doc_blocks)
    if merge_inputs:
        # Process table merges sequentially to prevent OOM
        for idx, mi in enumerate(merge_inputs):
            print(f"  [table_merge] Processing pair {idx+1}/{len(merge_inputs)}")
            _process_table_merge_pair(idx, mi)

    # ── TOC Entry Extraction (regex, no VLM) ────────────────────
    toc_entries = []
    # Always attempt TOC extraction if we have toc_blocks_for_extraction with page_type=toc
    # Even if toc_ranges is empty, there may be toc pages detected from content_list
    has_toc_blocks = any(b.get("page_type") == PAGE_TYPE_TOC for b in toc_blocks_for_extraction)
    if toc_ranges or has_toc_blocks:
        _report("toc_extract", f"Extracting TOC entries from {len(toc_ranges)} range(s) + {sum(1 for b in toc_blocks_for_extraction if b.get('page_type') == PAGE_TYPE_TOC)} toc blocks...")
        toc_entries = extract_toc_entries_from_blocks(toc_blocks_for_extraction)
        _report("toc_extract", f"Extracted {len(toc_entries)} TOC entries")
        with_page = sum(1 for e in toc_entries if e["page"] > 0)
        print(f"  [toc] {len(toc_entries)} entries, {with_page} with page numbers")
    else:
        _report("toc_extract", "No TOC blocks found, skipping extraction")
    # Debug: log final toc state
    print(f"  [toc] Final toc_entries count: {len(toc_entries)}")
    print(f"  [toc] toc_ranges: {toc_ranges}")
    print(f"  [toc] has_toc_blocks: {has_toc_blocks}")

    # ── Back-matter section TOC extraction (e.g. 条文说明) ─────────
    # The sub-TOC blocks set aside above belong to a back-matter section
    # (条文说明/附录) that carries its own TOC.  Extract those entries
    # separately so the section's TOC is captured without polluting the
    # main TOC.  Stored in toc["back_matter_toc_entries"] and normalized +
    # stored in toc["back_matter_toc"] by align_toc_and_body.
    back_matter_toc_entries: list[dict] = []
    if back_matter_toc_blocks:
        back_matter_toc_entries = extract_toc_entries_from_blocks(back_matter_toc_blocks)
        _report(
            "toc_extract",
            f"Extracted {len(back_matter_toc_entries)} back-matter TOC entries "
            f"(条文说明/section TOC)",
        )
        print(f"  [toc] {len(back_matter_toc_entries)} back-matter TOC entries")

    # ── Clause-level (X.0.Y) entry extraction ────────────────────
    # GB standard clauses are numbered paragraphs (not headings) that the
    # document's TOC doesn't list.  Extract them from body text blocks so the
    # final TOC has a second level.  Stored separately (clause_entries) and
    # merged into the final TOC by align_toc_and_body (with page conversion).
    clause_entries = extract_clause_entries_from_blocks(
        toc_blocks_for_extraction, max_page=back_matter_start
    )
    if clause_entries:
        _report("toc_extract", f"Extracted {len(clause_entries)} clause entries (L2)")
        print(f"  [toc] {len(clause_entries)} clause entries (L2)")


    # ── Reference Entry Extraction (regex, no VLM) ─────────────
    ref_entries = []
    ref_blocks_for_extraction = toc_blocks_for_extraction  # reuse content_list blocks if available
    ref_pages = [pg for pg, pt in page_types.items() if pt == PAGE_TYPE_REFERENCE]
    if ref_pages:
        _report("ref_extract", f"Extracting reference entries from {len(ref_pages)} page(s)...")
        ref_entries = extract_reference_entries_from_blocks(ref_blocks_for_extraction)
        _report("ref_extract", f"Extracted {len(ref_entries)} reference entries")
        typed = sum(1 for e in ref_entries if e.get("ref_type"))
        print(f"  [ref] {len(ref_entries)} entries, {typed} with type tags")

    # ── Copyright Metadata Extraction (regex, no VLM) ───────────
    # Use _is_page_type to also capture mixed pages (e.g. toc+copyright)
    copyright_metadata = {}
    copyright_blocks = [b for b in doc_blocks if _is_page_type(b, PAGE_TYPE_COPYRIGHT)]
    if copyright_blocks:
        _report("metadata", f"Extracting copyright metadata from {len(copyright_blocks)} blocks...")
        copyright_metadata = extract_copyright_metadata(copyright_blocks)
        field_count = len(copyright_metadata)
        _report("metadata", f"Extracted {field_count} metadata fields")
        print(f"  [metadata] {field_count} fields: {sorted(copyright_metadata.keys())}")

    # ── Document Title Resolution (multi-source, no VLM) ────────
    # Extract title candidates from cover, TOC headers, and CIP data
    # Use _is_page_type to also capture mixed pages (e.g. cover+copyright)
    cover_blocks = [b for b in doc_blocks if _is_page_type(b, PAGE_TYPE_COVER)]
    cover_title = extract_cover_title(cover_blocks) if cover_blocks else None

    # TOC header blocks: prefer content_list (has header blocks), fallback to doc_blocks
    toc_header_title = extract_toc_header_title(toc_blocks_for_extraction)

    cip_title = copyright_metadata.get("title")

    resolved_title = resolve_document_title(
        cip_title=cip_title,
        cover_title=cover_title,
        toc_header_title=toc_header_title,
    )
    _report("metadata", f"Title resolved: '{resolved_title['title']}' (source={resolved_title['source']})")
    print(f"  [title] '{resolved_title['title']}' (source: {resolved_title['source']})")

    # Merge resolved title into copyright metadata
    if resolved_title.get("title"):
        copyright_metadata["title"] = resolved_title["title"]
        copyright_metadata["title_source"] = resolved_title["source"]
        copyright_metadata["title_aliases"] = resolved_title.get("aliases", [])
        copyright_metadata["title_confidence"] = resolved_title.get("confidence", "")

    # ── Bilingual TOC: primary language + per-language summary ─────
    # The primary language is the one with the most entries (tiebreaker: the
    # language that appears first in reading order).  Downstream (align_toc_and_
    # body) drives the tree with the primary-language TOC and stores the
    # secondary language separately in toc["secondary_toc"].
    _lang_counts: dict[str, int] = {}
    _lang_first_index: dict[str, int] = {}
    for _i, _e in enumerate(toc_entries):
        _lang = _e.get("language", "unknown")
        _lang_counts[_lang] = _lang_counts.get(_lang, 0) + 1
        if _lang not in _lang_first_index:
            _lang_first_index[_lang] = _i
    if _lang_counts:
        toc_primary_language = min(
            _lang_counts, key=lambda l: (-_lang_counts[l], _lang_first_index[l])
        )
    else:
        toc_primary_language = None
    toc_language_summary: dict[str, dict] = {}
    for _lang in _lang_counts:
        _pages = [
            e["page"] for e in toc_entries
            if e.get("language") == _lang and e.get("page", 0) > 0
        ]
        toc_language_summary[_lang] = {
            "count": _lang_counts[_lang],
            "start_page": min(_pages) if _pages else None,
            "end_page": max(_pages) if _pages else None,
        }

    # Strip internal working fields (underscore-prefixed: TOC-block bbox
    # coords, line-split flags).  They are consumed only by the extraction
    # stage in page_type_detect and must not leak into the output contract.
    for _entry_list in (toc_entries, clause_entries, back_matter_toc_entries, ref_entries):
        for _entry in _entry_list or []:
            for _key in [k for k in _entry if k.startswith("_")]:
                _entry.pop(_key, None)

    # ── Write output ────────────────────────────────────────────
    output_data = {
        "blocks": doc_blocks,
        "toc": {
            "ranges": [
                {"start": r[0], "end": r[1], "type": r[2]}
                for r in toc_ranges
            ],
            "entries": toc_entries,
            "primary_language": toc_primary_language,
            "languages": toc_language_summary,
            "page_types": {
                str(k): v for k, v in sorted(page_types.items())
                if v != PAGE_TYPE_BODY
            },
        },
    }
    if clause_entries:
        output_data["toc"]["clause_entries"] = clause_entries
    if back_matter_toc_entries:
        output_data["toc"]["back_matter_toc_entries"] = back_matter_toc_entries
    # Store the back-matter section's first page so downstream promotion can
    # skip the back matter's own sections (their numbering restarts at 1 and
    # would otherwise leak into the main TOC as spurious entries).
    if back_matter_start is not None:
        output_data["toc"]["back_matter_start"] = back_matter_start
    if ref_entries:
        output_data["reference"] = {"entries": ref_entries}
    if copyright_metadata:
        output_data["metadata"] = copyright_metadata
    pdf_bookmarks = _extract_pdf_bookmarks(input_label)
    if pdf_bookmarks:
        output_data["bookmarks"] = pdf_bookmarks

    write_raw_summary(
        raw_doc_dir,
        {
            "input_label": input_label,
            "output_json": os.path.join(output_dir, f"{doc_stem}.json"),
            "contd_output": contd_output,
            "title_output": title_output,
            "image_output": image_output,
            "contd_label": contd_label,
            "title_label": title_label,
            "image_label": image_label,
            "table_merge_candidates": merge_inputs,
            "toc_entries_count": len(toc_entries),
        },
    )

    output_json_path = os.path.join(output_dir, f"{doc_stem}.json")
    tmp_json_path = output_json_path + ".tmp"
    # Remove any stale target/tmp left by a prior interrupted run so leftover
    # bytes can never be mistaken for (or mixed with) the current result.
    for _stale in (output_json_path, tmp_json_path):
        try:
            os.remove(_stale)
        except FileNotFoundError:
            pass
    # Write to a temp file and fsync, then validate BEFORE the atomic rename so
    # the final file is never left in a corrupt/partial state (which would make
    # the downstream json.loads fail with "Extra data: ...").
    with open(tmp_json_path, 'w', encoding='utf-8') as f:
        json.dump(output_data, f, ensure_ascii=False, indent=4)
        f.flush()
        os.fsync(f.fileno())
    with open(tmp_json_path, 'r', encoding='utf-8') as f:
        _written_text = f.read()
    try:
        json.loads(_written_text)
    except json.JSONDecodeError as exc:
        try:
            os.remove(tmp_json_path)
        except OSError:
            pass
        raise ValueError(
            f"Corrupt inference output while writing {output_json_path}: {exc}"
        ) from exc
    os.replace(tmp_json_path, output_json_path)

    # Document-level GC: free accumulated memory after processing entire document
    # This helps release memory that Python's allocator may have retained during
    # the document processing (base64 images, BeautifulSoup trees, etc.)
    gc.collect()

    # Said last, after the structure it did not spoil: which pages had no picture because the PDF was only part of
    # what the OCR had seen.
    note = _missing_pages_note()
    if note:
        print(note)
        print(f"[pages] this document's OCR reports {len(ocr_res)} pages")


if __name__ == "__main__":
    output_dir = ""
    input_file = ""
    os.makedirs(output_dir, exist_ok=True)
    with open(input_file, 'r', encoding='utf-8') as f:
        data = json.load(f)
    for input_label, ocr_res in tqdm(data.items()):
        main(input_label, ocr_res, output_dir)
