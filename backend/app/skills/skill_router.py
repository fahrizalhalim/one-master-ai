"""Router skill berbasis kata kunci — sederhana dan cepat untuk MVP.

Di iterasi berikutnya, ganti dengan klasifikasi berbasis model AI
(skor keyakinan + fallback 'general' + mekanisme klarifikasi).
"""

import re

SKILLS = {
    "surat_menyurat": [
        "surat", "surat dinas", "nota dinas", "surat tugas", "surat perintah",
        "surat undangan", "undangan resmi", "surat edaran", "pengumuman",
        "surat keterangan", "berita acara", "surat kuasa", "surat pengantar",
        "kop surat", "periksa surat", "revisi surat",
        "format surat", "balasan surat", "surat permohonan", "surat pernyataan",
        "tata naskah", "permendagri 1/2023", "anri 5/2021",
        "sppd", "perjalanan dinas", "memori jabatan", "serah terima jabatan",
        "disposisi", "lembar disposisi", "tanda terima", "kartu kendali",
        "naskah dinas", "klasifikasi surat", "rahasia terbatas", "sangat rahasia",
        "sangat segera", "tanda tangan elektronik", "bsre", "srikandi", "e-office",
        "arsip dinas", "retensi arsip", "agenda surat", "surat arahan",
        "berita acara serah terima", "kode klasifikasi", "nomor naskah",
    ],
    "evaluasi_ai": [
        "evaluasi ai", "evaluasi skill", "uji skill", "pengujian skill", "pengujian sistem ai",
        "soal uji", "lembar uji", "bank soal uji", "uji regresi", "regression test",
        "auto-fail", "llm as a judge", "evaluasi chatbot", "audit mutu skill",
        "perbandingan versi ai", "benchmark skill",
    ],
    "literasi_prompting": [
        "perbaiki prompt", "buatkan prompt", "susun prompt", "rekayasa prompt",
        "prompt engineering", "optimasi prompt", "literasi ai", "literasi kecerdasan artifisial",
        "materi ai", "pelatihan ai", "workshop ai", "cara memakai ai", "cara menggunakan ai",
        "panduan prompt", "modul literasi", "etika ai",
    ],
    "otomatisasi_agen": [
        "otomatisasi", "otomasi", "agen ai", "ai agent", "alur kerja ai", "workflow ai",
        "n8n", "webhook", "cron", "human in the loop", "prompt injection",
        "skenario uji", "blueprint otomasi", "rancangan otomatisasi", "otomatisasi pekerjaan",
    ],
    "verifikasi_fakta": [
        "verifikasi fakta", "cek fakta", "fact check", "periksa kebenaran",
        "audit fakta", "cek klaim", "verifikasi klaim", "cek referensi",
        "verifikasi referensi", "audit pustaka", "cek doi", "halusinasi ai",
        "periksa kutipan", "cek sumber",
    ],
    "skripsi_tesis_disertasi": [
        "skripsi", "tesis", "disertasi", "desertasi", "proposal skripsi",
        "proposal tesis", "proposal disertasi", "proposal desertasi",
        "bab 1", "bab 2", "bab 3", "bab 4", "bab 5", "bab 6",
        "bab i", "bab ii", "bab iii", "bab iv", "bab v", "bab vi",
        "tinjauan pustaka", "kajian pustaka", "kerangka pemikiran",
        "definisi operasional", "matriks penelitian", "tabulasi kuesioner",
        "seminar proposal", "sempro", "seminar hasil", "semhas",
        "sidang skripsi", "sidang tesis", "ujian tertutup", "ujian terbuka",
        "promovendus", "pascasarjana", "state of the art", "novelty", "skripsi", "tesis", "disertasi", "desertasi", "matriks penelitian", "bab 1", "bab 2", "bab 3", "bab 4", "bab 5", "proposal skripsi", "proposal tesis", "proposal disertasi",
    ],
    "kreatif_konten": [
        "naskah video", "script video", "skrip video", "siaran pers", "press release",
        "kalender konten", "content calendar", "brief kreatif", "creative brief",
        "sunting naskah", "penyuntingan", "editorial", "konten", "reels", "tiktok",
        "youtube", "caption", "copywriting", "jurnalistik",
    ],
    "sdm_operasional": [
        "sop", "standar operasional prosedur", "deskripsi jabatan", "job description",
        "rubrik wawancara", "interview rubric", "kpi", "key performance indicator",
        "pkwt", "pkwtt", "kontrak kerja", "ketenagakerjaan", "uu 27/2026",
        "rekrutmen", "hrd", "penilaian kinerja",
    ],
    "teknik_konstruksi": [
        "metode pelaksanaan", "daftar simak", "inspeksi mutu", "laporan harian proyek",
        "spesifikasi teknis", "konstruksi", "smkk", "permen pupr 10/2021",
        "sni", "quality control", "proyek fisik", "pekerjaan sipil", "k3 konstruksi",
    ],
    "hukum_kontrak": [
        "mou", "memorandum of understanding", "perjanjian kerja sama", "pks",
        "kontrak", "somasi", "tinjauan klausul", "risiko klausul", "wanprestasi",
        "keadaan kahar", "force majeure", "kuhperdata", "uu 27/2022", "akta",
    ],
    "kesehatan_edukasi": [
        "edukasi pasien", "ringkasan literatur", "pico", "sop layanan",
        "fasilitas kesehatan", "puskesmas", "rumah sakit", "klinik",
        "tanda bahaya", "klinis", "uu 17/2023", "promosi kesehatan",
    ],
    "keuangan_akuntansi": [
        "rab", "rencana anggaran biaya", "arus kas", "cash flow", "laba rugi",
        "rekonsiliasi", "sak emkm", "pembukuan", "neraca", "hpp",
        "proyeksi keuangan", "laporan keuangan", "akuntansi", "audit keuangan",
    ],
    "presentation": [
        "slide", "salindia", "pptx", "ppt", "powerpoint", "power point",
        "deck", "pitch deck", "outline presentasi", "bahan presentasi",
        "narasi bicara", "slide kuliah", "slide sidang",
    ],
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
        "penempatan ruang", "pengawas", "jadwal ujian", "jadwal",
        "apbdes", "siskeudes", "dana desa", "musdes", "bumdes", "rpjmdes", "rkpdes", "silpa desa",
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
        "penelitian", "hibah", "drtpm", "dppm", "bima", "proposal penelitian", "pdp afirmasi", "penelitian dosen pemula", "pmdsu", "catatan harian", "laporan kemajuan", "laporan akhir", "sptb", "tkt",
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
    "asn": [
        "asn", "aparatur sipil negara", "pns", "pegawai negeri sipil", "pppk",
        "skp", "sasaran kinerja", "penilaian kinerja", "e-kinerja", "siasn", "myasn",
        "perilaku kerja", "predikat kinerja",
        "cuti", "hukuman disiplin", "disiplin pns", "pelanggaran disiplin",
        "pangkat", "golongan", "kenaikan pangkat", "kgb", "kenaikan gaji berkala",
        "jabatan fungsional", "angka kredit", "dupak",
        "tunjangan kinerja", "tukin", "mutasi", "rotasi jabatan", "pensiun", "taspen", "karpeg",
        "telaahan staf", "sakip", "lakip", "renja", "rka-kl", "kinerja instansi", "ppk kepegawaian",
        "uu asn", "uu 20/2023", "pp 94/2021", "perjanjian kerja pppk", "perpanjangan kontrak pppk",
    ],
    "karier_beasiswa": [
        "curriculum vitae", "cv", "surat lamaran", "lamaran kerja", "cover letter",
        "motivation letter", "personal statement", "esai motivasi", "rencana studi", "study plan",
        "beasiswa", "lpdp", "kip kuliah", "wawancara kerja", "simulasi wawancara",
        "fresh graduate", "seleksi administrasi", "sscasn",
    ],
    "manajemen_proyek_risiko": [
        "manajemen proyek", "work breakdown structure", "wbs", "kurva s", "kurva-s",
        "gantt", "jalur kritis", "critical path", "risk register", "mitigasi risiko",
        "kerangka acuan kerja", "laporan progres", "laporan kemajuan proyek",
        "earned value", "raci",
    ],
}

