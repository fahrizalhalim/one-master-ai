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
    "bagian yang perlu diperhatikan", "hal yang perlu diperhatikan", "poin yang perlu diperhatikan",
    "pola yang teridentifikasi", "rekomendasi tindak lanjut", "rekomendasi tindak lanjut untuk dosen",
    "rekomendasi perbaikan", "temuan utama", "temuan penting", "catatan evaluasi",
    "catatan pemeriksaan", "ringkasan umum", "analisis awal", "hasil awal",
}
_GEN_S_PREFIXES = (
    "ringkasan ", "detail per ", "detail pembahasan", "saran pemilihan",
    "langkah berikutnya", "langkah selanjutnya", "catatan ", "tabel ",
    "bagian yang perlu ", "hal yang perlu ", "pola yang teridentifikasi",
    "rekomendasi tindak lanjut",
)
_GEN_C = {"new chat", "chat baru", "percakapan baru", "obrolan baru", "telegram chat", "untitled"}
_FILL_RE = re.compile(
    r"^(?:tentu(?:nya)?|baik(?:lah)?|siap|oke|ok|halo|hai|selamat\s+\w+|"
    r"terima\s+kasih|dengan\s+senang\s+hati|mohon\s+maaf|maaf|"
    r"sure|certainly|of\s+course|here(?:'s|\s+is))\b[,!.\s\-]*", re.I,
)
_INTRO_RE = re.compile(r"^(?:berikut(?:\s+ini)?|di\s+bawah\s+ini|ini)\s+(?:adalah|merupakan)?\s*", re.I)


_GENERIC_LEAD_PHRASES = tuple(sorted(
    {pref.strip() for pref in _GEN_S_PREFIXES} | {
        "ringkasan eksekutif", "executive summary", "rangkuman eksekutif",
        "ikhtisar eksekutif", "ringkasan cepat", "ringkasan singkat",
        "ringkasan umum", "ringkasan", "rangkuman",
    },
    key=len,
    reverse=True,
))


def _is_generic_section(t: str) -> bool:
    lo = re.sub(r"\s+", " ", str(t or "").strip().lower()).strip(" -_.,;:")
    if not lo:
        return True
    if lo in _GEN_S or lo in _GEN_W or lo in _GEN_P:
        return True
    return any(lo.startswith(pref) for pref in _GEN_S_PREFIXES)


def _strip_generic_leading(t: str) -> str:
    """Buang frasa generik di awal judul (mis. 'Ringkasan Eksekutif ') berulang."""
    s = re.sub(r"\s+", " ", str(t or "").strip().lower()).strip(" -_.,;:")
    changed = True
    while s and changed:
        changed = False
        for phrase in _GENERIC_LEAD_PHRASES:
            if s == phrase:
                return ""
            if s.startswith(phrase + " "):
                s = s[len(phrase):].strip(" -_.,;:")
                changed = True
                break
    return s


def _has_specific_subject(t: str) -> bool:
    """True bila judul berawalan generik masih menyisakan subjek spesifik,
    mis. 'Ringkasan Eksekutif Laporan Kegiatan Program MENTARI-7391'."""
    rest = _strip_generic_leading(t)
    if not rest or _is_generic_section(rest):
        return False
    tokens = [
        w for w in re.findall(r"[a-z0-9]+", rest)
        if len(w) >= 3 and w not in _GEN_W and w not in _GEN_S
    ]
    return bool(tokens)


def _is_acceptable_title(t: str) -> bool:
    return bool(t) and (not _is_generic_section(t) or _has_specific_subject(t))


