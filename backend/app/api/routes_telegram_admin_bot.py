"""Webhook Bot Admin Telegram (@OMAI_admin_bot) — Admin + File Pribadi User.

Bot ini berperan ganda:
1. Bot admin (perintah operasional) untuk role=admin.
2. Bot kerja pribadi user untuk mengelola file sendiri (PDF, DOCX, dll.)
   melalui perintah /files, /download, /delete, /saldo tanpa parameter email.

Akses dibagi:
- Semua user yang sudah link via /start bisa gunakan perintah pribadi.
- Perintah admin (/broadcast, /topup, /set_paket, /dm, /users_tg, /cek_user,
  /expiring, /stats, /health) serta /files /download /delete dengan parameter
  email hanya untuk role=admin.
"""

import asyncio
import logging
import secrets
import shutil
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from app.core.config import (
    OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
    OMAI_ADMIN_TELEGRAM_BOT_USERNAME,
    OMAI_ADMIN_TELEGRAM_CHAT_IDS,
    OMAI_ADMIN_TELEGRAM_WEBHOOK_SECRET,
    OMAI_TELEGRAM_BOT_TOKEN,
)
from app.api.routes_files import ALLOWED_EXT, MAX_SIZE, _user_dir, extract_text
from app.models.admin_action_log import AdminActionLog  # noqa: F401
from app.models.database import get_db
from app.models.subscription import (
    SubscriptionPlan,
    TokenTransaction,
    TokenWallet,
    UserSubscription,
)
from app.models.telegram_central_link import TelegramCentralLink
from app.models.token_usage import TokenUsage
from app.models.user import User
from app.services.storage_service import (
    calculate_storage_usage,
    get_storage_policy,
    user_storage_lock,
)
from app.services.workspace_service import (
    WorkspaceError,
    _validated_user_dir,
    find_file_by_id,
    _unlink_workspace_file,
)

logger = logging.getLogger(__name__)
WIT_TZ = ZoneInfo("Asia/Jayapura")

router = APIRouter(
    prefix="/api/v1/telegram-admin",
    tags=["telegram-admin"],
)

ADMIN_USERNAME = (OMAI_ADMIN_TELEGRAM_BOT_USERNAME or "OMAI_admin_bot").lstrip("@")

HELP_TEXT_ADMIN = (
    f"🛡️ **PANEL ADMIN @{ADMIN_USERNAME}**\n\n"
    "Perintah Admin (khusus role=admin):\n"
    "• `/users_tg` — Daftar user terhubung Telegram\n"
    "• `/broadcast <pesan>` (atau `/bc`) — Kirim ke semua user\n"
    "• `/dm <email|tg_id> <pesan>` (atau `/pesan`) — Pesan privat ke 1 user\n"
    "• `/cek_user <email>` — Detail akun, paket, saldo & Telegram\n"
    "• `/topup <email> <jumlah_token>` — Tambah/kurangi saldo token\n"
    "• `/set_paket <email> <kode_paket>` — Aktifkan paket langganan\n"
    "• `/expiring [hari]` — Langganan akan habis\n"
    "• `/stats` — Ringkasan statistik sistem\n"
    "• `/health` — Status database, disk & bot\n\n"
    "Manajemen File User (admin):\n"
    "• `/files <email>` — Daftar file user lain\n"
    "• `/download <email> <id_file>` — Unduh file user lain\n"
    "• `/delete <email> <id_file>` — Hapus file user lain\n\n"
    "Perintah Pribadi (semua user terlink):\n"
    "• `/files` — Daftar file sendiri\n"
    "• `/download <id_file>` — Unduh file sendiri\n"
    "• `/delete <id_file>` — Hapus file sendiri\n"
    "• `/saldo` — Cek saldo token & paket\n"
    "• `/start <kode>` — Hubungkan akun Telegram ini\n"
    "• `/help` — Tampilkan bantuan ini\n"
)

HELP_TEXT_USER = (
    f"🤖 **@{ADMIN_USERNAME} — Bot Kerja Pribadi**\n\n"
    "Manajemen File Sendiri:\n"
    "• `/files` — Daftar file tersimpan (PDF, DOCX, dll.)\n"
    "• `/download <id_file>` — Unduh file (dengan preview teks)\n"
    "• `/delete <id_file>` — Hapus file permanen\n\n"
    "Info Akun:\n"
    "• `/saldo` — Cek saldo token & paket langganan\n"
    "• `/start <kode>` — Hubungkan akun ONE MASTER AI Anda\n"
    "• `/help` — Tampilkan bantuan ini\n\n"
    "Catatan: Hubungkan dulu akun Anda melalui tautan pengaitan dari halaman "
    "pengaturan ONE MASTER AI (web), lalu kirim `/start <kode>` di sini."
)

ADMIN_ONLY_COMMANDS = {
    "/broadcast", "/bc", "/dm", "/pesan", "/cek_user", "/topup",
    "/set_paket", "/expiring", "/stats", "/health", "/users_tg",
}

ADMIN_FILE_COMMANDS_WITH_EMAIL = {"/files", "/download", "/delete"}


