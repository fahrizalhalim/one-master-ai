import html, os, httpx
from app.services.token_service import wit_now

def notify_admin_new_registration(user) -> bool:
    tok = os.getenv("ADMIN_APPROVAL_BOT_TOKEN", "").strip()
    cid = os.getenv("ADMIN_APPROVAL_CHAT_ID", "").strip()
    if not tok or not cid:
        return False
    ts = wit_now().strftime("%d-%m-%Y %H:%M:%S WIT")
    txt = (
        "🆕 <b>PERMOHONAN AKUN BARU OM AI</b>\n\n"
        f"<b>Nama:</b> {html.escape(user.full_name or '-')}\n"
        f"<b>Email:</b> {html.escape(user.email or '-')}\n"
        f"<b>Profesi:</b> {html.escape(user.profession or '-')}\n"
        f"<b>Instansi:</b> {html.escape(user.organization or '-')}\n"
        f"<b>Waktu:</b> {ts}\n"
        f"<b>ID:</b> <code>{html.escape(str(user.id))}</code>\n"
        "<b>Status:</b> ⏳ MENUNGGU PERSETUJUAN"
    )
    pl = {
        "chat_id": cid, "text": txt, "parse_mode": "HTML",
        "reply_markup": {"inline_keyboard": [[
            {"text": "✅ Terima", "callback_data": f"omai_reg:approve:{user.id}"},
            {"text": "❌ Tolak", "callback_data": f"omai_reg:reject:{user.id}"},
        ]]},
    }
    try:
        r = httpx.post(f"https://api.telegram.org/bot{tok}/sendMessage", json=pl, timeout=10.0)
        return r.status_code == 200 and bool(r.json().get("ok"))
    except Exception:
        return False
