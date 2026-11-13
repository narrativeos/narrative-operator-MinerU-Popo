import copy
import gc
import hashlib
import inspect
import os
import sys
import json
import re
import ast
from collections import OrderedDict
from tqdm import tqdm
from PIL import Image, ImageDraw, ImageFont
import fitz
from concurrent.futures import ThreadPoolExecutor, as_completed
import asyncio
import time
import threading
import base64
import io
import traceback
from bs4 import BeautifulSoup
from chunk_record import content_hash, load_chunk_record, prune_raw_records
from model_utils import *


def _bbox_to_judge_coords(bbox: list) -> list[str]:
    """Convert a normalized [x0, y0, x1, y1] bbox (0-1) to the VLM judge's
    1000-scale string coords, swapping the axis order to [y0, x0, y1, x1]
    (the PDF/printed-page convention the judge prompt expects).

    Centralized so the axis swap is defined in one place instead of being
    copy-pasted at every judge-block construction site.
    """
    return [str(int(bbox[1] * 1000)), str(int(bbox[0] * 1000)),
            str(int(bbox[3] * 1000)), str(int(bbox[2] * 1000))]


# Device-specific default chunk sizes for memory optimization
# MPS (macOS) uses smaller chunks to reduce peak memory and provide finer progress updates
# CUDA uses larger chunks for throughput
# CPU uses medium chunks as a balance
def _get_default_chunk_size():
    """Get default chunk size based on detected device.
    
    MPS (macOS): 4 pages per chunk (small for memory efficiency; with 8
    pages a single chunk grew the unreclaimable MPS pool by 7+ GiB on a
    329-page document and OOMed mid-chunk)
    CPU: 5 pages per chunk (smallest, CPU is slowest)
    CUDA: 50 pages per chunk (large for throughput)
    """
    device = get_device()
    env_value = os.environ.get("POPO_CHUNK_SIZE")
    if env_value is not None:
        return int(env_value)
    if device == "mps":
        return 4
    elif device == "cpu":
        return 5
    else:  # cuda
        return 50

def _get_default_overlap():
    """Get default overlap. Always 1 to handle page breaks between chunks."""
    return 1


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

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'data_engine'))
from table_merge_filter import filter_table_merge_candidates, _get_caption_for_table
from table_utils import (
    detect_table_headers,
    get_visual_last_row_cells_content_with_span_info,
    get_table_first_data_row_cells_with_span_info,
    extract_last_coordinates,
    calculate_table_total_columns,
    c1a_fallback_cell_list,
    build_table_merge_prompt,
)

# Import page type detection (heuristic, no VLM needed)
from post_processing.page_type_detect import (
    annotate_blocks_with_page_type,
    cross_validate_toc_pages,
    extract_toc_entries_from_blocks,
    extract_clause_entries_from_blocks,
    extract_reference_entries_from_blocks,
    PAGE_TYPE_TOC,
    PAGE_TYPE_BODY,
    PAGE_TYPE_COPYRIGHT,
    PAGE_TYPE_COVER,
    PAGE_TYPE_REFERENCE,
    PAGE_TYPE_ANNOUNCEMENT,
)

# Import copyright page metadata extraction (regex, no VLM needed)
from post_processing.metadata_extract import (
    extract_copyright_metadata,
    extract_cover_title,
    extract_toc_header_title,
    resolve_document_title,
)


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


def _placeholder_page_image():
    """Stand-in page when the PDF is missing: a small white image."""
    return Image.new('RGB', (100, 100), color='white')


# Page numbers the blocks named that this run's PDF does not contain. An OCR run over PART of a book carries the
# book's page numbers while the file beside it holds a slice of them (218 numbered pages, a 38-page PDF), so these
# are hit constantly rather than once - which is why they are collected and said once, and why the first one does
# not end the document.
_MISSING_PAGES: set = set()


def _blank_page_image(page_num, size=None):
    """A page with nothing on it but its number.

    What to show when the page the blocks point at is not in this file: the model reads that number off the picture
    to keep the pages apart, so it stays drawn, and the text of the page comes from the blocks in the prompt either
    way. `size` is the page the blank stands in for, so the image-class arithmetic (peak quantization) treats it as
    a page and not as a thumbnail.
    """
    w, h = size if size else (595, 842)          # A4 at 72 dpi when there is no page here to copy
    img = Image.new('RGB', (max(int(w), 64), max(int(h), 64)), color='white')
    draw = ImageDraw.Draw(img)
    font_size = int(min(img.size) * 0.1)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", font_size)
    except Exception:
        font = ImageFont.load_default()
    draw.text((10, 10), str(page_num), fill=(255, 0, 0), font=font)
    return img


def missing_pages_summary():
    """One short clause naming the pages this PDF does not have, or "" when it has them all.

    For a row the user reads: the task's progress line, where a sentence does not fit.
    """
    if not _MISSING_PAGES:
        return ""
    pages = sorted(_MISSING_PAGES)
    span = f" ({pages[0]}-{pages[-1]})" if len(pages) > 1 else ""
    return f"{len(pages)} page(s) not in this PDF{span}"


def _missing_pages_note():
    """One line about a partial document, or nothing when every page was there."""
    if not _MISSING_PAGES:
        return None
    pages = sorted(_MISSING_PAGES)
    span = f"{pages[0]}-{pages[-1]}" if len(pages) > 1 else str(pages[0])
    return (f"[pages] the OCR names pages {span} that are not in this PDF - {len(pages)} page(s) rendered as "
            f"blank pages carrying their number; the visual pass sees the text of those pages only")


def _render_page_image(doc, page_num):
    """Render one PDF page (0-based doc index) to a PIL image with its
    1-based page number drawn in the top-left corner.

    A number past the end of the file is a partial document, not a broken one: the
    pages that exist still render, and the ones that do not become blank pages with
    their number on them.
    """
    if page_num < 1 or page_num > doc.page_count:
        _MISSING_PAGES.add(page_num)
        size = None
        if doc.page_count:
            rect = doc[doc.page_count - 1].rect          # the size of a page this file does have
            size = (rect.width, rect.height)
        return _blank_page_image(page_num, size)
    page = doc[page_num - 1]
    pix = page.get_pixmap()
    img_data = pix.tobytes("jpeg")
    img = Image.open(io.BytesIO(img_data))

    draw = ImageDraw.Draw(img)

    avg_cell_size = (page.rect.width + page.rect.height) / 2
    font_size = int(avg_cell_size * 0.1)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", font_size)
    except:
        font = ImageFont.load_default()
    draw.text((10, 10), str(page_num), fill=(255, 0, 0), font=font)

    return img



