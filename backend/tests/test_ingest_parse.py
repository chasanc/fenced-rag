import pytest
from docx import Document
from reportlab.pdfgen import canvas

from app.ingest.chunk import chunk
from app.ingest.parsers import parse


def test_chunk_packs_paragraphs_and_respects_size():
    text = "\n\n".join(["a" * 400] * 5)
    parts = chunk(text, size=1000, overlap=100)
    assert len(parts) == 3 and all(len(p) <= 1000 for p in parts)


def test_chunk_hard_cuts_long_paragraph_with_overlap():
    parts = chunk("x" * 2500, size=1000, overlap=100)
    assert all(len(p) <= 1000 for p in parts) and "".join(parts).count("x") >= 2500


def test_chunk_empty():
    assert chunk("  \n\n ") == []


def test_parse_text_and_html(tmp_path):
    (tmp_path / "a.md").write_text("# Hi\nbody")
    (tmp_path / "b.html").write_text(
        "<html><body><script>bad()</script><p>Hello</p></body></html>"
    )
    assert parse(tmp_path / "a.md") == [(None, "# Hi\nbody")]
    assert parse(tmp_path / "b.html") == [(None, "Hello")]


def test_parse_strips_nul_bytes(tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("he\x00llo\x00 world")
    assert parse(tmp_path / "a.txt") == [(None, "hello world")]

    class _Page:
        def extract_text(self):
            return "pa\x00ge one"

    class _Reader:
        def __init__(self, path):
            self.pages = [_Page()]

    monkeypatch.setattr("app.ingest.parsers.PdfReader", _Reader)
    assert parse(tmp_path / "a.pdf") == [(1, "page one")]


def test_parse_docx(tmp_path):
    d = Document()
    d.add_paragraph("First para")
    d.save(tmp_path / "c.docx")
    assert parse(tmp_path / "c.docx") == [(None, "First para")]


def test_parse_docx_keeps_tables_in_order(tmp_path):
    d = Document()
    d.add_paragraph("Before")
    t = d.add_table(rows=2, cols=2)
    for cell, s in zip(t._cells, ["Level", "Who", "Standard", "All"]):
        cell.text = s
    d.add_paragraph("After")
    d.save(tmp_path / "t.docx")
    assert parse(tmp_path / "t.docx") == [
        (None, "Before\nLevel | Who\nStandard | All\nAfter")
    ]


def test_parse_pdf_keeps_page_numbers(tmp_path):
    c = canvas.Canvas(str(tmp_path / "d.pdf"))
    c.drawString(100, 700, "page one")
    c.showPage()
    c.drawString(100, 700, "page two")
    c.save()
    assert parse(tmp_path / "d.pdf") == [(1, "page one"), (2, "page two")]


def test_parse_unsupported(tmp_path):
    (tmp_path / "e.exe").write_bytes(b"x")
    with pytest.raises(ValueError):
        parse(tmp_path / "e.exe")
