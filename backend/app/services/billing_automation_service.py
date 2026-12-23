"""Layanan Metering Token Automasi, Batas Paket, Kwitansi PDF, Payment Webhook & Monitoring Admin."""

import hashlib
import hmac
import json
import logging
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import OMAI_TELEGRAM_BOT_TOKEN
from app.models.automation import (
    AutomationExecution,
    AutomationWorkflow,
    AutomationWorkflowAccess,
)
from app.models.subscription import (
    SubscriptionPlan,
    TokenTransaction,
    UserSubscription,
)
from app.models.sumopod_model_quota import SumopodModelQuota
from app.models.telegram_central_link import TelegramCentralLink
from app.models.token_usage import TokenUsage
from app.models.topup import TopUpRequest
from app.models.user import User
from app.services.document_service import STORAGE_DIR
from app.services.quota_service import WIT, daily_token_usage
from app.services.token_counter import estimate_tokens
from app.services.token_service import _get_wallet, _lock_user, utc_now, wit_now

logger = logging.getLogger(__name__)

RECEIPTS_DIR = STORAGE_DIR / "receipts"

# Konfigurasi batas automasi berdasarkan kode paket aktif
PLAN_AUTOMATION_LIMITS: dict[str, dict[str, Any]] = {
    "starter": {
        "tier_name": "Starter",
        "max_active_automations": 3,
        "max_schedules": 2,
        "max_executions_per_hour": 15,
    },
    "basic": {
        "tier_name": "Basic",
        "max_active_automations": 3,
        "max_schedules": 2,
        "max_executions_per_hour": 15,
    },
    "regular": {
        "tier_name": "Regular",
        "max_active_automations": 10,
        "max_schedules": 5,
        "max_executions_per_hour": 40,
    },
    "pro": {
        "tier_name": "Pro",
        "max_active_automations": 10,
        "max_schedules": 5,
        "max_executions_per_hour": 40,
    },
    "professional": {
        "tier_name": "Professional",
        "max_active_automations": 25,
        "max_schedules": 15,
        "max_executions_per_hour": 100,
    },
    "premium": {
        "tier_name": "Premium",
        "max_active_automations": 25,
        "max_schedules": 15,
        "max_executions_per_hour": 100,
    },
    "business": {
        "tier_name": "Business",
        "max_active_automations": 50,
        "max_schedules": 30,
        "max_executions_per_hour": 200,
    },
}

DEFAULT_PLAN_LIMIT = PLAN_AUTOMATION_LIMITS["starter"]
AUTOMATION_BASE_NON_AI_TOKENS = 50
AUTOMATION_RESERVE_ESTIMATE = 2500
AUTOMATION_MAX_BILLABLE_TOKENS = 100_000


# ==============================================================================
# 1. Evaluasi Paket Aktif & Batas Automasi
# ==============================================================================
def get_user_active_plan_info(db: Session, user: User) -> dict[str, Any]:
    now_wit = datetime.now(WIT).replace(tzinfo=None)
    sub_row = (
        db.query(UserSubscription, SubscriptionPlan)
        .join(SubscriptionPlan, UserSubscription.plan_id == SubscriptionPlan.id)
        .filter(
            UserSubscription.user_id == user.id,
            UserSubscription.status == "active",
            UserSubscription.current_period_start <= now_wit,
            UserSubscription.current_period_end > now_wit,
            SubscriptionPlan.is_active.is_(True),
        )
        .order_by(UserSubscription.current_period_end.desc())
        .first()
    )

    is_admin = str(getattr(user, "role", "") or "").lower() in {"admin", "superadmin"}
    if is_admin:
        plan_code = sub_row[1].code.lower() if sub_row else "admin"
        plan_name = sub_row[1].name if sub_row else "Administrator (Unlimited)"
        return {
            "plan_code": plan_code,
            "plan_name": plan_name,
            "is_admin": True,
            "period_end": sub_row[0].current_period_end.isoformat() if sub_row else None,
            "max_active_automations": 999,
            "max_schedules": 999,
            "max_executions_per_hour": 500,
        }

    if sub_row:
        user_sub, plan = sub_row
        code = str(plan.code or "starter").strip().lower()
        limits = PLAN_AUTOMATION_LIMITS.get(code, DEFAULT_PLAN_LIMIT)
        plan_max_auto = getattr(plan, "max_automations", None)
        max_active_auto = int(plan_max_auto) if plan_max_auto is not None else int(limits["max_active_automations"])
        return {
            "plan_code": code,
            "plan_name": plan.name,
            "is_admin": False,
            "period_end": user_sub.current_period_end.isoformat() if user_sub.current_period_end else None,
            "max_active_automations": max_active_auto,
            "max_schedules": max_active_auto,
            "max_executions_per_hour": int(limits["max_executions_per_hour"]),
        }

    return {
        "plan_code": "none",
        "plan_name": "Belum Berlangganan",
        "is_admin": False,
        "period_end": None,
        "max_active_automations": 0,
        "max_schedules": 0,
        "max_executions_per_hour": 0,
    }


