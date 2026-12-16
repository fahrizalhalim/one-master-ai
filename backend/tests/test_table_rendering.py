"""Regresi rendering tabel dokumen (keluhan pengguna): tabel tidak rapi,
tidak tersusun, dan tampak hanya garis putus-putus. Akar masalah:
- <br> di dalam sel memecah baris tabel (strip global ke newline);
- separator satu strip ("|-|") tidak dikenali -> baris strip tersimpan
  sebagai baris data;
- tabel HTML <table> dari model tidak terdeteksi sama sekali;
- border DOCX hanya mengandalkan gaya "Table Grid".

Perbaikan: <br> pada baris tabel menjadi spasi, _is_sep menerima 1 strip,
konversi tabel HTML->Markdown di pintu builder, border eksplisit single.
"""

from docx import Document
from docx.oxml.ns import qn

from app.services.print_layout_service import build_docx_print_ready, build_pdf_print_ready


def _docx_tables(body, tmp_path):
    out = tmp_path / "t.docx"
    build_docx_print_ready("Laporan", body, out)
    return Document(str(out))


def test_table_normal(tmp_path):
    body = "# Laporan\n\n| No | Nama | Nilai |\n|---|---|---|\n| 1 | Andi | 88 |\n| 2 | Budi | 92 |\n"
    d = _docx_tables(body, tmp_path)
    assert len(d.tables) == 1
    rows = [[c.text for c in r.cells] for r in d.tables[0].rows]
    assert rows == [["No", "Nama", "Nilai"], ["1", "Andi", "88"], ["2", "Budi", "92"]]


def test_table_explicit_single_borders(tmp_path):
    body = "# Laporan\n\n| No | Nama |\n|---|---|\n| 1 | Andi |\n"
    d = _docx_tables(body, tmp_path)
    tblPr = d.tables[0]._tbl.tblPr
    bdr = tblPr.find(qn("w:tblBorders"))
    assert bdr is not None
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = bdr.find(qn(f"w:{edge}"))
        assert el is not None and el.get(qn("w:val")) == "single", edge


def test_table_br_in_cells_not_split(tmp_path):
    body = (
        "# Laporan\n\n| Kegiatan | Waktu |\n|---|---|\n"
        "| Rapat koordinasi<br>dan evaluasi | Senin<br>09.00 |\n"
        "| Kunjungan lapangan | Selasa |\n"
    )
    d = _docx_tables(body, tmp_path)
    assert len(d.tables) == 1
    rows = [[c.text for c in r.cells] for r in d.tables[0].rows]
    assert len(rows) == 3
    assert rows[1] == ["Rapat koordinasi dan evaluasi", "Senin 09.00"]
    assert rows[2] == ["Kunjungan lapangan", "Selasa"]


def test_table_html_converted(tmp_path):
    body = (
        "# Laporan\n\n<table><tr><th>No</th><th>Nama</th></tr>"
        "<tr><td>1</td><td>Andi</td></tr><tr><td>2</td><td>Budi</td></tr></table>\n"
    )
    d = _docx_tables(body, tmp_path)
    assert len(d.tables) == 1
    rows = [[c.text for c in r.cells] for r in d.tables[0].rows]
    assert rows == [["No", "Nama"], ["1", "Andi"], ["2", "Budi"]]


def test_table_single_dash_separator(tmp_path):
    body = "# Laporan\n\n| No | Nama |\n|-|-|\n| 1 | Andi |\n"
    d = _docx_tables(body, tmp_path)
    assert len(d.tables) == 1
    rows = [[c.text for c in r.cells] for r in d.tables[0].rows]
    assert rows == [["No", "Nama"], ["1", "Andi"]]


def test_table_html_pdf(tmp_path):
    from pypdf import PdfReader

    body = "# Laporan\n\n<table><tr><th>No</th><th>Nama</th></tr><tr><td>1</td><td>Andi</td></tr></table>\n"
    out = tmp_path / "t.pdf"
    build_pdf_print_ready("Laporan", body, out)
    txt = "".join((pg.extract_text() or "") for pg in PdfReader(str(out)).pages)
    assert "Andi" in txt
