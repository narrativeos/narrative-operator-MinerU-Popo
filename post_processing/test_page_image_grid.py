"""Tests for the 32px token-grid alignment of chunk images (Layer 2 of the
page/image control algorithm).

The Qwen3-VL processor samples on a 32px grid (patch 16 x merge 2) and
re-resamples off-grid input; concatenate_page_images must therefore hand it
grid-aligned images: long edge floored to POPO_IMAGE_MAX_DIM (the memory
cap), short edge at the nearest grid multiple, and no upscale on the
no-resize path.

Run: python3 test_page_image_grid.py
"""
import base64
import io
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image
import inference


def stack_size(n_pages, page_w, page_h, max_dim="2048"):
    """Run n pages of page_w x page_h through concatenate_page_images and
    return the decoded pixel size of the result."""
    old = os.environ.get("POPO_IMAGE_MAX_DIM")
    os.environ["POPO_IMAGE_MAX_DIM"] = max_dim
    try:
        pages = [Image.new('RGB', (page_w, page_h), color='white')
                 for _ in range(n_pages)]
        b64 = inference.concatenate_page_images(pages)
    finally:
        if old is None:
            os.environ.pop("POPO_IMAGE_MAX_DIM", None)
        else:
            os.environ["POPO_IMAGE_MAX_DIM"] = old
    img = Image.open(io.BytesIO(base64.b64decode(b64)))
    return img.size


class TestGridAlignment(unittest.TestCase):
    def test_large_stack_snaps_to_grid(self):
        # Yearbook-shaped: 10 pages of 909x1235 -> stack 909x12395.
        # Long edge (h) floors to 2048; short edge 150 -> nearest multiple
        # of 32 is 160 (|150-128|=22, |150-160|=10).
        w, h = stack_size(10, 909, 1235)
        self.assertEqual(2048, h)
        self.assertEqual(160, w)
        self.assertEqual(0, w % 32)
        self.assertEqual(0, h % 32)

    def test_long_edge_never_exceeds_cap(self):
        for max_dim in ("2048", "1024", "512"):
            w, h = stack_size(10, 909, 1235, max_dim=max_dim)
            self.assertLessEqual(max(w, h), int(max_dim))
            self.assertEqual(0, max(w, h) % 32)
            self.assertEqual(0, min(w, h) % 32)

    def test_landscape_stack(self):
        # Wide pages (1235x909), 4 stacked: raw stack 1235x3651.
        # The long edge is the HEIGHT here (2048); the width 692 snaps to
        # the nearest grid multiple, 704.
        w, h = stack_size(4, 1235, 909)
        self.assertEqual((704, 2048), (w, h))
        self.assertEqual(0, w % 32)
        self.assertEqual(0, h % 32)

    def test_single_page_floors_to_grid(self):
        # No-resize path: 909x1235 floors to 896x1216 (never upsampled).
        w, h = stack_size(1, 909, 1235)
        self.assertEqual((896, 1216), (w, h))

    def test_small_page_floors(self):
        # 16kai-shaped page 522x737 -> 512x736.
        w, h = stack_size(1, 522, 737)
        self.assertEqual((512, 736), (w, h))

    def test_already_aligned_page_untouched(self):
        # A grid-aligned page under the cap is not re-resampled.
        w, h = stack_size(1, 896, 1216)
        self.assertEqual((896, 1216), (w, h))

    def test_degenerate_tiny_page_keeps_one_cell(self):
        # Below one grid cell: clamped to one cell, not zero.
        w, h = stack_size(1, 20, 20)
        self.assertEqual((32, 32), (w, h))


if __name__ == "__main__":
    unittest.main(verbosity=2)