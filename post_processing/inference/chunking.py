"""chunking — split from get_json_tree.py (docs/refactor_giant_files.md)."""

import os
from model_utils import *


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
