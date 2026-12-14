"""Verifikasi dan validasi otomatis bukti Top Up untuk @OmAIpay_Bot."""

from __future__ import annotations

import base64
import hashlib
import html
import io
import json
import logging
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from openai import OpenAI
from sqlalchemy.orm import Session

from app.models.subscription import SubscriptionPlan
from app.models.telegram_central_link import TelegramCentralLink
from app.models.topup import TopUpRequest
from app.models.user import User
from app.services.token_service import wit_now
from app.services.topup_notification import PROOF_DIR, build_topup_review_markup

logger = logging.getLogger(__name__)

WIT_TZ = ZoneInfo("Asia/Jayapura")
WIB_TZ = ZoneInfo("Asia/Jakarta")
UTC_TZ = ZoneInfo("UTC")
AUDIT_INDEX_PATH = PROOF_DIR / "_auto_verify_index.json"


def _env_bool(name: str, default: bool = True) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "aktif"}


def _min_confidence() -> float:
    raw = (os.getenv("TOPUP_MIN_CONFIDENCE") or "0.85").strip()
    try:
        val = float(raw)
        return max(0.50, min(0.99, val))
    except ValueError:
        return 0.85


def _merchant_keywords() -> list[str]:
    raw = (os.getenv("TOPUP_MERCHANT_KEYWORDS") or "").strip()
    if not raw:
        return []
    return [k.strip().lower() for k in raw.split(",") if k.strip()]


def _load_audit_index() -> dict[str, Any]:
    if not AUDIT_INDEX_PATH.is_file():
        return {"hashes": {}, "refs": {}}
    try:
        data = json.loads(AUDIT_INDEX_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("hashes", {})
            data.setdefault("refs", {})
            return data
    except Exception:
        pass
    return {"hashes": {}, "refs": {}}


def _save_audit_index(index_data: dict[str, Any]) -> None:
    try:
        AUDIT_INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
        AUDIT_INDEX_PATH.write_text(
            json.dumps(index_data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as exc:
        logger.warning("Gagal menyimpan indeks audit topup: %s", exc)


def _normalize_ref(raw_ref: Any) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]", "", str(raw_ref or "")).upper()
    return cleaned if len(cleaned) >= 6 else ""


def _parse_int_idr(raw_val: Any) -> int | None:
    if raw_val is None or isinstance(raw_val, bool):
        return None
    if isinstance(raw_val, (int, float)):
        val = int(round(float(raw_val)))
        return val if val > 0 else None
    digits = re.sub(r"[^\d]", "", str(raw_val))
    if not digits:
        return None
    val = int(digits)
    return val if val > 0 else None


def _parse_receipt_datetime_utc(raw_dt: Any) -> datetime | None:
    text = str(raw_dt or "").strip()
    if not text:
        return None

    tz_assumed = WIB_TZ
    upper = text.upper()
    if "WIT" in upper and "WITA" not in upper:
        tz_assumed = WIT_TZ
    elif "WITA" in upper:
        tz_assumed = ZoneInfo("Asia/Makassar")

    cleaned = re.sub(r"\b(WIB|WITA|WIT|UTC|GMT)\b", "", text, flags=re.IGNORECASE).strip()
    formats = (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%d-%m-%Y %H:%M:%S",
        "%d-%m-%Y %H:%M",
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M",
    )
    for fmt in formats:
        try:
            dt_local = datetime.strptime(cleaned, fmt).replace(tzinfo=tz_assumed)
            return dt_local.astimezone(UTC_TZ).replace(tzinfo=None)
        except ValueError:
            continue
    return None


def _encode_proof_to_data_url(proof_path: Path) -> str | None:
    suffix = proof_path.suffix.lower()
    raw_bytes = proof_path.read_bytes()
    if not raw_bytes:
        return None

    if suffix in {".jpg", ".jpeg", ".png"}:
        try:
            from PIL import Image

            with Image.open(io.BytesIO(raw_bytes)) as img:
                rgb = img.convert("RGB")
                max_side = 1600
                if max(rgb.size) > max_side:
                    rgb.thumbnail((max_side, max_side))
                buf = io.BytesIO()
                rgb.save(buf, format="JPEG", quality=88, optimize=True)
                b64 = base64.b64encode(buf.getvalue()).decode("ascii")
                return f"data:image/jpeg;base64,{b64}"
        except Exception:
            mime = "image/png" if suffix == ".png" else "image/jpeg"
            b64 = base64.b64encode(raw_bytes).decode("ascii")
            return f"data:{mime};base64,{b64}"

    if suffix == ".pdf":
        try:
            import fitz

            doc = fitz.open(stream=raw_bytes, filetype="pdf")
            if len(doc) > 0:
                pix = doc[0].get_pixmap(dpi=160)
                b64 = base64.b64encode(pix.tobytes("jpeg")).decode("ascii")
                return f"data:image/jpeg;base64,{b64}"
        except Exception:
            return None

    return None


def _analyze_receipt_with_vision(image_data_url: str, expected_idr: int) -> dict[str, Any]:
    api_key = (os.getenv("OPENAI_API_KEY") or "").strip()
    base_url = (os.getenv("OPENAI_BASE_URL") or "").strip()
    vision_model = (os.getenv("OPENAI_VISION_MODEL") or "").strip()

    if not (api_key and base_url and vision_model):
        api_key = (os.getenv("OPENROUTER_API_KEY") or "").strip()
        base_url = (os.getenv("OPENROUTER_BASE_URL") or "https://openrouter.ai/api/v1").strip()
        vision_model = (os.getenv("OPENROUTER_VISION_MODEL") or "").strip()

    if not (api_key and base_url and vision_model):
        raise RuntimeError("Konfigurasi model Vision untuk verifikasi Top Up belum tersedia.")

    prompt = (
        "Anda adalah auditor pembayaran otomatis OMAI Pay. Periksa gambar bukti transfer / QRIS ini "
        f"(tagihan yang diharapkan: Rp {expected_idr:,}). "
        "Ekstrak informasi secara akurat dan balas HANYA dalam format JSON valid tanpa markdown:\n"
        "{\n"
        '  "is_payment_receipt": true atau false,\n'
        '  "payment_status": "success" | "pending" | "failed" | "unknown",\n'
        '  "amount_idr": angka integer nominal rupiah yang ditransfer (atau null jika tidak terbaca),\n'
        '  "transaction_datetime": "YYYY-MM-DD HH:MM:SS WIB/WITA/WIT" atau null,\n'
        '  "reference_number": "nomor referensi / ID transaksi / RRN" atau "",\n'
        '  "payment_channel": "QRIS / BCA / BRI / Mandiri / BNI / DANA / GoPay / OVO / ShopeePay / lainnya",\n'
        '  "sender_name": "nama pengirim atau kosong",\n'
        '  "recipient_name": "nama penerima / merchant atau kosong",\n'
        '  "is_edited_or_suspicious": true atau false,\n'
        '  "confidence": angka desimal 0.0 sampai 1.0,\n'
        '  "notes": "ringkasan singkat 1 kalimat"\n'
        "}"
    )

    client = OpenAI(api_key=api_key, base_url=base_url, timeout=45.0, max_retries=1)
    resp = client.chat.completions.create(
        model=vision_model,
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": image_data_url}},
                ],
            }
        ],
        temperature=0.0,
        max_tokens=700,
    )
    raw_text = (resp.choices[0].message.content or "").strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.IGNORECASE).strip()
    match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if not match:
        raise ValueError("Output Vision tidak memuat objek JSON.")
    data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise ValueError("Format JSON Vision tidak valid.")
    return data


