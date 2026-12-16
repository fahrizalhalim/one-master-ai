"""Regresi penamaan file hasil generate (paket perbaikan penamaan):

- safe_filename_base: tanpa artefak "_-_", potong sadar-kata (tidak
  terpenggal di tengah kata seperti "...Serta_Bua.pdf" di produksi).
- Extractor konten surat: baris Perihal/Hal menjadi judul; baris kop
  placeholder bukan judul.
- Nama file eksplisit dikenali untuk semua ekstensi output, tanpa
  false-positive dari frasa "format .pdf".
- prefer_content: judul isi mengalahkan frasa perintah prompt (kasus
  nyata: file bernama perintah review, isinya berjudul lain).
"""

from app.services.document_title_helper import (
    extract_explicit_filename_or_title,
    extract_title_from_content,
    resolve_document_title,
    safe_filename_base,
)


def test_safe_filename_no_dash_artifact():
    base = safe_filename_base("Kerangka Makalah - Motivasi Belajar Mahasiswa")
    assert base == "Kerangka_Makalah_Motivasi_Belajar_Mahasiswa"
    assert "_-_" not in base


def test_safe_filename_word_boundary_truncation():
    base = safe_filename_base(
        "Review Lengkap File Ini Dan Analisis Kekurangannya Serta Buat Perbaikan Lengkap Dokumen"
    )
    assert len(base) <= 64
    assert not base.endswith("_")
    # Regresi produksi: terpotong menjadi "...Serta_Bua"
    assert not base.endswith("Bua")
    assert base.endswith("Serta") or base.endswith("Serta_Buat")


def test_safe_filename_fallback():
    assert safe_filename_base("") == "Dokumen_AI"
    assert safe_filename_base("!!!", fallback="Dokumen_OM_AI") == "Dokumen_OM_AI"


def test_letter_title_from_perihal():
    body = (
        "[NAMA UNIVERSITAS]\n[FAKULTAS TEKNIK]\n[Alamat | Telepon | Email]\n\n"
        "Nomor: [Nomor Surat]\nSifat: Penting\nLampiran: -\n"
        "Perihal: Keterangan Aktif Kuliah\n\n"
        "Kepada Yth.\n[Nama Mahasiswa]\ndi Tempat\n\n"
        "Yang bertanda tangan di bawah ini menerangkan bahwa mahasiswa tersebut aktif."
    )
    assert extract_title_from_content(body) == "Surat Keterangan Aktif Kuliah"


def test_kop_placeholder_is_not_title():
    body = (
        "[UNIVERSITAS CONTOH]\n[FAKULTAS TEKNIK]\n\n"
        "# Laporan Kegiatan Kampus\n\nIsi laporan lengkap di sini."
    )
    title = extract_title_from_content(body)
    assert title == "Laporan Kegiatan Kampus"


def test_explicit_filename_all_extensions():
    got = extract_explicit_filename_or_title("simpan sebagai laporan keuangan 2026.xlsx ya")
    assert got and "laporan keuangan 2026" in got.lower()
    got2 = extract_explicit_filename_or_title("buatkan dengan nama Laporan Akhir.pdf")
    assert got2 and "laporan akhir" in got2.lower()


def test_explicit_filename_no_false_positive():
    assert extract_explicit_filename_or_title("buatkan dalam format .pdf") is None


def test_prefer_content_beats_prompt_phrase():
    content = "# Review Akademik Komprehensif dan Catatan Perbaikan Skripsi\n\nIsi review lengkap."
    title = resolve_document_title(
        "Review Lengkap File Ini Dan Analisis Kekurangannya Serta Buat Perbaikan",
        content,
        prefer_content=True,
    )
    assert title == "Review Akademik Komprehensif dan Catatan Perbaikan Skripsi"
    base = safe_filename_base(title)
    assert base == "Review_Akademik_Komprehensif_dan_Catatan_Perbakan_Skripsi" or (
        "Review_Akademik_Komprehensif" in base and len(base) <= 64
    )
