"""Tes ekstraksi gambar tertanam & opsi review gambar pasca-review teks."""

import io
import zipfile
from types import SimpleNamespace

import pytest
from PIL import Image

from app.api.routes_chat import (
    _is_figure_review_request,
    _resolve_numbered_option_reply,
)
from app.services.embedded_figures import (
    build_figure_offer,
    extract_embedded_figures,
)


def _png_bytes(width: int, height: int, color=(200, 40, 40)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


def _docx_with_image(image_bytes: bytes) -> bytes:
    from docx import Document

    doc = Document()
    doc.add_paragraph("Dokumen contoh untuk review.")
    doc.add_picture(io.BytesIO(image_bytes))
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_extract_docx_embedded_image():
    figures = extract_embedded_figures(_docx_with_image(_png_bytes(800, 600)), ".docx")
    assert len(figures) == 1
    assert figures[0]["width"] == 800
    assert figures[0]["height"] == 600
    assert figures[0]["data_url"].startswith("data:image/jpeg;base64,")


def test_extract_skips_tiny_images():
    figures = extract_embedded_figures(_docx_with_image(_png_bytes(32, 32)), ".docx")
    assert figures == []


def test_extract_inventory_without_data_url():
    figures = extract_embedded_figures(
        _docx_with_image(_png_bytes(800, 600)), ".docx", with_data_url=False,
    )
    assert len(figures) == 1
    assert figures[0]["data_url"] is None


def test_extract_zip_dedupes_identical_images():
    raw = _png_bytes(900, 500)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("media/grafik1.png", raw)
        zf.writestr("media/grafik2.png", raw)
        zf.writestr("media/kecil.png", _png_bytes(40, 40))
        zf.writestr("catatan.txt", "bukan gambar")
    figures = extract_embedded_figures(buf.getvalue(), ".zip")
    assert len(figures) == 1
    assert figures[0]["source"] == "media/grafik1.png"


def test_extract_pdf_embedded_image(tmp_path):
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    img_path = tmp_path / "grafik.png"
    img_path.write_bytes(_png_bytes(1000, 700, color=(30, 80, 200)))
    pdf_path = tmp_path / "dokumen.pdf"
    pdf = canvas.Canvas(str(pdf_path), pagesize=A4)
    pdf.drawString(72, 750, "Dokumen dengan grafik")
    pdf.drawImage(str(img_path), 72, 400, width=400, height=280)
    pdf.showPage()
    pdf.save()

    figures = extract_embedded_figures(pdf_path.read_bytes(), ".pdf")
    assert len(figures) == 1
    assert "halaman 1" in figures[0]["source"]


def test_extract_unsupported_ext_returns_empty():
    assert extract_embedded_figures(_png_bytes(800, 600), ".txt") == []


def test_figure_request_detector():
    assert _is_figure_review_request("review gambar/grafik di dokumen ini")
    assert _is_figure_review_request("tolong analisis grafik di PDF ini dong")
    assert _is_figure_review_request("cek diagramnya")
    expanded = "1 (Melanjutkan pilihan nomor 1 dari jawaban sebelumnya: Ya, review semua gambar/grafik di dokumen ini)"
    assert _is_figure_review_request(expanded)
    assert not _is_figure_review_request("Tidak, cukup review teksnya saja")
    assert not _is_figure_review_request("buatkan proposal penelitian baru")
    assert not _is_figure_review_request("halo, apa kabar?")


def test_offer_block_resolves_with_number_one():
    figures = [{"source": "word/media/image1.png", "width": 800, "height": 600}]
    offer = build_figure_offer(figures, "skripsi.pdf")
    assert "1. Ya, review semua gambar/grafik di dokumen ini" in offer
    assert "2. Tidak, cukup review teksnya saja" in offer

    history = [
        SimpleNamespace(role="assistant", content=f"Review teks selesai.{offer}"),
    ]
    expanded, chosen = _resolve_numbered_option_reply(history, "1")
    assert chosen is not None and "review semua gambar" in chosen
    assert _is_figure_review_request(expanded)

    expanded2, chosen2 = _resolve_numbered_option_reply(history, "2")
    assert chosen2 is not None and "cukup review teksnya" in chosen2
    assert not _is_figure_review_request(expanded2)


def test_figure_offer_wins_over_body_numbered_list():
    """Balasan '1' setelah review yang memuat daftar sendiri harus memilih
    opsi review gambar di akhir pesan, bukan butir daftar pertama."""
    figures = [{"source": "halaman 1 (X1.png)", "width": 1000, "height": 700}]
    offer = build_figure_offer(figures, "skripsi.pdf")
    body = (
        "Hasil review:\n"
        "1. Kemungkinan penyebab grafik hilang\n"
        "2. Pilihan jenis grafik\n"
        "3. Data yang dibutuhkan\n"
        + offer
    )
    history = [SimpleNamespace(role="assistant", content=body)]

    expanded, chosen = _resolve_numbered_option_reply(history, "1")
    assert chosen == "Ya, review semua gambar/grafik di dokumen ini"
    assert _is_figure_review_request(expanded)

    expanded2, chosen2 = _resolve_numbered_option_reply(history, "2")
    assert chosen2 == "Tidak, cukup review teksnya saja"
    assert not _is_figure_review_request(expanded2)
