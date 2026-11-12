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


class TestCover(unittest.TestCase):
    def _build(self, tree, doc_id="doc1", **kwargs):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name) / "doc1.epub"
        stats = build_epub(tree, None, out, doc_id=doc_id, **kwargs)
        zf = zipfile.ZipFile(out)
        self.addCleanup(zf.close)
        return stats, zf, {n: zf.read(n) for n in zf.namelist()}

    def test_cover_page_and_image_are_packaged(self):
        _, zf, data = self._build(_sample_tree())
        self.assertIn("OEBPS/cover.xhtml", zf.namelist())
        self.assertIn("OEBPS/cover-image.svg", zf.namelist())
        ET.fromstring(zf.read("OEBPS/cover-image.svg"))  # the SVG is XML too
        opf = _read(zf, "OEBPS/content.opf")
        self.assertIn('properties="cover-image"', opf)
        self.assertIn('<meta name="cover" content="cover-image"/>', opf)
        self.assertIn('<reference type="cover"', opf)
        # Cover leads the reading order.
        self.assertLess(opf.index('<itemref idref="cover"/>'), opf.index('<itemref idref="ch1"/>'))
        # The cover page shows the generated title page.
        cover = _read(zf, "OEBPS/cover.xhtml")
        self.assertIn('src="cover-image.svg"', cover)
        self.assertIn('epub:type="cover"', cover)

    def test_cover_shows_the_document_title(self):
        # No explicit title: the first level-1 heading is the document title,
        # and it is what both the cover and dc:title carry.
        _, zf, _ = self._build(_sample_tree())
        svg = _read(zf, "OEBPS/cover-image.svg")
        self.assertIn("<title>Chapter One</title>", svg)
        self.assertIn("<dc:title>Chapter One</dc:title>", _read(zf, "OEBPS/content.opf"))

    def test_long_title_wraps_inside_the_cover(self):
        from api.services.epub_builder import (
            _COVER_MAX_LINES,
            _COVER_WIDTH,
            _text_width,
            _wrap_lines,
        )

        title = "Hydraulic " * 40 + "pump station design and maintenance manual"
        lines = _wrap_lines(title, 68, _COVER_WIDTH - 200, _COVER_MAX_LINES)
        self.assertLessEqual(len(lines), _COVER_MAX_LINES)
        for line in lines:
            self.assertLessEqual(_text_width(line, 68), _COVER_WIDTH - 200)

    def test_cjk_title_wraps_per_character(self):
        from api.services.epub_builder import _COVER_WIDTH, _wrap_lines

        lines = _wrap_lines("液压泵站设计与维护手册" * 4, 68, _COVER_WIDTH - 200, 8)
        self.assertGreater(len(lines), 1)
        self.assertTrue(all(len(line) < 20 for line in lines))


