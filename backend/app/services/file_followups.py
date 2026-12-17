"""Opsi tindakan selanjutnya setelah file direview.

Blok bernomor terpadu (termasuk slot review gambar bila ada gambar
tertanam) yang disesuaikan dengan kategori ekstensi file dan profesi
pengguna. Nomornya dapat dibalas pengguna ("1", "2", ...) dan
diresolusi oleh _resolve_numbered_option_reply di routes_chat; tiga
opsi pertama juga dikirim sebagai tombol aksi (command) untuk web.
"""

from app.services.embedded_figures import (
    FIGURE_REVIEW_ACTION,
    FIGURE_CAPABLE_EXTENSIONS,  # noqa: F401  (re-export untuk pemakai)
)

UNIFIED_OPTIONS_MARKER = "Tindakan selanjutnya"

_IMAGE_EXTS = {
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tiff", ".tif", ".heic", ".psd",
}
_SPREADSHEET_EXTS = {".xlsx", ".xls", ".csv", ".ods", ".parquet"}
_PRESENTATION_EXTS = {".pptx", ".ppt", ".odp"}
_CODE_EXTS = {
    ".py", ".js", ".ts", ".jsx", ".tsx", ".sql", ".sh", ".css",
    ".xml", ".yaml", ".yml", ".toml", ".java", ".c", ".cpp", ".go", ".rs", ".php",
}
_AUDIO_EXTS = {
    ".mp3", ".wav", ".m4a", ".ogg", ".webm", ".flac", ".opus", ".aac",
    ".wma", ".aif", ".aiff", ".oga", ".amr",
}
_VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".3gp"}
_ARCHIVE_EXTS = {".zip", ".7z", ".rar"}
_DATA_TEXT_EXTS = {".json", ".log", ".bib"}


def category_for_extension(ext: str) -> str:
    ext = (ext or "").lower()
    if ext in _IMAGE_EXTS:
        return "image"
    if ext in _SPREADSHEET_EXTS:
        return "spreadsheet"
    if ext in _PRESENTATION_EXTS:
        return "presentation"
    if ext in _CODE_EXTS:
        return "code"
    if ext in _AUDIO_EXTS:
        return "audio"
    if ext in _VIDEO_EXTS:
        return "video"
    if ext in _ARCHIVE_EXTS:
        return "archive"
    if ext in _DATA_TEXT_EXTS:
        return "data_text"
    if ext in FIGURE_CAPABLE_EXTENSIONS or ext in {
        ".txt", ".md", ".tex", ".rtf", ".html", ".htm", ".eml", ".epub",
        ".doc", ".docx", ".pdf", ".odt",
    }:
        return "document"
    return "document"


def _profession_key(profession: str) -> str:
    prof = (profession or "").lower()
    if any(k in prof for k in ("mahasiswa", "pelajar", "siswa")):
        return "mahasiswa"
    if any(k in prof for k in ("dosen", "guru", "instruktur", "kepala sekolah", "tenaga kependidikan")):
        return "dosen"
    if any(k in prof for k in ("asn", "pns", "pppk", "aparatur", "sekretaris", "staf administrasi", "perangkat desa", "pejabat fungsional")):
        return "asn"
    if any(k in prof for k in ("peneliti", "akademisi", "scientist")):
        return "peneliti"
    if any(k in prof for k in ("akuntan", "auditor", "analis keuangan", "keuangan")):
        return "keuangan"
    if any(k in prof for k in ("developer", "programmer", "engineer", "it support", "teknisi", "data analyst", "data scientist")):
        return "teknologi"
    return "umum"