def concatenate_pdf_pages_with_border(doc_label, pages, border_width=5, border_color='black',
                                      target_size=None):
    """Filter related pages and synthesize them"""
    pdf_path = doc_label

    # If PDF file doesn't exist, return a placeholder white image
    if not os.path.isfile(pdf_path):
        placeholder = _placeholder_page_image()
        buffered = io.BytesIO()
        placeholder.save(buffered, format="JPEG")
        return base64.b64encode(buffered.getvalue()).decode('utf-8')

    doc = fitz.open(pdf_path)
    try:
        pil_images = [
            _render_page_image(doc, page_num)
            for page_num in (pages if pages else [1])
        ]
    finally:
        doc.close()

    return concatenate_page_images(pil_images, border_width, border_color,
                                    target_size=target_size)


termination_chars = {
    ".",
    "。",
    "?",
    "!",
    "？",
    "！",
    "¿",
    "¡",
    "؟",
    "ฯ",
    "۔",
    ":",   
    "：",
    "……",
    ";",
    "；"
}

close_chars = {
    "’",
    "”",
    "'",
    "\"",
    "）",
    "」",
    "】",
    "]",
    ")",
}

termination_pattern = "[" + re.escape("".join(termination_chars)) + "]"

def get_tail_sentence(text):
    """Get the last sentence"""
    if not text.strip():
        return text.strip()
    parts = re.split(termination_pattern, text)
    parts = [p.strip() for p in parts if p.strip()]
    return parts[-1] if parts else text.strip()

def get_head_sentence(text):
    """Get the first sentence"""
    if not text.strip():
        return text.strip()
    match = re.search(termination_pattern, text)
    if match:
        end_index = match.end()
        return text[:end_index].strip()
    else:
        return text.strip()

def is_list_item(s):
    """Judge if the text is a preifx of a list item"""

    pattern = r'''
        ^
        (?:
            # 1. 2. or 1) 2)
            \d+[\.\)] | 
            \d+） | 
            \d+．| 
            \d+、|
            # (1) (2)
            \(\d+\) |
            \([a-z]\) |
            \([A-Z]\) |
            （\d+） |
            # A. B. or A) B)
            [A-Z][\.\)] | 
            # a. b. or a) b)
            [a-z][\.\)] | 
            # CN number（一、 二、）
            [一二三四五六七八九十百千万]+、 | 
            \([一二三四五六七八九十百千万]+\) | 
            （一二三四五六七八九十百千万]+） | 
            # ① ② ③
            [①-⑳㉑-㉟] | 
            # • ▪ ▫
            [•▪▫] | 
            # Ⅰ. Ⅱ. Ⅲ.
            [IVXLCDM]+\. |
            - |
            \$ |
            \\t |
            [\[\(「【（] |
            # CN section
            第[一二三四五六七八九十百千万][条节章]
        )
        \s*                    
    '''

    return re.match(pattern, s, re.IGNORECASE | re.VERBOSE) is not None

def merge_rules(str1, str2):
    """Heuristics of text termination, prefix and length"""
    if not str1 or not str2:
        return False

    str1_trimmed = str1.strip()
    if str1_trimmed and str1_trimmed[-1] in termination_chars:
        return False
    if len(str1_trimmed) > 1 and str1_trimmed[-1] in close_chars and str1_trimmed[-2] in termination_chars:
        return False
    
    if len(str1) < 10:
        return False
    
    if is_list_item(str2):
        return False
    
    if "\t" in str1 or "\t" in str2:
        return False

    if str1[0].isdigit() and str2[0].isdigit():
        return False

    return True

def filter_contd(blocks):
    """Filter input for Text Truncation Analysis"""
    potential_idx = []
    judge_blocks = []
    valid_pairs = {}
    for i, block in enumerate(blocks):
        if block["type"] in ["text", "list_item"]:
            for pos in range(i+1, len(blocks)):
                if 'equation' in blocks[pos]['type'] or 'title' in blocks[pos]['type']:
                    break
                if blocks[pos]['type'] in ["text", "list_item"] and merge_rules(block["content"], blocks[pos]['content']):
                    if i not in potential_idx:
                        potential_idx.append(i)
                    if pos not in potential_idx:
                        potential_idx.append(pos)
                    valid_pairs[i] = pos
                    break
    
    for i in potential_idx:
        text = blocks[i]['content']
        bbox = blocks[i]['bbox']
        head = get_head_sentence(text)
        tail = get_tail_sentence(text)
        text_short = head if head == tail else head + ' ... ' + tail
        text_short = text_short if len(text_short) <= 103 else text_short[:50] + '...' + text_short[-50:]
        judge_blocks.append({'idx': i, 'content': text_short, 'page':blocks[i]['page'], 'bbox': _bbox_to_judge_coords(bbox)})

    return judge_blocks


def filter_title(blocks, tol = 0.05):
    """Filter input for Title Hierarchy Analysis"""
    judge_blocks = []
    res = []
    for i, block in enumerate(blocks):
        bbox = blocks[i]['bbox']
        if block["type"] in ["title", "TOC-title", "section-title"]:
            judge_blocks.append({'idx': i, 'content': blocks[i]['content'][:50], 'page':blocks[i]['page'], 'bbox': _bbox_to_judge_coords(bbox)})

    return judge_blocks

def check_overlap(visual_blocks, large_blocks):
    judge_blocks = []
    large_block_linking = {}
    for i, block in visual_blocks.items():
        flag = True
        bbox = block["bbox"]
        for j, lblock in large_blocks.items():
            lbbox = lblock["bbox"]
            if (block["type"] in ['image', 'chart', 'image_footnote', 'image_caption', 'figure', 'fig-title', 'fig-caption']) and (bbox[0] >= 0.95*lbbox[0] and bbox[1] >= 0.95*lbbox[1] and bbox[2] <= 1.05*lbbox[2] and bbox[3] <= 1.05*lbbox[3]):
                large_block_linking[i] = j
                flag = False
                break
        if flag:
            typ = block['type']
            if typ in ['image_block', 'chart', 'figure']:
                typ = 'image'
            elif typ in ["title", "TOC-title", "section-title"]:
                typ = 'title'
            elif typ in ['fig-title', 'fig-caption']:
                typ = 'image_caption'
            elif typ in ['tab-title', 'tab-caption']:
                typ = 'table_caption'
            content =  "None" if typ in ['image', 'table'] else block['content']
            judge_blocks.append({'idx': i, 'type': typ, 'content': content[:50], 'page':block['page'], 'bbox': _bbox_to_judge_coords(bbox)})
    return judge_blocks, large_block_linking

