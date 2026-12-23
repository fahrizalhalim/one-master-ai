"""Webhook Bot Admin Telegram (@OMAI_admin_bot) — Panel Admin (User Management).

Bot ini khusus untuk administrator (role=admin) guna mengelola user:
- /cek_user, /topup, /set_paket, /expiring, /stats, /health
- /users_tg, /broadcast (/bc), /dm (/pesan)

Manajemen file pribadi dan admin-by-email TIDAK tersedia di bot ini.
Gunakan bot utama untuk file sendiri.
"""

import asyncio
import hashlib
import logging
import secrets
import shutil
import uuid
from datetime import datetime, timedelta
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
from app.models.admin_action_log import AdminActionLog  # noqa: F401
from app.models.database import SessionLocal, get_db
from app.models.subscription import (
    SubscriptionPlan,
    TokenTransaction,
    TokenWallet,
    UserSubscription,
)
from app.models.telegram_central_link import TelegramCentralLink
from app.models.token_usage import TokenUsage
from app.models.user import User
from app.services.telegram_bot_updates import claim_telegram_bot_update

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
    "Perintah Umum:\n"
    "• `/start <kode>` — Hubungkan akun Telegram ini\n"
    "• `/help` — Tampilkan bantuan ini\n"
)

HELP_TEXT_USER = (
    f"🤖 **@{ADMIN_USERNAME} — Bot Admin ONE MASTER AI**\n\n"
    "Bot ini hanya untuk administrator (role=admin) guna mengelola user.\n"
    "Untuk manajemen file pribadi, silakan gunakan bot utama ONE MASTER AI.\n"
    "Ketik /start <kode> jika Anda adalah admin dan ingin menghubungkan akun."
)

ADMIN_ONLY_COMMANDS = {
    "/broadcast", "/bc", "/dm", "/pesan", "/cek_user", "/topup",
    "/set_paket", "/expiring", "/stats", "/health", "/users_tg",
}


def _set_admin_commands(token: str) -> None:
    """Daftarkan perintah di menu otomatis Telegram (best-effort)."""
    if not token:
        return
    commands = [
        {"command": "start", "description": "Hubungkan akun & tampilkan bantuan"},
        {"command": "help", "description": "Daftar perintah bot"},
    ]
    # Admin-only commands are not registered as bot commands (appear in help text only)
    try:
        httpx.post(
            f"https://api.telegram.org/bot{token}/setMyCommands",
            json={"commands": commands},
            timeout=10.0,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Gagal setMyCommands bot: %s", type(exc).__name__)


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
            err = f"HTTP {res.status_code}"
            logger.error("_tg_send gagal ke chat_id=%s: %s", chat_id, err)
            return False, err
    except Exception as exc:
        err = type(exc).__name__
        logger.error("_tg_send exception ke chat_id=%s: %s", chat_id, err)
        return False, err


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
            User.is_active.is_(True),
            User.status == "active",
        )
        .first()
    )
    return bool(row and (getattr(row, "role", "") or "").strip().lower() == "admin")


def _get_or_create_wallet(db: Session, user_id: str) -> TokenWallet:
    wallet = (
        db.query(TokenWallet)
        .filter(TokenWallet.user_id == user_id)
        .with_for_update()
        .first()
    )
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
}

_ADMIN_BG_TASKS: set[asyncio.Task] = set()


