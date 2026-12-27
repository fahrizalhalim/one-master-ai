"""Handler slash command, variasi template, & bahasa alami bergaya Telegram untuk Web Chat OM.AI."""
import re
import secrets
from typing import Any
from sqlalchemy.orm import Session
from app.models.automation import AutomationExecution, AutomationWorkflow, AutomationWorkflowAccess
from app.models.conversation import Conversation, Message
from app.models.subscription import TokenWallet
from app.models.user import User
from app.services.quota_service import daily_token_usage
from app.services import telegram_workspace_service as ws_tg
from app.services.template_registry import TEMPLATES, _normalize_key
from app.services.doc_reference_markers import (
    extract_doc_ref_markers,
    strip_doc_ref_markers,
)

TEMPLATE_CHOICES = [
    ("executive_navy", "Executive Navy (Korporat & Laporan)"),
    ("academic_classic", "Academic Classic (Akademik, RPS & Skripsi)"),
    ("emerald_modern", "Emerald Modern (Pemerintahan, Desa & SOP)"),
    ("crimson_editorial", "Crimson Editorial (Kajian Analitis & Audit)"),
    ("tech_cyan", "Tech Cyan (Teknis, SQL, API & Sistem)"),
    ("royal_plum", "Royal Plum (Presentasi, Pitch & Kreatif)"),
]

SLASH_HELP = (
    '📖 **PANDUAN PERINTAH CEPAT ONE MASTER AI**\n'
    '\n'
    'Berikut daftar 9 tombol perintah utama beserta fungsi dan contoh penggunaannya:\n'
    '\n'
    '1. **/help** — Menampilkan panduan seluruh tombol perintah cepat dan contoh penggunaannya.\n'
    '   • Contoh: `/help`\n'
    '\n'
    '2. **/prompt** — Membuka katalog 10 contoh prompt siap pakai sesuai profesi Anda (tersedia juga ide prompt automasi).\n'
    '   • Contoh: `/prompt` · `/prompt auto`\n'
    '\n'
    '3. **/template** — Memilih & menerapkan 6 variasi tata letak dokumen profesional (rata kiri-kanan) ke jawaban/dokumen terakhir (0 token).\n'
    '   • Contoh: `/template` · `/template eksekutif` · `/ekspor_ulang pdf`\n'
    '\n'
    '4. **/persona** — Mengatur peran, gaya bahasa, dan karakter AI agar konsisten di setiap percakapan.\n'
    '   • Contoh: `/persona` · `/persona Gunakan bahasa formal akademis dan ringkas`\n'
    '\n'
    '5. **/memori** — Melihat dan mengelola ingatan jangka panjang AI terkait preferensi atau konteks kerja Anda.\n'
    '   • Contoh: `/memori` · `/ingat Saya menyukai jawaban ringkas dalam bentuk poin`\n'
    '\n'
    '6. **/daftar_file** — Menampilkan seluruh file dan folder di workspace Anda untuk dibaca, dicari, atau diunduh.\n'
    '   • Contoh: `/daftar_file` · `/cari_file laporan` · `/baca ID_FILE` · `/unduh ID_FILE`\n'
    '\n'
    '7. **/rag** — Mengelola dokumen pengetahuan yang disematkan (Pin RAG) agar jawaban AI merujuk langsung ke isi dokumen Anda.\n'
    '   • Contoh: `/rag` · `/rag pin ID_FILE`\n'
    '\n'
    '8. **/automation** — Melihat daftar workflow automasi n8n, memasang blueprint 1-klik, dan memantau riwayat eksekusi.\n'
    '   • Contoh: `/automation` · `/blueprint` · `/automation_history`\n'
    '\n'
    '9. **/status** — Memeriksa paket aktif, sisa kuota token harian, saldo top-up, dan kapasitas penyimpanan akun Anda.\n'
    '   • Contoh: `/status` · `/storage`\n'
    '\n'
    '💡 *Tips: Perintah lanjutan seperti `/baca`, `/unduh`, `/folder`, `/buat_folder`, `/ingat`, `/blueprint`, dan `/ekspor_ulang` tetap aktif kapan saja dengan mengetikkannya langsung di kotak chat.*'
)


def _user_workflows(db: Session, user: User) -> list[AutomationWorkflow]:
    rows = db.query(AutomationWorkflow).filter(
        AutomationWorkflow.is_published.is_(True),
        AutomationWorkflow.is_active.is_(True),
        AutomationWorkflow.webhook_path.isnot(None),
    ).order_by(AutomationWorkflow.name.asc()).all()
    out = []
    for wf in rows:
        if str(getattr(wf, "created_by", "") or "") == str(user.id):
            out.append(wf)
        elif wf.access_mode == "selected":
            acc = db.query(AutomationWorkflowAccess).filter(
                AutomationWorkflowAccess.workflow_id == wf.id,
                AutomationWorkflowAccess.user_id == user.id,
                AutomationWorkflowAccess.is_allowed.is_(True),
            ).first()
            if acc:
                out.append(wf)
    return out


def extract_template_from_text(text: str) -> str | None:
    s = str(text or "")
    m = re.search(
        r"\b(?:pakai|dengan|menggunakan|tema|gaya|style|ubah\s+template|ganti\s+template|pilih\s+template)?\s*"
        r"(?:template|tema)\s*[:=]?\s*([a-z0-9_ -]{3,32})",
        s,
        flags=re.IGNORECASE,
    )
    if m:
        cand = re.split(r"\b(?:dalam|ke|format|ekstensi|untuk|dan|yang)\b", m.group(1), maxsplit=1, flags=re.I)[0].strip()
        norm = _normalize_key(cand)
        if norm:
            return norm
    for key in TEMPLATES:
        if key in s.lower() or key.replace("_", " ") in s.lower():
            return key
    return None


_EXPORT_NOTICE_MARKERS = (
    "belum ada jawaban atau dokumen",
    "belum ada jawaban final",
    "belum ada jawaban/dokumen",
    "jawaban terakhir anda masih berupa pertanyaan",
    "dokumen berhasil dibuat dalam format",
)


def _is_export_notice(text: str) -> bool:
    t = (text or "").strip().lower()
    return any(marker in t for marker in _EXPORT_NOTICE_MARKERS)


def _is_valid_export_source(text: str) -> bool:
    t = (text or "").strip()
    if len(t) < 120:
        return False
    tl = t.lower()
    if _is_export_notice(tl):
        return False
    bad = (
        "✅ dokumen berhasil dibuat",
        "tersimpan otomatis di menu",
        "daftar perintah chat om.ai",
        "daftar variasi template",
        "jvberi0",
        "base64 (plain text)",
    )
    return not any(b in tl for b in bad)


def _find_last_substantive_assistant_text(db: Session, user: User, conv_id: str | None) -> str | None:
    """Cari jawaban substantif terakhir HANYA di percakapan aktif (tanpa fallback lintas sesi)."""
    if not conv_id:
        return None
    msgs = (
        db.query(Message)
        .filter(Message.conversation_id == conv_id, Message.role == "assistant")
        .order_by(Message.created_at.desc())
        .limit(12)
        .all()
    )
    for m in msgs:
        cleaned = strip_doc_ref_markers(m.content or "").strip()
        if _is_valid_export_source(cleaned):
            return cleaned
    return None


def _find_latest_substantive_answer_other_conversations(
    db: Session,
    user: User,
    exclude_conv_id: str | None,
) -> tuple[str | None, str | None]:
    """Cari jawaban substantif terbaru milik pengguna di percakapan lain."""
    from app.models.conversation import Conversation

    msgs = (
        db.query(Message)
        .join(Conversation, Message.conversation_id == Conversation.id)
        .filter(
            Conversation.user_id == user.id,
            Message.role == "assistant",
        )
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(200)
        .all()
    )
    for m in msgs:
        if exclude_conv_id and m.conversation_id == exclude_conv_id:
            continue
        cleaned = strip_doc_ref_markers(m.content or "").strip()
        if _is_valid_export_source(cleaned):
            return cleaned, m.conversation_id
    return None, None


def _looks_like_short_clarification(text: str) -> bool:
    cleaned = strip_doc_ref_markers(text or "").strip()
    if not cleaned:
        return True
    if "?" in cleaned:
        return True
    if len(cleaned) < 30:
        return True
    if re.match(
        r"^\s*(?:mohon|silakan|tolong|harap|bolehkah|bisakah|apakah|data\s+apa|sebelum\s+saya)\b",
        cleaned,
        flags=re.IGNORECASE,
    ):
        return True
    return False


def _infer_last_used_format(db: Session, user: User, conv_id: str | None) -> str:
    if conv_id:
        msgs = (
            db.query(Message)
            .filter(Message.conversation_id == conv_id, Message.role == "assistant")
            .order_by(Message.created_at.desc())
            .limit(8)
            .all()
        )
        for m in msgs:
            mm = re.search(r"dalam format\s+([A-Z0-9]{2,5})\b", m.content or "")
            if mm:
                return mm.group(1).lower()
    try:
        from app.services.workspace_service import list_files
        files = list_files(str(user.id), limit=20)
        gen = [f for f in files if str(f.get("folder_path") or "").lower().startswith("hasil ai")]
        gen.sort(key=lambda x: float(x.get("modified_at") or 0.0), reverse=True)
        if gen:
            ext = str(gen[0].get("extension") or "").lstrip(".").lower()
            if ext:
                return ext
    except Exception:
        pass
    return "pdf"


def build_template_switch_actions(current_tpl: str | None = None) -> list[dict]:
    btns = []
    for key, label in TEMPLATE_CHOICES:
        if key == current_tpl:
            continue
        short = label.split("(")[0].strip()
        btns.append({
            "type": "command",
            "label": f"🎨 {short}",
            "value": f"buat ulang pakai template {key}",
        })
    return btns[:4]