def filter_image(blocks, tol = 0.05):
    """Filter input for Text-Image Association Analysis"""
    visual_blocks = {}
    large_blocks = {}
    res = []
    for i, block in enumerate(blocks):
        if block["type"] == 'seal':
            block["type"] = 'image'
        if block["type"] in ['image_block', 'image', 'table', 'chart', 'table_footnote', 'image_footnote', 'table_caption', 'image_caption', "title", "TOC-title", "section-title", 'figure', 'fig-title', 'fig-caption', 'tab-title', 'tab-caption']:
            visual_blocks[i] = block
        if block["type"] in ['image_block']:
            large_blocks[i] = block

    judge_blocks, exist_linking = check_overlap(visual_blocks, large_blocks)

    return judge_blocks, exist_linking

def filter_table_merge(blocks):
    """Filter input for Table Merge Detection.

    Finds adjacent-page table pairs that pass pre-LLM screening,
    and prepares the row data needed for the merge prompt.

    Returns:
        list of dicts: [{"table1_idx": int, "table2_idx": int,
                          "upper_row_ss": list, "lower_row_ss": list}]
    """
    tables_by_page = {}
    for i, block in enumerate(blocks):
        if block["type"] == "table":
            page = block["page"]
            if page not in tables_by_page:
                tables_by_page[page] = []
            tables_by_page[page].append(i)

    if len(tables_by_page) < 2:
        return []

    merge_inputs = []
    sorted_pages = sorted(tables_by_page.keys())

    for p_idx in range(len(sorted_pages) - 1):
        page1 = sorted_pages[p_idx]
        page2 = sorted_pages[p_idx + 1]
        if page2 != page1 + 1:
            continue

        table1_idx = tables_by_page[page1][-1]
        table2_idx = tables_by_page[page2][0]

        can_merge, reason = filter_table_merge_candidates(blocks, table1_idx, table2_idx)
        if not can_merge:
            continue

        try:
            soup1 = BeautifulSoup(blocks[table1_idx].get("content", ""), "html.parser")
            soup2 = BeautifulSoup(blocks[table2_idx].get("content", ""), "html.parser")
        except Exception:
            continue

        if not soup1.find_all("tr") or not soup2.find_all("tr"):
            continue

        header_rows, _, _ = detect_table_headers(soup1, soup2)
        upper_row_ss = get_visual_last_row_cells_content_with_span_info(soup1)
        lower_row_ss = get_table_first_data_row_cells_with_span_info(soup2, header_rows)
        merge_inputs.append({
            "table1_idx": table1_idx,
            "table2_idx": table2_idx,
            "upper_row_ss": upper_row_ss,
            "lower_row_ss": lower_row_ss,
            "caption1": _get_caption_for_table(blocks, table1_idx) or "",
            "caption2": _get_caption_for_table(blocks, table2_idx) or "",
            "col_count1": calculate_table_total_columns(soup1),
            "col_count2": calculate_table_total_columns(soup2),
        })

    return merge_inputs

def _c1a_fallback_for_pair(doc_blocks, mi):
    """All-zero cell_list if the pair is a strong C1a candidate, else None.

    Rule-level fallback for the known C1a misjudgment pattern (Luokou p6->p7):
    the model rejects a cross-page continuation that is split exactly at a
    row-group boundary (no cell cut across the page break). For this pattern
    the all-zero merge is structurally safe — pure row concatenation, no cell
    text concatenation — so the rejection can be overridden.

    See docs/table_merge_followup_training.md §4.6.
    """
    try:
        soup1 = BeautifulSoup(doc_blocks[mi["table1_idx"]].get("content", ""), "html.parser")
        soup2 = BeautifulSoup(doc_blocks[mi["table2_idx"]].get("content", ""), "html.parser")
    except Exception:
        return None
    if not soup1.find_all("tr") or not soup2.find_all("tr"):
        return None
    header_rows, _, _ = detect_table_headers(soup1, soup2)
    return c1a_fallback_cell_list(soup1, soup2, header_rows)

def add_contd(judge_blocks):
    input_list = []
    output_list = []
    for block in judge_blocks:
        input_list.append(f"<|id|>{block['idx']}<|page|>{block['page']}<|box|>{' '.join(block['bbox'])}<|content|>{block['content']}")
    input_txt = '\n'.join(input_list)
    
    return f"<image>\nTruncation Detection: {input_txt}"

def add_title(judge_blocks):
    input_list = []
    output_list = []
    for block in judge_blocks:
        input_list.append(f"<|id|>{block['idx']}<|page|>{block['page']}<|box|>{' '.join(block['bbox'])}<|content|>{block['content']}")
    input_txt = '\n'.join(input_list)
    
    return f"<image>\nTitle Level Analysis: {input_txt}"

def add_image(judge_blocks):
    input_list = []
    output_list = []
    for block in judge_blocks:
        input_list.append(f"<|id|>{block['idx']}<|type|>{block['type']}<|page|>{block['page']}<|box|>{' '.join(block['bbox'])}<|content|>{block['content']}")
    input_txt = '\n'.join(input_list)

    return f"<image>\nImage-Text Correlation Analysis: {input_txt}"

def add_table_merge(upper_row_ss, lower_row_ss, caption1="", caption2="", col_count1=0, col_count2=0):
    # Delegate to the canonical prompt builder (single source of truth shared
    # with retraining data generation — see data_engine/table_utils.py).
    return build_table_merge_prompt(
        upper_row_ss, lower_row_ss,
        caption1=caption1, caption2=caption2,
        col_count1=col_count1, col_count2=col_count2,
    )

