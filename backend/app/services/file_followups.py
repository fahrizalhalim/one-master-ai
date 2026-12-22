"""Opsi tindakan selanjutnya setelah file direview.

Blok bernomor terpadu (termasuk slot review gambar bila ada gambar
tertanam) yang disesuaikan dengan kategori ekstensi file dan profesi
pengguna. Nomornya dapat dibalas pengguna ("1", "2", ...) dan
diresolusi oleh _resolve_numbered_option_reply di routes_chat; tiga
opsi pertama juga dikirim sebagai tombol aksi (command) untuk web.
"""

import re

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


_FILENAME_OPTIONS_DOC: list[tuple[str, list[str]]] = [
    (
        r"\b(skripsi|tesis|disertasi|proposal|tugas akhir|naskah|bab\s*[0-9ivx]+)\b",
        [
            "Review lengkap naskah ini sesuai struktur dan template",
            "Revisi dan perbaiki bahasa akademik naskah ini",
            "Periksa kesesuaian sitasi, daftar pustaka, dan celah plagiasi",
            "Deteksi indikasi tulisan AI pada naskah ini",
            "Buatkan 10 pertanyaan penguji dari naskah ini",
        ],
    ),
    (
        r"\b(borang|akreditasi|lkps|led|asesmen|ban pt|lam infokom|laminfokom)\b",
        [
            "Audit kelengkapan dan pemetaan poin dokumen akreditasi ini",
            "Review kesesuaian indikator dan bukti dukung pada dokumen ini",
            "Revisi dan rapikan narasi dokumen akreditasi ini",
            "Buat checklist kekurangan dan tindak lanjut perbaikan",
        ],
    ),
    (
        r"\b(rps|silabus|modul|bahan ajar|handout|rencana pembelajaran|obe|cpmk)\b",
        [
            "Review keselarasan CPMK, materi, dan penilaian pada dokumen ini",
            "Revisi dan perbaiki struktur serta bahasa dokumen ini",
            "Buatkan soal evaluasi dan rubrik penilaian dari materi ini",
            "Ringkas poin inti materi untuk bahan ajar",
        ],
    ),
    (
        r"\b(kontrak|mou|perjanjian|surat|sk|berita acara|undangan|notulen|telaahan)\b",
        [
            "Review klausul, isi pokok, dan kejelasan redaksi dokumen ini",
            "Revisi dan perbaiki tata bahasa formal dokumen ini",
            "Ringkas poin penting, pihak terkait, dan tindak lanjutnya",
            "Deteksi potensi risiko atau bagian yang belum lengkap",
        ],
    ),
    (
        r"\b(cv|resume|lamaran|portofolio|portfolio|cover letter)\b",
        [
            "Review struktur, kelengkapan, dan daya tarik dokumen ini",
            "Revisi dan perbaiki redaksi agar lebih profesional",
            "Berikan saran peningkatan kata kunci dan pencapaian",
        ],
    ),
    (
        r"\b(jurnal|artikel|paper|makalah|prosiding|manuscript|ieee)\b",
        [
            "Review substansi, metodologi, dan alur argumen artikel ini",
            "Revisi dan perbaiki ejaan, gaya akademik, dan kejelasan kalimat",
            "Periksa konsistensi sitasi, referensi, dan kebaruan (novelty)",
            "Deteksi indikasi tulisan AI dan cek risiko plagiasi",
        ],
    ),
    (
        r"\b(laporan|report|evaluasi|monitoring|monev|lpj)\b",
        [
            "Review kelengkapan isi dan kejelasan data laporan ini",
            "Revisi dan rapikan redaksi serta struktur laporan ini",
            "Ringkas eksekutif poin utama dan rekomendasi tindak lanjut",
        ],
    ),
    (
        r"\b(soal|ujian|uts|uas|kuis|quiz|latihan|rubrik)\b",
        [
            "Review kualitas butir soal dan tingkat kesulitannya",
            "Revisi redaksi soal agar jelas dan tidak ambigu",
            "Buatkan kunci jawaban dan rubrik penilaiannya",
        ],
    ),
    (
        r"\b(invoice|faktur|rab|anggaran|kwitansi|kuitansi|keuangan|neraca|laba rugi|rekening)\b",
        [
            "Periksa kelengkapan rincian, total angka, dan konsistensi dokumen ini",
            "Ringkas pos pengeluaran/pemasukan utama dan anomali",
            "Susun catatan tindak lanjut atau rekonsiliasi keuangan",
        ],
    ),
]


def _filename_options(filename: str, category: str) -> list[str]:
    cleaned = re.sub(r"[_\-.]+", " ", (filename or "").lower()).strip()
    if not cleaned:
        return []
    if category in {"document", "presentation"}:
        for pattern, opts in _FILENAME_OPTIONS_DOC:
            if re.search(pattern, cleaned):
                return list(opts)
    elif category in {"audio", "video"}:
        if re.search(r"\b(kuliah|seminar|materi|webinar|workshop|ceramah)\b", cleaned):
            return [
                "Ringkas poin penting dan susun catatan terstruktur",
                "Ekstrak daftar istilah kunci dan konsep utama",
            ]
        if re.search(r"\b(wawancara|interview)\b", cleaned):
            return [
                "Ekstrak tema utama dan kutipan penting dari wawancara ini",
                "Susun ringkasan jawaban per pertanyaan atau topik",
            ]
    return []