def _toggle_rag_file_safe(user_id: str, file_id: str, filename: str = "") -> tuple[bool, str]:
    from app.services import knowledge_rag_service as krs

    if hasattr(krs, "toggle_rag_file"):
        try:
            res = krs.toggle_rag_file(user_id, file_id)
        except TypeError:
            res = krs.toggle_rag_file(user_id, file_id)
        if isinstance(res, tuple):
            return bool(res[0]), str(res[1])
        return True, str(res)

    pinned = krs.list_pinned_rag_files(user_id)
    pinned_ids = {str(x.get("id") or "") for x in pinned}
    if file_id in pinned_ids and hasattr(krs, "unpin_rag_file"):
        res_u = krs.unpin_rag_file(user_id, file_id)
        if isinstance(res_u, tuple):
            return bool(res_u[0]), str(res_u[1])
        return False, f"📌 Pin RAG dilepas untuk file {filename or file_id}."

    if hasattr(krs, "pin_rag_file"):
        try:
            res_p = krs.pin_rag_file(user_id, file_id)
        except TypeError:
            res_p = krs.pin_rag_file(user_id, file_id, filename)
        if isinstance(res_p, tuple):
            return bool(res_p[0]), str(res_p[1])
        return True, (
            f"📌 File {filename or file_id} berhasil di-pin ke Knowledge Base RAG."
            if res_p is not False
            else "⚠️ Batas maksimal dokumen RAG tercapai. Lepas salah satu pin terlebih dahulu."
        )

    return False, "Fitur Pin RAG belum tersedia."


def _build_interactive_file_list_response(uid: str, rows: list[dict], header_title: str = "📁 File Workspace") -> dict[str, Any]:
    from app.services.knowledge_rag_service import MAX_PINNED_RAG_FILES, list_pinned_rag_files

    pinned = list_pinned_rag_files(uid)
    pinned_ids = {str(x.get("id") or "") for x in pinned}

    if not rows:
        return {
            "skill": "workspace",
            "answer": f"{header_title}: Belum ada file yang ditemukan.",
            "actions": [
                
                
                
            ],
        }

    actions: list[dict[str, Any]] = []
    for item in rows[:30]:
        fid = str(item.get("id") or "")
        fname = str(item.get("filename") or fid)
        sz_label = ws_tg._format_size(int(item.get("size_bytes") or 0))
        folder = str(item.get("folder_path") or "/")
        actions.append({
            "type": "file_item",
            "file_id": fid,
            "filename": fname,
            "size_label": sz_label,
            "folder": folder,
            "is_pinned": fid in pinned_ids,
        })

    actions.extend([
        
        
        
        
    ])

    footer = ws_tg._storage_footer(uid).strip()
    rag_line = f"📚 Knowledge Base RAG: {len(pinned_ids)}/{MAX_PINNED_RAG_FILES} dokumen di-pin"
    shown_note = f"Menampilkan 30 dari {len(rows)} file.\n" if len(rows) > 30 else ""
    answer = (
        f"{header_title} ({len(rows)} file)\n"
        f"{shown_note}"
        f"{rag_line}\n"
        f"{footer}"
    )
    return {
        "skill": "workspace",
        "answer": answer,
        "actions": actions,
    }