def extract_label1(s):

    result = []
    for line in s.strip().split('\n'):
        try:
            if not line:
                continue
            src_part, tgt_part = line.split("<|tgt_id|>")
            src_id = src_part.split("<|src_id|>")[1]
            tgt_id = tgt_part
            result.append({"src_id": int(src_id), "tgt_id": int(tgt_id)})
        except Exception:
            pass
    if not result and s.strip():
        print(f"[warn] extract_label1: failed to parse model output ({len(s)} chars): {s[:200]!r}")
    return result

def extract_label2(s):

    result = []
    for line in s.strip().split('\n'):
        try:
            if not line:
                continue
            id_part, level_part = line.split("<|level|>")
            idx = id_part.split("<|id|>")[1]
            level = level_part
            if int(level) >= 0:
                result.append({"id": int(idx), "level": int(level)})
        except Exception:
            pass
    if not result and s.strip():
        print(f"[warn] extract_label2: failed to parse model output ({len(s)} chars): {s[:200]!r}")
    return result

# ---------------------------------------------------------------------------
# Per-chunk prompt budget (Layer 1 of the page/image control algorithm).
#
# The MPS pool grows to the high-water mark of the largest single inference
# and is never returned to the OS (pytorch/pytorch#145374). The image side
# of every chunk is already normalized by POPO_IMAGE_MAX_DIM, but the TEXT
# side is proportional to the number of blocks in the chunk, which varies
# ~40x across chunks of dense documents (measured on the 2019 Shandong
# yearbook: 320..12596 chars per contd prompt). Unbounded prompt length
# keeps refreshing the pool's high-water staircase; bounding it makes every
# chunk's KV shape take a small set of values so the pool plateaus instead
# of climbing toward the driver wall.
#
# The budget is enforced by shrinking the per-block content cap - never the
# block list itself (ids/boxes are the phase's contract). Each block keeps
# its head AND tail: the contd/title phases decide from paragraph edges.
# ---------------------------------------------------------------------------
PROMPT_BUDGET = int(os.environ.get("POPO_PROMPT_BUDGET", "4096"))
BLOCK_CONTENT_CAP = 280    # per-block cap when the budget allows
BLOCK_CONTENT_FLOOR = 40   # below this, a block's edges stop being useful
_BLOCK_SCAFFOLD = 45       # chars of <|id|>/<|page|>/<|box|>/<|content|> framing

# ---------------------------------------------------------------------------
# Peak quantization (layer 3 of the page/image control algorithm).
#
# The MPS driver footprint is a high-water staircase over the DISTINCT KV
# peak sizes a process has ever seen: every new larger peak reserves
# ~2.5-3.5 GiB of driver memory that is never returned
# (pytorch/pytorch#145374), while a near-identical peak reuses the existing
# reservation (measured: a 21-token delta reuses, a 900-token delta does
# not). A long document whose chunks all have different (prompt + image +
# output) token totals therefore walks the staircase until the driver hits
# the machine cap: the 2019 Shandong yearbook did exactly this in two
# consecutive runs (27 chunks -> 61.85 GiB driver-held -> OOM at the same
# position, budgeted or not).
#
# The fix makes every chunk's peak land in one of a few size CLASSES:
#   * the chunk image is snapped (downscale only, grid-aligned) to a class
#     canvas,
#   * the per-block prompt budget is derived per class so that
#     template + prompt + image + output_cap == PEAK_TARGET for every
#     class and phase,
#   * the output is capped per phase (contd/title 1024, image 2048).
# The first chunk to reach the class peak sets the high-water mark; every
# later chunk reuses it, so the driver footprint grows once (one
# reservation per class) and then stays flat for the whole document.
# ---------------------------------------------------------------------------
PEAK_TARGET = 4800   # template + prompt + image + output cap (tokens)
PEAK_TEMPLATE = 128  # chat-template framing around prompt + image
PEAK_OUTPUT = {
    "contd": int(os.environ.get("POPO_MAX_NEW_TOKENS_CONTD", "1024")),
    "title": int(os.environ.get("POPO_MAX_NEW_TOKENS_TITLE", "1024")),
    "image": int(os.environ.get("POPO_MAX_NEW_TOKENS_IMAGE", "2048")),
}
# Class canvases (short edge, long edge) on the 32px grid; the long edge
# stays POPO_IMAGE_MAX_DIM. The stack is shrunk to the canvas width and the
# long edge is padded (white) to the canvas height, so every chunk of the
# class sends an image of EXACTLY the canvas size: 736x2048 = 1472 image
# tokens, 384x2048 = 768, 160x2048 = 320, 96x2048 = 192, 64x2048 = 128.
# A stack already narrower than 64 is kept as-is (never upsampled, never
# padded; its peak is then smaller, which only helps reuse).
PEAK_CLASSES = ((736, 2048), (384, 2048), (160, 2048), (96, 2048), (64, 2048))
# Measured chars->tokens ratio for these prompts (probe: 0.80-0.88); the
# budget is divided by it so the token total stays under PEAK_TARGET.
PEAK_CHARS_PER_TOKEN = 0.85