async def _run_admin_broadcast(
    target_ids: list[int],
    broadcast_body: str,
    admin_chat_id: int,
    admin_user_id: str | None,
    admin_tg_id: int,
    message_preview: str,
) -> None:
    sent = 0
    failed = 0
    try:
        for target_id in target_ids:
            ok, _ = await _tg_send(
                OMAI_TELEGRAM_BOT_TOKEN,
                int(target_id),
                broadcast_body,
            )
            if ok:
                sent += 1
            else:
                failed += 1
            await asyncio.sleep(0.05)
    except Exception as exc:
        logger.error("Broadcast background gagal: %s", type(exc).__name__)
    finally:
        audit_db = SessionLocal()
        try:
            _log_admin_action(
                audit_db,
                action="/broadcast_done",
                detail=f"target={len(target_ids)} sent={sent} failed={failed} msg={message_preview}",
                admin_user_id=admin_user_id,
                admin_tg_id=admin_tg_id,
            )
        except Exception:
            pass
        finally:
            audit_db.close()
    try:
        await _tg_send(
            OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
            int(admin_chat_id),
            f"✅ Broadcast selesai.\n• Total: {len(target_ids)}\n• Terkirim: {sent}\n• Gagal: {failed}",
        )
    except Exception:
        pass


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

    try:
        update = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Payload tidak valid.")
    if not isinstance(update, dict):
        raise HTTPException(status_code=400, detail="Payload harus berupa objek.")

    if update.get("edited_message") is not None:
        return {"ok": True, "ignored": True, "edited": True}
    msg = update.get("message")
    if not isinstance(msg, dict):
        return {"ok": True}

    update_id = update.get("update_id")
    if isinstance(update_id, bool) or not isinstance(update_id, int):
        raise HTTPException(status_code=400, detail="Update ID tidak valid.")

    chat = msg.get("chat") or {}
    sender = msg.get("from") or {}
    chat_id = chat.get("id")
    tg_user_id = sender.get("id")
    text_in = (msg.get("text") or "").strip()

    if (
        not isinstance(chat_id, int)
        or isinstance(chat_id, bool)
        or not isinstance(tg_user_id, int)
        or isinstance(tg_user_id, bool)
    ):
        return {"ok": True, "ignored": True}
    if chat.get("type") != "private" or chat_id != tg_user_id:
        return {"ok": True, "ignored": True, "non_private": True}
    if not text_in:
        return {"ok": True}

    if not claim_telegram_bot_update(db, "admin_bot", update_id):
        return {"ok": True, "duplicate": True}

    # Cek apakah user sudah terlink (via TelegramCentralLink)
    linked_user = _get_linked_user(db, int(tg_user_id))
    is_admin = _is_admin_user(db, int(tg_user_id))
    # Admin yang belum ter-link: audit log pakai None (nullable), admin_tg_id tetap identitas.
    admin_actor_id = linked_user.id if linked_user is not None else None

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
            .with_for_update()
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
            .with_for_update()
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
        if is_admin:
            await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), HELP_TEXT_ADMIN)
        elif linked_user is None:
            await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), HELP_TEXT_USER)
        else:
            await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), HELP_TEXT_USER)
        return {"ok": True}

    # =====================================================================
    # Otorisasi — bot ini hanya untuk admin (manajemen user).
    # Admin (whitelist atau linked role=admin) boleh pakai perintah operasional
    # TANPA link akun. Non-admin selalu ditolak kecuali /start dan /help.
    # =====================================================================
    if not is_admin and cmd not in {"/start", "/help"}:
        await _tg_send(
            OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
            int(chat_id),
            "⛔ Bot ini hanya untuk administrator (role=admin).",
        )
        return {"ok": True}

    # =====================================================================
    # Manajemen file & saldo pribadi TIDAK ada di bot admin ini.
    # Ditolak dengan jelas; gunakan bot utama ONE MASTER AI.
    # =====================================================================
    if cmd in {"/files", "/download", "/delete", "/saldo"}:
        await _tg_send(
            OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
            int(chat_id),
            "ℹ️ Manajemen file & saldo pribadi tidak dikelola di bot admin ini. "
            "Gunakan bot utama ONE MASTER AI untuk file dan saldo Anda.",
        )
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
        target_ids = [
            int(link.telegram_user_id)
            for link in links
            if isinstance(link.telegram_user_id, int)
            and not isinstance(link.telegram_user_id, bool)
            and link.telegram_user_id > 0
        ]
        if not target_ids:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "Tidak ada user aktif yang terhubung ke bot Telegram.",
            )
            return {"ok": True}
        broadcast_body = f"📢 Pengumuman ONE MASTER AI\n\n{arg_str}"
        _log_admin_action(
            db, action="/broadcast",
            detail=f"target={len(target_ids)} sent=0 failed=0 started msg={arg_str[:200]}",
            admin_user_id=admin_actor_id, admin_tg_id=int(tg_user_id),
        )
        await _tg_send(
            OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
            int(chat_id),
            f"📣 Memulai broadcast ke {len(target_ids)} user...",
        )
        task = asyncio.create_task(
            _run_admin_broadcast(
                target_ids,
                broadcast_body,
                int(chat_id),
                admin_actor_id,
                int(tg_user_id),
                arg_str[:200],
            )
        )
        _ADMIN_BG_TASKS.add(task)
        task.add_done_callback(_ADMIN_BG_TASKS.discard)
        return {"ok": True, "broadcast_queued": len(target_ids)}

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
        rate_err = _check_admin_rate_limit(db, "/dm", int(tg_user_id))
        if rate_err:
            await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), rate_err)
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
            admin_user_id=admin_actor_id, admin_tg_id=int(tg_user_id),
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
        u = (
            db.query(User)
            .filter(func.lower(User.email) == target_email.lower())
            .with_for_update()
            .first()
        )
        if not u:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                f"❌ User '{target_email}' tidak ditemukan.",
            )
            return {"ok": True}
        rate_err = _check_admin_rate_limit(db, "/topup", int(tg_user_id))
        if rate_err:
            await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), rate_err)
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
            admin_user_id=admin_actor_id, admin_tg_id=int(tg_user_id),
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
        u = (
            db.query(User)
            .filter(func.lower(User.email) == target_email.lower())
            .with_for_update()
            .first()
        )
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
        rate_err = _check_admin_rate_limit(db, "/set_paket", int(tg_user_id))
        if rate_err:
            await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), rate_err)
            return {"ok": True}
        now = _now_wit_naive()
        duration = int(plan.duration_days or 30)
        active_subs = (
            db.query(UserSubscription)
            .filter(
                UserSubscription.user_id == u.id,
                UserSubscription.status == "active",
            )
            .with_for_update()
            .all()
        )
        existing_same = next(
            (
                item
                for item in active_subs
                if item.plan_id == plan.id and item.current_period_end > now
            ),
            None,
        )
        for item in active_subs:
            if item is not existing_same:
                item.status = "cancelled"
        if existing_same is not None:
            sub = existing_same
            sub.daily_token_limit = int(plan.daily_token_limit or 0)
            sub.current_period_start = now
            sub.current_period_end = now + timedelta(days=duration)
            bonus_tokens = 0
            action_label = "diperpanjang"
        else:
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
            action_label = "diaktifkan"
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
            admin_user_id=admin_actor_id, admin_tg_id=int(tg_user_id),
        )
        bal_line = f"\n• Saldo top-up baru: {new_bal:,}" if new_bal is not None else ""
        await _tg_send(
            OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
            int(chat_id),
            (
                f"✅ Paket langganan {action_label}.\n"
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