def count_user_active_automations(db: Session, user_id: str) -> int:
    owned_ids = {
        str(row[0])
        for row in db.query(AutomationWorkflow.id)
        .filter(
            AutomationWorkflow.created_by == str(user_id),
            AutomationWorkflow.is_active.is_(True),
            AutomationWorkflow.is_published.is_(True),
        )
        .all()
    }
    granted_ids = {
        str(row[0])
        for row in db.query(AutomationWorkflowAccess.workflow_id)
        .join(AutomationWorkflow, AutomationWorkflow.id == AutomationWorkflowAccess.workflow_id)
        .filter(
            AutomationWorkflowAccess.user_id == str(user_id),
            AutomationWorkflowAccess.is_allowed.is_(True),
            AutomationWorkflow.is_active.is_(True),
            AutomationWorkflow.is_published.is_(True),
        )
        .all()
    }
    return len(owned_ids | granted_ids)


def count_user_active_schedules(user_id: str) -> int:
    from app.services.automation_scheduler import _load_schedules

    prefix = f"{user_id}:"
    all_sched = _load_schedules()
    return sum(
        1
        for k, v in all_sched.items()
        if k.startswith(prefix) and isinstance(v, dict) and v.get("enabled")
    )


def enforce_automation_creation_limit(db: Session, user: User) -> dict[str, Any]:
    plan_info = get_user_active_plan_info(db, user)
    if plan_info["is_admin"]:
        return plan_info
    current_cnt = count_user_active_automations(db, str(user.id))
    max_allowed = int(plan_info["max_active_automations"])
    if current_cnt >= max_allowed:
        raise HTTPException(
            status_code=403,
            detail=(
                f"Batas automasi aktif paket {plan_info['plan_name']} tercapai "
                f"({current_cnt}/{max_allowed}). Hapus automasi lama atau upgrade paket di menu Token & TopUp."
            ),
        )
    return plan_info


def enforce_schedule_limit(db: Session, user: User, workflow_id: str) -> dict[str, Any]:
    from app.services.automation_scheduler import get_user_workflow_schedule

    plan_info = get_user_active_plan_info(db, user)
    if plan_info["is_admin"]:
        return plan_info
    # Mengubah jadwal workflow yang sudah terjadwal tidak menambah kuota
    if get_user_workflow_schedule(str(user.id), str(workflow_id)) is not None:
        return plan_info
    current_sched = count_user_active_schedules(str(user.id))
    max_sched = int(plan_info["max_schedules"])
    if current_sched >= max_sched:
        raise HTTPException(
            status_code=403,
            detail=(
                f"Batas jadwal otomatis paket {plan_info['plan_name']} tercapai "
                f"({current_sched}/{max_sched}). Matikan salah satu jadwal atau upgrade paket."
            ),
        )
    return plan_info


def get_user_limits_summary(db: Session, user: User) -> dict[str, Any]:
    plan_info = get_user_active_plan_info(db, user)
    daily_limit, daily_used = daily_token_usage(db, user)
    wallet = _get_wallet(db, user.id)
    now = datetime.utcnow()
    hourly_runs = (
        db.query(func.count(AutomationExecution.id))
        .filter(
            AutomationExecution.user_id == user.id,
            AutomationExecution.created_at >= now - timedelta(hours=1),
        )
        .scalar()
        or 0
    )
    return {
        "plan_code": plan_info["plan_code"],
        "plan_name": plan_info["plan_name"],
        "period_end": plan_info["period_end"],
        "automations_used": count_user_active_automations(db, str(user.id)),
        "automations_limit": plan_info["max_active_automations"],
        "schedules_used": count_user_active_schedules(str(user.id)),
        "schedules_limit": plan_info["max_schedules"],
        "hourly_runs_used": int(hourly_runs),
        "hourly_runs_limit": plan_info["max_executions_per_hour"],
        "daily_token_limit": daily_limit,
        "daily_token_used": daily_used,
        "topup_balance": int(wallet.topup_balance or 0),
    }


