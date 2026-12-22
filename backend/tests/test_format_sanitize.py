"""Sanitasi tag HTML pemecah baris (<br>, <br2>, <p>) dari output model.

Keluhan pengguna (bot Telegram akun): jawaban dan dokumen memuat
"<br>", "<br2>" mentah dan tampil tidak rapi. Akar masalah: jalur
dokumen generik (parse_rich_blocks) tidak menyaring tag HTML sama
sekali, dan jawaban chat diteruskan apa adanya dari model.
"""

from app.services import master_agent as ma
from app.services.master_agent import master_agent
from app.services.print_layout_service import (
    build_docx_print_ready,
    build_formal_letter_docx,
    strip_html_linebreaks,
)


def test_strip_html_linebreaks_variants():
    raw = "Baris satu<br>Baris dua<br/>Baris tiga<br2>Baris empat<p>Paragraf baru</p>Akhir<hr>Setelah garis"
    out = strip_html_linebreaks(raw)
    assert "<br" not in out.lower()
    assert "<p" not in out.lower()
    assert "<hr" not in out.lower()
    assert "Baris satu\nBaris dua" in out
    assert "Baris tiga\nBaris empat" in out
    assert "Paragraf baru" in out and "Setelah garis" in out


def test_strip_preserves_fenced_code():
    raw = "Contoh:\n```html\n<br>\n```\nDi luar kode<br>baris baru"
    out = strip_html_linebreaks(raw)
    assert "```html\n<br>\n```" in out
    assert "Di luar kode\nbaris baru" in out


def test_master_agent_answer_is_sanitized(monkeypatch):
    def fake_ask_ai(prompt, **kwargs):
        return {
            "text": "Halo<br>selamat datang<br2>di layanan kami.",
            "prompt_tokens": 5,
            "completion_tokens": 5,
            "provider": "groq",
            "model": "test-model",
            "provider_route": "primary",
        }

    from app.services import llm_router

    def _no_fast(*_a, **_k):
        raise llm_router.RouterFallbackError("dinonaktifkan dalam tes", "test")
    monkeypatch.setattr(llm_router, "ask_openrouter_fast", _no_fast)
    monkeypatch.setattr(ma, "ask_ai", fake_ask_ai)
    res = master_agent("halo", profession="Dosen")
    assert "<br" not in res["answer"].lower()
    assert "Halo\nselamat datang" in res["answer"]


def test_docx_builder_strips_break_tags(tmp_path):
    from docx import Document

    body = "# Judul Uji\n\nBaris pertama<br>Baris kedua<br2>Baris ketiga\n\nParagraf penutup."
    out = tmp_path / "uji.docx"
    build_docx_print_ready("Judul Uji", body, out)
    assert out.exists() and out.stat().st_size > 0
    text = "\n".join(p.text for p in Document(str(out)).paragraphs)
    assert "<br" not in text.lower()
    assert "Baris kedua" in text


def test_formal_letter_builder_strips_br2(tmp_path):
    from docx import Document

    body = (
        "[UNIVERSITAS CONTOH]\nFakultas Teknik\n\n"
        "Nomor: [Nomor Surat]\nPerihal: Keterangan Aktif Kuliah\n\n"
        "Kepada Yth.<br2>\n[Nama Mahasiswa]\n\ndi Tempat\n\n"
        "Yang bertanda tangan di bawah ini menerangkan bahwa:<br>\n"
        "- Nama: [Nama Lengkap]\n\n"
        "Demikian surat keterangan ini dibuat.\n\n[Kota], [Tanggal]\n\nDekan,\n\n[Nama Pejabat]\n"
    )
    out = tmp_path / "surat.docx"
    build_formal_letter_docx("Surat Keterangan Aktif Kuliah", body, out)
    doc = Document(str(out))
    parts = [p.text for p in doc.paragraphs]
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                parts.extend(p.text for p in cell.paragraphs)
    text = "\n".join(parts)
    assert "<br" not in text.lower()
    assert "Keterangan Aktif Kuliah" in text