class TestCoverJudgement(unittest.TestCase):
    """The cover is judged from MinerU's page types: a real cover image beats
    the generated title page."""

    FULL_PAGE = [0.04, 0.03, 0.96, 0.97]      # area ~0.88: a scanned cover
    PART_PAGE = [0.10, 0.10, 0.70, 0.70]      # area 0.36: cover-page artwork
    NEAR_FULL = [0.05, 0.04, 0.97, 0.98]      # area ~0.86

    def _build(self, tree, images_root, page_types=None, cover_src_hint=None):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name) / "doc1.epub"
        stats = build_epub(
            tree, images_root, out, doc_id="doc1",
            page_types=page_types, cover_src_hint=cover_src_hint,
        )
        zf = zipfile.ZipFile(out)
        self.addCleanup(zf.close)
        return stats, zf

    def _mineru_root(self, names):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "mineru"
        (root / "images").mkdir(parents=True)
        for name in names:
            (root / "images" / f"{name}.jpg").write_bytes(b"\xff\xd8fakejpeg")
        return root

    def _tree_with_images(self, placements):
        return _tree(
            _node("text", title="Chapter One", level=1, content="body", children=[]),
            *[
                _node(
                    "image",
                    title=f"Fig {i + 1}",
                    img_path=f"images/{name}.jpg",
                    location=[{"bbox": bbox, "page": page}],
                )
                for i, (name, page, bbox) in enumerate(placements)
            ],
        )

    def test_cover_page_image_is_used_as_the_cover(self):
        root = self._mineru_root(["cover", "fig1"])
        tree = self._tree_with_images(
            [("cover", 1, self.FULL_PAGE), ("fig1", 7, self.PART_PAGE)]
        )
        stats, zf = self._build(tree, root, page_types={"1": "cover", "3": "toc"})
        names = zf.namelist()
        self.assertEqual(stats["cover"], "images/cover.jpg")
        # The cover image is the document's own: no generated title page in
        # the package, and the image is not copied a second time.
        self.assertNotIn("OEBPS/cover-image.svg", names)
        self.assertEqual(names.count("OEBPS/images/cover.jpg"), 1)
        opf = _read(zf, "OEBPS/content.opf")
        self.assertIn('<item id="img1" href="images/cover.jpg"', opf)
        self.assertIn('media-type="image/jpeg" properties="cover-image"/>', opf)
        self.assertIn('<meta name="cover" content="img1"/>', opf)
        self.assertIn('src="images/cover.jpg"', _read(zf, "OEBPS/cover.xhtml"))

    def test_full_page_first_page_counts_without_a_page_label(self):
        root = self._mineru_root(["scan1"])
        tree = self._tree_with_images([("scan1", 1, self.NEAR_FULL)])
        stats, zf = self._build(tree, root)
        self.assertEqual(stats["cover"], "images/scan1.jpg")
        self.assertNotIn("OEBPS/cover-image.svg", zf.namelist())

    def test_small_first_page_image_is_not_a_cover(self):
        # A logo or scheme on page 1 of an article: keep the generated title
        # page rather than shipping a wrong cover.
        root = self._mineru_root(["logo"])
        tree = self._tree_with_images([("logo", 1, [0.7, 0.02, 0.95, 0.12])])
        stats, zf = self._build(tree, root)
        self.assertEqual(stats["cover"], "generated")
        self.assertIn("OEBPS/cover-image.svg", zf.namelist())
        self.assertIn('src="cover-image.svg"', _read(zf, "OEBPS/cover.xhtml"))

    def test_image_on_an_inner_cover_page_needs_no_full_page(self):
        root = self._mineru_root(["art"])
        tree = self._tree_with_images([("art", 2, self.PART_PAGE)])
        stats, zf = self._build(tree, root, page_types={"2": "cover"})
        self.assertEqual(stats["cover"], "images/art.jpg")

    def test_unresolvable_cover_falls_back_to_the_generated_page(self):
        root = self._mineru_root(["fig1"])
        tree = self._tree_with_images([("missing", 1, self.FULL_PAGE)])
        stats, zf = self._build(tree, root, page_types={"1": "cover"})
        self.assertEqual(stats["cover"], "generated")
        self.assertEqual(stats["images_missing"], ["images/missing.jpg"])
        self.assertIn("OEBPS/cover-image.svg", zf.namelist())

    def test_non_normalized_bbox_is_not_guessed_at(self):
        from api.services.epub_builder import _page_and_area

        page, area = _page_and_area(
            {"location": [{"bbox": [0, 0, 595, 842], "page": 1}]}
        )
        self.assertEqual((page, area), (1, 0.0))
        page, area = _page_and_area(
            {"location": [{"bbox": [0.1, 0.1, 0.9, 0.9], "page": 4}]}
        )
        self.assertEqual(page, 4)
        self.assertAlmostEqual(area, 0.64, places=6)

    def _blocks(self, placements):
        """Inference blocks: one image per (name, page, page_type, bbox)."""
        return [
            {
                "type": "image",
                "page": page,
                "page_type": page_type,
                "img_path": f"images/{name}.jpg",
                "bbox": bbox,
            }
            for name, page, page_type, bbox in placements
        ]

    def test_cover_page_image_from_blocks_is_used_though_the_tree_lacks_it(self):
        # MinerU labels page 1 as a cover page, but the tree builder drops the
        # visual elements sitting on it, so the inference blocks are the only
        # place that cover image still exists.
        from api.services.epub_builder import pick_cover_from_blocks

        root = self._mineru_root(["cover"])
        hint = pick_cover_from_blocks(
            self._blocks([("cover", 1, "cover", self.FULL_PAGE)]), {"1": "cover"}
        )
        self.assertEqual(hint, "images/cover.jpg")
        tree = _tree(_node("text", title="Chapter One", level=1, content="body"))
        stats, zf = self._build(tree, root, cover_src_hint=hint)
        self.assertEqual(stats["cover"], "images/cover.jpg")
        self.assertIn("OEBPS/images/cover.jpg", zf.namelist())
        self.assertNotIn("OEBPS/cover-image.svg", zf.namelist())
        self.assertIn('src="images/cover.jpg"', _read(zf, "OEBPS/cover.xhtml"))
        # The body never referenced it, so a hint that resolves is not an
        # embedded body image either - the count stays as the tree reports it.
        self.assertEqual(stats["images_missing"], [])

    def test_secondary_cover_type_counts(self):
        from api.services.epub_builder import pick_cover_from_blocks

        block = {
            "type": "image",
            "page": 1,
            "page_type": "toc",
            "mineru_page_type_secondary": "cover",
            "img_path": "images/cover.jpg",
            "bbox": self.FULL_PAGE,
        }
        self.assertEqual(pick_cover_from_blocks([block]), "images/cover.jpg")
        # The inference output wraps its blocks in a dict; both shapes work.
        self.assertEqual(pick_cover_from_blocks({"blocks": [block]}), "images/cover.jpg")

    def test_blocks_ignore_images_that_are_not_the_cover(self):
        from api.services.epub_builder import pick_cover_from_blocks

        # A full-page figure on a text page: no cover annotation to act on.
        blocks = self._blocks([("fig9", 5, "text", self.FULL_PAGE)])
        self.assertEqual(pick_cover_from_blocks(blocks, {"1": "cover"}), "")
        # On a cover page, but too small to be the cover itself.
        small = self._blocks([("logo", 1, "cover", [0.7, 0.02, 0.95, 0.12])])
        self.assertEqual(pick_cover_from_blocks(small, {"1": "cover"}), "")
        # Pixel coordinates tell us nothing, so nothing is picked.
        pixels = self._blocks([("cover", 1, "cover", [0, 0, 595, 842])])
        self.assertEqual(pick_cover_from_blocks(pixels, {"1": "cover"}), "")

    def test_unresolvable_hint_is_not_reported_as_a_missing_image(self):
        root = self._mineru_root(["fig1"])
        tree = _tree(_node("text", title="Chapter One", level=1, content="body"))
        stats, zf = self._build(tree, root, cover_src_hint="images/gone.jpg")
        self.assertEqual(stats["cover"], "generated")
        self.assertEqual(stats["images_missing"], [])
        self.assertIn("OEBPS/cover-image.svg", zf.namelist())


