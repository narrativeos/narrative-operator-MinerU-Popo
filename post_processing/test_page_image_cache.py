"""Regression tests for the page render cache (PageImageCache).

The contd/title/image phases each re-walk the same physical pages;
PageImageCache renders each page once (fitz get_pixmap) and stores it
under the work dir, so later phases decode the stored JPEG instead of
re-rendering the PDF. These tests pin the cache semantics:
  - first get() renders and stores; a fresh cache decodes the stored file
  - stored bytes are stable across re-opens (no partial files)
  - concat() output matches the old concatenate_pdf_pages_with_border shape
  - missing PDF -> 100x100 placeholder, same as the old function
  - unwritable cache dir -> degrade to direct rendering (enabled=False)
  - the in-memory LRU is bounded (MEM_PAGES)
"""
import base64
import io
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import fitz
from PIL import Image

from inference import (
    PageImageCache,
    concatenate_pdf_pages_with_border,
)


def _make_pdf(path, n_pages=2):
    doc = fitz.open()
    for i in range(n_pages):
        page = doc.new_page(width=300, height=400)
        page.insert_text((20, 40), f"Page {i + 1} body text")
    doc.save(path)
    doc.close()
    return path


def _decode(b64):
    return Image.open(io.BytesIO(base64.b64decode(b64)))


class PageImageCacheTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="popo_pagecache_")
        self.tmp = self._tmp.name
        self.pdf = os.path.join(self.tmp, "sample.pdf")
        _make_pdf(self.pdf, 2)

    def tearDown(self):
        self._tmp.cleanup()

    def test_get_renders_once_and_reuses_file(self):
        cache = PageImageCache(os.path.join(self.tmp, "pages"), self.pdf)
        img = cache.get(1)
        self.assertEqual(img.size, (300, 400))
        path = os.path.join(self.tmp, "pages", "page_00001.jpg")
        self.assertTrue(os.path.isfile(path))
        with open(path, "rb") as f:
            stored = f.read()
        # A fresh cache (the next phase) decodes the stored file; readers
        # never rewrite it, so the bytes are stable across re-opens.
        cache2 = PageImageCache(os.path.join(self.tmp, "pages"), self.pdf)
        img2 = cache2.get(1)
        with open(path, "rb") as f:
            self.assertEqual(f.read(), stored)
        # The decoded page is pixel-identical to a direct decode of the file.
        direct = Image.open(path)
        direct.load()
        self.assertEqual(list(img2.getdata()), list(direct.getdata()))
        # The in-memory LRU serves the same object within a phase.
        self.assertIs(cache.get(1), img)

    def test_concat_shape_and_border(self):
        cache = PageImageCache(os.path.join(self.tmp, "pages"), self.pdf)
        b64 = cache.concat([1, 2])
        img = _decode(b64)
        # Two 300x400 pages stacked with the 5-px border between them:
        # raw stack 300x805, then floored to the 32px token grid.
        self.assertEqual(img.size, (288, 800))

    def test_missing_pdf_placeholder(self):
        missing = os.path.join(self.tmp, "nope.pdf")
        cache = PageImageCache(os.path.join(self.tmp, "pages2"), missing)
        img = cache.get(1)
        self.assertEqual(img.size, (100, 100))
        b64 = cache.concat([1, 2])
        self.assertEqual(_decode(b64).size, (100, 100))

    def test_unwritable_cache_dir_degrades(self):
        blocker = os.path.join(self.tmp, "blocker")
        with open(blocker, "w") as f:
            f.write("x")
        cache = PageImageCache(os.path.join(blocker, "pages"), self.pdf)
        self.assertFalse(cache.enabled)
        img = cache.get(1)  # direct render, no file
        self.assertEqual(img.size, (300, 400))
        self.assertFalse(os.path.isdir(os.path.join(blocker, "pages")))

    def test_lru_bounded(self):
        pdf = os.path.join(self.tmp, "big.pdf")
        _make_pdf(pdf, 20)
        cache = PageImageCache(os.path.join(self.tmp, "pages3"), pdf)
        for n in range(1, 21):
            cache.get(n)
        self.assertEqual(len(cache._mem), PageImageCache.MEM_PAGES)
        self.assertNotIn(1, cache._mem)
        self.assertIn(20, cache._mem)
        # Evicted pages are still on disk for later phases.
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "pages3", "page_00001.jpg")))
        cache.get(2)
        self.assertEqual(len(cache._mem), PageImageCache.MEM_PAGES)
        self.assertNotIn(3, cache._mem)


class BackwardCompatTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="popo_pagecompat_")
        self.tmp = self._tmp.name
        self.pdf = os.path.join(self.tmp, "sample.pdf")
        _make_pdf(self.pdf, 2)

    def tearDown(self):
        self._tmp.cleanup()

    def test_concatenate_pdf_pages_with_border(self):
        b64 = concatenate_pdf_pages_with_border(self.pdf, [1, 2])
        img = _decode(b64)
        # Raw stack 300x805, floored to the 32px token grid.
        self.assertEqual(img.size, (288, 800))

    def test_missing_pdf_placeholder(self):
        b64 = concatenate_pdf_pages_with_border(os.path.join(self.tmp, "nope.pdf"), [1])
        self.assertEqual(_decode(b64).size, (100, 100))


if __name__ == "__main__":
    unittest.main()