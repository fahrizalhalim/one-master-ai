import html
import os
import httpx
from app.services.token_service import wit_now


def build_registration_review_markup(user_id: str) -> dict:
    """Markup approval untuk akun legacy yang masih berstatus pending.

    Catatan: pendaftaran baru kini otomatis aktif (routes_auth.register ->
    status="active"), sehingga tombol approval hanya relevan untuk akun legacy
    berstatus "pending". Jangan dipakai untuk pesan "auto aktif".
    """
    return {
        "inline_keyboard": [
            [
                {"text": "✅ Terima", "callback_data": f"omai_reg:approve:{user_id}"},
                {"text": "❌ Tolak", "callback_data": f"omai_reg:reject:{user_id}"},
            ]
        ]
    }


def build_registration_info_markup() -> dict | None:
    """Notifikasi akun baru otomatis aktif: tanpa tombol approval."""
    return None


def notify_admin_new_registration(user) -> bool:
    """Kirim notifikasi akun baru ke admin.

    Pendaftaran kini OTOMATIS AKTIF, jadi pesan tidak menyertakan tombol
    approval (tidak ada keputusan yang dibutuhkan). Akun legacy "pending"
    diselesaikan lewat webhook notifikasi (/pending + tombol omai_reg:*).
    """
    tok = (os.getenv("NOTIF_TELEGRAM_BOT_TOKEN") or os.getenv("ADMIN_APPROVAL_BOT_TOKEN") or "").strip()
    raw_cids = (os.getenv("NOTIF_TELEGRAM_ADMIN_CHAT_ID") or os.getenv("ADMIN_APPROVAL_CHAT_ID") or "").strip()
    chat_ids = [x.strip() for x in raw_cids.split(",") if x.strip().isdigit()]
    if not tok or not chat_ids:
        return False

    ts = wit_now().strftime("%d-%m-%Y %H:%M:%S WIT")
    txt = (
        "🆕 <b>AKUN BARU TERDAFTAR OM AI</b>\n\n"
        f"<b>Nama:</b> {html.escape(user.full_name or '-')}\n"
        f"<b>Email:</b> {html.escape(user.email or '-')}\n"
        f"<b>Profesi:</b> {html.escape(user.profession or '-')}\n"
        f"<b>Instansi:</b> {html.escape(user.organization or '-')}\n"
        f"<b>Waktu:</b> {ts}\n"
        f"<b>ID:</b> <code>{html.escape(str(user.id))}</code>\n"
        "<b>Status:</b> ✅ AKTIF OTOMATIS (tanpa approval)"
    )
    sent_any = False
    for cid in chat_ids:
        pl = {
            "chat_id": int(cid),
            "text": txt,
            "parse_mode": "HTML",
        }
        try:
            r = httpx.post(f"https://api.telegram.org/bot{tok}/sendMessage", json=pl, timeout=10.0)
            if r.status_code == 200 and bool(r.json().get("ok")):
                sent_any = True
        except Exception:
            continue
    return sent_any
