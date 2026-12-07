"""Router skill berbasis kata kunci — sederhana dan cepat untuk MVP.

Di iterasi berikutnya, ganti dengan klasifikasi berbasis model AI
(skor keyakinan + fallback 'general' + mekanisme klarifikasi).
"""

import re

SKILLS = {
    "document_template": [
        "template", "variasi template", "tema dokumen", "desain dokumen",
        "gaya dokumen", "layout dokumen", "tata letak dokumen", "tampilan file",
        "ekspor rapi", "format dokumen", "pilih template", "ganti template",
        "executive navy", "academic classic", "emerald modern",
        "crimson editorial", "tech cyan", "royal plum",
    ],
    "academic": [
        "rps", "obe", "skripsi", "makalah", "jurnal", "perkuliahan",
        "penelitian", "kuliah", "mahasiswa", "kurikulum", "cpl", "cpmk",
        "dosen", "kampus", "universitas", "asesmen", "ujian", "tugas akhir",
        "ppt", "powerpoint", "slide", "presentasi", "narasi bicara",
        "abstrak inggris", "proofreading", "bahasa inggris akademik",
        "tutor", "belajar", "flashcard", "latihan soal", "soal", "koreksi",
        "skripsi", "tugas akhir", "proposal skripsi", "sidang", "penguji",
        "makalah", "essay", "esai", "resume materi", "ringkasan jurnal",
        "outline presentasi", "tugas kuliah",
        "sitasi", "daftar pustaka", "apa style", "ieee", "referensi", "footnote",
        "praktikum", "laporan praktikum", "alat dan bahan", "dasar teori",
        "modul", "percobaan", "kesimpulan",
        "review", "reviewer", "novelty", "gap", "catatan perbaikan",
        "validitas", "pemeriksaan naskah", "periksa proposal", "periksa skripsi",
        "turnitin", "plagiarisme", "similarity", "deteksi ai", "cek ai",
        "pra-integritas", "duplikasi", "indeks kesamaan",
        "cv", "magang", "beasiswa", "wawancara", "karier", "curriculum vitae",
        "surat lamaran", "motivation letter", "manajemen waktu",
        "bahan ajar", "rubrik", "penilaian", "asesmen", "bkd", "angka kredit",
        "jabatan fungsional", "lektor", "akreditasi", "pengabdian",
        "pkm", "pengabdian masyarakat", "desa binaan", "kkn", "pemberdayaan",
        "sister", "lkd", "asesor bkd", "portofolio", "tarik kinerja",
        "laporan kemajuan", "sptb", "tkt", "kebijakan ai di kelas",
    ],
    "government": [
        "desa", "anggaran", "bupati", "dinas", "program", "kuota",
        "pemerintah", "kecamatan", "kelurahan", "perdes", "skpd", "rpjmd",
        "notulen", "rapat", "dekan", "kaprodi", "fakultas", "renstra",
        "jadwal", "surat keputusan", "sk pembimbing", "surat dinas",
        "surat tugas", "undangan", "pengumuman ujian", "draft sk",
        "surat", "pengumuman", "seminar", "ujian proposal", "ujian skripsi",
        "penempatan ruang", "pengawas",
        "panduan situs", "situs desa", "panduan website", "panduan layanan",
        "cara pakai situs", "brosur cara pakai",
        "swot", "kpi", "strategi", "perencanaan strategis", "eksekutif",
    ],
    "business": [
        "usaha", "bisnis", "pemasaran", "keuangan", "umkm", "modal",
        "pelanggan", "omzet", "laba", "marketing", "produk",
    ],
    "technology": [
        "aplikasi", "website", "database", "coding", "server", "ai",
        "program", "python", "javascript", "api", "docker", "linux",
    ],
    "research": [
        "data", "statistik", "analisis", "spss", " regresi", "kuesioner",
        "sampel", "laporan", "grafik", "hipotesis",
        "penelitian", "hibah", "drtpm", "bima", "proposal penelitian",
        "jurnal", "publikasi", "sinta", "scopus", "imrad", "artikel ilmiah",
        "satria", "pembelajaran transformatif", "lpdp", "riset pembelajaran",
        "systematic review", "meta-analisis", "meta analisis", "prisma",
        "metodologi", "kajian pustaka", "manuskrip", "reviewer 2",
        "desain eksperimen", "informed consent", "reprodusibilitas",
        "reviewer", "respons reviewer", "jawab reviewer", "tanggapan reviewer",
        "desain penelitian", "fenomenologi", "grounded theory", "etnografi",
        "ukuran sampel", "power analysis", "triangulasi", "member checking",
        "validitas", "reliabilitas", "cronbach", "keabsahan data",
        "peneliti", "riset",
    ],
    "admin": [
        "ai scientist", "agentic scientist", "paper otomatis", "paper ilmiah otomatis",
        "eksperimen otomatis", "riset otomatis", "autonomous research", "kode eksperimen",
        "hipotesis otomatis", "draft paper ai", "sakana ai scientist",
        "pentest", "audit keamanan", "uji keamanan", "keamanan website",
        "vulnerability", "hardening", "owasp", "scanning keamanan", "cek keamanan situs",
        "hasil scan", "output zap", "zap baseline", "nikto", "dirsearch", "whatweb",
        "interpretasi temuan", "tabel temuan", "tingkat keparahan", "laporan audit",
        "soft-404", "klasifikasi kerentanan", "bukti temuan", "sslscan",
        "humanisasi", "humanize", "tulisan natural", "menyunting tulisan",
        "kesan ai", "bau ai", "terdengar natural", "seperti manusia",
        "suara penulis", "gaya penulis",
    ],
}

GENERAL = "general"


PROFESSION_HOME_SKILL = {
    "academic": ("guru", "dosen", "mahasiswa", "pelajar", "instruktur", "kepala sekolah", "tenaga kependidikan"),
    "research": ("peneliti", "data analyst", "data scientist"),
    "technology": ("developer", "engineer", "ai specialist", "cybersecurity", "it support", "system administrator", "ui/ux", "digital transformation", "cloud", "teknisi"),
    "business": ("pengusaha", "umkm", "manajer", "direktur", "konsultan bisnis", "business analyst", "project manager", "akuntan", "auditor", "keuangan", "hrd", "marketing", "marketer", "sales"),
    "government": ("asn", "tni", "polri", "staf administrasi", "sekretaris", "pekerja sosial"),
}


def _home_skill(profession: str) -> str | None:
    prof = (profession or "").strip().lower()
    for skill_name, keywords in PROFESSION_HOME_SKILL.items():
        if any(k in prof for k in keywords):
            return skill_name
    return None


def route_skill(message: str, profession: str = "umum") -> str:
    text = message.lower()

    def _count(words) -> int:
        total = 0
        for word in words:
            w = word.strip()
            if not w:
                continue
            # Kata kunci multi-kata ("proposal penelitian") → substring;
            # kata tunggal → cocokkan utuh per kata (anti false-positive 'ai' di 'slovin')
            if " " in w:
                if w in text:
                    total += 1
            else:
                if re.search(rf"\b{re.escape(w)}\b", text):
                    total += 1
        return total

    scores = {skill: _count(words) for skill, words in SKILLS.items()}

    best = max(scores, key=scores.get)

    if scores[best] == 0:
        return GENERAL

    home = _home_skill(profession)
    if home and home in scores and scores[home] > 0 and (scores[best] - scores[home]) <= 1:
        return home

    return best
