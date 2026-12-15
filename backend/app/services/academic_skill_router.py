"""Router kontekstual untuk 6 skill spesialis ONE MASTER AI."""

from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any

SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills"
_SKILL_CACHE: dict[str, tuple[float, str]] = {}

SKILL_REGISTRY: list[dict[str, Any]] = [
    {
        "file": "tri-dharma-perguruan-tinggi.md",
        "command": "dosen",
        "title": "Tri Dharma Perguruan Tinggi (Dosen & Prodi)",
        "summary": "BKD/SISTER, RPS OBE, Taksonomi Bloom C1–C6, hibah BIMA, pengabdian, kenaikan jabatan Lektor–Profesor, serdos, & akreditasi.",
        "example": "Susun RPS OBE dan kisi-kisi taksonomi Bloom mata kuliah Sistem Basis Data",
        "pattern": re.compile(
            r"\b("
            r"tri\s*dharma|tridharma|bkd|rps|obe|cpl|cpmk|sub-?cpmk|ppepp|"
            r"bima|hibah|pdp|ptm|pdd|pmdsu|pkpt|pengabdian|jabatan\s+akademik|"
            r"lektor|guru\s+besar|profesor|serdos|sertifikasi\s+dosen|akreditasi\s+prodi|"
            r"akreditasi\s+pt|lam\s*infokom|ban-?pt|sister|pddikti|taksonomi\s+bloom|"
            r"rubrik\s+penilaian|kisi-?kisi|jurnal\s+predator|sinta|inpassing|"
            r"permendiktisaintek|kepmendiktisaintek|dosen\s+pengampu|rencana\s+pembelajaran"
            r")\b",
            flags=re.IGNORECASE,
        ),
    },
    {
        "file": "pendamping-mahasiswa.md",
        "command": "mahasiswa",
        "title": "Pendamping Akademik Mahasiswa (D4/S1)",
        "summary": "KRS, teknik belajar, etika GenAI, proposal, skripsi, sidang, PKM, magang, serta artefak RPL (SKPL, ERD, UML, Black-Box/UAT).",
        "example": "Periksa konsistensi rumusan masalah, ERD, dan pengujian Black-Box proposal skripsi saya",
        "pattern": re.compile(
            r"\b("
            r"krs|mahasiswa|skripsi|tugas\s+akhir|proposal|sempro|seminar\s+proposal|"
            r"seminar\s+hasil|sidang|revisi\s+sidang|pkm|pimnas|simbelmawa|magang|"
            r"pkl|mbkm|kkn|beasiswa|kip\s+kuliah|skpi|makalah|praktikum|feynman|"
            r"skpl|srs|black-?box|uat|normalisasi|erd|kajian\s+pustaka|rumusan\s+masalah|"
            r"tinjauan\s+pustaka|bimbingan"
            r")\b",
            flags=re.IGNORECASE,
        ),
    },
    {
        "file": "manajemen-jasa-konstruksi.md",
        "command": "konstruksi",
        "title": "Tata Kelola Perusahaan Jasa Konstruksi",
        "summary": "Tata kelola PT vs CV, KBLI 41/42/43/71, SBU & SKK jenjang KKNI 1–9, tender SPSE, CCO/addendum, Kurva-S, SMKK/RKK, & PPh Final.",
        "example": "Analisis risiko kontrak kerja konstruksi, pengajuan CCO, dan syarat SBU/SKK KBLI 41011",
        "pattern": re.compile(
            r"\b("
            r"klasifikasi\s+(?:sbu|skk|usaha|konstruksi)|subklasifikasi|sub-?bidang\s+konstruksi|"
            r"jenjang\s+kkni|jenjang\s+[1-9]|ahli\s+muda|ahli\s+madya|ahli\s+utama|"
            r"teknisi\s*/?\s*analis|permen\s*pu\s*6\s*/\s*2025|kepdirjen\s+bina\s+konstruksi|"
            r"sijk|konversi\s+sbu|jasa\s+konstruksi|kontraktor|konsultan\s+konstruksi|sbu|"
            r"skk\s+konstruksi|lpjk|pjtbu|pjskbu|kbli\s*4[123]|kbli\s*7110[12]|pb-?umku|"
            r"sisa\s+kemampuan\s+paket|harga\s+timpang|pinjam\s+bendera|kso|"
            r"kerja\s+sama\s+operasi|kontrak\s+kerja\s+konstruksi|contract\s+change\s+order|"
            r"cco|addendum\s+kontrak|adendum\s+kontrak|extension\s+of\s+time|pho|fho|"
            r"serah\s+terima\s+pertama|serah\s+terima\s+akhir|kurva-?s|mc-?0|mc-?100|"
            r"smkk|rkk|ibprp|ahli\s+k3\s+konstruksi|jaminan\s+penawaran|jaminan\s+pelaksanaan|"
            r"jaminan\s+uang\s+muka|jaminan\s+pemeliharaan|pph\s+final\s+(?:pasal\s+4\s+ayat\s*\(?2\)?\s+)?(?:jasa\s+)?konstruksi|"
            r"pp\s*9\s*/\s*2022|badan\s+usaha\s+konstruksi|cv\s+konstruksi|pt\s+konstruksi|"
            r"sekutu\s+komplementer|sekutu\s+komanditer|daftar\s+hitam"
            r")\b",
            flags=re.IGNORECASE,
        ),
    },
    {
        "file": "asosiasi-jasa-konstruksi.md",
        "command": "asosiasi",
        "title": "Operasional Asosiasi Jasa Konstruksi",
        "summary": "Tata kelola asosiasi kontraktor & konsultan, akreditasi LPJK, verifikasi KTA, pra-SBU/LSBU, kegiatan PKB/SKPK, & advokasi billing rate.",
        "example": "Buatkan checklist verifikasi KTA, pra-SBU LSBU, dan pelaporan SKPK anggota asosiasi",
        "pattern": re.compile(
            r"\b("
            r"asosiasi\s+(?:jasa\s+)?konstruksi|asosiasi\s+kontraktor|asosiasi\s+konsultan|"
            r"asosiasi\s+badan\s+usaha|asosiasi\s+profesi|abujak|apjk|"
            r"kta\s+asosiasi|kartu\s+tanda\s+anggota|akreditasi\s+asosiasi|"
            r"lsbu|lsp\s+konstruksi|pkb\s+konstruksi|pengembangan\s+keprofesian\s+berkelanjutan|"
            r"skpk|forum\s+jasa\s+konstruksi|sekretariat\s+asosiasi|pengurus\s+asosiasi|"
            r"pegawai\s+asosiasi|musda|rapimda|munas|billing\s+rate|"
            r"remunerasi\s+(?:minimal\s+)?tenaga\s+ahli|dewan\s+etik\s+asosiasi|"
            r"majelis\s+kehormatan\s+asosiasi|inkindo|gapensi|perkindo|gapeksindo|aspeknas|gabpeknas"
            r")\b",
            flags=re.IGNORECASE,
        ),
    },
    {
        "file": "tata-kelola-ppk-pengadaan.md",
        "command": "ppk",
        "title": "Tata Kelola Pengadaan & Pejabat Pembuat Komitmen (PPK)",
        "summary": "Penyusunan KAK & kertas kerja HPS, reviu DPP bersama Pokja, evaluasi harga <80% HPS, pemberian kesempatan, & kesiapan audit BPK.",
        "example": "Susun kertas kerja reviu HPS dan checklist kelengkapan audit BPK untuk pembayaran termin proyek",
        "pattern": re.compile(
            r"\b("
            r"ppk|pejabat\s+pembuat\s+komitmen|pejabat\s+pengadaan|pokja\s+pemilihan|"
            r"dokumen\s+persiapan\s+pengadaan|kertas\s+kerja\s+hps|penyusunan\s+hps|"
            r"kerangka\s+acuan\s+kerja|kak\s+pengadaan|pemberian\s+kesempatan|"
            r"audit\s+bpk|audit\s+inspektorat|temuan\s+bpk|kelebihan\s+bayar|"
            r"pemecahan\s+paket|spmk|surat\s+perintah\s+mulai\s+kerja|perpres\s*46\s*/\s*2025|"
            r"perpres\s*16\s*/\s*2018|perpres\s*12\s*/\s*2021|lkpp|spse|lpse|e-?katalog"
            r")\b",
            flags=re.IGNORECASE,
        ),
    },
    {
        "file": "manajemen-keuangan-umkm.md",
        "command": "umkm",
        "title": "Manajemen Keuangan, Pajak, & Hukum UMKM",
        "summary": "Perizinan OSS-RBA/NIB, pembukuan SAK EMKM, kalkulator HPP & BEP, PPh Final UMKM 0,5%, PKP PPN, perjanjian mitra, & proposal KUR.",
        "example": "Buatkan templat laporan laba rugi, arus kas, dan perhitungan HPP serta PPh Final UMKM 0,5%",
        "pattern": re.compile(
            r"\b("
            r"umkm|usaha\s+mikro|usaha\s+kecil|usaha\s+menengah|koperasi|pt\s+perorangan|"
            r"sak\s+emkm|pembukuan\s+umkm|arus\s+kas\s+usaha|laba\s+rugi\s+usaha|"
            r"harga\s+pokok\s+penjualan|hpp\s+produk|break\s+even\s+point|titik\s+impas|"
            r"pph\s+final\s+umkm|pph\s+0[.,]5\s*%|pp\s*55\s*/\s*2022|omzet\s+500\s+juta|"
            r"pengusaha\s+kena\s+pajak|pkp|kur|kredit\s+usaha\s+rakyat|pirt|spp-?irt|"
            r"sertifikat\s+halal|izin\s+edar\s+bpom|oss-?rba|nib\s+usaha|perjanjian\s+kerja\s+sama\s+mitra"
            r")\b",
            flags=re.IGNORECASE,
        ),
    },
]

