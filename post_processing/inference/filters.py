"""filters — split from get_json_tree.py (docs/refactor_giant_files.md)."""

import os
import re
from bs4 import BeautifulSoup
from model_utils import *
from table_merge_filter import filter_table_merge_candidates, _get_caption_for_table
from table_utils import detect_table_headers, get_visual_last_row_cells_content_with_span_info, get_table_first_data_row_cells_with_span_info, extract_last_coordinates, calculate_table_total_columns, c1a_fallback_cell_list, build_table_merge_prompt


def _bbox_to_judge_coords(bbox: list) -> list[str]:
    """Convert a normalized [x0, y0, x1, y1] bbox (0-1) to the VLM judge's
    1000-scale string coords, swapping the axis order to [y0, x0, y1, x1]
    (the PDF/printed-page convention the judge prompt expects).

    Centralized so the axis swap is defined in one place instead of being
    copy-pasted at every judge-block construction site.
    """
    return [str(int(bbox[1] * 1000)), str(int(bbox[0] * 1000)),
            str(int(bbox[3] * 1000)), str(int(bbox[2] * 1000))]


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


def extract_label2_all(s):
    """Like extract_label2 but keeps explicit level=-1 labels too.

    Upstream issue opendatalab/MinerU-Popo#5: a truncated title-hierarchy
    response ends mid-label (e.g. '<|id|>821<|level|>') and the trailing
    title ids never get a level, so build_tree silently absorbed later
    sections into the previous one. The completeness check must count every
    id the response DID assign a level to - including level=-1 - or a
    response that answered 'no level' for an id would look truncated.
    A half-written final line still fails int() and is not counted.
    """
    result = []
    for line in s.strip().split('\n'):
        try:
            if not line:
                continue
            id_part, level_part = line.split("<|level|>")
            idx = id_part.split("<|id|>")[1]
            level = level_part
            result.append({"id": int(idx), "level": int(level)})
        except Exception:
            pass
    return result


TITLE_TRUNCATION_MAX_RETRIES = int(
    os.environ.get("POPO_TITLE_TRUNCATION_RETRIES", "2"))


def collect_title_pairs(infer, chunk, max_retries=None, warn=print):
    """Truncation split-retry for the title-hierarchy phase (#5).

    ``infer(chunk)`` runs one VLM call for a slice and returns
    ``(pairs, returned_ids)`` where ``pairs`` is extract_label2's output
    and ``returned_ids`` is extract_label2_all's id set. A truncated
    response is detected by comparing against the slice's expected ids;
    when ids are missing and the slice holds more than one block, the
    slice is halved and each half retried (recursion depth bounded by
    ``max_retries``). A single-block slice that still misses its id keeps
    the warning loud instead of failing the run: level stays unset for
    that one title, as before the fix. Merged pairs keep first-seen level
    per id. Pure function - testable without a model.
    """
    if max_retries is None:
        max_retries = TITLE_TRUNCATION_MAX_RETRIES
    pairs, returned_ids = infer(chunk)
    expected_ids = {block["id"] for block in chunk}
    missing_ids = sorted(expected_ids - set(returned_ids))
    if not missing_ids:
        return pairs
    if len(chunk) <= 1 or max_retries <= 0:
        warn(f"  [title] WARNING incomplete response, no retry left: "
             f"expected {len(expected_ids)}, returned {len(returned_ids)}, "
             f"missing {missing_ids[:8]}{'...' if len(missing_ids) > 8 else ''}")
        return pairs
    warn(f"  [title] incomplete response: {len(missing_ids)}/"
         f"{len(expected_ids)} ids missing ({missing_ids[:8]}"
         f"{'...' if len(missing_ids) > 8 else ''}); "
         f"halving and retrying (retries left: {max_retries})")
    mid = len(chunk) // 2
    merged = list(pairs)
    seen = {p["id"] for p in merged}
    for sub in (chunk[:mid], chunk[mid:]):
        for p in collect_title_pairs(infer, sub,
                                     max_retries=max_retries - 1, warn=warn):
            if p["id"] not in seen:
                seen.add(p["id"])
                merged.append(p)
    return merged