def _resolve_system_admin_id(db: Session) -> str | None:
    admin_row = (
        db.query(User)
        .filter(User.role == "admin", User.is_active.is_(True))
        .order_by(User.created_at.asc())
        .first()
    )
    return admin_row.id if admin_row else None


async def _notify_user_telegram_topup_result(
    db: Session,
    user: User,
    plan: SubscriptionPlan,
    item: TopUpRequest,
    decision: str,
    reason_or_note: str,
) -> None:
    user_bot_token = (os.getenv("OMAI_TELEGRAM_BOT_TOKEN") or "").strip()
    if not user_bot_token:
        return
    link = (
        db.query(TelegramCentralLink)
        .filter(
            TelegramCentralLink.user_id == user.id,
            TelegramCentralLink.is_active.is_(True),
        )
        .first()
    )
    if link is None or not link.telegram_user_id:
        return

    amount_fmt = f"Rp {int(item.amount_idr):,}".replace(",", ".")
    tokens_fmt = f"{int(item.token_amount):,}".replace(",", ".")
    if decision == "approved":
        msg_html = (
            "✅ <b>TOP UP DISETUJUI OTOMATIS</b>\n\n"
            f"<b>Paket:</b> {html.escape(plan.name)}\n"
            f"<b>Nominal:</b> {amount_fmt}\n"
            f"<b>Token Ditambahkan:</b> +{tokens_fmt} token\n"
            f"<b>ID Transaksi:</b> <code>{html.escape(str(item.id))}</code>\n\n"
            "Saldo token Anda sudah aktif dan siap digunakan."
        )
    else:
        msg_html = (
            "❌ <b>PENGAJUAN TOP UP DITOLAK OTOMATIS</b>\n\n"
            f"<b>Paket:</b> {html.escape(plan.name)}\n"
            f"<b>Nominal Tagihan:</b> {amount_fmt}\n"
            f"<b>ID Transaksi:</b> <code>{html.escape(str(item.id))}</code>\n"
            f"<b>Alasan:</b> {html.escape(reason_or_note)}\n\n"
            "Silakan periksa kembali bukti pembayaran dan ajukan ulang melalui menu Top Up."
        )

    try:
        async with httpx.AsyncClient(timeout=15) as client:
            await client.post(
                f"https://api.telegram.org/bot{user_bot_token}/sendMessage",
                json={
                    "chat_id": int(link.telegram_user_id),
                    "text": msg_html,
                    "parse_mode": "HTML",
                },
            )
    except Exception as exc:
        logger.warning("Gagal kirim notifikasi hasil topup ke Telegram user %s: %s", user.id, exc)