def is_generic_title(t):
    if not t or not t.strip():
        return True
    lo = t.strip().lower()
    nm = re.sub(r"[\s_\-]+", " ", lo).strip()
    if lo in _GEN_W or nm in _GEN_W or nm in _GEN_P or nm in _GEN_S:
        return True
    if any(nm.startswith(pref.strip() + " ") for pref in _GEN_S_PREFIXES):
        return not _has_specific_subject(nm)
    return False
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
        if code or not s or s.startswith("<!--") or s.startswith("|") or s.startswith(">") or re.fullmatch(r"\[.*\]", s) or re.fullmatch(r"[-_=*─━]{3,}", s) or re.match(r"^https?://\S+$", s, re.I):
            continue
        lines.append(s)
        if len(lines) >= 25:
            break
    for s in lines[:15]:
        m = re.match(r"^[#>*_\-\s]*(?:judul|title|topik|tema)\s*[:\-]\s*(.+)$", s, re.I)
        if m:
            c = sanitize_title(m.group(1))
            if len(c) >= 3 and _is_acceptable_title(c):
                return c
    # Surat resmi tidak ber-H1: subjek ada di baris metadata Perihal/Hal.
    for s in lines[:25]:
        m = re.match(r"^(?:perihal|hal|subjek|subject)\s*[:\-]\s*(.+)$", s, re.I)
        if m:
            c = sanitize_title(m.group(1))
            if len(c) >= 3 and _is_acceptable_title(c):
                return c if re.match(r"^surat\b", c, re.I) else f"Surat {c}"
    fb = None
    for s in lines[:20]:
        m = re.match(r"^(#{1,3})\s+(.+)$", s)
        if not m:
            continue
        c = sanitize_title(m.group(2))
        if len(c) >= 3 and _is_acceptable_title(c):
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
            inner = mb.group(1).strip()
            if re.match(r"^[a-zA-Z][.)]\s+", inner):
                continue
            c = sanitize_title(inner)
            if len(c) >= 4 and _is_acceptable_title(c):
                return c
        p = sanitize_title(s)
        al = [ch for ch in p if ch.isalpha()]
        if len(al) >= 6 and len(p) <= 80 and sum(ch.isupper() for ch in al) / len(al) >= 0.85 and _is_acceptable_title(p):
            return p.title()
    intro = None
    for s in lines[:10]:
        if re.match(r"^(?:[-*•]|[a-zA-Z][.)])\s+", s) or "|" in s:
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
        if len(c) < 4 or not _is_acceptable_title(c):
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


_TITLE_ACRONYMS = {
    "AI", "UMMU", "TI", "PDF", "DOCX", "XLSX", "PPTX", "SQL", "API", "OBE",
    "RPS", "RPP", "UAT", "ERD", "UML", "NLP", "UI", "UX", "IOT", "S1", "S2",
    "D4", "BAB", "IEEE", "APA", "DOI", "PRD", "SOP", "KPI", "RAB", "BKD",
    "UTS", "UAS", "SK", "CV", "HTML", "CSS", "VPS",
}
_LOWER_ID_WORDS = {"dan", "di", "ke", "dari", "pada", "untuk", "yang", "atau", "dengan", "tanpa", "dalam"}
_DOC_EXT_RE = r"(?:docx|doc|pdf|xlsx|xls|pptx|ppt|txt|md)"


def _smart_title_case(phrase: str) -> str:
    words = []
    for idx, w in enumerate(phrase.split()):
        core = w.strip(".,;:()\"'")
        up = core.upper()
        lo = core.lower()
        if up in _TITLE_ACRONYMS:
            words.append(w.replace(core, up))
        elif idx > 0 and lo in _LOWER_ID_WORDS:
            words.append(w.replace(core, lo))
        elif w.isupper() and 2 <= len(core) <= 5:
            words.append(w)
        else:
            words.append(w[:1].upper() + w[1:].lower() if core == w else w)
    return " ".join(words)


def _has_explicit_content_title(body: str) -> str | None:
    if not body or not body.strip():
        return None
    code, lines = False, []
    for raw in body.splitlines():
        s = raw.strip()
        if s.startswith("```"):
            code = not code
            continue
        if code or not s or s.startswith("<!--") or s.startswith("|") or s.startswith(">") or re.fullmatch(r"\[.*\]", s) or re.fullmatch(r"[-_=*─━]{3,}", s):
            continue
        lines.append(s)
        if len(lines) >= 25:
            break
    for s in lines[:15]:
        m = re.match(r"^[#>*_\-\s]*(?:judul|title|topik|tema)\s*[:\-]\s*(.+)$", s, re.I)
        if m:
            c = sanitize_title(m.group(1))
            if len(c) >= 3 and _is_acceptable_title(c):
                return c
    for s in lines[:25]:
        m = re.match(r"^(?:perihal|hal|subjek|subject)\s*[:\-]\s*(.+)$", s, re.I)
        if m:
            c = sanitize_title(m.group(1))
            if len(c) >= 3 and _is_acceptable_title(c):
                return c if re.match(r"^surat\b", c, re.I) else f"Surat {c}"
    for s in lines[:15]:
        m = re.match(r"^#\s+(.+)$", s)
        if m:
            c = sanitize_title(m.group(1))
            if len(c) >= 3 and _is_acceptable_title(c):
                return c
    return None


