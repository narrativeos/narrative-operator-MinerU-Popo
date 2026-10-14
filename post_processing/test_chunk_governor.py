"""Tests for the measured adaptive chunk size (strata-mlx borrow B).

Covers the ChunkSizeGovernor decision logic (shrink / grow / hold /
bounds / EMA smoothing) with injected pool readings, and the
adaptive_chunk generator form (fixed-size parity with the classic
algorithm, per-chunk size_provider consultation, last-chunk rule).

Run: python3 test_chunk_governor.py
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chunk_governor import ChunkSizeGovernor
import inference


def reference_adaptive_chunk(items, chunk_size, overlap=1):
    """The classic (pre-B) algorithm, for parity checks."""
    if not items:
        return [], []
    sorted_items = sorted(items, key=lambda x: x['page'])
    pages = [item['page'] for item in sorted_items]
    unique_pages = sorted(set(pages))

    boundaries = []
    current_min = unique_pages[0]
    while current_min < unique_pages[-1]:
        target = current_min + chunk_size
        search_range = range(max(unique_pages[0], current_min + 1, target - 5),
                            min(unique_pages[-1], target + 5) + 1)
        freq = {}
        for page in search_range:
            if page in unique_pages:
                freq[page] = pages.count(page)
        if freq:
            boundary = max(freq, key=freq.get)
        else:
            boundary = min((x for x in unique_pages if x > target),
                           default=unique_pages[-1])
        if boundary <= current_min:
            boundary = min((x for x in unique_pages if x > current_min),
                           default=unique_pages[-1])
        boundaries.append(boundary)
        current_min = boundary

    ranges = []
    chunks = []
    prev_boundary = unique_pages[0]
    for boundary in boundaries:
        chunk_items = [item for item in sorted_items
                       if prev_boundary - overlap <= item['page'] <= boundary + overlap]
        if chunk_items:
            chunks.append(chunk_items)
            start = prev_boundary if prev_boundary == unique_pages[0] else prev_boundary - overlap
            end = min(unique_pages[-1], boundary + overlap)
            ranges.append([start, end])
        prev_boundary = boundary

    last_chunk = [item for item in sorted_items
                  if prev_boundary - overlap <= item['page'] <= unique_pages[-1]]
    if last_chunk:
        start = prev_boundary if prev_boundary == unique_pages[0] else prev_boundary - overlap
        if unique_pages[-1] - start > 2:
            chunks.append(last_chunk)
            ranges.append([start, unique_pages[-1]])
    return ranges, chunks


def make_items(pages):
    """One item per page (plus a dense page 2, to exercise the freq vote)."""
    items = [{"page": p, "id": f"b{p}"} for p in pages]
    items.append({"page": 2, "id": "b2b"})
    return items


def grid_items(last, dense_at=None, n=3):
    """One item per page 1..last, plus n items on page `dense_at`.

    With dense_at=None the dense page sits just PAST the document's last
    page, so it never enters the [target-5, target+5] search window: the
    frequency vote stays empty and every boundary falls on the next page
    after the target — i.e. exactly on the size grid (deterministic
    chunking, and the provider is consulted once per yielded chunk).
    """
    dense_at = last + 2 if dense_at is None else dense_at
    items = [{"page": p, "id": f"b{p}"} for p in range(1, last + 1)]
    items.extend({"page": dense_at, "id": f"d{i}"} for i in range(n))
    return items
class TestChunkSizeGovernor(unittest.TestCase):
    def test_shrink_when_tight(self):
        g = ChunkSizeGovernor(4, hi=8)
        g.observe(4, 10.0, headroom_gib=10.0, growth_gib=8.0)
        # expected = 8 * (4/4) = 8 > 0.75 * 10 = 7.5 -> shrink by one
        self.assertEqual(3, g.next_size())

    def test_halve_on_severe_breach(self):
        g = ChunkSizeGovernor(4, hi=8)
        g.observe(4, 10.0, headroom_gib=5.0, growth_gib=8.0)
        # expected 8 > headroom 5 -> halve
        self.assertEqual(2, g.next_size())

    def test_grow_after_streak(self):
        g = ChunkSizeGovernor(4, hi=8)
        g.observe(4, 10.0, headroom_gib=40.0, growth_gib=1.0)
        self.assertEqual(4, g.next_size())  # first comfortable: no grow yet
        g.observe(4, 10.0, headroom_gib=40.0, growth_gib=1.0)
        self.assertEqual(5, g.next_size())  # second consecutive: grow

    def test_no_grow_when_growth_large(self):
        g = ChunkSizeGovernor(4, hi=8)
        # 7 GiB growth (the observed MPS mid-document figure) is above
        # GROW_MAX_GROWTH: the roomy headroom must not trigger a grow.
        g.observe(4, 10.0, headroom_gib=40.0, growth_gib=7.0)
        g.observe(4, 10.0, headroom_gib=40.0, growth_gib=7.0)
        self.assertEqual(4, g.next_size())

    def test_no_pool_reading_holds(self):
        g = ChunkSizeGovernor(4, hi=8)
        g.observe(4, 10.0, headroom_gib=None, growth_gib=None)
        g.observe(4, 10.0, headroom_gib=None, growth_gib=None)
        self.assertEqual(4, g.next_size())

    def test_ema_smoothing(self):
        g = ChunkSizeGovernor(4, hi=8)
        # One spike (8 GiB) with 40 GiB headroom: projection 8 < 0.75*40
        # -> hold, no shrink on a single noisy observation.
        g.observe(4, 10.0, headroom_gib=40.0, growth_gib=8.0)
        self.assertEqual(4, g.next_size())
        # A normal observation (1 GiB) pulls the EMA back down:
        # ema = 0.7*8 + 0.3*1 = 5.9 -> still < 0.75*40 -> no shrink.
        g.observe(4, 10.0, headroom_gib=40.0, growth_gib=1.0)
        self.assertEqual(4, g.next_size())

    def test_lo_bound(self):
        g = ChunkSizeGovernor(4, lo=2, hi=8)
        for _ in range(10):
            g.observe(4, 10.0, headroom_gib=1.0, growth_gib=8.0)
        self.assertEqual(2, g.next_size())

    def test_hi_bound(self):
        g = ChunkSizeGovernor(4, hi=6)
        for _ in range(10):
            g.observe(4, 10.0, headroom_gib=40.0, growth_gib=0.5)
        self.assertEqual(6, g.next_size())

    def test_grow_step_env(self):
        old = os.environ.get("POPO_CHUNK_GROWTH")
        os.environ["POPO_CHUNK_GROWTH"] = "2"
        try:
            g = ChunkSizeGovernor(4, hi=8)
            g.observe(4, 10.0, headroom_gib=40.0, growth_gib=0.5)
            g.observe(4, 10.0, headroom_gib=40.0, growth_gib=0.5)
            self.assertEqual(6, g.next_size())
        finally:
            if old is None:
                os.environ.pop("POPO_CHUNK_GROWTH", None)
            else:
                os.environ["POPO_CHUNK_GROWTH"] = old


class TestAdaptiveChunkGenerator(unittest.TestCase):
    def test_fixed_matches_reference(self):
        items = make_items(range(1, 21))
        ref_ranges, ref_chunks = reference_adaptive_chunk(items, 4)
        got = list(inference.adaptive_chunk(items, chunk_size=4))
        self.assertEqual(ref_ranges, [r for r, _ in got])
        self.assertEqual(ref_chunks, [c for _, c in got])

    def test_empty(self):
        self.assertEqual([], list(inference.adaptive_chunk([])))

    def test_size_provider_consulted(self):
        # A 7-page document whose dense page (4) sits inside the first
        # search window, so the frequency vote — not the next-page
        # fallback — decides the first boundary (page 4). The provider is
        # consulted once per chunk; the first chunk's range ends at
        # min(last_page, boundary+overlap) = 5, and the second chunk
        # (size 3) is smaller.
        items = grid_items(7, dense_at=4)
        calls = iter([4, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3, 3])
        got = list(inference.adaptive_chunk(items, size_provider=lambda: next(calls, 3)))
        self.assertEqual(5, got[0][0][1] - got[0][0][0] + 1)
        self.assertLess(got[1][0][1] - got[1][0][0] + 1,
                       got[0][0][1] - got[0][0][0] + 1)

    def test_last_chunk_rule(self):
        # 9 pages, size 4: chunks [1-4], [5-8] leave page 9 as a sliver
        # (9 - 8 = 1 <= 2) -> no third chunk.
        items = grid_items(9)
        got = list(inference.adaptive_chunk(items, chunk_size=4))
        self.assertEqual(2, len(got))
        # 13 pages, size 4: the empty frequency vote falls back to the NEXT
        # page after the target, so the chunking degrades to 1-page chunks
        # (12 of them); the final 1-page sliver is dropped by the last-chunk
        # rule. This pins the classic fallback behavior, not a grid.
        items = [{"page": p, "id": f"b{p}"} for p in range(1, 14)]
        got = list(inference.adaptive_chunk(items, chunk_size=4))
        self.assertEqual(12, len(got))


if __name__ == "__main__":
    unittest.main(verbosity=2)
