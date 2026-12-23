import asyncio
"""Telegram bot pusat ONE MASTER AI.

Router ini berdampingan dengan sistem Telegram per-user yang lama.
Tidak mengubah webhook, token, atau data bot lain.
"""

import fcntl
import hashlib
import html
import os
import json
import secrets
import re
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy import and_, or_, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.api.routes_auth import build_user_info
from app.api.routes_chat import (
    ChatRequest,
    _chat_impl,
    _mark_reservation_needs_review,
)
from app.api.routes_automation import (
    AutomationExecuteRequest,
    list_available_workflows,
    execute_automation_workflow,
    list_my_executions,
)
from app.core.config import (
    OMAI_TELEGRAM_BOT_TOKEN,
    OMAI_TELEGRAM_BOT_USERNAME,
    OMAI_TELEGRAM_WEBHOOK_SECRET,
)
from app.models.conversation import Conversation, Message
from app.models.database import SessionLocal, engine, get_db
from app.models.telegram_action_nonce import TelegramActionNonce
from app.models.telegram_central_link import TelegramCentralLink
from app.models.telegram_central_update import TelegramCentralUpdate
from app.models.telegram_followup_job import TelegramFollowupJob
from app.models.telegram_qa_state import TelegramQaState
from app.models.token_reservation import TokenReservation
from app.models.token_reservation_result import TokenReservationResult
from app.models.user import User
from app.models.subscription import (
    SubscriptionPlan,
    TokenWallet,
    UserSubscription,
)
from app.models.topup import TopUpRequest
from app.services.quota_service import WIT, daily_token_usage
from app.services.token_counter import estimate_tokens
from app.services.token_service import wit_now
from app.services.telegram_bot_updates import claim_telegram_bot_update
from app.services.telegram_workspace_service import (
    WorkspaceError,
    workspace_menu_text,
    list_user_files,
    search_user_files,
    list_user_folders,
    create_user_folder,
    rename_user_folder,
    delete_user_folder,
    storage_user_info,
    preview_user_file,
    get_user_file_extension,
    send_user_image_preview,
    rename_user_file,
    delete_user_file,
    upload_telegram_document,
    send_user_file,
    create_user_document,
    send_generated_document,
)


from app.services.document_title_helper import resolve_document_title

def _format_insufficient_token_telegram_html(
    db: Session,
    user: User,
    exc: HTTPException,
) -> str | None:
    """Bangun pesan HTML informatif jika kegagalan disebabkan saldo token / kuota tidak cukup."""
    detail_raw = str(getattr(exc, "detail", "") or "").strip()
    detail_low = detail_raw.lower()
    is_quota_err = exc.status_code == 429 or any(
        kw in detail_low
        for kw in (
            "saldo",
            "token",
            "kuota",
            "batas harian",
            "batas pemakaian",
            "top up",
            "topup",
            "insufficient",
            "tidak mencukupi",
            "tidak cukup",
            "utang",
        )
    )
    if not is_quota_err:
        return None

    bal = 0
    h_txt = "-"
    try:
        w = db.query(TokenWallet).filter(TokenWallet.user_id == user.id).first()
        bal = int(w.topup_balance or 0) if w else 0
        dl, du = daily_token_usage(db, user)
        if dl is not None:
            dr = max(0, dl - du)
            h_txt = f"{dr:,} / {dl:,} token".replace(",", ".")
        else:
            h_txt = "Tanpa batas"
    except Exception:
        pass

    b_txt = (
        f"-{abs(bal):,} token (Utang)".replace(",", ".")
        if bal < 0
        else f"{bal:,} token".replace(",", ".")
    )
    is_never_topup = "belum memiliki paket aktif" in detail_low
    is_daily_limit = (
        not is_never_topup
        and ("batas harian" in detail_low or "batas pemakaian token harian" in detail_low)
        and "saldo top up" not in detail_low
    )

    if is_never_topup:
        header = "🪙 <b>Aktifkan Paket & Saldo Token</b>"
    elif is_daily_limit:
        header = "⚠️ <b>Batas Pemakaian Token Harian Tercapai</b>"
    else:
        header = "⚠️ <b>Saldo Token Tidak Cukup</b>"
    reason_line = (
        html.escape(detail_raw)
        if detail_raw
        else "Saldo token Anda tidak mencukupi untuk memproses permintaan ini."
    )
    return (
        f"{header}\n\n"
        f"{reason_line}\n\n"
        f"💰 <b>Saldo Token Saat Ini:</b> {b_txt}\n"
        f"📊 <b>Sisa Batas Harian:</b> {h_txt}\n\n"
        "💡 Silakan lakukan <b>Top Up Token</b> di Web App (https://onemaster.ai.id) "
        "atau tekan menu <b>🪙 Token & TopUp</b> di bawah untuk melihat status paket Anda."
    )


router = APIRouter(
    prefix="/api/v1/telegram-central",
    tags=["telegram-central"],
)

LINK_CODE_MINUTES = 15


def _normalize_export_typos(message_text: str) -> str:
    """Normalisasi typo ringan format file & akhiran -nya (mis. 'pddfnya' -> 'pdf')."""
    s = str(message_text or "")
    s = re.sub(r"\b(?:p+d+f+|pddf|pdff)(?:nya)?\b", "pdf", s, flags=re.IGNORECASE)
    s = re.sub(
        r"\b(docx|word|doc|xlsx|excel|xls|pptx|powerpoint|ppt|markdown|md|txt|text|jpeg|jpg|png)nya\b",
        r"\1",
        s,
        flags=re.IGNORECASE,
    )
    return s


def _is_pure_export_command(message_text: str) -> bool:
    """Deteksi perintah ekspor murni (mis. 'Buat dalam pdf', 'buat ulang pdf nya') tanpa instruksi ubah isi."""
    normalized = _normalize_export_typos(message_text).lower().strip()
    if not normalized or len(normalized) > 90:
        return False
    if re.search(
        r"\b(ringkas|rangkum|perbaiki|revisi|ubah isi|tambahkan|hapus|terjemahkan|translate|buat baru|tentang|mengenai|bahas|analisis|analisa|evaluasi|periksa|koreksi|telaah|audit|reviu)\b",
        normalized,
    ):
        return False
    normalized = re.sub(
        r"\b(?:hasil\s+review|review\s+(?:tadi|sebelumnya|di\s*atas|diatas|tersebut|lama))\b",
        "reviewnya",
        normalized,
    )
    filler = {
        "buat", "buatkan", "jadikan", "ubah", "konversi", "export", "ekspor",
        "simpan", "cetak", "kirim", "kirimkan", "format", "versi", "dalam", "bentuk", "ke",
        "jadi", "menjadi", "sebagai", "file", "filenya", "berkas", "berkasnya",
        "dokumen", "dokumennya", "ulang", "ulangi", "lagi", "kembali", "barusan",
        "pdf", "docx", "word", "doc", "excel", "xlsx", "xls",
        "ppt", "pptx", "powerpoint", "markdown", "md", "txt", "text",
        "jpg", "jpeg", "png", "bikin", "bikinkan", "convert", "generate", "proses",
        "tolong", "mohon", "bisa", "coba", "minta", "silakan", "chat", "isi", "percakapan",
        "di", "atas", "diatas", "tersebut", "tadi", "sebelumnya", "hasil",
        "hasilnya", "jawaban", "jawabannya", "reviewnya",
        "ini", "itu", "nya", "dong", "ya", "aja", "saja", "please", "yang", "dari", "untuk", "langsung",
    }
    if not re.search(
        r"\b(pdf|docx|word|doc|xlsx|excel|xls|pptx|powerpoint|power\s*point|ppt|markdown|md|txt|text|jpeg|jpg|png)\b",
        normalized,
    ):
        return False
    words = re.findall(r"[a-z0-9]+", normalized)
    if not words:
        return False
    remaining = [w for w in words if w not in filler]
    return len(remaining) == 0


def _utc_now() -> datetime:
    return datetime.utcnow()


_ACTION_NONCE_TTL_SECONDS = 180


def _issue_action_nonce(db: Session, action: str, user_id: str) -> str:
    nonce = secrets.token_urlsafe(16)
    now = _utc_now()
    db.add(
        TelegramActionNonce(
            nonce=nonce,
            action=str(action),
            user_id=str(user_id),
            expires_at=now + timedelta(seconds=_ACTION_NONCE_TTL_SECONDS),
            created_at=now,
        )
    )
    db.commit()
    return nonce


def _consume_action_nonce(
    db: Session,
    nonce: str,
    action: str,
    user_id: str,
) -> bool:
    nonce_clean = (nonce or "").strip()
    if not nonce_clean or len(nonce_clean) > 64:
        return False
    now = _utc_now()
    row = (
        db.query(TelegramActionNonce)
        .filter(TelegramActionNonce.nonce == nonce_clean)
        .with_for_update()
        .first()
    )
    if row is None:
        return False
    if row.action != str(action) or str(row.user_id) != str(user_id):
        return False
    if row.used_at is not None or row.expires_at <= now:
        return False
    row.used_at = now
    db.commit()
    return True


def _hash_code(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _automatic_upload_context_file_id(user_id: str, message: str) -> str | None:
    """Pilih unggahan terbaru milik user hanya saat pesan jelas merujuk file lama."""
    msg_str = str(message or "")
    # Jika user meminta membuat dokumen/surat baru tanpa rujukan eksplisit ke unggahan lama, jangan tarik gambar/file lama
    is_new_creation = bool(
        re.search(r"^\s*(?:tolong\s+|coba\s+)?(?:buat(?:kan)?|bikin|susun|siapkan|tulis(?:kan|lah)?)\b", msg_str, flags=re.IGNORECASE)
        and not re.search(r"\b(diunggah|terunggah|unggahan|upload|lampiran|tadi|sebelumnya|di atas|tersebut|ini)\b", msg_str, flags=re.IGNORECASE)
    )
    if is_new_creation:
        return None

    reference = re.search(
        r"\b(berkas|file|lampiran|unggahan|upload|"
        r"diunggah|terunggah|gambar|foto|image|photo|screenshot|tangkapan|review|reviu|ulas(?:an)?|koreksi|periksa|cek|analisis|analisa|ringkas(?:an)?|rangkum(?:an)?|baca|bedah|evaluasi|revisi|perbaiki|parafrase|terjemah(?:kan)?)\b",
        msg_str,
        flags=re.IGNORECASE,
    )
    if not reference:
        return None

    try:
        from app.services.workspace_service import list_files

        files = list_files(user_id, limit=100)
        uploads = [
            item for item in files
            if not str(item.get("folder_path") or "").strip().lower().startswith("hasil ai")
        ]
        uploads.sort(
            key=lambda item: float(item.get("modified_at") or 0.0),
            reverse=True,
        )

        image_only_query = bool(
            re.search(r"\b(gambar|foto|image|photo|screenshot|tangkapan)\b", str(message or ""), flags=re.IGNORECASE)
            and not re.search(r"\b(skripsi|proposal|tesis|disertasi|makalah|naskah|jurnal|laporan|dokumen|pdf|docx|word|excel|xlsx|ppt|pptx)\b", str(message or ""), flags=re.IGNORECASE)
        )

        for item in uploads:
            file_id = str(item.get("id") or "")
            if not file_id:
                continue

            try:
                from app.services.workspace_service import read_file, WorkspaceError
                contents = read_file(user_id, file_id, max_chars=30000)
                ext = str(contents.get("extension") or "").lower()
                if ext in {".jpg", ".jpeg", ".png"}:
                    return file_id
                if not image_only_query and str(contents.get("content") or "").strip():
                    return file_id
            except (WorkspaceError, OSError, ValueError):
                continue

    except Exception:
        return None

    return None


def _norm_fname(name: str) -> str:
    return re.sub(r"[\s_\-]+", "", str(name or "").strip().lower())


def _telegram_audio_doc_from_message(msg: dict) -> dict | None:
    """Bangun payload dokumen standar dari objek audio atau voice Telegram."""
    if not isinstance(msg, dict):
        return None
    mime_map = {
        "audio/mpeg": ".mp3",
        "audio/mp3": ".mp3",
        "audio/mp4": ".m4a",
        "audio/x-m4a": ".m4a",
        "audio/m4a": ".m4a",
        "audio/wav": ".wav",
        "audio/x-wav": ".wav",
        "audio/ogg": ".ogg",
        "audio/opus": ".ogg",
        "audio/webm": ".webm",
        "audio/flac": ".flac",
        "audio/x-flac": ".flac",
    }
    audio_obj = msg.get("audio")
    if isinstance(audio_obj, dict) and audio_obj.get("file_id"):
        uid = str(audio_obj.get("file_unique_id") or "audio")[:24]
        raw_fn = str(audio_obj.get("file_name") or "").strip()
        mime = str(audio_obj.get("mime_type") or "").lower().split(";")[0].strip()
        ext = Path(raw_fn).suffix.lower() if raw_fn else ""
        if ext not in {".mp3", ".wav", ".m4a", ".ogg", ".webm", ".flac"}:
            ext = mime_map.get(mime, ".mp3")
            fn = f"telegram_audio_{uid}{ext}"
        else:
            fn = raw_fn
        return {
            "file_id": audio_obj["file_id"],
            "file_size": audio_obj.get("file_size"),
            "file_name": fn,
        }

    voice_obj = msg.get("voice")
    if isinstance(voice_obj, dict) and voice_obj.get("file_id"):
        uid = str(voice_obj.get("file_unique_id") or "voice")[:24]
        mime = str(voice_obj.get("mime_type") or "").lower().split(";")[0].strip()
        ext = mime_map.get(mime, ".ogg")
        return {
            "file_id": voice_obj["file_id"],
            "file_size": voice_obj.get("file_size"),
            "file_name": f"telegram_voice_{uid}{ext}",
        }
    return None


def _resolve_replied_telegram_file_id(
    user_id: str,
    reply_to: dict | None,
) -> tuple[str | None, str | None]:
    """Cari file_id di Workspace yang cocok dengan dokumen/foto pada reply_to_message."""
    if not isinstance(reply_to, dict):
        return None, None

    target_names: list[str] = []
    doc_obj = reply_to.get("document")
    if isinstance(doc_obj, dict):
        fn = str(doc_obj.get("file_name") or "").strip()
        if fn:
            target_names.append(fn)

    photos_obj = reply_to.get("photo")
    if isinstance(photos_obj, list) and photos_obj:
        valid_p = [p for p in photos_obj if isinstance(p, dict) and p.get("file_id")]
        if valid_p:
            largest_p = max(
                valid_p,
                key=lambda item: (
                    int(item.get("file_size") or 0),
                    int(item.get("width") or 0) * int(item.get("height") or 0),
                ),
            )
            uid = str(largest_p.get("file_unique_id") or "").strip()
            if uid:
                target_names.append(f"telegram_photo_{uid}.jpg")

    rep_audio_doc = _telegram_audio_doc_from_message(reply_to)
    if rep_audio_doc and rep_audio_doc.get("file_name"):
        target_names.append(str(rep_audio_doc["file_name"]))

    if not target_names:
        return None, None

    try:
        from app.services.workspace_service import list_files

        files = list_files(user_id, limit=200)
        files.sort(
            key=lambda item: float(item.get("modified_at") or 0.0),
            reverse=True,
        )
        norm_targets = {_norm_fname(t) for t in target_names if _norm_fname(t)}
        stem_targets = {_norm_fname(Path(t).stem) for t in target_names if Path(t).stem}

        # Prioritas 1: nama file persis sama
        for item in files:
            fid = str(item.get("id") or "")
            fname = str(item.get("filename") or "").strip()
            if fid and fname and _norm_fname(fname) in norm_targets:
                return fid, fname

        # Prioritas 2: stem/akhiran nama file cocok (mis. file hasil generate dengan prefix)
        for item in files:
            fid = str(item.get("id") or "")
            fname = str(item.get("filename") or "").strip()
            if not fid or not fname:
                continue
            nf_stem = _norm_fname(Path(fname).stem)
            if any(st and (nf_stem == st or nf_stem.endswith(st) or st.endswith(nf_stem)) for st in stem_targets):
                return fid, fname
    except Exception:
        return None, None

    return None, None


def _is_reviewable_naskah(filename: str) -> bool:
    """True bila nama file terindikasi proposal/skripsi TI (pemicu auto-review)."""
    n = (filename or "").lower()
    return any(
        kw in n
        for kw in ("proposal", "skripsi", "tugas akhir", "tugas_akhir", "naskah")
    )


_REEXPORT_NO_EXT_RE = re.compile(
    r"^(?:tolong\s+|coba\s+)?(?:buat|buatkan|bikin|bikinkan|ekspor|export|cetak|print|kirim|kirimkan|generate|proses|revisi|ulang|ulangi)"
    r"(?:\s+(?:ulang|lagi|kembali))?(?:\s+(?:file|dokumen)(?:nya)?)?(?:\s+(?:ulang|lagi|kembali))?"
    r"(?:\s+(?:yang\s+)?(?:tadi|sebelumnya|barusan))?(?:\s+(?:dong|ya|aja|saja))?[\.!\?]*$",
    re.I,
)

def _is_valid_export_source_text(t: str) -> bool:
    t = (t or "").strip()
    if len(t) < 250 or t.startswith("📎 File terkirim:"):
        return False
    tl = t.lower()
    bad = (
        "tersimpan otomatis di menu",
        "jvberi0",
        "base64 (plain text)",
        "base64 decoder",
        "frombase64string",
        "sudah saya susun dalam format",
        "silakan diunduh dan dijadikan",
        "sudah saya buat ulang",
        "sudah membuat ulang file",
        "siap anda unduh",
    )
    return not any(b in tl for b in bad)

def _pick_substantive_fallback(msgs) -> str:
    for m in reversed(list(msgs or [])):
        if getattr(m, "role", "assistant") != "assistant":
            continue
        c = (getattr(m, "content", "") or "").strip()
        if _is_valid_export_source_text(c):
            return c
    return ""


def _is_telegram_pure_export(msg: str) -> bool:
    if msg and _REEXPORT_NO_EXT_RE.match(msg.strip()):
        return True
    t = _normalize_export_typos(msg).strip()
    if _is_pure_export_command(t):
        return True
    return bool(re.fullmatch(
        r"(?:tolong\s+|mohon\s+|coba\s+|silakan\s+)?"
        r"(?:buat(?:kan)?|bikin(?:kan)?|jadikan|ubah|konversi|convert|ekspor|export|simpan|cetak|unduh|download)"
        r"(?:\s+(?:ulang|lagi|kembali))?"
        r"(?:\s+(?:ini|itu|tadi|hasil(?:nya)?|jawaban(?:nya)?|reviewnya|ringkasan(?:nya)?|transkrip(?:nya)?|dokumen(?:nya)?|file(?:nya)?))?"
        r"(?:\s+(?:ulang|lagi|kembali))?"
        r"(?:\s+(?:ke|dalam|menjadi|jadi|sebagai|format))?"
        r"\s+(?:file\s+)?(?:pdf|docx|doc|word|xlsx|xls|excel|pptx|ppt|powerpoint|txt|md)(?:\s+nya)?\b[.!?]?",
        t,
        flags=re.IGNORECASE,
    ))

def _workspace_menu_markup() -> dict:
    return {
        "keyboard": [
            [{"text": "📚 Riwayat Chat"}, {"text": "💡 Prompt"}],
            [{"text": "📁 File Saya"}, {"text": "⚙️ Automasi Saya"}],
            [{"text": "🪙 Token & TopUp"}, {"text": "➕ Buat Automasi"}],
            [{"text": "👤 Profil & Bantuan"}, {"text": "💬 Kontak Admin"}],
        ],
        "resize_keyboard": True,
        "is_persistent": True,
    }


async def _send_workspace_menu(
    chat_id: int,
    greeting: str | None = None,
) -> bool | None:
    heading = greeting or "Selamat datang kembali di AI Workspace OM.AI."
    menu_text = (
        f"{heading}\n\n"
        "Pilih layanan melalui tombol di bawah ini.\n\n"
        "📚 Riwayat Chat — percakapan sebelumnya\n"
        "📁 File Saya — layanan berkas personal\n"
        "⚙️ Automasi Saya — aktifkan & jalankan workflow otomatis\n"
        "➕ Buat Automasi — ajukan workflow baru untuk n8n\n"
        "💡 Prompt — contoh prompt sesuai profesi & automasi\n"
        "🪙 Token & Top Up — kuota dan pengisian saldo\n"
        "👤 Profil & Bantuan — informasi akun dan panduan\n"
        "💬 Kontak Admin — kontak dan bantuan Admin"
    )
    return await _send_message(
        chat_id,
        menu_text,
        reply_markup=_workspace_menu_markup(),
    )


def _split_markdown_chunks(text: str, limit: int = 3200) -> list[str]:
    raw = str(text or "")
    if len(raw) <= limit:
        return [raw]
    chunks: list[str] = []
    current = ""
    for line in raw.splitlines(keepends=True):
        if len(current) + len(line) <= limit:
            current += line
        else:
            if current:
                chunks.append(current)
            while len(line) > limit:
                chunks.append(line[:limit])
                line = line[limit:]
            current = line
    if current:
        chunks.append(current)
    return chunks or [""]


def _markdown_to_telegram_html(text: str) -> str:
    import html as _html, re as _re
    src = str(text or "").replace("\r\n", "\n")
    stash = []
    def _put(v):
        stash.append(v); return f"\x00C{len(stash)-1}\x00"
    src = _re.sub(r"```[a-zA-Z0-9_-]*\n([\s\S]*?)```", lambda m: _put(f"<pre>{_html.escape(m.group(1).strip(), quote=False)}</pre>"), src)
    src = _re.sub(r"`([^`\n]+)`", lambda m: _put(f"{_html.escape(m.group(1), quote=False)}"), src)
    src = _html.escape(src, quote=False)
    src = _re.sub(r"(?m)^\s*\|[\s:|-]+\|\s*$\n?", "", src)
    def _tbl(m):
        c = [x.strip().strip("*") for x in m.group(1).strip("|").split("|") if x.strip()]
        return f"• {c[0]}: {c[1]}" if len(c) == 2 else ("• " + " | ".join(c) if c else "")
    src = _re.sub(r"(?m)^\s*(\|.+\|)\s*$", _tbl, src)
    src = _re.sub(r"(?m)^\s{0,3}#{1,6}\s+(.+)$", lambda m: f"\n{m.group(1).strip().strip('*#').strip()}", src)
    src = _re.sub(r"(?m)^\s*[-*_]{3,}\s*$", "──────────", src)
    src = _re.sub(r"(?m)^[ \t]{1,}[-*•]\s+(.+)$", r"  ◦ \1", src)
    src = _re.sub(r"(?m)^[-*]\s+(.+)$", r"• \1", src)
    src = _re.sub(r"\*\*(.+?)\*\*", r"\1", src)
    src = _re.sub(r"__(.+?)__", r"\1", src)
    src = _re.sub(r"(?<!\*)\*([^*\n]+?)\*(?!\*)", r"\1", src)
    src = _re.sub(r"(?m)^\s*#{1,6}\s*", "", src).replace("**", "")
    src = _re.sub(r"\n{3,}", "\n\n", src).strip()
    for i, v in enumerate(stash): src = src.replace(f"\x00C{i}\x00", v)
    return src


def _filesaya_delete_inline_markup(user_id: str, limit: int = 10) -> dict | None:
    """Buat inline keyboard tombol Buka dan Hapus per file (maksimal 10 file terbaru agar rapi di Telegram)."""
    try:
        from app.services.workspace_service import list_files

        files = list_files(user_id, limit=100)
        rows = []
        for item in files[:limit]:
            fid = str(item.get("id") or "").strip()
            name = str(item.get("name") or item.get("filename") or fid).strip()
            if not fid:
                continue
            open_cb = f"fopen:{fid}"
            del_cb = f"fdel:{fid}"
            if len(open_cb.encode("utf-8")) > 64 or len(del_cb.encode("utf-8")) > 64:
                continue
            short_name = name if len(name) <= 52 else f"{name[:49]}..."
            rows.append([
                {
                    "text": f"📄 {short_name}",
                    "callback_data": open_cb,
                },
            ])
            rows.append([
                {
                    "text": f"🗑 {name[:24]}",
                    "callback_data": del_cb,
                },
            ])
        if not rows:
            return None
        return {"inline_keyboard": rows}
    except Exception:
        return None

def _file_saved_wit(uid: str, fid: str, meta: dict) -> str:
    from datetime import datetime, timedelta, timezone
    from app.services import workspace_service as ws

    tz = timezone(timedelta(hours=9))
    def fmt(v):
        try:
            if isinstance(v, (int, float)):
                d = datetime.fromtimestamp(float(v), tz=timezone.utc)
            elif isinstance(v, datetime):
                d = v if v.tzinfo else v.replace(tzinfo=timezone.utc)
            elif isinstance(v, str) and v.strip():
                t = v.strip()
                d = datetime.fromtimestamp(float(t), tz=timezone.utc) if t.replace(".", "", 1).isdigit() else datetime.fromisoformat(t.replace("Z", "+00:00"))
                d = d if d.tzinfo else d.replace(tzinfo=timezone.utc)
            else:
                return ""
            return d.astimezone(tz).strftime("%d/%m/%Y %H:%M WIT")
        except Exception:
            return ""

    it = meta.get(fid) or {}
    for k in ("created_at", "modified_at", "updated_at", "saved_at", "uploaded_at", "modified", "created", "mtime", "timestamp"):
        if (r := fmt(it.get(k))):
            return r

    try:
        _, _, orig = ws._find_file_with_root(uid, fid)
        if orig and orig.exists():
            if (r := fmt(orig.stat().st_mtime)):
                return r
    except Exception:
        pass

    try:
        udir = ws._validated_user_dir(uid, create=False)
        if udir.is_dir():
            for fp in udir.rglob(f"*{fid}*"):
                if fp.is_file() and (r := fmt(fp.stat().st_mtime)):
                    return r
    except Exception:
        pass
    return "-"


def _format_filesaya_opsi1_chunks(user_id: str) -> list[str]:
    import html as _html
    import re as _re

    raw_text = list_user_files(user_id) or ""
    storage_line = ""
    for ln in reversed(raw_text.splitlines()):
        if "Storage:" in ln:
            storage_line = ln.strip()
            break

    bot_uname = (OMAI_TELEGRAM_BOT_USERNAME or "OmAIuser_bot").strip().lstrip("@")
    pattern = _re.compile(
        r"^[ \t]*[•\-][ \t]*(.+?)\n[ \t]*ID:[ \t]*([^\s|]+)[ \t]*\|[ \t]*([^\n]+)(?:\n[ \t]*Folder:[ \t]*([^\n]+))?",
        _re.MULTILINE,
    )
    entries: list[tuple[str, str, str, str]] = []
    for m in pattern.finditer(raw_text):
        entries.append((
            m.group(1).strip(),
            m.group(2).strip(),
            m.group(3).strip(),
            (m.group(4) or "Root").strip(),
        ))

    if not entries:
        try:
            from app.services.workspace_service import list_files
            for item in list_files(user_id, limit=100):
                fid = str(item.get("id") or "").strip()
                if not fid:
                    continue
                name = str(item.get("name") or item.get("filename") or fid).strip()
                sz = item.get("size_bytes") or item.get("size") or 0
                if isinstance(sz, (int, float)):
                    size_str = f"{sz / 1048576:.2f} MB" if sz >= 1048576 else (f"{sz / 1024:.1f} KB" if sz >= 1024 else f"{int(sz)} B")
                else:
                    size_str = str(sz)
                folder = str(item.get("folder") or item.get("folder_path") or "Root").strip() or "Root"
                entries.append((name, fid, size_str, folder))
        except Exception:
            pass

    if not entries:
        fallback = _html.escape(raw_text.strip() or "Belum ada file tersimpan.")
        return [fallback]

    meta = {}
    try:
        from app.services.workspace_service import list_files
        meta = {str(x.get("id") or ""): x for x in (list_files(user_id, limit=200) or []) if x.get("id")}
    except Exception:
        pass
    formatted_blocks: list[str] = []
    from app.services.knowledge_rag_service import MAX_PINNED_RAG_FILES, get_pinned_rag_file_ids
    pinned_rag_ids = set(get_pinned_rag_file_ids(user_id))
    for idx, (name, fid, size_str, folder_str) in enumerate(entries, 1):
        safe_name = _html.escape(name)
        safe_size = _html.escape(size_str)
        safe_folder = _html.escape(folder_str)
        is_pinned = fid in pinned_rag_ids
        pin_badge = " | 📌 <b>RAG Aktif</b>" if is_pinned else ""
        rag_label = "Lepas RAG" if is_pinned else "Pin RAG"
        open_url = f"https://t.me/{bot_uname}?start=f_open_{fid}"
        dl_url = f"https://t.me/{bot_uname}?start=f_dl_{fid}"
        rag_url = f"https://t.me/{bot_uname}?start=f_rag_{fid}"
        del_url = f"https://t.me/{bot_uname}?start=f_del_{fid}"
        formatted_blocks.append(
            f"{idx}. {safe_name} | {safe_size} | Folder: {safe_folder} | {_html.escape(_file_saved_wit(user_id, fid, meta))}{pin_badge}\n"
            f'<a href="{open_url}">[ Buka ]</a>  '
            f'<a href="{dl_url}">[ Unduh ]</a>  '
            f'<a href="{rag_url}">[ {rag_label} ]</a>  '
            f'<a href="{del_url}">[ Hapus ]</a>'
        )

    # Maksimal 25 file per pesan agar aman dari batas 100 tautan/entity & 4096 karakter Telegram
    chunks: list[str] = []
    batch_size = 25
    for start in range(0, len(formatted_blocks), batch_size):
        body = "\n\n".join(formatted_blocks[start:start + batch_size])
        if start + batch_size >= len(formatted_blocks):
            rag_note = f"📚 Knowledge Base RAG: {len(pinned_rag_ids)}/{MAX_PINNED_RAG_FILES} dokumen di-pin (ketik /rag atau /persona)"
            tail_parts = [body, rag_note]
            if storage_line:
                tail_parts.append(_html.escape(storage_line))
            body = "\n\n".join(tail_parts)
        chunks.append(body)
    return chunks


async def _send_filesaya_list(chat_id: int, user_id: str) -> None:
    chunks = _format_filesaya_opsi1_chunks(user_id)
    has_files = False
    try:
        from app.services.workspace_service import list_files
        has_files = bool(list_files(user_id, limit=1))
    except Exception:
        has_files = False
    for idx, chunk in enumerate(chunks):
        payload: dict = {
            "chat_id": chat_id,
            "text": chunk,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if idx == len(chunks) - 1:
            if has_files:
                payload["reply_markup"] = {
                    "inline_keyboard": [[
                        {"text": "🗑️ Hapus Semua File", "callback_data": "fdelall:ask"},
                    ]]
                }
            else:
                payload["reply_markup"] = _workspace_menu_markup()
        await _send_raw_telegram_method("sendMessage", payload)


async def _send_delete_confirmation(chat_id: int, user_id: str, fid: str) -> None:
    import html as _html

    fname = fid
    try:
        from app.services.workspace_service import list_files
        for item in list_files(user_id, limit=200):
            if str(item.get("id") or "") == fid:
                fname = str(item.get("name") or item.get("filename") or fid).strip()
                break
    except Exception:
        pass

    await _send_raw_telegram_method(
        "sendMessage",
        {
            "chat_id": chat_id,
            "text": f"{_html.escape(fname)}",
            "parse_mode": "HTML",
            "reply_markup": {
                "inline_keyboard": [[
                    {"text": "🗑 Hapus", "callback_data": f"fcdel:{fid}"},
                    {"text": "✖️ Batal", "callback_data": f"fcancel:{fid}"},
                ]]
            },
        },
    )


async def _send_delete_all_confirmation(
    chat_id: int,
    user_id: str,
    db: Session,
) -> None:
    from app.services.knowledge_rag_service import get_pinned_rag_file_ids
    from app.services.telegram_workspace_service import (
        _combined_storage_usage,
        _format_size,
    )
    from app.services.workspace_service import list_files

    try:
        files = list_files(user_id, limit=1000)
    except Exception:
        files = []

    total_files = len(files)
    if total_files == 0:
        await _send_raw_telegram_method(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": "Belum ada file yang tersimpan untuk dihapus.",
                "reply_markup": _workspace_menu_markup(),
            },
        )
        return

    try:
        total_bytes = _combined_storage_usage(user_id)
    except Exception:
        total_bytes = sum(int(f.get("size_bytes") or f.get("size") or 0) for f in files)
    try:
        pinned_count = len(get_pinned_rag_file_ids(user_id))
    except Exception:
        pinned_count = 0

    suffix = "+" if total_files >= 1000 else ""
    rag_line = (
        f"\n• Termasuk <b>{pinned_count} dokumen yang sedang di-pin RAG</b> (pin akan ikut dilepas)."
        if pinned_count > 0
        else ""
    )
    nonce = _issue_action_nonce(db, "fdelall", user_id)
    text = (
        "⚠️ <b>Konfirmasi Hapus Semua File</b>\n\n"
        f"Tindakan ini akan menghapus permanen <b>{total_files}{suffix} file</b> "
        f"(total ruang sekitar <b>{_format_size(total_bytes)}</b>) dari <b>File Saya</b>.{rag_line}\n\n"
        "File yang sudah dihapus tidak dapat dikembalikan. Lanjutkan?"
    )
    await _send_raw_telegram_method(
        "sendMessage",
        {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "reply_markup": {
                "inline_keyboard": [[
                    {"text": "✅ Ya, Hapus Semua", "callback_data": f"fdelall:confirm:{nonce}"},
                    {"text": "❌ Batal", "callback_data": "fdelall:cancel"},
                ]]
            },
        },
    )



from contextlib import contextmanager
import threading
import urllib.request


def _call_telegram_sync(method: str, payload: dict, timeout: float = 5.0) -> dict | None:
    if not OMAI_TELEGRAM_BOT_TOKEN:
        return None
    url = f"https://api.telegram.org/bot{OMAI_TELEGRAM_BOT_TOKEN}/{method}"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        pass
    return None


@contextmanager
def _telegram_processing_indicator(
    chat_id: int | str | None,
    *,
    is_document: bool = False,
    status_text: str | None = None,
):
    """Tampilkan animasi chat action Telegram + pesan status berikon selama AI bekerja."""
    if not chat_id or not OMAI_TELEGRAM_BOT_TOKEN:
        yield
        return

    action = "upload_document" if is_document else "typing"
    label = status_text or (
        "⚙️ Sedang mengolah data & menyusun dokumen..."
        if is_document
        else "⏳ Sedang memproses perintah Anda..."
    )

    _call_telegram_sync("sendChatAction", {"chat_id": chat_id, "action": action})
    sent = _call_telegram_sync(
        "sendMessage",
        {
            "chat_id": chat_id,
            "text": label,
            "disable_notification": True,
        },
    )
    status_msg_id = ((sent or {}).get("result") or {}).get("message_id")

    stop_event = threading.Event()

    def _keep_action_alive() -> None:
        while not stop_event.wait(4.0):
            _call_telegram_sync("sendChatAction", {"chat_id": chat_id, "action": action})

    worker = threading.Thread(target=_keep_action_alive, daemon=True)
    worker.start()
    try:
        yield
    finally:
        stop_event.set()
        worker.join(timeout=1.0)
        if status_msg_id:
            _call_telegram_sync(
                "deleteMessage",
                {"chat_id": chat_id, "message_id": status_msg_id},
            )


async def _send_raw_telegram_method(method: str, payload: dict) -> dict | None:
    """Panggil method Telegram Bot API secara langsung (mis. answerCallbackQuery / sendMessage)."""
    import httpx

    if not OMAI_TELEGRAM_BOT_TOKEN:
        return None
    url = f"https://api.telegram.org/bot{OMAI_TELEGRAM_BOT_TOKEN}/{method}"
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(url, json=payload)
            if resp.status_code == 200:
                return resp.json()
            return None
    except httpx.HTTPError:
        return None


async def _handle_conversation_callback(
    callback_query: dict,
    db: Session,
) -> dict | None:
    """Tangani pemilihan sesi Web/Telegram 1-tap pada menu Riwayat Chat."""
    cb_id = str(callback_query.get("id") or "")
    data = str(callback_query.get("data") or "")
    sender = callback_query.get("from") or {}
    msg = callback_query.get("message") or {}
    chat = msg.get("chat") or {}

    if not (
        data.startswith(("csw:", "cpage:", "cdedup:"))
        or data in {"cnew", "csync:toggle", "cdedup", "cnoop"}
    ):
        return None

    sender_id = sender.get("id")
    chat_id = chat.get("id")
    if (
        chat.get("type") != "private"
        or not isinstance(sender_id, int)
        or isinstance(sender_id, bool)
        or not isinstance(chat_id, int)
        or isinstance(chat_id, bool)
        or sender_id != chat_id
    ):
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Hanya tersedia di chat pribadi.", "show_alert": True},
        )
        return {"ok": True, "ignored": True}

    link = (
        db.query(TelegramCentralLink)
        .filter(
            TelegramCentralLink.telegram_user_id == sender_id,
            TelegramCentralLink.is_active.is_(True),
        )
        .first()
    )
    user = db.get(User, link.user_id) if link and link.user_id else None
    if not link or not user or not user.is_active or user.status != "active":
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Akun Telegram belum terhubung.", "show_alert": True},
        )
        return {"ok": True, "unlinked": True}

    from app.services.multimodal_sync_service import (
        build_unified_conversations_payload,
        cleanup_duplicate_conversations,
        detect_conversation_source,
        is_auto_sync_enabled,
        set_auto_sync_enabled,
    )

    if data == "cnoop":
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id},
        )
        return {"ok": True, "noop": True}

    if data.startswith("cpage:"):
        try:
            target_page = max(1, int(data.split(":", 1)[1].strip()))
        except ValueError:
            target_page = 1
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": f"Halaman {target_page}"},
        )
        if msg.get("message_id"):
            hist_html, kb_markup = build_unified_conversations_payload(
                db=db,
                user_id=str(user.id),
                active_conv_id=link.conversation_id,
                bot_username=OMAI_TELEGRAM_BOT_USERNAME,
                limit=5,
                page=target_page,
            )
            await _send_raw_telegram_method(
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": msg.get("message_id"),
                    "text": hist_html,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                    "reply_markup": kb_markup,
                },
            )
        return {"ok": True, "history_page": target_page}

    if data == "cdedup" or data.startswith("cdedup:confirm:") or data == "cdedup:cancel":
        from app.services.multimodal_sync_service import _find_duplicate_conversation_ids

        if data == "cdedup":
            duplicate_ids = _find_duplicate_conversation_ids(
                db=db,
                user_id=str(user.id),
                active_conv_id=link.conversation_id,
            )
            if not duplicate_ids:
                await _send_raw_telegram_method(
                    "answerCallbackQuery",
                    {"callback_query_id": cb_id, "text": "Tidak ada sesi duplikat."},
                )
                return {"ok": True, "dedup_removed": 0}
            nonce = _issue_action_nonce(db, "cdedup", str(user.id))
            await _send_raw_telegram_method(
                "answerCallbackQuery",
                {
                    "callback_query_id": cb_id,
                    "text": f"Konfirmasi pembersihan {len(duplicate_ids)} sesi duplikat.",
                },
            )
            if msg.get("message_id"):
                confirm_html = (
                    "⚠️ <b>Konfirmasi Pembersihan Sesi Duplikat</b>\n\n"
                    f"Ditemukan <b>{len(duplicate_ids)} sesi duplikat</b> dari judul yang sama. "
                    "Pembersihan akan menghapus permanen pesan pada sesi duplikat selain sesi aktif.\n\n"
                    "Lanjutkan?"
                )
                await _send_raw_telegram_method(
                    "editMessageText",
                    {
                        "chat_id": chat_id,
                        "message_id": msg.get("message_id"),
                        "text": confirm_html,
                        "parse_mode": "HTML",
                        "disable_web_page_preview": True,
                        "reply_markup": {
                            "inline_keyboard": [[
                                {"text": "✅ Ya, Bersihkan", "callback_data": f"cdedup:confirm:{nonce}"},
                                {"text": "❌ Batal", "callback_data": "cdedup:cancel"},
                            ]]
                        },
                    },
                )
            return {"ok": True, "dedup_confirm_sent": len(duplicate_ids)}

        if data == "cdedup:cancel":
            await _send_raw_telegram_method(
                "answerCallbackQuery",
                {"callback_query_id": cb_id, "text": "Pembersihan duplikat dibatalkan."},
            )
            if msg.get("message_id"):
                hist_html, kb_markup = build_unified_conversations_payload(
                    db=db,
                    user_id=str(user.id),
                    active_conv_id=link.conversation_id,
                    bot_username=OMAI_TELEGRAM_BOT_USERNAME,
                    limit=5,
                    page=1,
                )
                await _send_raw_telegram_method(
                    "editMessageText",
                    {
                        "chat_id": chat_id,
                        "message_id": msg.get("message_id"),
                        "text": hist_html,
                        "parse_mode": "HTML",
                        "disable_web_page_preview": True,
                        "reply_markup": kb_markup,
                    },
                )
            return {"ok": True, "dedup_cancelled": True}

        nonce = data.split(":", 2)[2] if data.startswith("cdedup:confirm:") else ""
        if not _consume_action_nonce(db, nonce, "cdedup", str(user.id)):
            await _send_raw_telegram_method(
                "answerCallbackQuery",
                {
                    "callback_query_id": cb_id,
                    "text": "Konfirmasi kedaluwarsa atau sudah dipakai.",
                    "show_alert": True,
                },
            )
            return {"ok": True, "invalid_nonce": True}

        removed = cleanup_duplicate_conversations(
            db=db,
            user_id=str(user.id),
            active_conv_id=link.conversation_id,
        )
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {
                "callback_query_id": cb_id,
                "text": (
                    f"🧹 {removed} sesi duplikat dibersihkan."
                    if removed > 0
                    else "Tidak ada sesi duplikat."
                ),
            },
        )
        if msg.get("message_id"):
            hist_html, kb_markup = build_unified_conversations_payload(
                db=db,
                user_id=str(user.id),
                active_conv_id=link.conversation_id,
                bot_username=OMAI_TELEGRAM_BOT_USERNAME,
                limit=5,
                page=1,
            )
            await _send_raw_telegram_method(
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": msg.get("message_id"),
                    "text": hist_html,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                    "reply_markup": kb_markup,
                },
            )
        return {"ok": True, "dedup_removed": removed}

    if data == "csync:toggle":
        new_state = not is_auto_sync_enabled(str(user.id))
        set_auto_sync_enabled(str(user.id), new_state)
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {
                "callback_query_id": cb_id,
                "text": f"Auto-Sync Web-Telegram: {'AKTIF' if new_state else 'NONAKTIF'}",
            },
        )
        if msg.get("message_id"):
            hist_html, kb_markup = build_unified_conversations_payload(
                db=db,
                user_id=str(user.id),
                active_conv_id=link.conversation_id,
                bot_username=OMAI_TELEGRAM_BOT_USERNAME,
                limit=5,
                page=1,
            )
            await _send_raw_telegram_method(
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": msg.get("message_id"),
                    "text": hist_html,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                    "reply_markup": kb_markup,
                },
            )
        return {"ok": True, "sync_toggled": new_state}

    if data == "cnew":
        link.conversation_id = None
        db.commit()
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Sesi chat baru aktif"},
        )
        await _send_message(
            chat_id,
            "🆕 Sesi chat baru dimulai. Kirim pesan, suara, atau dokumen untuk memulai percakapan baru (otomatis tersinkron ke Web App).",
            reply_markup=_workspace_menu_markup(),
        )
        return {"ok": True, "conversation_switched": "new"}

    target_cid = data.split(":", 1)[1].strip()
    target_conv = db.get(Conversation, target_cid)
    if target_conv is None or str(target_conv.user_id) != str(user.id):
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Percakapan tidak ditemukan.", "show_alert": True},
        )
        return {"ok": True, "conversation_switched": False}

    link.conversation_id = target_conv.id
    db.commit()
    src_label = "📱 Telegram" if detect_conversation_source(db, str(target_conv.id)) == "telegram" else "🌐 Web Chat"
    await _send_raw_telegram_method(
        "answerCallbackQuery",
        {"callback_query_id": cb_id, "text": f"Memuat sesi {src_label}..."},
    )
    recent_tail = list(reversed(
        db.query(Message)
        .filter(Message.conversation_id == target_conv.id)
        .order_by(Message.created_at.desc())
        .limit(3)
        .all()
    ))
    preview_lines = [
        f"🔄 Sesi Dimuat ({src_label}): {target_conv.title}",
        "",
        "Cuplikan pesan terakhir:",
    ]
    for m_item in recent_tail:
        who = "Anda" if m_item.role == "user" else "OM.AI"
        snip = " ".join(str(m_item.content or "").split())[:180]
        preview_lines.append(f"• {who}: {snip}")
    preview_lines.append("\nSilakan kirim pesan lanjutan atau perintah ekspor dokumen Anda.")
    await _send_message(chat_id, "\n".join(preview_lines), reply_markup=_workspace_menu_markup())
    return {"ok": True, "conversation_switched": target_conv.id}


async def _send_file_upload_followup_menu(
    *,
    chat_id: int,
    user: User,
    link: TelegramCentralLink,
    db: Session,
    file_id: str,
    file_name: str,
    upload_reply: str,
    preview_html: str = "",
    extra_html: str = "",
) -> None:
    """Simpan konteks file pending lalu kirim opsi tindakan bernomor + tombol inline."""
    import html as _html
    from pathlib import Path as _Path
    from app.services.file_followups import (
        UNIFIED_OPTIONS_MARKER,
        build_file_followup_block,
        followup_items,
    )
    from app.services.pending_file_service import set_pending_file
    from app.services.workspace_service import read_file

    clean_name = str(file_name or "file").strip() or "file"
    ext = _Path(clean_name).suffix.lower()
    try:
        file_res = read_file(str(user.id), file_id, max_chars=1)
        ext = str(file_res.get("extension") or ext).lower()
        clean_name = str(file_res.get("filename") or clean_name)
    except Exception:
        pass

    conv = None
    if link.conversation_id:
        conv = db.get(Conversation, link.conversation_id)
        if conv is None or str(conv.user_id) != str(user.id):
            conv = None
    if conv is None:
        conv = Conversation(user_id=user.id, title=f"File: {clean_name}"[:60])
        db.add(conv)
        db.flush()
        link.conversation_id = conv.id

    set_pending_file(
        conv,
        file_id=file_id,
        filename=clean_name,
        extension=ext,
    )
    conv.updated_at = _utc_now()

    profession = getattr(user, "profession", None) or "umum"
    items = followup_items(ext, profession, figure_count=0, filename=clean_name)
    followup_md = (
        f"File berhasil diunggah: **{clean_name}**"
        + build_file_followup_block(ext, clean_name, profession, figure_count=0)
    )
    db.add(
        Message(
            conversation_id=conv.id,
            role="assistant",
            content=followup_md,
            skill="file_menu",
        )
    )
    db.add(conv)
    db.commit()

    option_lines = [
        f"{i}. {_html.escape(opt)}"
        for i, opt in enumerate(items, start=1)
    ]
    menu_html = (
        f"❓ <b>{_html.escape(UNIFIED_OPTIONS_MARKER)}</b> — "
        "klik tombol di bawah, balas nomornya, atau ketik perintah sendiri:\n"
        + "\n".join(option_lines)
    )
    parts = [_html.escape(upload_reply)]
    if preview_html:
        parts.append(preview_html.strip())
    parts.append(menu_html)
    if extra_html:
        parts.append(extra_html.strip())
    full_html = "\n\n".join(p for p in parts if p)

    keyboard = []
    for i, opt in enumerate(items, start=1):
        if opt.lower().startswith("selesai"):
            label = f"{i}. Simpan saja"
        else:
            label = f"{i}. {opt[:42]}…" if len(opt) > 43 else f"{i}. {opt}"
        keyboard.append(
            [{"text": label, "callback_data": f"fu:{file_id}:{i}"}]
        )

    await _send_raw_telegram_method(
        "sendMessage",
        {
            "chat_id": chat_id,
            "text": full_html,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": {"inline_keyboard": keyboard},
        },
    )


_FU_BG_TASKS: set = set()
_FU_PENDING_STALE_SECONDS = 120
_FU_PROCESSING_STALE_SECONDS = 600
_FU_MAX_ATTEMPTS = 3
_FU_RETRY_BACKOFF_CAP_SECONDS = 1800


def _fu_stale_delay_seconds(status: str, attempts: int) -> int:
    attempts = max(0, int(attempts or 0))
    if status == "processing":
        base = _FU_PROCESSING_STALE_SECONDS
        factor = 2 ** max(0, min(attempts - 1, 3))
    else:
        base = _FU_PENDING_STALE_SECONDS
        factor = 2 ** min(attempts, 3)
    return min(base * factor, _FU_RETRY_BACKOFF_CAP_SECONDS)


def _fu_is_balance_error(status_code: int, detail: str) -> bool:
    low = (detail or "").lower()
    if "provider" in low or "penyedia" in low or status_code in (500, 502, 503, 504):
        return False
    if status_code in (402, 429):
        return True
    return any(k in low for k in ("saldo", "tidak mencukupi", "tidak cukup", "kuota harian", "habis"))


def _schedule_followup_job(job_id: str, *, allow_stale: bool = False):
    task = asyncio.create_task(
        _run_followup_job(job_id, allow_stale=allow_stale)
    )
    _FU_BG_TASKS.add(task)
    task.add_done_callback(_FU_BG_TASKS.discard)
    return task


def _run_sync_followup_job(
    job_id: str,
    user_id: str,
    telegram_user_id: int,
    chat_id: int,
    payload: dict,
) -> dict:
    """Jalankan pekerjaan AI tindak lanjut dalam thread sinkron terpisah."""
    from app.models.database import SessionLocal

    file_id = str(payload.get("file_id") or "")
    idx = int(payload.get("option_index") or 0)
    chosen = str(payload.get("chosen") or "")
    prompt_text = str(payload.get("prompt_text") or "")
    wants_pdf = bool(payload.get("wants_pdf"))
    is_naskah_review = bool(payload.get("is_naskah_review"))
    file_name = str(payload.get("file_name") or "file")
    conv_id = payload.get("conv_id")
    res_ref = str(payload.get("res_ref") or f"telegram-central:fu:{job_id}")

    wdb = SessionLocal()
    try:
        w_user = wdb.get(User, user_id)
        w_link = (
            wdb.query(TelegramCentralLink)
            .filter(
                TelegramCentralLink.telegram_user_id == telegram_user_id,
                TelegramCentralLink.is_active.is_(True),
            )
            .first()
        )
        if not w_user or not w_user.is_active or w_user.status != "active" or not w_link:
            return {"mode": "error", "is_balance": False, "detail": "Sesi akun Telegram tidak aktif."}

        existing_reservation = (
            wdb.query(TokenReservation)
            .filter(TokenReservation.reference == res_ref)
            .first()
        )
        if existing_reservation is not None and not (
            existing_reservation.status == "cancelled"
            and (existing_reservation.actual_tokens or 0) == 0
        ):
            return {
                "mode": "needs_review",
                "is_balance": False,
                "detail": (
                    "Permintaan ini sudah tercatat sebelumnya sehingga tidak "
                    "ditagihkan ulang. Periksa File Saya atau hubungi Admin."
                ),
            }

        with _telegram_processing_indicator(
            chat_id,
            is_document=wants_pdf,
            status_text=f"⚙️ Sedang memproses: {chosen[:48]}...",
        ):
            res = _chat_impl(
                ChatRequest(
                    message=prompt_text,
                    conversation_id=w_link.conversation_id or conv_id,
                    file_id=file_id,
                    skip_file_menu=True,
                ),
                current_user=w_user,
                db=wdb,
                reservation_reference=res_ref,
                document_mode=wants_pdf,
            )
        w_link.conversation_id = res.conversation_id
        wdb.commit()

        if wants_pdf and res.document_content:
            out_fid = hashlib.sha256(
                f"{user_id}:fu:{payload.get('callback_key')}:{file_id}:{idx}".encode(
                    "utf-8"
                )
            ).hexdigest()[:12]
            doc_title = (
                f"Review {file_name}"
                if is_naskah_review
                else f"10 Pertanyaan Penguji {file_name}"
            )
            create_user_document(
                db=wdb,
                user=w_user,
                title=doc_title,
                body_text=res.document_content,
                file_format="pdf",
                file_id=out_fid,
            )
            return {"mode": "pdf", "out_fid": out_fid, "doc_title": doc_title}
        return {"mode": "text", "answer": (res.answer or "Pemrosesan selesai.").strip()}
    except HTTPException as exc:
        try:
            wdb.rollback()
        except Exception:
            pass
        detail_str = str(exc.detail or "").strip()
        print(
            f"[telegram] fu HTTPException ({file_id}:{idx}, status={exc.status_code}): {detail_str}",
            flush=True,
        )
        return {
            "mode": "error",
            "is_balance": _fu_is_balance_error(exc.status_code, detail_str),
            "detail": detail_str,
        }
    except Exception as exc:
        try:
            wdb.rollback()
        except Exception:
            pass
        print(
            f"[telegram] fu gagal ({file_id}:{idx}): {type(exc).__name__}: {exc}",
            flush=True,
        )
        return {"mode": "error", "is_balance": False, "detail": ""}
    finally:
        wdb.close()


async def _run_followup_job(job_id: str, *, allow_stale: bool = False) -> None:
    """Klaim atomik satu job tindak lanjut lalu jalankan di luar event loop."""
    from app.models.database import SessionLocal

    now = _utc_now()
    db = SessionLocal()
    try:
        job = (
            db.query(TelegramFollowupJob)
            .filter(TelegramFollowupJob.id == job_id)
            .with_for_update()
            .first()
        )
        if job is None or job.status not in {"pending", "processing"}:
            return
        if job.status == "processing":
            cutoff = now - timedelta(seconds=_FU_PROCESSING_STALE_SECONDS)
            if not allow_stale or job.updated_at is None or job.updated_at > cutoff:
                return
        attempts = int(job.attempts or 0)
        if attempts >= _FU_MAX_ATTEMPTS:
            if job.status == "pending" or allow_stale:
                job.status = "failed"
                job.error_code = "followup_max_attempts"
                job.updated_at = now
                job.completed_at = now
                db.commit()
            return
        job.status = "processing"
        job.attempts = attempts + 1
        job.error_code = None
        job.updated_at = now
        db.commit()
        try:
            payload = json.loads(job.payload_json or "{}")
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        user_id = str(job.user_id)
        chat_id = int(job.chat_id)
        telegram_user_id = int(payload.get("telegram_user_id") or chat_id)
    finally:
        db.close()

    outcome: dict = {"mode": "error", "is_balance": False, "detail": ""}
    error_code: str | None = None
    final_status = "completed"
    try:
        outcome = await asyncio.to_thread(
            _run_sync_followup_job,
            job_id,
            user_id,
            telegram_user_id,
            chat_id,
            payload,
        )
        if outcome.get("mode") == "pdf":
            sent = await send_generated_document(
                chat_id=chat_id,
                user_id=user_id,
                file_id=outcome["out_fid"],
                file_format="pdf",
                title=outcome["doc_title"],
            )
            note = (
                f"📄 {outcome['doc_title']} terlampir dalam PDF."
                if sent
                else f"📄 {outcome['doc_title']} tersimpan di File Saya."
            )
            delivered = await _send_message(
                chat_id,
                note,
                reply_markup=_workspace_menu_markup(),
            )
            if sent is None:
                final_status = "needs_review"
                error_code = "followup_document_delivery_uncertain"
            elif delivered is None:
                final_status = "needs_review"
                error_code = "followup_notice_delivery_uncertain"
            elif delivered is False:
                final_status = "failed"
                error_code = "followup_notice_delivery_failed"
        elif outcome.get("mode") == "text":
            delivered = await _send_message(
                chat_id,
                outcome["answer"],
                reply_markup=_workspace_menu_markup(),
            )
            if delivered is None:
                final_status = "needs_review"
                error_code = "followup_reply_delivery_uncertain"
            elif delivered is False:
                final_status = "failed"
                error_code = "followup_reply_delivery_failed"
        elif outcome.get("mode") == "needs_review":
            final_status = "needs_review"
            error_code = "followup_existing_reservation"
            await _send_message(
                chat_id,
                f"ℹ️ {outcome.get('detail') or 'Permintaan sudah tercatat sebelumnya.'}",
                reply_markup=_workspace_menu_markup(),
            )
        elif outcome.get("is_balance"):
            await _send_message(
                chat_id,
                f"⚠️ Saldo token tidak cukup untuk memproses permintaan ini ({outcome['detail']}). "
                "Silakan Top Up token di https://onemaster.ai.id. File tetap tersimpan di File Saya.",
                reply_markup=_workspace_menu_markup(),
            )
        elif outcome.get("detail"):
            await _send_message(
                chat_id,
                f"⚠️ Gagal memproses '{payload.get('chosen', '')}': {outcome['detail']} "
                "Silakan coba beberapa saat lagi atau pilih opsi lain. File tetap tersimpan di File Saya.",
                reply_markup=_workspace_menu_markup(),
            )
        else:
            error_code = "followup_processing_failed"
            await _send_message(
                chat_id,
                f"⚠️ Gagal memproses tindakan '{payload.get('chosen', '')}'. File tetap tersimpan di File Saya.",
                reply_markup=_workspace_menu_markup(),
            )
    except Exception as exc:
        print(
            f"[telegram] fu job error ({job_id}): {type(exc).__name__}",
            flush=True,
        )
        final_status = "failed"
        error_code = "followup_job_exception"

    db = SessionLocal()
    try:
        job = (
            db.query(TelegramFollowupJob)
            .filter(TelegramFollowupJob.id == job_id)
            .with_for_update()
            .first()
        )
        if job is not None and job.status == "processing":
            completed_at = _utc_now()
            job.status = final_status
            job.error_code = error_code
            job.updated_at = completed_at
            job.completed_at = (
                completed_at if final_status in {"completed", "failed"} else None
            )
            db.commit()
    except Exception:
        db.rollback()
    finally:
        db.close()


async def _recover_stale_followup_jobs(now=None) -> int:
    """Jadwalkan ulang job macet dengan batas percobaan dan backoff."""
    from app.models.database import SessionLocal

    now = now or _utc_now()
    pending_cutoff = now - timedelta(seconds=_FU_PENDING_STALE_SECONDS)
    processing_cutoff = now - timedelta(seconds=_FU_PROCESSING_STALE_SECONDS)
    db = SessionLocal()
    try:
        rows = (
            db.query(
                TelegramFollowupJob.id,
                TelegramFollowupJob.status,
                TelegramFollowupJob.attempts,
                TelegramFollowupJob.updated_at,
            )
            .filter(
                or_(
                    and_(
                        TelegramFollowupJob.status == "pending",
                        TelegramFollowupJob.updated_at <= pending_cutoff,
                    ),
                    and_(
                        TelegramFollowupJob.status == "processing",
                        TelegramFollowupJob.updated_at <= processing_cutoff,
                    ),
                )
            )
            .order_by(TelegramFollowupJob.updated_at.asc())
            .limit(50)
            .all()
        )
    finally:
        db.close()

    job_ids: list[str] = []
    exhausted: list[tuple[str, str]] = []
    for job_id, status, attempts, updated_at in rows:
        attempts_count = int(attempts or 0)
        if attempts_count >= _FU_MAX_ATTEMPTS:
            exhausted.append((job_id, status))
            continue
        delay = _fu_stale_delay_seconds(status, attempts_count)
        if updated_at is not None and updated_at > now - timedelta(seconds=delay):
            continue
        job_ids.append(job_id)

    if exhausted:
        db = SessionLocal()
        try:
            closed_at = _utc_now()
            for job_id, expected_status in exhausted:
                job = (
                    db.query(TelegramFollowupJob)
                    .filter(TelegramFollowupJob.id == job_id)
                    .with_for_update()
                    .first()
                )
                if (
                    job is None
                    or job.status != expected_status
                    or int(job.attempts or 0) < _FU_MAX_ATTEMPTS
                ):
                    continue
                job.status = "failed"
                job.error_code = "followup_max_attempts"
                job.updated_at = closed_at
                job.completed_at = closed_at
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    for job_id in job_ids:
        _schedule_followup_job(job_id, allow_stale=True)
    return len(job_ids)


async def _handle_file_followup_callback(
    callback_query: dict,
    db: Session,
) -> dict | None:
    """Tangani klik tombol inline opsi tindakan pasca-upload (fu:<file_id>:<idx>)."""
    from pathlib import Path as _Path
    from app.services.file_followups import followup_items, map_option_to_instruction
    from app.services.workspace_service import read_file

    cb_id = str(callback_query.get("id") or "").strip()
    data = str(callback_query.get("data") or "")
    sender = callback_query.get("from") or {}
    msg = callback_query.get("message") or {}
    chat = msg.get("chat") or {}

    if not data.startswith("fu:"):
        return None

    async def _safe_answer(payload: dict) -> None:
        try:
            await _send_raw_telegram_method("answerCallbackQuery", payload)
        except Exception:
            pass

    parts = data.split(":", 2)
    if len(parts) != 3 or not re.fullmatch(r"[a-fA-F0-9]{8,24}", parts[1]) or not parts[2].isdigit():
        await _safe_answer(
            {"callback_query_id": cb_id, "text": "Opsi file tidak valid.", "show_alert": True}
        )
        return {"ok": True, "ignored": True}

    fid = parts[1].lower()
    idx = int(parts[2])

    sender_id = sender.get("id")
    chat_id = chat.get("id")
    if (
        chat.get("type") != "private"
        or not isinstance(sender_id, int)
        or isinstance(sender_id, bool)
        or not isinstance(chat_id, int)
        or isinstance(chat_id, bool)
        or sender_id != chat_id
    ):
        await _safe_answer(
            {"callback_query_id": cb_id, "text": "Hanya tersedia di chat pribadi.", "show_alert": True}
        )
        return {"ok": True, "ignored": True}

    callback_key = cb_id or (
        f"nocb:{sender_id}:{msg.get('message_id')}:{fid}:{idx}"
    )
    existing_job = (
        db.query(TelegramFollowupJob)
        .filter(TelegramFollowupJob.callback_id == callback_key)
        .first()
    )
    if existing_job is not None:
        in_progress = existing_job.status in {"pending", "processing"}
        if in_progress:
            _schedule_followup_job(existing_job.id)
        await _safe_answer(
            {
                "callback_query_id": cb_id,
                "text": (
                    "Permintaan ini sedang diproses."
                    if in_progress
                    else "Permintaan ini sudah diproses."
                ),
            }
        )
        return {"ok": True, "duplicate_callback": True}

    link = (
        db.query(TelegramCentralLink)
        .filter(
            TelegramCentralLink.telegram_user_id == sender_id,
            TelegramCentralLink.is_active.is_(True),
        )
        .first()
    )
    user = db.get(User, link.user_id) if link and link.user_id else None
    if not link or not user or not user.is_active or user.status != "active":
        await _safe_answer(
            {"callback_query_id": cb_id, "text": "Akun Telegram belum terhubung.", "show_alert": True}
        )
        return {"ok": True, "unlinked": True}

    try:
        file_res = read_file(str(user.id), fid, max_chars=1000)
        file_name = str(file_res.get("filename") or "file")
        ext = str(file_res.get("extension") or _Path(file_name).suffix).lower()
    except Exception:
        await _safe_answer(
            {"callback_query_id": cb_id, "text": "File tidak ditemukan atau sudah dihapus.", "show_alert": True}
        )
        return {"ok": True, "file_missing": True}

    profession = getattr(user, "profession", None) or "umum"
    items = followup_items(ext, profession, figure_count=0, filename=file_name)
    if idx < 1 or idx > len(items):
        await _safe_answer(
            {"callback_query_id": cb_id, "text": "Nomor opsi tidak tersedia.", "show_alert": True}
        )
        return {"ok": True, "invalid_option": True}

    chosen = items[idx - 1]
    if msg.get("message_id"):
        try:
            await _send_raw_telegram_method(
                "editMessageReplyMarkup",
                {
                    "chat_id": chat_id,
                    "message_id": msg.get("message_id"),
                    "reply_markup": {"inline_keyboard": []},
                },
            )
        except Exception:
            pass

    conv_id = link.conversation_id
    if conv_id:
        conv = db.get(Conversation, conv_id)
        if conv is not None and str(conv.pending_file_id or "").lower() == fid:
            conv.pending_file_content = None
            conv.pending_file_name = None
            conv.pending_file_ext = None
            conv.pending_file_id = None
            conv.updated_at = _utc_now()
            db.add(conv)
            db.commit()

    if chosen.lower().startswith("selesai"):
        await _safe_answer(
            {"callback_query_id": cb_id, "text": "File disimpan di File Saya."}
        )
        await _send_message(
            chat_id,
            f"✅ Baik, file {file_name} tetap tersimpan di File Saya. Kirim pesan kapan saja jika ingin memprosesnya.",
            reply_markup=_workspace_menu_markup(),
        )
        return {"ok": True, "followup_done": True}

    await _safe_answer(
        {"callback_query_id": cb_id, "text": f"Memproses: {chosen[:40]}"}
    )

    is_naskah_review = _is_reviewable_naskah(file_name) and "review" in chosen.lower()
    is_tanya_penguji = "pertanyaan penguji" in chosen.lower()
    wants_pdf = is_naskah_review or is_tanya_penguji

    if is_naskah_review:
        from app.services.thesis_template_policy import is_ti_ummu_thesis_context
        is_ti_ummu = is_ti_ummu_thesis_context(
            organization=user.organization or "",
            profession=user.profession or "",
            filename=file_name,
        )
        tpl_spec = (
            "Template Skripsi Informatika UMMU 2026"
            if is_ti_ummu
            else "pedoman/template yang diberikan pengguna (atau jika tidak ada, gunakan Template Skripsi Baku Nasional Terbaru & Populer dengan sitasi APA 7th Edition / IEEE — BUKAN aturan UMMU)"
        )
        prompt_text = (
            f"Lakukan review lengkap file '{file_name}' menggunakan {tpl_spec}: "
            "(1) struktur & kesesuaian template, (2) ejaan judul halaman sampul kata per kata, "
            "(3) keselarasan rumusan-tujuan-kesimpulan, (4) kajian terdahulu dan relevansi referensi, "
            "(5) sitasi vs daftar pustaka, (6) novelty/gap, (7) validitas pengujian, "
            "(8) pra-integritas: duplikasi internal, indikasi gaya AI, kredensial, "
            "(9) checklist perbaikan bernomor, (10) poin yang sudah bagus. Akhiri dengan keputusan kelayakan. "
            "BATASAN PENTING: jangan mengulas gambar, foto, atau ilustrasi dalam naskah — gambar tidak terbaca "
            "dari ekstraksi teks dan jangan pernah mengarang isinya. Untuk penilaian kualitas visual gambar, "
            "cukup catat satu baris: 'kualitas gambar diperiksa manual oleh dosen'."
        )
    else:
        prompt_text = f"{chosen}\n\n{map_option_to_instruction(chosen)}"

    user_id = user.id
    fu_ref_hash = hashlib.sha256(
        f"{callback_key}:{fid}:{idx}".encode("utf-8")
    ).hexdigest()[:32]
    res_ref = f"telegram-central:fu:{fu_ref_hash}"
    payload = {
        "callback_key": callback_key,
        "file_id": fid,
        "option_index": idx,
        "chosen": chosen,
        "file_name": file_name,
        "prompt_text": prompt_text,
        "wants_pdf": wants_pdf,
        "is_naskah_review": is_naskah_review,
        "conv_id": conv_id,
        "telegram_user_id": sender_id,
        "res_ref": res_ref,
    }
    job_id = str(uuid.uuid4())
    db.add(
        TelegramFollowupJob(
            id=job_id,
            callback_id=callback_key,
            user_id=str(user_id),
            chat_id=str(chat_id),
            file_id=fid,
            option_index=idx,
            status="pending",
            attempts=0,
            payload_json=json.dumps(payload, ensure_ascii=False),
        )
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing_job = (
            db.query(TelegramFollowupJob)
            .filter(TelegramFollowupJob.callback_id == callback_key)
            .first()
        )
        if existing_job is not None:
            _schedule_followup_job(existing_job.id)
        await _safe_answer(
            {"callback_query_id": cb_id, "text": "Permintaan ini sudah diproses."}
        )
        return {"ok": True, "duplicate_callback": True}

    _schedule_followup_job(job_id)
    return {"ok": True, "followup_queued": idx, "job_id": job_id}

async def _handle_filesaya_callback(
    callback_query: dict,
    db: Session,
    update: TelegramCentralUpdate | None = None,
) -> dict | None:
    """Tangani klik tombol inline Hapus pada menu File Saya."""
    cb_id = str(callback_query.get("id") or "")
    data = str(callback_query.get("data") or "")
    sender = callback_query.get("from") or {}
    msg = callback_query.get("message") or {}
    chat = msg.get("chat") or {}

    if not data.startswith(("fopen:", "fdel:", "fcdel:", "fcancel:", "fdelall:", "wcmd:")):
        return None

    sender_id = sender.get("id")
    chat_id = chat.get("id")
    if (
        chat.get("type") != "private"
        or not isinstance(sender_id, int)
        or isinstance(sender_id, bool)
        or not isinstance(chat_id, int)
        or isinstance(chat_id, bool)
        or sender_id != chat_id
    ):
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Hanya tersedia di chat pribadi.", "show_alert": True},
        )
        return {"ok": True, "ignored": True}

    link = (
        db.query(TelegramCentralLink)
        .filter(
            TelegramCentralLink.telegram_user_id == sender_id,
            TelegramCentralLink.is_active.is_(True),
        )
        .first()
    )
    user = db.get(User, link.user_id) if link and link.user_id else None
    if not link or not user or not user.is_active or user.status != "active":
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Akun Telegram belum terhubung.", "show_alert": True},
        )
        return {"ok": True, "unlinked": True}

    if data.startswith("wcmd:"):
        cmd_val = data.split(":", 1)[1].strip()
        if not cmd_val.startswith("/") or len(cmd_val) > 200:
            await _send_raw_telegram_method(
                "answerCallbackQuery",
                {"callback_query_id": cb_id, "text": "Perintah tidak valid.", "show_alert": True},
            )
            return {"ok": True, "ignored": True}
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": f"Menjalankan {cmd_val}..."},
        )
        target_update = update
        if target_update is None:
            target_update = TelegramCentralUpdate(
                update_id=0,
                telegram_user_id=sender_id,
                telegram_message_id=msg.get("message_id"),
                status="processing",
            )
            db.add(target_update)
            db.flush()
        await _try_dispatch_webchat_command_for_telegram(cmd_val, db, user, link, chat_id, target_update)
        return {"ok": True, "wcmd": cmd_val}

    if data.startswith("fdelall:"):
        parts_fdel = data.split(":", 2)
        action = parts_fdel[1].strip().lower() if len(parts_fdel) > 1 else ""
        if action == "ask":
            await _send_raw_telegram_method(
                "answerCallbackQuery",
                {"callback_query_id": cb_id, "text": "Konfirmasi hapus semua file"},
            )
            await _send_delete_all_confirmation(chat_id, user.id, db)
            return {"ok": True, "delete_all_confirmation_sent": True}

        if action == "cancel":
            await _send_raw_telegram_method(
                "answerCallbackQuery",
                {"callback_query_id": cb_id, "text": "Penghapusan semua file dibatalkan."},
            )
            if msg.get("message_id"):
                try:
                    await _send_raw_telegram_method(
                        "editMessageText",
                        {
                            "chat_id": chat_id,
                            "message_id": msg.get("message_id"),
                            "text": "❎ Penghapusan semua file dibatalkan. Tidak ada file yang dihapus.",
                        },
                    )
                except Exception:
                    try:
                        await _send_raw_telegram_method(
                            "deleteMessage",
                            {"chat_id": chat_id, "message_id": msg.get("message_id")},
                        )
                    except Exception:
                        pass
            return {"ok": True, "delete_all_cancelled": True}

        if action == "confirm":
            nonce_val = parts_fdel[2].strip() if len(parts_fdel) == 3 else ""
            if not _consume_action_nonce(db, nonce_val, "fdelall", str(user.id)):
                await _send_raw_telegram_method(
                    "answerCallbackQuery",
                    {
                        "callback_query_id": cb_id,
                        "text": "Konfirmasi kedaluwarsa atau sudah dipakai. Silakan ulangi dari menu File Saya.",
                        "show_alert": True,
                    },
                )
                return {"ok": True, "invalid_nonce": True}

            from app.services.telegram_workspace_service import (
                _format_size,
                _storage_footer,
                delete_all_user_files,
            )

            await _send_raw_telegram_method(
                "answerCallbackQuery",
                {"callback_query_id": cb_id, "text": "Menghapus semua file..."},
            )
            if msg.get("message_id"):
                try:
                    await _send_raw_telegram_method(
                        "editMessageText",
                        {
                            "chat_id": chat_id,
                            "message_id": msg.get("message_id"),
                            "text": "⏳ Sedang menghapus semua file...",
                        },
                    )
                except Exception:
                    pass

            try:
                res = delete_all_user_files(user.id)
            except (WorkspaceError, ValueError, OSError):
                await _send_raw_telegram_method(
                    "sendMessage",
                    {
                        "chat_id": chat_id,
                        "text": "⚠️ Gagal menghapus semua file. Silakan coba kembali atau hubungi admin.",
                        "reply_markup": _workspace_menu_markup(),
                    },
                )
                return {"ok": True, "delete_all_failed": True}

            if msg.get("message_id"):
                try:
                    await _send_raw_telegram_method(
                        "deleteMessage",
                        {"chat_id": chat_id, "message_id": msg.get("message_id")},
                    )
                except Exception:
                    pass

            if res["deleted_files"] == 0 and res["failed_files"] == 0:
                summary = "Belum ada file yang tersimpan untuk dihapus."
            else:
                lines = [
                    "✅ <b>Semua file berhasil diproses</b>",
                    f"• File dihapus: <b>{res['deleted_files']}</b>",
                    f"• Komponen dibersihkan: <b>{res['deleted_components']}</b>",
                    f"• Ruang dibebaskan: <b>{_format_size(res['freed_bytes'])}</b>",
                ]
                if res["cleared_rag"] > 0:
                    lines.append(f"• Pin Knowledge Base RAG dilepas: <b>{res['cleared_rag']}</b>")
                if res["failed_files"] > 0:
                    lines.append(f"• Gagal dihapus: <b>{res['failed_files']}</b> file")
                summary = "\n".join(lines)

            try:
                footer = (_storage_footer(user.id) or "").strip()
                if footer:
                    summary = f"{summary}\n\n{footer}"
            except Exception:
                pass

            await _send_raw_telegram_method(
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": summary,
                    "parse_mode": "HTML",
                    "reply_markup": _workspace_menu_markup(),
                },
            )
            return {"ok": True, "deleted_all": True, "result": res}

        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Aksi tidak dikenal."},
        )
        return {"ok": True, "ignored": True}

    if data.startswith("fopen:"):
        fid = data.split(":", 1)[1].strip()
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Membuka file..."},
        )
        target_update = update
        if target_update is None:
            target_update = TelegramCentralUpdate(
                update_id=int(str(callback_query.get("id") or "0").isdigit() and callback_query["id"] or 0),
                telegram_user_id=sender_id,
                telegram_message_id=msg.get("message_id"),
                status="processing",
            )
        handled = await _handle_filesaya_command(f"/unduh {fid}", db, user, chat_id, target_update)
        if not handled:
            await _handle_filesaya_command(f"/baca {fid}", db, user, chat_id, target_update)
        return {"ok": True, "opened": True}

    if data.startswith("fcancel:"):
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Penghapusan dibatalkan."},
        )
        if msg.get("message_id"):
            try:
                await _send_raw_telegram_method(
                    "deleteMessage",
                    {"chat_id": chat_id, "message_id": msg.get("message_id")},
                )
            except Exception:
                pass
        await _send_filesaya_list(chat_id, user.id)
        return {"ok": True, "cancelled": True}

    if data.startswith("fdel:"):
        fid = data.split(":", 1)[1].strip()
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Konfirmasi hapus file"},
        )
        await _send_delete_confirmation(chat_id, user.id, fid)
        return {"ok": True, "confirmation_sent": True}

    fid = data.split(":", 1)[1].strip()
    target_update = update
    if target_update is None:
        target_update = TelegramCentralUpdate(
            update_id=int(str(callback_query.get("id") or "0").isdigit() and callback_query["id"] or 0),
            telegram_user_id=sender_id,
            telegram_message_id=msg.get("message_id"),
            status="processing",
        )
    await _handle_filesaya_command(f"/konfirmasi_hapus {fid}", db, user, chat_id, target_update)
    await _send_raw_telegram_method(
        "answerCallbackQuery",
        {"callback_query_id": cb_id, "text": "File telah dihapus."},
    )
    if msg.get("message_id"):
        try:
            await _send_raw_telegram_method(
                "deleteMessage",
                {"chat_id": chat_id, "message_id": msg.get("message_id")},
            )
        except Exception:
            pass
    await _send_filesaya_list(chat_id, user.id)
    return {"ok": True, "deleted": True}


async def _send_message(
    chat_id: int,
    text: str,
    reply_markup: dict | None = None,
    reply_to_message_id: int | None = None,
) -> bool | None:
    """Kirim pesan melalui bot pusat dengan format Telegram HTML rapi."""
    import html as _html
    import re as _re

    if not OMAI_TELEGRAM_BOT_TOKEN:
        return False

    chunks = _split_markdown_chunks(text, limit=3200)
    sent_any = False

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            for idx, raw_chunk in enumerate(chunks):
                html_chunk = _markdown_to_telegram_html(raw_chunk)
                use_html = True
                payload_data: dict = {
                    "chat_id": chat_id,
                    "text": html_chunk,
                    "parse_mode": "HTML",
                }
                if idx == 0 and reply_to_message_id:
                    payload_data["reply_parameters"] = {
                        "message_id": int(reply_to_message_id),
                        "allow_sending_without_reply": True,
                    }
                if reply_markup is not None and len(chunks) == 1:
                    payload_data["reply_markup"] = reply_markup

                delivered = False
                for attempt in range(3):
                    try:
                        response = await client.post(
                            f"https://api.telegram.org/bot{OMAI_TELEGRAM_BOT_TOKEN}/sendMessage",
                            json=payload_data,
                        )
                        if response.status_code == 200:
                            payload = response.json()
                            if isinstance(payload, dict) and payload.get("ok"):
                                delivered = True
                                break
                            print(f"[telegram] sendMessage not ok (chunk {idx}): {payload}", flush=True)
                            return None if sent_any else False

                        if response.status_code == 400 and use_html:
                            use_html = False
                            plain_text = _html.unescape(_re.sub(r"<[^>]+>", "", html_chunk))
                            payload_data = {"chat_id": chat_id, "text": plain_text[:4000]}
                            if reply_markup is not None and len(chunks) == 1:
                                payload_data["reply_markup"] = reply_markup
                            continue

                        print(f"[telegram] sendMessage HTTP {response.status_code} (chunk {idx}): {response.text[:200]}", flush=True)
                        if response.status_code in (429, 500, 502, 503, 504) and attempt < 2:
                            await asyncio.sleep(1.5 * (attempt + 1))
                            continue
                        return None if sent_any else False

                    except (httpx.RequestError, ValueError) as exc:
                        print(f"[telegram] sendMessage error (chunk {idx}, attempt {attempt + 1}): {type(exc).__name__}: {exc}", flush=True)
                        if attempt < 2:
                            await asyncio.sleep(1.5 * (attempt + 1))
                            continue
                        return None

                if not delivered:
                    return None if sent_any else False
                sent_any = True

        return True

    except Exception as exc:
        print(f"[telegram] sendMessage unexpected error: {type(exc).__name__}: {exc}", flush=True)
        return None



from app.services.automation_scheduler import (
    SCHEDULE_PRESETS,
    ensure_automation_scheduler_started,
    get_user_workflow_schedule,
    remove_workflow_schedules,
    set_custom_daily_schedule,
    set_user_workflow_schedule,
)
from app.services.automation_blueprints import (
    install_verified_blueprint,
    list_verified_blueprints,
)


def _render_blueprint_links_html() -> str:
    bot_uname = _automation_bot_username()
    lines = []
    for idx, bp in enumerate(list_verified_blueprints(), start=1):
        slug = bp['slug']
        title = html.escape(bp['title'])
        lines.append(f'{idx}. <a href="https://t.me/{bot_uname}?start=a_bp_{slug}">{title}</a>')
    return '\n'.join(lines)


def _user_auto_enabled_ids(user_id: str) -> set[str]:
    state = _qa_load_state()
    raw = (state.get("user_enabled_automations") or {}).get(str(user_id)) or []
    return {str(x) for x in raw if x}


def _set_user_auto_enabled(user_id: str, wf_id: str, enabled: bool) -> None:
    uid = str(user_id)
    wf = str(wf_id)

    def _mutate(state: dict) -> None:
        mapping = state.setdefault("user_enabled_automations", {})
        current = {str(x) for x in (mapping.get(uid) or []) if x}
        if enabled:
            current.add(wf)
        else:
            current.discard(wf)
        mapping[uid] = sorted(current)

    _qa_mutate_state(_mutate)


def _automation_bot_username() -> str:
    raw = (
        OMAI_TELEGRAM_BOT_USERNAME
        or os.getenv("OMAI_TELEGRAM_BOT_USERNAME")
        or "OMAI_user_Bot"
    )
    return str(raw).strip().lstrip("@")


def _format_automation_list_text(
    items: list[dict],
    enabled_ids: set[str],
    notice: str | None = None,
    user_id: str | None = None,
) -> str:
    bot_uname = _automation_bot_username()
    lines = ["⚙️ <b>AUTOMASI SAYA</b>"]
    if notice:
        lines.extend(["", html.escape(notice)])
    lines.extend(["", f"Total automasi tersedia: {len(items)}", ""])

    for index, item in enumerate(items, start=1):
        wf_id = str(item.get("id") or "").strip()
        wf_name = html.escape(str(item.get("name") or "Workflow").strip())
        is_enabled = wf_id in enabled_ids
        status_badge = "🟢 Aktif" if is_enabled else "⚪️ Tidak Aktif"

        description = str(item.get("description") or "-").strip()
        description_safe = html.escape(description[:260])

        schema = item.get("input_schema") or {}
        properties = schema.get("properties") or {}
        required = set(schema.get("required") or [])
        if properties:
            fields = [
                f"{key}{' (wajib)' if key in required else ''}"
                for key in list(properties.keys())[:15]
            ]
            input_text = html.escape(", ".join(fields))
        else:
            input_text = "tidak ada parameter"

        toggle_cmd = f"a_off_{wf_id}" if is_enabled else f"a_on_{wf_id}"
        toggle_label = "Non-Aktifkan" if is_enabled else "Aktifkan"
        toggle_link = f'<a href="https://t.me/{bot_uname}?start={toggle_cmd}">{toggle_label}</a>'
        hist_link = f'<a href="https://t.me/{bot_uname}?start=a_hist_{wf_id}">Riwayat</a>'
        sched_info = get_user_workflow_schedule(str(user_id), wf_id) if user_id else None
        sched_text = html.escape(str(sched_info["label"])) if sched_info else "Nonaktif"
        sched_link = f'<a href="https://t.me/{bot_uname}?start=a_sched_{wf_id}">Jadwal</a>'
        run_link = f'<a href="https://t.me/{bot_uname}?start=a_run_{wf_id}">Terapkan</a>'
        del_link = f'<a href="https://t.me/{bot_uname}?start=a_del_{wf_id}">Hapus</a>'

        lines.extend([
            f"{index}. <b>{wf_name}</b> — {status_badge}",
            f"Deskripsi : {description_safe} | Input: {input_text} | Jadwal: {sched_text}",
            f"Tombol/Link : {toggle_link} | {sched_link} | {hist_link} | {run_link} | {del_link}",
            "",
        ])

    return "\n".join(lines).strip()


async def _send_automation_list_message(
    chat_id: int,
    items: list[dict],
    enabled_ids: set[str],
    notice: str | None = None,
    user_id: str | None = None,
) -> bool | None:
    ensure_automation_scheduler_started()
    text_html = _format_automation_list_text(items, enabled_ids, notice=notice, user_id=user_id)
    if len(text_html) <= 4000:
        return await _send_raw_telegram_method(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": text_html,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
                "reply_markup": _workspace_menu_markup(),
            },
        )
    # Jika daftar sangat panjang, pecah per 5 item agar tag HTML tetap utuh
    sent_any = False
    chunk_size = 5
    for start in range(0, len(items), chunk_size):
        chunk = items[start : start + chunk_size]
        part_html = _format_automation_list_text(
            chunk,
            enabled_ids,
            notice=notice if start == 0 else None,
            user_id=user_id,
        )
        ok = await _send_raw_telegram_method(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": part_html[:4000],
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
                "reply_markup": _workspace_menu_markup(),
            },
        )
        if ok:
            sent_any = True
    return sent_any


def _automation_inline_markup(items: list[dict], enabled_ids: set[str] | None = None, limit: int = 10) -> dict | None:
    enabled = enabled_ids or set()
    rows = []
    for item in items[:limit]:
        wf_id = str(item.get("id") or "").strip()
        wf_name = str(item.get("name") or "Workflow").strip()
        if not wf_id:
            continue
        is_enabled = wf_id in enabled
        if is_enabled:
            run_cb = f"arun:{wf_id}"
            off_cb = f"aoff:{wf_id}"
            if len(run_cb.encode("utf-8")) <= 64 and len(off_cb.encode("utf-8")) <= 64:
                label = wf_name if len(wf_name) <= 22 else f"{wf_name[:19]}..."
                rows.append([
                    {"text": f"▶️ Jalankan: {label}", "callback_data": run_cb},
                    {"text": "🔕 Nonaktifkan", "callback_data": off_cb},
                ])
        else:
            on_cb = f"aon:{wf_id}"
            if len(on_cb.encode("utf-8")) <= 64:
                label = wf_name if len(wf_name) <= 24 else f"{wf_name[:21]}..."
                rows.append([{"text": f"🔌 Aktifkan: {label}", "callback_data": on_cb}])
    if not rows:
        return None
    rows.append([{"text": "🧾 Riwayat Eksekusi", "callback_data": "ahist"}])
    return {"inline_keyboard": rows}


_INLINE_SUPPORT_CACHE: dict[str, object] = {"checked_at": 0.0, "supported": False}


async def _bot_supports_inline_queries() -> bool:
    import time

    now = time.time()
    if now - float(_INLINE_SUPPORT_CACHE.get("checked_at") or 0.0) < 60.0:
        return bool(_INLINE_SUPPORT_CACHE.get("supported"))

    supported = False
    if OMAI_TELEGRAM_BOT_TOKEN:
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(
                    f"https://api.telegram.org/bot{OMAI_TELEGRAM_BOT_TOKEN}/getMe"
                )
                data = resp.json()
                supported = bool((data.get("result") or {}).get("supports_inline_queries"))
        except Exception:
            supported = bool(_INLINE_SUPPORT_CACHE.get("supported"))

    _INLINE_SUPPORT_CACHE["checked_at"] = now
    _INLINE_SUPPORT_CACHE["supported"] = supported
    return supported


def _get_profession_prompt_templates(profession_raw: str | None) -> tuple[str, list[tuple[str, str]]]:
    raw = str(profession_raw or "").strip()
    low = raw.lower()

    is_lecturer = any(
        k in low
        for k in ("dosen", "guru", "pengajar", "akademisi", "pendidik", "lecturer", "peneliti", "kaprodi", "dekan")
    )
    is_student = any(k in low for k in ("mahasiswa", "mahasiswi", "pelajar", "student", "pascasarjana", "magister", "doktor", "promovendus"))

    from app.services.web_chat_commands import _get_specialized_profession_prompts

    specialized = _get_specialized_profession_prompts(raw)
    if specialized is not None:
        return specialized

    if is_lecturer and not is_student:
        label = raw or "Dosen Teknik Informatika"
        items: list[tuple[str, str]] = [
            (
                "📑 Proposal Hibah Penelitian BIMA (DOCX)",
                "Susun kerangka dan draf proposal penelitian hibah BIMA skema [PDP/Fundamental/Terapan] berjudul [Judul Penelitian] (TKT [Awal] ke [Target]) lengkap dengan pendahuluan, kebaruan, peta jalan, metode, dan jadwal dalam format DOCX.",
            ),
            (
                "💰 RAB Penelitian BIMA Berumus (XLSX)",
                "Buatkan Rencana Anggaran Biaya (RAB) penelitian skema [Nama Skema] plafon [Rp50 juta/Rp150 juta] sesuai komponen panduan BIMA (bahan, pengumpulan data, analisis, sewa alat, pelaporan/luaran) dalam file XLSX berumus.",
            ),
            (
                "📝 Aplikasi Ujian UTS/UAS (GAS + Sheet)",
                "[prompt] Buatkan aplikasi ujian [UTS/UAS] online mata kuliah [Nama MK] menggunakan Google Apps Script (Code.gs dan Index.html) dengan database Google Sheets (Peserta, Bank_Soal, Hasil_Ujian), login NIM & password, navigasi soal satu per satu, timer [Durasi] menit auto-submit, hitung nilai otomatis di server, serta [Jumlah] soal berbasis CPMK & Taksonomi Bloom. [/prompt]",
            ),
            (
                "📐 RPS Berbasis OBE",
                "Susun RPS OBE mata kuliah [Nama MK] ([SKS] SKS) lengkap dengan CPL, CPMK, Sub-CPMK, bobot asesmen, dan rencana 16 minggu.",
            ),
            (
                "🧪 Modul Praktikum",
                "Buat panduan praktikum [Topik/Stack] meliputi tujuan, persiapan alat/lingkungan, langkah uji coba, studi kasus, dan tugas latihan.",
            ),
            (
                "📝 Soal & Rubrik Nilai",
                "Buatkan [Jumlah] soal [UTS/UAS/Kuis] bertingkat untuk [Topik] beserta kunci/pembahasan dan rubrik penilaian terukur.",
            ),
            (
                "🎓 Bimbingan Skripsi",
                "Review naskah [Proposal/Skripsi] mahasiswa topik [Judul] bagian [Bab/Bagian], soroti celah logika/metode, dan beri catatan revisi.",
            ),
            (
                "🔬 Ide Topik Riset",
                "Berikan 5 ide topik riset di bidang [AI/RPL/Basis Data/SI/Robotika] lengkap dengan rumusan masalah, metode, dan target luaran.",
            ),
            (
                "📄 Draf Paper IEEE",
                "Susun kerangka dan draf awal artikel format IEEE tentang [Judul/Topik] (Abstract, Introduction, Method, Evaluation, Conclusion).",
            ),
            (
                "📚 Audit Sitasi & Pustaka",
                "Evaluasi kekuatan argumen dan kebutuhan sitasi pada paragraf berikut serta rapikan format daftar pustaka [IEEE/APA]: [Tempel teks]",
            ),
            (
                "🗄️ Arsitektur & ERD",
                "Rancang arsitektur sistem, alur proses, dan rancangan tabel/ERD (entitas, atribut, relasi) untuk studi kasus [Nama Sistem].",
            ),
            (
                "🐞 Debug & Solusi Kode",
                "Analisis error/masalah pada kode atau query berikut, jelaskan penyebab utamanya, dan berikan perbaikan yang siap diuji: [Tempel kode/error]",
            ),
            (
                "📊 Slide Kuliah & Riset",
                "Susun outline slide presentasi tentang [Topik] ([Jumlah] slide) berisi poin inti, saran diagram/tabel, dan catatan penyampaian.",
            ),
        ]
        return label, items

    label = raw or "Mahasiswa Teknik Informatika"
    items = [
        (
            "📑 Proposal Skripsi / Tesis / Disertasi (DOCX)",
            "Buatkan draf proposal [Skripsi/Tesis/Disertasi] berjudul [Judul Penelitian] bidang [Program Studi] lengkap dengan Bab I Pendahuluan, Bab II Tinjauan Pustaka, dan Bab III Metodologi Penelitian dalam format DOCX.",
        ),
        (
            "📘 Penyusunan Bab Naskah Akademik (DOCX)",
            "Susunkan draf [Bab I/Bab II/Bab III/Bab IV/Bab V] [Skripsi/Tesis/Disertasi] berjudul [Judul Penelitian] dengan pendekatan [Kuantitatif/Kualitatif/R&D] dalam format DOCX.",
        ),
        (
            "📊 Matriks Keselarasan Penelitian (XLSX)",
            "Buatkan matriks keselarasan penelitian [Skripsi/Tesis/Disertasi] berjudul [Judul Penelitian] dalam file XLSX berisi kolom Rumusan Masalah, Tujuan, Hipotesis, Variabel/Indikator, Instrumen, dan Teknik Analisis.",
        ),
        (
            "🎤 Slide Seminar Proposal / Sidang (PPTX)",
            "Susunkan slide presentasi [Seminar Proposal/Seminar Hasil/Sidang Akhir] untuk [Skripsi/Tesis/Disertasi] berjudul [Judul Penelitian] sebanyak [12] slide dalam format PPTX.",
        ),
        (
            "🔍 Audit Bab & Simulasi Pertanyaan Penguji",
            "Periksa keselarasan logika dan metodologi pada draf [Bab/Proposal] berikut, tampilkan tabel perbaikan, serta berikan 10 pertanyaan kritis penguji sidang: [Tempel draf]",
        ),
        (
            "📚 Ringkas Materi & Soal",
            "Ringkas materi kuliah [Topik/Bab] menjadi poin inti, analogi sederhana, dan 5 soal latihan beserta pembahasannya.",
        ),
        (
            "🎓 Kerangka Skripsi",
            "Susun kerangka Bab 1–3 untuk skripsi berjudul [Judul Sementara], meliputi latar belakang, rumusan masalah, tujuan, dan metode.",
        ),
        (
            "🔬 Ide Judul Skripsi/Riset",
            "Berikan 5 rekomendasi judul di bidang [AI/Web/Mobile/Basis Data/IoT] lengkap dengan masalah, metode, dan data yang dibutuhkan.",
        ),
        (
            "✍️ Parafrase Akademik",
            "Perbaiki gaya bahasa paragraf berikut agar formal, objektif, dan natural tanpa mengubah makna aslinya: [Tempel paragraf]",
        ),
        (
            "🧪 Laporan Praktikum",
            "Bantu susun laporan praktikum [Nama Praktikum/Topik] (tujuan, alat/bahan, langkah kerja, hasil percobaan, analisis, dan kesimpulan).",
        ),
        (
            "🗄️ Rancang ERD & Database",
            "Buatkan rancangan ERD (entitas, atribut, primary/foreign key, relasi) dan skema tabel SQL untuk aplikasi [Nama Aplikasi].",
        ),
        (
            "📄 Draf Paper IEEE",
            "Susun kerangka dan draf awal paper format IEEE tentang [Judul/Topik] (Abstract, Introduction, Method, Results, Conclusion).",
        ),
        (
            "📚 Cek Sitasi & Referensi",
            "Periksa bagian yang perlu diberi sitasi dan rapikan format daftar pustaka [IEEE/APA] pada teks berikut: [Tempel teks]",
        ),
        (
            "🐞 Debug Kode / Error",
            "Jelaskan penyebab error pada kode/program berikut dan berikan solusi perbaikan langkah demi langkah: [Tempel kode & pesan error]",
        ),
        (
            "📊 Slide Presentasi / Sidang",
            "Susun outline slide presentasi tentang [Topik/Skripsi] ([Jumlah] slide) berisi poin singkat per slide dan catatan penjelasan.",
        ),
    ]
    return label, items



def _get_automation_prompt_templates(profession_raw: str | None = None) -> list[tuple[str, str]]:
    raw = str(profession_raw or "").strip().lower()
    is_lecturer = any(
        k in raw
        for k in ("dosen", "guru", "pengajar", "akademisi", "pendidik", "lecturer", "peneliti", "kaprodi", "dekan")
    )
    is_student = any(k in raw for k in ("mahasiswa", "mahasiswi", "pelajar", "student"))

    if is_lecturer and not is_student:
        return [
            (
                "📅 Pengingat Jadwal Kuliah",
                "Setiap hari kerja pukul [07.00 WIT], ambil jadwal mengajar/bimbingan hari ini dari [Google Calendar/Sheet] dan kirim ringkasannya ke Telegram.",
            ),
            (
                "📥 Rekap Tugas / Form Kelas",
                "Pantau pengisian [Google Form/Sheet] untuk kelas [Nama MK], rekap status mahasiswa, dan kirim ringkasan ke Telegram tiap sore.",
            ),
            (
                "🔬 Pantau Riset & Publikasi",
                "Ambil artikel terbaru tentang [Topik Riset/IEEE/SINTA] dari RSS/feed, rangkum poin utamanya dengan AI, lalu kirim ke Telegram tiap [Senin 08.00 WIT].",
            ),
            (
                "🎓 Antrean Bimbingan Skripsi",
                "Cek update draf atau catatan bimbingan di [Google Drive/Sheet], ringkas progres tiap mahasiswa, dan kirim ke Telegram sebelum jadwal bimbingan.",
            ),
            (
                "✉️ Ringkas Email Akademik",
                "Pantau email masuk terkait [Prodi/Fakultas/Hibah/Jurnal], ekstrak poin penting dan tenggat waktu, lalu kirim ke Telegram.",
            ),
            (
                "📰 Digest Berita Teknologi",
                "Ambil 5 berita terbaru tentang [AI/Informatika/Pendidikan Tinggi] dari RSS, rangkum dalam bahasa Indonesia, dan kirim ke Telegram pagi hari.",
            ),
            (
                "📊 Rekap Absensi & Nilai",
                "Setiap ada perubahan data di Sheet [Rekap Nilai/Absensi], hitung ringkasan ketuntasan dan kirim notifikasi ke Telegram.",
            ),
            (
                "📌 Notifikasi Pengumuman",
                "Pantau halaman/RSS [Pengumuman Kampus/Lembaga], deteksi item baru, ringkas isinya, dan kirim ke Telegram.",
            ),
            (
                "🗂️ Backup Catatan Kuliah",
                "Setiap akhir pekan, rangkum catatan/log penting dari [Folder/Sheet] menjadi ringkasan mingguan dan kirim ke Telegram.",
            ),
            ("🧪 Susun Lembar Evaluasi & Soal Uji AI (XLSX)", "Susunkan lembar evaluasi dan 8 soal uji (Normal, Data kurang, Jebakan fakta, Melewati batas, Instruksi terselubung, Salah skill, Format file) untuk menguji skill [Nama Skill/Chatbot] lengkap dengan ekspektasi jawaban, rubrik skor 0–2, dan rumus rekap kelulusan dalam format XLSX."),
                ("🤖 Rancang Alur Otomatisasi & Agen AI (DOCX)", "Rancang arsitektur otomatisasi untuk proses [Nama Pekerjaan Berulang] menggunakan [n8n/Google Sheets/Telegram] lengkap dengan tabel Langkah | Pelaku | Masukan | Keluaran | Pemeriksaan | Penanganan Gagal, pengaman Human-in-the-Loop, dan skenario pengujian dalam format DOCX."),
                ("✨ Perbaiki & Optimasi Prompt", "Audit dan perbaiki prompt berikut menggunakan 6 unsur prompt efektif (Tujuan, Konteks, Bahan berpemisah, Batasan, Format, Contoh), tampilkan masalah prompt asli, versi perbaikan siap salin, dan alasan perubahannya: [Tempel prompt asli]"),
                ("🔎 Verifikasi Fakta & Audit Referensi (DOCX)", "Periksa kebenaran klaim, angka, dan referensi ilmiah/peraturan pada teks berikut dengan memisahkan fakta dan opini, menyusun tabel Klaim | Status | Bukti | Sumber & Tanggal | Catatan, serta menandai bagian yang belum dapat diverifikasi: [Tempel teks]"),
                (
                "🔔 Pengingat Deadline Tridarma",
                "Cek tenggat [BKD/RPS/Hibah/Seminar] dari kalender atau sheet setiap [Senin 07.30 WIT] dan kirim pengingat ke Telegram.",
            ),
        ]

    return [
        (
            "🗓️ Pengingat Jadwal Kuliah",
            "Setiap hari pukul [07.00 WIT], ambil jadwal kuliah & praktikum hari ini dari [Google Calendar/Sheet] dan kirim ke Telegram.",
        ),
        (
            "⏰ Pengingat Deadline Tugas",
            "Cek daftar tugas & tenggat di [Google Sheets/Notion/Calendar] tiap [08.00 WIT] dan kirim pengingat prioritas ke Telegram.",
        ),
        (
            "🔬 Pantau Topik Skripsi/Riset",
            "Ambil artikel/berita terbaru tentang [Topik Skripsi/AI/Web] dari RSS, rangkum poin pentingnya, dan kirim ke Telegram tiap [Senin 08.30 WIT].",
        ),
        (
            "📥 Rekap Catatan Praktikum",
            "Setiap ada catatan/data baru di Sheet [Log Praktikum], buat ringkasan poin penting dan kirim notifikasi ke Telegram.",
        ),
        (
            "✉️ Ringkas Email Kampus",
            "Pantau email masuk dengan kata kunci [Dosen/Akademik/Beasiswa/Magang], ekstrak info inti & deadline, lalu kirim ke Telegram.",
        ),
        (
            "📰 Digest Berita & Tech",
            "Ambil 5 berita terbaru tentang [Topik/Teknologi] dari RSS, rangkum singkat dalam bahasa Indonesia, lalu kirim ke Telegram pagi hari.",
        ),
        (
            "📖 Target Belajar Harian",
            "Setiap malam pukul [20.00 WIT], kirim ringkasan target belajar/progres [Skripsi/Materi] untuk esok hari ke Telegram.",
        ),
        (
            "💰 Catatan Keuangan Kuliah",
            "Setiap ada entri pengeluaran baru di Sheet [Keuangan Bulanan], rekap total pemakaian dan kirim notifikasi ke Telegram.",
        ),
        (
            "📌 Pantau Info Beasiswa/Lomba",
            "Cek pembaruan dari [Sumber RSS/Halaman Info], saring yang relevan dengan [Bidang/Jurusan], dan kirim ringkasannya ke Telegram.",
        ),
        (
            "📝 Ringkasan Materi Mingguan",
            "Setiap [Minggu 16.00 WIT], rangkum poin utama catatan [Mata Kuliah] dari [Sumber] dan kirimkan ke Telegram untuk review.",
        ),
    ]



def _build_prompt_menu_payload(
    user: User,
    category: str,
    supports_inline: bool,
) -> tuple[str, dict]:
    prof_label, prof_items = _get_profession_prompt_templates(getattr(user, "profession", None))
    auto_items = _get_automation_prompt_templates(getattr(user, "profession", None))

    is_auto = category == "auto"
    active_items = auto_items if is_auto else prof_items
    mode_hint = (
        "Klik tombol <b>Salin</b> di bawah (atau ketuk teks monospace) untuk <b>menyalin prompt</b>, lalu <b>tempel (paste)</b> ke textbox chat, edit bagian <code>[...]</code>, dan kirim."
    )

    if is_auto:
        header = (
            "💡 <b>CONTOH PROMPT AUTOMASI (n8n)</b>\n"
            f"Profesi Profil: <b>{html.escape(prof_label)}</b>\n\n"
            f"{mode_hint}\n"
            "<i>Tips: Tekan menu ➕ Buat Automasi terlebih dahulu sebelum mengirim prompt automasi.</i>\n"
        )
    else:
        header = (
            "💡 <b>DAFTAR PROMPT PROFESI</b>\n"
            f"Profesi Profil: <b>{html.escape(prof_label)}</b>\n\n"
            f"{mode_hint}\n"
        )

    lines = [header]
    rows: list[list[dict]] = [
        [
            {
                "text": ("• 💼 Prompt Profesi •" if not is_auto else "💼 Prompt Profesi"),
                "callback_data": "pmenu:prof",
            },
            {
                "text": ("• ⚙️ Contoh Automasi •" if is_auto else "⚙️ Contoh Automasi"),
                "callback_data": "pmenu:auto",
            },
        ]
    ]

    for idx, (title, prompt_text) in enumerate(active_items, start=1):
        safe_prompt = prompt_text.strip()[:248]
        lines.append(
            f"{_num_emoji(idx)} <b>{html.escape(title)}</b>\n"
            f"<code>{html.escape(safe_prompt)}</code>\n"
        )
        rows.append([
            {
                "text": f"📋 {idx}. {title}",
                "copy_text": {"text": safe_prompt},
            }
        ])

    return "\n".join(lines).strip()[:4000], {"inline_keyboard": rows}


async def _run_automation_run_task(
    user_id: str,
    chat_id: int,
    run_cmd: str,
    central_update_id: str | None,
) -> None:
    """Jalankan arun: di latar belakang dengan sesi DB sendiri."""
    from app.models.database import SessionLocal

    wdb = SessionLocal()
    try:
        wuser = wdb.get(User, user_id)
        if not wuser or not wuser.is_active or wuser.status != "active":
            await _send_message(
                chat_id,
                "Akun ONE MASTER AI belum aktif. Silakan hubungi admin.",
                reply_markup=_workspace_menu_markup(),
            )
            return
        wupdate = (
            wdb.get(TelegramCentralUpdate, central_update_id)
            if central_update_id
            else TelegramCentralUpdate(
                update_id=0,
                telegram_user_id=chat_id,
                status="processing",
            )
        )
        if central_update_id and wupdate is not None:
            wupdate.status = "processing"
            wupdate.error_code = None
            wupdate.completed_at = None
            wupdate.user_id = wuser.id
            wdb.commit()
        await _handle_automation_command(
            text=run_cmd,
            command="/automation_run",
            db=wdb,
            user=wuser,
            chat_id=chat_id,
            update=wupdate,
        )
    except Exception as exc:
        print(
            f"[telegram] automation background error: {type(exc).__name__}",
            flush=True,
        )
        try:
            wdb.rollback()
            if central_update_id:
                wupdate = wdb.get(TelegramCentralUpdate, central_update_id)
                if wupdate is not None and wupdate.status not in ("completed", "failed"):
                    wupdate.status = "needs_review"
                    wupdate.error_code = "automation_background_error"
                    wupdate.completed_at = None
                    wdb.commit()
        except Exception:
            try:
                wdb.rollback()
            except Exception:
                pass
        try:
            await _send_message(
                chat_id,
                "Automasi mengalami kendala internal. Periksa /automation_history "
                "sebelum mencoba kembali.",
                reply_markup=_workspace_menu_markup(),
            )
        except Exception:
            pass
    finally:
        wdb.close()


async def _handle_automation_callback(
    callback_query: dict,
    db: Session,
    update: TelegramCentralUpdate | None = None,
) -> dict | None:
    cb_id = str(callback_query.get("id") or "")
    data = str(callback_query.get("data") or "")
    sender = callback_query.get("from") or {}
    msg = callback_query.get("message") or {}
    chat = msg.get("chat") or {}

    if data in {"pmenu:prof", "pmenu:auto"}:
        sender_id = sender.get("id")
        chat_id = chat.get("id")
        if (
            chat.get("type") != "private"
            or not isinstance(sender_id, int)
            or isinstance(sender_id, bool)
            or not isinstance(chat_id, int)
            or isinstance(chat_id, bool)
            or sender_id != chat_id
        ):
            await _send_raw_telegram_method(
                "answerCallbackQuery",
                {"callback_query_id": cb_id, "text": "Hanya di chat pribadi.", "show_alert": True},
            )
            return {"ok": True, "ignored": True}
        link = (
            db.query(TelegramCentralLink)
            .filter(
                TelegramCentralLink.telegram_user_id == sender_id,
                TelegramCentralLink.is_active.is_(True),
            )
            .first()
        )
        cb_user = db.get(User, link.user_id) if link and link.user_id else None
        if not link or cb_user is None or not cb_user.is_active or cb_user.status != "active":
            await _send_raw_telegram_method(
                "answerCallbackQuery",
                {"callback_query_id": cb_id, "text": "Akun Telegram belum terhubung.", "show_alert": True},
            )
            return {"ok": True}
        category = "auto" if data == "pmenu:auto" else "prof"
        supports_inline = await _bot_supports_inline_queries()
        menu_html, markup = _build_prompt_menu_payload(cb_user, category, supports_inline)
        await _send_raw_telegram_method("answerCallbackQuery", {"callback_query_id": cb_id})
        if msg.get("message_id"):
            await _send_raw_telegram_method(
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": msg.get("message_id"),
                    "text": menu_html,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                    "reply_markup": markup,
                },
            )
        return {"ok": True, "prompt_menu_switched": category}

    if not (data == "ahist" or data.startswith(("arun:", "aon:", "aoff:"))):
        return None

    sender_id = sender.get("id")
    chat_id = chat.get("id")
    if (
        chat.get("type") != "private"
        or not isinstance(sender_id, int)
        or isinstance(sender_id, bool)
        or not isinstance(chat_id, int)
        or isinstance(chat_id, bool)
        or sender_id != chat_id
    ):
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Hanya di chat pribadi.", "show_alert": True},
        )
        return {"ok": True, "ignored": True}

    link = (
        db.query(TelegramCentralLink)
        .filter(
            TelegramCentralLink.telegram_user_id == sender_id,
            TelegramCentralLink.is_active.is_(True),
        )
        .first()
    )
    user = db.get(User, link.user_id) if link and link.user_id else None
    if not link or not user or not user.is_active or user.status != "active":
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Akun belum terhubung.", "show_alert": True},
        )
        return {"ok": True, "unlinked": True}

    target_update = update
    if target_update is None:
        target_update = TelegramCentralUpdate(
            update_id=0,
            telegram_user_id=sender_id,
            telegram_message_id=msg.get("message_id"),
            status="processing",
        )

    if data == "ahist":
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Memuat riwayat..."},
        )
        await _handle_automation_command(
            text="/automation_history",
            command="/automation_history",
            db=db,
            user=user,
            chat_id=chat_id,
            update=target_update,
        )
        return {"ok": True, "automation_history": True}

    action_prefix, wf_id = data.split(":", 1)
    wf_id = wf_id.strip()
    avail_items = []
    target_wf = None
    try:
        avail = list_available_workflows(current_user=user, db=db)
        avail_items = avail.get("items", [])
        for item in avail_items:
            if str(item.get("id") or "") == wf_id:
                target_wf = item
                break
    except Exception:
        target_wf = None

    if target_wf is None:
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Workflow tidak ditemukan.", "show_alert": True},
        )
        return {"ok": True, "automation_not_found": True}

    if action_prefix in {"aon", "aoff"}:
        turn_on = action_prefix == "aon"
        _set_user_auto_enabled(str(user.id), wf_id, turn_on)
        enabled_ids = _user_auto_enabled_ids(str(user.id))
        updated_text = _format_automation_list_text(avail_items, enabled_ids)
        updated_markup = _automation_inline_markup(avail_items, enabled_ids)
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {
                "callback_query_id": cb_id,
                "text": "✅ Automasi diaktifkan! Siap dijalankan." if turn_on else "🔕 Automasi dinonaktifkan.",
            },
        )
        if msg.get("message_id"):
            await _send_raw_telegram_method(
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": msg.get("message_id"),
                    "text": updated_text,
                    "reply_markup": updated_markup,
                },
            )
        return {"ok": True, "automation_toggled": turn_on}

    if wf_id not in _user_auto_enabled_ids(str(user.id)):
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {
                "callback_query_id": cb_id,
                "text": "Silakan klik tombol Aktifkan terlebih dahulu sebelum menjalankan automasi ini.",
                "show_alert": True,
            },
        )
        return {"ok": True, "automation_not_enabled": True}

    auto_payload = _build_autofill_automation_payload(target_wf, chat_id)
    run_cmd = (
        f"/automation_run {wf_id} {json.dumps(auto_payload, ensure_ascii=False)}"
        if auto_payload
        else f"/automation_run {wf_id}"
    )

    await _send_raw_telegram_method(
        "answerCallbackQuery",
        {"callback_query_id": cb_id, "text": "Menjalankan workflow..."},
    )
    central_update_id = getattr(target_update, "id", None)
    task = asyncio.create_task(
        _run_automation_run_task(
            str(user.id),
            chat_id,
            run_cmd,
            str(central_update_id) if central_update_id else None,
        )
    )
    _AUTOMATION_BG_TASKS.add(task)
    task.add_done_callback(_AUTOMATION_BG_TASKS.discard)
    return {
        "ok": True,
        "automation_queued": True,
        "background_queued": True,
    }


def _build_autofill_automation_payload(target_wf: dict, chat_id: int) -> dict:
    """Isi otomatis seluruh parameter input workflow agar tombol Terapkan langsung berjalan."""
    schema = target_wf.get("input_schema") or {}
    properties = schema.get("properties") or {}
    required = list(schema.get("required") or [])
    keys = list(properties.keys()) or required
    if not keys:
        return {}

    wf_name = str(target_wf.get("name") or "")
    wf_desc = str(target_wf.get("description") or "")
    raw_context = f"{wf_name} {wf_desc}".lower()
    stop_words = {
        "menerima", "melalui", "via", "webhook", "mengambil", "ambil", "terbaru",
        "dari", "openalex", "crossref", "arxiv", "google", "news", "rss", "api",
        "merangkum", "rangkum", "ringkasan", "ringkasannya", "mengirim", "kirim",
        "telegram", "workflow", "otomatisasi", "automasi", "dengan", "yang",
        "dan", "atau", "ke", "di", "untuk", "pada", "lalu", "kemudian", "baru",
        "ide", "penelitian", "tren", "riset", "celah", "publikasi", "judul",
        "dosen", "mahasiswa", "laporan", "hasil", "data", "informasi", "dalam",
        "bahasa", "indonesia", "secara", "otomatis", "topik", "cek", "pembaruan",
    }
    tokens = [
        w for w in re.findall(r"[a-zA-Z0-9\u00C0-\u024F]+", raw_context)
        if len(w) > 2 and w not in stop_words and not w.isdigit()
    ]
    inferred_topic = " ".join(dict.fromkeys(tokens[:5])).strip()
    if len(inferred_topic) < 4:
        inferred_topic = "teknik informatika dan kecerdasan buatan"

    payload: dict = {}
    for k in keys:
        spec = properties.get(k) if isinstance(properties.get(k), dict) else {}
        ftype = str(spec.get("type") or "string").lower()
        kl = k.lower()
        if any(cid_key in kl for cid_key in ("chat_id", "telegram_id", "user_id", "recipient")):
            payload[k] = int(chat_id) if ftype in ("number", "integer") else str(chat_id)
        elif ftype in ("number", "integer"):
            payload[k] = 5
        elif ftype == "boolean":
            payload[k] = True
        elif any(tk in kl for tk in ("topik", "topic", "query", "keyword", "kata_kunci", "tema", "bidang", "subjek", "judul")):
            payload[k] = inferred_topic
        elif any(lk in kl for lk in ("bahasa", "lang", "language")):
            payload[k] = "Indonesia"
        else:
            desc_val = str(spec.get("description") or "").strip()
            payload[k] = (
                desc_val
                if (desc_val and len(desc_val) <= 80 and not desc_val.lower().startswith("isi_"))
                else inferred_topic
            )
    return payload


def _num_emoji(idx: int) -> str:
    mapping = {
        1: "1️⃣", 2: "2️⃣", 3: "3️⃣", 4: "4️⃣", 5: "5️⃣",
        6: "6️⃣", 7: "7️⃣", 8: "8️⃣", 9: "9️⃣", 10: "🔟",
    }
    return mapping.get(idx, f"{idx}.")


def _format_numbered_sections(text: str) -> str:
    text = re.sub(r"([^\n])\n(?=\d+\.\s+)", r"\1\n\n", text)
    parts = re.split(r"(?m)^\s*(\d+)\.\s+", text)
    if len(parts) < 5:
        return text

    intro = _dedupe_intro_lines(parts[0].strip()) if parts[0].strip() else ""
    formatted_items = []
    seq_num = 0
    for i in range(1, len(parts), 2):
        raw_num = int(parts[i])
        seq_num = (seq_num + 1) if (raw_num == 1 and seq_num > 0) else raw_num
        num = seq_num
        body = parts[i + 1].strip()
        lines = [re.sub(r"^[-•*]\s+", "", ln.strip()) for ln in body.splitlines() if ln.strip()]
        if not lines:
            continue
        title = lines[0]
        meta_lines: list[str] = []
        body_lines: list[str] = []
        for ln in lines[1:]:
            if re.match(r"^(?:📅|🕒|📍|💰|🔗|Sumber:|Tanggal:|Waktu:|Lokasi:|Harga:)", ln, flags=re.I):
                cleaned_meta = re.sub(r"\s*\|\s*Sumber:\s*", " • ", ln, flags=re.I)
                cleaned_meta = re.sub(r"^Sumber:\s*", "📰 ", cleaned_meta, flags=re.I)
                meta_lines.append(cleaned_meta)
            else:
                body_lines.append(ln)
        flowed = " ".join(body_lines).strip()
        detail_lines = [*meta_lines, *([flowed] if flowed else [])]
        block = f"{num}. {title}"
        if detail_lines:
            block += "\n" + "\n".join(detail_lines)
        formatted_items.append(block)

    joined = "\n\n──────────────\n\n".join(formatted_items)
    return f"{intro}\n\n{joined}".strip() if intro else joined


def _clean_embedded_json_and_md(text: str) -> str:
    cleaned = text.strip()
    m_json = re.search(r'(\{\s*"[a-zA-Z0-9_]+".*\})\s*$', cleaned, flags=re.S)
    if m_json:
        prefix = cleaned[:m_json.start()].strip()
        raw_obj = m_json.group(1)
        try:
            parsed = json.loads(raw_obj, strict=False)
            inner = _format_automation_result_data(parsed, max_len=12000)
            cleaned = f"{prefix}\n\n{inner}".strip() if prefix else inner
        except Exception:
            m_msg = re.search(r'"(?:message|result|output|text|summary)"\s*:\s*"(.*)', raw_obj, flags=re.S)
            if m_msg:
                extracted = m_msg.group(1)
                if extracted.endswith('"}'):
                    extracted = extracted[:-2]
                extracted = extracted.replace("\\n", "\n").replace('\\"', '"')
                cleaned = f"{prefix}\n\n{extracted}".strip() if prefix else extracted

    cleaned = re.sub(r"^[ \t]*([-*_=─━]){3,}[ \t]*$", "", cleaned, flags=re.M)
    cleaned = re.sub(r"^#{1,6}\s*", "", cleaned, flags=re.M)
    cleaned = cleaned.replace("**", "").replace("*(", "(").replace(")*", ")")
    cleaned = "\n".join(re.sub(r"^[-•*]\s+", "", ln.strip()) for ln in cleaned.splitlines())
    cleaned = _format_numbered_sections(cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _format_automation_result_data(data, max_len: int = 12000) -> str:
    if data is None:
        return ""
    if isinstance(data, str):
        cleaned = data.strip()
        if (cleaned.startswith("{") and cleaned.endswith("}")) or (cleaned.startswith("[") and cleaned.endswith("]")):
            try:
                parsed = json.loads(cleaned, strict=False)
                return _format_automation_result_data(parsed, max_len=max_len)
            except Exception:
                pass
        return _clean_embedded_json_and_md(cleaned)[:max_len]

    if isinstance(data, list):
        if not data:
            return "(Tidak ada data yang dikembalikan)"
        blocks = []
        for idx, item in enumerate(data, start=1):
            badge = _num_emoji(idx)
            if isinstance(item, dict):
                title = item.get("title") or item.get("name") or item.get("headline")
                body = (
                    item.get("summary")
                    or item.get("description")
                    or item.get("content")
                    or item.get("text")
                    or item.get("result")
                    or item.get("output")
                )
                link = item.get("link") or item.get("url")
                if title or body:
                    part = f"{badge} {str(title).strip()}" if title else badge
                    if body:
                        part += f"\n\n{str(body).strip()}"
                    if link:
                        part += f"\n🔗 {str(link).strip()}"
                    blocks.append(part)
                else:
                    kv = [f"• {k.replace('_', ' ').title()}: {v}" for k, v in item.items() if v not in (None, "", [], {})]
                    blocks.append(f"{badge}\n" + "\n".join(kv))
            else:
                blocks.append(f"{badge} {str(item).strip()}")
        return "\n\n──────────────\n\n".join(blocks)[:max_len]

    if isinstance(data, dict):
        priority_keys = (
            "result", "output", "summary", "text", "message",
            "content", "answer", "response", "report", "data", "items"
        )
        for key in priority_keys:
            if key in data and data[key] not in (None, "", [], {}):
                ignored = {key, "ok", "success", "status", "data", "raw", "meta", "execution_id"}
                other_keys = {
                    k: v for k, v in data.items()
                    if k not in ignored and v not in (None, "", [], {}) and not isinstance(v, (dict, list))
                }
                main_text = _format_automation_result_data(data[key], max_len=max_len)
                if not other_keys:
                    return main_text
                extra_lines = [f"• {k.replace('_', ' ').title()}: {v}" for k, v in list(other_keys.items())[:6]]
                return (main_text + "\n\n──────────────\n" + "\n".join(extra_lines))[:max_len]

        lines = []
        for k, v in data.items():
            if k in ("ok", "success") or v in (None, "", [], {}):
                continue
            label = str(k).replace("_", " ").title()
            if isinstance(v, (dict, list)):
                nested = _format_automation_result_data(v, max_len=4000)
                lines.append(f"• {label}:\n{nested}")
            else:
                lines.append(f"• {label}: {str(v).strip()}")
        return ("\n\n".join(lines) if lines else "(Selesai tanpa output teks)")[:max_len]

    return _clean_embedded_json_and_md(str(data))[:max_len]


def _dedupe_intro_lines(intro: str) -> str:
    lines = [ln.strip() for ln in intro.splitlines() if ln.strip()]
    deduped: list[str] = []
    seen_norm: set[str] = set()
    seen_topics: set[str] = set()
    for ln in lines:
        plain = re.sub(r"^[^\w\d]+", "", ln).lower()
        norm = re.sub(r"[^a-z0-9]+", "", plain)
        topic = re.sub(r"[^a-z0-9]+", "", plain.split(":", 1)[1]) if ":" in plain else ""
        if (norm and norm in seen_norm) or (topic and topic in seen_topics):
            continue
        if norm:
            seen_norm.add(norm)
        if topic:
            seen_topics.add(topic)
        deduped.append(ln.rstrip(":"))
    return "\n".join(deduped).strip()


def _build_automation_result_html_chunks(
    header_html: str,
    formatted_body: str,
    max_chunk_len: int = 3800,
) -> list[str]:
    text = re.sub(r"([^\n])\n(?=\d+\.\s+)", r"\1\n\n", formatted_body.strip())
    text = re.sub(
        r"([^\n])\n(?=(?:Kesimpulan(?:\s+Umum)?|Ringkasan|Catatan|Rekomendasi)\s*:)",
        r"\1\n\n",
        text,
        flags=re.I,
    )
    raw_sections = [s.strip() for s in re.split(r"\n{2,}|\n*\s*[─━]{5,}\s*\n*", text) if s.strip()]
    html_blocks: list[str] = [header_html]
    prev_was_item = False

    for idx, sec in enumerate(raw_sections):
        lines = [ln.strip() for ln in sec.splitlines() if ln.strip()]
        if not lines:
            continue

        if idx == 0 and not re.match(r"^(?:[1-9]️⃣|🔟|\d+\.)", lines[0]):
            clean_intro = _dedupe_intro_lines(sec)
            if clean_intro:
                intro_lines = clean_intro.splitlines()
                first_line = f"<b>{html.escape(intro_lines[0])}</b>"
                rest_lines = " ".join(html.escape(x) for x in intro_lines[1:]).strip()
                html_blocks.append(f"{first_line}\n\n{rest_lines}".strip())
            prev_was_item = False
            continue

        if re.match(r"^(?:[1-9]️⃣|🔟|\d+\.)", lines[0]):
            title_line = lines[0]
            meta_lines: list[str] = []
            body_lines: list[str] = []
            for dl in lines[1:]:
                if re.match(r"^(?:📅|🕒|📍|💰|🔗|Sumber:|Tanggal:|Waktu:|Lokasi:|Harga:)", dl, flags=re.I):
                    cleaned_meta = re.sub(r"\s*\|\s*Sumber:\s*", " • ", dl, flags=re.I)
                    cleaned_meta = re.sub(r"^Sumber:\s*", "📰 ", cleaned_meta, flags=re.I)
                    meta_lines.append(html.escape(cleaned_meta))
                else:
                    body_lines.append(html.escape(dl))
            flowed_body = " ".join(body_lines).strip()
            title_html = f"<b>{html.escape(title_line)}</b>"
            inner_html = "\n".join([*meta_lines, *([flowed_body] if flowed_body else [])]).strip()
            item_html = f"{title_html}\n<blockquote>{inner_html}</blockquote>" if inner_html else title_html
            html_blocks.append(f"──────────────\n\n{item_html}" if prev_was_item else item_html)
            prev_was_item = True
            continue

        if prev_was_item and re.match(r"^(?:Kesimpulan(?:\s+Umum)?|Ringkasan|Catatan|Rekomendasi)\s*:", lines[0], flags=re.I):
            m_close = re.match(r"^([^:]+):\s*(.*)$", lines[0], flags=re.I)
            label = html.escape(m_close.group(1).strip()) if m_close else "Kesimpulan"
            rest0 = m_close.group(2).strip() if m_close and m_close.group(2) else ""
            rest_all = " ".join(html.escape(x) for x in [rest0, *lines[1:]] if x).strip()
            html_blocks.append(f"──────────────\n\n📌 <b>{label}</b>" + (f"\n{rest_all}" if rest_all else ""))
            prev_was_item = False
            continue

        para_html = " ".join(html.escape(x) for x in lines).strip()
        html_blocks.append(f"──────────────\n\n{para_html}" if prev_was_item else para_html)
        prev_was_item = False

    chunks: list[str] = []
    current = ""
    for block in html_blocks:
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) <= max_chunk_len:
            current = candidate
        else:
            if current:
                chunks.append(current)
            current = block[:max_chunk_len]
    if current:
        chunks.append(current)
    return chunks


async def _send_automation_html_chunks(chat_id: int, chunks: list[str]) -> bool | None:
    sent_any = False
    for idx, chunk in enumerate(chunks):
        payload = {
            "chat_id": chat_id,
            "text": chunk,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if idx == len(chunks) - 1:
            payload["reply_markup"] = _workspace_menu_markup()
        ok = await _send_raw_telegram_method("sendMessage", payload)
        if not ok:
            return None if sent_any else False
        sent_any = True
    return True


async def _handle_automation_command(
    text: str,
    command: str,
    db: Session,
    user: User,
    chat_id: int,
    update: TelegramCentralUpdate,
):
    """Menjalankan fitur Automation melalui fungsi backend yang sama dengan web."""

    update.user_id = user.id
    db.commit()

    response = ""
    response_html_chunks: list[str] | None = None
    ambiguous_result = False

    try:
        if command in {"/automation", "⚙️ automation"}:
            result = list_available_workflows(current_user=user, db=db)
            items = result.get("items", [])

            if not items:
                response = (
                    "⚙️ AUTOMATION\n\n"
                    "Belum ada workflow yang tersedia untuk akun Anda.\n"
                    "Jika seharusnya Anda memiliki akses, hubungi Admin "
                    "untuk memeriksa izin workflow."
                )
            else:
                enabled_ids = _user_auto_enabled_ids(str(user.id))
                sent = await _send_automation_list_message(chat_id, items, enabled_ids, user_id=str(user.id))
                update.status = "completed" if sent else "failed"
                update.error_code = None if sent else "telegram_automation_delivery_failed"
                update.completed_at = _utc_now()
                db.commit()
                return {"ok": True, "automation": True, "reply_sent": bool(sent), "status": update.status}

        elif command == "/automation_history":
            result = list_my_executions(
                limit=10,
                current_user=user,
                db=db,
            )
            items = result.get("items", [])

            if not items:
                response = (
                    "🧾 RIWAYAT AUTOMATION\n\n"
                    "Belum ada riwayat eksekusi."
                )
            else:
                status_labels = {
                    "completed": "✅ Berhasil",
                    "failed": "❌ Gagal",
                    "running": "⏳ Berjalan",
                    "unknown": "⚠️ Perlu diperiksa",
                }
                lines = ["🧾 RIWAYAT AUTOMATION", ""]

                for index, item in enumerate(items, start=1):
                    created = item.get("created_at")
                    date_text = (
                        created.strftime("%d-%m-%Y %H:%M")
                        if created else "-"
                    )
                    status = str(item.get("status") or "unknown")
                    lines.extend([
                        f"{index}. {item.get('workflow_name') or 'Workflow'}",
                        f"   Status: {status_labels.get(status, status)}",
                        f"   Waktu: {date_text}",
                        f"   ID eksekusi: {item.get('id')}",
                    ])

                    if item.get("duration_ms") is not None:
                        lines.append(
                            f"   Durasi: {item['duration_ms']} ms"
                        )

                    if item.get("result_data") is not None:
                        preview = _format_automation_result_data(item["result_data"], max_len=600)
                        if preview:
                            indented = "\n   ".join(preview.splitlines())
                            lines.append("   Hasil:\n   " + indented)

                    if item.get("error_message"):
                        lines.append(
                            "   Keterangan: "
                            + str(item["error_message"])[:300]
                        )

                    lines.append("")

                response = "\n".join(lines)

        elif command == "/automation_schedule":
            parts = text.strip().split()
            if len(parts) < 3:
                response = (
                    "Format jadwal: /automation_schedule ID_WORKFLOW HH:MM\n"
                    "Contoh: /automation_schedule 63ba2a53-c5c0-4686-8268-b205e51b7fc4 07:30"
                )
            else:
                wf_id_sc = parts[1].strip()
                time_str = parts[2].strip()
                m_tm = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", time_str)
                avail_sc = list_available_workflows(current_user=user, db=db).get("items", [])
                target_sc = next((it for it in avail_sc if str(it.get("id") or "") == wf_id_sc), None)
                if not m_tm or target_sc is None:
                    response = "ID workflow tidak ditemukan atau format jam salah (gunakan HH:MM, misal 07:30)."
                else:
                    hh_i, mm_i = int(m_tm.group(1)), int(m_tm.group(2))
                    _set_user_auto_enabled(str(user.id), wf_id_sc, True)
                    saved_sc = set_custom_daily_schedule(str(user.id), wf_id_sc, chat_id, hh_i, mm_i)
                    response = f"🕒 Jadwal '{target_sc['name']}' berhasil diatur ke {saved_sc['label']}."

        elif command == "/automation_run":
            parts = text.strip().split(maxsplit=2)

            if len(parts) < 2:
                response = (
                    "Format perintah belum lengkap.\n\n"
                    "/automation_run ID_WORKFLOW\n"
                    '/automation_run ID_WORKFLOW {"parameter":"nilai"}\n\n'
                    "Gunakan /automation untuk melihat daftar workflow."
                )
            else:
                workflow_id = parts[1]
                input_data = {}

                if len(parts) == 3:
                    try:
                        input_data = json.loads(parts[2])
                    except (ValueError, TypeError):
                        response = (
                            "Input JSON tidak valid. Periksa tanda kutip, "
                            "kurung kurawal, dan format JSON."
                        )

                    if not response and not isinstance(input_data, dict):
                        response = (
                            "Input harus berupa objek JSON, "
                            'contoh: {"nama":"Budi"}.'
                        )

                if not response and str(workflow_id).strip() not in _user_auto_enabled_ids(str(user.id)):
                    response = (
                        "⚠️ Automasi ini belum diaktifkan pada akun Anda.\n"
                        "Buka menu ⚙️ Automasi Saya lalu tekan tombol 🔌 Aktifkan terlebih dahulu."
                    )

                if not response:
                    result = await execute_automation_workflow(
                        workflow_id,
                        AutomationExecuteRequest(input_data=input_data),
                        current_user=user,
                        db=db,
                    )

                    execution = result.get("execution") or {}
                    tok_usage = result.get("token_usage") or {}
                    used_tok = int(tok_usage.get("total_tokens") or 0)
                    tok_inline = f" | 🪙 {used_tok:,} token" if used_tok > 0 else ""
                    status = execution.get("status", "unknown")
                    execution_id = execution.get("id", "-")
                    wf_title = execution.get("workflow_name") or "Automasi OM.AI"
                    dur_ms = execution.get("duration_ms")
                    dur_line = f"\n⏱ Durasi: {round(dur_ms / 1000, 2)} detik" if isinstance(dur_ms, (int, float)) else ""

                    dur_inline = f" | ⏱️ {round(dur_ms / 1000, 2)} detik" if isinstance(dur_ms, (int, float)) else ""
                    wf_safe = html.escape(str(wf_title))
                    exec_safe = html.escape(str(execution_id))

                    if status == "completed" and result.get("success"):
                        header_html = (
                            f"✅ <b>{wf_safe}</b>\n"
                            f"Status: Berhasil{dur_inline}{tok_inline}\n"
                            f"ID: <code>{exec_safe}</code>\n"
                            "━━━━━━━━━━━━━━"
                        )
                    elif status == "unknown":
                        ambiguous_result = True
                        header_html = (
                            f"⚠️ <b>{wf_safe}</b>\n"
                            "Status: Belum dapat dipastikan\n"
                            f"ID: <code>{exec_safe}</code>\n\n"
                            "Periksa riwayat eksekusi atau hubungi Admin sebelum menjalankan ulang."
                        )
                    else:
                        err_safe = html.escape(str(result.get("message") or "Eksekusi gagal."))
                        header_html = (
                            f"❌ <b>{wf_safe}</b>\n"
                            f"Status: Gagal{dur_inline}\n"
                            f"ID: <code>{exec_safe}</code>\n"
                            f"Keterangan: {err_safe}"
                        )

                    formatted_output = ""
                    if execution.get("result_data") is not None:
                        formatted_output = _format_automation_result_data(
                            execution["result_data"],
                            max_len=12000,
                        )

                    response_html_chunks = _build_automation_result_html_chunks(
                        header_html,
                        formatted_output,
                    )

        else:
            response = (
                "Perintah Automation tidak dikenal. "
                "Gunakan /automation, /automation_run, "
                "atau /automation_history."
            )

    except HTTPException as exc:
        response = "Permintaan Automation ditolak: " + str(exc.detail)[:500]
        # Kesalahan server saat menyimpan status eksekusi bisa terjadi
        # setelah webhook n8n telah dipanggil. Jangan menganggap aman diulang.
        if exc.status_code >= 500:
            ambiguous_result = True

    except Exception:
        response = (
            "Automation mengalami kendala internal. "
            "Periksa /automation_history sebelum mencoba kembali."
        )
        ambiguous_result = True

    if response_html_chunks:
        delivered = await _send_automation_html_chunks(chat_id, response_html_chunks)
    else:
        delivered = await _send_message(
            chat_id,
            response,
            reply_markup=_workspace_menu_markup(),
        )

    if delivered is True:
        update.status = "completed"
        update.error_code = None
    elif delivered is False:
        update.status = "needs_review" if ambiguous_result else "failed"
        update.error_code = "telegram_automation_delivery_failed"
    else:
        update.status = "needs_review"
        update.error_code = "telegram_automation_delivery_uncertain"

    # needs_review berarti hasil operasi/pengiriman belum pasti.
    # Jangan menandainya sebagai selesai agar tidak memberi kesan
    # bahwa pengiriman Telegram telah terkonfirmasi.
    update.completed_at = (
        None if update.status == "needs_review" else _utc_now()
    )
    db.commit()

    return {
        "ok": True,
        "automation": True,
        "reply_sent": delivered,
        "status": update.status,
    }


def _record_update(
    db: Session,
    update_id: int,
    telegram_user_id: int | None,
    telegram_message_id: int | None,
) -> tuple[TelegramCentralUpdate | None, bool]:
    """Simpan update sebelum diproses; update_id global harus unik."""
    update = TelegramCentralUpdate(
        update_id=update_id,
        telegram_user_id=telegram_user_id,
        telegram_message_id=telegram_message_id,
        status="processing",
    )
    db.add(update)

    try:
        db.commit()
        db.refresh(update)
        return update, False
    except IntegrityError:
        db.rollback()
        existing = (
            db.query(TelegramCentralUpdate)
            .filter(TelegramCentralUpdate.update_id == update_id)
            .first()
        )
        return existing, True



def _delivery_lock_key(update_id: int) -> str:
    return f"omai:telegram-central:delivery:{update_id}"


def _acquire_delivery_lock(update_id: int):
    """Ambil session-level advisory lock pada koneksi PostgreSQL khusus."""
    connection = engine.connect()
    try:
        acquired = connection.execute(
            text(
                "SELECT pg_try_advisory_lock("
                "hashtextextended(:lock_key, 0))"
            ),
            {"lock_key": _delivery_lock_key(update_id)},
        ).scalar_one()

        if not acquired:
            connection.close()
            return None

        return connection
    except Exception:
        connection.invalidate()
        connection.close()
        raise


def _release_delivery_lock(connection) -> None:
    """Lepaskan advisory lock; putuskan koneksi jika unlock gagal."""
    try:
        unlocked = connection.execute(
            text(
                "SELECT pg_advisory_unlock("
                "hashtextextended(:lock_key, 0))"
            ),
            {"lock_key": _delivery_lock_key_from_connection(connection)},
        ).scalar_one()

        connection.commit()

        if not unlocked:
            connection.invalidate()
            raise RuntimeError("Advisory lock tidak berhasil dilepaskan.")
    except Exception:
        connection.invalidate()
        raise
    finally:
        connection.close()


def _delivery_lock_key_from_connection(connection) -> str:
    return connection.info["telegram_central_delivery_lock_key"]


async def _deliver_saved_reply(
    db: Session,
    update: TelegramCentralUpdate,
    chat_id: int,
) -> bool:
    """Kirim jawaban dengan advisory lock lintas proses."""
    connection = _acquire_delivery_lock(update.update_id)

    if connection is None:
        return False

    connection.info["telegram_central_delivery_lock_key"] = (
        _delivery_lock_key(update.update_id)
    )

    try:
        return await _deliver_saved_reply_locked(db, update, chat_id)
    finally:
        _release_delivery_lock(connection)


async def _deliver_saved_reply_locked(
    db: Session,
    update: TelegramCentralUpdate,
    chat_id: int,
) -> bool:
    """Validasi seluruh bukti jawaban dan settlement sebelum pengiriman."""
    locked_update = (
        db.query(TelegramCentralUpdate)
        .filter(TelegramCentralUpdate.id == update.id)
        .populate_existing()
        .with_for_update()
        .first()
    )

    if locked_update is None:
        return False

    update = locked_update

    if update.status == "completed":
        return True

    if update.status not in {"processing", "reply_pending"}:
        return False

    def reject(error_code: str) -> bool:
        update.status = "needs_review"
        update.error_code = error_code
        db.commit()
        return False

    if not update.user_id or not update.reservation_id:
        return reject("reservation_or_user_missing")

    if not update.assistant_message_id:
        return reject("assistant_message_missing")

    user = db.get(User, update.user_id)
    if (
        user is None
        or user.role != "user"
        or not user.is_active
        or user.status != "active"
    ):
        return reject("telegram_user_not_active")

    link = (
        db.query(TelegramCentralLink)
        .filter(
            TelegramCentralLink.user_id == update.user_id,
            TelegramCentralLink.telegram_user_id == update.telegram_user_id,
            TelegramCentralLink.is_active.is_(True),
        )
        .first()
    )
    if link is None:
        return reject("telegram_link_identity_mismatch")

    assistant_message = db.get(Message, update.assistant_message_id)
    if (
        assistant_message is None
        or assistant_message.role != "assistant"
    ):
        return reject("assistant_message_not_found_or_invalid")

    conversation = db.get(Conversation, assistant_message.conversation_id)
    if (
        conversation is None
        or conversation.user_id != update.user_id
    ):
        return reject("assistant_message_owner_mismatch")

    stored_result = db.get(
        TokenReservationResult,
        update.reservation_id,
    )
    reservation = db.get(TokenReservation, update.reservation_id)

    if (
        stored_result is None
        or reservation is None
        or stored_result.user_id != update.user_id
        or reservation.user_id != update.user_id
        or stored_result.assistant_message_id != update.assistant_message_id
        or reservation.reference != f"telegram-central:{update.update_id}"
        or stored_result.response_content != assistant_message.content
        or stored_result.skill != assistant_message.skill
    ):
        return reject("reservation_identity_mismatch")

    if (
        stored_result.status != "settled"
        or reservation.status != "completed"
    ):
        return reject("reservation_not_settled")

    token_values = (
        stored_result.prompt_tokens,
        stored_result.completion_tokens,
        stored_result.total_tokens,
        reservation.actual_tokens,
    )
    if any(
        not isinstance(value, int)
        or isinstance(value, bool)
        or value < 0
        for value in token_values
    ):
        return reject("invalid_token_usage")

    if (
        stored_result.total_tokens
        != stored_result.prompt_tokens + stored_result.completion_tokens
        or reservation.actual_tokens != stored_result.total_tokens
    ):
        return reject("token_usage_mismatch")

    # Permintaan dokumen harus memiliki metadata lengkap dan format yang valid.
    document_requested = update.document_delivery_status != "not_required"

    if document_requested:
        if (
            not update.generated_file_id
            or not update.document_format
            or not update.document_title
        ):
            return reject("document_metadata_missing")

        if update.document_delivery_status == "sending":
            # Proses sebelumnya mungkin mati setelah Telegram menerima file.
            # Jangan pernah mengirim ulang secara otomatis dalam keadaan ini.
            return reject("telegram_document_delivery_uncertain")

        if update.document_delivery_status == "sent":
            update.status = "completed"
            update.error_code = None
            update.completed_at = _utc_now()
            db.commit()
            return True

        if update.document_delivery_status == "failed":
            update.status = "completed"
            update.error_code = "document_generation_or_delivery_failed"
            update.completed_at = _utc_now()
            db.commit()
            return True

        if update.document_delivery_status != "pending":
            return reject("invalid_document_delivery_status")

        # Generator idempotent: jika webhook diproses ulang setelah dokumen
        # dibuat, file yang sama akan digunakan, bukan dibuat berulang.
        try:
            if (
                not isinstance(update.document_content, str)
                or not update.document_content.strip()
            ):
                raise ValueError("document_content_missing_or_invalid")

            _tg_is_surat = bool(re.search(r"\b(surat|nota\s+dinas)\b", f"{update.document_title or ''}\n{(update.document_content or '')[:600]}", flags=re.IGNORECASE))
            update.document_title = resolve_document_title(update.document_title, update.document_content, conversation_id=getattr(update, "conversation_id", None) or getattr(assistant_message, "conversation_id", None), db=db, pure_export_checker=_is_pure_export_command, conv_model=globals().get("Conversation"), prefer_content=not _tg_is_surat)

            create_user_document(
                db=db,
                user=user,
                title=update.document_title,
                body_text=update.document_content,
                file_format=update.document_format,
                file_id=update.generated_file_id,
            )
        except (WorkspaceError, ValueError, OSError, RuntimeError):
            # Jangan tandai failed sebelum jawaban AI berhasil dikirim.
            # Jika pengiriman teks gagal, webhook retry masih dapat mencoba
            # kembali pembuatan/pengiriman jawaban.
            failure_notice = (
                "\n\n⚠️ Dokumen belum berhasil dibuat atau disimpan. "
                "Jawaban AI tetap tersedia di atas. Silakan coba kembali "
                "atau hubungi Admin jika masalah berlanjut."
            )
            if update.response_sent_at is None:
                sent = await _send_message(
                    chat_id,
                    assistant_message.content + failure_notice,
                )

                if sent is None:
                    return reject("telegram_delivery_uncertain")

                if sent is False:
                    update.status = "reply_pending"
                    update.error_code = "telegram_send_failed"
                    db.commit()
                    return False

                update.response_sent_at = _utc_now()

            update.document_delivery_status = "failed"
            update.status = "completed"
            update.error_code = "document_generation_failed"
            update.completed_at = _utc_now()
            db.commit()
            return True

    # Teks jawaban hanya dikirim jika belum pernah dikonfirmasi terkirim.
    if update.response_sent_at is None:
        sent = await _send_message(
            chat_id,
            assistant_message.content,
            reply_to_message_id=getattr(update, "telegram_message_id", None),
        )

        if sent is None:
            update.status = "needs_review"
            update.error_code = "telegram_delivery_uncertain"
            db.commit()
            return False

        if sent is False:
            update.status = "reply_pending"
            update.error_code = "telegram_send_failed"
            db.commit()
            return False

        update.response_sent_at = _utc_now()
        db.commit()

    if document_requested:
        # Simpan status sebelum network call. Jika proses mati saat pengiriman,
        # webhook retry tidak akan mengirim lampiran kedua kali.
        update.document_delivery_status = "sending"
        db.commit()

        try:
            document_sent = await send_generated_document(
                chat_id=chat_id,
                user_id=update.user_id,
                file_id=update.generated_file_id,
                file_format=update.document_format,
                title=update.document_title,
            )
        except WorkspaceError:
            document_sent = False

        if document_sent is None:
            return reject("telegram_document_delivery_uncertain")

        if document_sent is False:
            update.document_delivery_status = "failed"
            db.commit()

            warning_sent = await _send_message(
                chat_id,
                "⚠️ Jawaban AI berhasil dikirim, tetapi lampiran dokumen "
                "gagal dikirim oleh Telegram. Dokumen mungkin masih tersedia "
                "di menu 📁 File Saya.",
            )

            if warning_sent is None:
                return reject("telegram_document_warning_uncertain")

            if warning_sent is False:
                return reject("telegram_document_warning_failed")

            update.status = "completed"
            update.error_code = "telegram_document_send_failed"
            update.completed_at = _utc_now()
            db.commit()
            return True

        update.document_delivery_status = "sent"
        doc_lbl = (update.document_title or "Dokumen").strip()
        fmt_lbl = (update.document_format or "file").upper()
        await _send_message(chat_id, f"📎 File terkirim: {doc_lbl} (.{fmt_lbl.lower()})\n💾 Tersimpan otomatis di menu 📁 File Saya.")

    update.status = "completed"
    update.error_code = None
    update.completed_at = _utc_now()
    db.commit()
    return True


@router.get("/status")
def central_telegram_status(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if (
        current_user.role != "user"
        or not current_user.is_active
        or current_user.status != "active"
    ):
        raise HTTPException(
            status_code=403,
            detail="Bot Telegram pusat hanya tersedia untuk akun pengguna aktif.",
        )

    link = (
        db.query(TelegramCentralLink)
        .filter(TelegramCentralLink.user_id == current_user.id)
        .first()
    )

    return {
        "bot_username": OMAI_TELEGRAM_BOT_USERNAME,
        "linked": bool(link and link.is_active and link.telegram_user_id),
        "telegram_username": (
            link.telegram_username
            if link and link.is_active
            else None
        ),
        "linked_at": (
            link.linked_at.isoformat()
            if link and link.is_active and link.linked_at
            else None
        ),
    }


@router.post("/link-code")
def create_central_link_code(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if (
        current_user.role != "user"
        or not current_user.is_active
        or current_user.status != "active"
    ):
        raise HTTPException(
            status_code=403,
            detail="Bot Telegram pusat hanya tersedia untuk akun pengguna aktif.",
        )

    if not OMAI_TELEGRAM_BOT_USERNAME:
        raise HTTPException(
            status_code=503,
            detail="Username bot pusat belum dikonfigurasi.",
        )

    link = (
        db.query(TelegramCentralLink)
        .filter(TelegramCentralLink.user_id == current_user.id)
        .with_for_update()
        .first()
    )

    if link and link.is_active and link.telegram_user_id:
        raise HTTPException(
            status_code=409,
            detail="Akun OM.AI sudah terhubung ke Telegram.",
        )

    code = secrets.token_urlsafe(24)
    expires_at = _utc_now() + timedelta(minutes=LINK_CODE_MINUTES)

    if link is None:
        link = TelegramCentralLink(
            user_id=current_user.id,
            is_active=False,
        )
        db.add(link)

    link.link_code_hash = _hash_code(code)
    link.link_code_expires_at = expires_at

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Permintaan kode pengaitan berbenturan. Silakan buat kode baru.",
        )

    deep_link = (
        f"https://t.me/{OMAI_TELEGRAM_BOT_USERNAME}"
        f"?start={quote(code, safe='')}"
    )

    return {
        "bot_username": OMAI_TELEGRAM_BOT_USERNAME,
        "link": deep_link,
        "expires_in_seconds": LINK_CODE_MINUTES * 60,
    }


@router.post("/unlink")
def unlink_central_telegram(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if (
        current_user.role != "user"
        or not current_user.is_active
        or current_user.status != "active"
    ):
        raise HTTPException(
            status_code=403,
            detail="Bot Telegram pusat hanya tersedia untuk akun pengguna aktif.",
        )

    link = (
        db.query(TelegramCentralLink)
        .filter(TelegramCentralLink.user_id == current_user.id)
        .with_for_update()
        .first()
    )

    if link is None:
        return {"ok": True, "linked": False}

    # Hanya lepaskan identitas Telegram dan kode pengaitan.
    # conversation_id serta seluruh pesan tetap dipertahankan.
    link.telegram_user_id = None
    link.telegram_username = None
    link.linked_at = None
    link.link_code_hash = None
    link.link_code_expires_at = None
    link.is_active = False
    db.commit()

    return {"ok": True, "linked": False}



_LAST_OPENED_FILE_BY_USER: dict[str, tuple[str, float]] = {}

def _extract_markdown_from_pdf(pdf_path, doc_title: str = "") -> str:
    """Ekstrak teks + rekonstruksi tabel Markdown dari file PDF menggunakan pypdf layout mode."""
    try:
        from pypdf import PdfReader
    except Exception:
        return ""

    try:
        reader = PdfReader(str(pdf_path))
        raw_lines = []
        for page in reader.pages:
            try:
                txt = page.extract_text(extraction_mode="layout") or ""
            except TypeError:
                txt = page.extract_text() or ""
            raw_lines.extend(txt.splitlines())
    except Exception:
        return ""

    title_norm = re.sub(r"[^a-z0-9]+", " ", str(doc_title or "").lower()).strip()
    cleaned = []
    for idx, ln in enumerate(raw_lines):
        st = ln.strip()
        if not st:
            cleaned.append("")
            continue
        if re.fullmatch(r"Halaman\s+\d+", st, flags=re.IGNORECASE):
            continue
        if st.startswith("Dihasilkan oleh ONE MASTER AI") and "Template:" in st:
            continue
        if re.fullmatch(r"(?:-{3,}\s*)+", st):
            continue
        if idx <= 3 and title_norm and re.sub(r"[^a-z0-9]+", " ", st.lower()).strip() == title_norm:
            continue
        cleaned.append(ln)

    def _find_cols(line: str) -> list[tuple[int, str]]:
        # Pisahkan segmen kolom yang dipisahkan oleh >= 3 spasi
        parts = []
        pos = 0
        for m in re.finditer(r"\S(?:.*?\S)?(?=\s{3,}|$)", line):
            seg = m.group(0).strip()
            if seg:
                parts.append((m.start(), seg))
        return parts

    def _is_break_line(st: str) -> bool:
        return bool(re.match(
            r"^(?:\d+\.\s+[A-Z]|-\s+|•\s+|Kesimpulan:|Tips:|Catatan:|Penutup\b|Referensi:|Hai\s+)",
            st,
        ))

    out_lines = []
    i, n = 0, len(cleaned)
    while i < n:
        ln = cleaned[i]
        st = ln.strip()
        if not st:
            out_lines.append("")
            i += 1
            continue

        cols = _find_cols(ln)
        # Deteksi awal tabel: baris memiliki 2-5 kolom jelas dan bukan kalimat panjang/heading
        if 2 <= len(cols) <= 5 and not _is_break_line(st) and all(len(c[1]) <= 45 for c in cols):
            starts = [c[0] for c in cols]
            col_count = len(starts)
            table_rows = [[c[1] for c in cols]]
            i += 1
            while i < n:
                cur = cleaned[i]
                cst = cur.strip()
                if not cst:
                    # Intip baris berikutnya; jika bukan kelanjutan tabel, akhiri tabel
                    j = i + 1
                    while j < n and not cleaned[j].strip():
                        j += 1
                    if j >= n or _is_break_line(cleaned[j].strip()):
                        break
                    # Jika baris berikutnya adalah paragraf penuh tanpa celah kolom
                    if len(_find_cols(cleaned[j])) == 1 and (len(cleaned[j]) - len(cleaned[j].lstrip())) < max(2, starts[1] - 3):
                        if len(cleaned[j].strip()) > (starts[1] - starts[0] + 10):
                            break
                    i += 1
                    continue

                if _is_break_line(cst):
                    break

                # Cek apakah baris ini paragraf penuh yang menabrak batas kolom tanpa celah
                cur_cols = _find_cols(cur)
                if len(cur_cols) == 1 and cur_cols[0][0] <= starts[0] + 2 and len(cur_cols[0][1]) > (starts[1] - starts[0] + 12):
                    break

                # Potong baris berdasarkan posisi awal masing-masing kolom
                row_cells = [""] * col_count
                for ci in range(col_count):
                    c_start = 0 if ci == 0 else max(0, starts[ci] - 2)
                    c_end = len(cur) if ci == col_count - 1 else max(c_start, starts[ci + 1] - 2)
                    if c_start < len(cur):
                        row_cells[ci] = cur[c_start:c_end].strip()

                # Jika kolom pertama kosong, gabungkan ke baris sebelumnya (wrapped text)
                if not row_cells[0] and len(table_rows) > 1:
                    for ci in range(col_count):
                        if row_cells[ci]:
                            prev = table_rows[-1][ci]
                            table_rows[-1][ci] = f"{prev} {row_cells[ci]}".strip() if prev else row_cells[ci]
                else:
                    # Jika baris sebelumnya memiliki kolom 0 yang terpotong (kolom 1..N kosong pada baris ini)
                    if row_cells[0] and all(not c for c in row_cells[1:]) and len(table_rows) > 1:
                        table_rows[-1][0] = f"{table_rows[-1][0]} {row_cells[0]}".strip()
                    else:
                        table_rows.append(row_cells)
                i += 1

            if len(table_rows) >= 2:
                out_lines.append("| " + " | ".join(table_rows[0]) + " |")
                out_lines.append("| " + " | ".join(["---"] * col_count) + " |")
                for r in table_rows[1:]:
                    out_lines.append("| " + " | ".join(r) + " |")
                out_lines.append("")
                continue
            else:
                out_lines.append(st)
                continue

        out_lines.append(st)
        i += 1

    return _reconstruct_markdown_from_extracted_pdf("\n".join(out_lines), doc_title)

def _reconstruct_markdown_from_extracted_pdf(raw_ext: str, doc_title: str = "") -> str:
    """Bersihkan artefak halaman/header PDF hasil ekstrak & rekonstruksi tabel + urutan nomor."""
    lines = str(raw_ext or "").splitlines()
    cleaned = []
    title_norm = re.sub(r"[^a-z0-9]+", " ", str(doc_title or "").lower()).strip()

    for idx, ln in enumerate(lines):
        st = ln.strip()
        if not st:
            cleaned.append("")
            continue
        # Hapus baris "Halaman X" bawaan footer PDF & baris pemisah '--- --- ---'
        if re.fullmatch(r"Halaman\s+\d+", st, flags=re.IGNORECASE) or re.fullmatch(r"(?:-{3,}\s*)+", st):
            continue
        # Hapus baris metadata header PDF lama agar tidak dobel
        if st.startswith("Dihasilkan oleh ONE MASTER AI") and "Template:" in st:
            continue
        # Hapus judul duplikat di baris pertama
        if idx <= 2 and title_norm and re.sub(r"[^a-z0-9]+", " ", st.lower()).strip() == title_norm:
            continue
        cleaned.append(ln)

    # Gabungkan baris tabel hasil ekstrak PDF yang terpecah menjadi:
    # Kolom 1
    #  | Kolom 2
    #  | Kolom 3
    merged_tables = []
    i, n = 0, len(cleaned)
    while i < n:
        cur = cleaned[i].strip()
        if cur and not cur.startswith("|") and (i + 1) < n and cleaned[i + 1].lstrip().startswith("|"):
            cells = [cur]
            i += 1
            while i < n and cleaned[i].lstrip().startswith("|"):
                part = cleaned[i].lstrip()[1:].strip()
                # Ambil kelanjutan baris sel jika tidak diawali '|' dan bukan baris baru kolom
                while (i + 1) < n:
                    nxt = cleaned[i + 1].strip()
                    if not nxt or nxt.startswith("|"):
                        break
                    # Hentikan jika baris berikutnya adalah sel pertama dari baris tabel berikutnya
                    if (i + 2) < n and cleaned[i + 2].lstrip().startswith("|"):
                        break
                    # Hentikan jika baris berikutnya adalah heading/kesimpulan/nomor sub-bab
                    if re.match(r"^(?:\d+\.|Kesimpulan:|Tips:|Catatan:|Penutup|Referensi:)", nxt):
                        break
                    part += " " + nxt
                    i += 1
                cells.append(part.strip())
                i += 1
            merged_tables.append("| " + " | ".join(cells) + " |")
        else:
            merged_tables.append(cleaned[i])
            i += 1

    # Urutkan ulang nomor item '1.' yang berulang di dalam bagian yang sama (mis. 1. Versi 1, 1. Versi 2 -> 1., 2.)
    final_lines = []
    ol_counter = 0
    for ln in merged_tables:
        st = ln.strip()
        # Reset penghitung sub-list saat masuk heading utama baru (mis. "4. Rekomendasi...", "5. Saran...") atau tabel
        if re.match(r"^(?:[2-9]|\d{2,})\.\s+[A-Z]", st) or st.startswith("|") or re.match(r"^(?:Penutup|Kesimpulan:|Catatan:|Tips:)", st):
            ol_counter = 0
            final_lines.append(ln)
            continue

        m_one = re.match(r"^(\s*)1\.\s+(.+)$", ln)
        if m_one:
            ol_counter += 1
            indent, rest = m_one.groups()
            final_lines.append(f"{indent}{ol_counter}. {rest}")
        else:
            m_num = re.match(r"^(\s*)(\d+)\.\s+(.+)$", ln)
            if m_num and ol_counter > 0:
                indent, num_s, rest = m_num.groups()
                num_v = int(num_s)
                if num_v <= ol_counter:
                    ol_counter += 1
                    final_lines.append(f"{indent}{ol_counter}. {rest}")
                else:
                    ol_counter = num_v
                    final_lines.append(ln)
            else:
                final_lines.append(ln)

    return "\n".join(final_lines).strip()

def _remember_user_opened_file(user_id, file_id: str) -> None:
    import time
    fid = str(file_id or "").strip().lower()
    if fid:
        _LAST_OPENED_FILE_BY_USER[str(user_id)] = (fid, time.time())

def _get_recent_opened_file(user_id, max_age_sec: int = 1800) -> str:
    import time
    rec = _LAST_OPENED_FILE_BY_USER.get(str(user_id))
    if not rec:
        return ""
    fid, ts = rec
    if (time.time() - ts) > max_age_sec:
        _LAST_OPENED_FILE_BY_USER.pop(str(user_id), None)
        return ""
    return fid

async def _handle_filesaya_command(
    command_text: str,
    db: Session,
    user: User,
    chat_id: int,
    update: TelegramCentralUpdate,
) -> bool:
    """Tangani File Saya dengan pencatatan hasil pengiriman Telegram."""
    raw = command_text.strip()
    parts = raw.split(maxsplit=1)
    command = parts[0].split("@", 1)[0].lower() if parts else "" if parts else "" if parts else ""
    argument = parts[1].strip() if len(parts) == 2 else ""

    supported = {"/baca", "/unduh", "/konfirmasi_hapus"}
    if command not in supported:
        return False

    update.user_id = user.id
    db.commit()

    reply = ""
    operation_error = None
    file_delivery = None

    try:
        if command == "/baca":
            if not argument:
                return False
            extension = get_user_file_extension(user.id, argument)
            if extension in {".jpg", ".jpeg", ".png"}:
                file_delivery = await send_user_image_preview(
                    chat_id, user.id, argument
                )
                if file_delivery is True:
                    reply = f"Preview gambar untuk file ID {argument} berhasil dikirim."
                elif file_delivery is False:
                    operation_error = "telegram_file_delivery_failed"
                    reply = "Telegram menolak pengiriman preview gambar. Silakan periksa file dan coba kembali."
                else:
                    update.status = "needs_review"
                    update.error_code = "telegram_file_delivery_uncertain"
                    update.completed_at = None
                    db.commit()
                    return True
            else:
                reply = preview_user_file(user.id, argument)
                _remember_user_opened_file(user.id, argument)

        elif command == "/unduh":
            if not argument:
                return False
            file_delivery = await send_user_file(
                chat_id, user.id, argument
            )
            if file_delivery is True:
                reply = f"File dengan ID {argument} berhasil dikirim."
            elif file_delivery is False:
                operation_error = "telegram_file_delivery_failed"
                reply = "Telegram menolak pengiriman file. Silakan periksa file dan coba kembali."
            else:
                update.status = "needs_review"
                update.error_code = "telegram_file_delivery_uncertain"
                update.completed_at = None
                db.commit()
                return True

        elif command == "/konfirmasi_hapus":
            if not argument:
                return False
            reply = delete_user_file(user.id, argument)

    except WorkspaceError as exc:
        reply = str(exc)
        operation_error = "workspace_operation_failed"
    except (ValueError, OSError):
        reply = "Operasi File Saya gagal. Periksa kembali ID, nama, atau lokasi file."
        operation_error = "workspace_operation_failed"

    # Jangan menganggap pesan balasan berhasil sebelum Telegram mengonfirmasi.
    delivered = await _send_message(
        chat_id,
        reply,
        reply_markup=_workspace_menu_markup(),
    ) if reply else True

    if delivered is None:
        update.status = "needs_review"
        update.error_code = (
            "telegram_file_confirmation_uncertain"
            if file_delivery is True
            else "telegram_file_reply_uncertain"
        )
        update.completed_at = None

    elif delivered is False:
        update.status = "failed"
        update.error_code = (
            "telegram_file_confirmation_failed"
            if file_delivery is True
            else "telegram_file_reply_failed"
        )
        update.completed_at = _utc_now()

    elif operation_error:
        update.status = "failed"
        update.error_code = operation_error
        update.completed_at = _utc_now()

    elif file_delivery is False:
        update.status = "failed"
        update.error_code = "telegram_file_delivery_failed"
        update.completed_at = _utc_now()

    else:
        update.status = "completed"
        update.error_code = None
        update.completed_at = _utc_now()

    db.commit()
    return True

# === FASE1_WEBCHAT_BRIDGE_HELPER ===
async def _try_dispatch_webchat_command_for_telegram(
    raw_text: str,
    db: Session,
    user: User,
    link: TelegramCentralLink,
    chat_id: int,
    update: TelegramCentralUpdate,
) -> bool:
    """Jembatan perintah Webchat (file, folder, template, ekspor ulang, admin) ke Bot Telegram."""
    import re as _re_wb
    from app.services.web_chat_commands import handle_web_chat_command

    cleaned = (raw_text or "").strip()
    if not cleaned:
        return False
    if cleaned.startswith("/"):
        cleaned = _re_wb.sub(r"^(/[a-z0-9_]+)@[a-z0-9_]+", r"\1", cleaned, count=1, flags=_re_wb.IGNORECASE)

    # Pastikan thread percakapan aktif tersedia agar riwayat Web & Telegram sinkron
    if not link.conversation_id:
        conv = Conversation(user_id=user.id, title=cleaned[:60] or "Chat Telegram")
        db.add(conv)
        db.flush()
        link.conversation_id = conv.id

    try:
        cmd_res = handle_web_chat_command(db, user, cleaned, conv_id=link.conversation_id)
    except Exception as exc:
        update.user_id = user.id
        update.status = "completed"
        update.completed_at = _utc_now()
        db.commit()
        await _send_message(chat_id, f"⚠️ {str(exc)}", reply_markup=_workspace_menu_markup())
        return True

    if cmd_res is None:
        return False

    answer_text = str(cmd_res.get("answer") or "").strip()
    skill_name = str(cmd_res.get("skill") or "command")
    actions = cmd_res.get("actions") if isinstance(cmd_res.get("actions"), list) else []

    db.add(Message(conversation_id=link.conversation_id, role="user", content=cleaned, skill=skill_name))
    db.add(Message(conversation_id=link.conversation_id, role="assistant", content=answer_text, skill=skill_name))
    update.user_id = user.id
    update.status = "completed"
    update.error_code = None
    update.completed_at = _utc_now()
    db.commit()

    # Susun tombol inline jika ada aksi command (misalnya 6 pilihan /template)
    inline_rows = []
    download_items = []
    for act in actions:
        if not isinstance(act, dict):
            continue
        atype = str(act.get("type") or "")
        if atype == "command":
            val = str(act.get("value") or "").strip()
            lbl = str(act.get("label") or val).strip()
            cb = f"wcmd:{val}"
            if val and len(cb.encode("utf-8")) <= 64:
                inline_rows.append([{"text": lbl[:40], "callback_data": cb}])
        elif atype == "download_file":
            download_items.append(act)

    markup = {"inline_keyboard": inline_rows} if inline_rows else _workspace_menu_markup()
    if answer_text:
        await _send_message(chat_id, answer_text, reply_markup=markup)

    # Kirim langsung file biner hasil /ekspor_ulang atau /template <nama> ke chat Telegram
    for dl in download_items:
        fid = str(dl.get("file_id") or "").strip()
        fname = str(dl.get("filename") or "").strip()
        if fid and "." in fname:
            stem, ext = fname.rsplit(".", 1)
            try:
                await send_generated_document(chat_id, str(user.id), fid, ext.lower(), stem)
            except Exception as dl_exc:
                await _send_message(chat_id, f"⚠️ File siap di Workspace (ID: {fid}), namun pengiriman lampiran gagal: {dl_exc}")

    return True


@router.post("/webhook")
async def central_telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(
        default=None,
        alias="X-Telegram-Bot-Api-Secret-Token",
    ),
    db: Session = Depends(get_db),
):
    if (
        not OMAI_TELEGRAM_WEBHOOK_SECRET
        or not x_telegram_bot_api_secret_token
        or not secrets.compare_digest(
            x_telegram_bot_api_secret_token,
            OMAI_TELEGRAM_WEBHOOK_SECRET,
        )
    ):
        raise HTTPException(status_code=403, detail="Webhook secret tidak valid.")

    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Payload Telegram tidak valid.")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Payload harus berupa objek.")

    update_id = payload.get("update_id")
    if isinstance(update_id, bool) or not isinstance(update_id, int):
        raise HTTPException(status_code=400, detail="Update ID tidak valid.")

    inline_query = payload.get("inline_query")
    if isinstance(inline_query, dict):
        iq_id = str(inline_query.get("id") or "")
        iq_text = str(inline_query.get("query") or "").strip()
        iq_results = []
        if iq_text:
            iq_results.append({
                "type": "article",
                "id": hashlib.sha1(iq_text.encode("utf-8")).hexdigest()[:16],
                "title": "Kirim Prompt Ini ke AGEN AI",
                "description": iq_text[:120],
                "input_message_content": {"message_text": iq_text[:4000]},
            })
        if iq_id:
            await _send_raw_telegram_method(
                "answerInlineQuery",
                {"inline_query_id": iq_id, "results": iq_results, "cache_time": 1, "is_personal": True},
            )
        return {"ok": True, "inline_query": True}

    callback_query = payload.get("callback_query")
    if isinstance(callback_query, dict):
        cb_sender = callback_query.get("from") if isinstance(callback_query.get("from"), dict) else {}
        cb_message = callback_query.get("message") if isinstance(callback_query.get("message"), dict) else {}
        cb_sender_id = cb_sender.get("id")
        cb_message_id = cb_message.get("message_id")
        cb_update, cb_duplicate = _record_update(
            db=db,
            update_id=update_id,
            telegram_user_id=(
                cb_sender_id
                if isinstance(cb_sender_id, int) and not isinstance(cb_sender_id, bool)
                else None
            ),
            telegram_message_id=(
                cb_message_id
                if isinstance(cb_message_id, int) and not isinstance(cb_message_id, bool)
                else None
            ),
        )
        if cb_update is None:
            return {"ok": True, "duplicate": True}
        if cb_duplicate:
            return {"ok": True, "duplicate": True, "status": cb_update.status}

        handlers = (
            lambda: _handle_file_followup_callback(callback_query, db),
            lambda: _handle_conversation_callback(callback_query, db),
            lambda: _handle_filesaya_callback(callback_query, db, update=cb_update),
            lambda: _handle_automation_proposal_callback(callback_query, db, update=cb_update),
            lambda: _handle_automation_callback(callback_query, db, update=cb_update),
            lambda: _handle_qa_support_callback(callback_query, db),
        )
        handled = False
        result: dict = {"ok": True}
        for handler in handlers:
            cb_res = await handler()
            if cb_res is not None:
                handled = True
                result = cb_res
                break
        try:
            if (
                cb_update.status == "processing"
                and not (
                    isinstance(result, dict)
                    and result.get("background_queued")
                )
            ):
                cb_update.status = "completed"
                cb_update.completed_at = _utc_now()
                db.commit()
        except Exception:
            db.rollback()
        if not handled:
            return {"ok": True, "ignored": True}
        return result

    my_chat_member = payload.get("my_chat_member")
    if isinstance(my_chat_member, dict):
        new_status = str((my_chat_member.get("new_chat_member") or {}).get("status") or "")
        mcm_chat = my_chat_member.get("chat") or {}
        mcm_from = my_chat_member.get("from") or {}
        mcm_chat_id = mcm_chat.get("id")
        mcm_sender_id = mcm_from.get("id")
        if new_status == "member" and mcm_chat.get("type") == "private" and isinstance(mcm_chat_id, int) and isinstance(mcm_sender_id, int):
            existing_link = (
                db.query(TelegramCentralLink)
                .filter(
                    TelegramCentralLink.telegram_user_id == mcm_sender_id,
                    TelegramCentralLink.is_active.is_(True),
                )
                .first()
            )
            linked_user = db.get(User, existing_link.user_id) if existing_link else None
            if (
                existing_link is not None
                and linked_user is not None
                and linked_user.role == "user"
                and linked_user.is_active
                and linked_user.status == "active"
            ):
                await _send_workspace_menu(mcm_chat_id)
                return {"ok": True, "restarted": True, "menu": True}

    message = payload.get("message")
    if not isinstance(message, dict):
        return {"ok": True, "ignored": True}

    sender = message.get("from")
    telegram_chat = message.get("chat")
    if not isinstance(sender, dict) or not isinstance(telegram_chat, dict):
        return {"ok": True, "ignored": True}

    sender_id = sender.get("id")
    chat_id = telegram_chat.get("id")
    message_id = message.get("message_id")

    private_chat = (
        telegram_chat.get("type") == "private"
        and isinstance(sender_id, int)
        and not isinstance(sender_id, bool)
        and isinstance(chat_id, int)
        and not isinstance(chat_id, bool)
        and sender_id == chat_id
    )

    update, duplicate = _record_update(
        db=db,
        update_id=update_id,
        telegram_user_id=sender_id if isinstance(sender_id, int) else None,
        telegram_message_id=message_id if isinstance(message_id, int) else None,
    )

    if update is None:
        return {"ok": True, "duplicate": True}

    if duplicate:
        if (
            update.status == "reply_pending"
            and private_chat
            and update.telegram_user_id == sender_id
        ):
            delivered = await _deliver_saved_reply(db, update, chat_id)
            return {
                "ok": True,
                "duplicate": True,
                "reply_retried": delivered,
            }

        # Status processing tidak pernah memicu AI kedua.
        return {
            "ok": True,
            "duplicate": True,
            "status": update.status,
        }

    if not private_chat:
        update.status = "completed"
        update.error_code = "ignored_non_private_message"
        update.completed_at = _utc_now()
        db.commit()
        return {"ok": True, "ignored": True}

    text = message.get("text")
    if not isinstance(text, str):
        text = ""
    _bot_un = _automation_bot_username()
    if text and _bot_un:
        text = re.sub(rf"^\s*@{re.escape(_bot_un)}\b\s*", "", text, flags=re.I)

    parts = text.strip().split(maxsplit=1)
    command = parts[0].split("@", 1)[0].lower() if parts else ""

    if command in {"/start", "/clear", "/reset", "/restart"}:
        if command in {"/clear", "/reset"} and private_chat and isinstance(message_id, int):
            for del_mid in range(message_id, max(0, message_id - 20), -1):
                try:
                    await _send_raw_telegram_method(
                        "deleteMessage",
                        {"chat_id": chat_id, "message_id": del_mid},
                    )
                except Exception:
                    pass
        if command != "/start":
            parts = ["/start"]
        code = parts[1].strip() if len(parts) == 2 else ""

        if command == "/start" and code.startswith(("a_on_", "a_off_", "a_hist_", "a_run_", "a_del_", "a_sched_", "a_scset_", "a_bp_")):
            action_link = (
                db.query(TelegramCentralLink)
                .filter(
                    TelegramCentralLink.telegram_user_id == sender_id,
                    TelegramCentralLink.is_active.is_(True),
                )
                .first()
            )
            action_user = db.get(User, action_link.user_id) if action_link and action_link.user_id else None
            if (
                action_link is None
                or action_user is None
                or not action_user.is_active
                or action_user.status != "active"
            ):
                update.status = "completed"
                update.completed_at = _utc_now()
                db.commit()
                await _send_message(
                    chat_id,
                    "Akun Telegram Anda belum terhubung ke OM.AI. Silakan hubungkan akun terlebih dahulu.",
                )
                return {"ok": True, "unlinked": True}

            update.user_id = action_user.id
            db.commit()

            avail = list_available_workflows(current_user=action_user, db=db)
            avail_items = avail.get("items", [])

            if code.startswith("a_bp_"):
                bp_slug = code[5:]
                try:
                    wf, is_live = await install_verified_blueprint(bp_slug, action_user, db)
                    _set_user_auto_enabled(str(action_user.id), str(wf.id), True)
                    refreshed = list_available_workflows(current_user=action_user, db=db)
                    refreshed_items = refreshed.get("items", [])
                    enabled_ids = _user_auto_enabled_ids(str(action_user.id))
                    await _send_automation_list_message(
                        chat_id,
                        refreshed_items,
                        enabled_ids,
                        notice=f"✅ Blueprint '{wf.name}' berhasil dipasang & diaktifkan!",
                        user_id=str(action_user.id),
                    )
                except Exception as exc:
                    err_msg = getattr(exc, "detail", None) or str(exc)
                    await _send_message(
                        chat_id,
                        f"⚠️ Gagal memasang blueprint: {err_msg}",
                        reply_markup=_workspace_menu_markup(),
                    )
                update.status = "completed"
                update.completed_at = _utc_now()
                db.commit()
                return {"ok": True, "automation_blueprint_installed": True}

            if code.startswith("a_sched_"):
                wf_id = code[8:]
                target_wf = next((it for it in avail_items if str(it.get("id") or "") == wf_id), None)
                if target_wf is None:
                    await _send_message(chat_id, "Automasi tidak ditemukan.", reply_markup=_workspace_menu_markup())
                else:
                    bot_uname = _automation_bot_username()
                    wf_title = html.escape(str(target_wf.get("name") or "Automasi"))
                    cur_sched = get_user_workflow_schedule(str(action_user.id), wf_id)
                    cur_label = html.escape(str(cur_sched["label"])) if cur_sched else "Nonaktif"
                    lines_sc = [
                        "🕒 <b>ATUR JADWAL AUTOMASI (WIT)</b>",
                        "",
                        f"Automasi : <b>{wf_title}</b>",
                        f"Status Jadwal : {cur_label}",
                        "",
                        "Pilih jadwal otomatis di bawah ini:",
                    ]
                    for idx_p, (pcode, pinfo) in enumerate(SCHEDULE_PRESETS.items(), start=1):
                        p_lbl = html.escape(pinfo["label"])
                        plink = f'<a href="https://t.me/{bot_uname}?start=a_scset_{wf_id}_{pcode}">{p_lbl}</a>'
                        lines_sc.append(f"{idx_p}. {plink}")
                    off_link = f'<a href="https://t.me/{bot_uname}?start=a_scset_{wf_id}_off">🔕 Matikan Jadwal</a>'
                    lines_sc.extend([
                        "",
                        off_link,
                        "",
                        f"Atau ketik jam harian khusus (WIT), contoh:\n<code>/automation_schedule {wf_id} 07:30</code>",
                    ])
                    await _send_raw_telegram_method(
                        "sendMessage",
                        {
                            "chat_id": chat_id,
                            "text": "\n".join(lines_sc),
                            "parse_mode": "HTML",
                            "disable_web_page_preview": True,
                            "reply_markup": _workspace_menu_markup(),
                        },
                    )
                update.status = "completed"
                update.completed_at = _utc_now()
                db.commit()
                return {"ok": True, "automation_schedule_menu": True}

            if code.startswith("a_scset_"):
                rest = code[8:]
                parts_sc = rest.rsplit("_", 1)
                wf_id = parts_sc[0] if len(parts_sc) == 2 else ""
                preset_code = parts_sc[1] if len(parts_sc) == 2 else ""
                target_wf = next((it for it in avail_items if str(it.get("id") or "") == wf_id), None)
                if target_wf is None:
                    await _send_message(chat_id, "Automasi tidak ditemukan.", reply_markup=_workspace_menu_markup())
                else:
                    wf_title = str(target_wf.get("name") or "Automasi")
                    if preset_code == "off":
                        set_user_workflow_schedule(str(action_user.id), wf_id, chat_id, "off")
                        notice = f"🔕 Jadwal otomatis untuk '{wf_title}' telah dimatikan."
                    else:
                        from app.services.billing_automation_service import enforce_schedule_limit
                        try:
                            enforce_schedule_limit(db, action_user, wf_id)
                            _set_user_auto_enabled(str(action_user.id), wf_id, True)
                            saved = set_user_workflow_schedule(str(action_user.id), wf_id, chat_id, preset_code)
                            notice = f"🕒 Jadwal '{wf_title}' diatur ke: {saved['label']}."
                        except HTTPException as lim_exc:
                            notice = f"⚠️ {lim_exc.detail}"
                    enabled_ids = _user_auto_enabled_ids(str(action_user.id))
                    await _send_automation_list_message(
                        chat_id,
                        avail_items,
                        enabled_ids,
                        notice=notice,
                        user_id=str(action_user.id),
                    )
                update.status = "completed"
                update.completed_at = _utc_now()
                db.commit()
                return {"ok": True, "automation_schedule_saved": True}

            if code.startswith("a_del_"):
                wf_id = code[6:]
                target_wf = next((it for it in avail_items if str(it.get("id") or "") == wf_id), None)
                if target_wf is None:
                    await _send_message(chat_id, "Automasi tidak ditemukan.", reply_markup=_workspace_menu_markup())
                else:
                    from app.models.automation import (
                        AutomationExecution,
                        AutomationWorkflow,
                        AutomationWorkflowAccess,
                    )

                    wf_title = str(target_wf.get("name") or "Automasi")
                    wf_obj = db.query(AutomationWorkflow).filter(AutomationWorkflow.id == wf_id).first()
                    is_admin_user = bool(
                        getattr(action_user, "is_admin", False)
                        or str(getattr(action_user, "role", "")).lower() in {"admin", "superadmin"}
                    )
                    if wf_obj is not None and (
                        is_admin_user or str(getattr(wf_obj, "created_by", "") or "") == str(action_user.id)
                    ):
                        try:
                            _set_user_auto_enabled(str(action_user.id), wf_id, False)
                            remove_workflow_schedules(wf_id)
                            db.query(AutomationExecution).filter(
                                AutomationExecution.workflow_id == wf_id
                            ).delete(synchronize_session=False)
                            db.query(AutomationWorkflowAccess).filter(
                                AutomationWorkflowAccess.workflow_id == wf_id
                            ).delete(synchronize_session=False)
                            db.delete(wf_obj)
                            db.commit()
                            notice = f"🗑 Automasi '{wf_title}' berhasil dihapus."
                        except Exception:
                            db.rollback()
                            notice = f"⚠️ Gagal menghapus automasi '{wf_title}'."
                    elif wf_obj is not None:
                        _set_user_auto_enabled(str(action_user.id), wf_id, False)
                        acc = (
                            db.query(AutomationWorkflowAccess)
                            .filter(
                                AutomationWorkflowAccess.workflow_id == wf_id,
                                AutomationWorkflowAccess.user_id == action_user.id,
                            )
                            .first()
                        )
                        if acc is not None:
                            db.delete(acc)
                            db.commit()
                            notice = f"🗑 Automasi '{wf_title}' dihapus dari daftar Anda."
                        else:
                            notice = f"⚠️ Automasi '{wf_title}' adalah automasi publik sistem dan hanya dapat dihapus permanen oleh Admin."
                    else:
                        notice = "Automasi tidak ditemukan."

                    refreshed = list_available_workflows(current_user=action_user, db=db)
                    refreshed_items = refreshed.get("items", [])
                    enabled_ids = _user_auto_enabled_ids(str(action_user.id))
                    await _send_automation_list_message(chat_id, refreshed_items, enabled_ids, notice=notice, user_id=str(action_user.id))

                update.status = "completed"
                update.completed_at = _utc_now()
                db.commit()
                return {"ok": True, "automation_deeplink_delete": True}

            if code.startswith("a_on_") or code.startswith("a_off_"):
                turn_on = code.startswith("a_on_")
                wf_id = code[5:] if turn_on else code[6:]
                target_wf = next((it for it in avail_items if str(it.get("id") or "") == wf_id), None)
                if target_wf is None:
                    await _send_message(chat_id, "Automasi tidak ditemukan.", reply_markup=_workspace_menu_markup())
                else:
                    _set_user_auto_enabled(str(action_user.id), wf_id, turn_on)
                    enabled_ids = _user_auto_enabled_ids(str(action_user.id))
                    wf_title = str(target_wf.get("name") or "Automasi")
                    notice = (
                        f"✅ Automasi '{wf_title}' berhasil diaktifkan."
                        if turn_on
                        else f"🔕 Automasi '{wf_title}' telah dinonaktifkan."
                    )
                    await _send_automation_list_message(chat_id, avail_items, enabled_ids, notice=notice, user_id=str(action_user.id))
                update.status = "completed"
                update.completed_at = _utc_now()
                db.commit()
                return {"ok": True, "automation_deeplink_toggle": turn_on}

            if code.startswith("a_hist_"):
                wf_id = code[7:]
                target_wf = next((it for it in avail_items if str(it.get("id") or "") == wf_id), None)
                wf_title = str((target_wf or {}).get("name") or "Automasi")
                hist_res = list_my_executions(limit=20, current_user=action_user, db=db)
                hist_items = hist_res.get("items", [])
                filtered = [
                    it for it in hist_items
                    if str(it.get("workflow_id") or "") == wf_id
                    or (target_wf and str(it.get("workflow_name") or "") == wf_title)
                ]
                if not filtered:
                    msg_hist = f"🧾 RIWAYAT — {wf_title}\n\nBelum ada riwayat eksekusi untuk automasi ini."
                else:
                    status_labels = {
                        "completed": "✅ Berhasil",
                        "failed": "❌ Gagal",
                        "running": "⏳ Berjalan",
                        "unknown": "⚠️ Perlu diperiksa",
                    }
                    hlines = [f"🧾 RIWAYAT — {wf_title}", ""]
                    for idx, it in enumerate(filtered[:5], start=1):
                        created = it.get("created_at")
                        date_text = created.strftime("%d-%m-%Y %H:%M") if created else "-"
                        st = str(it.get("status") or "unknown")
                        dur = it.get("duration_ms")
                        dur_str = f" ({round(dur / 1000, 2)} dtk)" if isinstance(dur, (int, float)) else ""
                        hlines.extend([
                            f"{idx}. {status_labels.get(st, st)} — {date_text}{dur_str}",
                            f"   ID: {it.get('id')}",
                        ])
                        if it.get("result_data") is not None:
                            prev = _format_automation_result_data(it["result_data"], max_len=400)
                            if prev:
                                hlines.append("   Ringkasan: " + prev.replace("\n", " ")[:220] + ("..." if len(prev) > 220 else ""))
                        if it.get("error_message"):
                            hlines.append("   Keterangan: " + str(it["error_message"])[:200])
                        hlines.append("")
                    msg_hist = "\n".join(hlines).strip()
                await _send_message(chat_id, msg_hist, reply_markup=_workspace_menu_markup())
                update.status = "completed"
                update.completed_at = _utc_now()
                db.commit()
                return {"ok": True, "automation_deeplink_history": True}

            if code.startswith("a_run_"):
                wf_id = code[6:]
                target_wf = next((it for it in avail_items if str(it.get("id") or "") == wf_id), None)
                if target_wf is None:
                    await _send_message(chat_id, "Automasi tidak ditemukan.", reply_markup=_workspace_menu_markup())
                    update.status = "completed"
                    update.completed_at = _utc_now()
                    db.commit()
                    return {"ok": True, "automation_not_found": True}

                if wf_id not in _user_auto_enabled_ids(str(action_user.id)):
                    wf_title = str(target_wf.get("name") or "Automasi")
                    await _send_message(
                        chat_id,
                        f"⚠️ Automasi '{wf_title}' belum aktif.\n"
                        "Silakan klik link Aktifkan terlebih dahulu pada daftar ⚙️ Automasi Saya.",
                        reply_markup=_workspace_menu_markup(),
                    )
                    update.status = "completed"
                    update.completed_at = _utc_now()
                    db.commit()
                    return {"ok": True, "automation_not_enabled": True}

                auto_payload = _build_autofill_automation_payload(target_wf, chat_id)
                run_cmd = (
                    f"/automation_run {wf_id} {json.dumps(auto_payload, ensure_ascii=False)}"
                    if auto_payload
                    else f"/automation_run {wf_id}"
                )

                await _send_message(
                    chat_id,
                    f"⏳ Menjalankan automasi: {target_wf.get('name', 'Workflow')}...",
                    reply_markup=_workspace_menu_markup(),
                )
                return await _handle_automation_command(
                    text=run_cmd,
                    command="/automation_run",
                    db=db,
                    user=action_user,
                    chat_id=chat_id,
                    update=update,
                )

        if command == "/start" and code.startswith(("f_open_", "f_dl_", "f_del_", "f_rag_", "img_ana_", "img_ocr_", "img_xls_", "img_doc_", "aud_sum_", "aud_doc_", "aud_pdf_", "c_sw_", "c_new")):
            action_link = (
                db.query(TelegramCentralLink)
                .filter(
                    TelegramCentralLink.telegram_user_id == sender_id,
                    TelegramCentralLink.is_active.is_(True),
                )
                .first()
            )
            action_user = db.get(User, action_link.user_id) if action_link and action_link.user_id else None
            if (
                action_link is not None
                and action_user is not None
                and action_user.is_active
                and action_user.status == "active"
            ):
                if code.startswith("f_open_"):
                    fid = code[7:].strip()
                    await _handle_filesaya_command(f"/baca {fid}", db, action_user, chat_id, update)
                    return {"ok": True, "filesaya_action": "open"}
                if code.startswith("f_dl_"):
                    fid = code[5:].strip()
                    await _handle_filesaya_command(f"/unduh {fid}", db, action_user, chat_id, update)
                    return {"ok": True, "filesaya_action": "download"}
                if code == "c_new":
                    action_link.conversation_id = None
                    update.user_id = action_user.id
                    update.status = "completed"
                    update.error_code = None
                    update.completed_at = _utc_now()
                    db.commit()
                    await _send_message(
                        chat_id,
                        "🆕 Sesi chat baru dimulai. Kirim pesan, suara, atau dokumen untuk memulai percakapan baru (otomatis tersinkron ke Web App).",
                        reply_markup=_workspace_menu_markup(),
                    )
                    return {"ok": True, "conversation_switched": "new"}

                if code.startswith("c_sw_"):
                    target_cid = code[5:].strip()
                    target_conv = db.get(Conversation, target_cid)
                    update.user_id = action_user.id
                    update.status = "completed"
                    update.error_code = None
                    update.completed_at = _utc_now()
                    if target_conv is None or str(target_conv.user_id) != str(action_user.id):
                        db.commit()
                        await _send_message(chat_id, "Percakapan tidak ditemukan.", reply_markup=_workspace_menu_markup())
                        return {"ok": True, "conversation_switched": False}
                    action_link.conversation_id = target_conv.id
                    db.commit()
                    recent_tail = list(reversed(
                        db.query(Message)
                        .filter(Message.conversation_id == target_conv.id)
                        .order_by(Message.created_at.desc())
                        .limit(3)
                        .all()
                    ))
                    preview_lines = [
                        f"🔄 Beralih ke Percakapan: {target_conv.title}",
                        "",
                        "Cuplikan pesan terakhir:",
                    ]
                    for m_item in recent_tail:
                        who = "Anda" if m_item.role == "user" else "OM.AI"
                        snip = " ".join(str(m_item.content or "").split())[:180]
                        preview_lines.append(f"• {who}: {snip}")
                    preview_lines.append("\nSilakan kirim pesan lanjutan Anda.")
                    await _send_message(chat_id, "\n".join(preview_lines), reply_markup=_workspace_menu_markup())
                    return {"ok": True, "conversation_switched": target_conv.id}

                if code.startswith(("img_ana_", "img_ocr_", "img_xls_", "img_doc_", "aud_sum_", "aud_doc_", "aud_pdf_")):
                    from app.services.multimodal_sync_service import AUDIO_ACTION_SPECS, IMAGE_ACTION_SPECS
                    is_img_act = code.startswith("img_")
                    act_key = code[4:7]
                    target_fid = code[8:].strip()
                    spec = (IMAGE_ACTION_SPECS if is_img_act else AUDIO_ACTION_SPECS).get(act_key)
                    if spec is None or not target_fid:
                        update.user_id = action_user.id
                        update.status = "completed"
                        update.completed_at = _utc_now()
                        db.commit()
                        await _send_message(chat_id, "Aksi multimoda tidak valid.", reply_markup=_workspace_menu_markup())
                        return {"ok": True, "multimodal_action": False}

                    doc_fmt = spec.get("doc_format")
                    update.user_id = action_user.id
                    db.commit()
                    try:
                        with _telegram_processing_indicator(
                            chat_id,
                            is_document=bool(doc_fmt),
                            status_text=f"⚙️ Memproses {spec['label']}...",
                        ):
                            mm_res = await asyncio.to_thread(
                                _chat_impl,
                                ChatRequest(
                                    message=spec["prompt"],
                                    model_id="default",
                                    conversation_id=action_link.conversation_id,
                                    file_id=target_fid,
                                ),
                                current_user=action_user,
                                db=db,
                                reservation_reference=f"telegram-central:mm:{update_id}",
                                document_mode=bool(doc_fmt),
                            )
                        action_link.conversation_id = mm_res.conversation_id
                        if doc_fmt and mm_res.document_content:
                            mm_out_fid = hashlib.sha256(
                                f"{action_user.id}:mm:{update.update_id}".encode("utf-8")
                            ).hexdigest()[:12]
                            mm_title = f"{spec['title_prefix']} {target_fid[:6]}"
                            create_user_document(
                                db=db,
                                user=action_user,
                                title=mm_title,
                                body_text=mm_res.document_content,
                                file_format=doc_fmt,
                                file_id=mm_out_fid,
                            )
                            sent_ok = await send_generated_document(
                                chat_id=chat_id,
                                user_id=action_user.id,
                                file_id=mm_out_fid,
                                file_format=doc_fmt,
                                title=mm_title,
                            )
                            if mm_res.answer:
                                await _send_message(chat_id, mm_res.answer, reply_markup=_workspace_menu_markup())
                            elif not sent_ok:
                                await _send_message(chat_id, f"✅ Dokumen '{mm_title}' tersimpan di menu 📁 File Saya.", reply_markup=_workspace_menu_markup())
                        else:
                            for chunk_txt in _split_markdown_chunks(mm_res.answer or "Pemrosesan selesai."):
                                await _send_raw_telegram_method(
                                    "sendMessage",
                                    {
                                        "chat_id": chat_id,
                                        "text": _markdown_to_telegram_html(chunk_txt),
                                        "parse_mode": "HTML",
                                        "reply_markup": _workspace_menu_markup(),
                                    },
                                )
                        update.status = "completed"
                        update.error_code = None
                        update.completed_at = _utc_now()
                        db.commit()
                    except HTTPException as mm_http_exc:
                        mm_token_html = _format_insufficient_token_telegram_html(db, action_user, mm_http_exc)
                        update.status = "failed" if mm_token_html is not None else "completed"
                        update.error_code = (
                            "insufficient_token_balance"
                            if mm_token_html is not None
                            else f"mm_http_{mm_http_exc.status_code}"
                        )
                        update.completed_at = _utc_now()
                        db.commit()
                        if mm_token_html is not None:
                            await _send_raw_telegram_method(
                                "sendMessage",
                                {
                                    "chat_id": chat_id,
                                    "text": mm_token_html,
                                    "parse_mode": "HTML",
                                    "disable_web_page_preview": True,
                                    "reply_markup": _workspace_menu_markup(),
                                },
                            )
                        else:
                            await _send_message(chat_id, f"⚠️ {mm_http_exc.detail}", reply_markup=_workspace_menu_markup())
                    except Exception:
                        db.rollback()
                        await _send_message(chat_id, "⚠️ Pemrosesan multimoda gagal dijalankan. Coba beberapa saat lagi.", reply_markup=_workspace_menu_markup())
                    return {"ok": True, "multimodal_action": code[:7]}

                if code.startswith("f_rag_"):
                    from app.services.knowledge_rag_service import toggle_rag_file
                    fid = code[6:].strip()
                    ok_rag, msg_rag = toggle_rag_file(str(action_user.id), fid)
                    update.user_id = action_user.id
                    update.status = "completed"
                    update.error_code = None
                    update.completed_at = _utc_now()
                    db.commit()
                    await _send_message(chat_id, msg_rag)
                    await _send_filesaya_list(chat_id, action_user.id)
                    return {"ok": True, "filesaya_action": "rag_toggle"}
                if code.startswith("f_del_"):
                    fid = code[6:].strip()
                    update.user_id = action_user.id
                    update.status = "completed"
                    update.error_code = None
                    update.completed_at = _utc_now()
                    db.commit()
                    await _send_delete_confirmation(chat_id, action_user.id, fid)
                    return {"ok": True, "filesaya_action": "delete_confirm"}

        if not code or len(code) > 64:
            existing_link = (
                db.query(TelegramCentralLink)
                .filter(
                    TelegramCentralLink.telegram_user_id == sender_id,
                    TelegramCentralLink.is_active.is_(True),
                )
                .first()
            )
            linked_user = db.get(User, existing_link.user_id) if existing_link else None

            if (
                existing_link is not None
                and linked_user is not None
                and linked_user.role == "user"
                and linked_user.is_active
                and linked_user.status == "active"
            ):
                existing_link.conversation_id = None
                update.user_id = linked_user.id
                update.status = "completed"
                update.error_code = None
                update.completed_at = _utc_now()
                db.commit()
                await _send_workspace_menu(chat_id)
                return {"ok": True, "linked": True, "menu": True}

            update.status = "completed"
            update.error_code = "start_without_valid_code"
            update.completed_at = _utc_now()
            db.commit()
            await _send_message(
                chat_id,
                "Untuk menghubungkan akun, buat kode pengaitan dari aplikasi ONE MASTER AI terlebih dahulu.",
            )
            return {"ok": True, "linked": False}

        supplied_hash = _hash_code(code)
        link = (
            db.query(TelegramCentralLink)
            .filter(TelegramCentralLink.link_code_hash == supplied_hash)
            .with_for_update()
            .first()
        )

        now = _utc_now()
        user = db.get(User, link.user_id) if link else None

        existing_telegram_link = (
            db.query(TelegramCentralLink)
            .filter(
                TelegramCentralLink.telegram_user_id == sender_id,
                TelegramCentralLink.is_active.is_(True),
            )
            .first()
        )

        valid = (
            link is not None
            and existing_telegram_link is None
            and link.telegram_user_id is None
            and not link.is_active
            and link.link_code_expires_at is not None
            and link.link_code_expires_at > now
            and user is not None
            and user.role == "user"
            and user.is_active
            and user.status == "active"
        )

        if valid:
            link.telegram_user_id = sender_id
            username = sender.get("username")
            link.telegram_username = username[:64] if isinstance(username, str) else None
            link.linked_at = now
            link.is_active = True
            link.link_code_hash = None
            link.link_code_expires_at = None
            update.user_id = user.id
            update.status = "completed"
            update.completed_at = now

            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                db.refresh(update)
                update.status = "failed"
                update.error_code = "telegram_identity_conflict"
                update.completed_at = _utc_now()
                db.commit()
                await _send_message(
                    chat_id,
                    "Akun Telegram ini tidak dapat dihubungkan. Periksa apakah Telegram sudah terhubung ke akun OM.AI lain.",
                )
                return {"ok": True, "linked": False}

            await _send_workspace_menu(
                chat_id,
                "Akun Telegram berhasil terhubung dengan ONE MASTER AI.\n"
                "Selamat datang di AI Workspace OM.AI.",
            )
            return {"ok": True, "linked": True, "menu": True}

        update.status = "completed"
        update.error_code = "invalid_or_expired_link_code"
        update.completed_at = now
        db.commit()
        await _send_message(
            chat_id,
            "Kode pengaitan tidak valid atau sudah kedaluwarsa. Buat kode baru dari aplikasi OM.AI.",
        )
        return {"ok": True, "linked": False}

    link = (
        db.query(TelegramCentralLink)
        .filter(
            TelegramCentralLink.telegram_user_id == sender_id,
            TelegramCentralLink.is_active.is_(True),
        )
        .first()
    )

    if link is None:
        update.status = "completed"
        update.error_code = "telegram_account_not_linked"
        update.completed_at = _utc_now()
        db.commit()
        await _send_message(
            chat_id,
            "Akun Telegram belum terhubung. Hubungkan melalui aplikasi ONE MASTER AI terlebih dahulu.",
        )
        return {"ok": True, "ignored": True}

    user = db.get(User, link.user_id)
    if (
        user is None
        or user.role != "user"
        or not user.is_active
        or user.status != "active"
    ):
        update.user_id = link.user_id
        update.status = "failed"
        update.error_code = "omai_user_inactive"
        update.completed_at = _utc_now()
        db.commit()
        await _send_message(chat_id, "Akun ONE MASTER AI Anda tidak aktif.")
        return {"ok": True, "ignored": True}

    if await _handle_qa_support_incoming(message, user, chat_id, update, db):
        return {"ok": True, "qa_forwarded": True}

    # Semua operasi file dilakukan setelah akun tertaut dan status user tervalidasi.
    uploaded_media_file_id: str | None = None
    uploaded_media_file_name: str | None = None
    document = message.get("document")
    if isinstance(document, dict):
        update.user_id = user.id
        db.commit()
        try:
            reply = await upload_telegram_document(db, user, document)
            update.status = "completed"
            update.error_code = None
            update.completed_at = _utc_now()
            db.commit()

            # Tanya dulu sebelum memproses: sajikan opsi berdasarkan nama file, ekstensi, dan profesi.
            from app.services.multimodal_sync_service import (
                extract_uploaded_file_id_from_reply,
            )
            file_name = str(document.get("file_name") or "")
            new_doc_fid = extract_uploaded_file_id_from_reply(reply)
            if new_doc_fid:
                await _send_file_upload_followup_menu(
                    chat_id=chat_id,
                    user=user,
                    link=link,
                    db=db,
                    file_id=new_doc_fid,
                    file_name=file_name,
                    upload_reply=reply,
                )
            else:
                await _send_message(
                    chat_id, reply, reply_markup=_workspace_menu_markup()
                )
            return {"ok": True, "file_uploaded": True}
        except WorkspaceError as exc:
            update.status = "completed"
            update.error_code = "file_upload_rejected"
            update.completed_at = _utc_now()
            db.commit()
            await _send_message(chat_id, str(exc))
            return {"ok": True, "file_uploaded": False}
        except Exception:
            db.rollback()
            db.refresh(update)
            update.status = "needs_review"
            update.error_code = "file_upload_uncertain"
            update.completed_at = _utc_now()
            db.commit()
            await _send_message(
                chat_id,
                "Unggahan belum dapat dipastikan selesai. Periksa daftar File Saya sebelum mengirim ulang.",
            )
            return {"ok": True, "file_uploaded": False}

    photos = message.get("photo")
    if isinstance(photos, list) and photos:
        valid_photos = [
            item for item in photos
            if isinstance(item, dict) and item.get("file_id")
        ]
        if not valid_photos:
            update.user_id = user.id
            update.status = "completed"
            update.error_code = "invalid_telegram_photo"
            update.completed_at = _utc_now()
            db.commit()
            await _send_message(chat_id, "Foto Telegram tidak valid.")
            return {"ok": True, "file_uploaded": False}

        largest_photo = max(
            valid_photos,
            key=lambda item: (
                int(item.get("file_size") or 0),
                int(item.get("width") or 0) * int(item.get("height") or 0),
            ),
        )
        photo_document = {
            "file_id": largest_photo["file_id"],
            "file_size": largest_photo.get("file_size"),
            "file_name": (
                "telegram_photo_"
                f"{largest_photo.get('file_unique_id') or 'image'}.jpg"
            ),
        }

        update.user_id = user.id
        db.commit()
        try:
            reply = await upload_telegram_document(db, user, photo_document)
            caption_cmd = str(message.get("caption") or "").strip()
            if caption_cmd and not caption_cmd.startswith("/"):
                from app.services.multimodal_sync_service import (
                    extract_uploaded_file_id_from_reply,
                )
                uploaded_media_file_id = extract_uploaded_file_id_from_reply(reply)
                uploaded_media_file_name = str(photo_document.get("file_name") or "telegram_photo.jpg")
                await _send_message(chat_id, reply)
                text = caption_cmd
                command = ""
            else:
                import html as _html
                from app.services.multimodal_sync_service import (
                    build_image_action_links_html,
                    extract_uploaded_file_id_from_reply,
                )
                update.status = "completed"
                update.error_code = None
                update.completed_at = _utc_now()
                db.commit()
                new_photo_fid = extract_uploaded_file_id_from_reply(reply)
                if new_photo_fid:
                    await _send_file_upload_followup_menu(
                        chat_id=chat_id,
                        user=user,
                        link=link,
                        db=db,
                        file_id=new_photo_fid,
                        file_name=str(photo_document.get("file_name") or "telegram_photo.jpg"),
                        upload_reply=reply,
                        extra_html=build_image_action_links_html(OMAI_TELEGRAM_BOT_USERNAME, new_photo_fid),
                    )
                else:
                    await _send_message(chat_id, reply, reply_markup=_workspace_menu_markup())
                return {"ok": True, "file_uploaded": True, "photo": True}
        except WorkspaceError as exc:
            update.status = "completed"
            update.error_code = "file_upload_rejected"
            update.completed_at = _utc_now()
            db.commit()
            await _send_message(chat_id, str(exc))
            return {"ok": True, "file_uploaded": False, "photo": True}
        except Exception:
            db.rollback()
            db.refresh(update)
            update.status = "needs_review"
            update.error_code = "file_upload_uncertain"
            update.completed_at = _utc_now()
            db.commit()
            await _send_message(
                chat_id,
                "Unggahan foto belum dapat dipastikan selesai. "
                "Periksa daftar File Saya sebelum mengirim ulang.",
            )
            return {"ok": True, "file_uploaded": False, "photo": True}

    audio_or_voice_doc = _telegram_audio_doc_from_message(message)
    if audio_or_voice_doc is not None:
        update.user_id = user.id
        db.commit()
        try:
            reply = await upload_telegram_document(db, user, audio_or_voice_doc)
            caption_cmd = str(message.get("caption") or "").strip()
            if caption_cmd and not caption_cmd.startswith("/"):
                from app.services.multimodal_sync_service import (
                    extract_uploaded_file_id_from_reply,
                )
                uploaded_media_file_id = extract_uploaded_file_id_from_reply(reply)
                uploaded_media_file_name = str(audio_or_voice_doc.get("file_name") or "telegram_audio")
                await _send_message(chat_id, reply)
                text = caption_cmd
                command = ""
            else:
                import html as _html
                from app.services.multimodal_sync_service import (
                    build_audio_action_links_html,
                    extract_uploaded_file_id_from_reply,
                    read_clean_audio_transcript,
                )
                new_aud_fid = extract_uploaded_file_id_from_reply(reply)
                transcript_txt = read_clean_audio_transcript(str(user.id), new_aud_fid) if new_aud_fid else ""
                is_voice_note = isinstance(message.get("voice"), dict) and bool(message["voice"].get("file_id"))

                if is_voice_note and transcript_txt:
                    await _send_message(
                        chat_id,
                        f"🎤 Transkrip Suara:\n\"{transcript_txt[:800]}\"",
                    )
                    text = transcript_txt
                    command = ""
                    voice_prompt_bypass_file = True
                else:
                    update.status = "completed"
                    update.error_code = None
                    update.completed_at = _utc_now()
                    db.commit()
                    preview_snip = f"📝 Cuplikan Transkrip:\n{_html.escape(transcript_txt[:350])}..." if transcript_txt else ""
                    if new_aud_fid:
                        await _send_file_upload_followup_menu(
                            chat_id=chat_id,
                            user=user,
                            link=link,
                            db=db,
                            file_id=new_aud_fid,
                            file_name=str(audio_or_voice_doc.get("file_name") or "telegram_audio.mp3"),
                            upload_reply=reply,
                            preview_html=preview_snip,
                            extra_html=build_audio_action_links_html(OMAI_TELEGRAM_BOT_USERNAME, new_aud_fid),
                        )
                    else:
                        await _send_message(chat_id, reply, reply_markup=_workspace_menu_markup())
                    return {"ok": True, "file_uploaded": True, "audio": True}
        except WorkspaceError as exc:
            update.status = "completed"
            update.error_code = "file_upload_rejected"
            update.completed_at = _utc_now()
            db.commit()
            await _send_message(chat_id, str(exc))
            return {"ok": True, "file_uploaded": False, "audio": True}
        except Exception:
            db.rollback()
            db.refresh(update)
            update.status = "needs_review"
            update.error_code = "file_upload_uncertain"
            update.completed_at = _utc_now()
            db.commit()
            await _send_message(
                chat_id,
                "Unggahan audio/pesan suara belum dapat dipastikan selesai. "
                "Periksa daftar File Saya sebelum mengirim ulang.",
            )
            return {"ok": True, "file_uploaded": False, "audio": True}

    media_keys = ( "video", "animation",
        "video_note", "sticker",
    )
    if any(key in message for key in media_keys):
        update.user_id = user.id
        update.status = "completed"
        update.error_code = "unsupported_telegram_media"
        update.completed_at = _utc_now()
        db.commit()
        await _send_message(
            chat_id,
            "Jenis lampiran ini belum didukung. File Saya menerima PDF, DOCX, DOC, "
            "TXT, MD, XLSX, XLS, PPTX, PPT, JPG, JPEG, PNG (maks 5–20 MB sesuai paket), "
            "Voice Note & Audio MP3, WAV, M4A, OGG, WEBM, FLAC (maks 20 MB), serta "
            "Video MP4, MOV, MKV, AVI, 3GP sebagai dokumen (maks 20 MB).",
        )
        return {"ok": True, "unsupported_media": True}

    if not text.strip():
        update.user_id = user.id
        update.status = "completed"
        update.error_code = "unsupported_message_type"
        update.completed_at = _utc_now()
        db.commit()
        await _send_message(
            chat_id,
            "Kirim teks atau Voice Note untuk Chat AI, atau lampirkan PDF, DOCX, DOC, TXT, MD, "
            "XLSX, XLS, PPTX, PPT, JPG, JPEG, PNG (maks 5–20 MB sesuai paket) / "
            "Audio MP3, WAV, M4A, OGG, WEBM, FLAC (maks 20 MB) / "
            "Video MP4, MOV, MKV, AVI, 3GP sebagai dokumen (maks 20 MB).",
        )
        return {"ok": True, "ignored": True}

    menu_choice = text.strip()

    if command in {"/prompt", "/prompts"} or menu_choice in {"💡 Prompt", "Prompt", "[Prompt]"}:
        _auto_prop_set_pending(chat_id, False)
        update.user_id = user.id
        update.status = "completed"
        update.completed_at = _utc_now()
        db.commit()
        supports_inline = await _bot_supports_inline_queries()
        menu_html, markup = _build_prompt_menu_payload(user, "prof", supports_inline)
        await _send_raw_telegram_method(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": menu_html,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
                "reply_markup": markup,
            },
        )
        return {"ok": True, "workspace_section": "prompt_library"}

    if command in {"/buat_automasi", "/new_automation", "/blueprint"} or menu_choice in {"➕ Buat Automasi", "Buat Automasi", "[Buat Automasi]"}:
        update.user_id = user.id
        update.status = "completed"
        update.completed_at = _utc_now()
        db.commit()
        _auto_prop_set_pending(chat_id, True)
        buat_auto_html = (
            "➕ <b>Ajukan Automasi Baru (n8n OM.AI)</b>\n\n"
            "📦 <b>Pasang Blueprint Terverifikasi (1-Klik Langsung Aktif):</b>\n"
            + _render_blueprint_links_html()
            + "\n\n✍️ <b>Atau Tulis Usulan Automasi Kustom Anda:</b>\n"
            "1. Tujuan & Pemicu (input parameter / sumber data)\n"
            "2. Langkah Proses (ambil RSS/HTTP, olah dengan AI, ringkas data)\n"
            "3. Hasil Akhir (tampil langsung atau dikirim ke Telegram)\n\n"
            "Ketik /batal jika ingin membatalkan pengajuan."
        )
        await _send_raw_telegram_method(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": buat_auto_html,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
                "reply_markup": _workspace_menu_markup(),
            },
        )
        return {"ok": True, "workspace_section": "create_automation_prompt"}

    if _auto_prop_is_pending(chat_id):
        if menu_choice.lower() in {"/batal", "batal"} or menu_choice in {
            "📚 Riwayat Chat", "📁 File Saya", "🪙 Token & TopUp",
            "⚙️ Automasi Saya", "💡 Prompt", "Prompt", "👤 Profil & Bantuan", "💬 Kontak Admin", "/start", "/menu"
        }:
            _auto_prop_set_pending(chat_id, False)
            if menu_choice.lower() in {"/batal", "batal"}:
                update.user_id = user.id
                update.status = "completed"
                update.completed_at = _utc_now()
                db.commit()
                await _send_message(
                    chat_id,
                    "Pengajuan automasi dibatalkan.",
                    reply_markup=_workspace_menu_markup(),
                )
                return {"ok": True, "automation_proposal_cancelled": True}
        else:
            update.user_id = user.id
            update.status = "completed"
            update.completed_at = _utc_now()
            db.commit()
            await _preview_refined_automation_proposal(chat_id, user, menu_choice)
            return {"ok": True, "automation_proposal_preview": True}

    if (
        command in {"/automation", "/automation_run", "/automation_history"}
        or menu_choice == "⚙️ Automasi Saya"
    ):
        automation_command = (
            command
            if command in {
                "/automation",
                "/automation_run",
                "/automation_history",
            }
            else "⚙️ automation"
        )
        return await _handle_automation_command(
            text=text,
            command=automation_command,
            db=db,
            user=user,
            chat_id=chat_id,
            update=update,
        )

    if command in {"/kontak_admin", "/hubungi_kami"} or (menu_choice or "").strip().lower() in {"💬 kontak admin", "✈️ kontak admin", "kontak admin", "[kontak admin]", "📞 kontak admin", "hubungi kami", "✈️ hubungi kami"}:
        update.user_id = user.id
        update.status = "completed"
        update.completed_at = _utc_now()
        db.commit()
        await _activate_qa_support_prompt(chat_id)
        return {"ok": True, "workspace_section": "contact_admin"}

    if command == "/menu":
        update.user_id = user.id
        update.status = "completed"
        update.completed_at = _utc_now()
        db.commit()
        await _send_workspace_menu(chat_id)
        return {"ok": True, "menu": True}

    if menu_choice == "💬 Chat AI":
        update.user_id = user.id
        update.status = "completed"
        update.completed_at = _utc_now()
        db.commit()
        await _send_message(
            chat_id,
            "Mode Chat AI aktif. Silakan kirim pertanyaan atau instruksi Anda.\n"
            "Gunakan perintah /start untuk kembali ke navigasi layanan.",
            reply_markup=_workspace_menu_markup(),
        )
        return {"ok": True, "chat_ready": True}

    if menu_choice == "📚 Riwayat Chat" or text.strip().split()[0].lower().split("@")[0] in {"/riwayat", "/history"}:
        from app.services.multimodal_sync_service import build_unified_conversations_payload

        update.user_id = user.id
        update.status = "completed"
        update.completed_at = _utc_now()
        db.commit()

        hist_html, kb_markup = build_unified_conversations_payload(
            db=db,
            user_id=str(user.id),
            active_conv_id=link.conversation_id,
            bot_username=OMAI_TELEGRAM_BOT_USERNAME,
            limit=5,
            page=1,
        )
        await _send_raw_telegram_method(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": hist_html,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
                "reply_markup": kb_markup,
            },
        )
        return {"ok": True, "history_list": True}

    if menu_choice == "🪙 Token & TopUp":
        update.user_id = user.id
        update.status = "completed"
        update.completed_at = _utc_now()
        db.commit()
        display_name = (getattr(user, "full_name", None) or "").strip() or user.email.split("@")[0]
        last_chat_tokens = 0
        try:
            res_order = getattr(TokenReservationResult, "created_at", None) or getattr(TokenReservationResult, "updated_at", None) or getattr(TokenReservationResult, "reservation_id", None)
            q_res = db.query(TokenReservationResult).filter(TokenReservationResult.user_id == user.id, TokenReservationResult.total_tokens.isnot(None))
            if res_order is not None:
                q_res = q_res.order_by(res_order.desc())
            last_res = q_res.first()
            if last_res is not None:
                last_chat_tokens = int(last_res.total_tokens or 0)
        except Exception:
            last_chat_tokens = 0
        if last_chat_tokens == 0:
            try:
                usg_order = getattr(TokenUsage, "created_at", None) or getattr(TokenUsage, "id", None)
                q_usg = db.query(TokenUsage).filter(TokenUsage.user_id == user.id)
                if usg_order is not None:
                    q_usg = q_usg.order_by(usg_order.desc())
                last_usg = q_usg.first()
                if last_usg is not None:
                    last_chat_tokens = int(last_usg.total_tokens or 0)
            except Exception:
                pass
        last_tok_str = f"{last_chat_tokens:,}".replace(",", ".")
        if user.role == "admin":
            lines = [
                "🪙 INFO AKUN & KUOTA",
                f"👤 {display_name} ({user.email})",
                f"💬 Token Chat Terakhir: {last_tok_str}",
                "♾️ Kuota: Tanpa batas",
            ]
        else:
            dl, du = daily_token_usage(db, user)
            dr = max(0, dl - du) if dl is not None else None
            w = db.query(TokenWallet).filter(TokenWallet.user_id == user.id).first()
            bal = int(w.topup_balance or 0) if w else 0
            b_txt = f"-{abs(bal):,} (Utang)".replace(",", ".") if bal < 0 else f"{bal:,}".replace(",", ".")
            h_txt = f"{dr:,} / {dl:,}".replace(",", ".") if dl is not None else "Tanpa batas"
            pi = build_user_info(db, user)
            has_active_pkg = bool(pi.package_code) and (pi.package_is_default is False)
            pc = (pi.package_code or "").lower() if has_active_pkg else ""
            pl = db.query(SubscriptionPlan).filter(SubscriptionPlan.code == pc).first() if pc else None
            if has_active_pkg and pl is not None:
                ic = {"starter":"🎓","basic":"🎓","regular":"⚡","pro":"⚡","professional":"🏆","premium":"🏆","business":"👑"}.get(pc,"🎓")
                dy = f"{pi.package_days_remaining} hari tersisa" if pi.package_days_remaining is not None else "Aktif"
                pkg_title = pl.name or pi.package_name or pc.title()
                pkg_line = f"{ic} Paket {pkg_title} / {dy}"
                pt = f"{int(pl.token_amount or 0):,}".replace(",", ".")
                mem_lim = int(getattr(pl, "memory_limit", 0) or 0)
                rag_lim = int(getattr(pl, "max_rag_files", 0) or 0)
                up_mb = int(getattr(pl, "max_upload_mb", 0) or 0)
                auto_lim = int(getattr(pl, "max_automations", 0) or 0)
            else:
                pkg_line = "🆓 Belum Ada Paket Aktif (Belum Top Up)"
                pt = "0"
                mem_lim = 0
                rag_lim = 0
                up_mb = 0
                auto_lim = 0
            lines = [
                "🪙 INFO AKUN & KUOTA",
                f"👤 {display_name} ({user.email})",
                pkg_line,
                f"💬 Token Chat Terakhir: {last_tok_str}",
                f"💰 Saldo Token: {b_txt} / {pt}",
                f"📊 Sisa Harian: {h_txt}",
                f"📦 Kuota Paket: {mem_lim} memori · {rag_lim} dok RAG (maks. {up_mb} MB) · {auto_lim} automasi",
                "",
                "💡 Top Up & rincian paket tersedia di web app. Klik https://onemaster.ai.id",
            ]
        await _send_message(
            chat_id,
            "\n".join(lines),
            reply_markup=_workspace_menu_markup(),
        )
        return {"ok": True, "workspace_section": "token_topup"}

    if menu_choice == "👤 Profil & Bantuan":
        update.user_id = user.id
        update.status = "completed"
        update.completed_at = _utc_now()
        db.commit()

        profile = build_user_info(db, user)

        status_labels = {
            "active": "Aktif",
            "pending": "Menunggu persetujuan Admin",
            "rejected": "Ditolak",
        }
        role_labels = {
            "admin": "Administrator",
            "user": "Pengguna",
        }

        joined_at = (
            user.created_at.strftime("%d-%m-%Y")
            if user.created_at else "-"
        )

        lines = [
            "👤 PROFIL AKUN ONE MASTER AI",
            "",
            f"Nama: {profile.full_name or '-'}",
            f"Email: {profile.email or '-'}",
            f"Profesi: {profile.profession or '-'}",
            f"Organisasi: {profile.organization or '-'}",
            f"Status akun: {status_labels.get(profile.status, profile.status)}",
            f"Peran: {role_labels.get(profile.role, profile.role)}",
            f"Bergabung sejak: {joined_at}",
            "",
            "📦 INFORMASI PAKET",
            f"Paket: {profile.package_name or 'Belum Berlangganan'}",
        ]

        if profile.package_is_default:
            lines.append("Jenis paket: Belum berlangganan (kuota 0 — silakan Top Up)")
        else:
            lines.append("Jenis paket: Langganan aktif")

        if profile.package_expires_at:
            exp_clean = str(profile.package_expires_at).replace("T", " ").split(".")[0].split("+")[0].rstrip("Z").strip()
            lines.append(f"Masa berlaku sampai: {exp_clean}")

        if profile.package_days_remaining is not None:
            lines.append(
                f"Sisa masa berlaku: {profile.package_days_remaining} hari"
            )

        wallet = db.query(TokenWallet).filter(TokenWallet.user_id == user.id).first()
        active_tokens = int(wallet.topup_balance or 0) if wallet else 0
        active_tokens_fmt = (
            f"-{abs(active_tokens):,} (Utang)".replace(",", ".")
            if active_tokens < 0
            else f"{active_tokens:,}".replace(",", ".")
        )
        lines.append(f"Sisa Token Aktif : {active_tokens_fmt}")

        if link.telegram_username:
            lines.extend([
                "",
                "Telegram: @" + link.telegram_username.lstrip("@"),
            ])

        lines.extend([
            "",
            "📖 PANDUAN PENGGUNAAN",
            "",
            "🧭 WORKSPACE (PIN RAG, PERSONA & SYNC)",
            "Kelola konteks dokumen tersemat (Pin RAG), persona/memori, serta sinkronisasi Web & Telegram.",
            "Di Web App (https://onemaster.ai.id), tersedia juga input suara ke teks (📝 Suara) dan pemantauan batas kuota automasi.",
            "",
            "📚 RIWAYAT CHAT & 💡 PROMPT",
            "Buka Riwayat Chat untuk melanjutkan percakapan terpadu Web & Telegram, atau gunakan 💡 Prompt untuk contoh prompt sesuai profesi & automasi.",
            "",
            "📁 FILE SAYA & DOKUMEN",
            "Kelola berkas/audio pribadi di File Saya serta susun/ekspor dokumen sesuai fitur yang aktif pada akun Anda.",
            "",
            "⚙️ AUTOMASI SAYA & ➕ BUAT AUTOMASI",
            "Jalankan workflow di Automasi Saya atau ajukan workflow baru lewat Buat Automasi.",
            "• Blueprint 1-Klik: gratis (0 token).",
            "• Pengajuan kustom: reservasi 1.000 token (refund 100% jika ditolak Admin atau gagal dry-run).",
            "• Eksekusi manual/terjadwal: memotong token aktual LLM atau flat 50 token, dan otomatis menjeda jadwal jika kuota/saldo habis.",
            "",
            "🪙 TOKEN & TOP UP",
            "Cek token chat terakhir, saldo token aktif, dan sisa batas harian melalui Token & TopUp.",
            "Pengajuan Top Up dilakukan melalui:",
            "https://onemaster.ai.id/topup",
            "",
            "💬 KONTAK ADMIN",
            "Gunakan tombol 💬 Kontak Admin untuk menghubungi Admin atau menyampaikan kendala layanan OM.AI.",
            "",
            "🔐 KEAMANAN AKUN",
            "Jangan membagikan kata sandi, kode pengaitan akun, atau informasi akses kepada orang lain.",
            "Data profil, workspace, dan file di bot ini mengikuti akun OM.AI yang tertaut.",
            "",
            "Jika mengalami kendala, simpan pesan kesalahan dan sampaikan kepada Admin melalui tombol 💬 Kontak Admin.",
        ])

        await _send_message(
            chat_id,
            "\n".join(lines),
            reply_markup=_workspace_menu_markup(),
        )
        return {"ok": True, "workspace_section": "profile_help"}

    workspace_placeholders = {
        "📚 Riwayat Chat": "Riwayat Chat sedang disiapkan untuk integrasi Telegram.",
        "📁 File Saya": "Layanan File Saya sedang disiapkan untuk integrasi Telegram.",
        "📄 Buat Dokumen": (
            "📄 BUAT DOKUMEN OM.AI\n\n"
            "Kirim instruksi dokumen yang ingin dibuat. "
            "AI akan menyusun isinya dan mengirimkan file ke Telegram.\n\n"
            "Format default: Word (.docx).\n"
            "Format lain yang didukung: PDF, DOC, TXT, MD, "
            "Excel (XLS/XLSX), PowerPoint (PPT/PPTX), JPG, JPEG, PNG.\n\n"
            "Contoh:\n"
            "• Buatkan laporan kegiatan dalam Word\n"
            "• Buatkan proposal penelitian dalam PDF\n"
            "• Buatkan tabel anggaran dalam Excel\n"
            "• Buatkan presentasi dalam PowerPoint\n\n"
            "Anda juga dapat menuliskan judul dengan format: Judul: Nama Dokumen"
        ),
    }

    if menu_choice == "📁 File Saya":
        update.user_id = user.id
        update.status = "completed"
        update.completed_at = _utc_now()
        db.commit()
        await _send_filesaya_list(chat_id, user.id)
        return {"ok": True, "workspace_section": "files"}

    if text.strip().split()[0].lower().split("@")[0] in {"/chatbaru", "/new"}:
        link.conversation_id = None
        update.user_id = user.id
        update.status = "completed"
        update.completed_at = _utc_now()
        db.commit()
        await _send_message(
            chat_id,
            "🆕 Sesi chat baru dimulai. Kirim teks, Voice Note, atau foto untuk memulai percakapan baru.",
            reply_markup=_workspace_menu_markup(),
        )
        return {"ok": True, "workspace_section": "new_chat_session"}

    if text.strip().split()[0].lower().split("@")[0] == "/sync":
        from app.services.multimodal_sync_service import is_auto_sync_enabled, set_auto_sync_enabled
        parts_sync = text.strip().split(maxsplit=1)
        arg_sync = parts_sync[1].strip().lower() if len(parts_sync) > 1 else ""
        if arg_sync in {"on", "aktif", "1", "true"}:
            set_auto_sync_enabled(str(user.id), True)
            sync_reply = "🔄 Auto-Sync Web ↔ Telegram diaktifkan. Percakapan Web terbaru otomatis tersambung ke Telegram."
        elif arg_sync in {"off", "nonaktif", "0", "false"}:
            set_auto_sync_enabled(str(user.id), False)
            sync_reply = "⏸️ Auto-Sync Web ↔ Telegram dinonaktifkan. Anda tetap dapat berpindah sesi manual via 📚 Riwayat Chat."
        else:
            st_now = "AKTIF" if is_auto_sync_enabled(str(user.id)) else "NONAKTIF"
            sync_reply = (
                f"🔄 SINKRONISASI WEB ↔ TELEGRAM\n\n"
                f"Status Auto-Sync: {st_now}\n"
                "• /sync on — selaraskan otomatis sesi Web & Telegram\n"
                "• /sync off — pisahkan sesi aktif Web & Telegram\n"
                "• /chatbaru — mulai percakapan baru\n"
                "• Buka 📚 Riwayat Chat untuk berpindah antar sesi Web & Telegram."
            )
        update.user_id = user.id
        update.status = "completed"
        update.completed_at = _utc_now()
        db.commit()
        await _send_message(chat_id, sync_reply, reply_markup=_workspace_menu_markup())
        return {"ok": True, "workspace_section": "sync_settings"}

    if text.strip().split()[0].lower().split("@")[0] in {"/paket", "/limits"}:
        from app.services.billing_automation_service import get_user_limits_summary
        lim = get_user_limits_summary(db, user)
        daily_lim_txt = f"{lim['daily_token_limit']:,}" if lim["daily_token_limit"] is not None else "Unlimited"
        period_txt = lim["period_end"][:10] if lim.get("period_end") else "Default"
        paket_msg = (
            "📦 STATUS PAKET & BATAS KUOTA OM.AI\n\n"
            f"Paket Aktif : {lim['plan_name']} (berlaku s.d. {period_txt})\n"
            f"Kuota Harian WIT : {lim['daily_token_used']:,} / {daily_lim_txt} token\n"
            f"Saldo Top Up : {lim['topup_balance']:,} token\n\n"
            "⚙️ Batas Automasi (n8n):\n"
            f"• Automasi Aktif : {lim['automations_used']} / {lim['automations_limit']}\n"
            f"• Jadwal Otomatis : {lim['schedules_used']} / {lim['schedules_limit']}\n"
            f"• Eksekusi 1 Jam Terakhir : {lim['hourly_runs_used']} / {lim['hourly_runs_limit']}\n\n"
            "Gunakan menu 🪙 Token & TopUp untuk memperbesar kuota & batas paket."
        )
        update.user_id = user.id
        update.status = "completed"
        update.completed_at = _utc_now()
        db.commit()
        await _send_message(chat_id, paket_msg, reply_markup=_workspace_menu_markup())
        return {"ok": True, "workspace_section": "billing_limits"}

    if text.strip().split()[0].lower().split("@")[0] == "/monitor":
        is_adm = str(getattr(user, "role", "") or "").lower() in {"admin", "superadmin"}
        update.user_id = user.id
        update.status = "completed"
        update.completed_at = _utc_now()
        db.commit()
        if not is_adm:
            await _send_message(chat_id, "Perintah /monitor hanya tersedia untuk Administrator.", reply_markup=_workspace_menu_markup())
            return {"ok": True, "workspace_section": "admin_monitor_denied"}
        from app.services.billing_automation_service import build_admin_monitoring_overview
        ov = build_admin_monitoring_overview(db)
        llm_s = ov["llm"]
        auto_s = ov["automation"]
        bill_s = ov["billing"]
        err_lines = []
        for idx_e, e in enumerate(auto_s["recent_errors"][:5], start=1):
            err_lines.append(f"{idx_e}. {e['workflow_name']} ({e['status']}): {e['error_message'][:90]}")
        err_block = "\n".join(err_lines) if err_lines else "Tidak ada error automasi terbaru."
        mon_msg = (
            f"📊 MONITORING ADMIN OM.AI ({ov['generated_at_wit']})\n\n"
            "🤖 LLM & Token:\n"
            f"• Token 24 Jam : {llm_s['tokens_24h']:,}\n"
            f"• Token 7 Hari : {llm_s['tokens_7d']:,} (Automasi: {llm_s['automation_tokens_7d']:,})\n\n"
            "⚙️ Kesehatan Automasi (n8n):\n"
            f"• Workflow Aktif : {auto_s['active_workflows']} / {auto_s['total_workflows']} | Jadwal: {auto_s['active_schedules']}\n"
            f"• Eksekusi 24 Jam : {auto_s['executions_24h_success']}/{auto_s['executions_24h_total']} sukses ({auto_s['success_rate_24h_pct']}%)\n"
            f"• Eksekusi 7 Hari : {auto_s['executions_7d_success']}/{auto_s['executions_7d_total']} sukses ({auto_s['success_rate_7d_pct']}%)\n"
            f"• Rata-rata Durasi : {auto_s['avg_duration_ms_7d']} ms\n\n"
            "💳 Billing & Pelanggan:\n"
            f"• Total User : {bill_s['total_users']} | Subscriber Aktif: {bill_s['active_subscribers']}\n"
            f"• Top Up Pending : {bill_s['pending_topup_requests']}\n"
            f"• Top Up 30 Hari : {bill_s['approved_topups_30d_count']} trx (Rp {bill_s['approved_topups_30d_idr']:,})\n\n"
            f"⚠️ Log Error n8n Terbaru:\n{err_block}"
        )
        await _send_message(chat_id, mon_msg, reply_markup=_workspace_menu_markup())
        return {"ok": True, "workspace_section": "admin_monitor"}

    if text.strip().startswith(("/persona", "/ingat", "/memori", "/memory", "/rag")):
        from app.services.knowledge_rag_service import handle_knowledge_persona_command
        kb_res = handle_knowledge_persona_command(str(user.id), text.strip())
        if kb_res is not None:
            update.user_id = user.id
            update.status = "completed"
            update.completed_at = _utc_now()
            db.commit()
            await _send_message(chat_id, kb_res["answer"], reply_markup=_workspace_menu_markup())
            return {"ok": True, "workspace_section": "knowledge_persona"}

    if await _handle_filesaya_command(text, db, user, chat_id, update):
        return {"ok": True, "workspace_section": "files"}

    if await _try_dispatch_webchat_command_for_telegram(text, db, user, link, chat_id, update):
        return {"ok": True, "workspace_section": "webchat_command"}

    if menu_choice in workspace_placeholders:
        update.user_id = user.id
        update.status = "completed"
        update.completed_at = _utc_now()
        db.commit()
        await _send_message(
            chat_id,
            workspace_placeholders[menu_choice],
            reply_markup=_workspace_menu_markup(),
        )
        return {"ok": True, "workspace_section": "coming_soon"}

    if len(text.strip()) > 8000:
        update.status = "completed"
        update.error_code = "telegram_message_too_long"
        update.completed_at = _utc_now()
        db.commit()
        await _send_message(
            chat_id,
            "Pesan terlalu panjang. Batas pesan untuk satu permintaan adalah 8.000 karakter.",
        )
        return {"ok": True, "processed": False, "reason": "message_too_long"}

    update.user_id = user.id

    from app.services.web_chat_commands import _detect_document_request

    document_request = _detect_document_request(text.strip())
    if document_request is None and link.conversation_id and _REEXPORT_NO_EXT_RE.match(text.strip()):
        u_cls = type(update)
        last_u = db.query(u_cls).filter(u_cls.user_id == user.id, u_cls.document_format.isnot(None)).order_by(u_cls.created_at.desc()).first()
        fmt = (last_u.document_format or "").strip().lower() if last_u else "pdf"
        document_request = (fmt or "pdf", "")
    if document_request is not None:
        document_format, document_title = document_request
        update.document_format = document_format
        update.document_title = document_title
        update.generated_file_id = hashlib.sha256(
            f"{user.id}:{update.update_id}".encode("utf-8")
        ).hexdigest()[:12]
        update.document_delivery_status = "pending"

    db.commit()

    reply_to_msg = (
        message.get("reply_to_message")
        if isinstance(message.get("reply_to_message"), dict)
        else None
    )
    replied_text_raw = (
        str(reply_to_msg.get("text") or reply_to_msg.get("caption") or "").strip()
        if reply_to_msg
        else ""
    )
    replied_has_media = bool(
        reply_to_msg and (
            reply_to_msg.get("document")
            or reply_to_msg.get("photo")
            or reply_to_msg.get("audio")
            or reply_to_msg.get("voice")
        )
    )

    # Penjaga pasca gagal unggah: hindari review/ekspor diam-diam ke riwayat lama.
    if not reply_to_msg:
        u_cls_prev = type(update)
        prev_update = (
            db.query(u_cls_prev)
            .filter(
                u_cls_prev.user_id == user.id,
                u_cls_prev.id != update.id,
            )
            .order_by(u_cls_prev.created_at.desc(), u_cls_prev.update_id.desc())
            .first()
        )
        prev_err = str(getattr(prev_update, "error_code", "") or "") if prev_update else ""
        prev_created = getattr(prev_update, "created_at", None) if prev_update else None
        is_recent_reject = bool(
            prev_err in {
                "file_upload_rejected",
                "file_upload_uncertain",
                "blocked_after_rejected_upload",
            }
            and prev_created is not None
            and (_utc_now() - prev_created).total_seconds() <= 7200
        )
        txt_lower = text.strip().lower()
        explicit_old_ref = bool(
            re.search(
                r"\b(?:jawaban|pesan|chat|percakapan|hasil\s+ocr|ekstraksi)\s+(?:sebelumnya|lama|di\s*atas|diatas)\b",
                txt_lower,
            )
        )
        asks_doc_or_export = bool(
            document_request is not None
            or _is_pure_export_command(text.strip())
            or _is_telegram_pure_export(text.strip())
            or re.search(
                r"\b(?:review|reviu|analisis|analisa|periksa|evaluasi|telaah|koreksi|ringkas|rangkum|audit|file\s+ini|dokumen\s+ini|naskah\s+ini|skripsi\s+ini|proposal\s+ini)\b",
                txt_lower,
            )
        )
        if is_recent_reject and asks_doc_or_export and not explicit_old_ref:
            update.status = "completed"
            update.error_code = "blocked_after_rejected_upload"
            update.document_format = None
            update.document_title = None
            update.generated_file_id = None
            update.document_delivery_status = "not_required"
            update.completed_at = _utc_now()
            db.commit()
            await _send_message(
                chat_id,
                "⚠️ Unggahan file terakhir Anda sebelumnya gagal/ditolak sehingga tidak ada dokumen baru yang dapat direview atau diekspor.\n\n"
                "Silakan kirim ulang file yang ingin diproses (pastikan ukuran sesuai batas paket Anda). "
                "Jika memang ingin mengekspor hasil chat sebelumnya, balas (reply) langsung pesan tersebut atau tulis 'jadikan jawaban sebelumnya pdf'.",
            )
            return {"ok": True, "blocked_after_rejected_upload": True}

    # Jalur Direct Export: jika user hanya meminta ekspor jawaban terakhir (atau pesan yang di-reply)
    # ke file tanpa instruksi ubah isi, render langsung tanpa memanggil LLM (0 token, instan).
    if (
        document_request is not None
        and (_is_pure_export_command(text.strip()) or _is_telegram_pure_export(text.strip()))
        and link.conversation_id
    ):
        from app.services.doc_reference_markers import strip_doc_ref_markers

        u_cls = type(update)
        source_body, source_title = None, None

        def _norm_alnum(val: str) -> str:
            return re.sub(r"[^a-z0-9]+", " ", str(val or "").lower()).strip()

        recent_docs = (
            db.query(u_cls)
            .join(Message, u_cls.assistant_message_id == Message.id)
            .filter(
                u_cls.user_id == user.id,
                u_cls.id != update.id,
                u_cls.document_content.isnot(None),
                u_cls.document_delivery_status == "sent",
                Message.conversation_id == link.conversation_id,
            )
            .order_by(u_cls.created_at.desc())
            .limit(40)
            .all()
        )
        msgs = (
            db.query(Message)
            .filter(Message.conversation_id == link.conversation_id, Message.role == "assistant")
            .order_by(Message.created_at.desc())
            .limit(25)
            .all()
        )

        # 0. Cek apakah user me-reply preview file (ID: xxx) atau baru saja menekan [ Buka ] di File Saya
        target_fid = ""
        if replied_text_raw:
            m_fid = re.search(r"\bID:\s*([a-f0-9]{8,32})\b", replied_text_raw, flags=re.IGNORECASE)
            if m_fid:
                target_fid = m_fid.group(1).lower().strip()
        is_explicit_reexport = bool(re.search(
            r"\b(?:ulang|revisi|perbaiki|rapikan|ganti\s+template|ubah\s+template|file\s+(?:tadi|lama|sebelumnya)|dokumen\s+(?:tadi|lama|sebelumnya))\b",
            str(text or ""),
            flags=re.IGNORECASE,
        ))
        if is_explicit_reexport and not target_fid and not replied_text_raw and not (isinstance(reply_to_msg, dict) and reply_to_msg.get("document")):
            target_fid = _get_recent_opened_file(user.id)

        if target_fid:
            matched_by_id = next(
                (d for d in recent_docs if str(getattr(d, "generated_file_id", "") or "").lower().strip() == target_fid and _is_valid_export_source_text(d.document_content or "")),
                None,
            )
            if matched_by_id is None:
                matched_by_id = (
                    db.query(u_cls)
                    .filter(
                        u_cls.user_id == user.id,
                        u_cls.generated_file_id == target_fid,
                        u_cls.document_content.isnot(None),
                    )
                    .order_by(u_cls.created_at.desc())
                    .first()
                )
            if matched_by_id is not None and _is_valid_export_source_text(matched_by_id.document_content or ""):
                source_body = matched_by_id.document_content.strip()
                source_title = (matched_by_id.document_title or "").strip() or None
            else:
                try:
                    from app.services.telegram_workspace_service import GENERATED_DIR, UPLOAD_DIR
                    for base_dir in (GENERATED_DIR, UPLOAD_DIR):
                        u_dir = base_dir / str(user.id)
                        pdf_f = u_dir / f"{target_fid}.pdf"
                        ext_f = u_dir / f"{target_fid}.extract.txt"
                        nam_f = u_dir / f"{target_fid}.name.txt"
                        if nam_f.is_file():
                            raw_nam = nam_f.read_text(encoding="utf-8", errors="ignore").strip()
                            if raw_nam:
                                source_title = raw_nam.rsplit(".", 1)[0] if "." in raw_nam else raw_nam
                        if pdf_f.is_file():
                            pdf_md = _extract_markdown_from_pdf(pdf_f, source_title or "")
                            if _is_valid_export_source_text(pdf_md):
                                source_body = pdf_md
                                break
                        if ext_f.is_file():
                            raw_ext = ext_f.read_text(encoding="utf-8", errors="ignore").strip()
                            if _is_valid_export_source_text(raw_ext):
                                source_body = _reconstruct_markdown_from_extracted_pdf(raw_ext, source_title or "")
                                break
                except Exception:
                    pass

        # 1. Jika user me-reply file dokumen atau pesan "File terkirim:", cocokkan ke dokumen tersebut.
        replied_doc_stem = ""
        replied_doc_ext = ""
        replied_doc_obj = reply_to_msg.get("document") if isinstance(reply_to_msg, dict) else None
        if isinstance(replied_doc_obj, dict) and replied_doc_obj.get("file_name"):
            fname = str(replied_doc_obj.get("file_name") or "").strip()
            if "." in fname:
                replied_doc_stem, replied_doc_ext = fname.rsplit(".", 1)
                replied_doc_ext = replied_doc_ext.lower().strip()
            else:
                replied_doc_stem = fname
        elif replied_text_raw:
            m_sent = re.search(r"File terkirim:\s*(.+?)\s*\(\.([a-z0-9]+)\)", replied_text_raw, flags=re.IGNORECASE)
            if m_sent:
                replied_doc_stem = m_sent.group(1).strip()
                replied_doc_ext = m_sent.group(2).lower().strip()

        if replied_doc_stem:
            norm_target = _norm_alnum(replied_doc_stem)
            matched_doc = None
            if norm_target:
                for d in recent_docs:
                    if not _is_valid_export_source_text(d.document_content or ""):
                        continue
                    norm_title = _norm_alnum(d.document_title or "")
                    if not norm_title:
                        continue
                    prefix_len = min(24, len(norm_target), len(norm_title))
                    if (
                        norm_title == norm_target
                        or (prefix_len >= 6 and (norm_title.startswith(norm_target[:prefix_len]) or norm_target.startswith(norm_title[:prefix_len])))
                        or (len(norm_target) >= 6 and (norm_target in norm_title or norm_title in norm_target))
                    ):
                        matched_doc = d
                        break
            if matched_doc is not None:
                source_body = matched_doc.document_content.strip()
                source_title = (matched_doc.document_title or "").strip() or None
                _norm_cmd = _normalize_export_typos(text).lower()
                _has_explicit_fmt = bool(re.search(
                    r"\b(pdf|docx|word|doc|xlsx|excel|xls|pptx|powerpoint|power\s*point|ppt|markdown|md|txt|text|jpeg|jpg|png)\b",
                    _norm_cmd,
                ))
                if not _has_explicit_fmt:
                    _target_fmt = replied_doc_ext or (matched_doc.document_format or "").lower().strip()
                    if _target_fmt in {"pdf", "docx", "doc", "xlsx", "xls", "pptx", "ppt", "md", "txt", "jpeg", "jpg", "png"}:
                        update.document_format = _target_fmt

        # 2. Jika user me-reply pesan teks jawaban AI, cari versi Markdown lengkapnya di DB.
        if source_body is None and replied_text_raw and _is_valid_export_source_text(replied_text_raw):
            norm_rep = _norm_alnum(replied_text_raw[:180])
            matched_msg = None
            if len(norm_rep) >= 24:
                for m in msgs:
                    c_raw = (m.content or "").strip()
                    if not _is_valid_export_source_text(c_raw):
                        continue
                    if norm_rep[:80] in _norm_alnum(c_raw):
                        matched_msg = m
                        break
            source_body = (
                strip_doc_ref_markers(matched_msg.content or "").strip()
                if matched_msg is not None
                else strip_doc_ref_markers(replied_text_raw).strip()
            )

        # 3. Jika tanpa reply, pilih yang lebih baru antara jawaban AI terakhir dan dokumen terakhir.
        if source_body is None:
            last_doc = next((d for d in recent_docs if _is_valid_export_source_text(d.document_content or "")), None)
            last_msg = next((m for m in msgs if _is_valid_export_source_text(m.content or "")), None)
            has_doc = bool(last_doc and _is_valid_export_source_text(last_doc.document_content or ""))
            use_newer_msg = False
            if has_doc and last_msg:
                same_turn = getattr(last_doc, "assistant_message_id", None) == getattr(last_msg, "id", None)
                m_txt = (last_msg.content or "").strip()
                d_txt = (last_doc.document_content or "").strip()
                m_low = m_txt.lower()
                is_cover_note = (
                    any(k in m_low for k in ("sudah saya susun dalam format", "silakan diunduh", "sudah saya buat ulang", "siap anda unduh"))
                    and len(d_txt) > len(m_txt) * 2
                )
                m_ts, d_ts = getattr(last_msg, "created_at", None), getattr(last_doc, "created_at", None)
                delta_s = (m_ts - d_ts).total_seconds() if (m_ts and d_ts) else 0
                if not same_turn and not is_cover_note and delta_s > 0:
                    use_newer_msg = True
            if use_newer_msg:
                source_body = strip_doc_ref_markers(last_msg.content or "").strip()
            elif has_doc:
                source_body = last_doc.document_content.strip()
                source_title = (last_doc.document_title or "").strip() or None
            elif last_msg:
                source_body = strip_doc_ref_markers(last_msg.content or "").strip()
        if source_body is None:
            fb = (
                db.query(Message)
                .filter(
                    Message.conversation_id == link.conversation_id,
                    Message.role == "assistant",
                )
                .order_by(Message.created_at.desc())
                .limit(12)
                .all()
            )
            _fb_pick = _pick_substantive_fallback(
                [type("_M", (), {"content": strip_doc_ref_markers(m.content or "")})() for m in fb]
            )
            source_body = strip_doc_ref_markers(_fb_pick or "").strip() or None
        if source_body is not None:
            prev_tpl = None
            m_prev_tpl = re.search(r"Template:\s*([A-Za-z0-9 _-]+?)(?:\s*[•|]|\s+\d{2}/|$)", source_body)
            if m_prev_tpl:
                prev_tpl = m_prev_tpl.group(1).strip()
            if "Dihasilkan oleh ONE MASTER AI" in source_body or re.search(r"^Halaman\s+\d+\s*$", source_body, flags=re.M):
                source_body = _reconstruct_markdown_from_extracted_pdf(source_body, source_title or update.document_title or "")
            try:
                from app.services.template_registry import detect_template_from_prompt, resolve_template
                req_tpl = detect_template_from_prompt(text)
                if req_tpl:
                    source_body = f"<!-- template: {req_tpl} -->\n" + source_body
                elif prev_tpl and not re.match(r"^\s*<!--\s*template\s*:", source_body, flags=re.I):
                    new_tpl_obj, _ = resolve_template(source_title or update.document_title or "", source_body, avoid_template=prev_tpl)
                    source_body = f"<!-- template: {new_tpl_obj['id']} -->\n" + source_body
            except Exception:
                pass
            try:
                from app.services.document_title_helper import extract_explicit_filename_or_title as _tg_explicit_fn
                from app.services.print_layout_service import _strip_chat_chrome as _tg_strip_chrome
                clean_export_body = _tg_strip_chrome(source_body)
                update.document_content = clean_export_body
                base_title = source_title or update.document_title
                _tg_is_surat = bool(re.search(r"\b(surat|nota\s+dinas)\b", f"{base_title or ''}\n{(source_body or '')[:600]}", flags=re.IGNORECASE))
                _tg_has_explicit = bool(_tg_explicit_fn(text or ""))
                update.document_title = resolve_document_title(base_title, source_body, conversation_id=link.conversation_id, db=db, pure_export_checker=_is_pure_export_command, conv_model=globals().get("Conversation"), prefer_content=not (_tg_is_surat or _tg_has_explicit))
                create_user_document(
                    db=db,
                    user=user,
                    title=update.document_title,
                    body_text=clean_export_body,
                    file_format=update.document_format,
                    file_id=update.generated_file_id,
                )
                update.document_delivery_status = "sending"
                db.commit()

                document_sent = await send_generated_document(
                    chat_id=chat_id,
                    user_id=user.id,
                    file_id=update.generated_file_id,
                    file_format=update.document_format,
                    title=update.document_title,
                )
                if document_sent is None:
                    update.document_delivery_status = "sending"
                    update.status = "needs_review"
                    update.error_code = "direct_export_delivery_uncertain"
                    update.completed_at = None
                    db.commit()
                    await _send_message(
                        chat_id,
                        "⚠️ Dokumen sudah dibuat, tetapi konfirmasi pengiriman dari "
                        "Telegram belum pasti. Jangan kirim ulang permintaan yang sama; "
                        "periksa File Saya atau tunggu pemulihan otomatis.",
                    )
                    return {
                        "ok": True,
                        "processed": True,
                        "mode": "direct_export_uncertain",
                        "status": "needs_review",
                    }

                if document_sent:
                    update.document_delivery_status = "sent"
                    update.response_sent_at = _utc_now()
                    update.status = "completed"
                    update.error_code = None
                    update.completed_at = _utc_now()
                    db.commit()
                    return {"ok": True, "processed": True, "mode": "direct_export"}

                print("[telegram] Direct Export gagal kirim dokumen, fallback ke _chat_impl.", flush=True)
                update.document_delivery_status = "pending"
                db.commit()
            except Exception as exc:
                print(f"[telegram] Direct Export error: {type(exc).__name__}: {exc}", flush=True)
                update.document_delivery_status = "pending"
                db.commit()

    effective_message = text.strip()
    base_doc_to_merge: str | None = None
    if document_request is not None and not uploaded_media_file_id and not _is_telegram_pure_export(effective_message):
        from app.services.document_context_budget import fit_document_text_to_budget

        _doc_noun = r"(?:dokumen|file|berkas|word|docx|pdf|makalah|laporan|proposal|skripsi|naskah|draft|draf|jawaban|chat|bab|subbab|bagian)"
        _doc_ref_word = r"(?:di\s*atas|tadi|sebelumnya|tersebut|itu|yang\s+sama|terakhir|barusan)"
        _new_doc_request = bool(re.search(
            rf"\b{_doc_noun}\s+baru\b|\b(?:buat(?:kan)?|bikin(?:kan)?|susun(?:kan)?)\s+(?:ulang\s+)?(?:dari\s+awal|baru)\b",
            effective_message,
            flags=re.IGNORECASE,
        ))
        is_doc_revision = (not _new_doc_request) and bool(
            re.search(
                rf"\b{_doc_noun}\b.{{0,40}}\b{_doc_ref_word}\b|\b{_doc_ref_word}\b.{{0,30}}\b{_doc_noun}\b|"
                rf"\b(?:revisi|revisikan|perbaiki|diperbaiki|lengkapi|dilengkapi|perbarui|update|koreksi|ubah)\b.{{0,30}}\b{_doc_noun}\b|"
                rf"\b(?:tambah(?:kan)?|tambahkan|sisip(?:kan)?|sertakan|masukkan)\b.{{0,40}}\b(?:dokumen|file|berkas|naskah|makalah|laporan|proposal|skripsi|surat)\b(?!\s+baru)",
                effective_message,
                flags=re.IGNORECASE,
            )
        )
        if is_doc_revision:
            update_cls = type(update)
            prev_doc = None
            # Hanya dokumen dari percakapan aktif (tanpa fallback lintas percakapan).
            if link.conversation_id:
                prev_doc = (
                    db.query(update_cls)
                    .join(Message, update_cls.assistant_message_id == Message.id)
                    .filter(
                        update_cls.user_id == user.id,
                        update_cls.id != update.id,
                        update_cls.document_content.isnot(None),
                        Message.conversation_id == link.conversation_id,
                    )
                    .order_by(update_cls.created_at.desc())
                    .first()
                )
            if prev_doc and (prev_doc.document_content or "").strip():
                if not locals().get("explicit_title") and (prev_doc.document_title or "").strip():
                    update.document_title = prev_doc.document_title.strip()
                    db.commit()
                prev_body = prev_doc.document_content.strip()
                is_additive = bool(re.search(
                    r"\b(tambah(?:kan)?|tambahkan|sisip(?:kan)?|lengkapi|sertakan|masukkan)\b",
                    effective_message,
                    flags=re.IGNORECASE,
                ))
                if is_additive:
                    base_doc_to_merge = prev_body
                    headings = [ln.strip() for ln in prev_body.splitlines() if ln.strip().startswith("#")][:30]
                    headings_txt = "\n".join(headings) if headings else "(Struktur dokumen standar)"
                    _add_ctx = fit_document_text_to_budget(prev_body, 12000)
                    effective_message = (
                        f"[KONTEKS DOKUMEN SEBELUMNYA]\nJudul: {update.document_title}\n"
                        f"Struktur Bab:\n{headings_txt}\n\n"
                        f"Cuplikan Konteks:\n{_add_ctx}\n\n"
                        f"[INSTRUKSI PENAMBAHAN BAGIAN BARU]\n{effective_message}\n\n"
                        f"ATURAN PENTING: JANGAN menulis ulang isi dokumen lama. "
                        f"Di dalam <<<DOCUMENT_CONTENT>>>, tulis HANYA subbab/bagian baru yang diminta "
                        f"(lengkap dengan narasi singkat dan blok kode ```mermaid\nerDiagram\n...``` jika diminta) "
                        f"agar langsung disisipkan ke dokumen utama."
                    )
                else:
                    _rev_doc_text = fit_document_text_to_budget(prev_body, 60000)
                    effective_message = (
                        f"[DOKUMEN SEBELUMNYA YANG HARUS DIREVISI]\n"
                        f"{_rev_doc_text}\n\n"
                        f"[INSTRUKSI REVISI PENGGUNA]\n{effective_message}"
                    )

    replied_file_id, replied_file_name = _resolve_replied_telegram_file_id(
        str(user.id),
        reply_to_msg,
    )
    # Jika user me-reply file/foto Telegram yang belum tersimpan di Workspace, impor otomatis
    if reply_to_msg and replied_has_media and not replied_file_id:
        try:
            rep_doc = reply_to_msg.get("document")
            if isinstance(rep_doc, dict) and rep_doc.get("file_id"):
                await upload_telegram_document(db, user, rep_doc)
            elif isinstance(reply_to_msg.get("photo"), list) and reply_to_msg["photo"]:
                valid_rp = [p for p in reply_to_msg["photo"] if isinstance(p, dict) and p.get("file_id")]
                if valid_rp:
                    lg_rp = max(
                        valid_rp,
                        key=lambda item: (
                            int(item.get("file_size") or 0),
                            int(item.get("width") or 0) * int(item.get("height") or 0),
                        ),
                    )
                    await upload_telegram_document(
                        db,
                        user,
                        {
                            "file_id": lg_rp["file_id"],
                            "file_size": lg_rp.get("file_size"),
                            "file_name": f"telegram_photo_{lg_rp.get('file_unique_id') or 'image'}.jpg",
                        },
                    )
            else:
                rep_audio = _telegram_audio_doc_from_message(reply_to_msg)
                if rep_audio:
                    await upload_telegram_document(db, user, rep_audio)
            replied_file_id, replied_file_name = _resolve_replied_telegram_file_id(
                str(user.id),
                reply_to_msg,
            )
        except Exception as rep_exc:
            print(f"[telegram] Auto-import replied media gagal: {type(rep_exc).__name__}: {rep_exc}", flush=True)

    if replied_file_id and replied_file_name:
        effective_message = (
            f"[MERUJUK FILE YANG DI-REPLY PENGGUNA: {replied_file_name}]\n"
            f"{effective_message}"
        )
    elif replied_text_raw and not base_doc_to_merge:
        rep_from = reply_to_msg.get("from") if isinstance(reply_to_msg, dict) else {}
        rep_role = (
            "Asisten ONE MASTER AI"
            if isinstance(rep_from, dict) and rep_from.get("is_bot")
            else "Pengguna"
        )
        effective_message = (
            f"[PESAN YANG DI-REPLY PENGGUNA ({rep_role})]\n"
            f"{replied_text_raw[:6000]}\n"
            f"[AKHIR PESAN YANG DI-REPLY]\n\n"
            f"[PERINTAH / PERTANYAAN PENGGUNA]\n{effective_message}"
        )

    if uploaded_media_file_id:
        media_label = uploaded_media_file_name or uploaded_media_file_id
        effective_message = (
            f"[FILE / GAMBAR BARU YANG BARU SAJA DIUNGGAH PENGGUNA BERSAMA PESAN INI: {media_label} (ID: {uploaded_media_file_id})]\n"
            f"INSTRUKSI PENTING: Fokus dan proses isi file/gambar yang baru saja diunggah di atas sebagai sumber utama untuk menjawab permintaan berikut, bukan riwayat chat sebelumnya.\n\n"
            f"{effective_message}"
        )

    explicit_upload_ref = bool(re.search(
        r"\b(?:upload|unggah|kirim(?:kan)?|lampir(?:kan)?|gustifana)\b",
        text.strip(),
        flags=re.IGNORECASE,
    ))
    attached_file_id = (
        uploaded_media_file_id
        if uploaded_media_file_id
        else (
            replied_file_id
            if replied_file_id
            else (
                None
                if (base_doc_to_merge and not explicit_upload_ref)
                else _automatic_upload_context_file_id(user.id, text.strip())
            )
        )
    )

    try:
        # Memanggil alur chat yang sama dengan aplikasi web.
        # Tidak membuat sistem kuota atau settlement Telegram tersendiri.
        with _telegram_processing_indicator(
            chat_id,
            is_document=bool(document_request or attached_file_id),
            status_text=(
                "⚙️ Sedang mengolah data & menyusun dokumen..."
                if (document_request or attached_file_id)
                else "⏳ Sedang memproses perintah Anda..."
            ),
        ):
            result = await asyncio.to_thread(
                _chat_impl,
                ChatRequest(
                    message=effective_message,
                    model_id="default",
                    conversation_id=link.conversation_id,
                    file_id=attached_file_id,
                ),
                current_user=user,
                db=db,
                reservation_reference=f"telegram-central:{update_id}",
                document_mode=bool(document_request),
            )

        final_doc_content = result.document_content if document_request is not None else None
        if base_doc_to_merge and final_doc_content:
            new_sec = final_doc_content.strip()
            m_close = re.search(
                r"(?im)^#{1,3}\s*(?:BAB\s*(?:III|3|V|5)\b|PENUTUP\b|KESIMPULAN\b|DAFTAR\s+PUSTAKA\b)",
                base_doc_to_merge,
            )
            if m_close:
                idx = m_close.start()
                final_doc_content = (
                    base_doc_to_merge[:idx].rstrip() + "\n\n" + new_sec + "\n\n" + base_doc_to_merge[idx:].lstrip()
                )
            else:
                final_doc_content = base_doc_to_merge.rstrip() + "\n\n" + new_sec

        from app.services.document_title_helper import is_generic_title, is_revision_command
        if document_request is not None and not locals().get("explicit_title") and final_doc_content:
            if is_generic_title(update.document_title) or is_revision_command(update.document_title):
                update.document_title = resolve_document_title(update.document_title, final_doc_content, db=db, conversation_id=result.conversation_id, pure_export_checker=_is_pure_export_command, conv_model=globals().get("Conversation"), prefer_content=True)

        # Simpan identitas jawaban sebelum mencoba mengirim ke Telegram.
        update.assistant_message_id = result.assistant_message_id
        update.reservation_id = result.reservation_id
        update.document_content = final_doc_content
        link.conversation_id = result.conversation_id
        update.status = "reply_pending"
        update.error_code = None
        db.commit()

    except HTTPException as exc:
        db.rollback()
        db.refresh(update)
        token_msg_html = _format_insufficient_token_telegram_html(db, user, exc)
        update.status = "needs_review" if exc.status_code == 503 else "failed"
        if token_msg_html is not None:
            update.error_code = "insufficient_token_balance"
        elif exc.status_code == 503:
            update.error_code = "chat_result_uncertain"
        else:
            update.error_code = f"chat_http_{exc.status_code}"
        update.completed_at = _utc_now()
        db.commit()
        if token_msg_html is not None:
            await _send_raw_telegram_method(
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": token_msg_html,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                    "reply_markup": _workspace_menu_markup(),
                },
            )
        elif exc.status_code in (400, 403, 404, 422) and str(exc.detail or "").strip():
            await _send_message(
                chat_id,
                f"⚠️ {str(exc.detail).strip()}",
                reply_markup=_workspace_menu_markup(),
            )
        else:
            await _send_message(
                chat_id,
                "Permintaan belum dapat diselesaikan. Silakan periksa status akun atau hubungi Admin jika masalah berlanjut.",
                reply_markup=_workspace_menu_markup(),
            )
        return {"ok": True, "processed": False}

    except Exception as exc:
        import traceback
        print(f"[telegram] Unhandled chat error update={update_id}: {type(exc).__name__}: {exc}", flush=True)
        traceback.print_exc()
        db.rollback()
        db.refresh(update)
        update.status = "needs_review"
        update.error_code = "chat_processing_uncertain"
        update.completed_at = _utc_now()
        db.commit()
        await _send_message(
            chat_id,
            "Terjadi gangguan saat memproses permintaan dokumen. Silakan kirim ulang perintah Anda.",
        )
        return {"ok": True, "processed": False}

    delivered = await _deliver_saved_reply(db, update, chat_id)
    return {"ok": True, "processed": True, "reply_sent": delivered}
# ============================================================================
# BRIDGE PESAN LANGSUNG USER <-> ADMIN (@OMAI_QA_Bot)
# ============================================================================
from pathlib import Path

_QA_STATE_PATH = Path("/app/storage/qa_support_state.json")
_QA_PENDING_TTL_SECONDS = 1800
_QA_USER_META_TTL_SECONDS = 30 * 24 * 3600
_QA_TICKET_TERMINAL_TTL_SECONDS = 7 * 24 * 3600
_QA_TICKET_NONTERMINAL_TTL_SECONDS = 30 * 24 * 3600
_QA_DRAFT_TTL_SECONDS = 3600
_QA_RATE_WINDOW_SECONDS = 60
_QA_RATE_MAX_FORWARDS = 10
_QA_MAX_USERS = 2000
_QA_MAX_PENDING = 5000
_QA_MAX_ADMIN_TARGETS = 1000
_QA_MAX_TICKETS = 1000
_QA_MAX_DRAFTS = 500
_QA_TICKET_TERMINAL_STATUSES = {"APPROVED", "REJECTED", "FAILED"}
_QA_EXIT_MENU_ITEMS = {
    "📚 riwayat chat",
    "📁 file saya",
    "🪙 token & top up",
    "⚙️ automation",
    "👤 profil & bantuan",
    "💬 chat ai",
    "📄 buat dokumen",
}


_QA_STATE_THREAD_LOCK = threading.RLock()
_QA_STATE_LOCK_DEPTH = threading.local()


@contextmanager
def _qa_state_lock():
    """Kunci reentrant lintas-thread dan lintas-proses untuk state JSON QA."""
    with _QA_STATE_THREAD_LOCK:
        depth = getattr(_QA_STATE_LOCK_DEPTH, "depth", 0)
        if depth:
            _QA_STATE_LOCK_DEPTH.depth = depth + 1
            try:
                yield
            finally:
                _QA_STATE_LOCK_DEPTH.depth = depth
            return
        lock_file = None
        try:
            _QA_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
            lock_path = _QA_STATE_PATH.with_name(_QA_STATE_PATH.name + ".lock")
            lock_file = open(lock_path, "a+")
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        except OSError:
            if lock_file is not None:
                try:
                    lock_file.close()
                except Exception:
                    pass
            lock_file = None
        _QA_STATE_LOCK_DEPTH.depth = 1
        try:
            yield
        finally:
            _QA_STATE_LOCK_DEPTH.depth = 0
            if lock_file is not None:
                try:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                finally:
                    lock_file.close()


_QA_STATE_ROW_ID = "default"


def _qa_parse_state(raw) -> dict:
    if isinstance(raw, dict):
        data = dict(raw)
    else:
        try:
            data = json.loads(raw or "{}")
        except (TypeError, ValueError):
            data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("pending_users", {})
    data.setdefault("msg_map", {})
    return data


def _qa_legacy_state_from_file() -> dict | None:
    try:
        if _QA_STATE_PATH.exists():
            data = json.loads(_QA_STATE_PATH.read_text("utf-8"))
            if isinstance(data, dict):
                return _qa_parse_state(data)
    except Exception:
        pass
    return None


def _qa_prune_state_unlocked(state: dict, now_ts: int | None = None) -> None:
    """Bersihkan entri kedaluwarsa dan batasi ukuran seluruh kunci state QA."""
    import time

    now = int(now_ts if now_ts is not None else time.time())

    def _cap_dict(mapping: dict, limit: int, key_fn=None) -> dict:
        if not isinstance(mapping, dict) or len(mapping) <= limit:
            return mapping if isinstance(mapping, dict) else {}
        items = list(mapping.items())
        if key_fn is not None:
            items.sort(key=lambda kv: key_fn(kv[0], kv[1]))
        else:
            items = items[-limit:]
        return dict(items[-limit:])

    def _entry_ts(entry) -> int | None:
        if isinstance(entry, dict):
            raw = entry.get("_ts", entry.get("ts"))
            try:
                return int(raw) if raw is not None else None
            except (TypeError, ValueError):
                return None
        return None

    pending = state.get("pending_users")
    if isinstance(pending, dict):
        fresh = {}
        for key, ts in pending.items():
            try:
                ts_int = int(ts)
            except (TypeError, ValueError):
                continue
            if now - ts_int <= _QA_PENDING_TTL_SECONDS:
                fresh[key] = ts_int
        state["pending_users"] = _cap_dict(fresh, _QA_MAX_PENDING)

    auto_pending = state.get("auto_proposal_pending")
    if isinstance(auto_pending, dict):
        fresh = {}
        for key, ts in auto_pending.items():
            try:
                ts_int = int(ts)
            except (TypeError, ValueError):
                continue
            if now - ts_int <= _QA_PENDING_TTL_SECONDS:
                fresh[key] = ts_int
        state["auto_proposal_pending"] = _cap_dict(fresh, _QA_MAX_PENDING)

    admin_targets = state.get("admin_reply_targets")
    if isinstance(admin_targets, dict):
        fresh = {}
        for key, entry in admin_targets.items():
            if not isinstance(entry, dict):
                continue
            try:
                ts_int = int(entry.get("ts") or 0)
            except (TypeError, ValueError):
                continue
            if now - ts_int <= _QA_PENDING_TTL_SECONDS:
                fresh[key] = entry
        state["admin_reply_targets"] = _cap_dict(
            fresh,
            _QA_MAX_ADMIN_TARGETS,
            lambda _k, v: int(v.get("ts") or 0),
        )

    user_names = state.get("user_names")
    if isinstance(user_names, dict):
        fresh = {}
        for key, entry in user_names.items():
            if isinstance(entry, dict):
                ts_val = _entry_ts(entry)
                if ts_val is not None and now - ts_val > _QA_USER_META_TTL_SECONDS:
                    continue
                name = str(entry.get("name") or "").strip()
                if not name:
                    continue
                fresh[key] = {"name": name, "ts": ts_val if ts_val is not None else now}
            elif isinstance(entry, str) and entry.strip():
                # Migrasi format lama tanpa timestamp agar tetap dapat dibersihkan nanti.
                fresh[key] = {"name": entry.strip(), "ts": now}
        state["user_names"] = _cap_dict(
            fresh,
            _QA_MAX_USERS,
            lambda _k, v: int(v.get("ts") or 0),
        )

    drafts = state.get("auto_proposal_drafts")
    if isinstance(drafts, dict):
        fresh = {}
        for key, entry in drafts.items():
            if not isinstance(entry, dict):
                continue
            ts_val = _entry_ts(entry)
            if ts_val is not None and now - ts_val > _QA_DRAFT_TTL_SECONDS:
                continue
            fresh[key] = entry
        state["auto_proposal_drafts"] = _cap_dict(
            fresh,
            _QA_MAX_DRAFTS,
            lambda _k, v: int(_entry_ts(v) or 0),
        )

    tickets = state.get("auto_proposals")
    if isinstance(tickets, dict):
        fresh = {}
        for key, entry in tickets.items():
            if not isinstance(entry, dict):
                continue
            status = str(entry.get("status") or "")
            ttl = (
                _QA_TICKET_TERMINAL_TTL_SECONDS
                if status in _QA_TICKET_TERMINAL_STATUSES
                else _QA_TICKET_NONTERMINAL_TTL_SECONDS
            )
            ts_val = _entry_ts(entry)
            if ts_val is not None and now - ts_val > ttl:
                continue
            fresh[key] = entry
        state["auto_proposals"] = _cap_dict(
            fresh,
            _QA_MAX_TICKETS,
            lambda _k, v: int(_entry_ts(v) or 0),
        )

    rate_map = state.get("qa_forward_rate")
    if isinstance(rate_map, dict):
        fresh_rate = {}
        for key, stamps in rate_map.items():
            if not isinstance(stamps, list):
                continue
            recent = []
            for ts in stamps:
                try:
                    ts_int = int(ts)
                except (TypeError, ValueError):
                    continue
                if now - ts_int <= _QA_RATE_WINDOW_SECONDS:
                    recent.append(ts_int)
            if recent:
                fresh_rate[str(key)] = recent[-50:]
        state["qa_forward_rate"] = _cap_dict(
            fresh_rate,
            _QA_MAX_USERS,
            lambda _k, v: max(v) if v else 0,
        )


def _qa_prepare_state_for_save(state: dict) -> str:
    _qa_prune_state_unlocked(state)
    msg_map = state.get("msg_map") or {}
    if len(msg_map) > 1000:
        keys = list(msg_map.keys())[-1000:]
        state["msg_map"] = {k: msg_map[k] for k in keys}
    return json.dumps(state, ensure_ascii=False)


def _qa_load_state_unlocked() -> dict:
    db = SessionLocal()
    try:
        row = db.get(TelegramQaState, _QA_STATE_ROW_ID)
        if row is not None:
            return _qa_parse_state(row.state_json)
    except Exception:
        pass
    finally:
        try:
            db.close()
        except Exception:
            pass
    legacy = _qa_legacy_state_from_file()
    return legacy if legacy is not None else _qa_parse_state(None)


def _qa_save_state_unlocked(state: dict) -> None:
    db = SessionLocal()
    try:
        row = (
            db.query(TelegramQaState)
            .filter(TelegramQaState.id == _QA_STATE_ROW_ID)
            .with_for_update()
            .first()
        )
        if row is None:
            row = TelegramQaState(id=_QA_STATE_ROW_ID, state_json="{}")
            db.add(row)
        row.state_json = _qa_prepare_state_for_save(state)
        row.updated_at = datetime.utcnow()
        db.commit()
    except Exception as exc:
        try:
            db.rollback()
        except Exception:
            pass
        print(f"[qa-bridge] Gagal menyimpan state: {type(exc).__name__}", flush=True)
    finally:
        db.close()


def _qa_load_state() -> dict:
    with _qa_state_lock():
        return _qa_load_state_unlocked()


def _qa_save_state(state: dict) -> None:
    with _qa_state_lock():
        _qa_save_state_unlocked(state)


def _qa_mutate_state(mutator):
    with _qa_state_lock():
        for attempt in range(2):
            db = SessionLocal()
            try:
                row = (
                    db.query(TelegramQaState)
                    .filter(TelegramQaState.id == _QA_STATE_ROW_ID)
                    .with_for_update()
                    .first()
                )
                legacy_imported = False
                if row is None:
                    legacy = _qa_legacy_state_from_file()
                    legacy_imported = legacy is not None
                    state = legacy if legacy is not None else _qa_parse_state(None)
                    row = TelegramQaState(
                        id=_QA_STATE_ROW_ID,
                        state_json=_qa_prepare_state_for_save(state),
                    )
                    db.add(row)
                else:
                    state = _qa_parse_state(row.state_json)
                result = mutator(state)
                row.state_json = _qa_prepare_state_for_save(state)
                row.updated_at = datetime.utcnow()
                db.commit()
                if legacy_imported:
                    try:
                        os.replace(
                            _QA_STATE_PATH,
                            _QA_STATE_PATH.with_name(
                                _QA_STATE_PATH.name + ".migrated"
                            ),
                        )
                    except OSError:
                        pass
                return result
            except IntegrityError:
                db.rollback()
                if attempt == 1:
                    raise
            except Exception as exc:
                try:
                    db.rollback()
                except Exception:
                    pass
                print(
                    f"[qa-bridge] Gagal memutasi state: {type(exc).__name__}",
                    flush=True,
                )
                return None
            finally:
                db.close()
        return None


def _qa_set_pending(user_chat_id: int, active: bool) -> None:
    import time
    now = int(time.time())
    key = str(user_chat_id)

    def _mutate(state: dict) -> None:
        pending = state.setdefault("pending_users", {})
        if active:
            pending[key] = now
        else:
            pending.pop(key, None)

    _qa_mutate_state(_mutate)


def _qa_is_pending(user_chat_id: int) -> bool:
    import time
    now = int(time.time())
    key = str(user_chat_id)
    state = _qa_load_state()
    ts = (state.get("pending_users") or {}).get(key)
    if not ts:
        return False
    if now - int(ts) <= _QA_PENDING_TTL_SECONDS:
        return True

    def _mutate(state_mut: dict) -> bool:
        pending = state_mut.setdefault("pending_users", {})
        ts_mut = pending.get(key)
        if ts_mut and now - int(ts_mut) > _QA_PENDING_TTL_SECONDS:
            pending.pop(key, None)
        return False

    return bool(_qa_mutate_state(_mutate))


def _qa_record_msg_map(admin_chat_id: str | int, qa_msg_id: int | None, user_chat_id: int) -> None:
    if not qa_msg_id:
        return

    def _mutate(state: dict) -> None:
        msg_map = state.setdefault("msg_map", {})
        key = f"{admin_chat_id}:{qa_msg_id}"
        msg_map.pop(key, None)
        msg_map[key] = int(user_chat_id)

    _qa_mutate_state(_mutate)


def _qa_lookup_user_chat_id(admin_chat_id: str | int, replied_msg: dict) -> int | None:
    replied_id = replied_msg.get("message_id")
    if replied_id:
        state = _qa_load_state()
        mapped = (state.get("msg_map") or {}).get(f"{admin_chat_id}:{replied_id}")
        if mapped:
            return int(mapped)
    raw_txt = str(replied_msg.get("text") or replied_msg.get("caption") or "")
    m = re.search(r"#ID:(-?\d+)", raw_txt)
    if m:
        return int(m.group(1))
    return None


def _qa_admin_config() -> tuple[str, str]:
    qa_token = (os.getenv("QA_TELEGRAM_BOT_TOKEN") or os.getenv("ADMIN_APPROVAL_BOT_TOKEN") or "").strip()
    admin_chat_id = (
        os.getenv("QA_TELEGRAM_ADMIN_CHAT_ID") or os.getenv("ADMIN_APPROVAL_CHAT_ID") or ""
    ).strip()
    return qa_token, admin_chat_id


def _automation_admin_config() -> tuple[str, str]:
    auto_token = (os.getenv("AUTOMATION_TELEGRAM_BOT_TOKEN") or "").strip()
    admin_chat_id = (os.getenv("AUTOMATION_TELEGRAM_ADMIN_CHAT_ID") or "").strip()
    return auto_token, admin_chat_id


def _telegram_error_summary(exc: Exception, method: str) -> str:
    code = getattr(exc, "code", None)
    code_part = f" HTTP {code}" if isinstance(code, int) else ""
    return f"Telegram {method} gagal ({type(exc).__name__}{code_part})"


def _qa_bot_api_json(bot_token: str, method: str, payload: dict) -> dict:
    import urllib.request
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{bot_token}/{method}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(_telegram_error_summary(exc, method)) from None


def _qa_download_tg_file(bot_token: str, file_id: str) -> tuple[bytes, str]:
    import urllib.request
    info = _qa_bot_api_json(bot_token, "getFile", {"file_id": file_id})
    file_path = str((info.get("result") or {}).get("file_path") or "")
    if not file_path:
        raise RuntimeError("file_path kosong")
    file_url = f"https://api.telegram.org/file/bot{bot_token}/{file_path}"
    try:
        with urllib.request.urlopen(file_url, timeout=25) as resp:
            data = resp.read()
    except Exception as exc:
        raise RuntimeError(_telegram_error_summary(exc, "downloadFile")) from None
    filename = file_path.rsplit("/", 1)[-1] or "lampiran.bin"
    return data, filename


def _qa_send_multipart(
    bot_token: str,
    method: str,
    chat_id: str | int,
    field_name: str,
    filename: str,
    file_bytes: bytes,
    caption: str = "",
    reply_markup: dict | None = None,
) -> dict:
    import urllib.request, uuid
    boundary = f"----OMAIForm{uuid.uuid4().hex}"
    parts: list[bytes] = []

    def _add_field(name: str, val: str) -> None:
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{val}\r\n".encode("utf-8"))

    _add_field("chat_id", str(chat_id))
    if caption:
        _add_field("caption", caption[:1020])
        _add_field("parse_mode", "HTML")
    if reply_markup is not None:
        _add_field("reply_markup", json.dumps(reply_markup))

    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field_name}\"; filename=\"{filename}\"\r\n"
        f"Content-Type: application/octet-stream\r\n\r\n".encode("utf-8")
        + file_bytes
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(parts)

    req = urllib.request.Request(
        f"https://api.telegram.org/bot{bot_token}/{method}",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        raise RuntimeError(_telegram_error_summary(exc, method)) from None


async def _activate_qa_support_prompt(chat_id: int) -> None:
    _qa_set_pending(chat_id, True)
    await _send_raw_telegram_method(
        "sendMessage",
        {
            "chat_id": chat_id,
            "text": (
                "💬 KONTAK ADMIN OM.AI\n\n"
                "Silakan ketik dan kirim pesan, pertanyaan, atau lampiran (foto/dokumen) Anda langsung di chat ini.\n\n"
                "Pesan Anda akan langsung diteruskan ke Admin OM.AI."
            ),
            "parse_mode": "HTML",
            "reply_markup": {
                "inline_keyboard": [[
                    {"text": "✖️ Batal", "callback_data": "qa_support:cancel"}
                ]]
            },
        },
    )


async def _handle_qa_support_callback(callback_query: dict, db: Session) -> dict | None:
    data = str(callback_query.get("data") or "")
    if not data.startswith("qa_support:"):
        return None
    cb_id = str(callback_query.get("id") or "")
    sender = callback_query.get("from") or {}
    msg = callback_query.get("message") or {}
    chat = msg.get("chat") or {}
    sender_id = sender.get("id")
    chat_id = chat.get("id")
    if (
        chat.get("type") != "private"
        or not isinstance(sender_id, int)
        or isinstance(sender_id, bool)
        or not isinstance(chat_id, int)
        or isinstance(chat_id, bool)
        or sender_id != chat_id
    ):
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Hanya tersedia di chat pribadi.", "show_alert": True},
        )
        return {"ok": True, "ignored": True}
    link = (
        db.query(TelegramCentralLink)
        .filter(
            TelegramCentralLink.telegram_user_id == sender_id,
            TelegramCentralLink.is_active.is_(True),
        )
        .first()
    )
    user = db.get(User, link.user_id) if link and link.user_id else None
    if not link or user is None or not user.is_active or user.status != "active":
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Akun Telegram belum terhubung.", "show_alert": True},
        )
        return {"ok": True, "unlinked": True}
    action = data.split(":", 1)[1]

    if action == "cancel":
        if isinstance(chat_id, int):
            _qa_set_pending(chat_id, False)
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Dibatalkan."},
        )
        if isinstance(chat_id, int):
            await _send_message(
                chat_id,
                "Pengiriman pesan ke Admin dibatalkan. Silakan pilih layanan melalui menu di bawah.",
                reply_markup=_workspace_menu_markup(),
            )
        return {"ok": True, "qa_support": "cancelled"}

    if action == "start":
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Silakan tulis pesan Anda..."},
        )
        if isinstance(chat_id, int):
            await _activate_qa_support_prompt(chat_id)
        return {"ok": True, "qa_support": "started"}

    return {"ok": True}


async def _handle_qa_support_incoming(
    message: dict,
    user: User,
    chat_id: int,
    update,
    db: Session,
) -> bool:
    import html, os
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    if not _qa_is_pending(chat_id):
        return False

    raw_text = str(message.get("text") or message.get("caption") or "").strip()
    lowered = raw_text.lower()
    if raw_text.startswith("/") or lowered in _QA_EXIT_MENU_ITEMS:
        _qa_set_pending(chat_id, False)
        return False

    qa_token, admin_chat_id = _qa_admin_config()
    if not qa_token or not admin_chat_id:
        _qa_set_pending(chat_id, False)
        await _send_message(
            chat_id,
            "Layanan pesan Admin sedang dalam pemeliharaan. Silakan coba beberapa saat lagi.",
            reply_markup=_workspace_menu_markup(),
        )
        return True

    if _qa_forward_rate_limited(chat_id):
        _qa_set_pending(chat_id, False)
        update.user_id = user.id
        update.status = "completed"
        update.error_code = "qa_rate_limited"
        update.completed_at = _utc_now()
        db.commit()
        await _send_message(
            chat_id,
            "⚠️ Terlalu banyak pesan dalam waktu singkat. "
            "Silakan tunggu sekitar 1 menit lalu kirim kembali pesan Anda.",
            reply_markup=_workspace_menu_markup(),
        )
        return True

    _qa_set_pending(chat_id, False)
    update.user_id = user.id
    update.status = "completed"
    update.error_code = None
    update.completed_at = _utc_now()
    db.commit()

    sender = message.get("from") or {}
    tg_username = str(sender.get("username") or "").strip()
    tg_handle = f"@{html.escape(tg_username)}" if tg_username else "-"
    full_name = html.escape(
        str(getattr(user, "full_name", None) or getattr(user, "name", None) or user.email or "Pengguna")
    )
    user_email = html.escape(str(user.email or "-"))
    wit_now = datetime.now(timezone.utc).astimezone(ZoneInfo("Asia/Jayapura")).strftime("%d-%m-%Y %H:%M WIT")

    header = (
        f"📩 PESAN PENGGUNA OM.AI\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"👤 Nama: {full_name}\n"
        f"📧 Email: {user_email}\n"
        f"📱 Telegram: {tg_handle} (#ID:{chat_id})\n"
        f"🕒 Waktu: {wit_now}\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
    )
    footer = "\n\nTekan tombol ↩️ Balas Pengguna di bawah atau Reply pesan ini untuk membalas."
    plain_name = str(getattr(user, "full_name", None) or getattr(user, "name", None) or user.email or "Pengguna")
    admin_reply_markup = {
        "inline_keyboard": [[
            {"text": "↩️ Balas Pengguna", "callback_data": f"qa_admin:reply:{chat_id}"}
        ]]
    }
    _qa_set_user_meta(chat_id, plain_name)

    try:
        body_text = html.escape(raw_text) if raw_text else "(Lampiran media/dokumen)"
        res = await asyncio.to_thread(
            _qa_bot_api_json,
            qa_token,
            "sendMessage",
            {
                "chat_id": admin_chat_id,
                "text": f"{header}\n{body_text}{footer}",
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
                "reply_markup": admin_reply_markup,
            },
        )
        sent_id = (res.get("result") or {}).get("message_id")
        _qa_record_msg_map(admin_chat_id, sent_id, chat_id)

        doc = message.get("document")
        photos = message.get("photo")
        if isinstance(doc, dict) and doc.get("file_id") and OMAI_TELEGRAM_BOT_TOKEN:
            fbytes, fname = await asyncio.to_thread(
                _qa_download_tg_file, OMAI_TELEGRAM_BOT_TOKEN, str(doc["file_id"])
            )
            orig_name = str(doc.get("file_name") or fname)
            mres = await asyncio.to_thread(
                _qa_send_multipart,
                qa_token,
                "sendDocument",
                admin_chat_id,
                "document",
                orig_name,
                fbytes,
                caption=f"📎 Lampiran dari {full_name} (#ID:{chat_id})",
            )
            _qa_record_msg_map(admin_chat_id, (mres.get("result") or {}).get("message_id"), chat_id)
        elif isinstance(photos, list) and photos and OMAI_TELEGRAM_BOT_TOKEN:
            best = max(photos, key=lambda x: int(x.get("file_size") or 0))
            if best.get("file_id"):
                fbytes, fname = await asyncio.to_thread(
                    _qa_download_tg_file, OMAI_TELEGRAM_BOT_TOKEN, str(best["file_id"])
                )
                mres = await asyncio.to_thread(
                    _qa_send_multipart,
                    qa_token,
                    "sendPhoto",
                    admin_chat_id,
                    "photo",
                    fname,
                    fbytes,
                    caption=f"🖼 Foto dari {full_name} (#ID:{chat_id})",
                )
                _qa_record_msg_map(admin_chat_id, (mres.get("result") or {}).get("message_id"), chat_id)

        await _send_raw_telegram_method(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": (
                    "✅ Pesan Terkirim ke Admin\n\n"
                    "Pesan Anda telah diteruskan ke Admin OM.AI. Balasan dari Admin akan langsung masuk ke chat ini."
                ),
                "parse_mode": "HTML",
                "reply_markup": {
                    "inline_keyboard": [[
                        {"text": "✉️ Kirim Pesan Lagi", "callback_data": "qa_support:start"}
                    ]]
                },
            },
        )
    except Exception as exc:
        print(f"[qa-bridge] Gagal meneruskan pesan user {chat_id} ke Admin: {type(exc).__name__}", flush=True)
        await _send_message(
            chat_id,
            "⚠️ Maaf, pesan gagal diteruskan ke Admin saat ini. Silakan coba tekan tombol 💬 Kontak Admin kembali.",
            reply_markup=_workspace_menu_markup(),
        )
    return True


def _qa_forward_rate_limited(chat_id: int) -> bool:
    """Batasi laju pesan QA per chat agar admin tidak dibanjiri."""
    import time

    now = int(time.time())
    key = str(chat_id)

    def _mutate(state: dict) -> bool:
        rate_map = state.setdefault("qa_forward_rate", {})
        stamps = rate_map.get(key) if isinstance(rate_map.get(key), list) else []
        recent: list[int] = []
        for ts in stamps:
            try:
                ts_int = int(ts)
            except (TypeError, ValueError):
                continue
            if now - ts_int <= _QA_RATE_WINDOW_SECONDS:
                recent.append(ts_int)
        if len(recent) >= _QA_RATE_MAX_FORWARDS:
            rate_map[key] = recent[-50:]
            return True
        recent.append(now)
        rate_map[key] = recent[-50:]
        return False

    return bool(_qa_mutate_state(_mutate))


def _qa_set_user_meta(user_chat_id: int, user_name: str) -> None:
    import time

    key = str(user_chat_id)
    uid = int(user_chat_id)
    now = int(time.time())

    def _mutate(state: dict) -> None:
        state.setdefault("user_names", {})[key] = {
            "name": user_name,
            "ts": now,
        }
        state["last_user_chat_id"] = uid

    _qa_mutate_state(_mutate)


def _qa_get_user_name(user_chat_id: int) -> str:
    state = _qa_load_state()
    entry = (state.get("user_names") or {}).get(str(user_chat_id))
    if isinstance(entry, dict):
        name = entry.get("name")
        if name:
            return str(name)
    elif isinstance(entry, str) and entry:
        return entry
    return f"User #{user_chat_id}"


def _qa_set_admin_reply_target(admin_chat_id: str, user_chat_id: int | None) -> None:
    import time
    now = int(time.time())
    key = str(admin_chat_id)

    def _mutate(state: dict) -> None:
        targets = state.setdefault("admin_reply_targets", {})
        if user_chat_id is None:
            targets.pop(key, None)
        else:
            targets[key] = {"user_chat_id": int(user_chat_id), "ts": now}

    _qa_mutate_state(_mutate)


def _qa_pop_admin_reply_target(admin_chat_id: str) -> int | None:
    import time
    now = int(time.time())
    key = str(admin_chat_id)

    def _mutate(state: dict) -> int | None:
        targets = state.setdefault("admin_reply_targets", {})
        entry = targets.pop(key, None)
        if not isinstance(entry, dict):
            return None
        if now - int(entry.get("ts") or 0) > 1800:
            return None
        uid = entry.get("user_chat_id")
        return int(uid) if uid else None

    return _qa_mutate_state(_mutate)


def _auto_prop_set_pending(chat_id: int, active: bool) -> None:
    import time
    now = int(time.time())
    key = str(chat_id)

    def _mutate(state: dict) -> None:
        pending = state.setdefault("auto_proposal_pending", {})
        if active:
            pending[key] = now
        else:
            pending.pop(key, None)

    _qa_mutate_state(_mutate)


def _auto_prop_is_pending(chat_id: int) -> bool:
    import time
    now = int(time.time())
    key = str(chat_id)
    state = _qa_load_state()
    ts = (state.get("auto_proposal_pending") or {}).get(key)
    if not ts:
        return False
    if now - int(ts) <= 1800:
        return True

    def _mutate(state_mut: dict) -> bool:
        pending = state_mut.setdefault("auto_proposal_pending", {})
        ts_mut = pending.get(key)
        if ts_mut and now - int(ts_mut) > 1800:
            pending.pop(key, None)
        return False

    return bool(_qa_mutate_state(_mutate))


def _auto_prop_save_ticket(ticket_id: str, data: dict) -> None:
    import time

    now = int(time.time())

    def _mutate(state: dict) -> None:
        item = dict(data)
        item["_ts"] = now
        state.setdefault("auto_proposals", {})[str(ticket_id)] = item

    _qa_mutate_state(_mutate)


def _auto_prop_update_ticket(ticket_id: str, updates: dict) -> bool:
    import time

    def _mutate(state: dict) -> bool:
        tickets = state.setdefault("auto_proposals", {})
        ticket = tickets.get(str(ticket_id))
        if not isinstance(ticket, dict):
            return False
        ticket.update(updates)
        ticket["_ts"] = int(time.time())
        return True

    return bool(_qa_mutate_state(_mutate))


def _auto_prop_transition_ticket(
    ticket_id: str,
    expected_status: str,
    new_status: str,
    updates: dict | None = None,
) -> bool:
    import time

    def _mutate(state: dict) -> bool:
        tickets = state.setdefault("auto_proposals", {})
        ticket = tickets.get(str(ticket_id))
        if not isinstance(ticket, dict) or ticket.get("status") != expected_status:
            return False
        ticket["status"] = new_status
        if updates:
            ticket.update(updates)
        ticket["_ts"] = int(time.time())
        return True

    return bool(_qa_mutate_state(_mutate))


def _auto_prop_get_ticket(ticket_id: str) -> dict | None:
    state = _qa_load_state()
    item = (state.get("auto_proposals") or {}).get(str(ticket_id))
    return item if isinstance(item, dict) else None


def _auto_prop_save_draft(draft_id: str, data: dict) -> None:
    import time

    now = int(time.time())

    def _mutate(state: dict) -> None:
        item = dict(data)
        item["_ts"] = now
        state.setdefault("auto_proposal_drafts", {})[str(draft_id)] = item

    _qa_mutate_state(_mutate)


def _auto_prop_pop_draft(draft_id: str, user_chat_id: int) -> dict | None:
    import time

    now = int(time.time())

    def _mutate(state: dict) -> dict | None:
        drafts = state.setdefault("auto_proposal_drafts", {})
        draft = drafts.get(str(draft_id))
        if not isinstance(draft, dict):
            drafts.pop(str(draft_id), None)
            return None
        raw_ts = draft.get("_ts", draft.get("ts"))
        if raw_ts is not None:
            try:
                if now - int(raw_ts) > _QA_DRAFT_TTL_SECONDS:
                    drafts.pop(str(draft_id), None)
                    return None
            except (TypeError, ValueError):
                drafts.pop(str(draft_id), None)
                return None
        try:
            owner_chat = int(draft.get("user_chat_id") or 0)
        except (TypeError, ValueError):
            owner_chat = 0
        if owner_chat != int(user_chat_id):
            return None
        return drafts.pop(str(draft_id), None)

    popped = _qa_mutate_state(_mutate)
    if isinstance(popped, dict):
        popped.pop("_ts", None)
        return popped
    return None


async def _preview_refined_automation_proposal(
    chat_id: int,
    user: User,
    raw_spec: str,
) -> None:
    """Perbaiki sintaks prompt user ke standar n8n menggunakan LLM & potong token aktual."""
    import json as _json
    import re as _re
    import time as _time
    import httpx as _httpx
    from app.models.database import SessionLocal as _PropSessionLocal
    from app.services.automation_builder import get_llm_credentials
    from app.services.billing_automation_service import enforce_automation_creation_limit
    from app.services.token_service import (
        cancel_reservation,
        complete_reservation,
        reserve_tokens,
    )

    raw_clean = (raw_spec or "").strip()
    if len(raw_clean) < 8:
        await _send_message(
            chat_id,
            "⚠️ Deskripsi automasi terlalu singkat. Tuliskan tujuan, sumber data, dan hasil yang diinginkan.",
            reply_markup=_workspace_menu_markup(),
        )
        return

    auto_bot_token, admin_chat_id = _automation_admin_config()
    if not auto_bot_token or not admin_chat_id:
        _auto_prop_set_pending(chat_id, False)
        await _send_message(
            chat_id,
            "Layanan pengajuan automasi sedang dalam pemeliharaan. Silakan coba beberapa saat lagi.",
            reply_markup=_workspace_menu_markup(),
        )
        return

    await _send_raw_telegram_method("sendChatAction", {"chat_id": chat_id, "action": "typing"})

    sys_prompt = (
        "Anda adalah Arsitek Workflow n8n OM.AI. Tugas Anda memperbaiki dan menyusun ulang "
        "usulan automasi pengguna menjadi spesifikasi teknis yang 100% kompatibel dengan compiler "
        "node n8n OM.AI (Webhook -> [Respond Konfirmasi jika async] -> RSS / HTTP / AI / Code -> Output).\n"
        "Aturan wajib:\n"
        "1. Jika pengguna menyebut situs tertutup/ber-captcha yang gagal diakses HTTP request "
        "(seperti lpse.*.go.id, scholar.google.com, researchgate.net, linkedin.com, instagram.com), ganti otomatis "
        "dengan API/RSS publik yang terbuka dan lolos Dry-Run n8n:\n"
        "   - Publikasi ilmiah/penelitian dosen: OpenAlex API "
        "(https://api.openalex.org/works?search=KATA_KUNCI&per-page=5) atau Crossref API "
        "(https://api.crossref.org/works?query=KATA_KUNCI&rows=5) atau arXiv API.\n"
        "   - Berita terkini: Google News RSS (https://news.google.com/rss/search?q=KATA_KUNCI&hl=id&gl=ID&ceid=ID:id).\n"
        "   - Cuaca: Open-Meteo API.\n"
        "2. Tentukan apakah butuh parameter input dinamis ({{nama_param}}) atau langsung tanpa parameter.\n"
        "3. Tentukan delivery_mode: 'async_telegram' jika pengguna meminta dikirim ke Telegram atau ada jeda waktu, "
        "atau 'sync' jika ditampilkan langsung.\n"
        "4. Balas HANYA JSON valid tanpa markdown:\n"
        '{"workflow_title":"...","refined_prompt":"...","pipeline_summary":"Webhook -> ... -> Output","source_note":"..."}'
    )

    est_prompt_tok = (
        estimate_tokens(sys_prompt) + estimate_tokens(raw_clean) + 80
    )
    est_out_tok = 450
    est_total_tok = est_prompt_tok + est_out_tok
    draft_id = secrets.token_hex(4).upper()
    res_id: str | None = None
    provider_succeeded = False

    _pdb = _PropSessionLocal()
    try:
        _puser = _pdb.get(User, user.id)
        if _puser is None:
            await _send_message(chat_id, "⚠️ Akun pengguna tidak ditemukan.", reply_markup=_workspace_menu_markup())
            return

        enforce_automation_creation_limit(_pdb, _puser)
        _res = reserve_tokens(
            db=_pdb,
            user=_puser,
            estimated_tokens=est_total_tok,
            estimated_prompt_tokens=est_prompt_tok,
            requested_output_tokens=est_out_tok,
            reference=f"automation_refine:{draft_id}",
            description=f"Optimasi sintaks prompt n8n ({draft_id})",
        )
        if _res is not None:
            res_id = str(_res.id)
        _pdb.commit()

        base_url, api_key, model_name = get_llm_credentials()
        async with _httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": model_name,
                    "temperature": 0.2,
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": f"Usulan pengguna:\n{raw_clean}"},
                    ],
                },
            )
            resp.raise_for_status()
            body = resp.json()

        provider_succeeded = True
        usage = body.get("usage") if isinstance(body, dict) else {}
        if not isinstance(usage, dict):
            usage = {}
        try:
            content_raw = str(
                body["choices"][0]["message"]["content"] or ""
            ).strip()
        except (KeyError, IndexError, TypeError):
            content_raw = ""
        act_prompt = int(usage.get("prompt_tokens") or 0)
        act_comp = int(usage.get("completion_tokens") or 0)
        act_total = int(usage.get("total_tokens") or 0)
        if act_prompt <= 0:
            act_prompt = max(
                1, estimate_tokens(sys_prompt) + estimate_tokens(raw_clean)
            )
        if act_comp <= 0:
            act_comp = max(1, estimate_tokens(content_raw)) if content_raw else 0
        if act_total <= 0:
            act_total = act_prompt + act_comp
        if act_total < act_prompt + act_comp:
            act_total = act_prompt + act_comp

        if res_id:
            try:
                complete_reservation(
                    db=_pdb,
                    reservation_id=res_id,
                    actual_tokens=act_total,
                    prompt_tokens=act_prompt,
                    completion_tokens=act_comp,
                    skill="automation_prompt_refine",
                    model=model_name,
                    allow_needs_review=True,
                    allow_cancelled=True,
                )
                _pdb.commit()
            except Exception:
                _pdb.rollback()
                try:
                    _mark_reservation_needs_review(
                        _pdb, res_id, "automation_refine_settlement_failed"
                    )
                except Exception:
                    _pdb.rollback()

        content_clean = _re.sub(r"^```(?:json)?\s*|\s*```$", "", content_raw)
        try:
            parsed = _json.loads(content_clean)
            if not isinstance(parsed, dict):
                raise ValueError("Respons optimasi bukan objek JSON.")
        except Exception as parse_exc:
            _auto_prop_set_pending(chat_id, False)
            await _send_message(
                chat_id,
                f"⚠️ Respons optimasi tidak dapat dibaca: {html.escape(str(parse_exc)[:160])}\n"
                f"Pemakaian model optimasi ({act_total:,} token) tetap ditagihkan sesuai pemakaian. "
                "Silakan coba lagi melalui ➕ Buat Automasi.",
                reply_markup=_workspace_menu_markup(),
            )
            return

        wf_title = str(parsed.get("workflow_title") or "Automasi Kustom OM.AI").strip()[:120]
        refined_prompt = str(parsed.get("refined_prompt") or raw_clean).strip()[:2500]
        pipeline_sum = str(parsed.get("pipeline_summary") or "Webhook -> HTTP/RSS -> AI -> Output").strip()[:250]
        source_note = str(parsed.get("source_note") or "Sintaks telah disesuaikan dengan standar node n8n.").strip()[:400]

    except HTTPException as fee_exc:
        _pdb.rollback()
        if res_id and not provider_succeeded:
            try:
                cancel_reservation(_pdb, res_id)
                _pdb.commit()
            except Exception:
                _pdb.rollback()
        _auto_prop_set_pending(chat_id, False)
        await _send_message(
            chat_id,
            f"⚠️ Tidak dapat memproses pengajuan automasi: {fee_exc.detail}\n\n"
            "💡 Anda tetap dapat memasang 6 Blueprint Siap Pakai secara GRATIS (0 token) di menu ➕ Buat Automasi.",
            reply_markup=_workspace_menu_markup(),
        )
        return
    except Exception as exc:
        _pdb.rollback()
        refunded = False
        if res_id:
            if not provider_succeeded:
                try:
                    cancel_reservation(_pdb, res_id)
                    _pdb.commit()
                    refunded = True
                except Exception:
                    _pdb.rollback()
            else:
                try:
                    _mark_reservation_needs_review(
                        _pdb, res_id, "automation_refine_post_provider_error"
                    )
                except Exception:
                    _pdb.rollback()
        _auto_prop_set_pending(chat_id, False)
        if refunded:
            note = "Reservasi token optimasi telah dikembalikan."
        elif provider_succeeded:
            note = "Pemakaian model optimasi tetap ditagihkan sesuai pemakaian."
        else:
            note = "Reservasi token optimasi akan diperiksa admin (tidak dikembalikan otomatis)."
        await _send_message(
            chat_id,
            f"⚠️ Gagal mengoptimalkan sintaks prompt n8n: {html.escape(_sanitize_error_text(exc, 220))}\n"
            f"{note} Silakan coba lagi melalui ➕ Buat Automasi.",
            reply_markup=_workspace_menu_markup(),
        )
        return
    finally:
        _pdb.close()

    _auto_prop_save_draft(
        draft_id,
        {
            "draft_id": draft_id,
            "user_id": str(user.id),
            "user_chat_id": int(chat_id),
            "raw_spec": raw_clean,
            "workflow_title": wf_title,
            "refined_prompt": refined_prompt,
            "pipeline_summary": pipeline_sum,
            "created_at": int(_time.time()),
        },
    )
    _auto_prop_set_pending(chat_id, False)

    preview_html = (
        f"🛠️ <b>Pratinjau Optimasi Sintaks n8n (Draf {draft_id})</b>\n"
        f"🪙 Pemakaian model optimasi: <b>{act_total:,} token</b> ({act_prompt:,} in / {act_comp:,} out)\n\n"
        f"📌 <b>Nama Workflow:</b> {html.escape(wf_title)}\n"
        f"🔗 <b>Alur Node n8n:</b> <code>{html.escape(pipeline_sum)}</code>\n\n"
        f"✨ <b>Prompt Teroptimasi (Siap n8n):</b>\n"
        f"<blockquote>{html.escape(refined_prompt[:1400])}</blockquote>\n\n"
        f"💡 <b>Penyesuaian Teknis:</b> {html.escape(source_note)}\n\n"
        "Jika sudah sesuai, tekan tombol di bawah untuk meneruskan ke Admin Automasi "
        "(reservasi pembuatan workflow: <b>1.000 token</b>, dikembalikan 100% jika ditolak/gagal)."
    )
    await _send_raw_telegram_method(
        "sendMessage",
        {
            "chat_id": chat_id,
            "text": preview_html,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": {
                "inline_keyboard": [[
                    {"text": "✅ Kirim ke Admin (1.000 Token)", "callback_data": f"aprop:send:{draft_id}"},
                    {"text": "❌ Batal", "callback_data": f"aprop:cancel:{draft_id}"},
                ]]
            },
        },
    )


async def _handle_automation_proposal_callback(
    callback_query: dict,
    db: Session,
    update: TelegramCentralUpdate | None = None,
) -> dict | None:
    """Tangani konfirmasi pengiriman draf automasi yang sudah dioptimasi AI."""
    cb_id = str(callback_query.get("id") or "")
    data = str(callback_query.get("data") or "")
    if not data.startswith("aprop:"):
        return None

    sender = callback_query.get("from") or {}
    msg = callback_query.get("message") or {}
    chat = msg.get("chat") or {}
    sender_id = sender.get("id")
    chat_id = chat.get("id")
    msg_id = msg.get("message_id")

    if (
        chat.get("type") != "private"
        or not isinstance(sender_id, int)
        or isinstance(sender_id, bool)
        or not isinstance(chat_id, int)
        or isinstance(chat_id, bool)
        or sender_id != chat_id
    ):
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Hanya berlaku di chat pribadi.", "show_alert": True},
        )
        return {"ok": True, "ignored": True}

    link = (
        db.query(TelegramCentralLink)
        .filter(TelegramCentralLink.telegram_user_id == sender_id, TelegramCentralLink.is_active.is_(True))
        .first()
    )
    user = db.get(User, link.user_id) if link and link.user_id else None
    if not link or user is None or not user.is_active or user.status != "active":
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Akun pengguna tidak aktif.", "show_alert": True},
        )
        return {"ok": True, "unlinked": True}

    parts = data.split(":", 2)
    if len(parts) != 3:
        return {"ok": True}
    _, action, draft_id = parts
    if action not in {"cancel", "send"}:
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Aksi tidak dikenal.", "show_alert": True},
        )
        return {"ok": True, "ignored": True}

    draft = _auto_prop_pop_draft(draft_id, chat_id)

    if not isinstance(draft, dict):
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Draf sudah diproses atau kedaluwarsa.", "show_alert": True},
        )
        return {"ok": True}

    if action == "cancel":
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Pengajuan dibatalkan."},
        )
        if msg_id:
            await _send_raw_telegram_method(
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": msg_id,
                    "text": f"❌ Pengajuan automasi (Draf {html.escape(draft_id)}) dibatalkan. Tidak ada biaya pembuatan workflow yang dipotong.",
                    "parse_mode": "HTML",
                },
            )
        return {"ok": True}

    if action == "send":
        await _send_raw_telegram_method(
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "Meneruskan usulan ke Admin Automasi..."},
        )
        if msg_id:
            await _send_raw_telegram_method(
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": msg_id,
                    "text": (
                        f"📤 <b>Draf {html.escape(draft_id)} Diteruskan ke Admin</b>\n\n"
                        f"<blockquote>{html.escape(str(draft.get('refined_prompt') or '')[:1500])}</blockquote>"
                    ),
                    "parse_mode": "HTML",
                },
            )
        await _submit_automation_proposal(chat_id, user, str(draft.get("refined_prompt") or ""))
        return {"ok": True}

    return {"ok": True}


async def _submit_automation_proposal(chat_id: int, user: User, spec_text: str) -> None:
    from zoneinfo import ZoneInfo

    CUSTOM_PROPOSAL_TOKEN_FEE = 1000
    ticket_id = f"AUTO-{secrets.token_hex(3).upper()}"
    reservation_id: str | None = None

    auto_bot_token, admin_chat_id = _automation_admin_config()
    if not auto_bot_token or not admin_chat_id:
        _auto_prop_set_pending(chat_id, False)
        await _send_message(
            chat_id,
            "Layanan pengajuan automasi sedang dalam pemeliharaan. Silakan coba beberapa saat lagi.",
            reply_markup=_workspace_menu_markup(),
        )
        return

    try:
        from app.models.database import SessionLocal as _PropSessionLocal
        from app.services.billing_automation_service import enforce_automation_creation_limit
        from app.services.token_service import reserve_tokens, utc_now

        _pdb = _PropSessionLocal()
        try:
            _puser = _pdb.get(User, user.id)
            if _puser is not None:
                enforce_automation_creation_limit(_pdb, _puser)
                _res = reserve_tokens(
                    db=_pdb,
                    user=_puser,
                    estimated_tokens=CUSTOM_PROPOSAL_TOKEN_FEE,
                    estimated_prompt_tokens=300,
                    requested_output_tokens=CUSTOM_PROPOSAL_TOKEN_FEE - 300,
                    reference=f"automation_build:{ticket_id}",
                    description=f"Pembuatan automasi kustom AI ({ticket_id})",
                )
                if _res is not None:
                    reservation_id = str(_res.id)
                    _res.expires_at = utc_now() + timedelta(days=7)
                _pdb.commit()
        finally:
            _pdb.close()
    except HTTPException as fee_exc:
        _auto_prop_set_pending(chat_id, False)
        await _send_message(
            chat_id,
            f"⚠️ Pengajuan automasi kustom tidak dapat diproses: {fee_exc.detail}\n\n"
            "💡 Tip: Anda tetap dapat memasang 6 Blueprint Siap Pakai secara GRATIS (0 token) di menu ➕ Buat Automasi.",
            reply_markup=_workspace_menu_markup(),
        )
        return

    wit_now = datetime.now(ZoneInfo("Asia/Jayapura")).strftime("%d %b %Y %H:%M WIT")
    user_label = (
        getattr(user, "full_name", None)
        or getattr(user, "name", None)
        or getattr(user, "username", None)
        or getattr(user, "email", None)
        or f"User #{user.id}"
    )

    ticket_data = {
        "ticket_id": ticket_id,
        "user_id": str(user.id),
        "user_chat_id": int(chat_id),
        "user_label": str(user_label),
        "spec_text": spec_text.strip(),
        "reservation_id": reservation_id,
        "token_fee": CUSTOM_PROPOSAL_TOKEN_FEE,
        "status": "PENDING_REVIEW",
        "created_at": wit_now,
    }
    _auto_prop_save_ticket(ticket_id, ticket_data)
    _auto_prop_set_pending(chat_id, False)

    admin_text = (
        f"⚙️ Usulan Automasi Baru — {ticket_id}\n\n"
        f"Pengusul: {html.escape(str(user_label))} ({chat_id})\n"
        f"Waktu: {wit_now}\n"
        f"Deskripsi Workflow:\n{html.escape(spec_text.strip()[:3000])}"
    )
    try:
        res = _qa_bot_api_json(
            auto_bot_token,
            "sendMessage",
            {
                "chat_id": admin_chat_id,
                "text": admin_text,
                "parse_mode": "HTML",
                "reply_markup": {
                    "inline_keyboard": [[
                        {"text": "✅ Setujui & Bangun (n8n)", "callback_data": f"auto_adm:approve:{ticket_id}"},
                        {"text": "❌ Tolak", "callback_data": f"auto_adm:reject:{ticket_id}"},
                    ]]
                },
            },
        )
        if not (isinstance(res, dict) and res.get("ok")):
            raise RuntimeError("Telegram sendMessage tidak mengembalikan ok")
    except Exception as exc:
        print(
            f"[automation] Gagal mengirim tiket {ticket_id} ke admin: {type(exc).__name__}",
            flush=True,
        )
        ticket_data["status"] = "FAILED"
        _auto_prop_save_ticket(ticket_id, ticket_data)
        if reservation_id:
            try:
                from app.services.token_service import cancel_reservation

                _cdb = SessionLocal()
                try:
                    cancel_reservation(_cdb, str(reservation_id))
                    _cdb.commit()
                finally:
                    _cdb.close()
            except Exception as cancel_exc:
                print(
                    f"[automation] Gagal membatalkan reservasi tiket {ticket_id}: {type(cancel_exc).__name__}",
                    flush=True,
                )
        await _send_message(
            chat_id,
            "⚠️ Usulan automasi gagal diteruskan ke Admin Automasi. "
            "Reservasi biaya pembuatan workflow telah dikembalikan. Silakan coba beberapa saat lagi.",
            reply_markup=_workspace_menu_markup(),
        )
        return

    await _send_message(
        chat_id,
        f"✅ Usulan automasi Anda tercatat dengan kode tiket {ticket_id}.\n"
        f"🪙 Reservasi biaya pembuatan AI Builder: {CUSTOM_PROPOSAL_TOKEN_FEE:,} token "
        "(otomatis dikembalikan 100% jika ditolak).\n\n"
        "Usulan telah diteruskan ke Admin Automasi untuk ditinjau dan diterapkan ke n8n OM.AI.",
        reply_markup=_workspace_menu_markup(),
    )


def _sanitize_error_text(exc: Exception, limit: int = 400) -> str:
    raw = str(getattr(exc, "detail", None) or exc or "")
    clean = re.sub(r"bot\d+:[A-Za-z0-9_-]+", "bot<redacted>", raw)
    clean = re.sub(
        r"(?i)(token|secret|authorization|api[_-]?key)\s*[=:]\s*\S+",
        r"\1=<redacted>",
        clean,
    )
    return clean[:limit]


_AUTOMATION_BG_TASKS: set[asyncio.Task] = set()


async def _answer_auto_callback(
    token: str,
    cb_id: str,
    text: str,
    show_alert: bool = False,
) -> None:
    if not token or not cb_id:
        return
    try:
        await asyncio.to_thread(
            _qa_bot_api_json,
            token,
            "answerCallbackQuery",
            {
                "callback_query_id": cb_id,
                "text": text,
                "show_alert": bool(show_alert),
            },
        )
    except Exception as exc:
        print(f"[automation-admin] answerCallbackQuery gagal: {type(exc).__name__}", flush=True)


async def _notify_auto_admin_text(
    token: str,
    admin_chat_id: str,
    text: str,
    cb_msg_id: int | None = None,
) -> None:
    if not token or not admin_chat_id:
        return
    try:
        if cb_msg_id:
            await asyncio.to_thread(
                _qa_bot_api_json,
                token,
                "editMessageText",
                {
                    "chat_id": admin_chat_id,
                    "message_id": cb_msg_id,
                    "text": text,
                    "parse_mode": "HTML",
                },
            )
        else:
            await asyncio.to_thread(
                _qa_bot_api_json,
                token,
                "sendMessage",
                {
                    "chat_id": admin_chat_id,
                    "text": text,
                    "parse_mode": "HTML",
                },
            )
    except Exception as exc:
        print(f"[automation-admin] gagal mengirim pesan admin: {type(exc).__name__}", flush=True)


async def _notify_automation_user_text(user_chat_id: int, text_html: str) -> None:
    if user_chat_id <= 0:
        return
    try:
        res_u = await _send_raw_telegram_method(
            "sendMessage",
            {
                "chat_id": user_chat_id,
                "text": text_html,
                "parse_mode": "HTML",
                "reply_markup": _workspace_menu_markup(),
            },
        )
        if not (isinstance(res_u, dict) and res_u.get("ok")):
            await _send_message(user_chat_id, text_html, reply_markup=_workspace_menu_markup())
    except Exception as exc:
        print(f"[automation-admin] gagal mengirim pesan user: {type(exc).__name__}", flush=True)
        try:
            await _send_message(user_chat_id, text_html, reply_markup=_workspace_menu_markup())
        except Exception:
            pass


async def _run_automation_ticket_approval(
    ticket_id: str,
    admin_chat_id: str,
    cb_msg_id: int | None,
    auto_bot_token: str,
) -> None:
    from app.services.automation_builder import (
        AutomationBuildRequest,
        create_workflow_service,
        run_workflow_dry_run,
    )
    from app.services.n8n_service import n8n_api_request

    ticket = _auto_prop_get_ticket(ticket_id)
    if not ticket:
        await _notify_auto_admin_text(
            auto_bot_token,
            admin_chat_id,
            f"⚠️ Tiket {html.escape(ticket_id)} tidak ditemukan.",
        )
        return

    db = SessionLocal()
    workflow_live = False
    fee_held = False
    wf = None
    try:
        try:
            admin_user = db.query(User).filter(User.role == "admin").first() or db.query(User).first()
            admin_uid = str(admin_user.id) if admin_user else str(ticket["user_id"])
            owner_uid = str(ticket.get("user_id") or "").strip() or admin_uid

            build_req = AutomationBuildRequest(
                mode="ai",
                ai_prompt=str(ticket["spec_text"]),
                access_mode="selected",
                allowed_user_ids=[owner_uid],
                auto_publish=True,
            )
            wf, is_live = await create_workflow_service(build_req, owner_uid, db)

            dry_ok, dry_err = await run_workflow_dry_run(
                wf, str(admin_chat_id), timeout_seconds=45
            )
            if not dry_ok:
                n8n_bad_id = str(getattr(wf, "n8n_workflow_id", "") or "").strip()
                try:
                    db.delete(wf)
                    db.commit()
                except Exception:
                    db.rollback()
                if n8n_bad_id:
                    try:
                        await n8n_api_request("POST", f"workflows/{n8n_bad_id}/deactivate")
                    except Exception:
                        pass
                    try:
                        await n8n_api_request("DELETE", f"workflows/{n8n_bad_id}")
                    except Exception:
                        pass
                raise RuntimeError(
                    f"Dry-Run gagal (workflow dibatalkan otomatis): {dry_err}"
                )

            workflow_live = True
            res_id = str(ticket.get("reservation_id") or "").strip()
            fee_tok = int(ticket.get("token_fee") or 1000)
            if res_id:
                try:
                    from app.services.token_service import complete_reservation

                    complete_reservation(
                        db=db,
                        reservation_id=res_id,
                        actual_tokens=fee_tok,
                        prompt_tokens=300,
                        completion_tokens=max(0, fee_tok - 300),
                        skill="automation",
                        model="automation-builder",
                        allow_needs_review=True,
                        allow_cancelled=True,
                    )
                except Exception:
                    db.rollback()
                    fee_held = True
                    try:
                        _mark_reservation_needs_review(
                            db,
                            res_id,
                            "automation_approval_settlement_failed",
                        )
                    except Exception:
                        db.rollback()

            updates = {
                "status": "APPROVED",
                "n8n_workflow_id": str(getattr(wf, "n8n_workflow_id", "")),
                "workflow_name": str(getattr(wf, "name", "")),
                "fee_settlement": "needs_review" if fee_held else "settled",
            }
            _auto_prop_update_ticket(ticket_id, updates)

            await _notify_auto_admin_text(
                auto_bot_token,
                admin_chat_id,
                (
                    f"✅ DISETUJUI & LOLOS DRY-RUN — {html.escape(ticket_id)}\n\n"
                    f"Workflow: {html.escape(updates['workflow_name'])}\n"
                    f"n8n ID: {html.escape(updates['n8n_workflow_id'])}\n"
                    f"Status n8n: {'Live' if is_live else 'Draft'}\n"
                    f"Pengusul: {html.escape(str(ticket.get('user_label') or ''))}"
                    + (
                        "\n⚠️ Settlement biaya tiket ditahan untuk review admin."
                        if fee_held
                        else ""
                    )
                ),
                cb_msg_id=cb_msg_id,
            )
            await _notify_automation_user_text(
                int(ticket.get("user_chat_id") or 0),
                (
                    f"🎉 Usulan Automasi Disetujui ({html.escape(ticket_id)})!\n\n"
                    f"Workflow {html.escape(updates['workflow_name'])} telah diterbitkan ke katalog OM.AI.\n"
                    "Buka menu ⚙️ Automasi Saya, lalu klik tombol 🔌 Aktifkan untuk mulai menjalankannya."
                ),
            )
        except Exception as exc:
            db.rollback()
            err_admin = _sanitize_error_text(exc, 500)
            if workflow_live and wf is not None:
                updates = {
                    "status": "APPROVED",
                    "n8n_workflow_id": str(getattr(wf, "n8n_workflow_id", "")),
                    "workflow_name": str(getattr(wf, "name", "")),
                    "fee_settlement": "needs_review" if fee_held else "settled",
                }
                _auto_prop_update_ticket(ticket_id, updates)
                await _notify_auto_admin_text(
                    auto_bot_token,
                    admin_chat_id,
                    (
                        f"⚠️ Workflow {html.escape(ticket_id)} sudah dibuat, tetapi terjadi galat lanjutan: "
                        f"{html.escape(err_admin)}. "
                        "Biaya tiket tidak dikembalikan otomatis karena workflow sudah dibangun."
                    ),
                )
                return

            res_id = str(ticket.get("reservation_id") or "").strip()
            if res_id:
                try:
                    from app.services.token_service import cancel_reservation

                    cancel_reservation(db, res_id)
                except Exception:
                    db.rollback()
            _auto_prop_update_ticket(ticket_id, {"status": "FAILED"})
            await _notify_auto_admin_text(
                auto_bot_token,
                admin_chat_id,
                (
                    f"⚠️ Gagal menerapkan tiket {html.escape(ticket_id)} ke n8n:\n"
                    f"{html.escape(err_admin)}"
                ),
                cb_msg_id=cb_msg_id,
            )
            await _notify_automation_user_text(
                int(ticket.get("user_chat_id") or 0),
                (
                    f"⚠️ <b>Usulan Automasi Gagal Diterapkan ({html.escape(ticket_id)})</b>\n\n"
                    "Admin telah menyetujui usulan Anda, namun sistem gagal membangun/memverifikasi workflow di n8n.\n"
                    "Token Anda telah dikembalikan. Silakan perbaiki deskripsi alur dan ajukan ulang melalui ➕ Buat Automasi."
                ),
            )
    finally:
        db.close()


@router.post("/automation-admin-webhook")
async def automation_admin_telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(
        default=None,
        alias="X-Telegram-Bot-Api-Secret-Token",
    ),
    db: Session = Depends(get_db),
):
    expected_secret = (os.getenv("AUTOMATION_TELEGRAM_WEBHOOK_SECRET") or "").strip()
    if not expected_secret:
        raise HTTPException(status_code=403, detail="Webhook secret belum dikonfigurasi di server.")
    if not secrets.compare_digest((x_telegram_bot_api_secret_token or "").strip(), expected_secret):
        raise HTTPException(status_code=401, detail="Secret token webhook tidak valid.")

    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Payload tidak valid.")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Payload harus berupa objek.")

    if payload.get("edited_message") is not None:
        return {"ok": True, "ignored": True, "edited": True}

    update_id = payload.get("update_id")
    if isinstance(update_id, bool) or not isinstance(update_id, int):
        raise HTTPException(status_code=400, detail="Update ID tidak valid.")

    if not claim_telegram_bot_update(db, "automation_admin", update_id):
        return {"ok": True, "duplicate": True}

    auto_bot_token, admin_chat_id = _automation_admin_config()
    if not auto_bot_token or not admin_chat_id:
        return {"ok": True, "ignored": True}

    cb = payload.get("callback_query")
    if isinstance(cb, dict):
        cb_id = str(cb.get("id") or "")
        cb_data = str(cb.get("data") or "")
        cb_msg = cb.get("message") if isinstance(cb.get("message"), dict) else {}
        cb_chat = cb_msg.get("chat") if isinstance(cb_msg.get("chat"), dict) else {}
        cb_sender = cb.get("from") if isinstance(cb.get("from"), dict) else {}
        cb_chat_id = cb_chat.get("id")
        cb_sender_id = cb_sender.get("id")
        cb_msg_id = cb_msg.get("message_id")

        cb_auth_ok = (
            cb_chat.get("type") == "private"
            and isinstance(cb_chat_id, int)
            and not isinstance(cb_chat_id, bool)
            and isinstance(cb_sender_id, int)
            and not isinstance(cb_sender_id, bool)
            and str(cb_chat_id) == admin_chat_id
            and cb_sender_id == cb_chat_id
        )
        if not cb_auth_ok:
            await _answer_auto_callback(
                auto_bot_token, cb_id, "Anda tidak diizinkan menjalankan aksi ini.", True
            )
            return {"ok": True, "ignored": True}

        if not cb_data.startswith("auto_adm:"):
            return {"ok": True, "ignored": True}

        parts = cb_data.split(":")
        action = parts[1] if len(parts) > 1 else ""
        ticket_id = parts[2] if len(parts) > 2 else ""
        if action not in {"approve", "reject"} or not re.fullmatch(r"AUTO-[A-F0-9]{6}", ticket_id):
            await _answer_auto_callback(auto_bot_token, cb_id, "Aksi tidak dikenal.", True)
            return {"ok": True, "ignored": True}

        ticket = _auto_prop_get_ticket(ticket_id)
        if not ticket:
            await _answer_auto_callback(
                auto_bot_token, cb_id, "Tiket tidak ditemukan.", True
            )
            return {"ok": True, "not_found": True}

        if action == "approve":
            if not _auto_prop_transition_ticket(
                ticket_id, "PENDING_REVIEW", "PROCESSING_APPROVAL"
            ):
                latest = _auto_prop_get_ticket(ticket_id) or ticket
                await _answer_auto_callback(
                    auto_bot_token,
                    cb_id,
                    f"Tiket sudah berstatus {latest.get('status')}.",
                    True,
                )
                return {"ok": True, "already_processed": True}
            await _answer_auto_callback(
                auto_bot_token, cb_id, "Membangun & menerbitkan workflow ke n8n..."
            )
            task = asyncio.create_task(
                _run_automation_ticket_approval(
                    ticket_id, admin_chat_id, cb_msg_id, auto_bot_token
                )
            )
            _AUTOMATION_BG_TASKS.add(task)
            task.add_done_callback(_AUTOMATION_BG_TASKS.discard)
            await _notify_auto_admin_text(
                auto_bot_token,
                admin_chat_id,
                (
                    f"⏳ Tiket {html.escape(ticket_id)} sedang diproses "
                    "(membangun workflow & dry-run di latar belakang)..."
                ),
                cb_msg_id=cb_msg_id,
            )
            return {"ok": True, "approval_queued": True}

        if not _auto_prop_transition_ticket(ticket_id, "PENDING_REVIEW", "REJECTED"):
            latest = _auto_prop_get_ticket(ticket_id) or ticket
            await _answer_auto_callback(
                auto_bot_token,
                cb_id,
                f"Tiket sudah berstatus {latest.get('status')}.",
                True,
            )
            return {"ok": True, "already_processed": True}

        res_id = str(ticket.get("reservation_id") or "").strip()
        if res_id:
            try:
                from app.services.token_service import cancel_reservation

                cancel_reservation(db, res_id)
            except Exception as exc:
                db.rollback()
                print(
                    f"[automation-admin] gagal membatalkan reservasi {ticket_id}: {type(exc).__name__}",
                    flush=True,
                )
        await _answer_auto_callback(auto_bot_token, cb_id, "Usulan ditolak.")
        await _notify_auto_admin_text(
            auto_bot_token,
            admin_chat_id,
            (
                f"❌ DITOLAK — {html.escape(ticket_id)}\n\n"
                f"Pengusul: {html.escape(str(ticket.get('user_label') or ''))}\n"
                f"Deskripsi: {html.escape(str(ticket.get('spec_text') or '')[:1500])}"
            ),
            cb_msg_id=cb_msg_id,
        )
        await _notify_automation_user_text(
            int(ticket.get("user_chat_id") or 0),
            (
                f"❌ <b>Usulan Automasi Ditolak ({html.escape(ticket_id)})</b>\n\n"
                "Mohon maaf, usulan automasi Anda belum dapat disetujui oleh Admin.\n"
                "Silakan ajukan ulang dengan deskripsi alur yang lebih jelas melalui ➕ Buat Automasi."
            ),
        )
        return {"ok": True, "rejected": True}

    message = payload.get("message")
    if isinstance(message, dict):
        msg_chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
        msg_sender = message.get("from") if isinstance(message.get("from"), dict) else {}
        incoming_chat_id = msg_chat.get("id")
        msg_sender_id = msg_sender.get("id")
        msg_auth_ok = (
            msg_chat.get("type") == "private"
            and isinstance(incoming_chat_id, int)
            and not isinstance(incoming_chat_id, bool)
            and isinstance(msg_sender_id, int)
            and not isinstance(msg_sender_id, bool)
            and str(incoming_chat_id) == admin_chat_id
            and msg_sender_id == incoming_chat_id
        )
        text_msg = str(message.get("text") or "").strip()
        if msg_auth_ok and text_msg.startswith("/start"):
            try:
                await asyncio.to_thread(
                    _qa_bot_api_json,
                    auto_bot_token,
                    "sendMessage",
                    {
                        "chat_id": str(incoming_chat_id),
                        "text": (
                            "⚙️ OM.AI Automation Admin Bot Aktif\n\n"
                            f"Chat ID Anda: {html.escape(str(incoming_chat_id))}\n"
                            "Semua usulan dari tombol ➕ Buat Automasi pengguna akan masuk ke sini "
                            "untuk Anda setujui dan bangun otomatis ke n8n."
                        ),
                        "parse_mode": "HTML",
                    },
                )
            except Exception as exc:
                print(
                    f"[automation-admin] /start reply gagal: {type(exc).__name__}",
                    flush=True,
                )
    return {"ok": True}


@router.post("/qa-webhook")
async def qa_admin_telegram_webhook(
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(
        default=None,
        alias="X-Telegram-Bot-Api-Secret-Token",
    ),
    db: Session = Depends(get_db),
):
    qa_secret = (os.getenv("QA_TELEGRAM_WEBHOOK_SECRET") or "").strip()
    if (
        not qa_secret
        or not x_telegram_bot_api_secret_token
        or not secrets.compare_digest(x_telegram_bot_api_secret_token, qa_secret)
    ):
        raise HTTPException(status_code=403, detail="Webhook secret QA tidak valid.")

    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Payload tidak valid.")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Payload harus berupa objek.")

    if payload.get("edited_message") is not None:
        return {"ok": True, "ignored": True, "edited": True}

    update_id = payload.get("update_id")
    if isinstance(update_id, bool) or not isinstance(update_id, int):
        raise HTTPException(status_code=400, detail="Update ID tidak valid.")

    if not claim_telegram_bot_update(db, "qa_admin", update_id):
        return {"ok": True, "duplicate": True}

    qa_token, admin_chat_id = _qa_admin_config()
    if not qa_token or not admin_chat_id:
        return {"ok": True, "ignored": True}

    async def _reply_admin(payload_data: dict) -> None:
        try:
            await asyncio.to_thread(_qa_bot_api_json, qa_token, "sendMessage", payload_data)
        except Exception as exc:
            print(f"[qa-bridge] gagal mengirim pesan admin: {type(exc).__name__}", flush=True)

    async def _answer_cb(cb_id_val: str, text: str, show_alert: bool = False) -> None:
        if not cb_id_val:
            return
        try:
            await asyncio.to_thread(
                _qa_bot_api_json,
                qa_token,
                "answerCallbackQuery",
                {
                    "callback_query_id": cb_id_val,
                    "text": text,
                    "show_alert": bool(show_alert),
                },
            )
        except Exception as exc:
            print(f"[qa-bridge] answerCallbackQuery gagal: {type(exc).__name__}", flush=True)

    cb = payload.get("callback_query")
    if isinstance(cb, dict):
        cb_id = str(cb.get("id") or "")
        cb_data = str(cb.get("data") or "")
        cb_msg = cb.get("message") if isinstance(cb.get("message"), dict) else {}
        cb_chat = cb_msg.get("chat") if isinstance(cb_msg.get("chat"), dict) else {}
        cb_sender = cb.get("from") if isinstance(cb.get("from"), dict) else {}
        cb_chat_id = cb_chat.get("id")
        cb_sender_id = cb_sender.get("id")
        cb_auth_ok = (
            cb_chat.get("type") == "private"
            and isinstance(cb_chat_id, int)
            and not isinstance(cb_chat_id, bool)
            and isinstance(cb_sender_id, int)
            and not isinstance(cb_sender_id, bool)
            and str(cb_chat_id) == admin_chat_id
            and cb_sender_id == cb_chat_id
        )
        if not cb_auth_ok:
            await _answer_cb(cb_id, "Anda tidak diizinkan menjalankan aksi ini.", True)
            return {"ok": True, "ignored": True}

        if cb_data.startswith("qa_admin:"):
            parts = cb_data.split(":")
            action = parts[1] if len(parts) > 1 else ""
            if action == "reply" and len(parts) > 2 and parts[2].lstrip("-").isdigit():
                target_uid = int(parts[2])
                target_name = _qa_get_user_name(target_uid)
                _qa_set_admin_reply_target(admin_chat_id, target_uid)
                await _answer_cb(cb_id, f"Membalas {target_name}")
                await _reply_admin(
                    {
                        "chat_id": admin_chat_id,
                        "text": f"✍️ Ketik balasan untuk {html.escape(target_name)} (#ID:{target_uid}):",
                        "parse_mode": "HTML",
                        "reply_markup": {
                            "force_reply": True,
                            "selective": True,
                            "input_field_placeholder": f"Tulis balasan untuk {target_name}...",
                        },
                    }
                )
            elif action == "cancel":
                _qa_set_admin_reply_target(admin_chat_id, None)
                await _answer_cb(cb_id, "Mode balas dibatalkan.")
            else:
                await _answer_cb(cb_id, "Aksi tidak dikenal.", True)
        return {"ok": True}

    message = payload.get("message")
    if not isinstance(message, dict):
        return {"ok": True, "ignored": True}

    msg_chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
    msg_sender = message.get("from") if isinstance(message.get("from"), dict) else {}
    incoming_chat_val = msg_chat.get("id")
    msg_sender_id = msg_sender.get("id")
    msg_auth_ok = (
        msg_chat.get("type") == "private"
        and isinstance(incoming_chat_val, int)
        and not isinstance(incoming_chat_val, bool)
        and isinstance(msg_sender_id, int)
        and not isinstance(msg_sender_id, bool)
        and str(incoming_chat_val) == admin_chat_id
        and msg_sender_id == incoming_chat_val
    )
    if not msg_auth_ok:
        return {"ok": True, "ignored": True}

    incoming_chat_id = str(incoming_chat_val)
    text = str(message.get("text") or message.get("caption") or "").strip()

    if text.startswith("/start"):
        await _reply_admin(
            {
                "chat_id": incoming_chat_id,
                "text": (
                    "🤖 OM.AI Admin Q&A Bot Aktif\n\n"
                    f"Chat ID Anda: {html.escape(incoming_chat_id)}\n"
                    "Semua pesan dari menu Kontak Admin pengguna akan diteruskan ke sini. "
                    "Cukup Reply pesan pengguna untuk mengirim balasan langsung ke akun Telegram mereka."
                ),
                "parse_mode": "HTML",
            }
        )
        return {"ok": True}

    replied_msg = message.get("reply_to_message")
    target_user_chat_id = (
        _qa_lookup_user_chat_id(incoming_chat_id, replied_msg)
        if isinstance(replied_msg, dict)
        else None
    )
    if target_user_chat_id:
        _qa_set_admin_reply_target(incoming_chat_id, None)
    else:
        target_user_chat_id = _qa_pop_admin_reply_target(incoming_chat_id)

    if not target_user_chat_id:
        state = _qa_load_state()
        last_uid = state.get("last_user_chat_id")
        hint_payload: dict = {
            "chat_id": incoming_chat_id,
            "text": "ℹ️ Klik tombol ↩️ Balas Pengguna di bawah (atau klik kanan/geser pesan pengguna lalu pilih Reply) untuk membalas.",
            "parse_mode": "HTML",
        }
        if last_uid:
            last_name = _qa_get_user_name(int(last_uid))
            hint_payload["reply_markup"] = {
                "inline_keyboard": [[
                    {"text": f"↩️ Balas {last_name}", "callback_data": f"qa_admin:reply:{int(last_uid)}"}
                ]]
            }
        await _reply_admin(hint_payload)
        return {"ok": True}

    reply_btn = {
        "inline_keyboard": [[
            {"text": "✉️ Balas Admin", "callback_data": "qa_support:start"}
        ]]
    }

    try:
        doc = message.get("document")
        photos = message.get("photo")
        if isinstance(doc, dict) and doc.get("file_id") and qa_token and OMAI_TELEGRAM_BOT_TOKEN:
            fbytes, fname = await asyncio.to_thread(
                _qa_download_tg_file, qa_token, str(doc["file_id"])
            )
            orig_name = str(doc.get("file_name") or fname)
            cap = f"📩 Balasan Admin OM.AI:\n\n{html.escape(text)}" if text else "📩 Balasan Admin OM.AI"
            await asyncio.to_thread(
                _qa_send_multipart,
                OMAI_TELEGRAM_BOT_TOKEN,
                "sendDocument",
                target_user_chat_id,
                "document",
                orig_name,
                fbytes,
                caption=cap,
                reply_markup=reply_btn,
            )
        elif isinstance(photos, list) and photos and qa_token and OMAI_TELEGRAM_BOT_TOKEN:
            best = max(photos, key=lambda x: int(x.get("file_size") or 0))
            fbytes, fname = await asyncio.to_thread(
                _qa_download_tg_file, qa_token, str(best["file_id"])
            )
            cap = f"📩 Balasan Admin OM.AI:\n\n{html.escape(text)}" if text else "📩 Balasan Admin OM.AI"
            await asyncio.to_thread(
                _qa_send_multipart,
                OMAI_TELEGRAM_BOT_TOKEN,
                "sendPhoto",
                target_user_chat_id,
                "photo",
                fname,
                fbytes,
                caption=cap,
                reply_markup=reply_btn,
            )
        else:
            await _send_raw_telegram_method(
                "sendMessage",
                {
                    "chat_id": target_user_chat_id,
                    "text": f"📩 Balasan Admin OM.AI:\n\n{html.escape(text)}",
                    "parse_mode": "HTML",
                    "reply_markup": reply_btn,
                },
            )

        await _reply_admin(
            {
                "chat_id": incoming_chat_id,
                "text": "✅ Balasan terkirim ke pengguna.",
                "reply_to_message_id": message.get("message_id"),
            }
        )
    except Exception as exc:
        print(
            f"[qa-bridge] Gagal mengirim balasan Admin ke user {target_user_chat_id}: {type(exc).__name__}",
            flush=True,
        )
        await _reply_admin(
            {
                "chat_id": incoming_chat_id,
                "text": "⚠️ Gagal mengirim balasan ke pengguna. Detail teknis dicatat di log server.",
            }
        )
    return {"ok": True}