def _extract_source_filename(body_text: str, db=None, conversation_id=None) -> str | None:
    def _clean_fn(raw_fn: str) -> str | None:
        base = re.sub(rf"\.{_DOC_EXT_RE}$", "", str(raw_fn or "").strip(), flags=re.I)
        base = sanitize_title(base, max_len=55)
        if len(base) < 4 or base.lower() in {"file", "dokumen", "berkas", "dokumen ai", "laporan", "naskah"}:
            return None
        return base

    head = str(body_text or "")[:1400]
    m_body = re.search(
        rf'(?:["“\'`]|(?:\*\*))([A-Za-z0-9][^"\”\'`\n*]{{2,95}}\.{_DOC_EXT_RE})(?:\*\*|["”\'`])',
        head,
        flags=re.I,
    )
    if m_body:
        cleaned = _clean_fn(m_body.group(1))
        if cleaned:
            return cleaned

    if db is not None and conversation_id:
        try:
            from app.models.conversation import Message
            recent = (
                db.query(Message)
                .filter(Message.conversation_id == conversation_id)
                .order_by(Message.created_at.desc())
                .limit(12)
                .all()
            )
            for msg in recent:
                raw = str(getattr(msg, "content", "") or "")
                for pat in (
                    rf"File berhasil diunggah:\s*\**([^\n*]+?\.{_DOC_EXT_RE})\**",
                    rf"(?:^|\n)Nama:\s*([^\n]+?\.{_DOC_EXT_RE})\s*(?:\n|$)",
                ):
                    mm = re.search(pat, raw, flags=re.I)
                    if mm:
                        cleaned = _clean_fn(mm.group(1))
                        if cleaned:
                            return cleaned
        except Exception:
            pass
    return None


def _clean_task_phrase(raw_prompt: str, source_filename: str | None = None) -> str | None:
    s = str(raw_prompt or "").strip()
    if not s:
        return None
    s = re.split(r"\n+\s*INSTRUKSI\s+WAJIB\b", s, maxsplit=1, flags=re.I)[0].strip()
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"^(?:tolong|mohon|coba|bantu|silakan)\s+", "", s, flags=re.I)
    if source_filename:
        s = re.sub(re.escape(source_filename) + rf"(?:\.{_DOC_EXT_RE})?", " ", s, flags=re.I)
    s = re.sub(rf"['\"“”][^'\"“”]+\.{_DOC_EXT_RE}['\"“”]", " ", s, flags=re.I)
    s = re.sub(r"\s+menggunakan\s+(?:template|pedoman)\b.*$", "", s, flags=re.I)
    s = re.sub(r"\s+sesuai\s+(?:struktur|template|pedoman)\b.*$", "", s, flags=re.I)
    s = re.sub(r"\s+(?:pada|di|dalam|terhadap|dari\s+materi)\s+(?:naskah|dokumen|file|berkas)\s+ini\b.*$", "", s, flags=re.I)
    s = re.sub(r"\s+(?:naskah|dokumen|file|berkas)\s+ini\b", "", s, flags=re.I)
    s = re.sub(r"\s+(?:ke|dalam|menjadi|jadi)?\s*(?:format|bentuk)?\s*(?:file|berkas)?\s*(?:pdf|docx|word|doc|xlsx|excel|xls|pptx|ppt|powerpoint|markdown|md|txt)\s*$", "", s, flags=re.I)
    s = re.sub(r"\s*:\s*\(\d+\).*$", "", s)
    s = sanitize_title(s, max_len=55)
    if len(s) < 5 or _is_generic_command_title(s) or is_generic_title(s) or not _is_acceptable_title(s):
        return None
    titled = _smart_title_case(s)
    return None if (not _is_acceptable_title(titled) or is_generic_title(titled)) else titled