# ==============================================================================
# 2. Ekstraksi Penggunaan Token Nyata dari Hasil Workflow n8n
# ==============================================================================
def _safe_token_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def extract_automation_token_usage(
    result: Any,
    input_data: dict[str, Any] | None = None,
) -> tuple[int, int, int, str]:
    """
    Ambil pemakaian token nyata dari payload `_omai_usage` hasil node AI n8n.
    Jika workflow tidak memiliki node AI, kenakan biaya operasional minimal (50 token).
    """
    usage_obj: dict[str, Any] | None = None
    if isinstance(result, dict):
        if isinstance(result.get("_omai_usage"), dict):
            usage_obj = result.get("_omai_usage")
        elif isinstance(result.get("usage"), dict):
            usage_obj = result.get("usage")
    elif isinstance(result, list):
        for elem in result:
            if isinstance(elem, dict) and isinstance(elem.get("_omai_usage"), dict):
                usage_obj = elem.get("_omai_usage")
                break

    try:
        out_str = json.dumps(result, ensure_ascii=False, default=str)
        in_str = json.dumps(input_data or {}, ensure_ascii=False, default=str)
    except Exception:
        out_str, in_str = str(result or ""), ""

    input_est = max(1, estimate_tokens(in_str))
    output_est = max(1, estimate_tokens(out_str))
    prompt_cap = min(
        AUTOMATION_MAX_BILLABLE_TOKENS,
        max(4_000, input_est * 4 + 2_000),
    )
    completion_cap = min(
        AUTOMATION_MAX_BILLABLE_TOKENS,
        max(8_000, output_est * 4 + 2_000),
    )

    if usage_obj:
        p_tok = _safe_token_int(usage_obj.get("prompt_tokens"))
        c_tok = _safe_token_int(usage_obj.get("completion_tokens"))
        t_tok = _safe_token_int(usage_obj.get("total_tokens"))
        if p_tok == 0 and c_tok == 0 and t_tok > 0:
            p_tok = min(t_tok, input_est)
            c_tok = max(0, t_tok - p_tok)
        elif p_tok == 0 and c_tok > 0 and t_tok > c_tok:
            p_tok = t_tok - c_tok
        elif c_tok == 0 and p_tok > 0 and t_tok > p_tok:
            c_tok = t_tok - p_tok
        p_tok = min(p_tok, prompt_cap)
        c_tok = min(c_tok, completion_cap)
        if p_tok + c_tok > AUTOMATION_MAX_BILLABLE_TOKENS:
            c_tok = max(0, AUTOMATION_MAX_BILLABLE_TOKENS - p_tok)
        t_tok = p_tok + c_tok
        model_name = str(usage_obj.get("model") or "automation-ai").strip()[:95]
        if t_tok > 0:
            return p_tok, c_tok, t_tok, model_name

    # Fallback proporsional bagi workflow lama yang belum mengembalikan _omai_usage
    if len(out_str) > 600:
        est_prompt = min(prompt_cap, max(40, input_est + 80))
        est_comp = min(completion_cap, max(40, output_est))
        if est_prompt + est_comp > AUTOMATION_MAX_BILLABLE_TOKENS:
            est_comp = max(0, AUTOMATION_MAX_BILLABLE_TOKENS - est_prompt)
        return est_prompt, est_comp, est_prompt + est_comp, "automation-workflow"

    return 25, 25, AUTOMATION_BASE_NON_AI_TOKENS, "automation-http"


# ==============================================================================
# 3. Kwitansi Pembayaran PDF Otomatis & Pengiriman Telegram
# ==============================================================================
def receipt_file_id_for_topup(request_id: str) -> str:
    return hashlib.sha256(f"receipt:{request_id}".encode("utf-8")).hexdigest()[:12]


