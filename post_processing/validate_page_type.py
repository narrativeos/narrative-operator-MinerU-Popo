#!/usr/bin/env python3
"""Validate page_type VLM prompt accuracy against manually annotated ground truth.

Usage:
    cd /Users/futuremeng/github/narrativeos/narrative-operator-MinerU-Popo
    export POPO_MODEL_PATH=models/MinerU-Popo
    .venv/bin/python post_processing/validate_page_type.py

This script:
1. Loads the Qwen3VL Popo model
2. Extracts sample pages from a test PDF
3. Runs page_type classification via VLM
4. Compares with manually annotated ground truth
5. Reports per-class precision/recall and confusion matrix
"""

import json
import os
import sys
import base64
import io
from pathlib import Path
from collections import defaultdict

# Add project root to path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fitz  # PyMuPDF
from PIL import Image, ImageDraw, ImageFont

from post_processing.model_utils import popo_generate, clean_memory, get_device

# ── Configuration ──────────────────────────────────────────────

# Test PDF path
PDF_PATH = os.path.expanduser(
    "~/.TraceView/978-7-111-74324-8_1-1_2/mineru/"
    "978-7-111-74324-8_1-1_2/hybrid_auto/978-7-111-74324-8_1-1_2_origin.pdf"
)

# Page type categories (7 classes)
PAGE_TYPE_CATEGORIES = [
    "cover",      # 封面/扉页: centered large title, no header/footer, author/publisher info
    "copyright",  # 版权页: ISBN, CIP data, small dense text, standard format
    "preface",    # 前置内容: preface, foreword, author bios, resource notes (title + paragraphs before toc)
    "toc",        # 目录页: dot leaders, right-aligned page numbers, multi-level indentation, multi-column layout
    "body",       # 正文: chapter content with sections, images, tables, equations
    "appendix",   # 附录: title contains "附录"
    "reference",  # 参考文献: [1][2] citation format, author-title-journal list
]

# Ground truth: {page_number: category}
# Manually annotated based on the actual document content
GROUND_TRUTH = {
    1:  "cover",       # 扉页: 书名+主编+卷号
    2:  "preface",     # 作者简介: 5位作者照片+履历
    3:  "preface",     # 手册总览: 卷/篇/章层级表
    4:  "cover",       # 重复扉页
    5:  "copyright",   # 版权/CIP数据
    6:  "preface",     # 序
    7:  "preface",     # Foreword
    8:  "preface",     # 前言(上)
    9:  "preface",     # 前言(下)
    10: "preface",     # 数字化手册配套资源说明(上)
    11: "preface",     # 数字化手册配套资源说明(下)
    12: "toc",         # 目录首页: "目 录" + 第1篇/第1章条目
    13: "toc",         # 目录续: 第2章条目
    14: "toc",         # 目录续: 第2篇/第3章/第4章
    15: "toc",         # 目录续
    16: "toc",         # 目录续
    17: "toc",         # 目录续
    18: "toc",         # 目录续
    19: "toc",         # 目录续: 第13章/第14章
    20: "toc",         # 目录续: 第15章/第16章
    21: "toc",         # 目录续: 第17章
    22: "body",        # 正文: 第1章开始
    25: "body",        # 正文: 1.1 液压流体力学常用公式
    30: "body",        # 正文: 1.2 液压介质基础与选择
    40: "body",        # 正文: 1.3 液压常用计算公式
    50: "body",        # 正文: 第2章
    # Skipping most body pages - sample is sufficient for validation
}

# Chunk size: how many pages to process per VLM call
CHUNK_SIZE = 6


# ── Helpers ────────────────────────────────────────────────────

def render_page(pdf_doc, page_num: int) -> Image.Image:
    """Render a single PDF page as PIL Image with page number overlay."""
    page = pdf_doc[page_num - 1]
    pix = page.get_pixmap()
    img_data = pix.tobytes("jpeg")
    img = Image.open(io.BytesIO(img_data))

    draw = ImageDraw.Draw(img)
    avg_cell = (page.rect.width + page.rect.height) / 2
    font_size = max(20, int(avg_cell * 0.08))
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", font_size)
    except Exception:
        font = ImageFont.load_default()
    draw.text((10, 10), str(page_num), fill=(255, 0, 0), font=font)
    return img


