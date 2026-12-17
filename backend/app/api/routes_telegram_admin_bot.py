"""Webhook Bot Admin Telegram (@OMAI_admin_bot) untuk Broadcast, DM & Operasional Admin."""

import asyncio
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
    OMAI_ADMIN_TELEGRAM_CHAT_IDS,
    OMAI_ADMIN_TELEGRAM_WEBHOOK_SECRET,
    OMAI_TELEGRAM_BOT_TOKEN,
)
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

logger = logging.getLogger(__name__)
WIT_TZ = ZoneInfo("Asia/Jayapura")

router = APIRouter(
    prefix="/api/v1/telegram-admin",
    tags=["telegram-admin"],
)

HELP_TEXT = (
    "🛡️ **PANEL ADMIN @OMAI_admin_bot**\n\n"
    "Komunikasi User (via Bot Utama):\n"
    "• `/users_tg` — Daftar user terhubung Telegram\n"
    "• `/broadcast <pesan>` (atau `/bc`) — Kirim pesan ke semua user terhubung\n"
    "• `/dm <email|tg_id> <pesan>` (atau `/pesan`) — Kirim pesan privat ke 1 user\n\n"
    "Manajemen & Pemantauan:\n"
    "• `/cek_user <email>` — Detail akun, paket, saldo token & Telegram\n"
    "• `/topup <email> <jumlah_token>` — Tambah/kurangi saldo token (+ / -)\n"
    "• `/set_paket <email> <kode_paket>` — Aktifkan paket (starter/reguler/profesional/bisnis)\n"
    "• `/expiring [hari]` — Langganan yang akan habis (default 3 hari)\n"
    "• `/stats` — Ringkasan metrik user, saldo & pemakaian token\n"
    "• `/health` — Cek status database, disk & token bot"
)


ADMIN_BOT_COMMANDS = [
    {"command": "start", "description": "Mulai & tampilkan bantuan"},
    {"command": "help", "description": "Daftar perintah admin"},
    {"command": "stats", "description": "Ringkasan statistik user & token"},
    {"command": "health", "description": "Cek status database, disk & bot"},
    {"command": "users_tg", "description": "Daftar user terhubung Telegram"},
    {"command": "cek_user", "description": "Detail akun, paket & saldo token"},
    {"command": "topup", "description": "Tambah/kurangi saldo token"},
    {"command": "set_paket", "description": "Aktifkan paket langganan"},
    {"command": "expiring", "description": "Langganan yang akan habis"},
    {"command": "broadcast", "description": "Kirim pesan ke semua user Telegram"},
    {"command": "dm", "description": "Kirim pesan privat ke 1 user"},
]