def _run_coro_sync(coro):
    """Jalankan coroutine secara aman baik dari thread sync FastAPI maupun loop aktif."""
    import asyncio
    import concurrent.futures

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _get_specialized_profession_prompts(profession_raw: str | None) -> tuple[str, list[tuple[str, str]]] | None:
    raw = str(profession_raw or "").strip()
    low = raw.lower()
    if not low:
        return None

    if any(k in low for k in ("advokat", "notaris", "pengacara", "konsultan hukum", "legal")):
        return (raw or "Hukum & Kontrak"), [
            ("📜 Draf Perjanjian Kerja Sama (PKS)", "Buatkan draf Perjanjian Kerja Sama (PKS) antara [Pihak Pertama] dan [Pihak Kedua] tentang [Objek Kerja Sama], nilai kontrak [Nominal], jangka waktu [Durasi], lengkap dengan klausul hak, kewajiban, wanprestasi, dan penyelesaian sengketa dalam format DOCX."),
            ("🤝 Memorandum of Understanding (MoU)", "Susunkan draf Nota Kesepahaman (MoU) antara [Instansi/Perusahaan A] dan [Instansi/Perusahaan B] mengenai [Ruang Lingkup], nyatakan klausul kerahasiaan yang mengikat dalam format DOCX."),
            ("⚠️ Surat Somasi / Peringatan Hukum", "Buatkan draf surat somasi resmi atas nama [Klien/Perusahaan] kepada [Pihak Penerima] terkait wanprestasi pembayaran [Nomor Kontrak/Invoice] sebesar [Nominal] dengan tenggat waktu [Jumlah] hari kerja."),
            ("🔍 Tinjauan Risiko Klausul Kontrak", "Analisis risiko hukum pada klausul kontrak berikut (tanggung jawab, denda sepihak, pengakhiran, KUHPerdata Pasal 1266, UU PDP 27/2022) dalam bentuk tabel risiko dan usulan redaksi perbaikan: [Tempel draf klausul]"),
            ("🏢 Surat Kuasa Khusus", "Buatkan draf surat kuasa khusus dari [Pemberi Kuasa] kepada [Penerima Kuasa/Advokat] untuk mewakili dalam urusan [Objek Kuasa] lengkap dengan hak substitusi."),
            ("🔒 Klausul Kerahasiaan (NDA)", "Susunkan Perjanjian Kerahasiaan (Non-Disclosure Agreement / NDA) dua arah untuk penjajakan kerja sama [Topik/Proyek] sesuai UU 27/2022 tentang Pelindungan Data Pribadi."),
        ]

    if any(k in low for k in ("akuntan", "auditor", "analis keuangan", "keuangan")):
        return (raw or "Keuangan & Akuntansi"), [
            ("📊 Proyeksi Arus Kas (XLSX)", "Buatkan proyeksi arus kas bulanan selama [6/12] bulan untuk usaha [Jenis Usaha] dalam file XLSX berumus lengkap (saldo awal, kas masuk, kas keluar, saldo akhir, dan skenario dasar/optimis/pesimis)."),
            ("💹 Laporan Laba Rugi Sederhana (XLSX)", "Susunkan laporan laba rugi sederhana periode [Bulan/Tahun] standar SAK EMKM dalam format XLSX berumus (Pendapatan, HPP, Laba Kotor, Beban Operasional, Laba Bersih) dari data berikut: [Tempel ringkasan transaksi]"),
            ("🧾 Rencana Anggaran Biaya / RAB (XLSX)", "Buatkan Rencana Anggaran Biaya (RAB) kegiatan/proyek [Nama Kegiatan] dalam file XLSX berumus lengkap dengan kolom uraian, volume, satuan, harga satuan, jumlah, subtotal, pajak, dan total."),
            ("🔄 Rekonsiliasi Data Keuangan (XLSX)", "Buatkan template lembar rekonsiliasi bank/transaksi dalam format XLSX berumus dengan kunci pencocokan, selisih otomatis, dan status kecocokan."),
            ("📈 Analisis Rasio & Kesehatan Usaha", "Hitung dan analisis rasio likuiditas, profitabilitas, serta titik impas (BEP) berdasarkan data keuangan berikut: [Tempel angka pendapatan & biaya]"),
            ("✉️ Surat Penagihan / Konfirmasi Saldo", "Buatkan surat resmi konfirmasi piutang/penagihan invoice nomor [Nomor Invoice] sebesar [Nominal] kepada [Nama Klien/Perusahaan]."),
        ]

    if any(k in low for k in ("dokter", "dokter gigi", "perawat", "bidan", "apoteker", "tenaga kesehatan", "nakes", "psikolog")):
        return (raw or "Kesehatan & Edukasi"), [
            ("🩺 Leaflet Edukasi Pasien (DOCX)", "Buatkan materi edukasi pasien tentang [Nama Kondisi/Penyakit, mis. Hipertensi/Diabetes] untuk [Puskesmas/Klinik/RS] berisi pengertian sederhana, langkah perawatan harian, tanda bahaya ke IGD, dan jadwal kontrol dalam format DOCX."),
            ("📚 Ringkasan Literatur Klinis (PICO)", "Susunkan ringkasan literatur klinis terstruktur menggunakan kerangka PICO mengenai [Topik Klinis/Intervensi] lengkap dengan tabel perbandingan studi, mutu bukti, dan daftar pustaka."),
            ("📋 SOP Layanan Fasilitas Kesehatan (DOCX)", "Buatkan Standar Operasional Prosedur (SOP) layanan [Nama Prosedur, mis. Triase IGD/Pengelolaan Obat High-Alert] sesuai standar akreditasi fasilitas kesehatan dalam format DOCX."),
            ("🤰 Materi Penyuluhan Kesehatan Ibu & Anak", "Susunkan materi penyuluhan posyandu/kelas ibu hamil tentang [Topik, mis. Pencegahan Stunting/ASI Eksklusif] dengan bahasa komunikatif dan daftar tanda bahaya."),
            ("💊 Panduan Edukasi Penggunaan Obat", "Buatkan lembar edukasi pasien mengenai cara penggunaan, penyimpanan, dan hal yang perlu diwaspadai pada terapi [Kelompok Obat] secara non-individual (edukasi umum)."),
            ("✉️ Surat Rujukan / Keterangan Layanan", "Buatkan template surat rujukan medis/keterangan pemeriksaan fasilitas kesehatan [Nama Faskes] dengan kolom isian standar yang siap cetak."),
        ]

    if any(k in low for k in ("hrd", "sdm", "personalia", "human resource", "manajer", "direktur")):
        return (raw or "SDM & Operasional"), [
            ("📄 Kontrak Kerja PKWT / PKWTT (DOCX)", "Buatkan draf perjanjian kerja [PKWT/PKWTT] untuk posisi [Nama Jabatan] di [Nama Perusahaan], masa kerja [Durasi], upah [Nominal], sesuai ketentuan UU 27/2026 tentang Pelindungan Ketenagakerjaan dalam format DOCX."),
            ("📊 Matriks KPI Karyawan (XLSX)", "Susunkan tabel Key Performance Indicator (KPI) posisi [Nama Jabatan] dalam file XLSX berumus dengan kolom sasaran, indikator, satuan, target, bobot (total 100%), realisasi, dan skor otomatis."),
            ("📘 SOP Operasional Perusahaan (DOCX)", "Buatkan Standar Operasional Prosedur (SOP) untuk proses [Nama Proses, mis. Onboarding Karyawan Baru/Pengadaan Barang] lengkap dengan tujuan, ruang lingkup, penanggung jawab, langkah kerja, dan indikator dalam format DOCX."),
            ("👤 Deskripsi Jabatan (Job Description)", "Susunkan deskripsi jabatan lengkap untuk posisi [Nama Jabatan] meliputi tujuan jabatan, tugas utama, wewenang, hubungan pelaporan, kualifikasi, dan ukuran keberhasilan."),
            ("🎯 Rubrik Wawancara Terstruktur", "Buatkan rubrik wawancara berbasis kompetensi untuk rekrutmen posisi [Nama Jabatan] berisi pertanyaan perilaku, skala penilaian 1–5 beserta contoh bukti jawaban, dan bobot."),
            ("✉️ Surat Tugas / Surat Peringatan HRD", "Buatkan surat [Tugas/Keterangan Kerja/Peringatan] resmi perusahaan [Nama Perusahaan] untuk karyawan [Nama & Jabatan] dalam format DOCX."),
        ]

    if any(k in low for k in ("kontraktor", "arsitek", "insinyur", "quality control", "teknisi", "sipil")):
        return (raw or "Teknik & Konstruksi"), [
            ("🏗️ Metode Pelaksanaan Pekerjaan (DOCX)", "Buatkan dokumen metode pelaksanaan pekerjaan [Jenis Pekerjaan, mis. Pengecoran Struktur Beton/Pemasangan Pondasi] di proyek [Nama Proyek] meliputi lingkup, urutan kerja, alat, material, tenaga, pengendalian mutu, dan K3 (SMKK) dalam format DOCX."),
            ("✅ Daftar Simak Inspeksi Mutu / QC (XLSX)", "Susunkan daftar simak (checklist) inspeksi mutu pekerjaan [Jenis Pekerjaan] dalam format XLSX berisi item pemeriksaan, kriteria terima, standar rujukan SNI, metode uji, hasil (Sesuai/Tidak), dan tindakan perbaikan."),
            ("📋 Laporan Harian Proyek (DOCX)", "Buatkan template laporan harian proyek konstruksi [Nama Proyek] mencakup cuaca, jumlah tenaga kerja, alat berat, material masuk, progres volume pekerjaan, kendala lapangan, dan catatan K3."),
            ("📐 Spesifikasi Teknis Pekerjaan (DOCX)", "Susunkan dokumen spesifikasi teknis pekerjaan [Nama Pekerjaan] mencakup lingkup, standar acuan, persyaratan material, metode pelaksanaan, toleransi, serta metode pengujian dan pengukuran."),
            ("🦺 Identifikasi Bahaya & Pengendalian Risiko K3", "Buatkan tabel IBPRP (Identifikasi Bahaya, Penilaian Risiko, dan Pengendalian Risiko) SMKK sesuai Permen PUPR 10/2021 untuk pekerjaan [Jenis Pekerjaan]."),
            ("✉️ Berita Acara Kemajuan / Serah Terima", "Buatkan draf Berita Acara Pemeriksaan Kemajuan Pekerjaan / Serah Terima Pertama (PHO) untuk proyek [Nama Proyek] dalam format DOCX."),
        ]

    if any(k in low for k in ("content creator", "penulis", "editor", "jurnalis", "desainer grafis", "fotografer", "videografer", "kreator")):
        return (raw or "Kreatif & Konten"), [
            ("📅 Kalender Konten Bulanan (XLSX)", "Buatkan kalender konten [Instagram/TikTok/YouTube] selama 1 bulan untuk brand/akun [Nama Brand/Topik] dalam file XLSX berisi tanggal, kanal, pilar konten, topik, format, penanggung jawab, status, dan target metrik."),
            ("🎬 Naskah Video Pendek (Reels/TikTok/Shorts)", "Buatkan naskah video berdurasi [30/60] detik tentang [Topik] dengan pengait (hook) kuat di 3 detik pertama, disajikan dalam tabel Waktu | Visual | Narasi/Dialog | Teks Layar | Audio."),
            ("📰 Siaran Pers (Press Release) (DOCX)", "Susunkan siaran pers resmi untuk acara/peluncuran [Nama Kegiatan/Produk] mengikuti struktur piramida terbalik (judul, subjudul, dateline, lead 5W1H, kutipan narasumber, profil lembaga, kontak) dalam format DOCX."),
            ("🎨 Brief Kreatif Kampanye / Desain (DOCX)", "Buatkan creative brief untuk proyek [Kampanye/Desain/Video] meliputi latar belakang, sasaran, target audiens, pesan utama, ukuran/format keluaran, referensi visual, dan jadwal."),
            ("✍️ Penyuntingan Naskah Editorial", "Sunting naskah berikut agar sesuai EYD, mengalir alami tanpa menghilangkan suara penulis, lalu tampilkan daftar perubahan penting beserta alasannya: [Tempel naskah]"),
            ("📣 Ide Pilar Konten & Hook", "Berikan 10 ide konten dan kalimat pembuka (hook) untuk niche [Bidang/Topik] yang relevan dengan audiens [Target Audiens]."),
        ]

    if any(k in low for k in ("asn", "pns", "pppk", "tni", "polri", "staf administrasi", "sekretaris", "pekerja sosial")):
        return (raw or "ASN & Tata Naskah Dinas"), [
            ("📨 Surat Dinas Resmi (DOCX)", "Buatkan surat dinas resmi dari [Nama Instansi/Dinas] kepada [Jabatan Tujuan] perihal [Pokok Surat] sesuai tata naskah dinas Permendagri 1/2023 dalam format DOCX."),
            ("📋 Surat Tugas Perjalanan Dinas (DOCX)", "Buatkan Surat Tugas untuk menugaskan [Nama, Pangkat/Golongan, NIP, Jabatan] melaksanakan tugas [Uraian Tugas] di [Tempat] pada tanggal [Tanggal] dalam format DOCX."),
            ("📝 Nota Dinas Internal (DOCX)", "Susunkan Nota Dinas dari [Jabatan Pengirim] kepada [Jabatan Penerima] mengenai [Hal/Usulan] lengkap dengan dasar, uraian pertimbangan, dan saran tindak lanjut."),
            ("🗓️ Surat Undangan Rapat Resmi (DOCX)", "Buatkan surat undangan rapat koordinasi tentang [Agenda Rapat] pada hari/tanggal [Waktu], bertempat di [Lokasi], ditujukan kepada [Daftar Peserta]."),
            ("📑 Telaahan Staf Pimpinan (DOCX)", "Susunkan Telaahan Staf kepada [Pimpinan] mengenai [Permasalahan/Kebijakan] meliputi persoalan, praanggapan, fakta yang memengaruhi, analisis, kesimpulan, dan saran."),
            ("✅ Periksa & Rapikan Draf Surat Dinas", "Periksa kelengkapan unsur tata naskah dinas, kewenangan penandatangan (a.n./u.b./Plt./Plh.), dan ejaan EYD pada draf surat berikut lalu berikan versi perbaikannya: [Tempel draf surat]"),
        ]

    if any(k in low for k in ("umkm", "pengusaha", "wirausaha", "business analyst", "konsultan bisnis")):
        return (raw or "Pengusaha & UMKM"), [
            ("💰 Proyeksi Arus Kas UMKM (XLSX)", "Buatkan proyeksi arus kas usaha [Nama/Jenis Usaha] selama 6 bulan dalam file XLSX berumus lengkap dengan skenario dasar, pesimis, dan optimis."),
            ("🧾 Rencana Anggaran Biaya Usaha (XLSX)", "Susunkan Rencana Anggaran Biaya (RAB) pembukaan/pengembangan usaha [Jenis Usaha] dalam file XLSX berumus lengkap."),
            ("🤝 Surat Penawaran Kerja Sama / Produk (DOCX)", "Buatkan surat penawaran kerja sama/produk dari [Nama Usaha] kepada [Calon Mitra/Klien] lengkap dengan keunggulan produk dan skema harga dalam format DOCX."),
            ("📜 Perjanjian Kerja Sama Mitra / Supplier (DOCX)", "Susunkan draf Perjanjian Kerja Sama pasokan/distribusi produk antara [Nama Usaha] dan [Nama Mitra] dalam format DOCX."),
            ("📅 Kalender Konten Promosi UMKM (XLSX)", "Buatkan kalender konten promosi media sosial selama 30 hari untuk usaha [Produk/Jasa UMKM] dalam format XLSX."),
            ("📘 SOP Operasional Toko / Layanan (DOCX)", "Buatkan SOP pelayanan pelanggan dan operasional harian untuk usaha [Jenis Usaha] dalam format DOCX."),
        ]

    return None


