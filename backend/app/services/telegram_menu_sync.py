"""Sinkronisasi otomatis menu perintah (/) Bot Telegram User vs Bot Admin."""
import json
import logging
import os
import urllib.request

from app.models.database import SessionLocal
from app.models.telegram_central_link import TelegramCentralLink
from app.models.user import User

logger = logging.getLogger("oma.telegram_menu")

USER_BOT_COMMANDS = [
    {"command": "menu", "description": "Tampilkan menu & daftar perintah"},
    {"command": "status", "description": "Cek kuota harian & saldo token"},
    {"command": "template", "description": "Pilih variasi template dokumen"},
    {"command": "daftar_file", "description": "Lihat daftar file tersimpan"},
    {"command": "storage", "description": "Cek kapasitas penyimpanan file"},
    {"command": "automation", "description": "Daftar & jalankan otomatisasi"},
    {"command": "persona", "description": "Atur gaya bahasa & persona AI"},
    {"command": "memori", "description": "Lihat & kelola memori tersimpan"},
    {"command": "blueprint", "description": "Katalog prompt & blueprint tugas"},
]

ADMIN_ONLY_COMMANDS = [
    {"command": "stats", "description": "[Admin] Status routing, cache & circuit breaker"},
    {"command": "models", "description": "[Admin] Statistik pemakaian token per model"},
    {"command": "topqueries", "description": "[Admin] 5 pertanyaan terpopuler semantic cache"},
    {"command": "setquota", "description": "[Admin] Atur kuota harian pengguna"},
]

ADMIN_BOT_COMMANDS = [
    {"command": "start", "description": "Buka panel utama OMAI Pay Admin"},
    {"command": "autoverify", "description": "Cek status & statistik verifikasi otomatis AI"},
    {"command": "verify", "description": "Audit & verifikasi otomatis antrean Top Up pending"},
    {"command": "pending", "description": "Lihat daftar pengajuan Top Up menunggu verifikasi"},
    {"command": "rekap", "description": "Rekap keuangan & transaksi Top Up harian (WIT)"},
]

NOTIF_BOT_COMMANDS = [
    {"command": "start", "description": "Buka panel notifikasi OM.AI"},
    {"command": "help", "description": "Daftar perintah notifikasi admin"},
    {"command": "topup_pending", "description": "Daftar top-up menunggu (setujui/tolak)"},
    {"command": "lowbalance", "description": "Peringatan saldo token rendah"},
    {"command": "syshealth", "description": "Cek kesehatan sistem"},
    {"command": "digest", "description": "Ringkasan harian OM.AI"},
    {"command": "notif_status", "description": "Lihat preferensi notifikasi"},
    {"command": "notif_toggle", "description": "Nyalakan/matikan kategori notifikasi"},
    {"command": "notify", "description": "Kirim notifikasi ke user via Telegram"},
    {"command": "legacy_pending", "description": "Akun legacy menunggu persetujuan"},
]


def _safe_tg_error(exc: Exception, method: str) -> str:
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        return f"Telegram {method} gagal (HTTP {code})"
    return f"Telegram {method} gagal ({type(exc).__name__})"


def _tg_post(token: str, method: str, payload: dict) -> dict:
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        # Exception urllib dapat memuat URL lengkap berisi token bot;
        # jangan pernah teruskan pesan mentah ke log atau ringkasan.
        raise RuntimeError(_safe_tg_error(exc, method)) from None