def concatenate_pages(images: list[Image.Image], border: int = 5) -> str:
    """Vertically concatenate page images with borders. Returns base64 JPEG."""
    if not images:
        return ""

    total_h = sum(img.height for img in images) + border * (len(images) - 1)
    max_w = max(img.width for img in images)

    result = Image.new("RGB", (max_w, total_h), color="white")
    y_off = 0
    for i, img in enumerate(images):
        x_off = (max_w - img.width) // 2
        result.paste(img, (x_off, y_off))
        y_off += img.height
        if i < len(images) - 1:
            draw = ImageDraw.Draw(result)
            draw.rectangle([0, y_off, max_w - 1, y_off + border - 1], fill="black")
            y_off += border

    # Resize if too large
    max_dim = 2048
    if max(result.width, result.height) > max_dim:
        ratio = max_dim / max(result.width, result.height)
        result = result.resize(
            (int(result.width * ratio), int(result.height * ratio)),
            Image.LANCZOS,
        )

    if result.mode in ("RGBA", "LA", "PA", "P"):
        result = result.convert("RGB")

    buf = io.BytesIO()
    result.save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode("utf-8")


def build_page_type_prompt(pages: list[int]) -> str:
    """Build the page_type classification prompt for a chunk of pages."""
    categories_desc = "\n".join(
        f"- {c}" for c in PAGE_TYPE_CATEGORIES
    )
    page_list = ", ".join(str(p) for p in pages)
    return f"""Page Type Classification: Classify each page ({page_list}) in this document image into exactly one category.

Categories:
{categories_desc}

Visual cues for each category:
- cover: Centered large title text, author/publisher name, NO header/footer, NO page number. Often has decorative elements.
- copyright: Small dense text with "ISBN", "CIP", "图书在版编目", publisher address, edition info. Standardized format.
- preface: Title like "序", "前言", "Foreword", "作者简介", "资源说明" followed by paragraphs. Before the table of contents.
- toc: Most distinctive! Right-aligned page numbers, dot leaders (......), multi-level text indentation, compact multi-column layout, repeating patterns of "第X章" followed by "... N".
- body: Chapter content with "第X章" or "X.X" section numbering, mixed text/images/tables/equations, typically with header/footer.
- appendix: Title contains "附录", format similar to body but usually near document end.
- reference: Citation format like "[1]", "[2]" with author-title-journal-date list pattern.

Output one line per page. ONLY output the classification lines, nothing else:
<|page|>N<|type|>category"""


def parse_page_type_response(response: str) -> dict[int, str]:
    """Parse VLM response into {page_number: category} dict."""
    result = {}
    for line in response.strip().split("\n"):
        line = line.strip()
        if not line:
            continue
        try:
            parts = line.split("<|type|>")
            if len(parts) != 2:
                continue
            page_part = parts[0].replace("<|page|>", "").strip()
            category = parts[1].strip().lower()
            page_num = int(page_part)
            if category in PAGE_TYPE_CATEGORIES:
                result[page_num] = category
            else:
                # Try fuzzy match
                for cat in PAGE_TYPE_CATEGORIES:
                    if cat in category or category in cat:
                        result[page_num] = cat
                        break
        except (ValueError, IndexError):
            continue
    return result


def compute_metrics(
    predictions: dict[int, str], ground_truth: dict[int, str]
) -> dict:
    """Compute per-class precision, recall, F1, and confusion matrix."""
    all_pages = sorted(set(list(predictions.keys()) + list(ground_truth.keys())))

    # Per-class counters
    tp = defaultdict(int)
    fp = defaultdict(int)
    fn = defaultdict(int)

    for page in all_pages:
        pred = predictions.get(page, "other")
        gold = ground_truth.get(page, "other")
        if pred == gold:
            tp[gold] += 1
        else:
            fp[pred] += 1
            fn[gold] += 1

    # Compute metrics
    metrics = {}
    for cat in PAGE_TYPE_CATEGORIES:
        precision = tp[cat] / (tp[cat] + fp[cat]) if (tp[cat] + fp[cat]) > 0 else 0.0
        recall = tp[cat] / (tp[cat] + fn[cat]) if (tp[cat] + fn[cat]) > 0 else 0.0
        f1 = 2 * precision * recall / (precision + recall) if (precision + recall) > 0 else 0.0
        metrics[cat] = {
            "precision": round(precision, 3),
            "recall": round(recall, 3),
            "f1": round(f1, 3),
            "support": tp[cat] + fn[cat],
            "correct": tp[cat],
            "wrong": fp[cat] + fn[cat] - tp[cat],  # approx
        }

    # Confusion pairs
    confusions = []
    for page in all_pages:
        pred = predictions.get(page, "other")
        gold = ground_truth.get(page, "other")
        if pred != gold:
            confusions.append({"page": page, "expected": gold, "predicted": pred})

    # Overall accuracy
    correct = sum(1 for p in all_pages if predictions.get(p) == ground_truth.get(p))
    overall_accuracy = correct / len(all_pages) if all_pages else 0.0

    return {
        "overall_accuracy": round(overall_accuracy, 3),
        "total_pages": len(all_pages),
        "correct": correct,
        "per_class": metrics,
        "confusions": confusions,
    }