def followup_items(
    ext: str,
    profession: str = "umum",
    figure_count: int = 0,
    filename: str = "",
) -> list[str]:
    """Daftar opsi bernomor (gambar -> profesi -> nama file -> ekstensi -> selesai)."""
    category = category_for_extension(ext)
    items: list[str] = []
    if figure_count and figure_count > 0:
        items.append("Ya, review semua gambar/grafik di dokumen ini")
    override = _PROFESSION_OVERRIDES.get((_profession_key(profession), category))
    if override:
        items.append(override)
    for opt in _filename_options(filename, category):
        if opt not in items:
            items.append(opt)
        if len(items) >= 5:
            break
    if len(items) < 5:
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
    items = followup_items(ext, profession, figure_count, filename=filename)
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
    filename: str = "",
) -> list[dict]:
    """Tombol aksi web untuk opsi pertama (maks 3, tanpa opsi penutup)."""
    items = followup_items(ext, profession, figure_count, filename=filename)[:-1]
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
    if "pertanyaan penguji" in low:
        return (
            "INSTRUKSI WAJIB: Susun 10 pertanyaan penguji yang tajam, spesifik, dan berbasis isi "
            "dokumen berikut (metodologi, landasan teori, pengujian, keterbatasan, dan kontribusi), "
            "lengkap dengan poin jawaban yang diharapkan."
        )
    if "sitasi" in low or "daftar pustaka" in low:
        return (
            "INSTRUKSI WAJIB: Periksa kesesuaian sitasi di dalam teks dengan daftar pustaka, "
            "relevansi dan kemutakhiran referensi, serta potensi risiko plagiasi pada dokumen berikut. "
            "Sajikan temuan spesifik dan daftar perbaikan bernomor."
        )
    if "borang" in low or "akreditasi" in low or "audit kelengkapan" in low or "bukti dukung" in low:
        return (
            "INSTRUKSI WAJIB: Audit kelengkapan, kesesuaian indikator, dan pemetaan bukti dukung "
            "pada dokumen berikut. Susun daftar kekurangan dan checklist tindak lanjut bernomor."
        )
    if "telaahan staf" in low:
        return (
            "INSTRUKSI WAJIB: Susun telaahan staf formal berdasarkan dokumen berikut dengan struktur "
            "pokok persoalan, praanggapan, fakta dan data yang relevan, analisis, kesimpulan, serta saran."
        )
    if "notulen" in low:
        return (
            "INSTRUKSI WAJIB: Susun notulen terstruktur dari isi dokumen/transkrip berikut yang memuat "
            "agenda/topik utama, poin pembahasan, keputusan, serta daftar tindak lanjut dan penanggung jawab "
            "bila disebutkan."
        )
    if "flashcard" in low:
        return (
            "INSTRUKSI WAJIB: Buat daftar flashcard belajar (format Tanya / Jawab singkat dan jelas) "
            "dari poin-poin inti dokumen/transkrip berikut."
        )
    if "soal" in low or "rubrik" in low or "kunci jawaban" in low:
        return (
            "INSTRUKSI WAJIB: Laksanakan permintaan terkait soal, kunci jawaban, atau rubrik penilaian "
            "secara spesifik berdasarkan isi dokumen berikut."
        )
    if "transkrip" in low or "semua teks" in low or "ocr" in low:
        return (
            "INSTRUKSI WAJIB: Salin/transkripsikan seluruh teks yang terlihat atau terdengar secara akurat "
            "dengan mempertahankan struktur aslinya tanpa mengarang bagian yang tidak terbaca."
        )
    if "ringkas" in low or "rangkum" in low or "eksekutif" in low:
        return (
            "INSTRUKSI WAJIB: Susun ringkasan terstruktur yang jelas dari dokumen berikut, mencakup "
            "poin-poin utama, temuan penting, dan rekomendasi atau tindak lanjut."
        )
    if "speaker notes" in low or "naskah bicara" in low:
        return (
            "INSTRUKSI WAJIB: Buatkan naskah bicara (speaker notes) yang ringkas dan siap dibawakan "
            "slide per slide berdasarkan dokumen presentasi berikut."
        )
    if "analisis data" in low or "statistik" in low or "pivot" in low or "rekonsiliasi" in low or "anomali" in low or "visualisasi" in low:
        return (
            "INSTRUKSI WAJIB: Analisis data pada dokumen berikut secara akurat (pola, tren, ringkasan angka, "
            "dan anomali). Jangan mengarang angka yang tidak tercantum."
        )
    if "jelaskan" in low:
        return (
            "INSTRUKSI WAJIB: Jelaskan isi dokumen/gambar/kode berikut secara runtut, akurat, dan mudah dipahami."
        )
    if "review" in low or "ulas" in low or "tinjau" in low:
        return (
            "INSTRUKSI WAJIB: Review dan ulas isi dokumen berikut secara menyeluruh. "
            "Sintesis kekuatan, kelemahan, inkonsistensi, checklist perbaikan bernomor, dan kesimpulan."
        )
    clean_opt = (option_text or "").strip()
    if clean_opt:
        return (
            f"INSTRUKSI WAJIB: {clean_opt}. "
            "Kerjakan secara akurat hanya berdasarkan isi file berikut tanpa mengarang informasi."
        )
    return (
        "INSTRUKSI WAJIB: Proses dokumen berikut sesuai permintaan pengguna."
    )
