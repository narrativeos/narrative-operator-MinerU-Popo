"""Tests for a document that is only part of what the OCR saw
(post_processing/inference.py: _render_page_image, _missing_pages_note).

The case that broke: an OCR run over pages 1-218 of a yearbook shipped with a
PDF of the 38 pages that were uploaded. The blocks carry the book's page
numbers, so page 39 was asked of a 38-page file and PyMuPDF raised
``IndexError: page 38 not in document``, which failed the whole document at its
first chunk. The pipeline now renders the pages that exist, shows the ones that
do not as a blank page with its number on it, and says once what it did.
"""

import base64
import io
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))                      # the api package itself
sys.path.insert(0, str(ROOT / "post_processing"))  # the upstream pipeline it calls

import fitz                                         # noqa: E402
import PIL.Image as Image                           # noqa: E402
import inference as popo_infer                      # noqa: E402
from api.services import worker                     # noqa: E402

PAGES = 2


@pytest.fixture()
def pdf(tmp_path):
    """A PDF of PAGES pages, the file the OCR output is paired with."""
    path = tmp_path / "excerpt.pdf"
    doc = fitz.open()
    for i in range(PAGES):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 100), f"page {i + 1}", fontsize=24)
    doc.save(path)
    doc.close()
    popo_infer._MISSING_PAGES.clear()
    return path


def _doc(pdf):
    return fitz.open(str(pdf))


def test_pages_beyond_the_file_do_not_raise(pdf):
    """The call that used to end the document."""
    doc = _doc(pdf)
    try:
        img = popo_infer._render_page_image(doc, PAGES + 1)
    finally:
        doc.close()
    assert img.size == (595, 842)                 # the size of the pages that ARE there
    assert img.getpixel((img.width // 2, img.height // 2))[:3] == (255, 255, 255)


def test_a_real_page_still_renders(pdf):
    """The fix must not turn into a blank-everything switch: a page that exists is rendered, and nothing is noted.
    """
    doc = _doc(pdf)
    try:
        img = popo_infer._render_page_image(doc, 1)
    finally:
        doc.close()
    assert img.size == (595, 842)
    blank = popo_infer._blank_page_image(1, img.size)     # what page 1 would look like if it were missing
    assert img.tobytes() != blank.tobytes()               # it has the page's own content, not just its number
    assert not popo_infer._MISSING_PAGES


def test_the_missing_pages_are_said_once_and_counted(pdf):
    doc = _doc(pdf)
    try:
        for n in (PAGES + 1, PAGES + 2, 999, 0):
            popo_infer._render_page_image(doc, n)
    finally:
        doc.close()
    assert sorted(popo_infer._MISSING_PAGES) == [0, 3, 4, 999]
    note = popo_infer._missing_pages_note()
    assert note and "0-999" in note and "4 page(s)" in note


def test_a_chunk_mixed_over_the_end_still_concatenates(pdf):
    """What the phases really call: one image for a span of pages, some of
    which the file does not have."""
    encoded = popo_infer.concatenate_pdf_pages_with_border(str(pdf), [1, PAGES + 1])
    img = Image.open(io.BytesIO(base64.b64decode(encoded)))
    img.load()
    assert img.width > 0 and img.height > 0


def test_a_document_whose_pages_are_all_there_says_nothing(pdf):
    doc = _doc(pdf)
    try:
        popo_infer._render_page_image(doc, 1)
        popo_infer._render_page_image(doc, 2)
    finally:
        doc.close()
    assert popo_infer._missing_pages_note() is None
    assert popo_infer.missing_pages_summary() == ""


def test_the_row_says_the_same_thing_in_fewer_words(pdf):
    """The task's progress line is where the monitor page shows a finished document, so the note has to fit there."""
    doc = _doc(pdf)
    try:
        for n in range(PAGES + 1, PAGES + 180):
            popo_infer._render_page_image(doc, n)
    finally:
        doc.close()
    assert popo_infer.missing_pages_summary() == f"179 page(s) not in this PDF ({PAGES + 1}-{PAGES + 179})"
    assert worker._completion_message(218, popo_infer.missing_pages_summary()) == (
        f"[100%] Processing completed (218 pages) \u00b7 179 page(s) not in this PDF ({PAGES + 1}-{PAGES + 179})")


def test_a_whole_document_leaves_the_plain_line(pdf):
    assert worker._completion_message(218) == "[100%] Processing completed (218 pages)"
    assert worker._completion_message(218, "") == "[100%] Processing completed (218 pages)"
