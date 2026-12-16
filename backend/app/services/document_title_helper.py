import re

_GEN_W = set(
    "jawaban_chat dokumen_ai dokumen file berkas laporan ringkasan rangkuman "
    "catatan artikel makalah esai essay surat proposal materi modul presentasi "
    "slide tabel daftar jadwal draft draf naskah skrip script resume cv soal "
    "rpp rps silabus review analisis analisa evaluasi jawaban hasil chat "
    "ulang ulangi revisi perbaiki lanjut lanjutkan buat buatkan bikin ekspor export cetak simpan jadikan ubah konversi pdf docx doc word xlsx xls excel pptx ppt powerpoint markdown md txt text".split()
)
_GEN_P = {"jawaban chat", "dokumen ai", "telegram reply", "telegramreply"}
_GEN_S = {
    "pendahuluan", "daftar isi", "latar belakang", "ringkasan", "rangkuman",
    "ringkasan cepat", "ringkasan singkat", "ringkasan eksekutif", "executive summary",
    "kesimpulan", "penutup", "abstrak", "abstract", "introduction", "overview",
    "conclusion", "pembahasan", "isi", "catatan", "catatan penting", "catatan tambahan",
    "referensi", "daftar pustaka", "tujuan", "manfaat", "metode", "metodologi",
    "detail per judul", "detail per poin", "detail per item", "detail pembahasan",
    "detail lengkap", "rincian lengkap", "uraian lengkap", "penjelasan singkat",
    "penjelasan lengkap", "saran pemilihan", "rekomendasi pemilihan", "panduan pemilihan",
    "tips pemilihan", "langkah berikutnya", "langkah selanjutnya", "next steps",
    "tindak lanjut", "poin penting", "poin utama", "sorotan utama", "key takeaways",
    "tabel ringkasan", "perbandingan singkat", "kop instansi", "kop surat", "kop instansi lembaga", "kop instansi lembaga usaha",
}
_GEN_S_PREFIXES = (
    "ringkasan ", "detail per ", "detail pembahasan", "saran pemilihan",
    "langkah berikutnya", "langkah selanjutnya", "catatan ", "tabel ",
)
_GEN_C = {"new chat", "chat baru", "percakapan baru", "obrolan baru", "telegram chat", "untitled"}
_FILL_RE = re.compile(
    r"^(?:tentu(?:nya)?|baik(?:lah)?|siap|oke|ok|halo|hai|selamat\s+\w+|"
    r"terima\s+kasih|dengan\s+senang\s+hati|mohon\s+maaf|maaf|"
    r"sure|certainly|of\s+course|here(?:'s|\s+is))\b[,!.\s\-]*", re.I,
)
_INTRO_RE = re.compile(r"^(?:berikut(?:\s+ini)?|di\s+bawah\s+ini|ini)\s+(?:adalah|merupakan)?\s*", re.I)


def _is_generic_section(t: str) -> bool:
    lo = re.sub(r"\s+", " ", str(t or "").strip().lower()).strip(" -_.,;:")
    if not lo:
        return True
    if lo in _GEN_S or lo in _GEN_W or lo in _GEN_P:
        return True
    return any(lo.startswith(pref) for pref in _GEN_S_PREFIXES)


def is_generic_title(t):
    if not t or not t.strip():
        return True
    lo = t.strip().lower()
    nm = re.sub(r"[\s_\-]+", " ", lo).strip()
    if lo in _GEN_W or nm in _GEN_W or nm in _GEN_P or nm in _GEN_S:
        return True
    return any(nm.startswith(pref) for pref in _GEN_S_PREFIXES)
def sanitize_title(raw, max_len=70):
    if not raw:
        return ""
    t = re.sub(r"<<<[A-Z_]+>>>", " ", str(raw).strip())
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)
    t = re.sub(r"^[\s#>*`•▪▫‣⁃\-–—]+", "", t)
    t = re.sub(r"^(?:\d{1,2}|[IVX]{1,4})[.)]\s+", "", t)
    t = re.sub(r"[*`~]+", "", t)
    t = re.sub(r"\s*:\s*", " - ", t)
    t = re.sub(r'[\\/*?"<>|\r\n\t]+', " ", t)
    t = re.sub(r"[^\w\s\-.,()&+%]", " ", t, flags=re.U)
    t = re.sub(r"\s*-\s*-\s*", " - ", t)
    t = re.sub(r"\s+", " ", t).strip(" -_.,;:")
    if len(t) > max_len:
        c = t[:max_len]
        t = (c.rsplit(" ", 1)[0] if " " in c else c).strip(" -_.,;:")
    return t