def _set_admin_commands(token: str) -> None:
    """Daftarkan perintah di menu otomatis Telegram (best-effort)."""
    if not token:
        return
    commands = [
        {"command": "start", "description": "Hubungkan akun & tampilkan bantuan"},
        {"command": "help", "description": "Daftar perintah bot"},
        {"command": "files", "description": "Daftar file tersimpan"},
        {"command": "download", "description": "Unduh file (gunakan ID)"},
        {"command": "delete", "description": "Hapus file (gunakan ID)"},
        {"command": "saldo", "description": "Cek saldo token & paket"},
    ]
    # Admin-only commands are not registered as bot commands (appear in help text only)
    try:
        httpx.post(
            f"https://api.telegram.org/bot{token}/setMyCommands",
            json={"commands": commands},
            timeout=10.0,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Gagal setMyCommands bot: %s", exc)


def _now_wit_naive() -> datetime:
    return datetime.now(WIT_TZ).replace(tzinfo=None)


async def _tg_send(bot_token: str, chat_id: int, text_msg: str) -> tuple[bool, str]:
    if not bot_token:
        logger.error("_tg_send: Token bot belum dikonfigurasi.")
        return False, "Token bot belum dikonfigurasi."
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text_msg[:4000],
        "disable_web_page_preview": True,
    }
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            res = await client.post(url, json=payload)
            if res.status_code == 200 and res.json().get("ok"):
                return True, "ok"
            err = f"HTTP {res.status_code}: {res.text[:160]}"
            logger.error("_tg_send gagal ke chat_id=%s: %s", chat_id, err)
            return False, err
    except Exception as exc:
        logger.error("_tg_send exception ke chat_id=%s: %s", chat_id, str(exc))
        return False, str(exc)


async def _tg_send_document(
    bot_token: str, chat_id: int, path: Path, original_name: str
) -> tuple[bool, str]:
    """Kirim dokumen asli ke user/admin via Telegram."""
    if not bot_token:
        return False, "Token bot belum dikonfigurasi."
    url = f"https://api.telegram.org/bot{bot_token}/sendDocument"
    try:
        async with httpx.AsyncClient(timeout=45.0) as client:
            with path.open("rb") as fh:
                res = await client.post(
                    url,
                    data={"chat_id": str(chat_id)},
                    files={
                        "document": (
                            Path(original_name).name[:120],
                            fh,
                            "application/octet-stream",
                        )
                    },
                )
            if res.status_code == 200 and res.json().get("ok"):
                return True, "ok"
            return False, f"HTTP {res.status_code}: {res.text[:160]}"
    except Exception as exc:
        return False, str(exc)


def _is_whitelisted_admin_tg_id(tg_user_id: int) -> bool:
    raw = str(OMAI_ADMIN_TELEGRAM_CHAT_IDS or "")
    allowed = {x.strip() for x in raw.split(",") if x.strip().isdigit()}
    return str(tg_user_id) in allowed


def _get_linked_user(db: Session, tg_user_id: int) -> User | None:
    """Cari user yang Telegram-nya sudah di-link ke akun ini via TelegramCentralLink."""
    link = (
        db.query(TelegramCentralLink)
        .filter(
            TelegramCentralLink.telegram_user_id == tg_user_id,
            TelegramCentralLink.is_active.is_(True),
        )
        .first()
    )
    if link is None:
        return None
    return db.get(User, link.user_id)


def _is_admin_user(db: Session, tg_user_id: int) -> bool:
    """True jika TG ID adalah admin (whitelist atau via TelegramCentralLink role=admin)."""
    if _is_whitelisted_admin_tg_id(tg_user_id):
        return True
    row = (
        db.query(User)
        .join(TelegramCentralLink, TelegramCentralLink.user_id == User.id)
        .filter(
            TelegramCentralLink.telegram_user_id == tg_user_id,
            TelegramCentralLink.is_active.is_(True),
        )
        .first()
    )
    return bool(row and (getattr(row, "role", "") or "").strip().lower() == "admin")


def _get_or_create_wallet(db: Session, user_id: str) -> TokenWallet:
    wallet = db.query(TokenWallet).filter(TokenWallet.user_id == user_id).first()
    if not wallet:
        wallet = TokenWallet(
            user_id=user_id,
            topup_balance=0,
            updated_at=_now_wit_naive(),
        )
        db.add(wallet)
        db.flush()
    return wallet


def _log_admin_action(
    db: Session,
    action: str,
    target_email: str | None = None,
    detail: str = "",
    admin_user_id: str | None = None,
    admin_tg_id: int | None = None,
) -> None:
    try:
        db.add(
            AdminActionLog(
                admin_user_id=admin_user_id,
                admin_tg_id=admin_tg_id,
                action=action,
                target_email=(target_email or None),
                detail=detail[:2000],
                created_at=datetime.utcnow(),
            )
        )
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.warning("Gagal menulis audit log aksi=%s: %s", action, exc)


ADMIN_ACTION_RATE_LIMIT = {
    "/broadcast": (10, 3600),
    "/topup": (20, 3600),
    "/set_paket": (20, 3600),
    "/dm": (30, 3600),
    "/files": (30, 3600),
    "/download": (30, 3600),
    "/delete": (30, 3600),
}


def _check_admin_rate_limit(db: Session, action: str, admin_tg_id: int) -> str | None:
    limit = ADMIN_ACTION_RATE_LIMIT.get(action)
    if not limit:
        return None
    max_calls, window = limit
    cutoff = datetime.utcnow() - timedelta(seconds=window)
    count = (
        db.query(func.count(AdminActionLog.id))
        .filter(
            AdminActionLog.action == action,
            AdminActionLog.admin_tg_id == admin_tg_id,
            AdminActionLog.created_at >= cutoff,
        )
        .scalar()
        or 0
    )
    if count >= max_calls:
        return f"⏳ Batas {action}/{window} detik tercapai ({count}/{max_calls}). Coba beberapa saat lagi."
    return None


def _lookup_user_by_email(db: Session, email: str) -> User | None:
    return db.query(User).filter(func.lower(User.email) == email.lower()).first()


