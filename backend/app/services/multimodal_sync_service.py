"""Layanan Input Multimoda (Voice Note, OCR Gambar) & Sinkronisasi Thread Web-Telegram."""

import html
import json
import re
from datetime import timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.models.conversation import Conversation, Message
from app.models.telegram_central_link import TelegramCentralLink
from app.services.document_service import STORAGE_DIR

WIT_TZ = ZoneInfo("Asia/Jayapura")
SYNC_PREFS_DIR = STORAGE_DIR / "sync_prefs"


# ==============================================================================
# 1. Ekstraksi ID & Transkrip Audio / Voice Note
# ==============================================================================
def extract_uploaded_file_id_from_reply(reply_text: str) -> str:
    m = re.search(r"(?m)^ID:\s*([a-zA-Z0-9_-]{6,32})\s*$", str(reply_text or ""))
    return m.group(1).strip() if m else ""


def read_clean_audio_transcript(user_id: str, file_id: str) -> str:
    """Baca teks transkrip audio dari Workspace dan bersihkan header label internal."""
    if not file_id:
        return ""
    try:
        from app.services.workspace_service import read_file
        res = read_file(str(user_id), str(file_id), max_chars=24000)
        raw = str(res.get("content") or "").strip()
    except Exception:
        return ""

    if not raw:
        return ""
    cleaned = re.sub(r"^\[Transkrip Audio:[^\]]*\]\s*", "", raw, flags=re.IGNORECASE).strip()
    return cleaned


# ==============================================================================
# 2. Prompt Spesialis OCR Gambar & Olah Rekaman Audio
# ==============================================================================
IMAGE_ACTION_SPECS: dict[str, dict[str, Any]] = {
    "ana": {
        "label": "Analisis Visual Gambar",
        "doc_format": None,
        "title_prefix": "Analisis Gambar",
        "prompt": (
            "Amati gambar terlampir secara menyeluruh. Jelaskan isi visual utama, objek/grafik/data penting, "
            "teks yang terbaca di dalamnya, serta berikan analisis dan poin tindak lanjut yang relevan."
        ),
    },
    "ocr": {
        "label": "Ekstraksi Teks (OCR)",
        "doc_format": None,
        "title_prefix": "Hasil OCR Gambar",
        "prompt": (
            "Lakukan ekstraksi teks (OCR) secara akurat dan utuh dari gambar terlampir. "
            "Salin seluruh teks, angka, tabel, atau catatan yang terbaca dengan mempertahankan urutan dan strukturnya. "
            "Jangan mengarang teks yang tidak terlihat."
        ),
    },
    "xls": {
        "label": "Konversi Tabel Gambar ke Excel",
        "doc_format": "xlsx",
        "title_prefix": "Ekstrak Tabel Gambar",
        "prompt": (
            "Ekstrak seluruh data tabel, daftar item, angka, struk, atau rekap pada gambar terlampir "
            "ke dalam format tabel Markdown yang sangat rapi untuk diekspor menjadi file Excel (.xlsx). "
            "Sertakan judul dokumen `# ...`, header kolom yang jelas, semua baris data sesuai gambar, "
            "dan ringkasan total apabila terdapat nilai numerik."
        ),
    },
    "doc": {
        "label": "Konversi Isi Gambar ke Word",
        "doc_format": "docx",
        "title_prefix": "Dokumen Hasil OCR Gambar",
        "prompt": (
            "Transkripsikan dan rapikan seluruh teks, poin catatan, atau isi dokumen pada gambar terlampir "
            "menjadi naskah dokumen terstruktur siap cetak dalam format Word (.docx). "
            "Sertakan judul utama `# ...`, subbab yang rapi, serta pertahankan seluruh data akurat dari gambar."
        ),
    },
}

