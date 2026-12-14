"""Penentu kebijakan Template Skripsi (TI UMMU 2026 vs Template Pengguna / Baku Nasional)."""

from __future__ import annotations

import re

_UMMU_RE = re.compile(
    r"\b(ummu|universitas\s+muhammadiyah\s+maluku\s+utara)\b",
    flags=re.IGNORECASE,
)

_TI_RE = re.compile(
    r"\b(teknik\s+informatika|prodi\s+ti\b|informatika\s+ummu|ti\s+ummu)\b",
    flags=re.IGNORECASE,
)

_EXPLICIT_UMMU_TPL_RE = re.compile(
    r"\b(template\s+skripsi\s+(?:teknik\s+)?informatika\s+ummu|template\s+skripsi\s+ummu|pedoman\s+(?:proposal|skripsi)\s+(?:prodi\s+)?ti\s+ummu)\b",
    flags=re.IGNORECASE,
)

_OTHER_MAJOR_RE = re.compile(
    r"\b("
    r"sistem\s+informasi|teknik\s+sipil|teknik\s+pertambangan|teknik\s+elektro|"
    r"teknik\s+industri|teknik\s+mesin|teknik\s+kimia|arsitektur|"
    r"ilmu\s+pemerintahan|ilmu\s+komunikasi|administrasi\s+publik|sosiologi|"
    r"akuntansi|manajemen|ekonomi\s+pembangunan|ilmu\s+hukum|hukum|"
    r"agroteknologi|agribisnis|kehutanan|perikanan|ilmu\s+kelautan|"
    r"kesehatan\s+masyarakat|kebidanan|keperawatan|kedokteran|farmasi|"
    r"pgsd|pendidikan\s+guru|pendidikan\s+biologi|pendidikan\s+matematika|"
    r"pendidikan\s+bahasa|psikologi|sastra\s+inggris"
    r")\b",
    flags=re.IGNORECASE,
)

_THESIS_TOPIC_RE = re.compile(
    r"\b("
    r"skripsi|proposal\s+skripsi|tugas\s+akhir|sempro|seminar\s+proposal|"
    r"seminar\s+hasil|sidang\s+skripsi|bimbingan\s+skripsi|pra-?review\s+skripsi|"
    r"bab\s+(?:i|ii|iii|iv|v|1|2|3|4|5)\b|tinjauan\s+pustaka|rumusan\s+masalah|"
    r"latar\s+belakang|daftar\s+pustaka|turnitin"
    r")\b",
    flags=re.IGNORECASE,
)


def is_thesis_related_context(text: str = "", filename: str = "") -> bool:
    haystack = f"{text or ''} {filename or ''}".strip()
    return bool(haystack and _THESIS_TOPIC_RE.search(haystack))


def is_ti_ummu_thesis_context(
    *,
    organization: str = "",
    profession: str = "",
    persona_block: str = "",
    user_message: str = "",
    filename: str = "",
    file_text: str = "",
    history_text: str = "",
) -> bool:
    """True HANYA bila pengguna/naskah berasal dari Teknik Informatika UMMU."""
    direct_msg = f"{user_message or ''} {filename or ''}".strip()
    if direct_msg and _EXPLICIT_UMMU_TPL_RE.search(direct_msg):
        return True

    profile_blob = " ".join(
        part.strip()
        for part in (organization, profession, persona_block)
        if part and part.strip()
    )
    doc_head = (file_text or "")[:5000]
    combined = " ".join(
        part.strip()
        for part in (profile_blob, user_message, filename, doc_head, history_text)
        if part and part.strip()
    )

    if not combined:
        return False

    has_ummu = bool(_UMMU_RE.search(combined))
    has_ti = bool(_TI_RE.search(combined))

    if not (has_ummu and has_ti):
        return False

    # Jika profil pengguna menyebut jurusan lain dan tidak menyebut Teknik Informatika, tolak aturan TI UMMU.
    if profile_blob and _OTHER_MAJOR_RE.search(profile_blob) and not _TI_RE.search(profile_blob):
        return False

    return True


