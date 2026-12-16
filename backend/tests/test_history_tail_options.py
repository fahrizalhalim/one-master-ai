"""Regresi insiden bot Telegram akun (15 Des 2026): pengguna membalas "2"
atas opsi "Jelaskan isi gambar ini secara detail", tetapi jawaban membahas
flowchart lain. Resolver terbukti benar; penyebabnya riwayat Telegram
dipotong 500 karakter dari AWAL pesan sehingga blok opsi di ekor dan isi
yang dirujuk hilang dari konteks model.

Perbaikan: pemangkasan riwayat head+tail (helper yang sama dengan web),
dipakai juga oleh jalur Telegram akun.
"""

from types import SimpleNamespace

from app.api.routes_chat import (
    _build_bounded_conversation_history,
    _resolve_numbered_option_reply,
    _sanitize_history_content,
)

LONG_ASSISTANT = (
    "# Surat Pengajian AIK Universitas Muhammadiyah Maluku Utara\n\n"
    + ("Isi surat bagian tengah yang panjang. " * 60)
    + "\n\n---\n"
    "❓ **Tindakan selanjutnya** — balas nomornya di pesan berikutnya:\n"
    "1. Buat pertanyaan diskusi kelas dari gambar ini\n"
    "2. Jelaskan isi gambar ini secara detail\n"
    "3. Transkripsikan semua teks yang terlihat pada gambar ini\n"
    "4. Buatkan analisis mendalam dari gambar ini (objek, konteks, dan kesimpulannya)\n"
    "5. Selesai — tidak perlu tindakan lain"
)


def _msg(role, content):
    return SimpleNamespace(role=role, content=content)


def test_sanitize_preserves_tail_options():
    assert len(LONG_ASSISTANT) > 2400
    out = _sanitize_history_content(LONG_ASSISTANT, max_chars=1800)
    assert "Jelaskan isi gambar ini secara detail" in out
    assert "Tindakan selanjutnya" in out
    assert "Surat Pengajian AIK" in out  # kepala tetap ada
    assert len(out) <= 1800 + 60


def test_bounded_history_keeps_option_referent_context():
    history = [
        _msg("user", "Lakukan ekstraksi teks (OCR) dari gambar terlampir."),
        _msg("assistant", LONG_ASSISTANT),
    ]
    text = _build_bounded_conversation_history(history)
    assert "Jelaskan isi gambar ini secara detail" in text
    assert "Surat Pengajian AIK" in text


def test_numbered_reply_scenario_end_to_end_context():
    history = [
        _msg("user", "Transkripsikan gambar terlampir menjadi dokumen."),
        _msg("assistant", LONG_ASSISTANT),
    ]
    expanded, option = _resolve_numbered_option_reply(history, "2")
    assert option == "Jelaskan isi gambar ini secara detail"
    assert "Jelaskan isi gambar ini secara detail" in expanded
    # Konteks yang akan dilihat model memuat opsi DAN isi yang dirujuk.
    ctx = _build_bounded_conversation_history(history)
    assert option in ctx
    assert "Surat Pengajian AIK" in ctx
