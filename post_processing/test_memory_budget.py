"""Tests for the pre-flight memory budget (_MemoryBudget) and
_compressed_peak_class integration.

The _MemoryBudget class estimates whether a chunk's KV peak will push
the MPS pool past the machine's cap, and returns a compression level
when it will. These tests verify the estimation logic, calibration,
and the compression level selection.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from post_processing.inference import (
    _MemoryBudget,
    _PREFLIGHT_SAFETY_FRACTION,
    _DEFAULT_GIB_PER_1000_TOKENS,
    PEAK_CLASSES,
    peak_image_tokens,
)


class TestMemoryBudget:
    """Unit tests for the _MemoryBudget pre-flight estimator."""

    def test_no_pool_fn_always_fits(self):
        """Without a pool_fn (CPU boxes), the check always passes."""
        mb = _MemoryBudget(pool_fn=None)
        fits, headroom, est, level = mb.check(10000)
        assert fits is True
        assert headroom is None
        assert level == 0

    def test_no_growth_when_at_or_below_max(self):
        """A peak at or below the max seen so far reuses the reservation."""
        mb = _MemoryBudget(pool_fn=lambda: (10.0, 5.0))
        mb.calibrate(4000, 3.0)
        est = mb.estimate_growth(3000)
        assert est == 0.0
        fits, _, _, level = mb.check(3000)
        assert fits is True
        assert level == 0

    def test_growth_above_max_uses_default_rate(self):
        """Before calibration, the default GiB/1000-tokens rate applies."""
        mb = _MemoryBudget(pool_fn=lambda: (10.0, 5.0))
        est = mb.estimate_growth(5000)
        # delta = 5000, linear = 5000 * 2.5 / 1000 = 12.5 GiB
        assert abs(est - 12.5) < 1e-9

    def test_calibration_updates_rate(self):
        """After calibration, the measured rate replaces the default."""
        mb = _MemoryBudget(pool_fn=lambda: (10.0, 5.0))
        mb.calibrate(4000, 4.0)  # rate = 1 GiB/1000
        assert abs(mb._gib_per_1000 - 1.0) < 1e-9
        est = mb.estimate_growth(6000)
        # delta = 2000, linear = 2000*1/1000 = 2.0; max(2.5, 2.0) = 2.5
        assert abs(est - 2.5) < 1e-9

    def test_check_fits_when_growth_within_safety(self):
        """When estimated growth is below SAFETY_FRACTION * headroom, fits."""
        mb = _MemoryBudget(pool_fn=lambda: (10.0, 5.0))
        mb.calibrate(4000, 4.0)  # rate = 1 GiB/1000
        fits, headroom, est, level = mb.check(6000)
        # delta=2000, est=max(2.5, 2.0)=2.5 < 8.0 (0.8*10) -> fits
        assert fits is True
        assert headroom == 10.0
        assert level == 0

    def test_check_level1_when_growth_exceeds_safety(self):
        """When growth exceeds safety but fits in full headroom: level 1."""
        mb = _MemoryBudget(pool_fn=lambda: (3.0, 5.0))
        mb.calibrate(1000, 3.0)  # rate = 3 GiB/1000
        # peak 1900: delta=900, est=max(2.5, 2.7)=2.7
        # 2.7 > 2.4 (0.8*3) -> not fits; 2.7 <= 3.0 -> level 1
        fits, headroom, est, level = mb.check(1900)
        assert fits is False
        assert level == 1
        assert abs(est - 2.7) < 0.01

    def test_check_level2_when_growth_exceeds_headroom(self):
        """When growth exceeds ALL headroom: level 2 (aggressive)."""
        mb = _MemoryBudget(pool_fn=lambda: (2.0, 5.0))
        mb.calibrate(1000, 5.0)  # rate = 5 GiB/1000
        fits, headroom, est, level = mb.check(5000)
        assert fits is False
        assert level == 2

    def test_max_peak_tracks_high_water(self):
        """The max peak is the high-water mark across all calibrated chunks."""
        mb = _MemoryBudget(pool_fn=lambda: (10.0, 5.0))
        mb.calibrate(3000, 2.0)
        mb.calibrate(5000, 3.0)
        mb.calibrate(4000, 1.0)
        assert mb._max_peak_tokens == 5000

    def test_zero_growth_does_not_update_rate(self):
        """A zero-growth observation doesn't recalibrate."""
        mb = _MemoryBudget(pool_fn=lambda: (10.0, 5.0))
        mb.calibrate(4000, 4.0)
        old_rate = mb._gib_per_1000
        mb.calibrate(3000, 0.0)
        assert mb._gib_per_1000 == old_rate


class TestCompressedPeakClass:
    """Verify the PEAK_CLASSES indexing logic used by _compressed_peak_class."""

    def test_class_token_counts(self):
        """Each PEAK_CLASS has the expected vision token count."""
        expected = {
            (736, 2048): 1472,
            (384, 2048): 768,
            (160, 2048): 320,
            (96, 2048): 192,
            (64, 2048): 128,
        }
        for cls, tokens in expected.items():
            assert peak_image_tokens(*cls) == tokens

    def test_dropping_one_class_reduces_tokens(self):
        """Dropping one class from 736 should land at 384."""
        start_idx = 0
        target_idx = min(start_idx + 1, len(PEAK_CLASSES) - 1)
        assert PEAK_CLASSES[target_idx] == (384, 2048)
        assert peak_image_tokens(*PEAK_CLASSES[target_idx]) == 768

    def test_dropping_two_classes_reduces_more(self):
        """Dropping two classes from 736 should land at 160."""
        start_idx = 0
        target_idx = min(start_idx + 2, len(PEAK_CLASSES) - 1)
        assert PEAK_CLASSES[target_idx] == (160, 2048)
        assert peak_image_tokens(*PEAK_CLASSES[target_idx]) == 320

    def test_already_smallest_class_stays(self):
        """Dropping from the smallest class (64) stays at 64."""
        start_idx = len(PEAK_CLASSES) - 1
        target_idx = min(start_idx + 2, len(PEAK_CLASSES) - 1)
        assert target_idx == start_idx
        assert PEAK_CLASSES[target_idx] == (64, 2048)