_FOLLOWUP_CUE = re.compile(
    r"\b("
    r"ini|tersebut|tadi|sebelumnya|lanjut(?:kan)?|revisi|perbaiki|ubah|sesuaikan|"
    r"pasal|klausul|dokumen|file|berkas|lampiran|tabel(?:nya)?|matriks(?:nya)?|"
    r"ekspor|buatkan|susun|ringkas|ulas|review|cek|periksa"
    r")\b",
    flags=re.IGNORECASE,
)

_UMKM_EXCLUSIVE = re.compile(
    r"\b(umkm|sak\s+emkm|kur|pirt|spp-?irt|sertifikat\s+halal|bpom|warung|toko|omzet\s+500\s+juta|pph\s+0[.,]5\s*%)\b",
    flags=re.IGNORECASE,
)

# Tri Dharma (registry) memuat ulang materi pengajaran harian yang sudah
# ditangani lapis-1 (dosen.md/rps_obe.md). Untuk permintaan pengajaran
# harian murni tanpa muatan karier dosen, tri-dharma tidak dimuat agar
# prompt hemat dan tidak dobel.
_TRI_CAREER_RE = re.compile(
    r"\b(bkd|hibah|bima|akreditasi|serdos|jabatan|angka\s*kredit|lektor|profesor|"
    r"pengabdian|sister|tri\s*dharma|tridharma|penelitian|publikasi|penjaminan\s*mutu)\b",
    flags=re.IGNORECASE,
)
_DAILY_TEACH_RE = re.compile(
    r"\b(rps|obe|cpl|cpmk|sub-?cpmk|rubrik|kisi-?kisi|soal|bahan\s*ajar|perkuliahan|silabus)\b",
    flags=re.IGNORECASE,
)