AUDIO_ACTION_SPECS: dict[str, dict[str, Any]] = {
    "sum": {
        "label": "Ringkasan & Notulen Audio",
        "doc_format": None,
        "title_prefix": "Ringkasan Audio",
        "prompt": (
            "Berdasarkan transkrip rekaman audio terlampir, susun:\n"
            "1. Ringkasan Eksekutif & Topik Utama\n"
            "2. Poin-Poin Pembahasan Penting\n"
            "3. Keputusan & Daftar Tindak Lanjut (Action Items)"
        ),
    },
    "doc": {
        "label": "Ekspor Transkrip Rapi ke Word",
        "doc_format": "docx",
        "title_prefix": "Transkrip & Notulen Audio",
        "prompt": (
            "Susun dokumen lengkap dalam format Word (.docx) dari transkrip audio terlampir yang mencakup:\n"
            "1. Ringkasan Inti Rekaman\n"
            "2. Poin Penting & Tindak Lanjut\n"
            "3. Transkrip Lengkap yang Sudah Dirapikan Ejaan dan Paragrafnya (tanpa mengubah makna asli)."
        ),
    },
    "pdf": {
        "label": "Ekspor Notulen Audio ke PDF",
        "doc_format": "pdf",
        "title_prefix": "Notulen Rekaman Audio",
        "prompt": (
            "Susun laporan notulen resmi siap cetak dalam format PDF dari transkrip audio terlampir yang mencakup:\n"
            "1. Ringkasan Eksekutif\n"
            "2. Rincian Pembahasan Utama\n"
            "3. Kesimpulan & Rencana Tindak Lanjut\n"
            "4. Lampiran Transkrip Rapi."
        ),
    },
}


def build_image_action_links_html(bot_username: str, file_id: str) -> str:
    bot = (bot_username or "OmAIuser_bot").strip().lstrip("@")
    fid = str(file_id or "").strip()
    return (
        "⚡ <b>Aksi Cepat Gambar (1-Klik):</b>\n"
        f'<a href="https://t.me/{bot}?start=img_ana_{fid}">[ 🔍 Analisis Gambar ]</a>  '
        f'<a href="https://t.me/{bot}?start=img_ocr_{fid}">[ 📝 Ekstrak Teks OCR ]</a>\n'
        f'<a href="https://t.me/{bot}?start=img_xls_{fid}">[ 📊 Tabel → Excel ]</a>  '
        f'<a href="https://t.me/{bot}?start=img_doc_{fid}">[ 📄 Dokumen → Word ]</a>'
    )


def build_audio_action_links_html(bot_username: str, file_id: str) -> str:
    bot = (bot_username or "OmAIuser_bot").strip().lstrip("@")
    fid = str(file_id or "").strip()
    return (
        "⚡ <b>Aksi Cepat Rekaman Audio (1-Klik):</b>\n"
        f'<a href="https://t.me/{bot}?start=aud_sum_{fid}">[ 📋 Ringkas & Notulen ]</a>\n'
        f'<a href="https://t.me/{bot}?start=aud_doc_{fid}">[ 📄 Transkrip → Word ]</a>  '
        f'<a href="https://t.me/{bot}?start=aud_pdf_{fid}">[ 📑 Notulen → PDF ]</a>'
    )


# ==============================================================================
# 3. Sinkronisasi Penuh Thread Percakapan Web <-> Telegram
# ==============================================================================
def _sync_pref_file(user_id: str) -> Path:
    safe = re.sub(r"[^a-zA-Z0-9_-]", "", str(user_id or ""))
    SYNC_PREFS_DIR.mkdir(parents=True, exist_ok=True)
    return SYNC_PREFS_DIR / f"{safe}.json"


def is_auto_sync_enabled(user_id: str) -> bool:
    fp = _sync_pref_file(user_id)
    if not fp.exists():
        return True
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
        return bool(data.get("auto_sync_web_telegram", True))
    except Exception:
        return True


def set_auto_sync_enabled(user_id: str, enabled: bool) -> bool:
    fp = _sync_pref_file(user_id)
    tmp = fp.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"auto_sync_web_telegram": bool(enabled)}, indent=2),
        encoding="utf-8",
    )
    tmp.replace(fp)
    return bool(enabled)


def purge_user_sync_prefs(user_id: str) -> None:
    try:
        _sync_pref_file(user_id).unlink(missing_ok=True)
    except OSError:
        pass


def sync_telegram_link_conversation(
    db: Session,
    user_id: str,
    conversation_id: str,
    *,
    force: bool = False,
) -> bool:
    """Selaraskan thread aktif Telegram ke percakapan Web saat auto-sync aktif."""
    if not force and not is_auto_sync_enabled(user_id):
        return False

    link = (
        db.query(TelegramCentralLink)
        .filter(
            TelegramCentralLink.user_id == str(user_id),
            TelegramCentralLink.is_active.is_(True),
        )
        .first()
    )
    if link is None:
        return False
    if str(link.conversation_id or "") == str(conversation_id):
        return True

    link.conversation_id = str(conversation_id)
    try:
        db.commit()
        return True
    except Exception:
        db.rollback()
        return False