def safe_filename_base(title, fallback="Dokumen_AI", max_len=64) -> str:
    """Bangun basis nama file dari judul: huruf/angka/spasi saja, tanpa
    artefak pemisah (" - " tidak boleh menjadi "_-_"), dan pemotongan
    pada batas kata agar nama tidak terpenggal di tengah kata."""
    t = re.sub(r"[^A-Za-z0-9\s_-]+", " ", str(title or ""))
    t = re.sub(r"\s*-\s*", " ", t)
    t = re.sub(r"\s+", "_", t.strip())
    t = re.sub(r"_+", "_", t).strip("_-")
    if len(t) > max_len:
        cut = t[:max_len]
        t = (cut.rsplit("_", 1)[0] if "_" in cut else cut).strip("_-")
    return t or fallback


def _trim_intro_topic(text: str) -> str:
    t = re.split(r"\s+[—–]\s+|\s+-\s+|:\s+", str(text or "").strip(), maxsplit=1)[0]
    t = re.sub(r"\s+(?:yang\s+realistis|untuk\s+skala|lengkap\s+dengan|beserta|secara\s+(?:lengkap|detail|rinci))\b.*$", "", t, flags=re.I)
    return t.strip(" -_.,;:")
def extract_title_from_content(body):
    if not body or not body.strip():
        return None
    code, lines = False, []
    for raw in body.splitlines():
        s = raw.strip()
        if s.startswith("```"):
            code = not code
            continue
        if code or not s or s.startswith("|") or s.startswith(">") or re.fullmatch(r"\[.*\]", s) or re.fullmatch(r"[-_=*─━]{3,}", s) or re.match(r"^https?://\S+$", s, re.I):
            continue
        lines.append(s)
        if len(lines) >= 25:
            break
    for s in lines[:15]:
        m = re.match(r"^[#>*_\-\s]*(?:judul|title|topik|tema)\s*[:\-]\s*(.+)$", s, re.I)
        if m:
            c = sanitize_title(m.group(1))
            if len(c) >= 3 and not _is_generic_section(c):
                return c
    # Surat resmi tidak ber-H1: subjek ada di baris metadata Perihal/Hal.
    for s in lines[:25]:
        m = re.match(r"^(?:perihal|hal|subjek|subject)\s*[:\-]\s*(.+)$", s, re.I)
        if m:
            c = sanitize_title(m.group(1))
            if len(c) >= 3 and not _is_generic_section(c):
                return c if re.match(r"^surat\b", c, re.I) else f"Surat {c}"
    fb = None
    for s in lines[:20]:
        m = re.match(r"^(#{1,3})\s+(.+)$", s)
        if not m:
            continue
        c = sanitize_title(m.group(2))
        if len(c) >= 3 and not _is_generic_section(c):
            if len(m.group(1)) == 1:
                return c
            fb = fb or c
    return fb or _fallback_line(lines)
def _fallback_line(lines):
    for s in lines[:12]:
        if "|" in s:
            continue
        mb = re.fullmatch(r"\*\*([^*]{4,120})\*\*:?", s)
        if mb:
            c = sanitize_title(mb.group(1))
            if len(c) >= 4 and not _is_generic_section(c):
                return c
        p = sanitize_title(s)
        al = [ch for ch in p if ch.isalpha()]
        if len(al) >= 6 and len(p) <= 80 and sum(ch.isupper() for ch in al) / len(al) >= 0.85 and not _is_generic_section(p):
            return p.title()
    intro = None
    for s in lines[:10]:
        if re.match(r"^[-*•]\s+", s) or "|" in s:
            continue
        if intro and re.match(r"^(?:\d{1,2}|[IVX]{1,4})[.)]\s+", s):
            continue
        cur = s
        for _ in range(3):
            nxt = _INTRO_RE.sub("", _FILL_RE.sub("", cur).strip()).strip()
            if nxt == cur:
                break
            cur = nxt
        first_sent = re.split(r"(?<=[.!?])\s+", cur, maxsplit=1)[0]
        if cur != s:
            first_sent = _trim_intro_topic(first_sent)
        c = sanitize_title(first_sent)
        if len(c) < 4 or _is_generic_section(c):
            continue
        c = c[0].upper() + c[1:] if c[0].islower() else c
        if cur != s:
            intro = intro or c
            continue
        return c
    return intro