def _suppress_daily_teaching_tridharma(scores: dict, haystack: str) -> None:
    if (
        "tri-dharma-perguruan-tinggi.md" in scores
        and _DAILY_TEACH_RE.search(haystack)
        and not _TRI_CAREER_RE.search(haystack)
    ):
        del scores["tri-dharma-perguruan-tinggi.md"]


def _load_skill_body(filename: str) -> str:
    path = SKILLS_DIR / filename
    if not path.is_file():
        return ""
    mtime = path.stat().st_mtime
    cached = _SKILL_CACHE.get(filename)
    if cached and cached[0] == mtime:
        return cached[1]
    raw = path.read_text(encoding="utf-8")
    body = re.sub(r"^---\s*\n.*?\n---\s*\n", "", raw, count=1, flags=re.DOTALL).strip()
    _SKILL_CACHE[filename] = (mtime, body)
    return body


def _extract_recent_user_history(history: list[Any] | None, limit: int = 2) -> str:
    if not history:
        return ""
    user_msgs: list[str] = []
    for item in reversed(history):
        if isinstance(item, dict):
            role = str(item.get("role") or "")
            content = str(item.get("content") or "")
        else:
            role = str(getattr(item, "role", "") or "")
            content = str(getattr(item, "content", "") or "")
        if role == "user" and content.strip():
            user_msgs.append(content.strip()[:400])
            if len(user_msgs) >= limit:
                break
    return " ".join(reversed(user_msgs))