def get_telegram_sync_status(db: Session, user_id: str) -> dict[str, Any]:
    link = (
        db.query(TelegramCentralLink)
        .filter(
            TelegramCentralLink.user_id == str(user_id),
            TelegramCentralLink.is_active.is_(True),
        )
        .first()
    )
    active_conv = None
    if link and link.conversation_id:
        conv = db.get(Conversation, link.conversation_id)
        if conv and str(conv.user_id) == str(user_id):
            active_conv = {
                "id": conv.id,
                "title": conv.title,
                "updated_at": conv.updated_at.isoformat() if conv.updated_at else None,
            }
    return {
        "telegram_linked": link is not None,
        "telegram_username": link.telegram_username if link else None,
        "auto_sync_enabled": is_auto_sync_enabled(user_id),
        "active_telegram_conversation_id": link.conversation_id if link else None,
        "active_telegram_conversation": active_conv,
    }


def _fmt_wit(dt) -> str:
    if not dt:
        return "-"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(WIT_TZ).strftime("%d-%m-%Y %H:%M WIT")


def detect_conversation_source(db: Session, conversation_id: str) -> str:
    """Deteksi apakah percakapan berasal dari sesi Telegram atau Web Chat."""
    try:
        from app.models.telegram_central_update import TelegramCentralUpdate

        has_tg = (
            db.query(TelegramCentralUpdate.id)
            .join(
                Message,
                TelegramCentralUpdate.assistant_message_id == Message.id,
            )
            .filter(Message.conversation_id == str(conversation_id))
            .first()
            is not None
        )
        return "telegram" if has_tg else "web"
    except Exception:
        return "web"


_ID_MONTHS = (
    "Jan", "Feb", "Mar", "Apr", "Mei", "Jun",
    "Jul", "Agu", "Sep", "Okt", "Nov", "Des",
)


def _fmt_wit_compact(dt: Any) -> str:
    if dt is None:
        return "-"
    try:
        if getattr(dt, "tzinfo", None) is None:
            dt = dt.replace(tzinfo=timezone.utc)
        local_dt = dt.astimezone(WIT_TZ)
        mon = _ID_MONTHS[local_dt.month - 1]
        return f"{local_dt.day:02d} {mon}, {local_dt.strftime('%H:%M')} WIT"
    except Exception:
        return _fmt_wit(dt)


def _find_duplicate_conversation_ids(
    db: Session,
    user_id: str,
    active_conv_id: str | None = None,
) -> list[str]:
    convs = (
        db.query(Conversation)
        .filter(Conversation.user_id == str(user_id))
        .order_by(Conversation.updated_at.desc())
        .all()
    )
    seen_titles: set[str] = set()
    dup_ids: list[str] = []
    active_str = str(active_conv_id or "")
    if active_str:
        for c in convs:
            if str(c.id) == active_str:
                norm = " ".join(str(c.title or "").lower().split())
                if norm:
                    seen_titles.add(norm)
                break
    for c in convs:
        cid = str(c.id)
        if cid == active_str:
            continue
        norm = " ".join(str(c.title or "").lower().split())
        if not norm:
            continue
        if norm in seen_titles:
            dup_ids.append(cid)
        else:
            seen_titles.add(norm)
    return dup_ids


def cleanup_duplicate_conversations(
    db: Session,
    user_id: str,
    active_conv_id: str | None = None,
) -> int:
    dup_ids = _find_duplicate_conversation_ids(db, user_id, active_conv_id)
    if not dup_ids:
        return 0
    try:
        from app.models.database import Base
        for mapper in Base.registry.mappers:
            cls = mapper.class_
            if cls in (Conversation, Message):
                continue
            col = getattr(cls, "conversation_id", None)
            if col is not None:
                try:
                    db.query(cls).filter(col.in_(dup_ids)).update(
                        {"conversation_id": None},
                        synchronize_session=False,
                    )
                except Exception:
                    pass
    except Exception:
        pass
    db.query(Message).filter(Message.conversation_id.in_(dup_ids)).delete(
        synchronize_session=False
    )
    deleted = (
        db.query(Conversation)
        .filter(
            Conversation.user_id == str(user_id),
            Conversation.id.in_(dup_ids),
        )
        .delete(synchronize_session=False)
    )
    db.commit()
    return int(deleted or 0)