_GENERIC_COMMAND_WORDS = {
    "ulang", "ulangi", "revisi", "perbaiki", "rapikan", "format",
    "buat", "buatkan", "bikin", "bikinkan", "ekspor", "export",
    "cetak", "print", "simpan", "save", "unduh", "download",
    "kirim", "kirimkan", "jadikan", "ubah", "konversi", "convert",
    "lanjut", "lanjutkan", "teruskan", "ringkas", "rangkum",
    "pdf", "docx", "xlsx", "pptx", "word", "excel", "file", "dokumen",
    "dalam", "ke", "jadi", "menjadi", "ini", "itu", "tersebut",
    "sebelumnya", "tadi", "diatas", "atas", "tolong", "coba", "dong", "ya", "aja", "saja",
}


def _is_generic_command_title(text: str) -> bool:
    if not text:
        return True
    tokens = re.findall(r"[a-zA-Z0-9_]+", str(text).lower())
    return not tokens or all(tok in _GENERIC_COMMAND_WORDS for tok in tokens)


def _strip_format_and_template_phrases(raw_title: str) -> str:
    t = str(raw_title or "").strip()
    t = re.sub(r"\b(?:dalam|ke|jadi|menjadi|format|ekstensi)\s+(?:file\s+)?(?:pdf|docx|doc|xlsx|xls|pptx|ppt|md|txt|png|jpg|jpeg)\b.*$", "", t, flags=re.I)
    t = re.sub(r"\b(?:pakai|dengan|menggunakan|tema|gaya|style)?\s*template\s+[a-z0-9_ -]+$", "", t, flags=re.I)
    t = re.sub(r"^(?:tolong\s+|coba\s+)?(?:buat|buatkan|bikin|bikinkan|susun|susunkan|ekspor|cetak)\s+", "", t, flags=re.I)
    return re.sub(r"\s{2,}", " ", t).strip(" .:-_")


def _extract_title_from_recent_user_prompt(db, conversation_id, pure_export_checker=None) -> str | None:
    if db is None or not conversation_id:
        return None
    try:
        from app.models.conversation import Message
        for msg in db.query(Message).filter(Message.conversation_id == conversation_id, Message.role == "user").order_by(Message.created_at.desc()).limit(8).all():
            raw = str(getattr(msg, "content", "") or "").strip()
            if not raw or (pure_export_checker and pure_export_checker(raw)) or _is_generic_command_title(raw) or is_revision_command(raw):
                continue
            cand = extract_title_from_prompt(raw)
            if cand and not _is_generic_section(cand):
                return cand
    except Exception:
        pass
    return None


def resolve_document_title(current_title, body_text, db=None, conversation_id=None, pure_export_checker=None, conv_model=None, prefer_content=False):
    current_title = _strip_format_and_template_phrases(current_title)
    if isinstance(current_title, str) and (_is_generic_command_title(current_title) or _is_generic_section(current_title)):
        current_title = ""
    if isinstance(body_text, str) and _is_generic_command_title(body_text):
        body_text = ""
    for val_name in ("db", "conversation_id", "pure_export_checker", "conv_model", "prefer_content"):
        if isinstance(locals()[val_name], str) and _is_generic_command_title(locals()[val_name]):
            locals()[val_name] = ""
    if prefer_content:
        ex = extract_title_from_content(body_text)
        if ex and not _is_generic_section(ex):
            return ex
    if current_title and not is_generic_title(current_title) and not _is_generic_section(current_title):
        cl = sanitize_title(current_title)
        if cl and not _is_generic_section(cl):
            return cl
    if not prefer_content:
        ex = extract_title_from_content(body_text)
        if ex and not _is_generic_section(ex):
            return ex
    prompt_title = _extract_title_from_recent_user_prompt(db, conversation_id, pure_export_checker=pure_export_checker)
    if prompt_title:
        return prompt_title
    if db is not None and conversation_id:
        try:
            if conv_model is None:
                from app.models import Conversation as conv_model
            cv = db.query(conv_model).filter(conv_model.id == conversation_id).first()
            ct = getattr(cv, "title", None) if cv else None
            if isinstance(ct, str) and ct.strip():
                cc = sanitize_title(ct)
                pu = pure_export_checker(ct.strip()) if pure_export_checker else False
                if len(cc) >= 3 and cc.lower() not in _GEN_C and not is_generic_title(cc) and not _is_generic_section(cc) and not pu:
                    return cc
        except Exception:
            pass
    return sanitize_title(current_title) or "Dokumen AI"