def resolve_skill_context(
    message: str,
    filename: str = "",
    history: list[Any] | None = None,
    *,
    organization: str = "",
    profession: str = "",
    persona_block: str = "",
    file_text: str = "",
) -> tuple[str, list[str]]:
    """Cocokkan skill dari pesan, nama file lampiran, dan riwayat singkat; kembalikan (blok_instruksi, daftar_label)."""
    cur_text = str(message or "").strip()
    file_text = re.sub(r"[_\-.]+", " ", str(filename or "")).strip()
    if not cur_text and not file_text:
        return "", []

    primary_haystack = f"{cur_text} {file_text}".strip()
    scores: dict[str, int] = {}

    for spec in SKILL_REGISTRY:
        hits = len(spec["pattern"].findall(primary_haystack))
        if hits > 0:
            scores[spec["file"]] = hits * 2

    # Hanya gunakan riwayat 2 giliran terakhir jika pesan saat ini belum memicu skill baru
    # dan berbentuk perintah tindak lanjut singkat yang merujuk konteks sebelumnya.
    if not scores and len(cur_text) <= 140 and _FOLLOWUP_CUE.search(cur_text):
        hist_text = _extract_recent_user_history(history, limit=2)
        if hist_text:
            for spec in SKILL_REGISTRY:
                hits = len(spec["pattern"].findall(hist_text))
                if hits > 0:
                    scores[spec["file"]] = hits

    if not scores:
        return "", []

    # Resolusi tumpang tindih UMKM vs Jasa Konstruksi
    if (
        "manajemen-jasa-konstruksi.md" in scores
        and "manajemen-keuangan-umkm.md" in scores
        and not _UMKM_EXCLUSIVE.search(primary_haystack)
    ):
        del scores["manajemen-keuangan-umkm.md"]

    _suppress_daily_teaching_tridharma(scores, primary_haystack)

    ranked_files = sorted(scores.keys(), key=lambda f: scores[f], reverse=True)[:2]
    meta_by_file = {s["file"]: s for s in SKILL_REGISTRY}

    sections: list[str] = []
    labels: list[str] = []
    for fname in ranked_files:
        body = _load_skill_body(fname)
        if body:
            sections.append(body)
            labels.append(meta_by_file[fname]["title"])

    from app.services.thesis_template_policy import (
        build_thesis_template_policy_block,
        is_thesis_related_context,
    )
    if "pendamping-mahasiswa.md" in ranked_files or is_thesis_related_context(primary_haystack, filename):
        sections.append(
            build_thesis_template_policy_block(
                organization=organization,
                profession=profession,
                persona_block=persona_block,
                user_message=cur_text,
                filename=filename,
                file_text=file_text,
            )
        )

    if not sections:
        return "", []

    conflict_note = ""
    if len(sections) > 1:
        conflict_note = (
            "CATATAN KOORDINASI MULTI-SKILL: Terdapat dua domain aktif ("
            + " & ".join(labels)
            + "). Pisahkan sudut pandang dan kewenangan masing-masing peran secara jelas agar tidak tumpang tindih.\n\n"
        )

    joined = "\n\n---\n\n".join(sections)
    block = (
        "[PANDUAN SKILL SPESIALIS AKTIF — IKUTI ATURAN KERJA & REGULASI BERIKUT]\n"
        f"{conflict_note}{joined}\n"
        "[AKHIR PANDUAN SKILL SPESIALIS]"
    )
    return block, labels


def match_academic_skills(
    message: str,
    filename: str = "",
    history: list[Any] | None = None,
) -> list[str]:
    """Kembalikan daftar nama file skill yang cocok."""
    cur_text = str(message or "").strip()
    file_text = re.sub(r"[_\-.]+", " ", str(filename or "")).strip()
    primary_haystack = f"{cur_text} {file_text}".strip()
    scores: dict[str, int] = {}
    for spec in SKILL_REGISTRY:
        hits = len(spec["pattern"].findall(primary_haystack))
        if hits > 0:
            scores[spec["file"]] = hits * 2
    if not scores and len(cur_text) <= 140 and _FOLLOWUP_CUE.search(cur_text):
        hist_text = _extract_recent_user_history(history, limit=2)
        if hist_text:
            for spec in SKILL_REGISTRY:
                hits = len(spec["pattern"].findall(hist_text))
                if hits > 0:
                    scores[spec["file"]] = hits
    if (
        "manajemen-jasa-konstruksi.md" in scores
        and "manajemen-keuangan-umkm.md" in scores
        and not _UMKM_EXCLUSIVE.search(primary_haystack)
    ):
        del scores["manajemen-keuangan-umkm.md"]
    _suppress_daily_teaching_tridharma(scores, primary_haystack)
    return sorted(scores.keys(), key=lambda f: scores[f], reverse=True)[:2]


def build_academic_skill_block(
    message: str,
    filename: str = "",
    history: list[Any] | None = None,
    *,
    organization: str = "",
    profession: str = "",
    persona_block: str = "",
    file_text: str = "",
) -> str:
    """Bangun blok instruksi skill aktif untuk disisipkan ke konteks LLM."""
    block, _ = resolve_skill_context(
        message,
        filename=filename,
        history=history,
        organization=organization,
        profession=profession,
        persona_block=persona_block,
        file_text=file_text,
    )
    return block