GENERAL = "general"


PROFESSION_HOME_SKILL = {
    "academic": ("guru", "dosen", "mahasiswa", "pelajar", "instruktur", "kepala sekolah", "tenaga kependidikan"),
    "research": ("peneliti", "data analyst", "data scientist"),
    "kreatif_konten": ("content creator", "penulis", "editor", "jurnalis", "desainer grafis", "fotografer", "videografer"),
    "sdm_operasional": ("hrd", "sdm", "personalia", "human resource"),
    "teknik_konstruksi": ("kontraktor", "arsitek", "insinyur", "quality control"),
    "hukum_kontrak": ("advokat", "notaris", "pengacara", "konsultan hukum", "legal"),
    "kesehatan_edukasi": ("dokter", "dokter gigi", "perawat", "bidan", "apoteker", "tenaga kesehatan", "psikolog"),
    "keuangan_akuntansi": ("akuntan", "auditor", "analis keuangan", "keuangan"),
    "technology": ("developer", "engineer", "ai specialist", "cybersecurity", "it support", "system administrator", "ui/ux", "digital transformation", "cloud", "teknisi"),
    "business": ("pengusaha", "umkm", "manajer", "direktur", "konsultan bisnis", "business analyst", "project manager", "marketing", "marketer", "sales"),
    "asn": ("asn", "pns", "pppk", "aparatur sipil negara", "pegawai negeri", "pejabat fungsional"),
    "government": ("tni", "polri", "staf administrasi", "sekretaris", "pekerja sosial"),
}