def generate_topup_receipt_pdf(
    db: Session,
    item: TopUpRequest,
    user: User,
    plan_name: str = "",
    balance_after: int | None = None,
) -> Path | None:
    """Bangun Kwitansi Pembayaran PDF resmi, simpan ke File Saya & direktori receipts."""
    RECEIPTS_DIR.mkdir(parents=True, exist_ok=True)
    wit_time = datetime.now(WIT).strftime("%d-%m-%Y %H:%M WIT")
    inv_no = f"INV-OMAI-{item.id[:8].upper()}"
    pkg_label = plan_name or item.package_code.upper()
    bal_line = f"{balance_after:,} token" if balance_after is not None else "-"
    note_line = (item.admin_note or "Terverifikasi otomatis oleh sistem billing OM.AI").strip()

    body_md = (
        "<!-- template: executive_navy -->\n"
        f"# KWITANSI PEMBAYARAN ONE MASTER AI\n\n"
        f"**Nomor Kwitansi:** {inv_no}\n"
        f"**Tanggal Terbit:** {wit_time}\n"
        f"**Status Pembayaran:** LUNAS (APPROVED)\n\n"
        "## Rincian Pelanggan\n"
        f"- **Nama Lengkap:** {user.full_name or user.email}\n"
        f"- **Email Akun:** {user.email}\n"
        f"- **Metode Pembayaran:** {str(item.payment_method or 'qris').upper()}\n\n"
        "## Rincian Transaksi\n"
        "| Deskripsi | Detail |\n"
        "| --- | --- |\n"
        f"| Paket / Produk | {pkg_label} (`{item.package_code}`) |\n"
        f"| Nominal Pembayaran | Rp {int(item.amount_idr):,} |\n"
        f"| Kredit Token Ditambahkan | +{int(item.token_amount):,} token |\n"
        f"| Saldo Top Up Setelah Transaksi | {bal_line} |\n"
        f"| Referensi Transaksi | `{item.id}` |\n\n"
        "## Catatan Verifikasi\n"
        f"> {note_line}\n\n"
        "Dokumen kwitansi ini diterbitkan secara otomatis oleh sistem billing **ONE MASTER AI (OM.AI)** "
        "di bawah **Gamalama Mind & Heart Tech** dan sah sebagai bukti transaksi digital.\n"
    )

    fid = receipt_file_id_for_topup(item.id)
    title = f"Kwitansi TopUp {inv_no}"
    pdf_path: Path | None = None
    try:
        create_fn = None
        for mod_name in (
            "app.services.telegram_workspace_service",
            "app.api.routes_telegram_central",
            "app.services.workspace_service",
        ):
            try:
                mod = __import__(mod_name, fromlist=["create_user_document"])
                if hasattr(mod, "create_user_document"):
                    create_fn = getattr(mod, "create_user_document")
                    break
            except Exception:
                continue
        if create_fn is None:
            raise RuntimeError("Fungsi create_user_document tidak ditemukan.")
        create_fn(
            db=db,
            user=user,
            title=title,
            body_text=body_md,
            file_format="pdf",
            file_id=fid,
        )
        from app.services.workspace_service import find_file_by_id
        ws_path = find_file_by_id(str(user.id), fid)
        if ws_path and ws_path.is_file():
            target_copy = RECEIPTS_DIR / f"{item.id}.pdf"
            target_copy.write_bytes(ws_path.read_bytes())
            pdf_path = target_copy
    except Exception as exc:
        logger.warning("Gagal membuat kwitansi PDF topup %s: %s", item.id, exc)
    return pdf_path