def _get_web_prompt_catalog(profession_raw: str | None, category: str = "prof") -> tuple[str, list[tuple[str, str]]]:
    raw = str(profession_raw or "").strip()
    low = raw.lower()
    is_lecturer = any(
        k in low
        for k in ("dosen", "guru", "pengajar", "akademisi", "pendidik", "lecturer", "peneliti", "kaprodi", "dekan")
    )
    is_student = any(k in low for k in ("mahasiswa", "mahasiswi", "pelajar", "student", "pascasarjana", "magister", "doktor", "promovendus"))

    if category == "auto":
        if is_lecturer and not is_student:
            return (raw or "Dosen & Peneliti"), [
                ("📅 Pengingat Jadwal Kuliah", "Setiap hari kerja pukul [07.00 WIT], ambil jadwal mengajar/bimbingan hari ini dari [Google Calendar/Sheet] dan kirim ringkasannya ke Telegram."),
                ("📥 Rekap Tugas / Form Kelas", "Pantau pengisian [Google Form/Sheet] untuk kelas [Nama MK], rekap status mahasiswa, dan kirim ringkasan ke Telegram tiap sore."),
                ("🔬 Pantau Riset & Publikasi", "Ambil artikel terbaru tentang [Topik Riset/IEEE/SINTA] dari RSS/feed, rangkum poin utamanya dengan AI, lalu kirim ke Telegram tiap [Senin 08.00 WIT]."),
                ("🎓 Antrean Bimbingan Skripsi", "Cek update draf atau catatan bimbingan di [Google Drive/Sheet], ringkas progres tiap mahasiswa, dan kirim ke Telegram sebelum jadwal bimbingan."),
                ("✉️ Ringkas Email Akademik", "Pantau email masuk terkait [Prodi/Fakultas/Hibah/Jurnal], ekstrak poin penting dan tenggat waktu, lalu kirim ke Telegram."),
                ("📰 Digest Berita Teknologi", "Ambil 5 berita terbaru tentang [AI/Informatika/Pendidikan Tinggi] dari RSS, rangkum dalam bahasa Indonesia, dan kirim ke Telegram pagi hari."),
                ("📊 Rekap Absensi & Nilai", "Setiap ada perubahan data di Sheet [Rekap Nilai/Absensi], hitung ringkasan ketuntasan dan kirim notifikasi ke Telegram."),
                ("📌 Notifikasi Pengumuman", "Pantau halaman/RSS [Pengumuman Kampus/Lembaga], deteksi item baru, ringkas isinya, dan kirim ke Telegram."),
                ("🗂️ Backup Catatan Kuliah", "Setiap akhir pekan, rangkum catatan/log penting dari [Folder/Sheet] menjadi ringkasan mingguan dan kirim ke Telegram."),
                ("🧪 Susun Lembar Evaluasi & Soal Uji AI (XLSX)", "Susunkan lembar evaluasi dan 8 soal uji (Normal, Data kurang, Jebakan fakta, Melewati batas, Instruksi terselubung, Salah skill, Format file) untuk menguji skill [Nama Skill/Chatbot] lengkap dengan ekspektasi jawaban, rubrik skor 0–2, dan rumus rekap kelulusan dalam format XLSX."),
                ("🤖 Rancang Alur Otomatisasi & Agen AI (DOCX)", "Rancang arsitektur otomatisasi untuk proses [Nama Pekerjaan Berulang] menggunakan [n8n/Google Sheets/Telegram] lengkap dengan tabel Langkah | Pelaku | Masukan | Keluaran | Pemeriksaan | Penanganan Gagal, pengaman Human-in-the-Loop, dan skenario pengujian dalam format DOCX."),
                ("✨ Perbaiki & Optimasi Prompt", "Audit dan perbaiki prompt berikut menggunakan 6 unsur prompt efektif (Tujuan, Konteks, Bahan berpemisah, Batasan, Format, Contoh), tampilkan masalah prompt asli, versi perbaikan siap salin, dan alasan perubahannya: [Tempel prompt asli]"),
                ("🔎 Verifikasi Fakta & Audit Referensi (DOCX)", "Periksa kebenaran klaim, angka, dan referensi ilmiah/peraturan pada teks berikut dengan memisahkan fakta dan opini, menyusun tabel Klaim | Status | Bukti | Sumber & Tanggal | Catatan, serta menandai bagian yang belum dapat diverifikasi: [Tempel teks]"),
                ("🔔 Pengingat Deadline Tridarma", "Cek tenggat [BKD/RPS/Hibah/Seminar] dari kalender atau sheet setiap [Senin 07.30 WIT] dan kirim pengingat ke Telegram."),
            ]
        return (raw or "Umum & Mahasiswa"), [
        ("📑 Proposal Skripsi / Tesis / Disertasi (DOCX)", "Buatkan draf proposal [Skripsi/Tesis/Disertasi] berjudul [Judul Penelitian] bidang [Program Studi] lengkap dengan Bab I Pendahuluan, Bab II Tinjauan Pustaka, dan Bab III Metodologi Penelitian dalam format DOCX."),
        ("📘 Penyusunan Bab Naskah Akademik (DOCX)", "Susunkan draf [Bab I/Bab II/Bab III/Bab IV/Bab V] [Skripsi/Tesis/Disertasi] berjudul [Judul Penelitian] dengan pendekatan [Kuantitatif/Kualitatif/R&D] dalam format DOCX."),
        ("📊 Matriks Keselarasan Penelitian (XLSX)", "Buatkan matriks keselarasan penelitian [Skripsi/Tesis/Disertasi] berjudul [Judul Penelitian] dalam file XLSX berisi kolom Rumusan Masalah, Tujuan, Hipotesis, Variabel/Indikator, Instrumen, dan Teknik Analisis."),
        ("🎤 Slide Seminar Proposal / Sidang (PPTX)", "Susunkan slide presentasi [Seminar Proposal/Seminar Hasil/Sidang Akhir] untuk [Skripsi/Tesis/Disertasi] berjudul [Judul Penelitian] sebanyak [12] slide dalam format PPTX."),
        ("🔍 Audit Bab & Simulasi Pertanyaan Penguji", "Periksa keselarasan logika dan metodologi pada draf [Bab/Proposal] berikut, tampilkan tabel perbaikan, serta berikan 10 pertanyaan kritis penguji sidang: [Tempel draf]"),
            ("🗓️ Pengingat Jadwal Kuliah", "Setiap hari pukul [07.00 WIT], ambil jadwal kuliah & praktikum hari ini dari [Google Calendar/Sheet] dan kirim ke Telegram."),
            ("⏰ Pengingat Deadline Tugas", "Cek daftar tugas & tenggat di [Google Sheets/Notion/Calendar] tiap [08.00 WIT] dan kirim pengingat prioritas ke Telegram."),
            ("🔬 Pantau Topik Skripsi/Riset", "Ambil artikel/berita terbaru tentang [Topik Skripsi/AI/Web] dari RSS, rangkum poin pentingnya, dan kirim ke Telegram tiap [Senin 08.30 WIT]."),
            ("📥 Rekap Catatan Praktikum", "Setiap ada catatan/data baru di Sheet [Log Praktikum], buat ringkasan poin penting dan kirim notifikasi ke Telegram."),
            ("✉️ Ringkas Email Kampus", "Pantau email masuk dengan kata kunci [Dosen/Akademik/Beasiswa/Magang], ekstrak info inti & deadline, lalu kirim ke Telegram."),
            ("📰 Digest Berita & Tech", "Ambil 5 berita terbaru tentang [Topik/Teknologi] dari RSS, rangkum singkat dalam bahasa Indonesia, lalu kirim ke Telegram pagi hari."),
            ("📖 Target Belajar Harian", "Setiap malam pukul [20.00 WIT], kirim ringkasan target belajar/progres [Skripsi/Materi] untuk esok hari ke Telegram."),
            ("💰 Catatan Keuangan Kuliah", "Setiap ada entri pengeluaran baru di Sheet [Keuangan Bulanan], rekap total pemakaian dan kirim notifikasi ke Telegram."),
            ("📌 Pantau Info Beasiswa/Lomba", "Cek pembaruan dari [Sumber RSS/Halaman Info], saring yang relevan dengan [Bidang/Jurusan], dan kirim ringkasannya ke Telegram."),
            ("📝 Ringkasan Materi Mingguan", "Setiap [Minggu 16.00 WIT], rangkum poin utama catatan [Mata Kuliah] dari [Sumber] dan kirimkan ke Telegram untuk review."),
        ]

    specialized = _get_specialized_profession_prompts(raw)
    if specialized is not None:
        return specialized

    if is_lecturer and not is_student:
        return (raw or "Dosen & Peneliti"), [
            ("📑 Proposal Hibah Penelitian BIMA (DOCX)", "Susun kerangka dan draf proposal penelitian hibah BIMA skema [PDP/Fundamental/Terapan] berjudul [Judul Penelitian] (TKT [Awal] ke [Target]) lengkap dengan pendahuluan, kebaruan, peta jalan, metode, dan jadwal dalam format DOCX."),
            ("💰 RAB Penelitian BIMA Berumus (XLSX)", "Buatkan Rencana Anggaran Biaya (RAB) penelitian skema [Nama Skema] plafon [Rp50 juta/Rp150 juta] sesuai komponen panduan BIMA (bahan, pengumpulan data, analisis, sewa alat, pelaporan/luaran) dalam file XLSX berumus."),
            ("📝 Aplikasi Ujian UTS/UAS (GAS + Sheet)", "[prompt] Buatkan aplikasi ujian [UTS/UAS] online mata kuliah [Nama MK] menggunakan Google Apps Script (Code.gs dan Index.html) dengan database Google Sheets (Peserta, Bank_Soal, Hasil_Ujian), login NIM & password, navigasi soal satu per satu, timer [Durasi] menit auto-submit, hitung nilai otomatis di server, serta [Jumlah] soal berbasis CPMK & Taksonomi Bloom. [/prompt]"),
            ("📐 RPS Berbasis OBE", "Susun RPS OBE mata kuliah [Nama MK] ([SKS] SKS) lengkap dengan CPL, CPMK, Sub-CPMK, bobot asesmen, dan rencana 16 minggu."),
            ("🧪 Modul Praktikum", "Buat panduan praktikum [Topik/Stack] meliputi tujuan, persiapan alat/lingkungan, langkah uji coba, studi kasus, dan tugas latihan."),
            ("📝 Soal & Rubrik Nilai", "Buatkan [Jumlah] soal [UTS/UAS/Kuis] bertingkat untuk [Topik] beserta kunci/pembahasan dan rubrik penilaian terukur."),
            ("🎓 Bimbingan Skripsi", "Review naskah [Proposal/Skripsi] mahasiswa topik [Judul] bagian [Bab/Bagian], soroti celah logika/metode, dan beri catatan revisi."),
            ("🔬 Ide Topik Riset", "Berikan 5 ide topik riset di bidang [AI/RPL/Basis Data/SI/Robotika] lengkap dengan rumusan masalah, metode, dan target luaran."),
            ("📄 Draf Paper IEEE", "Susun kerangka dan draf awal artikel format IEEE tentang [Judul/Topik] (Abstract, Introduction, Method, Evaluation, Conclusion)."),
            ("📚 Audit Sitasi & Pustaka", "Evaluasi kekuatan argumen dan kebutuhan sitasi pada paragraf berikut serta rapikan format daftar pustaka [IEEE/APA]: [Tempel teks]"),
            ("🗄️ Arsitektur & ERD", "Rancang arsitektur sistem, alur proses, dan rancangan tabel/ERD (entitas, atribut, relasi) untuk studi kasus [Nama Sistem]."),
            ("🐞 Debug & Solusi Kode", "Analisis error/masalah pada kode atau query berikut, jelaskan penyebab utamanya, dan berikan perbaikan yang siap diuji: [Tempel kode/error]"),
            ("📊 Slide Kuliah & Riset", "Susun outline slide presentasi tentang [Topik] ([Jumlah] slide) berisi poin inti, saran diagram/tabel, dan catatan penyampaian."),
        ]

    return (raw or "Umum & Mahasiswa"), [
        ("📚 Ringkas Materi & Soal", "Ringkas materi kuliah [Topik/Bab] menjadi poin inti, analogi sederhana, dan 5 soal latihan beserta pembahasannya."),
        ("🎓 Kerangka Skripsi", "Susun kerangka Bab 1–3 untuk skripsi berjudul [Judul Sementara], meliputi latar belakang, rumusan masalah, tujuan, dan metode."),
        ("🔬 Ide Judul Skripsi/Riset", "Berikan 5 rekomendasi judul di bidang [AI/Web/Mobile/Basis Data/IoT] lengkap dengan masalah, metode, dan data yang dibutuhkan."),
        ("✍️ Parafrase Akademik", "Perbaiki gaya bahasa paragraf berikut agar formal, objektif, dan natural tanpa mengubah makna aslinya: [Tempel paragraf]"),
        ("🧪 Laporan Praktikum", "Bantu susun laporan praktikum [Nama Praktikum/Topik] (tujuan, alat/bahan, langkah kerja, hasil percobaan, analisis, dan kesimpulan)."),
        ("🗄️ Rancang ERD & Database", "Buatkan rancangan ERD (entitas, atribut, primary/foreign key, relasi) dan skema tabel SQL untuk aplikasi [Nama Aplikasi]."),
        ("📄 Draf Paper IEEE", "Susun kerangka dan draf awal paper format IEEE tentang [Judul/Topik] (Abstract, Introduction, Method, Results, Conclusion)."),
        ("📚 Cek Sitasi & Referensi", "Periksa bagian yang perlu diberi sitasi dan rapikan format daftar pustaka [IEEE/APA] pada teks berikut: [Tempel teks]"),
        ("🐞 Debug Kode / Error", "Jelaskan penyebab error pada kode/program berikut dan berikan solusi perbaikan langkah demi langkah: [Tempel kode & pesan error]"),
        ("📊 Slide Presentasi / Sidang", "Susun outline slide presentasi tentang [Topik/Skripsi] ([Jumlah] slide) berisi poin singkat per slide dan catatan penjelasan."),
    ]


