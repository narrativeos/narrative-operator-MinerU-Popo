"""rendering — split from get_json_tree.py (docs/refactor_giant_files.md)."""

import copy
import os
from collections import OrderedDict
from PIL import Image, ImageDraw, ImageFont
import fitz
import base64
import io
from model_utils import *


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