def dispatch_topup_receipt_telegram(
    db: Session,
    item: TopUpRequest,
    user: User,
    pdf_path: Path | None,
    plan_name: str = "",
    balance_after: int | None = None,
) -> bool:
    """Kirim notifikasi & file Kwitansi PDF ke Telegram pengguna jika akun tertaut."""
    if not OMAI_TELEGRAM_BOT_TOKEN:
        return False

    link = (
        db.query(TelegramCentralLink)
        .filter(
            TelegramCentralLink.user_id == user.id,
            TelegramCentralLink.is_active.is_(True),
        )
        .first()
    )
    if link is None or not link.telegram_user_id:
        return False

    chat_id = int(link.telegram_user_id)
    inv_no = f"INV-OMAI-{item.id[:8].upper()}"
    pkg_label = plan_name or item.package_code.upper()
    bal_txt = f"{balance_after:,} token" if balance_after is not None else "-"
    caption = (
        f"✅ Pembayaran Top Up Disetujui ({inv_no})\n\n"
        f"Paket: {pkg_label}\n"
        f"Nominal: Rp {int(item.amount_idr):,}\n"
        f"Token Masuk: +{int(item.token_amount):,} token\n"
        f"Saldo Top Up: {bal_txt}\n\n"
        "Kwitansi PDF juga tersimpan otomatis di menu 📁 File Saya."
    )

    try:
        with httpx.Client(timeout=20.0) as client:
            if pdf_path and pdf_path.is_file():
                with open(pdf_path, "rb") as fp:
                    resp = client.post(
                        f"https://api.telegram.org/bot{OMAI_TELEGRAM_BOT_TOKEN}/sendDocument",
                        data={"chat_id": str(chat_id), "caption": caption[:1000]},
                        files={"document": (f"{inv_no}.pdf", fp, "application/pdf")},
                    )
                if resp.status_code == 200:
                    return True
            resp2 = client.post(
                f"https://api.telegram.org/bot{OMAI_TELEGRAM_BOT_TOKEN}/sendMessage",
                json={"chat_id": chat_id, "text": caption},
            )
            return resp2.status_code == 200
    except Exception as exc:
        logger.warning("Gagal kirim kwitansi Telegram untuk topup %s: %s", item.id, exc)
        return False


def generate_and_dispatch_topup_receipt(
    db: Session,
    item: TopUpRequest,
    plan_name: str = "",
    balance_after: int | None = None,
) -> Path | None:
    user = db.get(User, item.user_id)
    if user is None:
        return None
    pdf_path = generate_topup_receipt_pdf(
        db=db,
        item=item,
        user=user,
        plan_name=plan_name,
        balance_after=balance_after,
    )
    dispatch_topup_receipt_telegram(
        db=db,
        item=item,
        user=user,
        pdf_path=pdf_path,
        plan_name=plan_name,
        balance_after=balance_after,
    )
    return pdf_path


# ==============================================================================
# 4. Payment Gateway Webhook Otomatis (Midtrans / Xendit / Tripay / HMAC)
# ==============================================================================
def verify_payment_webhook_signature(
    raw_body: bytes,
    payload: dict[str, Any],
    headers: dict[str, str],
) -> tuple[bool, str]:
    secret = (
        os.getenv("PAYMENT_WEBHOOK_SECRET")
        or os.getenv("MIDTRANS_SERVER_KEY")
        or os.getenv("TRIPAY_PRIVATE_KEY")
        or os.getenv("XENDIT_CALLBACK_TOKEN")
        or ""
    ).strip()
    if not secret:
        return False, "PAYMENT_WEBHOOK_SECRET belum dikonfigurasi di server."

    low_headers = {k.lower(): v for k, v in headers.items()}

    # 1. Xendit x-callback-token
    xendit_token = low_headers.get("x-callback-token", "").strip()
    if xendit_token and hmac.compare_digest(xendit_token, secret):
        return True, "xendit"

    # 2. Midtrans SHA512(order_id + status_code + gross_amount + server_key)
    midtrans_sig = str(payload.get("signature_key") or "").strip()
    if midtrans_sig:
        order_id = str(payload.get("order_id") or "")
        status_code = str(payload.get("status_code") or "")
        gross_amount = str(payload.get("gross_amount") or "")
        expected_mt = hashlib.sha512(
            f"{order_id}{status_code}{gross_amount}{secret}".encode("utf-8")
        ).hexdigest()
        if hmac.compare_digest(midtrans_sig.lower(), expected_mt.lower()):
            return True, "midtrans"

    # 3. Tripay / Generic HMAC-SHA256 pada raw body
    hmac_hdr = (
        low_headers.get("x-callback-signature")
        or low_headers.get("x-omai-payment-signature")
        or ""
    ).strip()
    if hmac_hdr:
        expected_hmac = hmac.new(
            secret.encode("utf-8"),
            raw_body,
            hashlib.sha256,
        ).hexdigest()
        if hmac.compare_digest(hmac_hdr.lower(), expected_hmac.lower()):
            return True, "hmac_sha256"

    return False, "Tanda tangan webhook pembayaran tidak valid."