# ---------------------------------------------------------------------------
# Pre-flight memory budget (layer 4 of the page/image control algorithm).
#
# The governor (layer 2) reacts AFTER a chunk completes; the mid-document
# recycle (worker) is the backstop when a chunk OOMs mid-flight. But on a
# memory-tight machine the FIRST chunk of a document can OOM before the
# governor has any measurement to react on. This layer adds a pre-flight
# check: before running a chunk, estimate its KV peak in tokens, project it
# to a GiB growth using a calibrated per-token cost, and if the projected
# growth would consume more than SAFETY_FRACTION of the remaining headroom,
# apply a "sacrifice" compression profile to that specific chunk:
#
#   level 1 (mild):    drop one image class (e.g. 736->384) + tighten text
#   level 2 (aggr.):  drop two image classes (e.g. 736->160) + tighten text
#
# The trade-off is local visual detail: the VLM sees a smaller (lower
# resolution) version of the pages in that chunk. For most document
# structure tasks (truncation detection, title hierarchy) the coarser
# image is still sufficient; the information that IS lost is fine
# typographic detail that the VLM would struggle with at full resolution
# anyway on a dense page.
#
# Calibration: after the first chunk completes, the measured pool growth
# divided by that chunk's actual peak token count gives a per-token GiB
# cost. Subsequent chunks use this measured rate instead of the default.
#
# ---------------------------------------------------------------------------
# Efficient-zone ceiling (layer 5).
#
# The hard cap (recommended_max_memory * PYTORCH_MPS_HIGH_WATERMARK_RATIO)
# is where torch REFUSES further allocations. But the system degrades well
# before that: on a 96 GB M2 Max, the OS starts swapping at ~75-80 GB total
# usage, and the sustained memory bandwidth demand triggers thermal
# throttling (GPU drops from ~1400 MHz to ~684 MHz, total power capped at
# ~14 W). The result: inference runs at 1/4 to 1/5 normal speed.
#
# The fix: the algorithm (governor + pre-flight) targets a LOWER effective
# cap than the hard wall. POPO_MPS_EFFICIENT_RATIO (default 0.75) scales
# the hard cap down to the "efficient zone" ceiling. The algorithm
# proactively shrinks chunks and compresses images BEFORE the pool reaches
# the zone where swap + thermal kick in.
#
#   hard_cap = recommended * PYTORCH_MPS_HIGH_WATERMARK_RATIO   (torch wall)
#   eff_cap  = hard_cap * POPO_MPS_EFFICIENT_RATIO              (algorithm target)
#
# On a 96 GB M2 Max with ratio 0.9: hard_cap = 70 GiB, eff_cap = 52.5 GiB.
# Total system at eff_cap: 52.5 (pool) + 8 (python) + 12 (OS) = 72.5 GB
# → well under the swap threshold, no thermal pressure, full GPU clock.
#
# Set POPO_MPS_EFFICIENT_RATIO=1.0 to disable (use the full hard cap as
# the target — the old behavior). Values > 1.0 are clamped to 1.0.
# ---------------------------------------------------------------------------
_PREFLIGHT_SAFETY_FRACTION = 0.80  # trigger when est. growth > 80% of headroom
_DEFAULT_GIB_PER_1000_TOKENS = 2.5  # conservative default for Qwen3-VL on MPS


def _mps_efficient_ratio() -> float:
    """The POPO_MPS_EFFICIENT_RATIO: scales the hard cap down to the
    'efficient zone' ceiling that the algorithm targets. Default 0.85
    keeps total system memory in the no-swap, no-thermal range while
    leaving enough headroom for large VL-model KV caches."""
    raw = os.environ.get("POPO_MPS_EFFICIENT_RATIO", "").strip()
    if not raw:
        return 0.85
    try:
        r = float(raw)
    except ValueError:
        return 0.85
    return min(1.0, max(0.3, r))


class _MemoryBudget:
    """Pre-flight chunk memory estimator with adaptive compression.

    Tracks the maximum KV peak (in tokens) the process has seen and a
    calibrated GiB-per-token rate. Before each chunk the caller asks
    ``check(peak_tokens)``: if the estimated pool growth would eat more
    than SAFETY_FRACTION of the remaining MPS headroom, a compression
    level is returned so the caller can shrink the chunk's image class
    and text budget.
    """

    def __init__(self, pool_fn):
        self._pool_fn = pool_fn
        self._gib_per_1000 = _DEFAULT_GIB_PER_1000_TOKENS
        self._calibrated = False
        self._max_peak_tokens = 0

    def calibrate(self, peak_tokens: int, growth_gib: float) -> None:
        """Update the per-token cost from a measured chunk.

        Called from ``_govern`` after each chunk completes. The growth is
        the driver-memory delta between consecutive end-of-chunk readings
        (the MPS pool is unreclaimable, so consecutive readings bracket
        each chunk's growth).
        """
        if growth_gib is not None and growth_gib > 0 and peak_tokens > 0:
            self._gib_per_1000 = growth_gib * 1000.0 / peak_tokens
            self._calibrated = True
        self._max_peak_tokens = max(self._max_peak_tokens, peak_tokens)

    def estimate_growth(self, peak_tokens: int) -> float:
        """Estimated additional pool growth (GiB) for a chunk with the
        given KV peak. A peak at or below the max seen so far reuses the
        existing MPS reservation (no new growth); a peak above it costs
        at least one reservation step (~2.5 GiB) plus the linear excess.
        """
        delta = max(0, peak_tokens - self._max_peak_tokens)
        if delta == 0:
            return 0.0
        linear = delta * self._gib_per_1000 / 1000.0
        # A new peak always costs at least one reservation step.
        return max(2.5, linear)

    def check(self, peak_tokens: int):
        """Pre-flight check. Returns (fits, headroom, est_growth, level).

        ``fits``: True when the chunk can run without compression.
        ``headroom``: current MPS headroom in GiB (None when unavailable).
        ``est_growth``: estimated pool growth in GiB for this chunk.
        ``level``: 0 = no compression, 1 = mild, 2 = aggressive.
        """
        if self._pool_fn is None:
            return True, None, 0.0, 0
        try:
            reading = self._pool_fn()
        except Exception:
            return True, None, 0.0, 0
        if reading is None:
            return True, None, 0.0, 0
        headroom, _driver = reading
        est = self.estimate_growth(peak_tokens)
        if est <= 0:
            return True, headroom, est, 0
        if est <= _PREFLIGHT_SAFETY_FRACTION * headroom:
            return True, headroom, est, 0
        # Over budget: determine compression level.
        # Level 1 (mild): the estimated growth fits within the full headroom
        #   but exceeds the safety margin -> one class drop should suffice.
        # Level 2 (aggressive): the estimated growth exceeds ALL headroom
        #   -> two class drops needed to bring the peak back in range.
        if est <= headroom:
            return False, headroom, est, 1
        return False, headroom, est, 2


def _grid_snap(value):
    """Nearest multiple of 32 (the vision-token grid), at least 32."""
    return max(32, int(value / 32 + 0.5) * 32)


def stack_natural_size(n_pages, page_w, page_h, border_width=5,
                       max_dim=None):
    """The (w, h) concatenate_page_images produces for a stack of
    `n_pages` pages of (page_w, page_h) WITHOUT class snapping: the long
    edge capped at max_dim (POPO_IMAGE_MAX_DIM, read at call time like the
    real code does), both edges grid-snapped. Input to
    peak_image_target()."""
    if max_dim is None:
        max_dim = int(os.environ.get("POPO_IMAGE_MAX_DIM", "2048"))
    w = page_w
    h = n_pages * page_h + (n_pages - 1) * border_width
    if max(w, h) > max_dim:
        scale = max_dim / max(w, h)
        w, h = w * scale, h * scale
    return _grid_snap(w), _grid_snap(h)