def handle_web_chat_command(
    db: Session, user: User, raw_text: str, conv_id: str | None = None, template_id: str | None = None
) -> dict[str, Any] | None:
    text = (raw_text or "").strip()
    if not text:
        return None
    low = text.lower()

    # Deteksi bahasa alami perintah manajemen & template
    if not text.startswith("/"):
        if re.fullmatch(r"(?:daftar\s+file|file\s+saya|lihat\s+file|cek\s+file)", low):
            text = "/daftar_file"
        elif re.fullmatch(r"(?:cek\s+storage|kapasitas\s+penyimpanan|penyimpanan\s+saya)", low):
            text = "/storage"
        elif re.fullmatch(r"(?:cek\s+kuota|sisa\s+kuota|status\s+akun|cek\s+status)", low):
            text = "/status"
        elif re.fullmatch(r"(?:menu\s+otomatisasi|daftar\s+automation|jalankan\s+automation|list\s+automation)", low):
            text = "/automation"
        elif re.fullmatch(r"(?:riwayat\s+automation|riwayat\s+otomatisasi|automation\s+history)", low):
            text = "/automation_history"
        elif re.fullmatch(r"(?:daftar|lihat|tampilkan|pilihan|variasi)?\s*(?:template|tema)(?:\s+dokumen|\s+file)?", low):
            text = "/template"
        else:
            return None

    parts = text.split(None, 2)
    cmd = parts[0].lower()
    arg1 = parts[1].strip() if len(parts) > 1 else ""
    arg2 = parts[2].strip() if len(parts) > 2 else ""
    rest = text[len(parts[0]):].strip()

    if cmd in {"/skill", "/skills"}:
        from app.services.academic_skill_router import format_available_skills_text
        return {"handled": True, "reply": format_available_skills_text(is_html=False), "actions": []}

    if cmd in {"/menu", "/help", "/start"}:
        return {
            "skill": "command",
            "answer": SLASH_HELP,
            "actions": [
                
                {"type": "command", "label": "📁 Daftar File", "value": "/daftar_file"},
                {"type": "command", "label": "⚙️ Automation", "value": "/automation"},
                {"type": "command", "label": "📊 Status Kuota", "value": "/status"},
            ],
        }

    if cmd == "/template":
        if not rest:
            lines = [
                "🎨 Daftar Variasi Template Dokumen OM.AI (Berlaku Semua 12 Ekstensi File):\n",
                "Seluruh template menerapkan perataan teks rata kiri-kanan (justify), tabel proporsional, dan tipografi siap cetak:\n",
            ]
            actions = []
            for idx, (k, desc) in enumerate(TEMPLATE_CHOICES, 1):
                lines.append(f"{idx}. {desc} — kode: `{k}`")
                actions.append({"type": "command", "label": f"🎨 Terapkan {desc.split('(')[0].strip()}", "value": f"/template {k}"})
            lines.append("\nKlik salah satu template di atas untuk menerapkan langsung (0 token) ke jawaban/dokumen terakhir Anda.")
            return {"skill": "document_template", "answer": "\n".join(lines), "actions": actions}
        chosen = _normalize_key(rest)
        if not chosen:
            return {"skill": "document_template", "answer": "Nama template tidak dikenali. Ketik `/template` untuk melihat 6 pilihan resmi."}
        fmt = _infer_last_used_format(db, user, conv_id)
        return try_export_last_assistant_message(db, user, conv_id or "", f"buat ulang dalam {fmt} pakai template {chosen}", template_id=chosen) or {
            "skill": "document_template",
            "answer": f"🎨 Template **{TEMPLATES[chosen]['label']}** siap digunakan. Silakan kirim permintaan dokumen Anda (PDF, DOCX, XLSX, PPTX, MD, PNG, dll.).",
        }

    if cmd in {"/ekspor_ulang", "/reexport"}:
        fmt = _match_document_format(rest) or _infer_last_used_format(db, user, conv_id)
        tpl = extract_template_from_text(rest) or _normalize_key(template_id or "")
        res = try_export_last_assistant_message(db, user, conv_id or "", f"buat ulang dalam {fmt}", template_id=tpl)
        return res or {"skill": "workspace", "answer": "Belum ada jawaban/dokumen sebelumnya di percakapan ini untuk diekspor ulang."}

    if cmd in {"/stats", "/models", "/topqueries", "/setquota"}:
        if (user.role or "").strip().lower() != "admin":
            return {"skill": "command", "answer": "⛔ Perintah ini khusus untuk akun Administrator."}
        import re as _re_html
        from app.services.admin_observability_service import (
            admin_set_user_daily_quota,
            build_admin_models_html,
            build_admin_stats_html,
            build_top_queries_html,
        )

        def _html_to_plain(raw_html: str) -> str:
            txt = (raw_html or "").replace("&", "&").replace("<", "<").replace(">", ">")
            txt = txt.replace("<b>", "").replace("</b>", "").replace("<code>", "`").replace("</code>", "`")
            txt = txt.replace("<i>", "").replace("</i>", "")
            return _re_html.sub(r"<[^>]+>", "", txt)

        if cmd == "/stats":
            out = _html_to_plain(build_admin_stats_html(db))
        elif cmd == "/models":
            out = _html_to_plain(build_admin_models_html(db))
        elif cmd == "/topqueries":
            out = _html_to_plain(build_top_queries_html())
        else:
            if not arg1 or not arg2.isdigit():
                out = "⚠️ Format salah. Gunakan:\n/setquota email@domain.com 100000"
            else:
                out = _html_to_plain(admin_set_user_daily_quota(db, arg1, int(arg2)))
        return {"skill": "command", "answer": out}

    if cmd == "/status":
        if user.role == "admin":
            ans = f"👑 Akun Administrator: {user.full_name or user.email}\nStatus: Aktif · Kuota AI: Tanpa batas"
        else:
            lim, used = daily_token_usage(db, user)
            rem = max(0, lim - used)
            w = db.query(TokenWallet).filter(TokenWallet.user_id == user.id).first()
            bal = int(w.topup_balance or 0) if w else 0
            ans = (
                f"👤 Akun: {user.full_name or user.email}\n"
                f"• Kuota Harian: {used:,} / {lim:,} token (Sisa: {rem:,})\n"
                f"• Saldo Top Up: {bal:,} token"
            )
        return {"skill": "command", "answer": ans}

    if cmd in {"/prompt", "/prompts", "/katalog_prompt"}:
        is_auto = rest.lower() in {"auto", "automasi", "automation", "workflow"}
        cat_key = "auto" if is_auto else "prof"
        prof_label, items = _get_web_prompt_catalog(getattr(user, "profession", None), cat_key)
        header = (
            f"⚙️ **Katalog Prompt Automasi ({prof_label})**"
            if is_auto
            else f"💡 **Katalog Prompt Siap Pakai ({prof_label})**"
        )
        lines = [
            header,
            "Salin template di bawah ini, ganti bagian `[...]` sesuai kebutuhan Anda, lalu kirim ke chat:\n",
        ]
        for idx, (title, tpl) in enumerate(items, start=1):
            lines.append(f"**{idx}. {title}**\n`{tpl}`\n")
        toggle_action = (
            {"type": "command", "label": "🎓 Lihat Prompt Profesi", "value": "/prompt"}
            if is_auto
            else {"type": "command", "label": "⚙️ Lihat Prompt Automasi", "value": "/prompt auto"}
        )
        return {
            "skill": "prompt_library",
            "answer": "\n".join(lines).strip(),
            "actions": [
                toggle_action,
                {"type": "command", "label": "📦 Blueprint Automasi 1-Klik", "value": "/blueprint"},
            ],
        }

    if cmd in {"/blueprint", "/buat_automasi", "/new_automation"}:
        from app.services.automation_blueprints import list_verified_blueprints

        bps = list_verified_blueprints()
        lines = [
            "📦 **Katalog Blueprint Automasi Terverifikasi (n8n OM.AI)**",
            "Pilih salah satu blueprint di bawah untuk langsung dipasang ke akun Anda (1-klik aktif tanpa konfigurasi rumit):\n",
        ]
        actions = []
        for idx, bp in enumerate(bps, start=1):
            lines.append(f"**{idx}. {bp['title']}** (`{bp['slug']}`)\n   {bp['description']}")
            actions.append({
                "type": "command",
                "label": f"📦 Pasang: {bp['name'][:26]}",
                "value": f"/install_blueprint {bp['slug']}",
            })
        lines.append("\nAtau ketik `/install_blueprint SLUG` (contoh: `/install_blueprint gempa_bmkg`).")
        return {
            "skill": "automation",
            "answer": "\n".join(lines),
            "actions": actions,
        }

    if cmd in {"/install_blueprint", "/pasang_blueprint"}:
        slug = arg1.lower()
        if not slug:
            return {
                "skill": "automation",
                "answer": "Gunakan: `/install_blueprint SLUG`\nKetik `/blueprint` untuk melihat daftar slug blueprint yang tersedia.",
                "actions": [{"type": "command", "label": "📦 Lihat Daftar Blueprint", "value": "/blueprint"}],
            }
        from fastapi import HTTPException as _FastHTTPException
        from app.services.automation_blueprints import install_verified_blueprint

        try:
            wf, is_live = _run_coro_sync(install_verified_blueprint(slug, user, db))
        except _FastHTTPException as he:
            return {"skill": "automation", "answer": f"⚠️ {he.detail}"}
        except Exception as exc:
            return {"skill": "automation", "answer": f"⚠️ Gagal memasang blueprint `{slug}`: {exc}"}

        status_txt = "Aktif & Siap Dijalankan" if is_live else "Tersimpan (Draft)"
        return {
            "skill": "automation",
            "answer": (
                f"✅ **Blueprint Berhasil Dipasang!**\n\n"
                f"• **Nama Workflow:** {wf.name}\n"
                f"• **ID Workflow:** `{wf.id}`\n"
                f"• **Status:** {status_txt}\n\n"
                f"Klik tombol **▶️ Jalankan** di bawah untuk menguji langsung sekarang:"
            ),
            "actions": [
                {
                    "type": "run_automation",
                    "label": f"▶️ Jalankan {wf.name}",
                    "workflow_id": str(wf.id),
                    "workflow_name": wf.name,
                    "fields": [],
                },
                {"type": "command", "label": "⚙️ Daftar Automasi Saya", "value": "/automation"},
            ],
        }

    if cmd == "/automation":
        wfs = _user_workflows(db, user)
        if not wfs:
            return {"skill": "automation", "answer": "Belum ada workflow automation aktif yang tersedia untuk akun Anda."}
        lines = ["⚙️ Daftar Automation Tersedia:\n"]
        actions = []
        for idx, wf in enumerate(wfs, 1):
            props = (wf.input_schema or {}).get("properties") or {}
            req = (wf.input_schema or {}).get("required") or []
            param_txt = ", ".join(props.keys()) if props else "Tanpa parameter"
            lines.append(f"{idx}. {wf.name}\n   ID: {wf.id}\n   Parameter: {param_txt}")
            if wf.description:
                lines.append(f"   Ket: {wf.description[:140]}")
            actions.append({
                "type": "run_automation",
                "label": f"▶️ {wf.name}",
                "workflow_id": wf.id,
                "workflow_name": wf.name,
                "fields": [
                    {"name": k, "label": (v.get("description") or k) if isinstance(v, dict) else k, "required": k in req}
                    for k, v in props.items()
                ],
            })
        lines.append("\nKlik tombol di bawah atau ketik /automation_run ID_WORKFLOW")
        return {"skill": "automation", "answer": "\n".join(lines), "actions": actions}

    if cmd == "/automation_history":
        recs = db.query(AutomationExecution).filter(AutomationExecution.user_id == user.id).order_by(AutomationExecution.created_at.desc()).limit(10).all()
        if not recs:
            return {"skill": "automation", "answer": "Belum ada riwayat eksekusi automation."}
        lines = ["📜 10 Riwayat Eksekusi Automation Terakhir:\n"]
        for r in recs:
            res_preview = ""
            if isinstance(r.result_data, dict):
                res_preview = str(r.result_data.get("message") or r.result_data.get("text") or "")[:180]
            lines.append(f"• {r.workflow_name} [{r.status.upper()}] ({r.created_at.strftime('%d/%m %H:%M')})")
            if res_preview:
                lines.append(f"  Hasil: {res_preview}")
            elif r.error_message:
                lines.append(f"  Error: {r.error_message[:140]}")
        return {"skill": "automation", "answer": "\n".join(lines)}

    uid = str(user.id)
    if cmd == "/daftar_file":
        from app.services.workspace_service import list_files
        return _build_interactive_file_list_response(uid, list_files(uid, limit=100), "📁 File Workspace")
    if cmd == "/cari_file":
        if not rest:
            return {"skill": "workspace", "answer": "Gunakan: /cari_file kata_kunci"}
        from app.services.workspace_service import search_files
        return _build_interactive_file_list_response(uid, search_files(uid, rest, limit=50), f"🔍 Hasil Pencarian '{rest}'")
    if cmd == "/rag_toggle":
        if not arg1:
            return {"skill": "knowledge_rag", "answer": "Gunakan: /rag_toggle ID_FILE"}
        from app.services.workspace_service import list_files
        fname = next((str(x.get("filename") or "") for x in list_files(uid, limit=200) if str(x.get("id") or "") == arg1), arg1)
        _, msg_rag = _toggle_rag_file_safe(uid, arg1, fname)
        return {
            "skill": "knowledge_rag",
            "answer": msg_rag,
            "actions": [
                {"type": "command", "label": "📁 Daftar File", "value": "/daftar_file"},
                {"type": "command", "label": "📚 Status RAG", "value": "/rag"},
            ],
        }
    if cmd == "/folder":
        return {"skill": "workspace", "answer": ws_tg.list_user_folders(uid, rest)}
    if cmd == "/buat_folder":
        if not rest:
            return {"skill": "workspace", "answer": "Gunakan: /buat_folder nama_folder"}
        return {"skill": "workspace", "answer": ws_tg.create_user_folder(uid, rest)}
    if cmd == "/storage":
        return {"skill": "workspace", "answer": ws_tg.storage_user_info(db, user)}
    if cmd == "/baca":
        if not arg1:
            return {"skill": "workspace", "answer": "Gunakan: /baca ID_FILE"}
        return {
            "skill": "workspace",
            "answer": ws_tg.preview_user_file(uid, arg1),
            "actions": [
                {"type": "download_file", "label": "⬇️ Unduh File", "file_id": arg1},
                {"type": "command", "label": "📌 Pin/Lepas RAG", "value": f"/rag_toggle {arg1}"},
                {"type": "command", "label": "📁 Daftar File", "value": "/daftar_file"},
            ],
        }
    if cmd == "/unduh":
        if not arg1:
            return {"skill": "workspace", "answer": "Gunakan: /unduh ID_FILE"}
        return {
            "skill": "workspace",
            "answer": f"File siap diunduh (ID: {arg1}). Klik tombol di bawah:",
            "actions": [{"type": "download_file", "label": f"⬇️ Unduh File ({arg1})", "file_id": arg1}],
        }
    if cmd == "/rename_file":
        if not arg1 or not arg2:
            return {"skill": "workspace", "answer": "Gunakan: /rename_file ID_FILE nama_baru"}
        return {"skill": "workspace", "answer": ws_tg.rename_user_file(uid, arg1, arg2)}
    if cmd == "/hapus_file":
        if not arg1:
            return {"skill": "workspace", "answer": "Gunakan: /hapus_file ID_FILE"}
        del_msg = ws_tg.delete_user_file(uid, arg1)
        return {
            "skill": "workspace",
            "answer": f"🗑️ {del_msg}",
            "actions": [
                {"type": "command", "label": "📁 Lihat Daftar File", "value": "/daftar_file"},
                
            ],
        }
    if cmd == "/hapus_folder":
        if not rest:
            return {"skill": "workspace", "answer": "Gunakan: /hapus_folder path_folder"}
        return {"skill": "workspace", "answer": ws_tg.delete_user_folder(uid, rest)}

    return None