def _set_admin_commands(token: str) -> None:
    """Daftarkan perintah di menu otomatis Telegram (best-effort)."""
    if not token:
        return
    try:
        httpx.post(
            f"https://api.telegram.org/bot{token}/setMyCommands",
            json={"commands": ADMIN_BOT_COMMANDS},
            timeout=10.0,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Gagal setMyCommands admin bot: %s", exc)


def _now_wit_naive() -> datetime:
    return datetime.now(WIT_TZ).replace(tzinfo=None)


async def _tg_send(bot_token: str, chat_id: int, text_msg: str) -> tuple[bool, str]:
    if not bot_token:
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
            return False, f"HTTP {res.status_code}: {res.text[:160]}"
    except Exception as exc:
        return False, str(exc)


def _is_whitelisted_admin_tg_id(tg_user_id: int) -> bool:
    raw = str(OMAI_ADMIN_TELEGRAM_CHAT_IDS or "")
    allowed = {x.strip() for x in raw.split(",") if x.strip().isdigit()}
    return str(tg_user_id) in allowed


def _is_admin_tg_id(db: Session, tg_user_id: int) -> bool:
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
    """Catat aksi administrasi ke audit log (best-effort; tidak memblokir respons)."""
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
        # Gagal audit tidak boleh membatalkan aksi admin utama.
        db.rollback()
        logger.warning("Gagal menulis audit log aksi=%s: %s", action, exc)


ADMIN_ACTION_RATE_LIMIT = {
    # action: (max_sebelum_window, window_detik)
    "/broadcast": (10, 3600),
    "/topup": (20, 3600),
    "/set_paket": (20, 3600),
    "/dm": (30, 3600),
}


def _check_admin_rate_limit(db: Session, action: str, admin_tg_id: int) -> str | None:
    """Return pesan error batas rate limit, atau None jika masih boleh."""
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

    if not _is_admin_tg_id(db, int(tg_user_id)):
        await _tg_send(
            OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
            int(chat_id),
            f"⛔ Akses ditolak. Bot ini khusus untuk Admin ONE MASTER AI.\n(Telegram ID Anda: {tg_user_id})",
        )
        return {"ok": True}

    parts = text_in.split(None, 1)
    cmd = parts[0].split("@")[0].lower()
    arg_str = parts[1].strip() if len(parts) > 1 else ""

    if cmd in {"/start", "/help"}:
        _set_admin_commands(OMAI_ADMIN_TELEGRAM_BOT_TOKEN)
        await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), HELP_TEXT)
        return {"ok": True}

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
                "Belum ada user yang terhubung ke bot Telegram utama.",
            )
            return {"ok": True}

        lines = [f"👥 Daftar User Terhubung Telegram ({len(rows)} user):\n"]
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

        rate_err = _check_admin_rate_limit(db, "/broadcast", tg_user_id)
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
            db,
            action="/broadcast",
            detail=f"target={len(links)} sent={sent} failed={failed} msg={arg_str[:200]}",
            admin_tg_id=tg_user_id,
        )

        await _tg_send(
            OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
            int(chat_id),
            f"✅ Broadcast selesai.\n• Total target: {len(links)}\n• Terkirim: {sent}\n• Gagal: {failed}",
        )
        return {"ok": True}

    if cmd in {"/dm", "/pesan"}:
        if _check_admin_rate_limit(db, "/dm", tg_user_id):
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                _check_admin_rate_limit(db, "/dm", tg_user_id),
            )
            return {"ok": True}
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
                f"❌ User '{target_key}' tidak ditemukan atau belum terhubung ke bot Telegram utama.",
            )
            return {"ok": True}

        ok, err = await _tg_send(
            OMAI_TELEGRAM_BOT_TOKEN,
            target_tg_id,
            f"✉️ Pesan dari Admin ONE MASTER AI\n\n{dm_text}",
        )
        _log_admin_action(
            db,
            action="/dm",
            target_email=None if target_key.isdigit() else target_key,
            detail=f"target_tg={target_tg_id} ok={ok} msg={dm_text[:200]}",
            admin_tg_id=tg_user_id,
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
            f"• Saldo Top-up Token: {topup_bal:,}\n"
            f"• Paket: {paket_info}\n"
            f"• Telegram: {tg_info}"
        )
        await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), detail)
        return {"ok": True}

    if cmd == "/topup":
        if _check_admin_rate_limit(db, "/topup", tg_user_id):
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                _check_admin_rate_limit(db, "/topup", tg_user_id),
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
                "❌ Jumlah token harus berupa bilangan bulat (contoh: 50000 atau -10000).",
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
            description=f"Penyesuaian token via @OMAI_admin_bot ({delta:+d})",
            created_at=_now_wit_naive(),
        )
        db.add(tx)
        db.commit()

        _log_admin_action(
            db,
            action="/topup",
            target_email=u.email,
            detail=f"delta={delta:+d} bal={new_bal:,}",
            admin_tg_id=tg_user_id,
        )

        await _tg_send(
            OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
            int(chat_id),
            f"✅ Saldo token diperbarui.\n• User: {u.email}\n• Perubahan: {delta:+,}\n• Saldo baru: {new_bal:,}",
        )
        return {"ok": True}

    if cmd == "/set_paket":
        p_parts = arg_str.split()
        if len(p_parts) < 2:
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                "Format: /set_paket <email> <kode_paket>\nContoh: /set_paket user@gmail.com reguler",
            )
            return {"ok": True}

        if _check_admin_rate_limit(db, "/set_paket", tg_user_id):
            await _tg_send(
                OMAI_ADMIN_TELEGRAM_BOT_TOKEN,
                int(chat_id),
                _check_admin_rate_limit(db, "/set_paket", tg_user_id),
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
                f"❌ Kode paket '{plan_code}' tidak ditemukan. Kode tersedia: {codes}",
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
                    description=f"Aktivasi paket {plan.name} via @OMAI_admin_bot",
                    created_at=now,
                )
            )

        db.commit()
        _log_admin_action(
            db,
            action="/set_paket",
            target_email=u.email,
            detail=f"plan={plan.code} durasi={duration}d hari bonus={bonus_tokens} bal={new_bal}",
            admin_tg_id=tg_user_id,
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

        lines = [f"⏳ **Langganan Akan Habis ({days} Hari Ke Depan — {len(rows)} user):**\n"]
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
            f"• Total Saldo Top-up Wallet: {int(total_wallet_tokens):,}\n"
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
            f"• Bot Admin Token: {'Terpasang' if OMAI_ADMIN_TELEGRAM_BOT_TOKEN else 'Kosong'}"
        )
        await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), health_msg)
        return {"ok": True}

    await _tg_send(OMAI_ADMIN_TELEGRAM_BOT_TOKEN, int(chat_id), HELP_TEXT)
    return {"ok": True}