def _extract_contextual_task_and_file_title(body_text: str, db=None, conversation_id=None, pure_export_checker=None) -> str | None:
    src_name = _extract_source_filename(body_text, db=db, conversation_id=conversation_id)
    task_phrase = None
    if db is not None and conversation_id:
        try:
            from app.models.conversation import Message
            user_msgs = (
                db.query(Message)
                .filter(Message.conversation_id == conversation_id, Message.role == "user")
                .order_by(Message.created_at.desc())
                .limit(8)
                .all()
            )
            for msg in user_msgs:
                raw = str(getattr(msg, "content", "") or "").strip()
                if not raw or (pure_export_checker and pure_export_checker(raw)) or _is_generic_command_title(raw):
                    continue
                head = re.split(r"\n+\s*INSTRUKSI\s+WAJIB\b", raw, maxsplit=1, flags=re.I)[0].strip()
                if is_revision_command(head) and not re.search(r"\b(revisi dan perbaiki|review lengkap|deteksi indikasi|periksa kesesuaian)\b", head, flags=re.I):
                    continue
                cand = _clean_task_phrase(raw, source_filename=src_name)
                if cand:
                    task_phrase = cand
                    break
        except Exception:
            pass

    if task_phrase and src_name:
        if src_name.lower() in task_phrase.lower():
            return sanitize_title(task_phrase, max_len=85)
        if task_phrase.lower() in src_name.lower():
            return sanitize_title(src_name, max_len=85)
        combined = f"{task_phrase} - {src_name}"
        if len(combined) > 85:
            max_task = max(18, 85 - 3 - len(src_name))
            cut = task_phrase[:max_task]
            task_phrase = (cut.rsplit(" ", 1)[0] if " " in cut else cut).strip(" -_.,;:")
            combined = f"{task_phrase} - {src_name}" if task_phrase else src_name
        return sanitize_title(combined, max_len=85)
    if src_name:
        return sanitize_title(src_name, max_len=85)
    return None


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
            if cand and _is_acceptable_title(cand):
                return cand
    except Exception:
        pass
    return None


def resolve_document_title(current_title, body_text, db=None, conversation_id=None, pure_export_checker=None, conv_model=None, prefer_content=False):
    current_title = _strip_format_and_template_phrases(current_title)
    if isinstance(current_title, str) and (_is_generic_command_title(current_title) or is_generic_title(current_title)):
        current_title = ""
    if isinstance(body_text, str) and _is_generic_command_title(body_text):
        body_text = ""
    for val_name in ("db", "conversation_id", "pure_export_checker", "conv_model", "prefer_content"):
        if isinstance(locals()[val_name], str) and _is_generic_command_title(locals()[val_name]):
            locals()[val_name] = ""
    if prefer_content:
        exp = _has_explicit_content_title(body_text)
        if exp and _is_acceptable_title(exp):
            return exp
        ctx = _extract_contextual_task_and_file_title(
            body_text,
            db=db,
            conversation_id=conversation_id,
            pure_export_checker=pure_export_checker,
        )
        if ctx and _is_acceptable_title(ctx):
            return ctx
        ex = extract_title_from_content(body_text)
        if ex and _is_acceptable_title(ex):
            return ex
    if current_title and not is_generic_title(current_title) and _is_acceptable_title(current_title):
        cl = sanitize_title(current_title)
        if cl and _is_acceptable_title(cl):
            return cl
    if not prefer_content:
        ctx = _extract_contextual_task_and_file_title(
            body_text,
            db=db,
            conversation_id=conversation_id,
            pure_export_checker=pure_export_checker,
        )
        if ctx and _is_acceptable_title(ctx):
            return ctx
        ex = extract_title_from_content(body_text)
        if ex and _is_acceptable_title(ex):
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
                if len(cc) >= 3 and cc.lower() not in _GEN_C and not is_generic_title(cc) and _is_acceptable_title(cc) and not pu:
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
            and _is_acceptable_title(cleaned)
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
    if len(clean) < 5 or is_generic_title(clean) or not _is_acceptable_title(clean):
        return None
    words = [w if (w.isupper() and 2 <= len(w) <= 6) else w.capitalize() for w in clean.split()]
    titled = " ".join(words)
    return None if (is_generic_title(titled) or not _is_acceptable_title(titled)) else titled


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