def _list_user_files(user_dir: Path) -> list[dict]:
    entries = []
    if not user_dir.exists():
        return entries
    for path in sorted(user_dir.iterdir(), key=lambda item: item.stat().st_mtime, reverse=True):
        if not path.is_file():
            continue
        if not path.stem.isalnum():
            continue
        if path.name.endswith(".name.txt") or path.name.endswith(".extract.txt"):
            continue
        name_path = user_dir / f"{path.stem}.name.txt"
        original_name = (
            name_path.read_text(encoding="utf-8", errors="ignore").strip()
            if name_path.is_file()
            else path.name
        )
        entries.append(
            {
                "id": path.stem,
                "name": original_name[:120],
                "size": path.stat().st_size,
                "path": path,
            }
        )
    return entries


@router.post("/webhook")
async def telegram_admin_webhook(
    request: Request,
    db: Session = Depends(get_db),
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
) -> dict[str, Any]:
    _admin_secret = (OMAI_ADMIN_TELEGRAM_WEBHOOK_SECRET or "").strip()
    if not _admin_secret:
        raise HTTPException(status_code=403, detail="Webhook secret belum dikonfigurasi di server.")
    if not x_telegram_bot_api_secret_token or not secrets.compare_digest(
        x_telegram_bot_api_secret_token.strip(), _admin_secret
    ):
        raise HTTPException(status_code=403, detail="Invalid webhook secret")

    update = await request.json()
    msg = update.get("message") or update.get("edited_message")
    if not isinstance(msg, dict):
        return {"ok": True}

    chat = msg.get("chat") or {}
    sender = msg.get("from") or {}
    chat_id = chat.get("id")
    tg_user_id = sender.get("id")
    text_in = (msg.get("text") or "").strip()

    if not chat_id or not tg_user_id or not text_in:
        return {"ok": True}

    # Cek apakah user sudah terlink (via TelegramCentralLink)
    linked_user = _get_linked_user(db, int(tg_user_id))
    is_admin = _is_admin_user(db, int(tg_user_id))

    parts = text_in.split(None, 1)
    cmd = parts[0].split("@", 1)[0].lower()
    arg_str = parts[1].strip() if len(parts) > 1 else ""
    logger.info("WEBHOOK cmd=%s tg_user_id=%s chat_id=%s linked=%s admin=%s", cmd, tg_user_id, chat_id, bool(linked_user), is_admin)

    # =====================================================================
    # /start — Link akun Telegram ke akun ONE MASTER AI
    # =====================================================================
    if cmd == "/start":
        code = parts[1].strip() if len(parts) == 2 else ""
        if not code:
            if linked_user is None:
                await _tg_send(
                    OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                    int(chat_id),
                    "Silakan hubungkan akun Anda terlebih dahulu.\n"
                    "Buka halaman pengaturan ONE MASTER AI (web), salin kode pengaitan "
                    "Telegram, lalu kirim di sini dengan format:\n/start <kode>",
                )
            else:
                await _tg_send(
                    OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                    int(chat_id),
                    f"Akun Anda sudah terhubung: {linked_user.email}\n"
                    f"Role: {linked_user.role}\nKetik /help untuk daftar perintah.",
                )
            return {"ok": True}

        if len(code) > 64:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "Kode pengaitan terlalu panjang.",
            )
            return {"ok": True}

        supplied_hash = hashlib.sha256(code.encode()).hexdigest()
        link_row = (
            db.query(TelegramCentralLink)
            .filter(
                TelegramCentralLink.link_code_hash == supplied_hash,
                TelegramCentralLink.link_code_expires_at is not None,
                TelegramCentralLink.link_code_expires_at > datetime.utcnow(),
                TelegramCentralLink.is_active.is_(True),
            )
            .first()
        )

        if link_row is None:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "❌ Kode pengaitan tidak valid atau sudah kedaluwarsa. "
                "Silakan ambil kode baru dari halaman pengaturan web.",
            )
            return {"ok": True}

        # Pastikan TG ID ini belum di-link ke akun lain
        existing_link = (
            db.query(TelegramCentralLink)
            .filter(
                TelegramCentralLink.telegram_user_id == tg_user_id,
                TelegramCentralLink.is_active.is_(True),
            )
            .first()
        )
        if existing_link and existing_link.user_id != link_row.user_id:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "❌ Telegram ID ini sudah di-link ke akun lain. "
                "Putuskan dulu di akun lama.",
            )
            return {"ok": True}

        link_row.telegram_user_id = tg_user_id
        username = sender.get("username")
        link_row.telegram_username = username[:64] if isinstance(username, str) else None
        link_row.linked_at = datetime.utcnow()
        link_row.is_active = True
        link_row.link_code_hash = None
        link_row.link_code_encrypted = None
        link_row.link_code_expires_at = None
        db.commit()

        await _tg_send(
            OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
            int(chat_id),
            f"✅ Akun Telegram berhasil di-link dengan {link_row.user.email}.\n"
            f"Role: {link_row.user.role}\nKetik /help untuk daftar perintah.",
        )
        return {"ok": True}

    # =====================================================================
    # /help — Tampilkan bantuan sesuai status
    # =====================================================================
    if cmd == "/help":
        if linked_user is None:
            await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), HELP_TEXT_USER)
        elif is_admin:
            await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), HELP_TEXT_ADMIN)
        else:
            await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), HELP_TEXT_USER)
        return {"ok": True}

    # =====================================================================
    # Tidak ada link — tolak semua perintah kecuali /start dan /help
    # =====================================================================
    if linked_user is None:
        await _tg_send(
            OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
            int(chat_id),
            "⛔ Akun belum terhubung. Kirim /start untuk melihat cara menghubungkan.",
        )
        return {"ok": True}

    # =====================================================================
    # Admin-only commands — tolak jika bukan admin
    # =====================================================================
    if cmd in ADMIN_ONLY_COMMANDS and not is_admin:
        await _tg_send(
            OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
            int(chat_id),
            "⛔ Perintah ini khusus admin ONE MASTER AI.",
        )
        return {"ok": True}

    # =====================================================================
    # Perintah file dengan parameter email — admin only
    # =====================================================================
    if cmd in ADMIN_FILE_COMMANDS_WITH_EMAIL and not arg_str:
        # Tanpa parameter email → treated as personal command below
        pass

    # =====================================================================
    # PERSONAL FILE COMMANDS (no email parameter) — any linked user
    # =====================================================================

    if cmd == "/files" and not arg_str:
        rate_err = _check_admin_rate_limit(db, "/files", int(tg_user_id))
        if rate_err:
            await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), rate_err)
            return {"ok": True}

        try:
            user_dir = _validated_user_dir(linked_user.id)
        except WorkspaceError:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "❌ Direktori penyimpanan tidak dapat diakses.",
            )
            return {"ok": True}

        entries = _list_user_files(user_dir)
        _log_admin_action(
            db, action="/files", target_email=linked_user.email,
            detail=f"listed={len(entries)}", admin_user_id=linked_user.id,
            admin_tg_id=int(tg_user_id),
        )

        if not entries:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "📁 Tidak ada file tersimpan. Kirim file PDF/DOCX/etc. ke bot ini atau lewat web.",
            )
            return {"ok": True}

        lines = [f"📁 FILE ANDA ({len(entries)} file):\n"]
        for i, e in enumerate(entries[:30], start=1):
            size_kb = e["size"] / 1024
            ext = Path(e["name"]).suffix.lower()
            icon = "📄" if ext in {".pdf", ".docx"} else "📎"
            lines.append(f"{i}. {icon} {e['name']}\n   ID: {e['id']} | {size_kb:.1f} KB")
        if len(entries) > 30:
            lines.append(f"\n...dan {len(entries) - 30} file lainnya.")
        lines.append("\nUnduh: /download ID_FILE · Hapus: /delete ID_FILE")
        await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), "\n".join(lines))
        return {"ok": True}

    if cmd == "/download":
        if not arg_str:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "Format: /download <id_file>\nContoh: /download 1a2b3c4d",
            )
            return {"ok": True}

        file_id = arg_str.strip().lower()

        rate_err = _check_admin_rate_limit(db, "/download", int(tg_user_id))
        if rate_err:
            await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), rate_err)
            return {"ok": True}

        if len(file_id) != 12 or any(c not in "0123456789abcdef" for c in file_id):
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "❌ Format ID file tidak valid (12 karakter hex).",
            )
            return {"ok": True}

        try:
            original = find_file_by_id(linked_user.id, file_id)
            user_dir = _validated_user_dir(linked_user.id)
        except WorkspaceError:
            original = None

        if original is None:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "❌ File tidak ditemukan atau ID tidak valid.",
            )
            return {"ok": True}

        name_path = user_dir / f"{file_id}.name.txt"
        original_name = (
            name_path.read_text(encoding="utf-8", errors="ignore").strip()
            if name_path.is_file()
            else original.name
        )
        file_size = original.stat().st_size
        ext = Path(original_name).suffix.lower()

        _log_admin_action(
            db, action="/download", target_email=linked_user.email,
            detail=f"file_id={file_id} name={original_name}",
            admin_user_id=linked_user.id, admin_tg_id=int(tg_user_id),
        )

        if ext in {".pdf", ".docx"}:
            extracted = extract_text(original, ext)
            preview = extracted[:2000] if extracted else "(tidak ada teks yang dapat diekstrak)"
            preview_msg = (
                f"📄 **Preview:** {original_name}\n"
                f"• ID: {file_id}\n• Ukuran: {file_size} byte\n"
                f"• Tipe: {ext}\n\n**Isi (2000 karakter pertama):**\n{preview}"
            )
            await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), preview_msg)

        ok, err = await _tg_send_document(
            OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), original, original_name
        )
        if ok:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                f"✅ File terkirim: {original_name}",
            )
        else:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                f"❌ Gagal mengirim file: {err}",
            )
        return {"ok": True}

    if cmd == "/delete":
        if not arg_str:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "Format: /delete <id_file>\nContoh: /delete 1a2b3c4d",
            )
            return {"ok": True}

        file_id = arg_str.strip().lower()

        rate_err = _check_admin_rate_limit(db, "/delete", int(tg_user_id))
        if rate_err:
            await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), rate_err)
            return {"ok": True}

        if len(file_id) != 12 or any(c not in "0123456789abcdef" for c in file_id):
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "❌ Format ID file tidak valid (12 karakter hex).",
            )
            return {"ok": True}

        with user_storage_lock(linked_user.id):
            try:
                original = find_file_by_id(linked_user.id, file_id)
                user_dir = _validated_user_dir(linked_user.id)
            except WorkspaceError:
                original = None

            if original is None:
                reply = "❌ File tidak ditemukan atau ID tidak valid."
            else:
                name_path = user_dir / f"{file_id}.name.txt"
                original_name = (
                    name_path.read_text(encoding="utf-8", errors="ignore").strip()
                    if name_path.is_file()
                    else original.name
                )
                targets = [
                    original.parent / f"{file_id}.extract.txt",
                    original.parent / f"{file_id}.name.txt",
                    original,
                ]
                try:
                    for target in targets:
                        _unlink_workspace_file(user_dir, target)
                    reply = f"✅ File berhasil dihapus: {original_name}"
                except OSError:
                    reply = (
                        "❌ Penghapusan file tidak selesai dengan aman. "
                        "Hubungi administrator."
                    )

        _log_admin_action(
            db, action="/delete", target_email=linked_user.email,
            detail=f"file_id={file_id}", admin_user_id=linked_user.id,
            admin_tg_id=int(tg_user_id),
        )
        await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), reply)
        return {"ok": True}

    # =====================================================================
    # /saldo — Cek saldo & paket (personal)
    # =====================================================================
    if cmd == "/saldo":
        rate_err = _check_admin_rate_limit(db, "/saldo", int(tg_user_id))
        if rate_err:
            await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), rate_err)
            return {"ok": True}

        wallet = db.query(TokenWallet).filter(TokenWallet.user_id == linked_user.id).first()
        topup_bal = int(wallet.topup_balance or 0) if wallet else 0

        now = _now_wit_naive()
        sub_row = (
            db.query(UserSubscription, SubscriptionPlan)
            .join(SubscriptionPlan, UserSubscription.plan_id == SubscriptionPlan.id)
            .filter(UserSubscription.user_id == linked_user.id)
            .order_by(UserSubscription.current_period_end.desc())
            .first()
        )
        if sub_row:
            sub, plan = sub_row
            is_curr = sub.status == "active" and sub.current_period_end > now
            sisa_hari = max(0, (sub.current_period_end - now).days) if is_curr else 0
            paket_info = (
                f"{plan.name} ({plan.code}) — {'Aktif' if is_curr else sub.status}, "
                f"sisa {sisa_hari} hari"
            )
        else:
            paket_info = "Tidak ada langganan"

        reply = (
            f"💰 **Saldo & Paket**\n\n"
            f"• Email: {linked_user.email}\n"
            f"• Role: {linked_user.role}\n"
            f"• Saldo Token: {topup_bal:,}\n"
            f"• Paket: {paket_info}"
        )
        await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), reply)
        return {"ok": True}

    # =====================================================================
    # ADMIN COMMANDS WITH EMAIL PARAMETER (/files <email>, /download, /delete)
    # =====================================================================

    if cmd in ADMIN_FILE_COMMANDS_WITH_EMAIL:
        # These require email parameter + admin status (already checked above)
        dl_parts = arg_str.split(None, 1)
        if len(dl_parts) < 2:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                f"Format: /{cmd[1:]} <email> <id_file>\nContoh: /{cmd[1:]} user@gmail.com 1a2b3c4d",
            )
            return {"ok": True}

        target_email, target_id = dl_parts[0].strip(), dl_parts[1].strip().lower()

        rate_err = _check_admin_rate_limit(db, cmd, int(tg_user_id))
        if rate_err:
            await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), rate_err)
            return {"ok": True}

        target_user = _lookup_user_by_email(db, target_email)
        if target_user is None:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                f"❌ User '{target_email}' tidak ditemukan.",
            )
            return {"ok": True}

        if len(target_id) != 12 or any(c not in "0123456789abcdef" for c in target_id):
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "❌ Format ID file tidak valid (12 karakter hex).",
            )
            return {"ok": True}

        try:
            original = find_file_by_id(target_user.id, target_id)
            user_dir = _validated_user_dir(target_user.id)
        except WorkspaceError:
            original = None

        if cmd == "/files":
            # List another user's files
            entries = _list_user_files(user_dir)
            _log_admin_action(
                db, action="/files", target_email=target_email,
                detail=f"listed={len(entries)} by admin", admin_user_id=linked_user.id,
                admin_tg_id=int(tg_user_id),
            )
            if not entries:
                await _tg_send(
                    OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                    int(chat_id),
                    f"📁 Tidak ada file untuk user '{target_email}'.",
                )
                return {"ok": True}
            lines = [f"📁 FILE USER: {target_email} ({len(entries)} file):\n"]
            for i, e in enumerate(entries[:30], start=1):
                size_kb = e["size"] / 1024
                ext = Path(e["name"]).suffix.lower()
                icon = "📄" if ext in {".pdf", ".docx"} else "📎"
                lines.append(f"{i}. {icon} {e['name']}\n   ID: {e['id']} | {size_kb:.1f} KB")
            if len(entries) > 30:
                lines.append(f"\n...dan {len(entries) - 30} file lainnya.")
            await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), "\n".join(lines))
            return {"ok": True}

        if original is None:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "❌ File tidak ditemukan atau ID tidak valid untuk user tersebut.",
            )
            return {"ok": True}

        name_path = user_dir / f"{target_id}.name.txt"
        original_name = (
            name_path.read_text(encoding="utf-8", errors="ignore").strip()
            if name_path.is_file()
            else original.name
        )
        file_size = original.stat().st_size
        ext = Path(original_name).suffix.lower()

        _log_admin_action(
            db, action=cmd, target_email=target_email,
            detail=f"file_id={target_id} name={original_name} by admin",
            admin_user_id=linked_user.id, admin_tg_id=int(tg_user_id),
        )

        if cmd == "/download":
            if ext in {".pdf", ".docx"}:
                extracted = extract_text(original, ext)
                preview = extracted[:2000] if extracted else "(tidak ada teks yang dapat diekstrak)"
                preview_msg = (
                    f"📄 **Preview:** {original_name}\n"
                    f"• User: {target_email}\n• ID: {target_id}\n"
                    f"• Ukuran: {file_size} byte\n"
                    f"• Tipe: {ext}\n\n**Isi (2000 karakter pertama):**\n{preview}"
                )
                await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), preview_msg)

            ok, err = await _tg_send_document(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), original, original_name
            )
            if ok:
                await _tg_send(
                    OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                    int(chat_id),
                    f"✅ File terkirim: {original_name}",
                )
            else:
                await _tg_send(
                    OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                    int(chat_id),
                    f"❌ Gagal mengirim file: {err}",
                )
            return {"ok": True}

        if cmd == "/delete":
            with user_storage_lock(target_user.id):
                try:
                    original = find_file_by_id(target_user.id, target_id)
                    user_dir = _validated_user_dir(target_user.id)
                except WorkspaceError:
                    original = None

                if original is None:
                    reply = "❌ File tidak ditemukan atau ID tidak valid."
                else:
                    name_path = user_dir / f"{target_id}.name.txt"
                    original_name = (
                        name_path.read_text(encoding="utf-8", errors="ignore").strip()
                        if name_path.is_file()
                        else original.name
                    )
                    targets = [
                        original.parent / f"{target_id}.extract.txt",
                        original.parent / f"{target_id}.name.txt",
                        original,
                    ]
                    try:
                        for target in targets:
                            _unlink_workspace_file(user_dir, target)
                        reply = f"✅ File berhasil dihapus: {original_name}"
                    except OSError:
                        reply = (
                            "❌ Penghapusan tidak selesai dengan aman. "
                            "Hubungi administrator."
                        )
            await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), reply)
            return {"ok": True}

    # =====================================================================
    # EXISTING ADMIN OPERATIONAL COMMANDS
    # =====================================================================

    if cmd == "/users_tg":
        rows = (
            db.query(User, TelegramCentralLink)
            .join(TelegramCentralLink, TelegramCentralLink.user_id == User.id)
            .filter(
                TelegramCentralLink.is_active.is_(True),
                TelegramCentralLink.telegram_user_id.isnot(None),
            )
            .order_by(User.email.asc())
            .all()
        )
        if not rows:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "Belum ada user yang terhubung ke bot Telegram.",
            )
            return {"ok": True}
        lines = [f"👥 User Terhubung Telegram ({len(rows)}):\n"]
        for i, (u, link) in enumerate(rows[:50], start=1):
            uname = f"@{link.telegram_username}" if link.telegram_username else "-"
            lines.append(f"{i}. {u.email} | {uname} | ID: {link.telegram_user_id}")
        if len(rows) > 50:
            lines.append(f"\n...dan {len(rows) - 50} user lainnya.")
        await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), "\n".join(lines))
        return {"ok": True}

    if cmd in {"/broadcast", "/bc"}:
        if not arg_str:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "Format: /broadcast <isi pesan>",
            )
            return {"ok": True}
        rate_err = _check_admin_rate_limit(db, "/broadcast", int(tg_user_id))
        if rate_err:
            await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), rate_err)
            return {"ok": True}
        links = (
            db.query(TelegramCentralLink)
            .filter(
                TelegramCentralLink.is_active.is_(True),
                TelegramCentralLink.telegram_user_id.isnot(None),
            )
            .all()
        )
        if not links:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "Tidak ada user aktif yang terhubung ke bot Telegram.",
            )
            return {"ok": True}
        await _tg_send(
            OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
            int(chat_id),
            f"📣 Memulai broadcast ke {len(links)} user...",
        )
        sent = 0
        failed = 0
        broadcast_body = f"📢 Pengumuman ONE MASTER AI\n\n{arg_str}"
        for link in links:
            ok, _ = await _tg_send(
                OMAI_TELEGRAM_BOT_TOKEN,
                int(link.telegram_user_id),
                broadcast_body,
            )
            if ok:
                sent += 1
            else:
                failed += 1
            await asyncio.sleep(0.05)
        _log_admin_action(
            db, action="/broadcast",
            detail=f"target={len(links)} sent={sent} failed={failed} msg={arg_str[:200]}",
            admin_user_id=linked_user.id, admin_tg_id=int(tg_user_id),
        )
        await _tg_send(
            OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
            int(chat_id),
            f"✅ Broadcast selesai.\n• Total: {len(links)}\n• Terkirim: {sent}\n• Gagal: {failed}",
        )
        return {"ok": True}

    if cmd in {"/dm", "/pesan"}:
        dm_parts = arg_str.split(None, 1)
        if len(dm_parts) < 2:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "Format: /dm <email|telegram_id> <isi pesan>",
            )
            return {"ok": True}
        target_key, dm_text = dm_parts[0].strip(), dm_parts[1].strip()
        target_tg_id: int | None = None
        target_label = target_key
        if target_key.isdigit():
            target_tg_id = int(target_key)
        else:
            row = (
                db.query(User, TelegramCentralLink)
                .join(TelegramCentralLink, TelegramCentralLink.user_id == User.id)
                .filter(
                    func.lower(User.email) == target_key.lower(),
                    TelegramCentralLink.is_active.is_(True),
                    TelegramCentralLink.telegram_user_id.isnot(None),
                )
                .first()
            )
            if row:
                target_tg_id = int(row[1].telegram_user_id)
                target_label = f"{row[0].email} ({target_tg_id})"
        if not target_tg_id:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                f"❌ User '{target_key}' tidak ditemukan atau belum terhubung.",
            )
            return {"ok": True}
        ok, err = await _tg_send(
            OMAI_TELEGRAM_BOT_TOKEN,
            target_tg_id,
            f"✉️ Pesan dari Admin ONE MASTER AI\n\n{dm_text}",
        )
        _log_admin_action(
            db, action="/dm",
            target_email=None if target_key.isdigit() else target_key,
            detail=f"target_tg={target_tg_id} ok={ok} msg={dm_text[:200]}",
            admin_user_id=linked_user.id, admin_tg_id=int(tg_user_id),
        )
        if ok:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                f"✅ Pesan privat terkirim ke {target_label}.",
            )
        else:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                f"❌ Gagal mengirim ke {target_label}: {err}",
            )
        return {"ok": True}

    if cmd == "/cek_user":
        if not arg_str:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "Format: /cek_user <email>",
            )
            return {"ok": True}
        u = db.query(User).filter(func.lower(User.email) == arg_str.lower()).first()
        if not u:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                f"❌ User dengan email '{arg_str}' tidak ditemukan.",
            )
            return {"ok": True}
        wallet = db.query(TokenWallet).filter(TokenWallet.user_id == u.id).first()
        topup_bal = int(wallet.topup_balance or 0) if wallet else 0
        now = _now_wit_naive()
        sub_row = (
            db.query(UserSubscription, SubscriptionPlan)
            .join(SubscriptionPlan, UserSubscription.plan_id == SubscriptionPlan.id)
            .filter(UserSubscription.user_id == u.id)
            .order_by(UserSubscription.current_period_end.desc())
            .first()
        )
        if sub_row:
            sub, plan = sub_row
            is_curr = sub.status == "active" and sub.current_period_end > now
            sisa_hari = max(0, (sub.current_period_end - now).days) if is_curr else 0
            paket_info = (
                f"{plan.name} ({plan.code}) — {'Aktif' if is_curr else sub.status}, "
                f"sisa {sisa_hari} hari (s/d {sub.current_period_end.strftime('%Y-%m-%d')})"
            )
        else:
            paket_info = "Tidak ada langganan"
        tg_link = (
            db.query(TelegramCentralLink)
            .filter(TelegramCentralLink.user_id == u.id)
            .first()
        )
        if tg_link and tg_link.telegram_user_id:
            uname = f"@{tg_link.telegram_username}" if tg_link.telegram_username else "-"
            tg_info = f"{'Aktif' if tg_link.is_active else 'Nonaktif'} | {uname} | ID: {tg_link.telegram_user_id}"
        else:
            tg_info = "Belum terhubung"
        detail = (
            f"🔎 **Detail User**\n"
            f"• Nama: {u.full_name or '-'}\n"
            f"• Email: {u.email}\n"
            f"• Role / Status: {u.role} / {u.status} (active={u.is_active})\n"
            f"• Saldo Token: {topup_bal:,}\n"
            f"• Paket: {paket_info}\n"
            f"• Telegram: {tg_info}"
        )
        await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), detail)
        return {"ok": True}

    if cmd == "/topup":
        if not arg_str:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "Format: /topup <email> <jumlah_token>\nContoh: /topup user@gmail.com 50000",
            )
            return {"ok": True}
        t_parts = arg_str.split()
        if len(t_parts) < 2:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "Format: /topup <email> <jumlah_token>\nContoh: /topup user@gmail.com 50000",
            )
            return {"ok": True}
        target_email = t_parts[0].strip()
        try:
            delta = int(t_parts[1].strip())
        except ValueError:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "❌ Jumlah token harus bilangan bulat (contoh: 50000 atau -10000).",
            )
            return {"ok": True}
        if delta == 0:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "❌ Jumlah token tidak boleh 0.",
            )
            return {"ok": True}
        u = db.query(User).filter(func.lower(User.email) == target_email.lower()).first()
        if not u:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                f"❌ User '{target_email}' tidak ditemukan.",
            )
            return {"ok": True}
        wallet = _get_or_create_wallet(db, u.id)
        new_bal = int(wallet.topup_balance or 0) + delta
        if new_bal < 0:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                f"❌ Saldo tidak mencukupi. Saldo saat ini: {int(wallet.topup_balance or 0):,}.",
            )
            return {"ok": True}
        wallet.topup_balance = new_bal
        wallet.updated_at = _now_wit_naive()
        tx = TokenTransaction(
            id=str(uuid.uuid4()),
            user_id=u.id,
            transaction_type="admin_topup" if delta > 0 else "admin_deduct",
            amount=delta,
            balance_after=new_bal,
            reference=f"tg_admin_{tg_user_id}",
            description=f"Penyesuaian token via @{ADMIN_USERNAME} ({delta:+d})",
            created_at=_now_wit_naive(),
        )
        db.add(tx)
        db.commit()
        _log_admin_action(
            db, action="/topup", target_email=u.email,
            detail=f"delta={delta:+d} bal={new_bal:,}",
            admin_user_id=linked_user.id, admin_tg_id=int(tg_user_id),
        )
        await _tg_send(
            OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
            int(chat_id),
            f"✅ Saldo token diperbarui.\n• User: {u.email}\n• Perubahan: {delta:+,}\n• Saldo baru: {new_bal:,}",
        )
        return {"ok": True}

    if cmd == "/set_paket":
        if not arg_str:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "Format: /set_paket <email> <kode_paket>\nContoh: /set_paket user@gmail.com reguler",
            )
            return {"ok": True}
        p_parts = arg_str.split()
        if len(p_parts) < 2:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "Format: /set_paket <email> <kode_paket>\nContoh: /set_paket user@gmail.com reguler",
            )
            return {"ok": True}
        target_email, plan_code = p_parts[0].strip(), p_parts[1].strip().lower()
        u = db.query(User).filter(func.lower(User.email) == target_email.lower()).first()
        if not u:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                f"❌ User '{target_email}' tidak ditemukan.",
            )
            return {"ok": True}
        plan = (
            db.query(SubscriptionPlan)
            .filter(func.lower(SubscriptionPlan.code) == plan_code)
            .first()
        )
        if not plan:
            plans = db.query(SubscriptionPlan).filter(SubscriptionPlan.is_active.is_(True)).all()
            codes = ", ".join(p.code for p in plans) or "starter, reguler, profesional, bisnis"
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                f"❌ Kode paket '{plan_code}' tidak ditemukan. Tersedia: {codes}",
            )
            return {"ok": True}
        now = _now_wit_naive()
        duration = int(plan.duration_days or 30)
        sub = UserSubscription(
            id=str(uuid.uuid4()),
            user_id=u.id,
            plan_id=plan.id,
            status="active",
            daily_token_limit=int(plan.daily_token_limit or 0),
            current_period_start=now,
            current_period_end=now + timedelta(days=duration),
            created_at=now,
        )
        db.add(sub)
        bonus_tokens = int(plan.token_amount or 0)
        new_bal: int | None = None
        if bonus_tokens > 0:
            wallet = _get_or_create_wallet(db, u.id)
            new_bal = int(wallet.topup_balance or 0) + bonus_tokens
            wallet.topup_balance = new_bal
            wallet.updated_at = now
            db.add(
                TokenTransaction(
                    id=str(uuid.uuid4()),
                    user_id=u.id,
                    transaction_type="admin_plan_set",
                    amount=bonus_tokens,
                    balance_after=new_bal,
                    reference=f"plan_{plan.code}",
                    description=f"Aktivasi paket {plan.name} via @{ADMIN_USERNAME}",
                    created_at=now,
                )
            )
        db.commit()
        _log_admin_action(
            db, action="/set_paket", target_email=u.email,
            detail=f"plan={plan.code} durasi={duration}d bonus={bonus_tokens} bal={new_bal}",
            admin_user_id=linked_user.id, admin_tg_id=int(tg_user_id),
        )
        bal_line = f"\n• Saldo top-up baru: {new_bal:,}" if new_bal is not None else ""
        await _tg_send(
            OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
            int(chat_id),
            (
                f"✅ Paket langganan diaktifkan.\n"
                f"• User: {u.email}\n"
                f"• Paket: {plan.name} ({plan.code})\n"
                f"• Masa aktif: {duration} hari (s/d {sub.current_period_end.strftime('%Y-%m-%d')})"
                f"{bal_line}"
            ),
        )
        return {"ok": True}

    if cmd == "/expiring":
        days = 3
        if arg_str:
            try:
                days = max(1, min(90, int(arg_str)))
            except ValueError:
                days = 3
        now = _now_wit_naive()
        deadline = now + timedelta(days=days)
        rows = (
            db.query(User, UserSubscription, SubscriptionPlan)
            .join(UserSubscription, UserSubscription.user_id == User.id)
            .join(SubscriptionPlan, UserSubscription.plan_id == SubscriptionPlan.id)
            .filter(
                UserSubscription.status == "active",
                UserSubscription.current_period_end > now,
                UserSubscription.current_period_end <= deadline,
            )
            .order_by(UserSubscription.current_period_end.asc())
            .all()
        )
        if not rows:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                f"ℹ️ Tidak ada langganan aktif yang akan berakhir dalam {days} hari ke depan.",
            )
            return {"ok": True}
        lines = [f"⏳ **Langganan Akan Habis ({days} Hari — {len(rows)} user):**\n"]
        for i, (u, sub, plan) in enumerate(rows[:30], start=1):
            sisa = max(0, (sub.current_period_end - now).days)
            lines.append(
                f"{i}. {u.email} | {plan.code} | sisa {sisa} hr ({sub.current_period_end.strftime('%Y-%m-%d')})"
            )
        await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), "\n".join(lines))
        return {"ok": True}

    if cmd == "/stats":
        total_users = db.query(func.count(User.id)).scalar() or 0
        active_users = (
            db.query(func.count(User.id))
            .filter(User.is_active.is_(True), User.status == "active")
            .scalar()
            or 0
        )
        tg_linked_count = (
            db.query(func.count(TelegramCentralLink.id))
            .filter(
                TelegramCentralLink.is_active.is_(True),
                TelegramCentralLink.telegram_user_id.isnot(None),
            )
            .scalar()
            or 0
        )
        now = _now_wit_naive()
        active_subs = (
            db.query(func.count(UserSubscription.id))
            .filter(
                UserSubscription.status == "active",
                UserSubscription.current_period_end > now,
            )
            .scalar()
            or 0
        )
        total_wallet_tokens = (
            db.query(func.coalesce(func.sum(TokenWallet.topup_balance), 0)).scalar() or 0
        )
        total_used_tokens = (
            db.query(func.coalesce(func.sum(TokenUsage.total_tokens), 0)).scalar() or 0
        )
        stats_msg = (
            "📊 **STATISTIK ONE MASTER AI**\n\n"
            f"• Total User: {int(total_users):,} (Aktif: {int(active_users):,})\n"
            f"• Terhubung Telegram: {int(tg_linked_count):,}\n"
            f"• Langganan Aktif: {int(active_subs):,}\n"
            f"• Total Saldo Token: {int(total_wallet_tokens):,}\n"
            f"• Total Token Terpakai: {int(total_used_tokens):,}"
        )
        await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), stats_msg)
        return {"ok": True}

    if cmd == "/health":
        db_ok = "OK"
        try:
            db.execute(text("SELECT 1"))
        except Exception as exc:
            db_ok = f"ERROR ({exc})"
        disk = shutil.disk_usage("/")
        used_pct = (disk.used / disk.total) * 100 if disk.total else 0.0
        free_gb = disk.free / (1024**3)
        health_msg = (
            "🩺 **STATUS KESEHATAN SISTEM**\n\n"
            f"• PostgreSQL: {db_ok}\n"
            f"• Disk Root (/): {used_pct:.1f}% terpakai ({free_gb:.1f} GB bebas)\n"
            f"• Bot Utama Token: {'Terpasang' if OMAI_TELEGRAM_BOT_TOKEN else 'Kosong'}\n"
            f"• Bot Admin Token: {'Terpasang' if OMAI_ADMIN_TELEGRAM_BOT_TOKEN else 'Kosong'}\n"
            f"• Bot Username: @{ADMIN_USERNAME}"
        )
        await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), health_msg)
        return {"ok": True}

    await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), HELP_TEXT_USER)
    return {"ok": True}