def build_thesis_template_policy_block(
    *,
    organization: str = "",
    profession: str = "",
    persona_block: str = "",
    user_message: str = "",
    filename: str = "",
    file_text: str = "",
    history_text: str = "",
) -> str:
    """Bangun instruksi kebijakan template skripsi sesuai jurusan & perguruan tinggi pengguna."""
    if is_ti_ummu_thesis_context(
        organization=organization,
        profession=profession,
        persona_block=persona_block,
        user_message=user_message,
        filename=filename,
        file_text=file_text,
        history_text=history_text,
    ):
        return (
            "[KEBIJAKAN TEMPLATE SKRIPSI AKTIF — PRODI TEKNIK INFORMATIKA UMMU]\n"
            "- Konteks pengguna/naskah teridentifikasi sebagai Program Studi Teknik Informatika, "
            "Universitas Muhammadiyah Maluku Utara (UMMU).\n"
            "- Terapkan **Template Skripsi Teknik Informatika UMMU 2026** untuk naskah skripsi dan "
            "**Pedoman Penulisan Proposal & Skripsi Prodi TI UMMU (Rev. 2019)** untuk naskah proposal.\n"
            "[AKHIR KEBIJAKAN TEMPLATE SKRIPSI]"
        )

    return (
        "[KEBIJAKAN TEMPLATE SKRIPSI & TUGAS AKHIR — NON-TEKNIK INFORMATIKA UMMU]\n"
        "- Pengguna atau naskah ini BUKAN berasal dari Prodi Teknik Informatika UMMU.\n"
        "- **LARANGAN MUTLAK:** DILARANG menerapkan *Template Skripsi Teknik Informatika UMMU 2026*, "
        "*Pedoman TI UMMU Rev. 2019*, atribut sampul/materai UMMU, wajib Daftar Algoritma/Segmen Program ala TI UMMU, "
        "maupun penutup reviewer beridentitas Dosen Prodi Teknik Informatika UMMU Ternate.\n"
        "- **PRIORITAS 1 (Template dari Pengguna):** Jika pengguna melampirkan file pedoman/template kampus "
        "atau menyebutkan struktur bab, margin, font, dan gaya sitasi tertentu, ikuti 100% aturan yang diberikan pengguna tersebut.\n"
        "- **PRIORITAS 2 (Template Baku Nasional Terbaru & Populer):** Jika pengguna TIDAK melampirkan template khusus, "
        "gunakan **Template Skripsi Baku Nasional Terbaru & Populer (Standar Umum Perguruan Tinggi Indonesia)**:\n"
        "  1. **Bagian Awal:** Halaman Sampul/Judul, Lembar Persetujuan, Lembar Pengesahan, Pernyataan Keaslian, "
        "Abstrak (Indonesia) & Abstract (Inggris) + Kata Kunci/Keywords, Kata Pengantar, Daftar Isi, Daftar Tabel, Daftar Gambar, Daftar Lampiran.\n"
        "  2. **BAB I Pendahuluan:** 1.1 Latar Belakang Masalah, 1.2 Rumusan Masalah, 1.3 Batasan Masalah / Ruang Lingkup, "
        "1.4 Tujuan Penelitian, 1.5 Manfaat Penelitian, 1.6 Sistematika Penulisan.\n"
        "  3. **BAB II Tinjauan Pustaka:** 2.1 Kajian Penelitian Terdahulu / State of the Art, 2.2 Landasan Teori, "
        "2.3 Kerangka Pemikiran (serta Hipotesis Penelitian bila kuantitatif).\n"
        "  4. **BAB III Metodologi Penelitian:** 3.1 Jenis & Desain Penelitian, 3.2 Lokasi/Objek & Waktu Penelitian (atau Sumber Data), "
        "3.3 Teknik Pengumpulan Data, 3.4 Metode Pengembangan Sistem / Teknik Analisis Data, 3.5 Teknik Pengujian / Validasi.\n"
        "  5. **BAB IV Hasil dan Pembahasan:** 4.1 Gambaran Umum / Implementasi, 4.2 Hasil Penelitian / Pengujian, 4.3 Pembahasan.\n"
        "  6. **BAB V Penutup:** 5.1 Kesimpulan (menjawab rumusan masalah secara runtut), 5.2 Saran.\n"
        "  7. **Bagian Akhir:** Daftar Pustaka & Lampiran.\n"
        "  8. **Tipografi & Gaya Sitasi:** Kertas A4, Times New Roman 12 pt, spasi 1,5, rata kiri-kanan (justify), margin 4-4-3-3 cm; "
        "gunakan gaya sitasi **APA Style Edisi ke-7 (APA 7th Edition)** sebagai standar terbaru paling populer lintas jurusan "
        "(atau **IEEE Style** apabila bidang rekayasa/teknik dan diminta demikian).\n"
        "[AKHIR KEBIJAKAN TEMPLATE SKRIPSI]"
    )