_CATEGORY_OPTIONS: dict[str, list[str]] = {
    "image": [
        "Jelaskan isi gambar ini secara detail",
        "Transkripsikan semua teks yang terlihat pada gambar ini",
        "Buatkan analisis mendalam dari gambar ini (objek, konteks, dan kesimpulannya)",
    ],
    "audio": [
        "Ringkas transkrip rekaman ini",
        "Ekstrak poin penting dan tugas tindak lanjutnya",
        "Buatkan notulen rapat dari transkrip ini",
    ],
    "video": [
        "Ringkas transkrip video ini",
        "Ekstrak poin penting dan tugas tindak lanjutnya",
        "Buatkan notulen dari transkrip video ini",
    ],
    "spreadsheet": [
        "Analisis data ini: temukan pola, tren, dan anomali",
        "Buatkan ringkasan statistik dan pivot penting dari data ini",
        "Visualisasikan data ini ke dalam grafik dan jelaskan hasilnya",
    ],
    "presentation": [
        "Ringkas isi presentasi ini slide per slide",
        "Buatkan naskah bicara (speaker notes) untuk presentasinya",
        "Review keterbacaan dan desain slide ini",
    ],
    "code": [
        "Review kode ini dan tunjukkan bug serta risikonya",
        "Jelaskan kode ini bagian per bagian",
        "Buatkan test dan dokumentasi untuk kode ini",
    ],
    "archive": [
        "Daftar isi arsip ini dan ringkas file-file di dalamnya",
        "Ekstrak dan ringkas teks dari file terpenting di arsip ini",
    ],
    "data_text": [
        "Ringkas isi file ini beserta struktur datanya",
        "Periksa inkonsistensi dan data yang hilang pada file ini",
    ],
    "document": [
        "Review dan ulas isi dokumen ini",
        "Revisi dan perbaiki dokumen ini",
        "Buatkan pertanyaan mendasar dari dokumen ini",
        "Cek plagiasi terhadap dokumen ini",
        "Deteksi indikasi tulisan AI pada dokumen ini",
    ],
}

_PROFESSION_OVERRIDES: dict[tuple[str, str], str] = {
    ("mahasiswa", "image"): "Bantu susun kerangka laporan/tugas dari gambar ini",
    ("mahasiswa", "document"): "Buatkan soal latihan dari materi dokumen ini",
    ("mahasiswa", "audio"): "Buatkan flashcard belajar dari transkrip ini",
    ("mahasiswa", "video"): "Buatkan ringkasan belajar dari transkrip video ini",
    ("mahasiswa", "spreadsheet"): "Jelaskan cara membaca dan menganalisis data ini untuk laporan saya",
    ("mahasiswa", "presentation"): "Buatkan pertanyaan latihan dari materi slide ini",
    ("mahasiswa", "code"): "Jelaskan kode ini untuk bahan laporan praktikum saya",
    ("dosen", "document"): "Buatkan soal ujian dan rubriknya dari materi dokumen ini",
    ("dosen", "image"): "Buat pertanyaan diskusi kelas dari gambar ini",
    ("dosen", "presentation"): "Susun bahan ajar terkait materi slide ini",
    ("dosen", "audio"): "Ringkas transkrip ini menjadi bahan ajar",
    ("dosen", "spreadsheet"): "Hitung sebaran nilai dan soal tersulit dari data ini",
    ("dosen", "code"): "Buat rubrik penilaian praktikum untuk kode ini",
    ("asn", "document"): "Buatkan telaahan staf dari dokumen ini",
    ("asn", "audio"): "Buatkan notulen rapat resmi dari transkrip ini",
    ("asn", "video"): "Buatkan notulen rapat resmi dari transkrip video ini",
    ("asn", "spreadsheet"): "Susun ringkasan kinerja berbasis data ini untuk pimpinan",
    ("asn", "image"): "Buat uraian isi gambar ini untuk bahan laporan",
    ("asn", "presentation"): "Ringkas paparan ini untuk bahan laporan pimpinan",
    ("peneliti", "document"): "Ekstrak sitasi dan temuan penting untuk matriks literatur",
    ("peneliti", "spreadsheet"): "Lakukan analisis statistik dan uji hipotesis dari data ini",
    ("peneliti", "image"): "Ekstrak data pada gambar ini menjadi tabel",
    ("peneliti", "code"): "Tinjau reproduktibilitas kode riset ini",
    ("keuangan", "spreadsheet"): "Rekonsiliasi dan periksa angka-angka pada data ini",
    ("keuangan", "document"): "Ringkas dampak keuangan dari dokumen ini",
    ("teknologi", "code"): "Refactor dan periksa keamanan kode ini",
    ("teknologi", "spreadsheet"): "Tulis query eksplorasi untuk data ini",
}


