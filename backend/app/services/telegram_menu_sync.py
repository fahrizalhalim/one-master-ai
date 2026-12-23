"""Sinkronisasi otomatis menu perintah (/) semua Bot Telegram OMAI sesuai fungsi."""
import json
import logging
import os
import urllib.request

from app.models.database import SessionLocal
from app.models.telegram_central_link import TelegramCentralLink
from app.models.user import User

logger = logging.getLogger("oma.telegram_menu")

USER_BOT_COMMANDS = [
    {"command": "start", "description": "Mulai & tampilkan menu utama"},
    {"command": "menu", "description": "Tampilkan menu & daftar perintah"},
    {"command": "clear", "description": "Hapus riwayat chat & mulai ulang"},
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

ADMIN_PANEL_BOT_COMMANDS = [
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

QA_BOT_COMMANDS = [
    {"command": "start", "description": "Panduan bot Q&A admin"},
]

AUTOMATION_BOT_COMMANDS = [
    {"command": "start", "description": "Panduan bot approval automasi"},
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


def _env_token(*keys: str) -> str:
    for key in keys:
        value = (os.getenv(key) or "").strip()
        if value:
            return value
    return ""


def _chat_ids_from_env(*keys: str) -> list[int]:
    ids: list[int] = []
    for key in keys:
        for raw in (os.getenv(key) or "").split(","):
            clean = raw.strip()
            if clean.lstrip("-").isdigit():
                cid = int(clean)
                if cid not in ids:
                    ids.append(cid)
    return ids


def _set_uniform_menu(
    token: str,
    label: str,
    commands: list[dict],
    chat_ids: list[int],
) -> None:
    _tg_post(token, "setMyCommands", {"commands": commands})
    _tg_post(
        token,
        "setMyCommands",
        {"commands": commands, "scope": {"type": "all_private_chats"}},
    )
    for cid in chat_ids:
        try:
            _tg_post(
                token,
                "setMyCommands",
                {
                    "commands": commands,
                    "scope": {"type": "chat", "chat_id": cid},
                },
            )
        except Exception as exc:
            logger.warning(
                "Gagal memperbarui menu chat scope %s: %s",
                label,
                _safe_tg_error(exc, "setMyCommands"),
            )


def _sync_uniform_bot(
    summary: dict,
    summary_key: str,
    label: str,
    token: str,
    commands: list[dict],
    chat_env_keys: tuple[str, ...],
) -> None:
    if not token:
        return
    try:
        _set_uniform_menu(
            token,
            label,
            commands,
            _chat_ids_from_env(*chat_env_keys),
        )
        summary[summary_key] = "updated"
    except Exception as exc:
        safe = _safe_tg_error(exc, "setMyCommands")
        logger.warning("Gagal memperbarui menu %s: %s", label, safe)
        summary[summary_key] = f"error:{safe}"


def sync_telegram_bot_menus() -> dict:
    """Samakan menu tiap bot pada scope default, private chat, dan chat admin."""
    summary = {
        "user_bot": "skipped",
        "admin_chats": 0,
        "admin_bot": "skipped",
        "notif_bot": "skipped",
        "admin_panel_bot": "skipped",
        "qa_bot": "skipped",
        "automation_bot": "skipped",
    }
    user_token = _env_token("OMAI_TELEGRAM_BOT_TOKEN")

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
        try:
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
        except Exception as exc:
            logger.warning("Gagal memperbarui menu admin chat Bot User: %s", type(exc).__name__)

    _sync_uniform_bot(
        summary,
        "admin_bot",
        "Bot OMAI Pay Admin",
        _env_token("TOPUP_TELEGRAM_BOT_TOKEN"),
        ADMIN_BOT_COMMANDS,
        ("TOPUP_TELEGRAM_ADMIN_CHAT_ID",),
    )
    _sync_uniform_bot(
        summary,
        "notif_bot",
        "Bot Notifikasi",
        _env_token("NOTIF_TELEGRAM_BOT_TOKEN"),
        NOTIF_BOT_COMMANDS,
        ("NOTIF_TELEGRAM_ADMIN_CHAT_ID",),
    )
    _sync_uniform_bot(
        summary,
        "admin_panel_bot",
        "Bot Admin Panel",
        _env_token("OMAI_ADMIN_TELEGRAM_BOT_TOKEN"),
        ADMIN_PANEL_BOT_COMMANDS,
        ("OMAI_ADMIN_TELEGRAM_CHAT_IDS",),
    )
    _sync_uniform_bot(
        summary,
        "qa_bot",
        "Bot QA Admin",
        _env_token("QA_TELEGRAM_BOT_TOKEN", "ADMIN_APPROVAL_BOT_TOKEN"),
        QA_BOT_COMMANDS,
        ("QA_TELEGRAM_ADMIN_CHAT_ID", "ADMIN_APPROVAL_CHAT_ID"),
    )
    _sync_uniform_bot(
        summary,
        "automation_bot",
        "Bot Automation Admin",
        _env_token("AUTOMATION_TELEGRAM_BOT_TOKEN"),
        AUTOMATION_BOT_COMMANDS,
        ("AUTOMATION_TELEGRAM_ADMIN_CHAT_ID",),
    )

    return summary