class TestTableOfContents(unittest.TestCase):
    def _build(self, tree, **kwargs):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name) / "doc1.epub"
        stats = build_epub(tree, None, out, doc_id="doc1", **kwargs)
        zf = zipfile.ZipFile(out)
        self.addCleanup(zf.close)
        return stats, zf

    def test_nav_is_in_the_spine(self):
        _, zf = self._build(_sample_tree())
        opf = _read(zf, "OEBPS/content.opf")
        self.assertIn('<itemref idref="nav" linear="no"/>', opf)

    def test_nav_and_ncx_are_nested_by_level(self):
        tree = _tree(
            _node("text", title="Chapter One", level=1, content="a"),
            _node("text", title="Section 1.1", level=2, content="b"),
            _node("text", title="Sub 1.1.1", level=3, content="c"),
            _node("text", title="Section 1.2", level=2, content="d"),
        )
        stats, zf = self._build(tree)
        self.assertEqual(stats["toc_entries"], 4)
        nav = _read(zf, "OEBPS/nav.xhtml")
        self.assertIn('<ol class="depth-2">', nav)
        self.assertIn('<ol class="depth-3">', nav)
        ncx = _read(zf, "OEBPS/toc.ncx")
        ET.fromstring(zf.read("OEBPS/toc.ncx"))
        self.assertIn('<meta name="dtb:depth" content="3"/>', ncx)
        # playOrder counts the nested walk, not the flat one.
        self.assertIn('<navPoint id="np4"', ncx)

    def test_headingless_document_still_has_a_nonempty_outline(self):
        stats, zf = self._build(_tree(_node("text", content="only body text")))
        self.assertEqual(stats["toc_entries"], 1)
        nav = _read(zf, "OEBPS/nav.xhtml")
        self.assertIn('<a href="chapter-1.xhtml#top">', nav)
        ET.fromstring(zf.read("OEBPS/toc.ncx"))  # an empty navMap would be invalid
        self.assertIn("#top", _read(zf, "OEBPS/toc.ncx"))
        self.assertIn('id="top"', _read(zf, "OEBPS/chapter-1.xhtml"))

    def test_language_is_sniffed_from_the_tree(self):
        tree = _tree(
            _node("text", title="第一章 液压泵站", level=1, content="液压泵站的设计与维护。"),
        )
        _, zf = self._build(tree)
        self.assertIn("<dc:language>zh-CN</dc:language>", _read(zf, "OEBPS/content.opf"))
        self.assertIn('xml:lang="zh-CN"', _read(zf, "OEBPS/chapter-1.xhtml"))
        self.assertIn("<h1>目录</h1>", _read(zf, "OEBPS/nav.xhtml"))
        # An explicit tag still wins.
        _, zf = self._build(tree, lang="en")
        self.assertIn("<dc:language>en</dc:language>", _read(zf, "OEBPS/content.opf"))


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