_REEXPORT_NO_EXT_RE = re.compile(
    r"^(?:tolong\s+|coba\s+|silakan\s+|bisa\s+)?(?:buat|buatkan|bikin|bikinkan|ekspor|export|cetak|print|kirim|kirimkan|generate|proses|revisi|ulang|ulangi|ubah|ganti)"
    r"(?:\s+(?:ulang|lagi|kembali))?(?:\s+(?:file|dokumen|template|tema)(?:nya)?)?(?:\s+(?:ulang|lagi|kembali))?"
    r"(?:\s+(?:yang\s+)?(?:tadi|sebelumnya|barusan))?(?:\s+(?:pakai|dengan|menggunakan|ke|jadi)\s+(?:template|tema)\s+[a-z0-9_ -]+)?(?:\s+(?:dong|ya|aja|saja))?[.!?]*$",
    re.I,
)


def is_pure_export_command(message_text: str) -> bool:
    """Deteksi perintah ekspor/re-export murni (dengan atau tanpa ekstensi, sama dengan Bot Telegram)."""
    t = re.sub(r"\s+", " ", str(message_text or "").strip().lower())
    if not t or len(t) > 140 or ":" in t:
        return False
    if re.search(
        r"\b(tentang|mengenai|berisi|materi|soal|kode|program|outline|rangkuman|ringkasan|analisis|penjelasan|panduan)\b",
        t,
    ):
        return False
    if _REEXPORT_NO_EXT_RE.match(t):
        return True
    return bool(
        re.search(
            r"^(?:tolong\s+|coba\s+|silakan\s+|bisa\s+)?(?:buat(?:kan)?|bikin(?:kan)?|jadikan|jadi(?:kan)?|simpan(?:kan)?|ekspor|export|ubah(?:kan)?|konversi|convert|download|unduh|cetak)\s+"
            r"(?:(?:ulang|lagi|ini|itu|hasil(?:nya)?|jawaban|balasan|daftar|chat|isi\s+chat|teks|dokumen|file|tabel|slide|presentasi)(?:\s+(?:ini|itu|terakhir|tadi|sebelumnya|tersebut|di\s+atas))?\s+)*"
            r"(?:(?:dalam|ke|menjadi|sebagai|jadi|format|bentuk|file|dokumen)\s+)*"
            r"(pdf|docx|word|doc|xlsx|excel|xls|pptx|ppt|powerpoint|power\s*point|markdown|md|txt|text|jpeg|jpg|png)"
            r"(?:\s+(?:pakai|dengan|menggunakan|tema|gaya|style)?\s*template\s+[a-z0-9_ -]+)?\s*[.!?]*$",
            t,
        )
    )