def build_unified_conversations_payload(
    db: Session,
    user_id: str,
    active_conv_id: str | None,
    bot_username: str,
    limit: int = 5,
    page: int = 1,
) -> tuple[str, dict[str, Any]]:
    """Bangun teks HTML ringkas (5 sesi/halaman) & tombol navigasi Riwayat Chat."""
    bot = (bot_username or "OmAIuser_bot").strip().lstrip("@")
    per_page = max(1, min(int(limit or 5), 10))
    base_q = db.query(Conversation).filter(Conversation.user_id == str(user_id))
    total_count = base_q.count()
    total_pages = max(1, (total_count + per_page - 1) // per_page)
    cur_page = max(1, min(int(page or 1), total_pages))
    offset = (cur_page - 1) * per_page

    convs = (
        base_q.order_by(Conversation.updated_at.desc())
        .offset(offset)
        .limit(per_page)
        .all()
    )
    auto_sync = is_auto_sync_enabled(user_id)
    sync_state = "AKTIF" if auto_sync else "NONAKTIF"
    toggle_label = "🔄 Auto-Sync: ON" if auto_sync else "⏸️ Auto-Sync: OFF"
    dup_count = len(_find_duplicate_conversation_ids(db, user_id, active_conv_id))

    if not convs:
        text = (
            "📚 <b>RIWAYAT CHAT TERPADU</b>\n"
            f"🔄 Auto-Sync Web ↔ Telegram: <b>{sync_state}</b>\n\n"
            "Belum ada percakapan tersimpan."
        )
        markup = {
            "inline_keyboard": [
                [
                    {"text": "➕ Chat Baru", "callback_data": "cnew"},
                    {"text": toggle_label, "callback_data": "csync:toggle"},
                ]
            ]
        }
        return text, markup

    lines = [
        "📚 <b>RIWAYAT CHAT TERPADU</b>",
        f"🔄 Auto-Sync Web ↔ Telegram: <b>{sync_state}</b>",
        "",
    ]

    for idx, conv in enumerate(convs, start=offset + 1):
        raw_title = " ".join(str(conv.title or "Percakapan").split())
        short_title = (
            raw_title[:42].rstrip() + "..."
            if len(raw_title) > 42
            else raw_title
        )
        title = html.escape(short_title)
        ts = _fmt_wit_compact(conv.updated_at)
        msg_cnt = (
            db.query(Message)
            .filter(Message.conversation_id == conv.id)
            .count()
        )
        src = detect_conversation_source(db, str(conv.id))
        src_label = "📱 Telegram" if src == "telegram" else "🌐 Web"
        is_active = str(conv.id) == str(active_conv_id or "")
        sw_url = f"https://t.me/{bot}?start=c_sw_{conv.id}"

        if is_active:
            lines.append(
                f"✅ <b>{idx}. {title}</b>\n"
                f"   🕒 {ts} • {src_label} • {msg_cnt} pesan • <i>Sedang Aktif</i>\n"
            )
        else:
            lines.append(
                f"<b>{idx}. {title}</b>\n"
                f"   🕒 {ts} • {src_label} • {msg_cnt} pesan • "
                f'<a href="{sw_url}">[ Muat ]</a>\n'
            )

    kb_rows: list[list[dict[str, str]]] = []
    if total_pages > 1:
        nav_row: list[dict[str, str]] = []
        if cur_page > 1:
            nav_row.append(
                {"text": "⬅️ Sebelumnya", "callback_data": f"cpage:{cur_page - 1}"}
            )
        nav_row.append(
            {"text": f"Hal {cur_page}/{total_pages}", "callback_data": "cnoop"}
        )
        if cur_page < total_pages:
            nav_row.append(
                {"text": "Berikutnya ➡️", "callback_data": f"cpage:{cur_page + 1}"}
            )
        kb_rows.append(nav_row)

    kb_rows.append([
        {"text": "➕ Chat Baru", "callback_data": "cnew"},
        {"text": toggle_label, "callback_data": "csync:toggle"},
    ])
    if dup_count > 0:
        kb_rows.append([
            {
                "text": f"🧹 Hapus Duplikat ({dup_count})",
                "callback_data": "cdedup",
            }
        ])

    return "\n".join(lines).strip(), {"inline_keyboard": kb_rows}


def format_unified_conversations_html(
    db: Session,
    user_id: str,
    active_conv_id: str | None,
    bot_username: str,
    limit: int = 10,
) -> str:
    """Kompatibilitas pemanggil lama yang hanya membutuhkan teks HTML."""
    text, _ = build_unified_conversations_payload(
        db=db,
        user_id=user_id,
        active_conv_id=active_conv_id,
        bot_username=bot_username,
        limit=limit,
    )
    return text