def process_payment_webhook_settlement(
    db: Session,
    payload: dict[str, Any],
    provider_label: str,
) -> dict[str, Any]:
    """Kreditkan token otomatis dan aktifkan paket saat payment gateway mengirim status PAID."""
    status_raw = str(
        payload.get("transaction_status")
        or payload.get("status")
        or ""
    ).strip().lower()
    paid_statuses = {"settlement", "capture", "paid", "completed", "succeeded"}
    if status_raw not in paid_statuses:
        return {"ok": True, "ignored": True, "status": status_raw}

    ref_id = str(
        payload.get("request_id")
        or payload.get("order_id")
        or payload.get("merchant_ref")
        or payload.get("external_id")
        or ""
    ).strip()
    if not ref_id:
        raise HTTPException(status_code=400, detail="order_id / request_id tidak ditemukan pada webhook.")

    initial = db.query(TopUpRequest.user_id).filter(TopUpRequest.id == ref_id).first()
    if initial is None:
        raise HTTPException(status_code=404, detail="Transaksi Top Up tidak ditemukan.")

    user_id = initial[0]
    if _lock_user(db, user_id) is None:
        raise HTTPException(status_code=404, detail="Pengguna tidak ditemukan.")

    wallet = _get_wallet(db, user_id)
    item = (
        db.query(TopUpRequest)
        .filter(TopUpRequest.id == ref_id)
        .with_for_update()
        .first()
    )
    if item is None:
        raise HTTPException(status_code=404, detail="Transaksi Top Up tidak ditemukan.")
    if item.status == "approved":
        return {"ok": True, "already_processed": True, "request_id": item.id}
    if item.status != "pending":
        return {"ok": True, "ignored": True, "current_status": item.status}

    aliases = {"basic": "starter", "pro": "regular", "premium": "professional"}
    canon = aliases.get(item.package_code.strip().lower(), item.package_code.strip().lower())
    plan = (
        db.query(SubscriptionPlan)
        .filter(SubscriptionPlan.code == canon)
        .with_for_update()
        .first()
    )

    credited_tokens = int(item.token_amount)
    wallet.topup_balance += credited_tokens
    balance_after = int(wallet.topup_balance)

    db.add(
        TokenTransaction(
            id=str(uuid.uuid4()),
            user_id=user_id,
            transaction_type="topup",
            amount=credited_tokens,
            balance_after=balance_after,
            reference=f"topup:{item.id}",
            description=f"Top Up Otomatis ({provider_label}): {item.package_code}, Rp{int(item.amount_idr):,}.",
        )
    )

    now_wit = wit_now()
    plan_name = plan.name if plan else item.package_code.upper()
    if plan and plan.is_active:
        active_rows = (
            db.query(UserSubscription)
            .filter(
                UserSubscription.user_id == user_id,
                UserSubscription.status == "active",
            )
            .order_by(UserSubscription.current_period_start.desc())
            .all()
        )
        cur_sub = next(
            (r for r in active_rows if r.current_period_start <= now_wit and r.current_period_end > now_wit),
            None,
        )
        should_activate = cur_sub is None
        if cur_sub is not None:
            cur_plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.id == cur_sub.plan_id).first()
            cur_ord = int(cur_plan.sort_order) if cur_plan else 99
            if int(plan.sort_order) > cur_ord:
                should_activate = True
        if should_activate:
            for old_s in active_rows:
                old_s.status = "expired" if old_s.current_period_end <= now_wit else "replaced"
            db.add(
                UserSubscription(
                    user_id=user_id,
                    plan_id=plan.id,
                    status="active",
                    daily_token_limit=int(plan.daily_token_limit),
                    current_period_start=now_wit,
                    current_period_end=now_wit + timedelta(days=int(plan.duration_days)),
                )
            )

    item.status = "approved"
    item.admin_note = f"Auto-settled via {provider_label}"
    item.reviewed_at = utc_now()
    db.commit()
    db.refresh(item)

    try:
        generate_and_dispatch_topup_receipt(
            db=db,
            item=item,
            plan_name=plan_name,
            balance_after=balance_after,
        )
    except Exception:
        logger.exception("Gagal kirim kwitansi otomatis webhook topup %s", item.id)

    return {
        "ok": True,
        "settled": True,
        "request_id": item.id,
        "credited_tokens": credited_tokens,
        "balance_after": balance_after,
    }