# ── Main ───────────────────────────────────────────────────────

def main():
    print(f"Device: {get_device()}")
    print(f"Model path: {os.environ.get('POPO_MODEL_PATH', 'not set')}")
    print(f"PDF: {PDF_PATH}")
    print()

    if not os.path.isfile(PDF_PATH):
        print(f"ERROR: PDF not found at {PDF_PATH}")
        sys.exit(1)

    pdf_doc = fitz.open(PDF_PATH)
    try:
        test_pages = sorted(GROUND_TRUTH.keys())
        print(f"Test pages: {len(test_pages)} pages")
        print(f"Categories in ground truth: {sorted(set(GROUND_TRUTH.values()))}")
        print()

        # Process in chunks
        all_predictions = {}
        chunk_count = 0

        for i in range(0, len(test_pages), CHUNK_SIZE):
            chunk_pages = test_pages[i : i + CHUNK_SIZE]
            chunk_count += 1
            print(f"Chunk {chunk_count}: pages {chunk_pages}")

            # Render pages
            images = [render_page(pdf_doc, p) for p in chunk_pages]
            base64_img = concatenate_pages(images)
            del images

            # Build prompt and run VLM
            prompt = build_page_type_prompt(chunk_pages)
            print(f"  Prompt length: {len(prompt)} chars")
            print(f"  Image size: {len(base64_img)} base64 chars")

            response = popo_generate(prompt, base64_img)
            print(f"  Raw response ({len(response)} chars):")
            for line in response.strip().split("\n"):
                print(f"    {line}")

            # Parse
            predictions = parse_page_type_response(response)
            print(f"  Parsed: {predictions}")
            all_predictions.update(predictions)

            # Clean up
            del base64_img
            clean_memory()
            print()

        # Compute metrics
        metrics = compute_metrics(all_predictions, GROUND_TRUTH)
        print("=" * 60)
        print("RESULTS")
        print("=" * 60)
        print(f"Overall accuracy: {metrics['overall_accuracy']:.1%} "
              f"({metrics['correct']}/{metrics['total_pages']})")
        print()
        print("Per-class metrics:")
        print(f"{'Category':<12} {'Precision':>10} {'Recall':>10} {'F1':>10} {'Support':>8}")
        print("-" * 55)
        for cat in PAGE_TYPE_CATEGORIES:
            m = metrics["per_class"][cat]
            if m["support"] > 0:
                print(f"{cat:<12} {m['precision']:>10.3f} {m['recall']:>10.3f} "
                      f"{m['f1']:>10.3f} {m['support']:>8}")

        if metrics["confusions"]:
            print(f"\nConfusions ({len(metrics['confusions'])}):")
            for c in metrics["confusions"]:
                print(f"  Page {c['page']:>3d}: expected={c['expected']:<12} "
                      f"predicted={c['predicted']}")

        # Save results
        out_path = Path(__file__).resolve().parent.parent / "outputs" / "validation_page_type.json"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "config": {
                        "chunk_size": CHUNK_SIZE,
                        "categories": PAGE_TYPE_CATEGORIES,
                        "test_pages": test_pages,
                    },
                    "predictions": {
                        str(k): v for k, v in sorted(all_predictions.items())
                    },
                    "ground_truth": {
                        str(k): v for k, v in sorted(GROUND_TRUTH.items())
                    },
                    "metrics": metrics,
                },
                f,
                ensure_ascii=False,
                indent=2,
            )
        print(f"\nResults saved to: {out_path}")

    finally:
        pdf_doc.close()


if __name__ == "__main__":
    main()