def _home_skill(profession: str) -> str | None:
    prof = (profession or "").strip().lower()
    for skill_name, keywords in PROFESSION_HOME_SKILL.items():
        if any(k in prof for k in keywords):
            return skill_name
    return None


def route_skill(message: str, profession: str = "umum") -> str:
    _msg = str(message or "")
    if re.search(r"\b(skripsi|tesis|disertasi|desertasi|matriks\s+penelitian|tabulasi\s+kuesioner|sempro|semhas|promovendus|bab\s*(?:[1-6]|i{1,3}|iv|vi))\b", _msg, flags=re.IGNORECASE):
        # Niat review/bimbingan atas naskah TIDAK boleh ditelan file generik
        # skripsi: arahkan ke "academic" agar subskill reviewer/bimbingan/
        # pra-integritas yang kaya ikut terpilih oleh loader.
        _review_intent = re.search(
            r"\b(review|periksa|telaah|koreksi|bimbing\w*|pembimbing|penguji|turnitin|similaritas|indeks kesamaan|plagiarisme|catatan perbaikan)\b",
            _msg, flags=re.IGNORECASE,
        )
        _jadwal_intent = re.search(r"\b(jadwal|penjadwalan|ruang ujian|pengawas)\b", _msg, flags=re.IGNORECASE)
        if _review_intent and not _jadwal_intent:
            return "academic"
        if not _jadwal_intent:
            return "skripsi_tesis_disertasi"
        # Niat jadwal ujian: jatuh ke scoring kata kunci (government: surat_sk_jadwal).
    if re.search(r"\b(verifikasi\s+fakta|cek\s+fakta|fact\s*check|audit\s+fakta|cek\s+klaim|verifikasi\s+referensi|audit\s+pustaka|cek\s+doi|halusinasi\s+ai)\b", str(message or ""), flags=re.IGNORECASE):
        return "verifikasi_fakta"
    if re.search(r"\b(otomatisasi|otomasi|agen\s+ai|ai\s+agent|workflow\s+ai|alur\s+kerja\s+ai|n8n|blueprint\s+otomasi|rancangan\s+otomatisasi)\b", str(message or ""), flags=re.IGNORECASE):
        return "otomatisasi_agen"
    if re.search(r"\b(perbaiki\s+prompt|buatkan\s+prompt|susun\s+prompt|rekayasa\s+prompt|prompt\s+engineering|literasi\s+ai|workshop\s+ai|cara\s+memakai\s+ai|cara\s+menggunakan\s+ai|modul\s+literasi)\b", str(message or ""), flags=re.IGNORECASE):
        return "literasi_prompting"
    if re.search(r"\b(evaluasi\s+ai|evaluasi\s+skill|uji\s+skill|pengujian\s+skill|pengujian\s+sistem\s+ai|soal\s+uji|lembar\s+uji|uji\s+regresi|audit\s+mutu\s+skill)\b", str(message or ""), flags=re.IGNORECASE):
        return "evaluasi_ai"
    if re.search(r"\btelaahan\s+staf\b", str(message or ""), flags=re.IGNORECASE):
        return "asn"
    if re.search(r"\b(surat\s+(?:dinas|tugas|perintah|undangan|edaran|keputusan|keterangan|kuasa|pengantar|permohonan|pernyataan|balasan|resmi)|nota\s+dinas|berita\s+acara|surat\s+menyurat)\b", str(message or ""), flags=re.IGNORECASE):
        return "surat_menyurat"
    if re.search(r"\b(memori\s+(?:jabatan|serah\s+terima)|sppd|surat\s+perintah\s+perjalanan|perjalanan\s+dinas|lembar\s+disposisi|disposisi\s+pimpinan|naskah\s+dinas|tata\s+naskah|tanda\s+tangan\s+elektronik|bsre|srikandi|arsip\s+dinas|retensi\s+arsip|klasifikasi\s+surat|nomor\s+naskah|kartu\s+kendali)\b", str(message or ""), flags=re.IGNORECASE):
        return "surat_menyurat"
    if re.search(r"\b(coretax|pph\s*(?:21|23|25|29|final|pasal\s*4)|ppn\s*12%|dpp\s+nilai\s+lain|pmk\s*(?:131|81|168)|faktur\s+pajak|e-?faktur|e-?bupot|bpa1|spt\s*(?:masa|tahunan)|rekonsiliasi\s+pajak|audit\s+pajak|kepatuhan\s+pajak|perpajakan|pajak\s+(?:umkm|konstruksi|penghasilan|indonesia))\b", str(message or ""), flags=re.IGNORECASE):
        return "perpajakan_indonesia"
    if re.search(r"\b(uji\s+(?:statistik|normalitas|homogenitas|validitas|reliabilitas|hipotesis|t|anova|ancova|chi-?square|mann-?whitney|kruskal|wilcoxon|nonparametrik)|pemilihan\s+uji\s+statistik|analisis\s+(?:data\s+statistik|statistik|regresi|korelasi)|sem-?pls|skrip\s+(?:spss|python|r)\b.*(?:olah\s+data|statistik)|olah\s+data\s+(?:spss|r|python|excel|kuesioner)|interpretasi\s+(?:output\s+)?(?:spss|statistik)|p-?value|effect\s+size)\b", str(message or ""), flags=re.IGNORECASE):
        return "analisis_data_statistik"
    if re.search(r"\b(akreditasi|ban-?pt|lam-(?:infokom|emba|dik|ptkes|sama|teknik)|permendiktisaintek\s*(?:no\.?\s*)?39|laporan\s+evaluasi\s+diri|\bled\b|\blkps\b|\bspmi\b|audit\s+mutu\s+internal|\bami\b|\bppepp\b|penjaminan\s+mutu|pemetaan\s+(?:cpl|kurikulum\s+obe)|matriks\s+cpl)\b", str(message or ""), flags=re.IGNORECASE):
        return "akreditasi_penjaminan_mutu"
    if re.search(r"\b(pitch\s+deck|proposal\s+(?:bisnis|penawaran|b2b|vendor|tender)|penawaran\s+b2b|simulasi\s+(?:pricing|harga\s+jual|margin|markup|bep)|pricing\s+dan\s+margin|analisis\s+kompetitor|follow\s*-?\s*up\s+(?:sales|penjualan|prospek)|objection\s+handling|sop\s+(?:penanganan\s+)?komplain)\b", str(message or ""), flags=re.IGNORECASE):
        return "penjualan_proposal_bisnis"
    if re.search(r"\b(notulensi(?:\s+rapat)?|minutes\s+of\s+meeting|ringkasan\s+eksekutif|executive\s+summary|eyd\s*(?:edisi\s*)?v|puebi|proofreading|copyediting|abstract\s+polishing|sunting(?:kan)?\s+(?:naskah|bahasa|abstrak)|penyuntingan\s+bahasa|terjemah(?:kan|an)?\s+(?:akademik|jurnal|abstrak|naskah))\b", str(message or ""), flags=re.IGNORECASE):
        return "editorial_penerjemahan"

    if re.search(r"\b(cv\s+ats|curriculum\s+vitae|cover\s+letter|surat\s+lamaran\s+kerja|esai\s+motivasi|personal\s+statement|rencana\s+studi|study\s+plan|beasiswa|lpdp|wawancara\s+kerja|simulasi\s+wawancara)\b", str(message or ""), flags=re.IGNORECASE):
        return "karier_beasiswa"
    if re.search(r"\b((?:latihan|soal|tes|simulasi|persiapan|seleksi|pendaftaran|skd|skb)\W{0,30}(?:cpns|pppk)|(?:cpns|pppk)\W{0,30}(?:seleksi|tes|soal|latihan|persiapan|pendaftaran|administrasi|sscasn))\b", str(message or ""), flags=re.IGNORECASE):
        # CPNS/PPPK hanya ke karier bila konteksnya persiapan peserta;
        # pertanyaan kepegawaian PPPK (perjanjian kerja, hak) ke skill asn via scoring.
        return "karier_beasiswa"
    if re.search(r"\b(work\s+breakdown\s+structure|\bwbs\b|kurva[\s-]?s|gantt\s+chart|risk\s+register|mitigasi\s+risiko|kerangka\s+acuan\s+kerja|\bkak\b|\btor\b|laporan\s+(?:progres|kemajuan)\s+proyek|manajemen\s+proyek)\b", str(message or ""), flags=re.IGNORECASE):
        return "manajemen_proyek_risiko"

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

    if scores.get("presentation", 0) > 0 and re.search(
        r"\b(slide|salindia|pptx|ppt|powerpoint|power\s*point|pitch\s*deck)\b",
        text,
    ):
        return "presentation"

    if scores[best] == 0:
        # Tanpa kata kunci cocok, profesi pengguna tetap menentukan home
        # skill (mis. mahasiswa bertanya generik -> academic, ASN -> asn).
        home_zero = _home_skill(profession)
        return home_zero if home_zero and home_zero in SKILLS else GENERAL

    home = _home_skill(profession)
    if home and home in scores and scores[home] > 0 and (scores[best] - scores[home]) <= 1:
        return home

    return best