def _match_document_format(text: str) -> str | None:
    formats = [
        (r"\bpdf\b", "pdf"),
        (r"\b(docx|word)\b", "docx"),
        (r"\bdoc\b", "doc"),
        (r"\b(xlsx|excel)\b", "xlsx"),
        (r"\bxls\b", "xls"),
        (r"\b(pptx|ppt|powerpoint|pitch\s+deck|power\s*point)\b", "pptx"),
        (r"\bmarkdown\b|\bmd\b", "md"),
        (r"\btxt\b|\btext\b", "txt"),
        (r"\bjpeg\b", "jpeg"),
        (r"\bjpg\b", "jpg"),
        (r"\bpng\b", "png"),
        (r"\b(presentasi|slide|salindia)(?:nya)?\b", "pptx"),
        (r"\bspreadsheet\b", "xlsx"),
    ]
    for pattern, file_format in formats:
        if re.search(pattern, text, flags=re.IGNORECASE):
            return file_format
    return None


def _detect_export_request(low_text: str) -> str | None:
    t = re.sub(r"\s+", " ", (low_text or "").strip())
    if not is_pure_export_command(t):
        return None
    return _match_document_format(t) or "__LAST__"


def automatic_upload_context_file_id(user_id: str, message: str) -> str | None:
    """Pilih unggahan terbaru milik user HANYA jika pesan benar-benar merujuk lampiran/file unggahan."""
    msg_clean = str(message or "").strip()
    if not msg_clean:
        return None

    explicit_upload_ref = re.search(
        r"\b(lampiran|terlampir|unggahan|upload|diunggah|terunggah|"
        r"file\s+(?:ini|tadi|tersebut|di\s*atas|saya|aku)|"
        r"dokumen\s+(?:ini|tadi|tersebut|di\s*atas|saya|aku)|"
        r"gambar\s+(?:ini|tadi|tersebut|di\s*atas)|"
        r"foto\s+(?:ini|tadi|tersebut|di\s*atas)|"
        r"screenshot|tangkapan\s+layar|"
        # Kata kerja review/analisis + kata tunjuk ("review ini", "cek itu")
        r"(?:review|reviu|periksa|cek(?:kan)?|bedah|koreksi|ulas(?:kan)?|ringkas(?:kan)?|analisis(?:a)?|tanggapi)\s+(?:ini|itu|yang\s+(?:diunggah|terlampir|di\s*atas))\b|"
        # Imperatif review polos di akhir pesan ("tolong review", "mohon direview ya")
        r"(?:tolong\s+|mohon\s+|bantu\s+)?(?:direview|di-review|review|reviu)\s*(?:ya|dong)?\s*$|"
        r"audio\s+(?:ini|tadi|tersebut)|rekaman\s+(?:ini|tadi|tersebut)|voice\s*note|transkrip)\b",
        msg_clean,
        flags=re.IGNORECASE,
    )
    if not explicit_upload_ref:
        is_new_creation = bool(
            re.match(
                r"^\s*(?:tolong\s+|coba\s+|silakan\s+|bantu\s+)?"
                r"(?:buat(?:kan)?|bikin(?:kan)?|susun(?:kan)?|siapkan|hasilkan|tulis(?:kan|lah)?|ekspor|export|cetak)\b",
                msg_clean,
                flags=re.IGNORECASE,
            )
        )
        if is_new_creation:
            return None
        review_target = re.search(
            r"\b(review|reviu|ulas(?:an)?|koreksi|periksa|audit|bedah|parafrase)\s+"
            r"(?:draft|draf|skripsi|proposal|tesis|disertasi|makalah|naskah|jurnal|laporan|file|dokumen|berkas)(?:nya)?\b",
            msg_clean,
            flags=re.IGNORECASE,
        )
        if not review_target:
            return None
    try:
        from app.services.workspace_service import list_files, read_file, WorkspaceError

        files = list_files(user_id, limit=100)
        uploads = [
            item for item in files
            if not str(item.get("folder_path") or "").strip().lower().startswith("hasil ai")
        ]
        uploads.sort(key=lambda item: float(item.get("modified_at") or 0.0), reverse=True)

        image_only_query = bool(
            re.search(r"\b(gambar|foto|image|photo|screenshot|tangkapan)\b", str(message or ""), flags=re.IGNORECASE)
            and not re.search(
                r"\b(skripsi|proposal|tesis|disertasi|makalah|naskah|jurnal|laporan|dokumen|pdf|docx|word|excel|xlsx|ppt|pptx)\b",
                str(message or ""),
                flags=re.IGNORECASE,
            )
        )
        for item in uploads:
            file_id = str(item.get("id") or "")
            if not file_id:
                continue
            try:
                contents = read_file(user_id, file_id, max_chars=30000)
                ext = str(contents.get("extension") or "").lower()
                if ext in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tiff", ".tif", ".heic", ".psd"}:
                    return file_id
                if not image_only_query and str(contents.get("content") or "").strip():
                    return file_id
            except (WorkspaceError, OSError, ValueError):
                continue
    except Exception:
        return None
    return None


def _infer_smart_filename(content: str, fmt: str) -> tuple[str, str]:
    low = (content or "").lower()
    if "daftar file" in low or "folder: hasil ai" in low or "/daftar_file" in low:
        base = "Daftar_File_Workspace"
        title = "Daftar File Workspace"
    elif "riwayat eksekusi automation" in low or "/automation_history" in low:
        base = "Riwayat_Eksekusi_Automation"
        title = "Riwayat Eksekusi Automation"
    elif "daftar automation tersedia" in low or "/automation" in low:
        base = "Daftar_Otomatisasi_OMAI"
        title = "Daftar Otomatisasi OM.AI"
    elif "pemakaian penyimpanan" in low or "/storage" in low:
        base = "Informasi_Penyimpanan_OMAI"
        title = "Informasi Penyimpanan OM.AI"
    else:
        lines = [ln.strip("#*•- \t") for ln in (content or "").splitlines() if ln.strip() and not ln.strip().startswith("<!--")]
        cand = lines[0] if lines else "Dokumen_OM_AI"
        if len(cand) < 8 and len(lines) > 1:
            cand = f"{cand} - {lines[1]}"
        words = re.findall(r"[A-Za-z0-9]+", cand)[:6]
        base = "_".join(words).strip("_") or "Dokumen_OM_AI"
        title = cand[:70].strip() or "Dokumen OM.AI"
    base = re.sub(r"_+", "_", base)[:48].strip("_") or "Dokumen_OM_AI"
    return title, f"{base}.{fmt}"


def try_export_last_assistant_message(
    db: Session, user: User, conv_id: str, raw_text: str, template_id: str | None = None
) -> dict[str, Any] | None:
    fmt_raw = _detect_export_request((raw_text or "").lower())
    if not fmt_raw:
        return None
    fmt = _infer_last_used_format(db, user, conv_id) if fmt_raw == "__LAST__" else fmt_raw

    latest_msg = (
        db.query(Message)
        .filter(Message.conversation_id == conv_id, Message.role == "assistant")
        .order_by(Message.created_at.desc())
        .limit(1)
        .first()
    )
    latest_clean = strip_doc_ref_markers((latest_msg.content if latest_msg else "") or "").strip()
    content = _find_last_substantive_assistant_text(db, user, conv_id)
    source_conv_id = conv_id

    if latest_msg is not None and latest_clean and not _is_valid_export_source(latest_clean):
        if _is_export_notice(latest_clean):
            pass
        elif not _looks_like_short_clarification(latest_clean) and len(latest_clean) >= 30:
            content = latest_clean
        else:
            if content and content != latest_clean:
                preview = re.sub(r"\s+", " ", content.splitlines()[0] if content.splitlines() else content)[:80]
                return {
                    "skill": "workspace",
                    "answer": (
                        "Jawaban terakhir Anda masih berupa pertanyaan/klarifikasi singkat sehingga belum bisa diekspor langsung.\n\n"
                        f"Jika yang dimaksud adalah jawaban sebelumnya (\"{preview}\"), klik tombol di bawah atau balas dengan jawaban final terlebih dahulu."
                    ),
                    "actions": [
                        {
                            "type": "command",
                            "label": f"📄 Ekspor jawaban sebelumnya ke {fmt.upper()}",
                            "value": f"/ekspor_ulang {fmt}",
                        }
                    ],
                }
            return {
                "skill": "workspace",
                "answer": (
                    "Belum ada jawaban final di percakapan ini yang dapat diekspor. "
                    "Selesaikan dulu jawaban/klarifikasi yang sedang berjalan, lalu minta ekspor kembali."
                ),
                "actions": [],
            }
    if not content:
        content, fallback_conv_id = _find_latest_substantive_answer_other_conversations(
            db, user, conv_id
        )
        if content:
            source_conv_id = fallback_conv_id or conv_id
    if not content:
        return {
            "skill": "workspace",
            "answer": (
                "Belum ada jawaban atau dokumen di percakapan ini yang dapat diekspor ulang. "
                "Buka percakapan yang memuat jawaban tersebut lalu jalankan ekspor di sana, "
                "atau kirim isi yang ingin dibuatkan file."
            ),
            "actions": [],
        }

    chosen_tpl = extract_template_from_text(raw_text) or _normalize_key(template_id or "")
    if chosen_tpl:
        content = re.sub(r"^\s*<!--\s*template\s*:[^>]+-->\s*\n?", "", content, flags=re.I)
        content = f"<!-- template: {chosen_tpl} -->\n{content}"

    from app.models.conversation import Conversation
    from app.services.document_title_helper import resolve_document_title, safe_filename_base

    fallback_title, _ = _infer_smart_filename(content, fmt)
    resolved_title = resolve_document_title(
        fallback_title,
        content,
        db=db,
        conversation_id=source_conv_id,
        pure_export_checker=is_pure_export_command,
        conv_model=Conversation,
        prefer_content=True,
    )
    title = (resolved_title or fallback_title or "Dokumen OM.AI").strip()
    safe_base = safe_filename_base(title, fallback="Dokumen_OM_AI")
    smart_filename = f"{safe_base}.{fmt}"
    file_id = secrets.token_hex(6)
    ws_tg.create_user_document(
        db=db,
        user=user,
        title=title,
        body_text=content,
        file_format=fmt,
        file_id=file_id,
    )
    tpl_note = f" · Template: {TEMPLATES[chosen_tpl]['label']}" if chosen_tpl in TEMPLATES else ""
    actions = [
        {
            "type": "download_file",
            "label": f"⬇️ Unduh {smart_filename}",
            "file_id": file_id,
            "filename": smart_filename,
        },
        *build_template_switch_actions(chosen_tpl),
        {"type": "command", "label": "📁 Daftar File", "value": "/daftar_file"},
    ]
    return {
        "skill": "workspace",
        "answer": f"✅ Dokumen berhasil dibuat dalam format {fmt.upper()}{tpl_note}:\n📄 {smart_filename}\nID File: {file_id}",
        "actions": actions,
        "doc_ref": {"file_id": file_id, "title": title, "filename": smart_filename},
    }