def sync_telegram_bot_menus() -> dict:
    """Pisahkan menu perintah Telegram User (global) dan Admin (chat_id admin & bot admin)."""
    summary = {"user_bot": "skipped", "admin_chats": 0, "admin_bot": "skipped", "notif_bot": "skipped"}
    user_token = os.getenv("OMAI_TELEGRAM_BOT_TOKEN", "").strip()
    admin_token = os.getenv("TOPUP_TELEGRAM_BOT_TOKEN", "").strip()

    if user_token:
        try:
            _tg_post(user_token, "setMyCommands", {"commands": USER_BOT_COMMANDS})
            _tg_post(
                user_token,
                "setMyCommands",
                {"commands": USER_BOT_COMMANDS, "scope": {"type": "all_private_chats"}},
            )
            summary["user_bot"] = "updated"
        except Exception as exc:
            safe = _safe_tg_error(exc, "setMyCommands")
            logger.warning("Gagal memperbarui menu default Bot User: %s", safe)
            summary["user_bot"] = f"error:{safe}"

        # Berikan menu lengkap (User + Admin) khusus untuk chat_id milik akun role=admin
        db = SessionLocal()
        try:
            admin_links = (
                db.query(TelegramCentralLink)
                .join(User, TelegramCentralLink.user_id == User.id)
                .filter(
                    TelegramCentralLink.is_active.is_(True),
                    User.is_active.is_(True),
                    User.role == "admin",
                )
                .all()
            )
            full_admin_menu = [*USER_BOT_COMMANDS, *ADMIN_ONLY_COMMANDS]
            for lnk in admin_links:
                cid = getattr(lnk, "telegram_chat_id", None) or getattr(lnk, "telegram_user_id", None)
                if cid:
                    try:
                        _tg_post(
                            user_token,
                            "setMyCommands",
                            {
                                "commands": full_admin_menu,
                                "scope": {"type": "chat", "chat_id": int(cid)},
                            },
                        )
                        summary["admin_chats"] += 1
                    except Exception:
                        pass
        finally:
            db.close()

    if admin_token:
        try:
            _tg_post(admin_token, "setMyCommands", {"commands": ADMIN_BOT_COMMANDS})
            _tg_post(
                admin_token,
                "setMyCommands",
                {"commands": ADMIN_BOT_COMMANDS, "scope": {"type": "all_private_chats"}},
            )
            for raw_cid in os.getenv("TOPUP_TELEGRAM_ADMIN_CHAT_ID", "").split(","):
                cid_clean = raw_cid.strip()
                if cid_clean.lstrip("-").isdigit():
                    try:
                        _tg_post(
                            admin_token,
                            "setMyCommands",
                            {
                                "commands": ADMIN_BOT_COMMANDS,
                                "scope": {"type": "chat", "chat_id": int(cid_clean)},
                            },
                        )
                    except Exception:
                        pass
            summary["admin_bot"] = "updated"
        except Exception as exc:
            safe = _safe_tg_error(exc, "setMyCommands")
            logger.warning("Gagal memperbarui menu Bot Admin: %s", safe)
            summary["admin_bot"] = f"error:{safe}"

    # Sinkronisasi menu Bot Notifikasi (@OMAI_Notif_Bot) — hanya perintah notifikasi.
    notif_token = os.getenv("NOTIF_TELEGRAM_BOT_TOKEN", "").strip()
    if notif_token:
        try:
            _tg_post(notif_token, "setMyCommands", {"commands": NOTIF_BOT_COMMANDS})
            _tg_post(
                notif_token,
                "setMyCommands",
                {"commands": NOTIF_BOT_COMMANDS, "scope": {"type": "all_private_chats"}},
            )
            for raw_cid in os.getenv("NOTIF_TELEGRAM_ADMIN_CHAT_ID", "").split(","):
                cid_clean = raw_cid.strip()
                if cid_clean.lstrip("-").isdigit():
                    try:
                        _tg_post(
                            notif_token,
                            "setMyCommands",
                            {
                                "commands": NOTIF_BOT_COMMANDS,
                                "scope": {"type": "chat", "chat_id": int(cid_clean)},
                            },
                        )
                    except Exception:
                        pass
            summary["notif_bot"] = "updated"
        except Exception as exc:
            safe = _safe_tg_error(exc, "setMyCommands")
            logger.warning("Gagal memperbarui menu Bot Notifikasi: %s", safe)
            summary["notif_bot"] = f"error:{safe}"

    return summary
