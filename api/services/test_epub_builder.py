"""Tests for api/services/epub_builder.py (EPUB 3 rendering)."""

import io
import sys
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from api.services.epub_builder import build_epub


def _node(node_type="text", **kwargs):
    node = {"type": node_type, "title": "", "content": "", "level": -1, "children": []}
    node.update(kwargs)
    return node


def _tree(*children):
    return _node("root", children=list(children))


def _sample_tree():
    return _tree(
        _node("text", title="Chapter One", level=1, content="Intro one<|txt_split|>Intro two"),
        _node("text", title="Section 1.1", level=2, content="Body &amp; more <b>bold</b>"),
        _node("image", title="Fig 1", img_path="images/fig1.jpg"),
        _node("table", title="Tab 1", content="<table><tr><td>x</td></tr></table>"),
        _node("footer", title="Page 1 - footer - 1", content="99"),
        _node("text", title="Chapter Two", level=1, content="Second chapter text"),
    )


def _read(zf, name):
    return zf.read(name).decode("utf-8")


class TestBuildEpub(unittest.TestCase):
    def _build(self, tree, images_root=None, doc_id="doc1"):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name) / "doc1.epub"
        stats = build_epub(tree, images_root, out, doc_id=doc_id)
        with zipfile.ZipFile(out) as zf:
            data = {n: zf.read(n) for n in zf.namelist()}
        zf = zipfile.ZipFile(out)
        self.addCleanup(zf.close)
        return stats, zf, data

    def test_package_layout_and_mimetype(self):
        stats, zf, data = self._build(_sample_tree())
        names = zf.namelist()
        self.assertEqual(names[0], "mimetype")
        self.assertEqual(data["mimetype"], b"application/epub+zip")
        self.assertEqual(zf.getinfo("mimetype").compress_type, zipfile.ZIP_STORED)
        for required in (
            "META-INF/container.xml",
            "OEBPS/content.opf",
            "OEBPS/nav.xhtml",
            "OEBPS/toc.ncx",
            "OEBPS/chapter-1.xhtml",
            "OEBPS/chapter-2.xhtml",
        ):
            self.assertIn(required, names)
        self.assertEqual(stats["chapters"], 2)

    def test_xml_parts_are_wellformed(self):
        _, zf, _ = self._build(_sample_tree())
        for name in ("META-INF/container.xml", "OEBPS/content.opf", "OEBPS/toc.ncx"):
            ET.fromstring(zf.read(name))  # raises on malformed XML

    def test_headings_paragraphs_and_noise_skipped(self):
        _, zf, _ = self._build(_sample_tree())
        ch1 = _read(zf, "OEBPS/chapter-1.xhtml")
        self.assertIn('<h1 id="h1">Chapter One</h1>', ch1)
        self.assertIn('<h2 id="h2">Section 1.1</h2>', ch1)
        self.assertIn("<p>Intro one</p>", ch1)
        self.assertIn("<p>Intro two</p>", ch1)
        self.assertNotIn("footer", ch1)
        self.assertNotIn("Page 1 - footer - 1", ch1)

    def test_toc_anchors_match_headings(self):
        _, zf, _ = self._build(_sample_tree())
        nav = _read(zf, "OEBPS/nav.xhtml")
        self.assertIn("chapter-1.xhtml#h1", nav)
        self.assertIn("chapter-1.xhtml#h2", nav)
        self.assertIn("chapter-2.xhtml#h3", nav)
        ch2 = _read(zf, "OEBPS/chapter-2.xhtml")
        self.assertIn('<h1 id="h3">Chapter Two</h1>', ch2)

    def test_image_embedded_and_referenced(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "mineru"
            (root / "images").mkdir(parents=True)
            (root / "images" / "fig1.jpg").write_bytes(b"\xff\xd8fakejpeg")
            stats, zf, data = self._build(_sample_tree(), images_root=root)
            self.assertIn("OEBPS/images/fig1.jpg", zf.namelist())
            self.assertEqual(data["OEBPS/images/fig1.jpg"], b"\xff\xd8fakejpeg")
            self.assertEqual(stats["images_embedded"], ["images/fig1.jpg"])
            self.assertEqual(stats["images_missing"], [])
            ch1 = _read(zf, "OEBPS/chapter-1.xhtml")
            self.assertIn('<img src="images/fig1.jpg" alt="Fig 1"/>', ch1)
            opf = _read(zf, "OEBPS/content.opf")
            self.assertIn('media-type="image/jpeg"', opf)

    def test_missing_image_skipped_and_reported(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "mineru"
            root.mkdir()
            stats, zf, _ = self._build(_sample_tree(), images_root=root)
            self.assertEqual(stats["images_embedded"], [])
            self.assertEqual(stats["images_missing"], ["images/fig1.jpg"])
            ch1 = _read(zf, "OEBPS/chapter-1.xhtml")
            self.assertNotIn("<img", ch1)

    def test_table_html_embedded(self):
        _, zf, _ = self._build(_sample_tree())
        ch1 = _read(zf, "OEBPS/chapter-1.xhtml")
        self.assertIn("<table><tr><td>x</td></tr></table>", ch1)

    def test_empty_tree_still_valid_package(self):
        stats, zf, _ = self._build(_node("root"))
        self.assertEqual(stats["chapters"], 1)
        ET.fromstring(zf.read("OEBPS/content.opf"))


class TestZipInclusion(unittest.TestCase):
    def test_build_result_zip_includes_epub(self):
        from api.main import _build_result_zip

        with TemporaryDirectory() as tmp:
            epub = Path(tmp) / "doc1.epub"
            epub.write_bytes(b"EPUBBYTES")
            blob = _build_result_zip("doc1", {"doc_id": "doc1"}, "# Doc\n", epub_path=str(epub))
            with zipfile.ZipFile(io.BytesIO(blob)) as zf:
                self.assertEqual(
                    sorted(zf.namelist()), ["doc1.epub", "doc1.json", "doc1.md"]
                )
                self.assertEqual(zf.read("doc1.epub"), b"EPUBBYTES")


if __name__ == "__main__":
    unittest.main()
