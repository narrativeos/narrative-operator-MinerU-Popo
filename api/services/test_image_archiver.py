"""Tests for api/services/image_archiver.py (embed_images archiving)."""

import io
import sys
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from api.services.image_archiver import archive_images, collect_image_paths


def _node(**kwargs):
    node = {"type": "image", "title": "", "children": []}
    node.update(kwargs)
    return node


def _tree(*children):
    return {"type": "document", "title": "doc", "children": list(children)}


class TestCollectImagePaths(unittest.TestCase):
    def test_collects_nested_and_dedupes(self):
        tree = _tree(
            _node(img_path="images/a.jpg"),
            _tree(
                _node(img_path="images/b.png"),
                _node(img_path="images/a.jpg"),  # duplicate
            ),
            _node(img_path="  "),  # blank, ignored
            _node(),  # no img_path
        )
        self.assertEqual(collect_image_paths(tree), ["images/a.jpg", "images/b.png"])

    def test_accepts_list_root(self):
        nodes = [_node(img_path="images/a.jpg"), _node(img_path="images/b.jpg")]
        self.assertEqual(collect_image_paths(nodes), ["images/a.jpg", "images/b.jpg"])


class TestArchiveImages(unittest.TestCase):
    def test_copies_referenced_images_preserving_relative_path(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "mineru"
            (source / "images").mkdir(parents=True)
            (source / "images" / "a.jpg").write_bytes(b"\xff\xd8fake")
            dest = root / "tree"
            dest.mkdir()

            tree = _tree(
                _node(img_path="images/a.jpg"),
                _tree(_node(img_path="images/missing.jpg")),
            )
            stats = archive_images(tree, source, dest)

            self.assertEqual(stats["archived"], ["images/a.jpg"])
            self.assertEqual(stats["missing"], ["images/missing.jpg"])
            self.assertEqual(stats["rejected"], [])
            copied = dest / "images" / "a.jpg"
            self.assertTrue(copied.is_file())
            self.assertEqual(copied.read_bytes(), b"\xff\xd8fake")

    def test_rejects_absolute_and_traversing_paths(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "mineru"
            source.mkdir()
            dest = root / "tree"
            dest.mkdir()
            outside = root / "secret.txt"
            outside.write_bytes(b"no")

            tree = _tree(
                _node(img_path=str(outside)),
                _node(img_path="../secret.txt"),
            )
            stats = archive_images(tree, source, dest)

            self.assertEqual(stats["archived"], [])
            self.assertEqual(len(stats["rejected"]), 2)
            self.assertEqual(stats["missing"], [])
            self.assertFalse((dest / "secret.txt").exists())
            self.assertFalse((dest / "images").exists())

    def test_no_source_root_reports_missing(self):
        with TemporaryDirectory() as tmp:
            dest = Path(tmp) / "tree"
            dest.mkdir()
            tree = _tree(_node(img_path="images/a.jpg"))
            stats = archive_images(tree, None, dest)
            self.assertEqual(stats["archived"], [])
            self.assertEqual(stats["missing"], ["images/a.jpg"])

    def test_subdirectory_images_are_archived(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "mineru"
            (source / "images" / "sub").mkdir(parents=True)
            (source / "images" / "sub" / "c.png").write_bytes(b"png")
            dest = root / "tree"
            dest.mkdir()

            stats = archive_images(_tree(_node(img_path="images/sub/c.png")), source, dest)
            self.assertEqual(stats["archived"], ["images/sub/c.png"])
            self.assertTrue((dest / "images" / "sub" / "c.png").is_file())


class TestZipInclusion(unittest.TestCase):
    def test_build_result_zip_includes_images(self):
        import io
        import zipfile

        from api.main import _build_result_zip

        with TemporaryDirectory() as tmp:
            images = Path(tmp) / "tree" / "images"
            images.mkdir(parents=True)
            (images / "a.jpg").write_bytes(b"\xff\xd8fake")

            payload = {"doc_id": "doc1", "tree": {}}
            blob = _build_result_zip("doc1", payload, "# Doc\n", image_dir=str(images))

            with zipfile.ZipFile(io.BytesIO(blob)) as zf:
                self.assertEqual(
                    sorted(zf.namelist()),
                    ["doc1.json", "doc1.md", "images/a.jpg"],
                )
                self.assertEqual(zf.read("images/a.jpg"), b"\xff\xd8fake")

    def test_build_result_zip_without_images_unchanged(self):
        import io
        import zipfile

        from api.main import _build_result_zip

        blob = _build_result_zip("doc1", {"doc_id": "doc1"}, "# Doc\n")
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            self.assertEqual(sorted(zf.namelist()), ["doc1.json", "doc1.md"])

    def test_build_result_zip_missing_image_dir_is_skipped(self):
        import io
        import zipfile

        from api.main import _build_result_zip

        blob = _build_result_zip("doc1", {}, "# Doc\n", image_dir="/nonexistent/images")
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            self.assertEqual(sorted(zf.namelist()), ["doc1.json", "doc1.md"])


if __name__ == "__main__":
    unittest.main()