_LAYER1_HIGHLIGHTS = [
    (
        "Mahasiswa: Belajar, Tugas Kuliah & Bimbingan Skripsi",
        "Memahami materi, mode tutor interaktif, makalah/esai/praktikum, sitasi, pra-cek Turnitin, reviewer proposal & skripsi, persiapan sidang.",
    ),
    (
        "Dosen: Pengajaran, RPS OBE, BKD/SISTER & Pengabdian",
        "Bahan ajar, soal & rubrik, RPS berbasis OBE (CPL–CPMK), pelaporan BKD, hibah & pengabdian, kebijakan AI di kelas.",
    ),
    (
        "Skripsi, Tesis & Disertasi",
        "Proposal, matriks penelitian, Bab I–VI, seminar proposal/hasil, sidang, dan template penulisan.",
    ),
    (
        "Karier, Beasiswa & Seleksi CPNS/PPPK",
        "CV & surat lamaran, motivation letter, LPDP/KIP Kuliah, rencana studi, simulasi wawancara, persiapan SKD/SKB.",
    ),
    (
        "ASN & Pemerintahan",
        "SKP & penilaian kinerja, disiplin, cuti, pangkat/golongan, jabatan fungsional, telaahan staf, SAKIP/LAKIP, tata kelola desa & APBDes, sekretariat & jadwal kedinasan.",
    ),
    (
        "Surat-Menyurat Resmi & Dokumen Kedinasan",
        "Surat dinas, nota dinas, surat tugas/kuasa/keterangan, berita acara sesuai tata naskah resmi.",
    ),
    (
        "Penelitian, Statistik & Publikasi",
        "Desain penelitian, analisis data (SPSS/R/Python), validitas–reliabilitas, IMRaD, SINTA/Scopus, jawab reviewer.",
    ),
    (
        "Akreditasi & Penjaminan Mutu",
        "LED/LKPS, SPMI–AMI–PPEPP, pemetaan CPL kurikulum OBE, BAN-PT/LAM.",
    ),
    (
        "Manajemen Proyek & Risiko",
        "KAK/TOR, WBS, Gantt & jalur kritis, kurva S, RAB, risk register, earned value, laporan progres.",
    ),
]


def format_available_skills_text(is_html: bool = False) -> str:
    """Bangun katalog daftar skill spesialis untuk perintah /skill."""
    if is_html:
        lines = [
            "🧭 <b>KATALOG SKILL SPESIALIS ONE MASTER AI</b>",
            "<i>Otomatis aktif saat Anda mengirim pertanyaan atau melampirkan dokumen terkait topik berikut:</i>",
            "",
        ]
        for idx, spec in enumerate(SKILL_REGISTRY, start=1):
            title = html.escape(spec["title"])
            summary = html.escape(spec["summary"])
            ex = html.escape(spec["example"])
            lines.append(
                f"<b>{idx}. {title}</b>\n"
                f"   • Fokus: {summary}\n"
                f"   • Contoh: <code>{ex}</code>\n"
            )
        lines.append("<b>SKILL OTOMATIS LAINNYA (lapis topik)</b>")
        for title, summary in _LAYER1_HIGHLIGHTS:
            lines.append(
                f"<b>• {html.escape(title)}</b> — {html.escape(summary)}\n"
            )
        lines.append("💡 <i>Tips: Hasil analisis dapat langsung diekspor ke .docx, .xlsx, .pdf, atau .pptx.</i>")
        return "\n".join(lines).strip()

    lines = [
        "🧭 **KATALOG SKILL SPESIALIS ONE MASTER AI**",
        "_Otomatis aktif saat Anda mengirim pertanyaan atau melampirkan dokumen pada topik berikut:_",
        "",
    ]
    for idx, spec in enumerate(SKILL_REGISTRY, start=1):
        lines.append(
            f"**{idx}. {spec['title']}**\n"
            f"- **Fokus:** {spec['summary']}\n"
            f"- **Contoh:** `{spec['example']}`\n"
        )
        lines.append("**SKILL OTOMATIS LAINNYA (lapis topik)**")
        for title, summary in _LAYER1_HIGHLIGHTS:
            lines.append(f"- **{title}** — {summary}")
        lines.append("💡 _Tips: Hasil analisis dari setiap skill dapat langsung Anda minta dalam format `.docx`, `.xlsx`, `.pdf`, atau `.pptx`._")
    return "\n".join(lines).strip()
