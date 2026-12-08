"""Notifikasi pengajuan Top Up baru kepada administrator melalui OMAI Pay Bot."""

import html
import json
import logging
import os

import httpx

from app.services.document_service import STORAGE_DIR
from app.services.token_service import wit_now

logger = logging.getLogger(__name__)

PROOF_DIR = STORAGE_DIR / "topup_proofs"


def build_topup_review_markup(request_id: str) -> dict:
    return {
        "inline_keyboard": [
            [
                {"text": "✅ Setujui Top Up", "callback_data": f"omai_topup:approve:{request_id}"},
                {"text": "❌ Tolak", "callback_data": f"omai_topup:reject:{request_id}"},
            ]
        ]
    }


async def notify_admin_new_topup(user, plan, item) -> bool:
    """Kirim detail transaksi, bukti pembayaran, dan tombol persetujuan ke OMAI Pay Admin."""

    bot_token = os.getenv("TOPUP_TELEGRAM_BOT_TOKEN", "").strip()
    raw_chat_ids = os.getenv("TOPUP_TELEGRAM_ADMIN_CHAT_ID", "").strip()
    chat_ids = [x.strip() for x in raw_chat_ids.split(",") if x.strip()]

    if not bot_token or not chat_ids:
        logger.warning("Notifikasi Top Up Telegram belum dikonfigurasi.")
        return False

    amount = f"Rp {int(item.amount_idr):,}".replace(",", ".")
    tokens = f"{int(item.token_amount):,}".replace(",", ".")
    timestamp = wit_now().strftime("%d-%m-%Y %H:%M:%S WIT")

    message_html = (
        "💳 <b>PENGAJUAN TOP UP BARU</b>\n\n"
        f"<b>Nama:</b> {html.escape(user.full_name or '-')}\n"
        f"<b>Email:</b> {html.escape(user.email or '-')}\n"
        f"<b>Paket:</b> {html.escape(plan.name)}\n"
        f"<b>Nominal:</b> {amount}\n"
        f"<b>Token:</b> {tokens}\n"
        f"<b>Waktu:</b> {timestamp}\n"
        f"<b>ID Transaksi:</b> <code>{html.escape(str(item.id))}</code>\n"
        "<b>Status:</b> ⏳ MENUNGGU VERIFIKASI"
    )
    markup_dict = build_topup_review_markup(str(item.id))
    markup_json = json.dumps(markup_dict, ensure_ascii=False)

    proof_path = (PROOF_DIR / str(user.id) / item.proof_file).resolve()
    expected_dir = (PROOF_DIR / str(user.id)).resolve()
    has_proof = proof_path.parent == expected_dir and proof_path.is_file()

    sent_any = False
    async with httpx.AsyncClient(timeout=30) as client:
        for cid in chat_ids:
            try:
                if not has_proof:
                    response = await client.post(
                        f"https://api.telegram.org/bot{bot_token}/sendMessage",
                        json={
                            "chat_id": cid,
                            "text": message_html,
                            "parse_mode": "HTML",
                            "reply_markup": markup_dict,
                        },
                    )
                else:
                    suffix = proof_path.suffix.lower()
                    method = "sendDocument" if suffix == ".pdf" else "sendPhoto"
                    field = "document" if suffix == ".pdf" else "photo"
                    mime = (
                        "application/pdf"
                        if suffix == ".pdf"
                        else ("image/png" if suffix == ".png" else "image/jpeg")
                    )
                    with proof_path.open("rb") as proof:
                        response = await client.post(
                            f"https://api.telegram.org/bot{bot_token}/{method}",
                            data={
                                "chat_id": cid,
                                "caption": message_html,
                                "parse_mode": "HTML",
                                "reply_markup": markup_json,
                            },
                            files={field: (proof_path.name, proof, mime)},
                        )
                result = response.json()
                if response.status_code == 200 and result.get("ok"):
                    sent_any = True
                else:
                    logger.warning(
                        "OMAI Pay gagal kirim notifikasi Top Up ke %s: %s",
                        cid,
                        result.get("description") or response.status_code,
                    )
            except Exception as exc:
                logger.warning("OMAI Pay error kirim Top Up ke %s: %s", cid, exc)

    return sent_any