def peak_image_target(natural_w, natural_h):
    """The class canvas (w, h) for a grid-aligned stack size.

    The short edge is snapped (downscale only, grid-aligned) to the largest
    class short edge it is at least as wide as, and the long edge is padded
    (white) to the class long edge - so every chunk of the class sends an
    image of EXACTLY the canvas size: identical vision-token count, identical
    KV shape, and the chunk reuses the class's first MPS reservation instead
    of carving a new one. A stack narrower than the smallest class is
    returned unchanged (never upsampled, never padded).
    """
    w, h = natural_w, natural_h
    short = min(w, h)
    for class_short, class_long in PEAK_CLASSES:  # descending
        if short >= class_short:
            if w >= h:
                return class_long, class_short  # landscape canvas
            return class_short, class_long
    return w, h


def peak_image_tokens(w, h):
    """Vision tokens for a grid-aligned image: (w/32) * (h/32)."""
    return (w // 32) * (h // 32)


def class_prompt_budget(image_tokens, phase):
    """Per-block prompt budget (chars) that keeps the chunk's peak at
    PEAK_TARGET: template + prompt + image + the phase's output cap."""
    budget_tokens = PEAK_TARGET - PEAK_TEMPLATE - image_tokens - PEAK_OUTPUT[phase]
    return max(BLOCK_CONTENT_FLOOR, int(budget_tokens / PEAK_CHARS_PER_TOKEN))


def budgeted_content_cap(chunk, budget=None):
    """(cap, over_budget): the per-block content cap that keeps this chunk's
    prompt within `budget` chars. over_budget is True when even the floor
    cap cannot fit the chunk - the caller should force the governor to
    shrink the next chunk (halving roughly halves the block count)."""
    budget = PROMPT_BUDGET if budget is None else int(budget)
    n = max(1, len(chunk))
    cap = min(BLOCK_CONTENT_CAP, max(0, (budget - _BLOCK_SCAFFOLD * n) // n))
    return cap, cap < BLOCK_CONTENT_FLOOR


def cap_block_content(content, cap):
    """Truncate one block's content to `cap` chars, keeping head AND tail
    (the contd/title phases decide from paragraph edges)."""
    content = content or ''
    if len(content) <= cap:
        return content
    half = max(1, cap // 2)
    return content[:half].rstrip() + ' … ' + content[-half:].lstrip()


def parse_string_notype(input_string):
    prefix1 = "<image>\nTruncation Detection: "
    prefix2 = "<image>\nTitle Level Analysis: "
    if input_string.startswith(prefix1):
        content = input_string[len(prefix1):]
    elif input_string.startswith(prefix2):
        content = input_string[len(prefix2):]
    else:
        content = input_string
    
    content = '\n' + content
    parts = content.split("\n<|id|>")
    
    if parts and parts[0] == "":
        parts = parts[1:]
    
    results = []
    
    for part in parts:
        if not part.strip():
            continue
        
        page_split = part.split("<|page|>")
        id_value = page_split[0].strip()
        
        box_split = page_split[1].split("<|box|>")
        page_value = box_split[0].strip()
        
        content_split = box_split[1].split("<|content|>")
        box_value = content_split[0].strip()
        content_value = content_split[1].strip() if len(content_split) > 1 else ""
        
        item = {
            'id': id_value,
            'page': int(page_value),
            'box': box_value,
            'content': content_value
        }
        results.append(item)
    return results

def parse_string_type(input_string):
    prefix = "<image>\nImage-Text Correlation Analysis: "
    if input_string.startswith(prefix):
        content = input_string[len(prefix):]
    else:
        content = input_string
    
    content = '\n' + content
    parts = content.split("\n<|id|>")
    if parts and parts[0] == "":
        parts = parts[1:]
    
    results = []
    
    for part in parts:
        if not part.strip():
            continue

        type_split = part.split("<|type|>")
        id_value = type_split[0].strip()

        page_split = type_split[1].split("<|page|>")
        type_value = page_split[0].strip()
        
        box_split = page_split[1].split("<|box|>")
        page_value = box_split[0].strip()
        
        content_split = box_split[1].split("<|content|>")
        box_value = content_split[0].strip()
        content_value = content_split[1].strip() if len(content_split) > 1 else ""
        
        item = {
            'id': id_value,
            'type': type_value,
            'page': int(page_value),
            'box': box_value,
            'content': content_value
        }
        results.append(item)
    return results


def adaptive_chunk(items, chunk_size=None, overlap=None, size_provider=None):
    """Chunk the items by page, yielding one (range, chunk) pair at a time.

    The generator form lets the caller adapt the size of the NEXT chunk
    between chunks: pass ``size_provider`` (a callable returning the next
    chunk size, e.g. ChunkSizeGovernor.next_size) and each boundary search
    asks it before searching. Without a provider the classic behavior is
    unchanged: a fixed chunk_size (default per device) for the whole
    document.
    """
    if overlap is None:
        overlap = _get_default_overlap()

    if not items:
        return

    if size_provider is None:
        if chunk_size is None:
            chunk_size = _get_default_chunk_size()
        size_provider = lambda: chunk_size

    sorted_items = sorted(items, key=lambda x: x['page'])
    pages = [item['page'] for item in sorted_items]
    unique_pages = sorted(set(pages))

    # Single-page document: the boundary loop below never runs and the
    # trailing sliver guard would drop the only chunk (upstream fix:
    # handle single-page adaptive chunks). Emit the whole document as one
    # chunk instead of yielding nothing.
    if len(unique_pages) == 1:
        page = unique_pages[0]
        yield [page, page], sorted_items
        return

    prev_boundary = unique_pages[0]
    while prev_boundary < unique_pages[-1]:
        # The size for THIS chunk: asked of the provider right before the
        # boundary search, so a governor can shrink/grow between chunks.
        # The window must start strictly AFTER the current boundary: with
        # small chunk sizes (4 on MPS, 5 on CPU) the [target-5, target+5]
        # window reaches back to `prev_boundary` itself, and a dense page
        # (e.g. a TOC page with many entries) can win the frequency vote,
        # making boundary == prev_boundary and spin this loop forever
        # (observed: worker pegged at 100% CPU with the main thread parked
        # in future.result() for hours).
        size = size_provider()
        target = prev_boundary + size
        search_range = range(max(unique_pages[0], prev_boundary + 1, target - 5),
                             min(unique_pages[-1], target + 5) + 1)

        # Count the frequency of the target type of item in the page
        freq = {}
        for page in search_range:
            if page in unique_pages:
                freq[page] = pages.count(page)

        if freq:
            boundary = max(freq, key=freq.get)
        else:
            boundary = min((x for x in unique_pages if x > target), default=unique_pages[-1])

        # Belt-and-braces: a boundary must always move forward, otherwise
        # the loop can never terminate. With the window above starting
        # strictly after prev_boundary, both branches already guarantee
        # boundary > prev_boundary, so this is unreachable today — it stays
        # as a guard against future edits to the window or the vote.
        if boundary <= prev_boundary:
            boundary = min((x for x in unique_pages if x > prev_boundary),
                           default=unique_pages[-1])

        chunk_items = [item for item in sorted_items
                       if prev_boundary - overlap <= item['page'] <= boundary + overlap]
        if not chunk_items:
            prev_boundary = boundary
            continue
        start = prev_boundary if prev_boundary == unique_pages[0] else prev_boundary - overlap
        end = min(unique_pages[-1], boundary + overlap)
        yield [start, end], chunk_items
        prev_boundary = boundary

    # The last chunk (only when it holds more than a sliver of pages)
    last_chunk = [item for item in sorted_items
                  if prev_boundary - overlap <= item['page'] <= unique_pages[-1]]
    if last_chunk:
        start = prev_boundary if prev_boundary == unique_pages[0] else prev_boundary - overlap
        if unique_pages[-1] - start > 2:
            yield [start, unique_pages[-1]], last_chunk


def safe_doc_stem(input_label):
    base = os.path.basename(str(input_label))
    stem, ext = os.path.splitext(base)
    return stem if ext else base


def write_raw_record(raw_doc_dir, task, chunk_index, rng, pages, prompt, raw_response, parsed=None, extra=None):
    if not raw_doc_dir:
        return
    os.makedirs(raw_doc_dir, exist_ok=True)
    payload = {
        "task": task,
        "chunk_index": chunk_index,
        "range": rng,
        "pages": pages,
        "prompt": prompt,
        "raw_response": raw_response,
        "parsed": parsed if parsed is not None else [],
    }
    if extra:
        payload.update(extra)
    chash = content_hash(task, prompt)
    output_path = os.path.join(raw_doc_dir, f"{task}_{chash[:12]}.json")
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=4)


def _try_load_chunk_record(raw_doc_dir, task, chunk_index, prompt, chash=None):
    """Load the raw record of a previously completed chunk, if still valid.

    write_raw_record() persists every finished chunk (prompt + raw VLM
    response + parsed pairs) under raw_doc_dir. When a task is retried
    after a mid-document process recycle or a crash, already-inferred
    chunks can be replayed from these records instead of being re-run -
    the expensive part (popo_generate) is skipped and, with it, the MPS
    pool growth those chunks would have caused in the fresh process.

    Records are content-addressed (chunk_record.content_hash over task +
    prompt), NOT index-keyed: a chunk keeps replaying when adaptive sizing
    or a TOC sub-range shift moves it to a different chunk index, while a
    changed document or prompt format still falls through to a fresh
    inference. The chunk index is not part of the acceptance test.
    Returns the record dict or None.
    """
    if chash is None:
        chash = content_hash(task, prompt)
    return load_chunk_record(raw_doc_dir, task, chash, prompt)


def write_raw_summary(raw_doc_dir, payload):
    if not raw_doc_dir:
        return
    os.makedirs(raw_doc_dir, exist_ok=True)
    with open(os.path.join(raw_doc_dir, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=4)


def concatenate_page_images(pil_images, border_width=5, border_color='black',
                            target_size=None):
    """Stack rendered page images vertically with a border between them and
    return the result as base64 (JPEG, PNG fallback).

    ``target_size`` (peak quantization, layer 3): an optional (w, h) class
    canvas. When the grid-aligned stack is larger than the canvas it is
    shrunk (grid-aligned, aspect preserved) to fit it, so every chunk of
    the same class sends an identical image size; a stack already inside
    the canvas is kept as-is (never upsampled).
    """
    total_height = sum(img.height for img in pil_images) + border_width * (len(pil_images) - 1)
    max_width = max(img.width for img in pil_images)

    result = Image.new('RGB', (max_width, total_height), color='white')
    y_offset = 0
    for i, img in enumerate(pil_images):
        x_offset = (max_width - img.width) // 2
        result.paste(img, (x_offset, y_offset))

        if i < len(pil_images) - 1:
            y_border = y_offset + img.height
            draw = ImageDraw.Draw(result)
            draw.rectangle(
                [0, y_border, max_width - 1, y_border + border_width - 1],
                fill=border_color
            )
            y_offset = y_border + border_width
        else:
            y_offset += img.height

    buffered = io.BytesIO()

    # Convert to RGB if necessary (JPEG doesn't support alpha channel)
    if result.mode in ('RGBA', 'LA', 'PA'):
        result = result.convert('RGB')
    elif result.mode == 'P':
        result = result.convert('RGB')
    elif result.mode != 'RGB':
        result = result.convert('RGB')

    buffered.seek(0)
    buffered.truncate(0)
    # Grid-align the result to the model's 32px token grid (patch 16 x
    # merge 2: one vision token per 32x32 px). The processor would otherwise
    # re-resample any off-grid input to its own grid - a second resample
    # whose rounding the pool accounting cannot see. Snapping here keeps
    # every same-sized chunk at an identical pixel size (identical
    # vision-token count -> identical KV shape -> the MPS pool plateaus).
    # The long edge is the memory cap: it only ever floors, never exceeds
    # max_dim (POPO_IMAGE_MAX_DIM).
    grid = 32
    max_dim = int(os.environ.get("POPO_IMAGE_MAX_DIM", "2048"))
    if max(result.width, result.height) > max_dim:
        ratio = max_dim / max(result.width, result.height)
        # +1e-9: the long edge's product is mathematically exactly max_dim;
        # without the epsilon a float error (e.g. 2047.9999999999998)
        # floors it one grid cell short of the cap.
        sizes = [int(result.width * ratio + 1e-9), int(result.height * ratio + 1e-9)]
        long_idx = 1 if sizes[1] >= sizes[0] else 0
        short_idx = 1 - long_idx
        # Long edge: floor to the grid (the cap must hold after snapping).
        sizes[long_idx] = max(grid, (sizes[long_idx] // grid) * grid)
        # Short edge: nearest grid multiple (quality) - still a big
        # downscale relative to the original, and never above the long edge.
        sizes[short_idx] = max(grid, min(sizes[long_idx],
                                         int(sizes[short_idx] / grid + 0.5) * grid))
    else:
        # No upscale past the rendered size: floor both edges to the grid,
        # pre-doing the processor's own alignment (one resample in total).
        # (Pages smaller than one grid cell are degenerate; the guard keeps
        # them at one cell instead of zero.)
        sizes = [max(grid, (d // grid) * grid) for d in (result.width, result.height)]
    new_size = (sizes[0], sizes[1])
    if new_size != (result.width, result.height):
        result = result.resize(new_size, Image.LANCZOS)

    # Peak quantization: fit the stack into the class canvas (shrink,
    # grid-aligned, aspect preserved) and pad the long edge to the canvas
    # with white, so every chunk of the class has an image of EXACTLY the
    # canvas size -> identical vision-token count -> its KV peak stays in
    # the class and reuses the first chunk's MPS reservation.
    if target_size is not None:
        tw, th = target_size
        if (result.width, result.height) != (tw, th):
            if result.width > tw or result.height > th:
                ratio = min(tw / result.width, th / result.height)
                w = max(grid, int(result.width * ratio / grid + 0.5) * grid)
                h = max(grid, int(result.height * ratio / grid + 0.5) * grid)
                w = min(w, tw)
                h = min(h, th)
                result = result.resize((w, h), Image.LANCZOS)
            canvas = Image.new('RGB', (tw, th), 'white')
            canvas.paste(result, (0, 0))
            result = canvas

    # JPEG quality: 85 is a good balance between size and visual quality
    # Reduces base64 data by ~30% compared to quality=95, with negligible
    # impact on VLM inference accuracy for document analysis
    jpeg_quality = int(os.environ.get("POPO_JPEG_QUALITY", "85"))
    try:
        result.save(buffered, format="JPEG", quality=jpeg_quality)
    except Exception:
        # Fallback to PNG which supports all modes
        buffered.seek(0)
        buffered.truncate(0)
        result.save(buffered, format="PNG")

    base64_result = base64.b64encode(buffered.getvalue()).decode('utf-8')
    return base64_result



class PageImageCache:
    """Render each PDF page at most once per document run.

    The contd/title/image phases each walk the same physical pages in their
    own chunking, and fitz's get_pixmap() is the expensive part of building
    a chunk image. The first phase to touch a page renders it and stores the
    page as a JPEG under the work dir; later phases decode the stored file
    instead of re-rendering the PDF (the bylayer idea: a resource that a
    2-D workload touches on every row is read once per outer pass). The
    files live under output_dir and are cleaned with the work dir's TTL,
    like the raw chunk records.

    A small in-memory LRU avoids re-reading the file for the overlap page
    shared by consecutive chunks. Degrades to direct rendering (no files)
    when the cache dir cannot be created.
    """

    MEM_PAGES = 16  # rendered pages held in memory; the file serves the rest

    def __init__(self, cache_dir, doc_label):
        self.doc_label = doc_label
        self.enabled = bool(cache_dir)
        self.cache_dir = cache_dir if self.enabled else None
        self._mem = OrderedDict()
        if self.enabled:
            try:
                os.makedirs(cache_dir, exist_ok=True)
            except Exception:
                # Read-only / full work dir: fall back to direct rendering.
                self.enabled = False
                self.cache_dir = None

    def _path(self, page_num):
        return os.path.join(self.cache_dir, f"page_{page_num:05d}.jpg")

    def get(self, page_num):
        """The rendered page (page number drawn), from memory, from the
        stored file, or fresh from the PDF."""
        img = self._mem.get(page_num)
        if img is not None:
            self._mem.move_to_end(page_num)
            return img
        path = self._path(page_num) if self.enabled else None
        if path is not None and os.path.isfile(path):
            try:
                with open(path, "rb") as f:
                    img = Image.open(io.BytesIO(f.read()))
                img.load()
            except Exception:
                img = None  # partial/corrupt file: re-render below
        if img is None:
            if not os.path.isfile(self.doc_label):
                img = _placeholder_page_image()
            else:
                doc = fitz.open(self.doc_label)
                try:
                    img = _render_page_image(doc, page_num)
                finally:
                    doc.close()
            if path is not None:
                try:
                    # Atomic-ish: a recycled process mid-write leaves no
                    # partial file behind for the next run to decode.
                    tmp = path + ".tmp"
                    with open(tmp, "wb") as f:
                        img.copy().save(f, format="JPEG", quality=90)
                    os.replace(tmp, path)
                except Exception:
                    pass  # unsavable: the in-memory copy still serves
        if self.enabled:
            self._mem[page_num] = img
            while len(self._mem) > self.MEM_PAGES:
                self._mem.popitem(last=False)
        return img

    def concat(self, pages, target_size=None):
        """The chunk image for `pages`: base64, as
        concatenate_pdf_pages_with_border would produce for them.
        `target_size` is the peak-quantization class canvas (see
        concatenate_page_images)."""
        if not os.path.isfile(self.doc_label):
            placeholder = _placeholder_page_image()
            buffered = io.BytesIO()
            placeholder.save(buffered, format="JPEG")
            return base64.b64encode(buffered.getvalue()).decode('utf-8')
        pil_images = [self.get(page_num) for page_num in (pages if pages else [1])]
        return concatenate_page_images(pil_images, target_size=target_size)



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

    def _process_chunk_title(chunk_index, rng, chunk, input_label, order_res):
        """Process a single chunk sequentially to avoid OOM from concurrent GPU inference."""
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
        title_over[0] = over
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
            order_res[rng[0]+rng[1]] = cached.get("parsed") or []
            return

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
        write_raw_record(raw_doc_dir, "title", chunk_index, rng, pages, text, raw_response, id_pairs)
        order_res[rng[0]+rng[1]] = id_pairs
        
        # Clean up memory after each chunk to prevent OOM
        del base64_image, text, raw_response
        clean_memory()
        gc.collect()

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