# ==============================================================================
# 5. Dashboard Monitoring Admin (LLM Quotas + n8n Health + Billing)
# ==============================================================================
def build_admin_monitoring_overview(db: Session) -> dict[str, Any]:
    from app.services.automation_scheduler import _load_schedules
    from app.services.llm_router import get_llm_router_status

    now_utc = datetime.utcnow()
    since_24h = now_utc - timedelta(hours=24)
    since_7d = now_utc - timedelta(days=7)
    since_30d = now_utc - timedelta(days=30)
    now_wit = wit_now()

    # 1. LLM Providers & Token Usage
    try:
        router_status = get_llm_router_status()
    except Exception:
        router_status = {}

    sumopod_rows = db.query(SumopodModelQuota).order_by(SumopodModelQuota.model_name.asc()).all()
    sumopod_quotas = []
    for q in sumopod_rows:
        used_since_cal = (
            db.query(func.coalesce(func.sum(TokenUsage.total_tokens), 0))
            .filter(TokenUsage.model == q.model_name, TokenUsage.created_at >= q.calibrated_at)
            .scalar()
            or 0
        )
        sumopod_quotas.append({
            "model_name": q.model_name,
            "quota_limit": int(getattr(q, "quota_limit", 0) or 0),
            "used_since_calibration": int(used_since_cal),
        })

    tokens_24h = int(
        db.query(func.coalesce(func.sum(TokenUsage.total_tokens), 0))
        .filter(TokenUsage.created_at >= since_24h)
        .scalar()
        or 0
    )
    tokens_7d = int(
        db.query(func.coalesce(func.sum(TokenUsage.total_tokens), 0))
        .filter(TokenUsage.created_at >= since_7d)
        .scalar()
        or 0
    )
    auto_tokens_7d = int(
        db.query(func.coalesce(func.sum(TokenUsage.total_tokens), 0))
        .filter(TokenUsage.skill == "automation", TokenUsage.created_at >= since_7d)
        .scalar()
        or 0
    )

    by_model_rows = (
        db.query(
            TokenUsage.model,
            func.count(TokenUsage.id).label("req_count"),
            func.coalesce(func.sum(TokenUsage.total_tokens), 0).label("total_tokens"),
        )
        .filter(TokenUsage.created_at >= since_7d)
        .group_by(TokenUsage.model)
        .order_by(func.sum(TokenUsage.total_tokens).desc())
        .limit(10)
        .all()
    )
    usage_by_model_7d = [
        {
            "model": str(r[0] or "default"),
            "requests": int(r[1] or 0),
            "total_tokens": int(r[2] or 0),
        }
        for r in by_model_rows
    ]

    # 2. Ekosistem Automasi n8n
    total_wf = int(db.query(func.count(AutomationWorkflow.id)).scalar() or 0)
    active_wf = int(
        db.query(func.count(AutomationWorkflow.id))
        .filter(AutomationWorkflow.is_active.is_(True), AutomationWorkflow.is_published.is_(True))
        .scalar()
        or 0
    )
    exec_24h_total = int(
        db.query(func.count(AutomationExecution.id))
        .filter(AutomationExecution.created_at >= since_24h)
        .scalar()
        or 0
    )
    exec_24h_ok = int(
        db.query(func.count(AutomationExecution.id))
        .filter(AutomationExecution.created_at >= since_24h, AutomationExecution.status == "completed")
        .scalar()
        or 0
    )
    exec_24h_failed = int(
        db.query(func.count(AutomationExecution.id))
        .filter(
            AutomationExecution.created_at >= since_24h,
            AutomationExecution.status.in_(["failed", "unknown"]),
        )
        .scalar()
        or 0
    )
    exec_7d_total = int(
        db.query(func.count(AutomationExecution.id))
        .filter(AutomationExecution.created_at >= since_7d)
        .scalar()
        or 0
    )
    exec_7d_ok = int(
        db.query(func.count(AutomationExecution.id))
        .filter(AutomationExecution.created_at >= since_7d, AutomationExecution.status == "completed")
        .scalar()
        or 0
    )
    avg_dur_ms = int(
        db.query(func.coalesce(func.avg(AutomationExecution.duration_ms), 0))
        .filter(AutomationExecution.created_at >= since_7d, AutomationExecution.duration_ms.isnot(None))
        .scalar()
        or 0
    )
    recent_errors = (
        db.query(AutomationExecution)
        .filter(AutomationExecution.status.in_(["failed", "unknown"]))
        .order_by(AutomationExecution.created_at.desc())
        .limit(10)
        .all()
    )
    active_schedules = sum(
        1 for v in _load_schedules().values() if isinstance(v, dict) and v.get("enabled")
    )

    # 3. Billing & Langganan
    pending_topups = int(
        db.query(func.count(TopUpRequest.id))
        .filter(TopUpRequest.status == "pending")
        .scalar()
        or 0
    )
    rev_30d_row = (
        db.query(
            func.count(TopUpRequest.id),
            func.coalesce(func.sum(TopUpRequest.amount_idr), 0),
            func.coalesce(func.sum(TopUpRequest.token_amount), 0),
        )
        .filter(TopUpRequest.status == "approved", TopUpRequest.created_at >= since_30d)
        .first()
    )
    active_subs_count = int(
        db.query(func.count(func.distinct(UserSubscription.user_id)))
        .filter(
            UserSubscription.status == "active",
            UserSubscription.current_period_start <= now_wit,
            UserSubscription.current_period_end > now_wit,
        )
        .scalar()
        or 0
    )
    total_users = int(db.query(func.count(User.id)).scalar() or 0)
    active_accounts = int(
        db.query(func.count(User.id)).filter(User.is_active.is_(True)).scalar() or 0
    )
    active_users_24h = int(
        db.query(func.count(func.distinct(TokenUsage.user_id)))
        .filter(TokenUsage.created_at >= since_24h)
        .scalar()
        or 0
    )

    try:
        from app.services.meter_reconciliation_service import (
            load_last_reconciliation_report,
            reconcile_meters,
        )
        reconciliation = reconcile_meters(db)
        reconciliation["last_scheduled"] = load_last_reconciliation_report()
    except Exception as exc:
        reconciliation = {"status": "error", "error": str(exc)[:200]}

    try:
        from app.services import metrics_service as metrics

        runtime_metrics = metrics.snapshot()
    except Exception:
        runtime_metrics = {}

    return {
        "generated_at_wit": datetime.now(WIT).strftime("%d-%m-%Y %H:%M:%S WIT"),
        "total_users": total_users,
        "active_users": active_users_24h,
        "active_accounts": active_accounts,
        "total_executions_24h": exec_24h_total,
        "failed_executions_24h": exec_24h_failed,
        "total_tokens_24h": tokens_24h,
        "pending_topups": pending_topups,
        "llm": {
            "router_status": router_status,
            "tokens_24h": tokens_24h,
            "tokens_7d": tokens_7d,
            "automation_tokens_7d": auto_tokens_7d,
            "usage_by_model_7d": usage_by_model_7d,
            "sumopod_quotas": sumopod_quotas,
        },
        "automation": {
            "total_workflows": total_wf,
            "active_workflows": active_wf,
            "active_schedules": active_schedules,
            "executions_24h_total": exec_24h_total,
            "executions_24h_success": exec_24h_ok,
            "success_rate_24h_pct": round((exec_24h_ok / exec_24h_total) * 100, 1) if exec_24h_total else 100.0,
            "executions_7d_total": exec_7d_total,
            "executions_7d_success": exec_7d_ok,
            "success_rate_7d_pct": round((exec_7d_ok / exec_7d_total) * 100, 1) if exec_7d_total else 100.0,
            "avg_duration_ms_7d": avg_dur_ms,
            "recent_errors": [
                {
                    "id": e.id,
                    "workflow_name": e.workflow_name,
                    "status": e.status,
                    "error_message": (e.error_message or "")[:200],
                    "created_at": e.created_at.isoformat() if e.created_at else None,
                }
                for e in recent_errors
            ],
        },
        "billing": {
            "total_users": total_users,
            "active_subscribers": active_subs_count,
            "pending_topup_requests": pending_topups,
            "approved_topups_30d_count": int(rev_30d_row[0] or 0) if rev_30d_row else 0,
            "approved_topups_30d_idr": int(rev_30d_row[1] or 0) if rev_30d_row else 0,
            "approved_topups_30d_tokens": int(rev_30d_row[2] or 0) if rev_30d_row else 0,
        },
        "reconciliation": reconciliation,
        "runtime_metrics": runtime_metrics,
    }