async def _send_omaipay_audit_report(
    user: User,
    plan: SubscriptionPlan,
    item: TopUpRequest,
    proof_path: Path | None,
    verdict: str,
    summary_lines: list[str],
    include_manual_buttons: bool,
) -> bool:
    bot_token = (os.getenv("TOPUP_TELEGRAM_BOT_TOKEN") or "").strip()
    raw_chat_ids = (os.getenv("TOPUP_TELEGRAM_ADMIN_CHAT_ID") or "").strip()
    chat_ids = [x.strip() for x in raw_chat_ids.split(",") if x.strip()]
    if not bot_token or not chat_ids:
        return False

    header_map = {
        "approved": "✅ <b>TOP UP DISETUJUI OTOMATIS (OMAI PAY AI)</b>",
        "rejected": "❌ <b>TOP UP DITOLAK OTOMATIS (OMAI PAY AI)</b>",
        "manual_review": "⚠️ <b>TOP UP PERLU TINJAUAN MANUAL (PRA-VALIDASI AI)</b>",
    }
    header = header_map.get(verdict, "💳 <b>LAPORAN VERIFIKASI TOP UP</b>")

    amount_fmt = f"Rp {int(item.amount_idr):,}".replace(",", ".")
    tokens_fmt = f"{int(item.token_amount):,}".replace(",", ".")
    ts_wit = wit_now().strftime("%d-%m-%Y %H:%M:%S WIT")

    detail_audit = "\n".join(f"• {html.escape(line)}" for line in summary_lines)
    caption_html = (
        f"{header}\n\n"
        f"<b>Nama:</b> {html.escape(user.full_name or '-')}\n"
        f"<b>Email:</b> {html.escape(user.email or '-')}\n"
        f"<b>Paket:</b> {html.escape(plan.name)}\n"
        f"<b>Tagihan:</b> {amount_fmt} ({tokens_fmt} token)\n"
        f"<b>Waktu Audit:</b> {ts_wit}\n"
        f"<b>ID Transaksi:</b> <code>{html.escape(str(item.id))}</code>\n\n"
        f"<b>Hasil Validasi AI:</b>\n{detail_audit}"
    )[:1020]

    markup_dict = build_topup_review_markup(str(item.id)) if include_manual_buttons else None
    markup_json = json.dumps(markup_dict, ensure_ascii=False) if markup_dict else None
    has_proof = proof_path is not None and proof_path.is_file()

    sent_any = False
    async with httpx.AsyncClient(timeout=30) as client:
        for cid in chat_ids:
            try:
                if not has_proof:
                    payload: dict[str, Any] = {
                        "chat_id": cid,
                        "text": caption_html,
                        "parse_mode": "HTML",
                    }
                    if markup_dict:
                        payload["reply_markup"] = markup_dict
                    resp = await client.post(
                        f"https://api.telegram.org/bot{bot_token}/sendMessage",
                        json=payload,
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
                    form_data: dict[str, Any] = {
                        "chat_id": cid,
                        "caption": caption_html,
                        "parse_mode": "HTML",
                    }
                    if markup_json:
                        form_data["reply_markup"] = markup_json
                    with proof_path.open("rb") as fh:
                        resp = await client.post(
                            f"https://api.telegram.org/bot{bot_token}/{method}",
                            data=form_data,
                            files={field: (proof_path.name, fh, mime)},
                        )
                res_json = resp.json()
                if resp.status_code == 200 and res_json.get("ok"):
                    sent_any = True
            except Exception as exc:
                logger.warning("Gagal kirim laporan audit OMAI Pay ke %s: %s", cid, exc)

    return sent_any


async def run_auto_topup_verification(
    db: Session,
    user: User,
    plan: SubscriptionPlan,
    item: TopUpRequest,
) -> dict[str, Any]:
    """Jalankan verifikasi, validasi, dan keputusan otomatis untuk pengajuan Top Up."""
    if not _env_bool("TOPUP_AUTO_VERIFY_ENABLED", True):
        return {"handled": False, "reason": "auto_verify_disabled"}

    if item.status != "pending":
        return {"handled": True, "decision": item.status, "reason": "already_processed"}

    from app.api.routes_topup import process_topup_review_decision

    expected_dir = (PROOF_DIR / str(user.id)).resolve()
    proof_path = (PROOF_DIR / str(user.id) / item.proof_file).resolve()
    if proof_path.parent != expected_dir or not proof_path.is_file():
        return {"handled": False, "reason": "proof_file_missing"}

    raw_bytes = proof_path.read_bytes()
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    audit_index = _load_audit_index()

    verdict = "manual_review"
    reason_text = ""
    summary_lines: list[str] = []
    ref_norm = ""

    existing_hash_tx = audit_index["hashes"].get(file_sha256)
    if existing_hash_tx and str(existing_hash_tx) != str(item.id):
        verdict = "rejected"
        reason_text = "File bukti pembayaran duplikat (pernah dipakai pada transaksi lain)."
        summary_lines = [
            "Status: Ditolak Otomatis (Duplikat File)",
            f"Keterangan: {reason_text}",
            f"Hash SHA-256: {file_sha256[:16]}...",
        ]
    else:
        data_url = _encode_proof_to_data_url(proof_path)
        if not data_url:
            verdict = "manual_review"
            reason_text = "Format berkas memerlukan pemeriksaan visual langsung oleh admin."
            summary_lines = [
                "Status: Perlu Tinjauan Manual",
                f"Keterangan: {reason_text}",
            ]
        else:
            try:
                parsed = _analyze_receipt_with_vision(data_url, int(item.amount_idr))
            except Exception as exc:
                logger.warning("Vision auto-verify fallback ke manual untuk %s: %s", item.id, exc)
                verdict = "manual_review"
                reason_text = "Layanan pembacaan struk sedang sibuk; diteruskan ke admin."
                summary_lines = [
                    "Status: Perlu Tinjauan Manual",
                    f"Keterangan: {reason_text}",
                ]
            else:
                is_receipt = bool(parsed.get("is_payment_receipt"))
                pay_status = str(parsed.get("payment_status") or "unknown").strip().lower()
                detected_idr = _parse_int_idr(parsed.get("amount_idr"))
                tx_dt_str = str(parsed.get("transaction_datetime") or "").strip()
                tx_dt_utc = _parse_receipt_datetime_utc(tx_dt_str)
                ref_norm = _normalize_ref(parsed.get("reference_number"))
                channel = str(parsed.get("payment_channel") or "-").strip()
                recipient = str(parsed.get("recipient_name") or "-").strip()
                suspicious = bool(parsed.get("is_edited_or_suspicious"))
                try:
                    confidence = float(parsed.get("confidence") or 0.0)
                except (TypeError, ValueError):
                    confidence = 0.0
                ai_note = str(parsed.get("notes") or "-").strip()

                expected_idr = int(item.amount_idr)
                min_conf = _min_confidence()
                keywords = _merchant_keywords()

                summary_lines = [
                    f"Kanal / Penerima: {channel} -> {recipient}",
                    f"Nominal Terbaca: {'Rp ' + f'{detected_idr:,}'.replace(',', '.') if detected_idr else 'Tidak terbaca'}",
                    f"Status Struk: {pay_status.upper()} (Confidence: {int(confidence * 100)}%)",
                    f"Waktu & Ref: {tx_dt_str or '-'} | Ref: {ref_norm or '-'}",
                    f"Catatan Vision: {ai_note}",
                ]

                existing_ref_tx = audit_index["refs"].get(ref_norm) if ref_norm else None
                if not existing_ref_tx and ref_norm:
                    dup_db = (
                        db.query(TopUpRequest.id)
                        .filter(
                            TopUpRequest.id != item.id,
                            TopUpRequest.status == "approved",
                            TopUpRequest.admin_note.ilike(f"%REF:{ref_norm}%"),
                        )
                        .first()
                    )
                    if dup_db:
                        existing_ref_tx = dup_db[0]

                if not is_receipt and confidence >= 0.80:
                    verdict = "rejected"
                    reason_text = "Berkas yang diunggah bukan bukti transfer atau struk pembayaran."
                elif pay_status == "failed":
                    verdict = "rejected"
                    reason_text = "Status transaksi pada bukti pembayaran tercatat GAGAL."
                elif existing_ref_tx and str(existing_ref_tx) != str(item.id):
                    verdict = "rejected"
                    reason_text = f"Nomor referensi transaksi ({ref_norm}) sudah pernah digunakan."
                elif detected_idr is not None and detected_idr < expected_idr:
                    det_fmt = f"Rp {detected_idr:,}".replace(",", ".")
                    exp_fmt = f"Rp {expected_idr:,}".replace(",", ".")
                    verdict = "rejected"
                    reason_text = f"Nominal transfer kurang ({det_fmt} dari tagihan {exp_fmt})."
                elif tx_dt_utc is not None and item.created_at is not None and tx_dt_utc < (item.created_at - timedelta(hours=24)):
                    verdict = "rejected"
                    reason_text = f"Waktu transaksi pada struk ({tx_dt_str}) sudah kedaluwarsa."
                elif (
                    is_receipt
                    and pay_status == "success"
                    and detected_idr is not None
                    and expected_idr <= detected_idr <= (expected_idr + 999)
                    and not suspicious
                    and confidence >= min_conf
                ):
                    recipient_blob = f"{recipient} {ai_note}".lower()
                    if keywords and not any(kw in recipient_blob for kw in keywords):
                        verdict = "manual_review"
                        reason_text = "Nama penerima/merchant belum cocok dengan kata kunci akun resmi."
                    else:
                        verdict = "approved"
                        reason_text = "Seluruh parameter bukti transfer valid dan terverifikasi otomatis."
                else:
                    verdict = "manual_review"
                    reason_text = "Perlu konfirmasi visual admin (nominal/waktu/kejelasan struk)."

                summary_lines.insert(0, f"Keputusan: {reason_text}")

    admin_id = _resolve_system_admin_id(db)
    ts_wit = wit_now().strftime("%d-%m-%Y %H:%M:%S WIT")

    if verdict == "approved" and _env_bool("TOPUP_AUTO_APPROVE_ENABLED", True):
        audit_note = (
            f"[AUTO-APPROVED OMAI PAY AI | {ts_wit}] "
            f"SHA256:{file_sha256[:24]} "
            f"{'REF:' + ref_norm + ' ' if ref_norm else ''}"
            f"- {reason_text}"
        )
        decision_res = process_topup_review_decision(
            db=db,
            request_id=str(item.id),
            decision="approved",
            reviewed_by_id=admin_id,
            admin_note=audit_note,
        )
        audit_index["hashes"][file_sha256] = str(item.id)
        if ref_norm:
            audit_index["refs"][ref_norm] = str(item.id)
        _save_audit_index(audit_index)

        await _send_omaipay_audit_report(
            user=user,
            plan=plan,
            item=item,
            proof_path=proof_path,
            verdict="approved",
            summary_lines=summary_lines,
            include_manual_buttons=False,
        )
        await _notify_user_telegram_topup_result(
            db=db,
            user=user,
            plan=plan,
            item=item,
            decision="approved",
            reason_or_note=reason_text,
        )
        return {
            "handled": True,
            "decision": "approved",
            "message": decision_res["message"],
            "reason": reason_text,
        }

    if verdict == "rejected":
        audit_note = (
            f"[AUTO-REJECTED OMAI PAY AI | {ts_wit}] "
            f"SHA256:{file_sha256[:24]} - {reason_text}"
        )
        process_topup_review_decision(
            db=db,
            request_id=str(item.id),
            decision="rejected",
            reviewed_by_id=admin_id,
            admin_note=audit_note,
        )
        await _send_omaipay_audit_report(
            user=user,
            plan=plan,
            item=item,
            proof_path=proof_path,
            verdict="rejected",
            summary_lines=summary_lines,
            include_manual_buttons=False,
        )
        await _notify_user_telegram_topup_result(
            db=db,
            user=user,
            plan=plan,
            item=item,
            decision="rejected",
            reason_or_note=reason_text,
        )
        return {
            "handled": True,
            "decision": "rejected",
            "message": f"Pengajuan Top Up ditolak otomatis: {reason_text}",
            "reason": reason_text,
        }

    await _send_omaipay_audit_report(
        user=user,
        plan=plan,
        item=item,
        proof_path=proof_path,
        verdict="manual_review",
        summary_lines=summary_lines,
        include_manual_buttons=True,
    )
    return {
        "handled": True,
        "decision": "pending",
        "message": "Pengajuan Top Up berhasil dikirim dan diteruskan ke admin untuk tinjauan manual.",
        "reason": reason_text,
    }