def is_revision_command(prompt: str) -> bool:
    s = re.sub(r"\s+", " ", str(prompt or "").strip())
    if not s:
        return False
    if re.search(r"\b(?:di\s*atas|tadi|sebelumnya|tersebut)\b", s, flags=re.I):
        return True
    return bool(re.match(r"^(?:tolong|mohon|coba|bantu|silakan)?\s*(?:ulang(?:i)?|tambah(?:kan)?|sisip(?:kan)?|lengkapi|perbaiki|revisi|update|perbarui|masukkan|sertakan|ubah|ganti|hapus)\b", s, flags=re.I))


def extract_explicit_filename_or_title(prompt: str) -> str | None:
    """Ambil nama file atau judul eksplisit yang diminta pengguna di prompt/chat."""
    if not prompt or not prompt.strip():
        return None
    s = re.sub(r"\s+", " ", str(prompt).strip())

    patterns = [
        r"(?:judul|nama\s+(?:file|berkas|dokumen)|filename)\s*[:=]\s*[\"'“”]?([^\n\"'“”]+)[\"'“”]?",
        r"(?:dengan\s+nama(?:\s+file|\s+berkas|\s+dokumen)?|beri\s+nama|namai|simpan\s+(?:sebagai|dengan\s+nama))\s+[\"'“”]?([^\n\"'“”,.;]+)[\"'“”]?",
        r"\b([A-Za-z0-9][A-Za-z0-9 _.-]{1,79}[A-Za-z0-9])\.(?:docx|doc|pdf|xlsx|xls|pptx|ppt|txt|md)\b",
    ]
    for pat in patterns:
        m = re.search(pat, s, flags=re.IGNORECASE)
        if not m:
            continue
        raw_name = m.group(1).strip()
        raw_name = re.sub(r"\.(?:docx|doc|pdf|xlsx|pptx|txt|md)$", "", raw_name, flags=re.IGNORECASE).strip()
        raw_name = re.sub(r"\s+(?:dalam|ke|jadi|menjadi|format|ekstensi)\s+(?:file\s+)?(?:docx|doc|word)\b.*$", "", raw_name, flags=re.IGNORECASE).strip()
        cleaned = sanitize_title(raw_name, max_len=65)
        if (
            len(cleaned) >= 3
            and cleaned.lower() not in {"format", "file", "berkas", "dokumen", "pdf", "word", "excel", "powerpoint", "markdown", "text", "dokumen ai"}
            and not is_generic_title(cleaned)
            and not _is_generic_section(cleaned)
        ):
            return cleaned
    return None


def extract_title_from_prompt(prompt: str) -> str | None:
    if not prompt or not prompt.strip() or is_revision_command(prompt):
        return None
    s = re.sub(r"\s+", " ", prompt.strip())
    s = re.sub(r"^(?:tolong|mohon|coba|bantu|silakan)\s+", "", s, flags=re.I)
    s = re.sub(r"^(?:berikan|kasih|carikan|tampilkan|sebutkan|jelaskan|uraikan|paparkan|jabarkan|analisis|analisa|bandingkan|rekomendasikan|sarankan|rangkumkan|ringkaskan|buat(?:kan)?|bikin(?:kan)?|susun(?:kan)?|siapkan|hasilkan|tulis(?:kan)?|cetak(?:kan)?|jadikan)\s+(?:saya|kami|aku|kita)?\s*", "", s, flags=re.I)
    s = re.sub(r"^(?:draft\s*lengkap|draf\s*lengkap|draft|draf|contoh|template|format|isi|teks|naskah|berkas|file|dokumen)\s+(?=(?:makalah|laporan|proposal|surat|artikel|modul|resume|cv|presentasi|slide|notulen|tugas|skripsi)\b)", "", s, flags=re.I)
    s = re.sub(r"\s+(?:lengkap\s+dengan|beserta|yang\s+meliputi|secara\s+(?:lengkap|detail|rinci))\b.*$", "", s, flags=re.I)
    explicit_fn = extract_explicit_filename_or_title(prompt)
    if explicit_fn:
        return explicit_fn
    s = re.sub(r"\s+(?:dengan\s+nama(?:\s+file|\s+berkas|\s+dokumen)?|nama\s+(?:file|berkas|dokumen)|judul)\b.*$", "", s, flags=re.I)
    s = re.sub(r"\s+(?:ke|dalam|menjadi|jadi)?\s*(?:format|bentuk)?\s*(?:file|berkas)?\s*(?:pdf|docx|word|doc|xlsx|excel|xls|pptx|ppt|powerpoint|markdown|md|txt)\s*$", "", s, flags=re.I)
    clean = sanitize_title(s, max_len=65)
    if len(clean) < 5 or is_generic_title(clean) or _is_generic_section(clean):
        return None
    words = [w if (w.isupper() and 2 <= len(w) <= 6) else w.capitalize() for w in clean.split()]
    titled = " ".join(words)
    return None if (is_generic_title(titled) or _is_generic_section(titled)) else titled


