"""Tes opsi tindakan selanjutnya per ekstensi × profesi."""

from types import SimpleNamespace

import pytest

from app.api.routes_chat import _resolve_numbered_option_reply
from app.services.file_followups import (
    UNIFIED_OPTIONS_MARKER,
    build_file_followup_block,
    category_for_extension,
    followup_actions,
    followup_items,
)


@pytest.mark.parametrize(
    "ext,cat",
    [
        (".png", "image"), (".heic", "image"),
        (".mp3", "audio"), (".opus", "audio"),
        (".mp4", "video"), (".xlsx", "spreadsheet"), (".csv", "spreadsheet"),
        (".pptx", "presentation"), (".py", "code"), (".sql", "code"),
        (".zip", "archive"), (".json", "data_text"),
        (".pdf", "document"), (".docx", "document"), (".tex", "document"),
        (".xyz-unknown", "document"),
    ],
)
def test_category_mapping(ext, cat):
    assert category_for_extension(ext) == cat


def test_items_tailored_by_profession():
    mhs = " ".join(followup_items(".pdf", "mahasiswa"))
    assert "soal latihan" in mhs
    dosen = " ".join(followup_items(".pdf", "dosen"))
    assert "rubrik" in dosen
    asn = " ".join(followup_items(".pdf", "asn"))
    assert "telaahan staf" in asn
    asn_xlsx = " ".join(followup_items(".xlsx", "ASN"))
    assert "pimpinan" in asn_xlsx
    peneliti = " ".join(followup_items(".xlsx", "peneliti"))
    assert "hipotesis" in peneliti
    umum_img = " ".join(followup_items(".png", "umum"))
    assert "Transkripsikan" in umum_img


def test_figure_item_first_and_closing_last():
    items = followup_items(".pdf", "umum", figure_count=3)
    assert items[0] == "Ya, review semua gambar/grafik di dokumen ini"
    assert items[-1].startswith("Selesai")
    block = build_file_followup_block(".pdf", "skripsi.pdf", "mahasiswa", figure_count=3)
    assert UNIFIED_OPTIONS_MARKER in block
    assert "3 gambar tertanam" in block
    assert "1. Ya, review semua gambar/grafik di dokumen ini" in block


def test_actions_for_web():
    actions = followup_actions(".pdf", "mahasiswa", figure_count=2)
    assert actions[0]["value"] == "review gambar/grafik di dokumen ini"
    assert all(a["type"] == "command" for a in actions)
    assert len(actions) <= 3


def _history_with(content):
    return [SimpleNamespace(role="assistant", content=content)]


def test_resolver_unified_block_numbering():
    block = build_file_followup_block(".xlsx", "data.xlsx", "asn", figure_count=0)
    content = f"Analisis data selesai.\n{block}"
    hist = _history_with(content)

    expanded, chosen = _resolve_numbered_option_reply(hist, "1")
    assert chosen is not None and "pimpinan" in chosen  # override ASN spreadsheet

    expanded2, chosen2 = _resolve_numbered_option_reply(hist, "2")
    assert chosen2 is not None and "Analisis data ini" in chosen2

    _, chosen_last = _resolve_numbered_option_reply(hist, "5")
    assert chosen_last is not None and chosen_last.startswith("Selesai")


def test_resolver_unified_figure_first_then_general():
    block = build_file_followup_block(".pdf", "skripsi.pdf", "mahasiswa", figure_count=2)
    content = (
        "Review teks:\n1. Temuan awal\n2. Temuan berikutnya\n"
        f"---{block}"
    )
    hist = _history_with(content)

    _, chosen1 = _resolve_numbered_option_reply(hist, "1")
    assert chosen1 == "Ya, review semua gambar/grafik di dokumen ini"

    # nomor 2 adalah opsi umum pertama (soal latihan mahasiswa),
    # bukan lagi "Tidak, cukup review teksnya saja" pada format lama.
    _, chosen2 = _resolve_numbered_option_reply(hist, "2")
    assert chosen2 is not None and "soal latihan" in chosen2


def test_resolver_legacy_figure_offer_still_works():
    legacy = (
        "Review selesai.\n\n---\n"
        "🖼️ Mau saya review juga gambar/grafik/diagram yang ada di dalam **a.pdf**?\n\n"
        "1. Ya, review semua gambar/grafik di dokumen ini\n"
        "2. Tidak, cukup review teksnya saja"
    )
    hist = _history_with(legacy)
    _, chosen1 = _resolve_numbered_option_reply(hist, "1")
    assert chosen1 == "Ya, review semua gambar/grafik di dokumen ini"
    _, chosen2 = _resolve_numbered_option_reply(hist, "2")
    assert chosen2 == "Tidak, cukup review teksnya saja"


def test_items_tailored_by_filename():
    skripsi = " ".join(followup_items(".docx", "umum", filename="Skripsi Lengkap - Gustifana.docx"))
    assert "naskah" in skripsi.lower()
    assert "revisi" in skripsi.lower()
    assert "penguji" in skripsi.lower()

    kontrak = " ".join(followup_items(".pdf", "umum", filename="Kontrak_Kerja_2026.pdf"))
    assert "klausul" in kontrak.lower()
    assert "revisi" in kontrak.lower()

    borang = " ".join(followup_items(".docx", "umum", filename="Borang_Akreditasi_TI.docx"))
    assert "akreditasi" in borang.lower()

    # Kata pendek "sk" tidak boleh salah cocok pada "task" / "deskripsi"
    biasa = " ".join(followup_items(".pdf", "umum", filename="task_deskripsi.pdf"))
    assert "klausul" not in biasa.lower()
    assert "Review dan ulas isi dokumen ini" in biasa


def test_map_option_to_instruction_extended():
    from app.services.file_followups import map_option_to_instruction

    assert "10 pertanyaan penguji" in map_option_to_instruction("Buatkan 10 pertanyaan penguji dari naskah ini").lower()
    assert "sitasi" in map_option_to_instruction("Periksa kesesuaian sitasi, daftar pustaka").lower()
    assert "audit kelengkapan" in map_option_to_instruction("Audit kelengkapan dokumen akreditasi ini").lower()
    assert "notulen" in map_option_to_instruction("Buatkan notulen rapat").lower()
    assert "opsi kustom unik" in map_option_to_instruction("Opsi kustom unik").lower()