def followup_items(
    ext: str,
    profession: str = "umum",
    figure_count: int = 0,
) -> list[str]:
    """Daftar opsi bernomor (tanpa penomoran), opsi gambar selalu pertama."""
    category = category_for_extension(ext)
    items: list[str] = []
    if figure_count and figure_count > 0:
        items.append("Ya, review semua gambar/grafik di dokumen ini")
    override = _PROFESSION_OVERRIDES.get((_profession_key(profession), category))
    if override:
        items.append(override)
    for opt in _CATEGORY_OPTIONS.get(category, _CATEGORY_OPTIONS["document"]):
        if opt not in items:
            items.append(opt)
        if len(items) >= 5:
            break
    items.append("Selesai — tidak perlu tindakan lain")
    return items[:6]


def build_file_followup_block(
    ext: str,
    filename: str,
    profession: str = "umum",
    figure_count: int = 0,
) -> str:
    """Blok teks opsi tindakan selanjutnya untuk ditempel di akhir jawaban."""
    items = followup_items(ext, profession, figure_count)
    lines = [
        "",
        "---",
        f"❓ **{UNIFIED_OPTIONS_MARKER}** — balas nomornya di pesan berikutnya:",
    ]
    if figure_count and figure_count > 0:
        lines.append(
            f"🖼️ Terdeteksi **{figure_count} gambar tertanam** di dalam file ini."
        )
    for i, item in enumerate(items, start=1):
        lines.append(f"{i}. {item}")
    return "\n".join(lines)


def followup_actions(
    ext: str,
    profession: str = "umum",
    figure_count: int = 0,
) -> list[dict]:
    """Tombol aksi web untuk opsi pertama (maks 3, tanpa opsi penutup)."""
    items = followup_items(ext, profession, figure_count)[:-1]
    actions: list[dict] = []
    for item in items[:3]:
        if item == "Ya, review semua gambar/grafik di dokumen ini":
            actions.append(dict(FIGURE_REVIEW_ACTION))
        else:
            actions.append(
                {"type": "command", "label": f"💡 {item[:60]}", "value": item}
            )
    return actions


def map_option_to_instruction(option_text: str) -> str:
    """Map opsi tindakan selanjutnya ke instruksi pemrosesan file untuk master_agent."""
    low = (option_text or "").lower()
    if "plagiasi" in low:
        return (
            "INSTRUKSI WAJIB: Lakukan pemeriksaan plagiasi terhadap dokumen berikut. "
            "Identifikasi bagian-bagian yang mungkin dicurigai plagiarisme, sebutkan sumber potensial, "
            "dan berikan skor kemiripan estimasi. Sertakan rekomendasi perbaikan atributi dan sitasi."
        )
    if "tulisan ai" in low or "indikasi ai" in low or "deteksi ai" in low:
        return (
            "INSTRUKSI WAJIB: Lakukan deteksi indikasi tulisan AI terhadap dokumen berikut. "
            "Identifikasi bagian-bagian yang menunjukkan ciri-ciri tulisan AI (gaya seragam, frasa generik, "
            "struktur kalimat terlalu rapi, dll.) dan berikan indikator kemungkinan, bukan bukti definitif."
        )
    if "revisi" in low or "perbaiki" in low:
        return (
            "INSTRUKSI WAJIB: Revisi dan perbaiki dokumen berikut. "
            "Perbaiki tata bahasa, ejaan, struktur kalimat, dan kejelasan ekspresi tanpa mengubah makna asli."
        )
    if "pertanyaan mendasar" in low or "pertanyaan kritis" in low:
        return (
            "INSTRUKSI WAJIB: Buatkan daftar pertanyaan mendasar/kritis berdasarkan isi dokumen berikut. "
            "Pertanyaan harus menguji pemahaman, analisis, dan evaluasi terhadap konten dokumen."
        )
    if "review" in low or "ulas" in low:
        return (
            "INSTRUKSI WAJIB: Review dan ulas isi dokumen berikut secara menyeluruh. "
            "Sintesis poin-poin penting, kekuatan, kelemahan, dan kesimpulan."
        )
    return (
        "INSTRUKSI WAJIB: Proses dokumen berikut sesuai permintaan pengguna."
    )