_TOPIC_TEMPLATE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "academic_classic",
        (
            "skripsi", "tesis", "disertasi", "makalah", "jurnal", "prosiding",
            "rps", "rpp", "silabus", "modul ajar", "bahan ajar", "kuliah",
            "mahasiswa", "dosen", "praktikum", "bkd", "sister", "kurikulum",
            "penelitian", "riset", "abstrak", "daftar pustaka", "tinjauan pustaka",
            "metodologi", "hipotesis", "bab i", "bab ii", "bab iii", "bab iv",
            "rubrik penilaian", "soal ujian", "uts", "uas", "karya ilmiah",
        ),
    ),
    (
        "tech_cyan",
        (
            "arsitektur sistem", "spesifikasi teknis", "prd", "api", "rest api",
            "backend", "frontend", "database", "basis data", "mysql", "postgresql",
            "sql", "python", "fastapi", "nextjs", "docker", "linux", "ubuntu",
            "server", "vps", "jaringan", "cloud", "aplikasi", "perangkat lunak",
            "keamanan siber", "enkripsi", "algoritma", "machine learning",
            "kecerdasan buatan", "robotika", "iot", "erd", "flowchart", "uml",
        ),
    ),
    (
        "emerald_modern",
        (
            "pemerintah", "pemda", "dinas", "kementerian", "desa", "kelurahan",
            "kecamatan", "kabupaten", "provinsi", "renstra", "rpjm", "sop",
            "standar operasional", "surat keputusan", "surat edaran", "peraturan",
            "notulen", "berita acara", "kebijakan publik", "layanan publik",
            "kesehatan", "lingkungan", "bumdes", "musrenbang",
        ),
    ),
    (
        "crimson_editorial",
        (
            "audit", "investigasi", "kajian kritis", "evaluasi", "opini",
            "editorial", "esai", "essay", "whitepaper", "white paper",
            "studi kasus", "analisis risiko", "mitigasi risiko", "hukum",
            "regulasi", "putusan", "kontrak", "perjanjian", "telaah",
        ),
    ),
    (
        "royal_plum",
        (
            "branding", "pemasaran", "marketing", "kampanye", "konten",
            "media sosial", "acara", "event", "pelatihan", "workshop",
            "seminar", "webinar", "profil perusahaan", "company profile",
            "pitch deck", "desain", "kreatif", "portofolio", "brosur",
        ),
    ),
    (
        "executive_navy",
        (
            "laporan keuangan", "anggaran", "rab", "bisnis", "investasi",
            "proyeksi", "proposal usaha", "rencana kerja", "rkap",
            "manajemen", "kpi", "evaluasi kinerja", "ringkasan eksekutif",
            "executive summary", "surat resmi", "surat penawaran", "invoice",
            "laporan bulanan", "laporan tahunan", "strategi",
        ),
    ),
)


def rank_document_templates(
    title: str = "",
    body_text: str = "",
    prompt_text: str = "",
) -> list[str]:
    """Urutkan key template terbaik berdasarkan bobot topik judul, prompt, dan isi."""
    title_low = str(title or "").lower()
    prompt_low = str(prompt_text or "").lower()
    body_low = str(body_text or "")[:1800].lower()

    scores: dict[str, int] = {tpl_key: 0 for tpl_key, _ in _TOPIC_TEMPLATE_RULES}
    for tpl_key, keywords in _TOPIC_TEMPLATE_RULES:
        score = 0
        for kw in keywords:
            pat = rf"\b{re.escape(kw)}\b"
            if title_low and re.search(pat, title_low):
                score += 4
            if prompt_low and re.search(pat, prompt_low):
                score += 3
            if body_low and re.search(pat, body_low):
                score += 1
        scores[tpl_key] = score

    default_order = [
        "executive_navy",
        "academic_classic",
        "tech_cyan",
        "emerald_modern",
        "crimson_editorial",
        "royal_plum",
    ]
    ranked = sorted(
        default_order,
        key=lambda k: (-scores.get(k, 0), default_order.index(k)),
    )
    return ranked


def classify_document_topic(
    title: str = "",
    body_text: str = "",
    prompt_text: str = "",
) -> str:
    """Kembalikan key preset template paling sesuai untuk topik dokumen."""
    ranked = rank_document_templates(
        title=title,
        body_text=body_text,
        prompt_text=prompt_text,
    )
    return ranked[0] if ranked else "executive_navy"
