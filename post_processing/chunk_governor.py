"""Measured adaptive chunk sizing (strata-mlx borrow B).

The 2-D workload's "row width" (pages per chunk) is tuned continuously from
what the machine actually does, instead of one fixed size with a discrete
crash trigger as the only response:

  * after every finished chunk the caller records the pool headroom and the
    pool growth of that chunk (the MPS allocator pool is unreclaimable, so
    consecutive end-of-chunk readings bracket each chunk's growth);
  * the governor keeps an exponential moving average of the per-chunk growth
    and projects it onto the next chunk's size;
  * when the projected growth would eat more than SHRINK_FRACTION of the
    measured headroom, the next chunk shrinks (halved on a severe breach,
    one page otherwise);
  * when the pool is sparse — plenty of headroom AND small measured growth —
    the governor grows by one page, but only after GROW_STREAK consecutive
    comfortable observations (hysteresis against oscillation) and never
    while a chunk grows more than GROW_MAX_GROWTH GiB (the mid-document
    safety margin: if chunks are already growing that much, a bigger chunk
    is likely to breach).
  * a quality-side force_shrink (e.g. the chunk's prompt overflowed the text
    budget even at the floor cap) halves the size regardless of the pool
    reading;

The worker's mid-chunk / after-chunk pool checks stay in place as the
backstop; the governor's job is to keep the pool far enough from the cap
that the backstop never fires.
"""
import os


class ChunkSizeGovernor:
    """Pick the next chunk size from measured pool headroom and growth."""

    SHRINK_FRACTION = 0.75   # shrink when projected growth > 75% of headroom
    GROW_STREAK = 2          # consecutive comfortable observations to grow
    GROW_MAX_GROWTH = 4.0    # GiB: never grow while chunks grow more than this

    def __init__(self, initial, lo=2, hi=None, pool_fn=None, grow_step=None):
        self.lo = lo
        self.hi = hi if hi is not None else max(initial, 8)
        self.size = min(max(initial, lo), self.hi)
        self.pool_fn = pool_fn
        self.grow_step = grow_step if grow_step is not None else int(
            os.environ.get("POPO_CHUNK_GROWTH", "1"))
        self.total = 1
        self._ema_growth = None
        self._roomy_streak = 0
        self.history = []

    def next_size(self):
        """The size for the next chunk (asked by adaptive_chunk per chunk)."""
        return self.size

    def observe(self, pages, seconds, headroom_gib=None, growth_gib=None,
                force_shrink=False):
        """Record one finished chunk; returns the size for the next chunk.

        force_shrink is a quality-side signal (the chunk's prompt overflowed
        the text budget even at the floor cap): it shrinks regardless of the
        pool reading - halving, since halving the page count roughly halves
        the block count as well, restoring the budget.
        """
        if growth_gib is not None:
            g = max(0.0, float(growth_gib))
            self._ema_growth = g if self._ema_growth is None else \
                0.7 * self._ema_growth + 0.3 * g
        if force_shrink:
            self._roomy_streak = 0
            self.size = max(self.lo, self.size // 2)
            self.history.append({"pages": pages, "seconds": seconds,
                                 "headroom_gib": headroom_gib,
                                 "growth_gib": growth_gib,
                                 "next_size": self.size})
            if len(self.history) > 64:
                self.history.pop(0)
            return self.size
        if headroom_gib is None or self._ema_growth is None:
            # No pool reading (CPU boxes, torch unavailable): hold the size.
            if headroom_gib is None:
                self._roomy_streak = 0
            self.history.append({"pages": pages, "seconds": seconds,
                                 "headroom_gib": headroom_gib,
                                 "growth_gib": growth_gib,
                                 "next_size": self.size})
            return self.size

        per_page = self._ema_growth / max(1, pages)
        expected = per_page * self.size
        if expected > self.SHRINK_FRACTION * headroom_gib:
            # Tight: shrink. Halve on a severe breach (projected growth
            # would exceed ALL the headroom), one page otherwise.
            self._roomy_streak = 0
            self.size = max(self.lo,
                            self.size // 2 if expected > headroom_gib
                            else self.size - 1)
        elif expected < 0.5 * headroom_gib and \
                self._ema_growth < self.GROW_MAX_GROWTH:
            # Sparse: grow by one page after GROW_STREAK consecutive
            # comfortable observations (hysteresis against oscillation).
            self._roomy_streak += 1
            if self._roomy_streak >= self.GROW_STREAK and self.size < self.hi:
                self.size = min(self.hi, self.size + self.grow_step)
        else:
            self._roomy_streak = 0

        self.history.append({"pages": pages, "seconds": seconds,
                             "headroom_gib": headroom_gib,
                             "growth_gib": growth_gib,
                             "next_size": self.size})
        if len(self.history) > 64:
            self.history.pop(0)
        return self.size