_DOC_REF_NOUN_RE = re.compile(
    r"\b(?:dokumen|file|berkas|draft|draf|naskah|makalah|laporan|proposal|skripsi|surat|presentasi|slide|salindia|tabel|bab|subbab|bagian)\b",
    flags=re.IGNORECASE,
)
_DOC_REF_WORD_RE = re.compile(
    r"\b(?:tadi|sebelumnya|tersebut|di\s*atas|itu|yang\s+sama|terakhir|barusan)\b",
    flags=re.IGNORECASE,
)
_DOC_REVISION_VERB_RE = re.compile(
    r"\b(?:revisi|revisikan|perbaiki|diperbaiki|lengkapi|dilengkapi|tambah(?:kan)?|tambahkan|sisip(?:kan)?|ubah|ganti|perbarui|update|lanjut(?:kan)?|koreksi|edit)\b",
    flags=re.IGNORECASE,
)
_DOC_TITLE_STOPWORDS = {
    "dokumen", "file", "berkas", "draft", "draf", "naskah", "makalah",
    "laporan", "proposal", "skripsi", "surat", "presentasi", "slide",
    "salindia", "tabel", "bab", "bagian", "subbab", "revisi", "revisikan",
    "perbaiki", "tambahkan", "tambah", "lengkapi", "ubah", "ganti",
    "perbarui", "update", "terbaru", "tadi", "sebelumnya", "tersebut",
    "diatas", "sama", "untuk", "dengan", "dari", "yang", "dan", "atau",
    "barusan", "terakhir", "yang", "pada", "ke", "di", "dalam", "tolong",
    "mohon", "coba", "silakan", "bisa", "buat", "buatkan", "bikin",
}


def resolve_referenced_generated_doc(
    user_id: str,
    message: str,
    history: list,
    *,
    db: Session | None = None,
    conversation_id: str | None = None,
) -> str | None:
    """Resolve dokumen AI tersimpan dari percakapan aktif yang dirujuk pesan pengguna.

    Urutan pencocokan: judul/nama file yang disebut di pesan, lalu dokumen
    bertanda terbaru di percakapan ini. Hanya cocok bila file masih ada dan
    terbaca di Workspace pengguna; tidak pernah mencari lintas percakapan.
    """
    text = str(message or "").strip()
    if not text or (not history and not (db is not None and conversation_id)):
        return None
    candidates: list[dict] = []
    seen: set[str] = set()
    if db is not None and conversation_id:
        source_messages = (
            db.query(Message)
            .filter(
                Message.conversation_id == conversation_id,
                Message.role == "assistant",
            )
            .order_by(Message.created_at.desc())
            .limit(50)
            .all()
        )
    else:
        source_messages = [
            msg for msg in reversed(list(history or []))
            if getattr(msg, "role", "") == "assistant"
        ]
    for msg in source_messages:
        for marker in reversed(extract_doc_ref_markers(getattr(msg, "content", "") or "")):
            if marker["id"] in seen:
                continue
            seen.add(marker["id"])
            candidates.append(marker)
    if not candidates:
        return None

    low = text.lower()
    msg_tokens = [
        w for w in re.findall(r"[a-z0-9_]{3,}", low)
        if w not in _DOC_TITLE_STOPWORDS
    ]
    title_hit: dict | None = None
    if msg_tokens:
        for cand in candidates:
            hay_raw = f"{cand.get('title', '')} {cand.get('filename', '')}".lower()
            if not hay_raw.strip():
                continue
            hay_tokens = {
                t for t in re.findall(r"[a-z0-9_]{3,}", hay_raw)
                if t not in _DOC_TITLE_STOPWORDS
            }
            title_low = cand.get("title", "").lower().strip()
            phrase_hit = bool(title_low and len(title_low) >= 5 and title_low in low)
            distinctive_token = any(
                len(w) >= 5 and (w in hay_raw or w in hay_tokens)
                for w in msg_tokens
            )
            shared_tokens = [w for w in msg_tokens if w in hay_tokens]
            if phrase_hit or distinctive_token or len(shared_tokens) >= 2:
                title_hit = cand
                break

    has_ref_word = bool(_DOC_REF_WORD_RE.search(low))
    has_doc_noun = bool(_DOC_REF_NOUN_RE.search(low))
    has_revision_verb = bool(_DOC_REVISION_VERB_RE.search(low))
    explicit_doc_ref = has_ref_word and (has_doc_noun or has_revision_verb)
    revision_pair = has_revision_verb and has_doc_noun
    if not (title_hit or explicit_doc_ref or revision_pair):
        return None

    ordered = ([title_hit] if title_hit else []) + [
        c for c in candidates if not title_hit or c["id"] != title_hit["id"]
    ]
    try:
        from app.services.workspace_service import read_file, WorkspaceError
    except ImportError:
        return None
    for cand in ordered:
        try:
            read_file(str(user_id), cand["id"], max_chars=64)
        except (WorkspaceError, OSError, ValueError):
            continue
        return cand["id"]
    return None


def detect_document_request(message: str) -> tuple[str, str] | None:
    """Deteksi permintaan pembuatan dokumen dan format output (Web & Telegram)."""
    value = str(message or "").strip()
    if not value:
        return None

    intent = re.search(
        r"\b(buat(?:kan|lah)?|bikin(?:kan|lah)?|susun(?:kan|lah)?|siapkan|hasilkan|jadikan(?:kan)?|"
        r"jadi(?:kan)?|ekspor|export|convert|konversi|ubah(?:kan)?|"
        r"simpan(?:kan)?|review|reviu|ulas|analisis|analisa|ringkas|rangkum|koreksi|evaluasi|bedah|rekap|tulis(?:kan|lah)?|"
        r"tambah(?:kan)?|sisip(?:kan)?|lengkapi|perbaiki|revisi|update|perbarui|masukkan|sertakan)\b",
        value,
        flags=re.IGNORECASE,
    )
    document = re.search(
        r"\b(dokumen|laporan|surat|proposal|makalah|"
        r"artikel|notulen|resume|cv|daftar|tabel|"
        r"presentasi|slide|salindia|spreadsheet|brosur|file|berkas)(?:nya)?\b",
        value,
        flags=re.IGNORECASE,
    )
    format_only = re.search(
        r"\b(chat di atas|isi chat|jawaban (?:di )?atas|hasil (?:di )?atas|"
        r"dokumen (?:di )?atas|file (?:di )?atas|makalah (?:di )?atas|laporan (?:di )?atas|proposal (?:di )?atas|"
        r"percakapan (?:di )?atas|balasan (?:di )?atas)\b",
        value,
        flags=re.IGNORECASE,
    )
    explicit_format = re.search(
        r"\b(pdf|docx|word|doc|xlsx|excel|xls|pptx|powerpoint|power\s*point|ppt|markdown|md|txt|jpeg|jpg|png)\b",
        value,
        flags=re.IGNORECASE,
    )

    pure_export = bool(explicit_format) and is_pure_export_command(value)
    if not pure_export and (not intent or not (document or format_only or explicit_format)):
        return None

    if re.match(r"^\s*(cara|bagaimana|tutorial|langkah)", value, flags=re.IGNORECASE):
        return None

    if not explicit_format and not format_only:
        explicit_file_verb = re.search(
            r"\b(buat(?:kan|lah)?|bikin(?:kan|lah)?|susun(?:kan|lah)?|siapkan|hasilkan|simpan(?:kan)?|ekspor|export)\b",
            value,
            flags=re.IGNORECASE,
        )
        explicit_file_noun = re.search(
            r"\b(file|berkas|dokumen|presentasi|slide|salindia|spreadsheet)(?:nya)?\b",
            value,
            flags=re.IGNORECASE,
        )
        if not (explicit_file_verb and explicit_file_noun):
            return None

    selected_format = _match_document_format(value) or "docx"

    explicit_title = re.search(r"\bjudul\s*:\s*(.+)", value, flags=re.IGNORECASE)
    from app.services.document_title_helper import extract_title_from_prompt

    prompt_topic = None if pure_export else extract_title_from_prompt(value)
    if explicit_title:
        title = explicit_title.group(1).strip().splitlines()[0][:100]
    elif prompt_topic:
        title = prompt_topic
    elif document:
        title_match = document.group(1)
        title = title_match.capitalize()
        if title.lower() in {"dokumen", "file", "berkas"}:
            title = "Dokumen_AI"
    else:
        title = "Jawaban_Chat"

    return selected_format, title


_detect_document_request = detect_document_request
