"""Endpoint SuperAdmin: kelola user & skill (khusus role=admin)."""

import hashlib
import json
import secrets
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit
from fastapi import APIRouter, Depends, HTTPException, Request
from app.core.config import (
    OPENAI_MODEL,
    TELEGRAM_WEBHOOK_BASE_URL,
    OMAI_TELEGRAM_BOT_TOKEN,
    OMAI_TELEGRAM_BOT_USERNAME,
    OMAI_TELEGRAM_WEBHOOK_SECRET,
)
from app.services.telegram_client import telegram_api
from pydantic import BaseModel, Field
from sqlalchemy import and_, func, or_, text
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.models.admin_action_log import AdminActionLog
from app.models.conversation import Conversation, Message
from app.models.database import engine, get_db
from app.models.rate_limit import LoginRateLimitAttempt
from app.models.refresh_session import RefreshSession
from app.models.token_usage import TokenUsage
from app.models.sumopod_model_quota import SumopodModelQuota
from app.services.token_service import utc_now
from app.services.sumopod_meter import sync_sumopod_meter_now
from app.services.llm_router import get_llm_router_status
from app.models.token_reservation import TokenReservation
from app.models.token_reservation_result import TokenReservationResult
from app.models.subscription import SubscriptionPlan, TokenWallet, TokenTransaction, UserSubscription
from app.models.topup import TopUpRequest
from app.models.user import User
from app.models.telegram_central_update import TelegramCentralUpdate
from app.models.telegram_central_link import TelegramCentralLink
from app.models.telegram_followup_job import TelegramFollowupJob
from app.models.telegram_account import TelegramAccount
from app.services.master_agent import SKILLS_DIR
from app.api.routes_telegram import activate_telegram_account
from app.services.auth_service import hash_password, verify_password
from app.services.quota_service import WIT, daily_token_usage, effective_daily_token_limit
from app.services.token_service import _lock_user, cancel_reservation, complete_reservation, wit_now

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])


def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(
            status_code=403, detail="Akses khusus administrator."
        )
    return user


ADMIN_PASSWORD_MAX_ATTEMPTS = 5
ADMIN_PASSWORD_WINDOW_SECONDS = 15 * 60


def _admin_password_key_hash(admin_id: str) -> str:
    return hashlib.sha256(
        f"admin-password:{admin_id}".encode("utf-8")
    ).hexdigest()


def verify_admin_password(admin: User, password: str, db: Session) -> None:
    key_hash = _admin_password_key_hash(str(admin.id))
    now = utc_now()
    cutoff = now - timedelta(seconds=ADMIN_PASSWORD_WINDOW_SECONDS)

    db.query(LoginRateLimitAttempt).filter(
        LoginRateLimitAttempt.key_hash == key_hash,
        LoginRateLimitAttempt.created_at < cutoff,
    ).delete(synchronize_session=False)

    recent_failures = (
        db.query(LoginRateLimitAttempt)
        .filter(
            LoginRateLimitAttempt.key_hash == key_hash,
            LoginRateLimitAttempt.created_at >= cutoff,
        )
        .count()
    )
    if recent_failures >= ADMIN_PASSWORD_MAX_ATTEMPTS:
        db.commit()
        raise HTTPException(
            status_code=429,
            detail=(
                "Terlalu banyak percobaan password admin yang salah. "
                "Silakan coba lagi dalam 15 menit."
            ),
            headers={"Retry-After": str(ADMIN_PASSWORD_WINDOW_SECONDS)},
        )

    if not password or not verify_password(password, admin.password_hash):
        db.add(LoginRateLimitAttempt(key_hash=key_hash, created_at=now))
        db.commit()
        raise HTTPException(
            status_code=401,
            detail="Password admin salah. Tindakan dibatalkan.",
        )

    db.query(LoginRateLimitAttempt).filter(
        LoginRateLimitAttempt.key_hash == key_hash
    ).delete(synchronize_session=False)
    db.commit()


def _log_token_history_delete(
    db: Session,
    admin: User,
    action: str,
    detail: dict,
) -> None:
    db.add(
        AdminActionLog(
            admin_user_id=admin.id,
            action=action,
            target_email=None,
            detail=json.dumps(detail, ensure_ascii=False),
            created_at=utc_now(),
        )
    )


# ---------- Schemas ----------


class AdminUserItem(BaseModel):
    id: str
    email: str
    full_name: str
    profession: str
    organization: str
    role: str
    status: str
    is_active: bool
    created_at: str
    package_name: str = "Starter"
    topup_balance: int = 0
    last_login_at: str | None = None

    class Config:
        from_attributes = True


class StatsResponse(BaseModel):
    total_users: int
    active_users: int
    total_conversations: int
    total_messages: int
    total_tokens: int = 0


class AdminPasswordRequest(BaseModel):
    admin_password: str


class ReservationSettlementRequest(BaseModel):
    admin_password: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    skill: str | None = None


class SetRoleRequest(BaseModel):
    role: str  # "user" | "admin"
    admin_password: str


class SetActiveRequest(BaseModel):
    is_active: bool
    admin_password: str


class ResetPasswordRequest(BaseModel):
    new_password: str = Field(..., min_length=12, max_length=128)
    admin_password: str


class SkillItem(BaseModel):
    name: str
    instruction_file: str
    chars: int




# ---------- Monitoring Review Token ----------


@router.get("/reservations/review")
def reservation_review(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Daftar reservasi yang membutuhkan monitoring atau pemulihan."""

    rows = (
        db.query(
            TokenReservation,
            User.email,
            User.full_name,
            TokenReservationResult,
        )
        .join(User, User.id == TokenReservation.user_id)
        .outerjoin(
            TokenReservationResult,
            TokenReservationResult.reservation_id == TokenReservation.id,
        )
        .filter(
            func.lower(User.email) != "bahulabihu@gmail.com",
            or_(
                TokenReservation.status.in_(["pending", "needs_review"]),
                TokenReservationResult.status.in_(["received", "needs_review"]),
            )
        )
        .order_by(TokenReservation.created_at.desc())
        .limit(200)
        .all()
    )

    now_utc = datetime.utcnow()
    items = []

    for reservation, email, full_name, result in rows:
        is_expired = bool(
            reservation.status == "pending"
            and reservation.expires_at is not None
            and reservation.expires_at < now_utc
        )
        items.append({
            "is_expired": is_expired,
            "reservation_id": reservation.id,
            "user_id": reservation.user_id,
            "email": email,
            "full_name": full_name,
            "reservation_status": reservation.status,
            "result_status": result.status if result else None,
            "reserved_topup": int(reservation.reserved_topup or 0),
            "reserved_daily": int(reservation.reserved_daily or 0),
            "actual_tokens": int(reservation.actual_tokens or 0),
            "prompt_tokens": (
                int(result.prompt_tokens)
                if result and result.prompt_tokens is not None else None
            ),
            "completion_tokens": (
                int(result.completion_tokens)
                if result and result.completion_tokens is not None else None
            ),
            "total_tokens": (
                int(result.total_tokens)
                if result and result.total_tokens is not None else None
            ),
            "skill": result.skill if result else None,
            "assistant_message_id": (
                result.assistant_message_id if result else None
            ),
            "result_preview": (
                result.response_content[:300] if result else None
            ),
            "reference": reservation.reference,
            "description": reservation.description,
            "created_at": (
                reservation.created_at.isoformat()
                if reservation.created_at else None
            ),
            "expires_at": (
                reservation.expires_at.isoformat()
                if reservation.expires_at else None
            ),
            "completed_at": (
                reservation.completed_at.isoformat()
                if reservation.completed_at else None
            ),
            "result_created_at": (
                result.created_at.isoformat()
                if result and result.created_at else None
            ),
        })

    return {
        "total": len(items),
        "items": items,
        "limit": 200,
    }


@router.post("/reservations/{reservation_id}/settle")
def settle_reservation_as_admin(
    reservation_id: str,
    payload: ReservationSettlementRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Setujui settlement berdasarkan bukti usage AI yang tersimpan."""
    verify_admin_password(admin, payload.admin_password, db)

    reservation = db.get(TokenReservation, reservation_id)
    if reservation is None:
        raise HTTPException(status_code=404, detail="Reservasi tidak ditemukan.")

    if reservation.status not in {"pending", "needs_review", "completed", "cancelled"}:
        raise HTTPException(
            status_code=409,
            detail="Status reservasi tidak dapat diselesaikan melalui review.",
        )

    result = db.get(TokenReservationResult, reservation_id)
    if result is None:
        raise HTTPException(
            status_code=409,
            detail="Bukti hasil AI tidak ditemukan. Settlement ditolak.",
        )

    if result.user_id != reservation.user_id:
        raise HTTPException(
            status_code=409,
            detail="Pemilik bukti hasil AI tidak cocok dengan reservasi.",
        )

    if result.status not in {"received", "needs_review", "settled"}:
        raise HTTPException(
            status_code=409,
            detail="Status bukti hasil AI tidak dapat diselesaikan.",
        )

    if payload.prompt_tokens is not None and payload.completion_tokens is not None:
        p_in = int(payload.prompt_tokens)
        c_out = int(payload.completion_tokens)
        result.prompt_tokens = p_in
        result.completion_tokens = c_out
        result.total_tokens = p_in + c_out
        if payload.skill and payload.skill.strip():
            result.skill = payload.skill.strip()[:50]
        elif not result.skill:
            result.skill = "general"

    values = (
        result.prompt_tokens,
        result.completion_tokens,
        result.total_tokens,
    )
    if any(value is None for value in values):
        raise HTTPException(
            status_code=409,
            detail="Data token belum lengkap. Perlu pemeriksaan manual.",
        )

    prompt_tokens, completion_tokens, actual_tokens = map(int, values)
    integer_max = 2_147_483_647

    if any(value < 0 or value > integer_max for value in values):
        raise HTTPException(
            status_code=409,
            detail="Angka token di luar batas penyimpanan database.",
        )

    if actual_tokens <= 0 or prompt_tokens + completion_tokens != actual_tokens:
        raise HTTPException(
            status_code=409,
            detail="Total token tidak cocok dengan prompt + completion.",
        )

    if not result.skill or len(result.skill) > 50:
        raise HTTPException(
            status_code=409,
            detail="Data skill hasil AI tidak valid.",
        )

    complete_reservation(
        db=db,
        reservation_id=reservation_id,
        actual_tokens=actual_tokens,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        skill=result.skill,
        allow_needs_review=True,
        allow_cancelled=True,
    )

    settled_result = db.get(TokenReservationResult, reservation_id)
    if settled_result is None:
        raise HTTPException(
            status_code=409,
            detail="Settlement tercatat, tetapi bukti hasil tidak ditemukan.",
        )

    settled_result.status = "settled"
    if settled_result.settled_at is None:
        settled_result.settled_at = datetime.utcnow()
    db.commit()

    return {
        "ok": True,
        "reservation_id": reservation_id,
        "reservation_status": "completed",
        "result_status": "settled",
        "actual_tokens": actual_tokens,
        "message": "Settlement berhasil diverifikasi dan disimpan.",
    }


@router.post("/reservations/release-expired")
def release_expired_reservations_as_admin(
    payload: AdminPasswordRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Lepas seluruh reservasi pending kedaluwarsa yang belum memiliki hasil AI."""
    verify_admin_password(admin, payload.admin_password, db)
    now_utc = datetime.utcnow()
    expired_rows = (
        db.query(TokenReservation)
        .outerjoin(
            TokenReservationResult,
            TokenReservationResult.reservation_id == TokenReservation.id,
        )
        .filter(
            TokenReservation.status == "pending",
            TokenReservation.expires_at.isnot(None),
            TokenReservation.expires_at < now_utc,
            TokenReservationResult.reservation_id.is_(None),
        )
        .all()
    )
    released_count = 0
    released_tokens = 0
    for item in expired_rows:
        amt = int(item.reserved_topup or 0)
        cancel_reservation(db=db, reservation_id=item.id, allow_needs_review=False)
        released_count += 1
        released_tokens += amt
    return {
        "ok": True,
        "released_count": released_count,
        "released_tokens": released_tokens,
        "detail": f"{released_count} reservasi kedaluwarsa dilepas ({released_tokens:,} token dikembalikan).".replace(",", "."),
    }


@router.post("/reservations/{reservation_id}/cancel")
def cancel_reservation_as_admin(
    reservation_id: str,
    payload: AdminPasswordRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Batalkan reservasi pending/needs_review melalui persetujuan Admin."""
    verify_admin_password(admin, payload.admin_password, db)

    cancel_reservation(
        db=db,
        reservation_id=reservation_id,
        allow_needs_review=True,
    )

    return {
        "ok": True,
        "reservation_id": reservation_id,
        "reservation_status": "cancelled",
        "message": "Reservasi dibatalkan dan refund Top Up diproses.",
    }


@router.post("/reservations/{reservation_id}/dismiss")
def dismiss_cancelled_reservation_review(
    reservation_id: str,
    payload: AdminPasswordRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Arsipkan bukti hasil AI pada reservasi yang sudah dibatalkan tanpa memotong saldo ulang."""
    verify_admin_password(admin, payload.admin_password, db)

    reservation = db.get(TokenReservation, reservation_id)
    if reservation is None:
        raise HTTPException(status_code=404, detail="Reservasi tidak ditemukan.")

    if reservation.status != "cancelled":
        raise HTTPException(
            status_code=409,
            detail="Pengarsipan langsung hanya berlaku untuk reservasi berstatus cancelled.",
        )

    result = db.get(TokenReservationResult, reservation_id)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail="Bukti hasil AI untuk reservasi ini tidak ditemukan.",
        )

    result.status = "dismissed"
    if result.settled_at is None:
        result.settled_at = datetime.utcnow()
    db.commit()

    return {
        "ok": True,
        "reservation_id": reservation_id,
        "reservation_status": reservation.status,
        "result_status": "dismissed",
        "message": "Bukti hasil AI pada reservasi yang dibatalkan berhasil ditutup dan diarsipkan.",
    }


# ---------- Statistik ----------


@router.get("/system/overview")
def system_overview(
    admin: User = Depends(require_admin), db: Session = Depends(get_db)
):
    """Ringkasan kesehatan omAI untuk tab Sistem (read-only).

    Semua bagian dikumpulkan dengan query terproteksi: satu kegagalan
    (mis. tabel belum ada sebelum startup membuatnya) tidak membatalkan
    bagian lain — nilainya null dan dicatat di `errors`.
    """
    from app.services.embedding_service import engine_tag
    from app.services.llm_router import get_llm_router_status
    from app.services.semantic_cache import _CACHE_TTL_HOURS, _SIMILARITY_THRESHOLD as _SIM_THR
    from app.models.rate_limit import LoginRateLimitAttempt
    from app.services.storage_service import get_storage_policy
    from app.services.purge_service import is_unpaid_signup_expired

    errors: list[str] = []
    out: dict = {}

    out["provider"] = get_llm_router_status()
    out["embedding_engine"] = engine_tag()
    out["chunk_table"] = "rag_document_chunks"

    try:
        with engine.connect() as conn:
            out["rag_chunks"] = int(
                conn.execute(text("SELECT COUNT(*) FROM rag_document_chunks")).scalar()
            )
            out["rag_users"] = int(
                conn.execute(text("SELECT COUNT(DISTINCT user_id) FROM rag_document_chunks")).scalar()
            )
    except Exception as exc:  # tabel belum ada / pgvector belum terpasang
        out["rag_chunks"] = None
        errors.append(f"RAG chunks: {type(exc).__name__}")

    try:
        from app.models.refresh_session import RefreshSession

        out["active_sessions"] = int(
            db.query(RefreshSession)
            .filter(RefreshSession.revoked_at.is_(None))
            .count()
        )
        out["active_sessions_30d"] = int(
            db.query(RefreshSession)
            .filter(
                RefreshSession.revoked_at.is_(None),
                RefreshSession.created_at >= utc_now() - timedelta(days=30),
            )
            .count()
        )
    except Exception as exc:
        out["active_sessions"] = None
        errors.append(f"Sesi refresh: {type(exc).__name__}")

    try:
        out["login_attempts_1h"] = int(
            db.query(LoginRateLimitAttempt)
            .filter(
                LoginRateLimitAttempt.created_at >= utc_now() - timedelta(hours=1)
            )
            .count()
        )
        top_rows = (
            db.query(
                LoginRateLimitAttempt.key_hash,
                func.count()
                .label("cnt"),
            )
            .filter(
                LoginRateLimitAttempt.created_at >= utc_now() - timedelta(hours=24)
            )
            .group_by(LoginRateLimitAttempt.key_hash)
            .order_by(func.count().desc())
            .limit(5)
            .all()
        )
        out["top_login_attempts_24h"] = [
            {"key_hash": r.key_hash, "count": int(r.cnt)} for r in top_rows
        ]
    except Exception as exc:
        out["login_attempts_1h"] = None
        errors.append(f"Login attempts: {type(exc).__name__}")

    # Kebijakan storage per akun aktif dihitung dengan fungsi asli; status
    # gurus/purge dipakai agar admin bisa melihat siapa yang berisiko
    # dihapus atau punya upload terkunci sebelum kejadian.
    try:
        from app.models.user import User as _User
        from app.services.purge_service import is_unpaid_signup_expired
        from app.services.storage_service import get_storage_policy

        risky = []
        for u in db.query(_User).filter(_User.is_active.is_(True)).limit(500):
            policy = get_storage_policy(db, u, utc_now())
            status = policy.get("status")
            if status in {"grace", "upload_locked", "purge_due", "purge_skipped"}:
                risky.append(
                    {
                        "user_id": u.id,
                        "email": u.email,
                        "status": status,
                        "upload_allowed": policy.get("upload_allowed"),
                    }
                )
            elif is_unpaid_signup_expired(db, u):
                risky.append(
                    {"user_id": u.id, "email": u.email, "status": "unpaid_signup_expired"}
                )
        out["storage_risk_users"] = risky[:50]
        out["storage_risk_count"] = len(risky)
    except Exception as exc:
        out["storage_risk_count"] = None
        errors.append(f"Storage policy: {type(exc).__name__}")

    out["semantic_cache"] = {
        "enabled": bool(_CACHE_TTL_HOURS) and _SIM_THR > 0,
        "ttl_hours": int(_CACHE_TTL_HOURS),
        "threshold": float(_SIM_THR),
        "row_count": None,
    }
    try:
        with engine.connect() as conn:
            out["semantic_cache"]["row_count"] = int(
                conn.execute(text("SELECT COUNT(*) FROM semantic_cache")).scalar()
            )
    except Exception as exc:
        errors.append(f"Semantic cache: {type(exc).__name__}")

    out["errors"] = errors
    return out


@router.get("/stats", response_model=StatsResponse)
def stats(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    total_tokens = (
        db.query(func.coalesce(func.sum(TokenUsage.total_tokens), 0)).scalar()
    )
    return StatsResponse(
        total_users=db.query(User).count(),
        active_users=db.query(User).filter(User.is_active == True).count(),  # noqa: E712
        total_conversations=db.query(Conversation).count(),
        total_messages=db.query(Message).count(),
        total_tokens=int(total_tokens or 0),
    )


# ---------- Token usage per user ----------


class SumopodCalibrationRequest(BaseModel):
    model_name: str
    display_name: str = ""
    current_tokens: int | None = None
    current_credit_usd: float | None = None
    admin_password: str


@router.get("/free-models")
def get_free_models_status(admin: User = Depends(require_admin)):
    return get_llm_router_status()


@router.get("/sumopod-models")
def list_sumopod_models(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    default_model = (OPENAI_MODEL or "deepseek-v4-pro").strip()
    now = utc_now()
    if default_model and not db.get(SumopodModelQuota, default_model):
        db.add(SumopodModelQuota(model_name=default_model, display_name="Model Utama Sumopod", calibrated_at=now, updated_at=now))
        db.commit()
    items = []
    for q in db.query(SumopodModelQuota).order_by(SumopodModelQuota.model_name.asc()).all():
        used_tok = db.query(func.coalesce(func.sum(TokenUsage.total_tokens), 0)).filter(
            TokenUsage.model == q.model_name, TokenUsage.created_at >= q.calibrated_at
        ).scalar() or 0
        total_tok = db.query(func.coalesce(func.sum(TokenUsage.total_tokens), 0)).filter(
            TokenUsage.model == q.model_name
        ).scalar() or 0
        init_tok = int(q.initial_balance or 0)
        cal_usd = float(q.calibrated_credit_usd or 0.0)
        base_usd = float(q.spend_at_calibration_usd or 0.0)
        latest_usd = float(q.latest_key_spend_usd or 0.0)
        spent_usd = max(0.0, latest_usd - base_usd)
        tokens_calibrated = init_tok > 0
        credit_calibrated = cal_usd > 0
        items.append({
            "model_name": q.model_name,
            "display_name": q.display_name or q.model_name,
            "is_default": q.model_name == default_model,
            "initial_tokens": init_tok,
            "used_tokens_since_calibration": int(used_tok),
            "remaining_tokens": max(0, init_tok - int(used_tok)) if tokens_calibrated else 0,
            "total_used_tokens": int(total_tok),
            "tokens_calibrated": tokens_calibrated,
            "credit_calibrated": credit_calibrated,
            "is_configured": tokens_calibrated or credit_calibrated,
            "calibrated_credit_usd": round(cal_usd, 6),
            "latest_key_spend_usd": round(latest_usd, 6),
            "spent_since_calibration_usd": round(spent_usd, 6),
            "remaining_credit_usd": max(0.0, round(cal_usd - spent_usd, 6)) if credit_calibrated else 0.0,
            "last_response_cost_usd": round(float(q.last_response_cost_usd or 0.0), 6),
            "calibrated_at": q.calibrated_at.isoformat() + "Z",
            "updated_at": q.updated_at.isoformat() + "Z",
        })
    return {"default_model": default_model, "models": items}


@router.post("/sumopod-models/sync")
def sync_sumopod_models(admin: User = Depends(require_admin)):
    res = sync_sumopod_meter_now()
    return {"detail": "Meteran kredit Sumopod berhasil disinkronkan.", **res}


@router.post("/sumopod-models")
def calibrate_sumopod_model(data: SumopodCalibrationRequest, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    verify_admin_password(admin, data.admin_password, db)
    mname = (data.model_name or "").strip()
    if not mname or len(mname) > 100:
        raise HTTPException(status_code=422, detail="Nama model tidak valid.")
    if data.current_tokens is not None and data.current_tokens < 0:
        raise HTTPException(status_code=422, detail="Saldo token tidak boleh negatif.")
    if data.current_credit_usd is not None and data.current_credit_usd < 0:
        raise HTTPException(status_code=422, detail="Saldo kredit tidak boleh negatif.")
    try:
        sync_sumopod_meter_now()
    except Exception:
        pass
    db.expire_all()
    now = utc_now()
    row = db.get(SumopodModelQuota, mname)
    latest = float(row.latest_key_spend_usd or 0.0) if row else 0.0
    if row is None:
        row = SumopodModelQuota(
            model_name=mname,
            display_name=data.display_name.strip() or mname,
            initial_balance=int(data.current_tokens or 0),
            calibrated_credit_usd=float(data.current_credit_usd or 0.0),
            spend_at_calibration_usd=latest,
            latest_key_spend_usd=latest,
            calibrated_at=now,
            updated_at=now,
        )
        db.add(row)
    else:
        if data.display_name.strip():
            row.display_name = data.display_name.strip()
        if data.current_tokens is not None:
            row.initial_balance = int(data.current_tokens)
        if data.current_credit_usd is not None:
            row.calibrated_credit_usd = float(data.current_credit_usd)
            row.spend_at_calibration_usd = latest
        row.calibrated_at = now
        row.updated_at = now
    db.commit()
    return {"detail": f"Saldo model {mname} berhasil dikalibrasi."}


@router.get("/tokens")
def token_usage(
    admin: User = Depends(require_admin), db: Session = Depends(get_db)
):
    """Total token per user, urut dari pemakai terbesar."""
    rows = (
        db.query(
            User.id.label("user_id"),
            User.email,
            User.full_name,
            User.role.label("role"),
            func.coalesce(func.sum(TokenUsage.prompt_tokens), 0).label("prompt"),
            func.coalesce(func.sum(TokenUsage.completion_tokens), 0).label("completion"),
            func.coalesce(func.sum(TokenUsage.total_tokens), 0).label("total"),
            func.count(TokenUsage.id).label("requests"),
            func.coalesce(TokenWallet.topup_balance, 0).label("balance"),
        )
        .outerjoin(TokenUsage, TokenUsage.user_id == User.id)
        .outerjoin(TokenWallet, TokenWallet.user_id == User.id)
        .group_by(
            User.id, User.email, User.full_name, User.role,
            TokenWallet.topup_balance
        )
        .order_by(func.sum(TokenUsage.total_tokens).desc())
        .limit(200)
        .all()
    )
    result = []
    for r in rows:
        target_user = db.get(User, r.user_id)
        daily_limit, daily_used = daily_token_usage(db, target_user)
        daily_remaining = (
            None if daily_limit is None
            else max(0, daily_limit - daily_used)
        )
        result.append(
            {
                "user_id": r.user_id,
                "email": r.email,
                "full_name": r.full_name,
                "role": r.role,
                "prompt_tokens": int(r.prompt),
                "completion_tokens": int(r.completion),
                "total_tokens": int(r.total),
                "requests": int(r.requests),
                "topup_balance": int(r.balance or 0),
                "daily_limit": daily_limit,
                "daily_used": daily_used,
                "daily_remaining": daily_remaining,
            }
        )
    return result


class AdminTokenCreditRequest(BaseModel):
    amount: int
    description: str | None = None
    admin_password: str


@router.post("/tokens/{user_id}/reset-balance")
def reset_token_balance(
    user_id: str,
    data: AdminPasswordRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Reset hanya saldo wallet pengguna; riwayat pemakaian tetap utuh."""
    verify_admin_password(admin, data.admin_password, db)
    target = _lock_user(db, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User tidak ditemukan.")

    try:
        wallet = (
            db.query(TokenWallet)
            .filter(TokenWallet.user_id == user_id)
            .with_for_update()
            .first()
        )

        if wallet is None:
            wallet = TokenWallet(user_id=user_id, topup_balance=0)
            db.add(wallet)
            db.flush()

        old_balance = int(wallet.topup_balance or 0)

        if old_balance < 0:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Saldo pengguna memiliki utang {abs(old_balance)} token. "
                    "Reset saldo tidak dapat menghapus utang; lunasi melalui "
                    "Top Up atau penambahan saldo Admin."
                ),
            )

        now_wit = datetime.now(WIT).replace(tzinfo=None)
        wallet.topup_balance = 0

        # Hapus hanya riwayat pemakaian (TokenUsage) milik user_id yang dipilih
        deleted_usage = (
            db.query(TokenUsage)
            .filter(TokenUsage.user_id == user_id)
            .delete(synchronize_session=False)
        )

        # Nonaktifkan langganan aktif milik user_id tersebut & set batas harian ke 0
        active_subs = (
            db.query(UserSubscription)
            .filter(
                UserSubscription.user_id == user_id,
                UserSubscription.status == "active",
            )
            .all()
        )
        ref_plan_id = active_subs[0].plan_id if active_subs else None
        for sub_item in active_subs:
            sub_item.status = "cancelled"
            sub_item.current_period_end = now_wit

        if ref_plan_id is None:
            fallback_plan = db.query(SubscriptionPlan).first()
            ref_plan_id = fallback_plan.id if fallback_plan else None

        if ref_plan_id is not None:
            db.add(
                UserSubscription(
                    id=str(uuid.uuid4()),
                    user_id=user_id,
                    plan_id=ref_plan_id,
                    status="reset_zero",
                    daily_token_limit=0,
                    current_period_start=now_wit,
                    current_period_end=now_wit,
                )
            )

        db.add(
            TokenTransaction(
                id=str(uuid.uuid4()),
                user_id=user_id,
                transaction_type="admin_reset",
                amount=-old_balance,
                balance_after=0,
                reference=f"admin-reset:{uuid.uuid4()}",
                description=(
                    f"Reset penuh token {target.email} oleh admin {admin.email} "
                    f"(saldo sebelumnya: {old_balance} token, {deleted_usage} pemakaian dihapus, batas harian 0)."
                ),
            )
        )

        db.commit()
        return {
            "detail": f"Seluruh token, pemakaian, dan batas harian {target.email} berhasil direset ke 0.",
            "user_id": user_id,
            "previous_balance": old_balance,
            "topup_balance": 0,
        }

    except Exception:
        db.rollback()
        raise


@router.post("/tokens/{user_id}/add-daily-limit")
def add_daily_token_limit(
    user_id: str,
    data: AdminTokenCreditRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Menambahkan batas token harian pengguna dengan persetujuan password admin."""
    verify_admin_password(admin, data.admin_password, db)
    if data.amount <= 0 or data.amount > 10_000_000_000:
        raise HTTPException(
            status_code=422,
            detail="Penambahan batas token harian harus bilangan bulat positif yang valid.",
        )

    target = _lock_user(db, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User tidak ditemukan.")

    try:
        old_limit = effective_daily_token_limit(db, target)
        if old_limit is None:
            raise HTTPException(
                status_code=400,
                detail="Akun admin tidak memiliki batas token harian.",
            )

        now_wit = datetime.now(WIT).replace(tzinfo=None)
        sub = (
            db.query(UserSubscription)
            .join(SubscriptionPlan, UserSubscription.plan_id == SubscriptionPlan.id)
            .filter(
                UserSubscription.user_id == user_id,
                UserSubscription.status == "active",
                UserSubscription.current_period_start <= now_wit,
                UserSubscription.current_period_end > now_wit,
                SubscriptionPlan.is_active.is_(True),
            )
            .order_by(UserSubscription.current_period_end.desc())
            .with_for_update()
            .first()
        )

        if sub is None:
            plan = (
                db.query(SubscriptionPlan)
                .filter(SubscriptionPlan.is_active.is_(True))
                .order_by(SubscriptionPlan.code.asc())
                .first()
            )
            if plan is None:
                raise HTTPException(
                    status_code=400,
                    detail="Paket langganan aktif belum tersedia di sistem.",
                )
            sub = UserSubscription(
                id=str(uuid.uuid4()),
                user_id=user_id,
                plan_id=plan.id,
                status="active",
                daily_token_limit=int(old_limit),
                current_period_start=now_wit,
                current_period_end=now_wit + timedelta(days=int(plan.duration_days or 30)),
            )
            db.add(sub)
            db.flush()

        base_limit = int(sub.daily_token_limit or 0)
        if base_limit <= 0:
            base_limit = int(old_limit)
        new_limit = base_limit + int(data.amount)
        sub.daily_token_limit = new_limit

        note = (data.description or "").strip()
        desc = (
            f"Batas token harian ditambah +{data.amount:,} oleh admin {admin.email} "
            f"({base_limit:,} -> {new_limit:,} token/hari)."
        )
        if note:
            desc = f"{desc} Catatan: {note}"

        db.add(
            TokenTransaction(
                id=str(uuid.uuid4()),
                user_id=user_id,
                transaction_type="admin_daily_limit",
                amount=int(data.amount),
                balance_after=new_limit,
                reference=f"admin-daily-limit:{uuid.uuid4()}",
                description=desc,
            )
        )

        db.commit()
        return {
            "detail": f"Batas token harian {target.email} ditambah +{data.amount:,} menjadi {new_limit:,} token/hari.",
            "user_id": user_id,
            "previous_daily_limit": base_limit,
            "added_daily_limit": int(data.amount),
            "daily_limit": new_limit,
        }
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


@router.post("/tokens/{user_id}/add-balance")
def add_token_balance(
    user_id: str,
    data: AdminTokenCreditRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Menambahkan saldo token secara manual oleh admin."""
    verify_admin_password(admin, data.admin_password, db)
    if data.amount <= 0 or data.amount > 9_000_000_000_000_000:
        raise HTTPException(
            status_code=422,
            detail="Jumlah token harus bilangan bulat positif yang valid.",
        )

    target = _lock_user(db, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User tidak ditemukan.")

    try:
        wallet = (
            db.query(TokenWallet)
            .filter(TokenWallet.user_id == user_id)
            .with_for_update()
            .first()
        )

        if wallet is None:
            wallet = TokenWallet(user_id=user_id, topup_balance=0)
            db.add(wallet)
            db.flush()

        old_balance = int(wallet.topup_balance or 0)
        new_balance = old_balance + data.amount

        if new_balance > 9_000_000_000_000_000:
            raise HTTPException(
                status_code=422,
                detail="Saldo setelah penambahan melebihi batas yang diizinkan.",
            )

        wallet.topup_balance = new_balance

        note = (data.description or "").strip()
        description = (
            f"Penambahan saldo manual oleh admin {admin.email}. "
            f"Jumlah: {data.amount} token."
        )
        if note:
            description += f" Catatan: {note[:500]}"

        db.add(
            TokenTransaction(
                id=str(uuid.uuid4()),
                user_id=user_id,
                transaction_type="admin_topup",
                amount=data.amount,
                balance_after=new_balance,
                reference=f"admin-manual:{uuid.uuid4()}",
                description=description,
            )
        )

        db.commit()
        return {
            "detail": f"Berhasil menambahkan {data.amount:,} token untuk {target.email}.",
            "user_id": user_id,
            "previous_balance": old_balance,
            "added_tokens": data.amount,
            "topup_balance": new_balance,
        }

    except Exception:
        db.rollback()
        raise


class AdminDeleteTokenHistoryRequest(BaseModel):
    transaction_ids: list[str]
    admin_password: str


@router.post("/tokens/history/delete")
def delete_token_transaction_history(
    data: AdminDeleteTokenHistoryRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Hapus riwayat transaksi token terpilih dengan persetujuan password admin."""
    verify_admin_password(admin, data.admin_password, db)

    clean_ids = list(dict.fromkeys(str(item or "").strip() for item in (data.transaction_ids or []) if str(item or "").strip()))
    if not clean_ids:
        raise HTTPException(
            status_code=422,
            detail="Pilih minimal satu riwayat transaksi untuk dihapus.",
        )
    if len(clean_ids) > 200:
        raise HTTPException(
            status_code=422,
            detail="Penghapusan sekaligus maksimal 200 riwayat transaksi.",
        )

    try:
        rows = (
            db.query(TokenTransaction)
            .filter(
                TokenTransaction.id.in_(clean_ids),
                TokenTransaction.deleted_at.is_(None),
            )
            .with_for_update()
            .all()
        )
        deleted_count = len(rows)
        if deleted_count == 0:
            raise HTTPException(
                status_code=404,
                detail="Riwayat transaksi tidak ditemukan.",
            )

        now = utc_now()
        deleted_ids = [row.id for row in rows]
        for row in rows:
            row.deleted_at = now

        _log_token_history_delete(
            db,
            admin,
            "token_history_delete",
            {
                "deleted_count": deleted_count,
                "transaction_ids": deleted_ids,
                "deleted_at": now.isoformat(),
            },
        )
        db.commit()
        return {
            "detail": (
                f"Berhasil menghapus {deleted_count} riwayat transaksi token "
                "(diarsipkan untuk audit)."
            ),
            "deleted_count": deleted_count,
        }
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


@router.post("/tokens/history/delete-all")
def delete_all_token_transaction_history(
    data: AdminPasswordRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Hapus seluruh riwayat transaksi token dengan persetujuan password admin."""
    verify_admin_password(admin, data.admin_password, db)

    try:
        now = utc_now()
        deleted_count = (
            db.query(TokenTransaction)
            .filter(TokenTransaction.deleted_at.is_(None))
            .update({TokenTransaction.deleted_at: now}, synchronize_session=False)
        )
        if deleted_count == 0:
            db.rollback()
            raise HTTPException(
                status_code=404,
                detail="Tidak ada riwayat transaksi token untuk dihapus.",
            )
        _log_token_history_delete(
            db,
            admin,
            "token_history_delete_all",
            {
                "deleted_count": int(deleted_count),
                "deleted_at": now.isoformat(),
            },
        )
        db.commit()
        return {
            "detail": (
                f"Seluruh riwayat transaksi token ({deleted_count:,} catatan) "
                "berhasil dihapus (diarsipkan untuk audit)."
            ),
            "deleted_count": int(deleted_count),
        }
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise


@router.get("/tokens/history")
def token_transaction_history(
    user_id: str | None = None,
    transaction_type: str | None = None,
    limit: int = 50,
    offset: int = 0,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Riwayat transaksi token untuk audit Admin; hanya baca."""
    if limit < 1 or limit > 200:
        raise HTTPException(
            status_code=422,
            detail="Limit harus antara 1 dan 200.",
        )
    if offset < 0:
        raise HTTPException(
            status_code=422,
            detail="Offset tidak boleh negatif.",
        )

    query = (
        db.query(TokenTransaction, User.email, User.full_name)
        .join(User, User.id == TokenTransaction.user_id)
        .filter(TokenTransaction.deleted_at.is_(None))
    )

    if user_id:
        query = query.filter(TokenTransaction.user_id == user_id)

    if transaction_type:
        query = query.filter(
            TokenTransaction.transaction_type == transaction_type
        )

    total = query.count()
    rows = (
        query
        .order_by(
            TokenTransaction.created_at.desc(),
            TokenTransaction.id.desc(),
        )
        .offset(offset)
        .limit(limit)
        .all()
    )

    items = []
    for transaction, email, full_name in rows:
        items.append({
            "id": transaction.id,
            "user_id": transaction.user_id,
            "email": email,
            "full_name": full_name,
            "transaction_type": transaction.transaction_type,
            "amount": int(transaction.amount),
            "balance_after": int(transaction.balance_after),
            "reference": transaction.reference or "",
            "reservation_id": transaction.reservation_id,
            "description": transaction.description or "",
            "created_at": (
                transaction.created_at.isoformat()
                if transaction.created_at else None
            ),
            "amount_semantics": (
                "actual_usage"
                if transaction.transaction_type == "usage"
                else "balance_movement"
            ),
        })

    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get("/tokens/summary")
def token_summary(
    days: int = 30,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Ringkasan token global per hari (default 30 hari terakhir)."""
    from datetime import datetime, timedelta, timezone

    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = (
        db.query(
            func.date(TokenUsage.created_at).label("day"),
            func.sum(TokenUsage.total_tokens).label("total"),
        )
        .filter(TokenUsage.created_at >= since)
        .group_by(func.date(TokenUsage.created_at))
        .order_by(func.date(TokenUsage.created_at))
        .all()
    )
    total_all = (
        db.query(func.coalesce(func.sum(TokenUsage.total_tokens), 0)).scalar()
    )
    return {
        "days": days,
        "per_day": [{"day": str(r.day), "total": int(r.total)} for r in rows],
        "total_all_time": int(total_all or 0),
    }


# ---------- Kelola User ----------


@router.get("/users", response_model=list[AdminUserItem])
def list_users(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    users = db.query(User).order_by(User.created_at.desc()).limit(500).all()
    uids = [u.id for u in users]
    wallets = {w.user_id: w.topup_balance for w in db.query(TokenWallet).filter(TokenWallet.user_id.in_(uids)).all()} if uids else {}
    now = wit_now()
    plans = {}
    if uids:
        for uid, pname in db.query(UserSubscription.user_id, SubscriptionPlan.name).join(SubscriptionPlan, SubscriptionPlan.id == UserSubscription.plan_id).filter(UserSubscription.user_id.in_(uids), UserSubscription.status == "active", UserSubscription.current_period_start <= now, UserSubscription.current_period_end > now, SubscriptionPlan.is_active.is_(True)).order_by(UserSubscription.current_period_start.desc()).all():
            plans.setdefault(uid, pname)
    return [AdminUserItem(id=u.id, email=u.email, full_name=u.full_name, profession=u.profession, organization=u.organization, role=u.role, status=u.status, is_active=u.is_active, created_at=u.created_at.isoformat(), package_name=plans.get(u.id, "Starter"), topup_balance=wallets.get(u.id, 0), last_login_at=(u.last_login_at.isoformat() + "Z") if u.last_login_at else None) for u in users]


# ---------- Persetujuan pendaftaran (approval) ----------




@router.post("/users/{user_id}/decision")
def decide_user_deprecated(
    user_id: str,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Endpoint persetujuan (Poin 1) DIHAPUS — tetapkan 404.

    Registrasi kini langsung aktif (`routes_auth.register`) dan akun
    legacy berstatus pending diselesaikan melalui PATCH
    /users/{user_id}/active atau /users/{user_id}/role. Rute ini
    dideklarasikan ulang sebagai stub 404 supaya permintaan ke jalur
    lama tidak berlanjut ke logika berisiko dan UI tidak menemukan tab.
    """
    raise HTTPException(
        status_code=404, detail="Endpoint persetujuan registrar telah dihapus."
    )

@router.patch("/users/{user_id}/role", response_model=AdminUserItem)
def set_role(
    user_id: str,
    data: SetRoleRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    verify_admin_password(admin, data.admin_password, db)
    if data.role not in ("user", "admin"):
        raise HTTPException(status_code=422, detail="Role harus 'user' atau 'admin'.")
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User tidak ditemukan.")
    if target.id == admin.id and data.role != "admin":
        raise HTTPException(
            status_code=400, detail="Tidak bisa menurunkan role diri sendiri."
        )
    target.role = data.role
    db.commit()
    db.refresh(target)
    return AdminUserItem(
        id=target.id,
        email=target.email,
        full_name=target.full_name,
        profession=target.profession,
        organization=target.organization,
        role=target.role,
        status=target.status,
        is_active=target.is_active,
        created_at=target.created_at.isoformat(),
    )


@router.patch("/users/{user_id}/active", response_model=AdminUserItem)
def set_active(
    user_id: str,
    data: SetActiveRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    verify_admin_password(admin, data.admin_password, db)
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User tidak ditemukan.")
    if target.id == admin.id and not data.is_active:
        raise HTTPException(status_code=400, detail="Tidak bisa nonaktifkan diri sendiri.")
    target.is_active = data.is_active
    db.commit()
    db.refresh(target)
    return AdminUserItem(
        id=target.id,
        email=target.email,
        full_name=target.full_name,
        profession=target.profession,
        organization=target.organization,
        role=target.role,
        status=target.status,
        is_active=target.is_active,
        created_at=target.created_at.isoformat(),
    )


@router.delete("/users/{user_id}")
def delete_user(
    user_id: str,
    data: AdminPasswordRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    verify_admin_password(admin, data.admin_password, db)
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User tidak ditemukan.")
    if target.id == admin.id:
        raise HTTPException(status_code=400, detail="Tidak bisa hapus diri sendiri.")
    db.delete(target)
    db.commit()
    return {"detail": f"User {target.email} dihapus."}


@router.post("/users/{user_id}/reset-password")
def reset_password(
    user_id: str,
    data: ResetPasswordRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    verify_admin_password(admin, data.admin_password, db)
    if len(data.new_password) < 8:
        raise HTTPException(status_code=422, detail="Password minimal 8 karakter.")
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User tidak ditemukan.")
    target.password_hash = hash_password(data.new_password)
    db.commit()
    return {"detail": f"Password {target.email} direset."}


# ---------- Kelola Skill ----------


@router.get("/skills", response_model=list[SkillItem])
def list_skills(admin: User = Depends(require_admin)):
    skills = []
    if not SKILLS_DIR.is_dir():
        return skills
    for skill_dir in sorted(SKILLS_DIR.iterdir()):
        if not skill_dir.is_dir():
            continue
        md_files = list(skill_dir.glob("*.md"))
        if not md_files:
            continue
        f = md_files[0]
        skills.append(
            SkillItem(
                name=skill_dir.name,
                instruction_file=f.name,
                chars=len(f.read_text(encoding="utf-8", errors="ignore")),
            )
        )
    return skills


@router.get("/skills/{skill_name}")
def read_skill(
    skill_name: str,
    admin: User = Depends(require_admin),
):
    if not skill_name.isalnum():
        raise HTTPException(status_code=400, detail="Nama skill tidak valid.")
    skill_dir = SKILLS_DIR / skill_name
    md_files = list(skill_dir.glob("*.md")) if skill_dir.is_dir() else []
    if not md_files:
        raise HTTPException(status_code=404, detail="Skill tidak ditemukan.")
    return {
        "name": skill_name,
        "file": md_files[0].name,
        "content": md_files[0].read_text(encoding="utf-8", errors="ignore"),
    }



# ---------- Persetujuan koneksi Telegram ----------

class TelegramDecisionRequest(BaseModel):
    decision: Literal["approve", "reject"]


@router.get("/telegram/pending")
def list_pending_telegram(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(TelegramAccount, User)
        .join(User, TelegramAccount.user_id == User.id)
        .filter(TelegramAccount.status == "pending")
        .order_by(TelegramAccount.created_at.asc())
        .all()
    )
    return [
        {
            "id": account.id,
            "user_id": account.user_id,
            "bot_username": account.bot_username,
            "status": account.status,
            "created_at": account.created_at.isoformat(),
            "user_name": user.full_name or "",
            "user_email": user.email,
        }
        for account, user in rows
    ]


@router.post("/telegram/{account_id}/decision")
def decide_telegram(
    account_id: str,
    data: TelegramDecisionRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    account = (
        db.query(TelegramAccount)
        .filter(TelegramAccount.id == account_id)
        .with_for_update()
        .first()
    )

    if account is None:
        raise HTTPException(
            status_code=404,
            detail="Permintaan koneksi Telegram tidak ditemukan.",
        )

    if account.status != "pending":
        raise HTTPException(
            status_code=409,
            detail="Permintaan Telegram sudah diproses sebelumnya.",
        )

    if data.decision == "reject":
        account.status = "rejected"
        account.link_code_hash = None
        account.link_code_encrypted = None
        account.link_code_expires_at = None
        db.commit()
        return {
            "id": account.id,
            "bot_username": account.bot_username,
            "status": account.status,
            "message": "Permintaan koneksi bot ditolak.",
        }

    activate_telegram_account(db, account, approve_pending=True)

    return {
        "id": account.id,
        "bot_username": account.bot_username,
        "status": account.status,
        "message": (
            "Bot disetujui dan webhook berhasil dipasang. "
            "Pengguna tinggal membuka tautan Telegram dan menekan Start."
        ),
    }


# ---------- Monitoring & Recovery Telegram Central ----------



@router.get("/telegram-central/users")
def telegram_central_users(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Daftar akun OM.AI yang memiliki identitas Telegram terhubung."""

    rows = (
        db.query(
            TelegramCentralLink,
            User.email,
            User.full_name,
            User.status,
            User.is_active,
        )
        .join(User, User.id == TelegramCentralLink.user_id)
        .filter(TelegramCentralLink.telegram_user_id.isnot(None))
        .order_by(
            TelegramCentralLink.linked_at.desc().nullslast(),
            TelegramCentralLink.created_at.desc(),
        )
        .all()
    )

    return {
        "items": [
            {
                "user_id": link.user_id,
                "email": email,
                "full_name": full_name,
                "telegram_user_id": link.telegram_user_id,
                "telegram_username": link.telegram_username,
                "link_is_active": link.is_active,
                "user_status": user_status,
                "user_is_active": user_is_active,
                "linked_at": (
                    link.linked_at.isoformat()
                    if link.linked_at else None
                ),
            }
            for (
                link,
                email,
                full_name,
                user_status,
                user_is_active,
            ) in rows
        ],
        "count": len(rows),
    }

@router.get("/telegram-central/review")
def telegram_central_review(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Daftar pengiriman Telegram Central yang perlu diperiksa Admin."""

    rows = (
        db.query(
            TelegramCentralUpdate,
            User.email,
            User.full_name,
        )
        .outerjoin(User, User.id == TelegramCentralUpdate.user_id)
        .filter(
            or_(
                User.id.is_(None),
                func.lower(User.email) != "bahulabihu@gmail.com",
            ),
            TelegramCentralUpdate.status.in_(
                ["needs_review", "reply_pending", "processing"]
            )
        )
        .order_by(TelegramCentralUpdate.created_at.desc())
        .limit(100)
        .all()
    )

    return {
        "items": [
            {
                "update_id": item.update_id,
                "user_id": item.user_id,
                "email": email,
                "full_name": full_name,
                "telegram_user_id": item.telegram_user_id,
                "status": item.status,
                "error_code": item.error_code,
                "created_at": (
                    item.created_at.isoformat()
                    if item.created_at else None
                ),
                "updated_at": (
                    item.updated_at.isoformat()
                    if item.updated_at else None
                ),
            }
            for item, email, full_name in rows
        ],
        "count": len(rows),
    }


@router.post("/telegram-central/{update_id}/retry-delivery")
async def retry_telegram_central_delivery(
    update_id: int,
    data: AdminPasswordRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Kirim ulang jawaban tersimpan setelah verifikasi Admin.
    Tidak menjalankan AI dan tidak melakukan settlement token ulang.
    """
    verify_admin_password(admin, data.admin_password, db)

    # Import lokal menghindari ketergantungan import silang saat startup.
    from app.api.routes_telegram_central import (
        _acquire_delivery_lock,
        _release_delivery_lock,
        _deliver_saved_reply_locked,
        _delivery_lock_key,
    )

    connection = _acquire_delivery_lock(update_id)
    if connection is None:
        raise HTTPException(
            status_code=409,
            detail="Pengiriman sedang diproses oleh proses lain. Coba periksa kembali.",
        )

    connection.info["telegram_central_delivery_lock_key"] = (
        _delivery_lock_key(update_id)
    )

    try:
        update = (
            db.query(TelegramCentralUpdate)
            .filter(TelegramCentralUpdate.update_id == update_id)
            .with_for_update()
            .first()
        )

        if update is None:
            raise HTTPException(
                status_code=404,
                detail="Update Telegram Central tidak ditemukan.",
            )

        allowed_review = (
            update.status == "needs_review"
            and update.error_code in {
                "chat_result_uncertain",
                "chat_processing_uncertain",
            }
        )
        allowed_send_retry = (
            update.status == "reply_pending"
            and update.error_code == "telegram_send_failed"
        )

        if not (allowed_review or allowed_send_retry):
            raise HTTPException(
                status_code=409,
                detail=(
                    "Status atau jenis error tidak memenuhi syarat "
                    "pemulihan otomatis. Periksa kasus ini secara manual."
                ),
            )

        if (
            not isinstance(update.telegram_user_id, int)
            or isinstance(update.telegram_user_id, bool)
            or update.telegram_user_id <= 0
        ):
            raise HTTPException(
                status_code=409,
                detail="Telegram user ID tidak valid.",
            )

        # Transisi dilakukan setelah Admin mengotorisasi retry.
        # Fungsi delivery tetap memeriksa seluruh bukti sebelum mengirim.
        # Status processing mencegah webhook duplikat mengirim ulang.
        # Jika proses terhenti, kasus tetap terlihat untuk pemeriksaan manual.
        update.status = "processing"
        update.error_code = "admin_delivery_in_progress"
        db.commit()

        sent = await _deliver_saved_reply_locked(
            db,
            update,
            update.telegram_user_id,
        )

        db.expire(update)
        db.refresh(update)

        return {
            "ok": sent,
            "update_id": update.update_id,
            "status": update.status,
            "error_code": update.error_code,
            "detail": (
                "Jawaban berhasil dikirim."
                if sent
                else "Jawaban belum berhasil dikirim. Periksa status dan error_code."
            ),
        }

    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
    finally:
        _release_delivery_lock(connection)


@router.post("/telegram-central/{update_id}/recover-saved-reply")
async def recover_telegram_central_saved_reply(
    update_id: int,
    data: AdminPasswordRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Pulihkan ID reservasi dan pesan dari bukti database,
    lalu kirim jawaban AI yang sudah tersimpan dan settled.
    Tidak menjalankan AI atau settlement ulang.
    """
    verify_admin_password(admin, data.admin_password, db)

    from app.api.routes_telegram_central import (
        _acquire_delivery_lock,
        _release_delivery_lock,
        _deliver_saved_reply_locked,
        _delivery_lock_key,
    )

    connection = _acquire_delivery_lock(update_id)
    if connection is None:
        raise HTTPException(
            status_code=409,
            detail="Pengiriman sedang diproses oleh proses lain.",
        )

    connection.info["telegram_central_delivery_lock_key"] = (
        _delivery_lock_key(update_id)
    )

    try:
        update = (
            db.query(TelegramCentralUpdate)
            .filter(TelegramCentralUpdate.update_id == update_id)
            .with_for_update()
            .first()
        )

        if update is None:
            raise HTTPException(
                status_code=404,
                detail="Update Telegram Central tidak ditemukan.",
            )

        if update.status == "completed":
            return {
                "ok": True,
                "update_id": update.update_id,
                "status": update.status,
                "detail": "Update ini sudah selesai diproses.",
            }

        initial_recovery = (
            update.status == "needs_review"
            and update.error_code == "reservation_or_user_missing"
        )
        interrupted_recovery = (
            update.status == "processing"
            and update.error_code == "admin_delivery_in_progress"
            and bool(update.reservation_id)
            and bool(update.assistant_message_id)
        )

        if not (initial_recovery or interrupted_recovery):
            raise HTTPException(
                status_code=409,
                detail="Status update tidak memenuhi syarat recovery jawaban tersimpan.",
            )

        if (
            not isinstance(update.telegram_user_id, int)
            or isinstance(update.telegram_user_id, bool)
            or update.telegram_user_id <= 0
        ):
            raise HTTPException(
                status_code=409,
                detail="Telegram user ID tidak valid.",
            )

        if not update.user_id:
            raise HTTPException(
                status_code=409,
                detail="Pemilik update Telegram tidak tersedia.",
            )

        if update.document_delivery_status != "not_required":
            raise HTTPException(
                status_code=409,
                detail="Update memiliki status pengiriman dokumen; recovery pesan biasa ditolak.",
            )

        # Cari reservasi dari referensi server, bukan ID kiriman frontend.
        reference = f"telegram-central:{update_id}"
        reservations = (
            db.query(TokenReservation)
            .filter(TokenReservation.reference == reference)
            .with_for_update()
            .all()
        )

        if len(reservations) != 1:
            raise HTTPException(
                status_code=409,
                detail="Bukti reservasi tidak ditemukan secara unik.",
            )

        reservation = reservations[0]

        if (
            reservation.user_id != update.user_id
            or reservation.status != "completed"
            or reservation.actual_tokens <= 0
        ):
            raise HTTPException(
                status_code=409,
                detail="Kepemilikan atau status settlement reservasi tidak valid.",
            )

        if update.reservation_id and update.reservation_id != reservation.id:
            raise HTTPException(
                status_code=409,
                detail="ID reservasi pada update tidak cocok dengan referensi.",
            )

        result = (
            db.query(TokenReservationResult)
            .filter(TokenReservationResult.reservation_id == reservation.id)
            .with_for_update()
            .first()
        )

        if (
            result is None
            or result.user_id != update.user_id
            or result.status != "settled"
            or not result.assistant_message_id
        ):
            raise HTTPException(
                status_code=409,
                detail="Hasil AI belum memiliki bukti settlement yang lengkap.",
            )

        counts = (
            result.prompt_tokens,
            result.completion_tokens,
            result.total_tokens,
        )
        if (
            any(
                not isinstance(value, int)
                or isinstance(value, bool)
                or value < 0
                for value in counts
            )
            or result.total_tokens <= 0
            or result.prompt_tokens + result.completion_tokens != result.total_tokens
            or reservation.actual_tokens != result.total_tokens
        ):
            raise HTTPException(
                status_code=409,
                detail="Rincian token hasil AI tidak konsisten dengan reservasi.",
            )

        if (
            update.assistant_message_id
            and update.assistant_message_id != result.assistant_message_id
        ):
            raise HTTPException(
                status_code=409,
                detail="ID pesan assistant pada update tidak cocok dengan hasil tersimpan.",
            )

        user = db.query(User).filter(User.id == update.user_id).first()
        if (
            user is None
            or user.role != "user"
            or not user.is_active
            or user.status != "active"
        ):
            raise HTTPException(
                status_code=409,
                detail="Akun pemilik tidak aktif atau tidak memenuhi syarat.",
            )

        link = (
            db.query(TelegramCentralLink)
            .filter(
                TelegramCentralLink.user_id == update.user_id,
                TelegramCentralLink.telegram_user_id == update.telegram_user_id,
                TelegramCentralLink.is_active.is_(True),
            )
            .first()
        )
        if link is None:
            raise HTTPException(
                status_code=409,
                detail="Link Telegram aktif tidak cocok dengan pemilik update.",
            )

        assistant_message = (
            db.query(Message)
            .filter(Message.id == result.assistant_message_id)
            .first()
        )
        if (
            assistant_message is None
            or assistant_message.role != "assistant"
            or assistant_message.content != result.response_content
            or assistant_message.skill != result.skill
        ):
            raise HTTPException(
                status_code=409,
                detail="Isi atau skill pesan assistant tidak cocok dengan hasil AI tersimpan.",
            )

        conversation = (
            db.query(Conversation)
            .filter(Conversation.id == assistant_message.conversation_id)
            .first()
        )
        if conversation is None or conversation.user_id != update.user_id:
            raise HTTPException(
                status_code=409,
                detail="Percakapan pesan assistant bukan milik pengguna update.",
            )

        # ID hanya diisi setelah semua bukti kepemilikan dan settlement lolos.
        update.reservation_id = reservation.id
        update.assistant_message_id = assistant_message.id
        update.status = "processing"
        update.error_code = "admin_delivery_in_progress"
        update.completed_at = None
        db.commit()

        sent = await _deliver_saved_reply_locked(
            db,
            update,
            update.telegram_user_id,
        )

        db.expire(update)
        db.refresh(update)

        return {
            "ok": sent,
            "update_id": update.update_id,
            "status": update.status,
            "error_code": update.error_code,
            "detail": (
                "Jawaban AI tersimpan berhasil dikirim."
                if sent
                else "Jawaban belum berhasil dikirim. Periksa status dan error_code."
            ),
        }

    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
    finally:
        _release_delivery_lock(connection)


@router.post("/telegram-central/{update_id}/close-case")
def close_telegram_central_case(
    update_id: int,
    data: AdminPasswordRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Tutup kasus anomali Telegram Pusat secara manual oleh Administrator."""
    verify_admin_password(admin, data.admin_password, db)

    from app.api.routes_telegram_central import (
        _acquire_delivery_lock,
        _delivery_lock_key,
        _release_delivery_lock,
    )

    connection = _acquire_delivery_lock(update_id)
    if connection is None:
        raise HTTPException(
            status_code=409,
            detail="Kasus sedang diproses oleh pekerja lain. Coba beberapa saat lagi.",
        )

    connection.info["telegram_central_delivery_lock_key"] = _delivery_lock_key(update_id)

    try:
        update = (
            db.query(TelegramCentralUpdate)
            .filter(TelegramCentralUpdate.update_id == update_id)
            .with_for_update()
            .first()
        )
        if update is None:
            raise HTTPException(
                status_code=404,
                detail="Update Telegram Central tidak ditemukan.",
            )

        if update.status in ("completed", "failed"):
            return {
                "ok": True,
                "update_id": update.update_id,
                "status": update.status,
                "error_code": update.error_code,
                "detail": "Kasus ini sudah berstatus selesai/ditutup.",
            }

        # Lepaskan reservasi pending/needs_review jika belum ada bukti hasil AI tersimpan
        reference = f"telegram-central:{update_id}"
        open_reservations = (
            db.query(TokenReservation)
            .filter(
                TokenReservation.reference == reference,
                TokenReservation.status.in_(["pending", "needs_review"]),
            )
            .all()
        )
        refunded_count = 0
        for resv in open_reservations:
            has_result = (
                db.query(TokenReservationResult.reservation_id)
                .filter(TokenReservationResult.reservation_id == resv.id)
                .first()
            )
            if has_result is None:
                cancel_reservation(db=db, reservation_id=resv.id, allow_needs_review=True)
                refunded_count += 1

        update.status = "failed"
        update.error_code = "closed_by_admin"
        update.completed_at = datetime.utcnow()
        db.commit()

        detail_msg = f"Kasus Update ID {update_id} berhasil ditutup oleh Admin."
        if refunded_count > 0:
            detail_msg += f" ({refunded_count} reservasi tertunda otomatis di-refund)."

        return {
            "ok": True,
            "update_id": update.update_id,
            "status": update.status,
            "error_code": update.error_code,
            "detail": detail_msg,
        }
    except HTTPException:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
    finally:
        _release_delivery_lock(connection)


@router.get("/telegram-central/followup-jobs")
def telegram_central_followup_jobs(
    status_filter: str | None = None,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Daftar job tindak lanjut file bot pusat beserta status reservasinya."""
    allowed_statuses = {
        "pending",
        "processing",
        "completed",
        "failed",
        "needs_review",
    }
    if status_filter and status_filter not in allowed_statuses:
        raise HTTPException(
            status_code=400,
            detail="Filter status job tindak lanjut tidak valid.",
        )

    hidden_filter = or_(
        User.id.is_(None),
        func.lower(User.email) != "bahulabihu@gmail.com",
    )

    counts_query = (
        db.query(
            TelegramFollowupJob.status,
            func.count(TelegramFollowupJob.id),
        )
        .outerjoin(User, User.id == TelegramFollowupJob.user_id)
        .filter(hidden_filter)
        .group_by(TelegramFollowupJob.status)
    )
    counts = {status: int(total or 0) for status, total in counts_query.all()}

    query = (
        db.query(
            TelegramFollowupJob,
            User.email,
            User.full_name,
        )
        .outerjoin(User, User.id == TelegramFollowupJob.user_id)
        .filter(hidden_filter)
    )
    if status_filter:
        query = query.filter(TelegramFollowupJob.status == status_filter)
    rows = (
        query.order_by(TelegramFollowupJob.updated_at.desc())
        .limit(100)
        .all()
    )

    payload_by_job: dict[str, dict] = {}
    refs: list[str] = []
    for job, _email, _full_name in rows:
        try:
            payload = json.loads(job.payload_json or "{}")
        except (TypeError, ValueError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        payload_by_job[job.id] = payload
        ref = str(payload.get("res_ref") or "").strip()
        if ref:
            refs.append(ref)

    reservation_by_ref: dict[str, TokenReservation] = {}
    if refs:
        for resv in (
            db.query(TokenReservation)
            .filter(TokenReservation.reference.in_(set(refs)))
            .all()
        ):
            reservation_by_ref[str(resv.reference)] = resv

    items = []
    for job, email, full_name in rows:
        payload = payload_by_job.get(job.id, {})
        res_ref = str(payload.get("res_ref") or "").strip()
        resv = reservation_by_ref.get(res_ref)
        reservation_status = resv.status if resv is not None else None
        actual_tokens = int(resv.actual_tokens or 0) if resv is not None else 0
        has_blocking_reservation = resv is not None and not (
            resv.status == "cancelled" and actual_tokens == 0
        )
        retry_allowed = (
            job.status in {"failed", "needs_review"}
            and not has_blocking_reservation
        )
        close_allowed = job.status not in {"completed", "failed"}
        items.append(
            {
                "id": job.id,
                "user_id": job.user_id,
                "email": email,
                "full_name": full_name,
                "file_id": job.file_id,
                "option_index": job.option_index,
                "chosen": str(payload.get("chosen") or ""),
                "file_name": str(payload.get("file_name") or ""),
                "status": job.status,
                "attempts": int(job.attempts or 0),
                "error_code": job.error_code,
                "reservation_status": reservation_status,
                "reservation_actual_tokens": actual_tokens,
                "retry_allowed": retry_allowed,
                "close_allowed": close_allowed,
                "created_at": job.created_at.isoformat() if job.created_at else None,
                "updated_at": job.updated_at.isoformat() if job.updated_at else None,
                "completed_at": (
                    job.completed_at.isoformat() if job.completed_at else None
                ),
            }
        )

    return {
        "items": items,
        "count": len(items),
        "counts": counts,
    }


def _followup_job_reservation_reference(job: TelegramFollowupJob) -> str:
    try:
        payload = json.loads(job.payload_json or "{}")
    except (TypeError, ValueError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    return str(payload.get("res_ref") or f"telegram-central:fu:{job.id}")


@router.post("/telegram-central/followup-jobs/{job_id}/retry")
async def retry_telegram_central_followup_job(
    job_id: str,
    data: AdminPasswordRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Jadwalkan ulang job tindak lanjut yang gagal tanpa menagih ulang."""
    verify_admin_password(admin, data.admin_password, db)

    job = (
        db.query(TelegramFollowupJob)
        .filter(TelegramFollowupJob.id == job_id)
        .with_for_update()
        .first()
    )
    if job is None:
        raise HTTPException(
            status_code=404,
            detail="Job tindak lanjut tidak ditemukan.",
        )
    if job.status == "completed":
        return {
            "ok": True,
            "job_id": job.id,
            "status": job.status,
            "detail": "Job tindak lanjut ini sudah selesai.",
        }
    if job.status in {"pending", "processing"}:
        raise HTTPException(
            status_code=409,
            detail="Job tindak lanjut masih diproses atau menunggu antrean.",
        )

    res_ref = _followup_job_reservation_reference(job)
    existing = (
        db.query(TokenReservation)
        .filter(TokenReservation.reference == res_ref)
        .first()
    )
    if existing is not None and not (
        existing.status == "cancelled" and (existing.actual_tokens or 0) == 0
    ):
        raise HTTPException(
            status_code=409,
            detail=(
                "Reservasi untuk job ini sudah tercatat. Retry otomatis ditolak "
                "untuk mencegah penagihan ganda; periksa File Saya atau tangani manual."
            ),
        )

    job.status = "pending"
    job.error_code = None
    job.attempts = 0
    job.completed_at = None
    job.updated_at = utc_now()
    db.commit()

    from app.api.routes_telegram_central import _schedule_followup_job

    _schedule_followup_job(job.id)
    return {
        "ok": True,
        "job_id": job.id,
        "status": job.status,
        "detail": "Job tindak lanjut dijadwalkan ulang di latar belakang.",
    }


@router.post("/telegram-central/followup-jobs/{job_id}/close")
def close_telegram_central_followup_job(
    job_id: str,
    data: AdminPasswordRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Tutup job tindak lanjut secara manual dan lepaskan reservasi terbuka."""
    verify_admin_password(admin, data.admin_password, db)

    job = (
        db.query(TelegramFollowupJob)
        .filter(TelegramFollowupJob.id == job_id)
        .with_for_update()
        .first()
    )
    if job is None:
        raise HTTPException(
            status_code=404,
            detail="Job tindak lanjut tidak ditemukan.",
        )
    if job.status in {"completed", "failed"}:
        return {
            "ok": True,
            "job_id": job.id,
            "status": job.status,
            "error_code": job.error_code,
            "detail": "Job tindak lanjut ini sudah berstatus selesai/ditutup.",
        }

    res_ref = _followup_job_reservation_reference(job)
    open_reservations = (
        db.query(TokenReservation)
        .filter(
            TokenReservation.reference == res_ref,
            TokenReservation.status.in_(["pending", "needs_review"]),
        )
        .all()
    )
    refunded_count = 0
    for resv in open_reservations:
        has_result = (
            db.query(TokenReservationResult.reservation_id)
            .filter(TokenReservationResult.reservation_id == resv.id)
            .first()
        )
        if has_result is None:
            cancel_reservation(
                db=db,
                reservation_id=resv.id,
                allow_needs_review=True,
            )
            refunded_count += 1

    now = utc_now()
    job.status = "failed"
    job.error_code = "closed_by_admin"
    job.completed_at = now
    job.updated_at = now
    db.commit()

    detail = f"Job tindak lanjut {job_id} berhasil ditutup oleh Admin."
    if refunded_count > 0:
        detail += f" ({refunded_count} reservasi tertunda otomatis di-refund)."
    return {
        "ok": True,
        "job_id": job.id,
        "status": job.status,
        "error_code": job.error_code,
        "detail": detail,
    }


@router.get("/telegram-central/webhook-info")
def get_telegram_central_webhook_info(
    admin: User = Depends(require_admin),
):
    if not OMAI_TELEGRAM_BOT_TOKEN:
        raise HTTPException(
            status_code=503,
            detail="Token bot Telegram Pusat belum dikonfigurasi.",
        )

    if not OMAI_TELEGRAM_BOT_USERNAME:
        raise HTTPException(
            status_code=503,
            detail="Username bot Telegram Pusat belum dikonfigurasi.",
        )

    # Verifikasi identitas bot sebelum membaca webhook.
    bot = telegram_api(
        OMAI_TELEGRAM_BOT_TOKEN,
        "getMe",
    )

    actual_username = (bot.get("username") or "").lstrip("@")
    expected_username = OMAI_TELEGRAM_BOT_USERNAME.lstrip("@")

    if actual_username.lower() != expected_username.lower():
        raise HTTPException(
            status_code=409,
            detail="Identitas bot tidak sesuai konfigurasi.",
        )

    info = telegram_api(
        OMAI_TELEGRAM_BOT_TOKEN,
        "getWebhookInfo",
    )

    return {
        "ok": True,
        "bot_username": actual_username,
        "webhook_url": info.get("url") or None,
        "pending_update_count": info.get("pending_update_count", 0),
        "last_error_date": info.get("last_error_date"),
        "last_error_message": info.get("last_error_message"),
        "max_connections": info.get("max_connections"),
        "allowed_updates": info.get("allowed_updates", []),
    }


@router.post("/telegram-central/set-webhook")
def set_telegram_central_webhook(
    data: AdminPasswordRequest,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Pasang webhook bot pusat setelah verifikasi identitas dan password Admin."""

    verify_admin_password(admin, data.admin_password, db)

    if not OMAI_TELEGRAM_BOT_TOKEN:
        raise HTTPException(
            status_code=503,
            detail="Token bot Telegram Pusat belum dikonfigurasi.",
        )

    if not OMAI_TELEGRAM_BOT_USERNAME:
        raise HTTPException(
            status_code=503,
            detail="Username bot Telegram Pusat belum dikonfigurasi.",
        )

    if not OMAI_TELEGRAM_WEBHOOK_SECRET:
        raise HTTPException(
            status_code=503,
            detail="Webhook secret Telegram Pusat belum dikonfigurasi.",
        )

    # Batasi pemasangan hanya pada domain resmi OM.AI.
    base = urlsplit(TELEGRAM_WEBHOOK_BASE_URL)

    if (
        base.scheme != "https"
        or base.hostname != "onemaster.ai.id"
        or base.port is not None
        or base.username is not None
        or base.password is not None
        or base.path not in ("", "/")
        or base.query
        or base.fragment
    ):
        raise HTTPException(
            status_code=409,
            detail="URL dasar webhook tidak sesuai domain resmi OM.AI.",
        )

    expected_url = (
        f"{base.scheme}://{base.netloc}/api/v1/telegram-central/webhook"
    )

    # Pastikan token benar-benar milik bot pusat.
    bot = telegram_api(OMAI_TELEGRAM_BOT_TOKEN, "getMe")

    actual_username = (bot.get("username") or "").lstrip("@")
    expected_username = OMAI_TELEGRAM_BOT_USERNAME.lstrip("@")

    if actual_username.lower() != expected_username.lower():
        raise HTTPException(
            status_code=409,
            detail="Identitas bot tidak sesuai konfigurasi.",
        )

    # Periksa webhook aktif sebelum melakukan perubahan.
    info = telegram_api(
        OMAI_TELEGRAM_BOT_TOKEN,
        "getWebhookInfo",
    )

    existing_url = info.get("url") or ""

    if existing_url and existing_url != expected_url:
        raise HTTPException(
            status_code=409,
            detail=(
                "Bot sudah memiliki webhook dengan URL berbeda. "
                "Pemasangan dibatalkan agar webhook lama tidak tertimpa."
            ),
        )

    # Pasang webhook tanpa membuang antrean update.
    telegram_api(
        OMAI_TELEGRAM_BOT_TOKEN,
        "setWebhook",
        url=expected_url,
        secret_token=OMAI_TELEGRAM_WEBHOOK_SECRET,
        allowed_updates=["message"],
        drop_pending_updates=False,
    )

    # Periksa kembali hasil pemasangan.
    verified = telegram_api(
        OMAI_TELEGRAM_BOT_TOKEN,
        "getWebhookInfo",
    )

    if (verified.get("url") or "") != expected_url:
        raise HTTPException(
            status_code=502,
            detail="Telegram belum mengonfirmasi URL webhook yang diharapkan.",
        )

    return {
        "ok": True,
        "bot_username": actual_username,
        "webhook_url": verified.get("url"),
        "pending_update_count": verified.get("pending_update_count", 0),
        "allowed_updates": verified.get("allowed_updates", []),
        "message": "Webhook Telegram Pusat berhasil dipasang dan diverifikasi.",
    }


@router.get("/monitoring/overview")
def get_admin_monitoring_overview(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Dashboard Monitoring terpadu: Provider LLM, kesehatan n8n, dan metrik billing."""
    if current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Akses khusus administrator.")
    from app.services.billing_automation_service import build_admin_monitoring_overview
    return build_admin_monitoring_overview(db)


@router.get("/system/security-readiness")
def get_admin_security_readiness(
    admin: User = Depends(require_admin),
):
    """Status kesiapan rotasi rahasia (tanpa membocorkan nilai secret)."""
    from app.services.security_readiness_service import get_secret_rotation_readiness

    return get_secret_rotation_readiness()


@router.get("/monitoring/reconciliation")
def get_admin_reconciliation(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Rekonsiliasi meter Sumopod, usage admin Hermes, dan reservasi token."""
    from app.services.meter_reconciliation_service import (
        load_last_reconciliation_report,
        reconcile_meters,
    )

    report = reconcile_meters(db)
    report["last_scheduled"] = load_last_reconciliation_report()
    return report


@router.get("/monitoring/metrics")
def get_admin_runtime_metrics(
    admin: User = Depends(require_admin),
):
    """Metrik runtime in-process: cache, transkripsi, ekstraksi, settlement."""
    from app.services import metrics_service as metrics

    return metrics.snapshot()


@router.post("/monitoring/reset-circuit-breaker")
def admin_reset_circuit_breaker(
    admin: User = Depends(require_admin),
):
    """Reset manual circuit breaker dan cooldown provider LLM."""
    from app.services.llm_router import reset_llm_circuit_breakers

    status = reset_llm_circuit_breakers()
    return {
        "ok": True,
        "message": "Circuit breaker & cooldown rute LLM berhasil direset.",
        "router_status": status,
    }


@router.get("/monitoring/health-check")
def admin_monitoring_health_check(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Pemeriksaan cepat kesehatan PostgreSQL, n8n, bot Telegram, dan LLM router."""
    import os
    import httpx
    from sqlalchemy import text
    from app.services.llm_router import get_llm_router_status

    db_ok = False
    try:
        db.execute(text("SELECT 1")).scalar()
        db_ok = True
    except Exception:
        db_ok = False

    n8n_ok = False
    n8n_base = (os.getenv("N8N_BASE_URL") or "http://one-master-automation-n8n-1:5678").rstrip("/")
    for url in (f"{n8n_base}/healthz", "http://n8n:5678/healthz"):
        try:
            r = httpx.get(url, timeout=2.5)
            if r.status_code < 500:
                n8n_ok = True
                break
        except Exception:
            continue

    bots_configured = sum(
        1
        for env_key in (
            "TELEGRAM_CENTRAL_BOT_TOKEN",
            "TOPUP_TELEGRAM_BOT_TOKEN",
            "NOTIF_TELEGRAM_BOT_TOKEN",
        )
        if (os.getenv(env_key) or "").strip()
    )

    router_st = get_llm_router_status()
    any_cooldown = any(
        bool(router_st.get(k, {}).get("cooldown"))
        for k in ("openrouter", "groq", "sumopod_fallback")
    )

    return {
        "ok": db_ok and n8n_ok and not any_cooldown,
        "db_ok": db_ok,
        "n8n_ok": n8n_ok,
        "bots_configured": bots_configured,
        "llm_ok": not any_cooldown,
        "message": (
            f"DB: {'OK' if db_ok else 'GAGAL'} · "
            f"n8n: {'OK' if n8n_ok else 'OFFLINE'} · "
            f"Bot Telegram: {bots_configured}/3 aktif · "
            f"LLM Router: {'Normal' if not any_cooldown else 'Cooldown Aktif'}"
        ),
    }


# ============================================================================
# PREFERENSI NOTIFIKASI @OMAI_Notif_Bot (penyimpanan JSON sederhana)
# ============================================================================
from pathlib import Path
import json


_NOTIF_PREFS_PATH = Path("/app/storage/notif_prefs.json")

_NOTIF_DEFAULT_CATEGORIES = {
    "registration": True,
    "topup": True,
    "system_alert": True,
    "quota_alert": True,
    "daily_digest": True,
}


def _load_notif_prefs() -> dict:
    try:
        if _NOTIF_PREFS_PATH.exists():
            data = json.loads(_NOTIF_PREFS_PATH.read_text("utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_notif_prefs(prefs: dict) -> None:
    try:
        _NOTIF_PREFS_PATH.parent.mkdir(parents=True, exist_ok=True)
        _NOTIF_PREFS_PATH.write_text(json.dumps(prefs, ensure_ascii=False), "utf-8")
    except Exception:
        pass


def _get_notif_prefs(chat_id: str) -> dict:
    prefs = _load_notif_prefs()
    user_prefs = prefs.get(str(chat_id))
    if not isinstance(user_prefs, dict):
        user_prefs = dict(_NOTIF_DEFAULT_CATEGORIES)
    for k, v in _NOTIF_DEFAULT_CATEGORIES.items():
        user_prefs.setdefault(k, v)
    return user_prefs


def _is_notif_enabled(chat_id: str, category: str) -> bool:
    return _get_notif_prefs(chat_id).get(category, True)


def _toggle_notif(chat_id: str, category: str) -> bool:
    prefs = _load_notif_prefs()
    user_prefs = prefs.setdefault(str(chat_id), dict(_NOTIF_DEFAULT_CATEGORIES))
    current = bool(user_prefs.get(category, True))
    user_prefs[category] = not current
    _save_notif_prefs(prefs)
    return not current


def _send_notif_to_admins(client, text: str, category: str = "system_alert") -> int:
    """Kirim notifikasi ke semua admin chat yang mengaktifkan kategori."""
    sent = 0
    prefs_all = _load_notif_prefs()
    for chat_id_str, user_prefs in prefs_all.items():
        if not isinstance(user_prefs, dict):
            continue
        if not user_prefs.get(category, True):
            continue
        try:
            r = client.post(
                f"https://api.telegram.org/bot{bot_token}/sendMessage",
                json={
                    "chat_id": int(chat_id_str),
                    "text": text[:3900],
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=10.0,
            )
            if r.status_code == 200 and r.json().get("ok"):
                sent += 1
        except Exception:
            continue
    return sent


# ============================================================================
# INTERNAL ALERT FUNCTIONS
# ============================================================================

def _get_or_create_wallet_notif(db, user_id: str) -> TokenWallet:
    wallet = db.query(TokenWallet).filter(TokenWallet.user_id == user_id).first()
    if not wallet:
        wallet = TokenWallet(
            user_id=user_id,
            topup_balance=0,
            updated_at=wit_now().replace(tzinfo=None),
        )
        db.add(wallet)
        db.flush()
    return wallet


def _check_low_balance_alert(db) -> str:
    """Cek user dengan saldo token rendah (< 5000) atau utang."""
    try:
        rows = (
            db.query(User, TokenWallet)
            .join(TokenWallet, TokenWallet.user_id == User.id)
            .filter(TokenWallet.topup_balance < 5000)
            .order_by(TokenWallet.topup_balance.asc())
            .limit(20)
            .all()
        )
        if not rows:
            return "✅ Tidak ada user dengan saldo token rendah."
        lines = ["⚠️ <b>PERINGATAN SALDO TOKEN RENDAH</b>\n"]
        for u, w in rows:
            bal = int(w.topup_balance or 0)
            status = "UTANG" if bal < 0 else "RENDAH"
            lines.append(f"• {u.email} | {bal:,} token ({status})")
        return "\n".join(lines)
    except Exception as exc:
        return f"⚠️ Gagal cek saldo rendah: {exc}"


def _check_system_health() -> str:
    """Cek kesehatan sistem: DB, disk, LLM router."""
    try:
        from sqlalchemy import text as sa_text
        from app.core.config import DATABASE_URL
        import psycopg
        db_ok = True
        try:
            if psycopg:
                c = psycopg.connect(DATABASE_URL, connect_timeout=3)
                c.execute("SELECT 1")
                c.close()
        except Exception:
            db_ok = False

        disk_ok = True
        free_gb = 0
        used_pct = 0
        try:
            import shutil
            disk = shutil.disk_usage("/")
            used_pct = (disk.used / disk.total) * 100 if disk.total else 0
            free_gb = disk.free / (1024**3)
            if used_pct > 90:
                disk_ok = False
        except Exception:
            disk_ok = False

        from app.services.llm_router import get_llm_router_status
        router_st = get_llm_router_status()
        any_cooldown = any(
            bool(router_st.get(k, {}).get("cooldown"))
            for k in ("openrouter", "groq", "sumopod_fallback")
        )

        lines = ["🩺 <b>ALERT KESEHATAN SISTEM</b>\n"]
        lines.append(f"• Database: {'OK' if db_ok else 'ERROR'}")
        lines.append(f"• Disk: {used_pct:.1f}% terpakai ({free_gb:.1f} GB bebas) {'⚠' if not disk_ok else ''}")
        lines.append(f"• LLM Router: {'Normal' if not any_cooldown else 'Cooldown Aktif'}")
        lines.append(f"• Overall: {'SEHAT' if db_ok and disk_ok and not any_cooldown else 'PERLU PERHATIAN'}")
        return "\n".join(lines)
    except Exception as exc:
        return f"⚠️ Gagal cek kesehatan sistem: {exc}"


def _daily_digest(db) -> str:
    """Ringkasan harian: user baru, top-up, token pakai."""
    try:
        from datetime import datetime, timezone
        from sqlalchemy import func
        now = datetime.now(timezone.utc)
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        new_users = db.query(func.count(User.id)).filter(User.created_at >= today_start).scalar() or 0
        pending_topup = db.query(func.count(TopUpRequest.id)).filter(TopUpRequest.status == "pending").scalar() or 0
        total_users = db.query(func.count(User.id)).scalar() or 0
        active_subs = (
            db.query(func.count(UserSubscription.id))
            .filter(
                UserSubscription.status == "active",
                UserSubscription.current_period_end > now,
            )
            .scalar()
            or 0
        )
        total_wallet = db.query(func.coalesce(func.sum(TokenWallet.topup_balance), 0)).scalar() or 0

        lines = ["📊 <b>RINGKASAN HARIAN OM.AI</b>\n"]
        lines.append(f"• Tanggal: {now.strftime('%d-%m-%Y')}")
        lines.append(f"• User baru hari ini: {int(new_users)}")
        lines.append(f"• Total user: {int(total_users)}")
        lines.append(f"• Langganan aktif: {int(active_subs)}")
        lines.append(f"• Top-up menunggu: {int(pending_topup)}")
        lines.append(f"• Total saldo wallet: {int(total_wallet):,} token")
        return "\n".join(lines)
    except Exception as exc:
        return f"⚠️ Gagal buat ringkasan harian: {exc}"

@router.post("/notif-telegram-webhook")
async def omai_notif_telegram_webhook(
    request: Request,
    db: Session = Depends(get_db),
):
    """Webhook resmi OMAI Notifikasi (@OMAI_Notif_Bot) untuk alert sistem & top-up."""
    import html
    import os
    import secrets
    import uuid
    import httpx
    from pathlib import Path
    import json
    from app.services.registration_notification import build_registration_review_markup

    expected_secret = (os.getenv("NOTIF_TELEGRAM_WEBHOOK_SECRET") or "").strip()
    incoming_secret = (request.headers.get("X-Telegram-Bot-Api-Secret-Token") or "").strip()
    if not expected_secret:
        raise HTTPException(status_code=403, detail="Webhook secret OMAI Notifikasi belum dikonfigurasi di server.")
    if not incoming_secret or not secrets.compare_digest(incoming_secret, expected_secret):
        raise HTTPException(status_code=403, detail="Webhook secret OMAI Notifikasi tidak valid.")

    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Payload JSON tidak valid.") from None

    if not isinstance(payload, dict):
        return {"ok": True}

    bot_token = (os.getenv("NOTIF_TELEGRAM_BOT_TOKEN") or "").strip()
    allowed_admins = {
        x.strip()
        for x in (os.getenv("NOTIF_TELEGRAM_ADMIN_CHAT_ID") or "").split(",")
        if x.strip()
    }
    if not bot_token:
        return {"ok": False, "reason": "bot_token_missing"}

    async def _tg_call(client: httpx.AsyncClient, method: str, body: dict) -> dict:
        try:
            r = await client.post(f"https://api.telegram.org/bot{bot_token}/{method}", json=body)
            return r.json()
        except Exception:
            return {"ok": False}

    # 1. Tangani klik tombol inline (omai_reg:*, omai_tu:*, notif_toggle:*)
    cb = payload.get("callback_query")
    if isinstance(cb, dict):
        cb_id = str(cb.get("id") or "")
        cb_data = str(cb.get("data") or "")
        sender_id = str((cb.get("from") or {}).get("id") or "")
        msg = cb.get("message") or {}
        chat_id = str((msg.get("chat") or {}).get("id") or "")
        message_id = msg.get("message_id")

        async with httpx.AsyncClient(timeout=15) as client:
            if sender_id not in allowed_admins and chat_id not in allowed_admins:
                await _tg_call(client, "answerCallbackQuery", {
                    "callback_query_id": cb_id,
                    "text": "⛔ Akses ditolak: hanya Administrator OMAI.",
                    "show_alert": True,
                })
                return {"ok": True, "unauthorized": True}

            # --- omai_tu:approve/reject <topup_id> ---
            if cb_data.startswith("omai_tu:"):
                parts = cb_data.split(":", 2)
                action = parts[1] if len(parts) > 1 else ""
                target_id = parts[2].strip() if len(parts) > 2 else ""

                if action not in {"approve", "reject"} or not target_id:
                    await _tg_call(client, "answerCallbackQuery", {
                        "callback_query_id": cb_id,
                        "text": "Format aksi top-up tidak valid.",
                        "show_alert": True,
                    })
                    return {"ok": True, "invalid_action": True}

                trx = db.get(TopUpRequest, target_id)
                ts_wit = wit_now().strftime("%d-%m-%Y %H:%M:%S WIT")
                if trx is None:
                    alert_text = "⚠️ Permintaan top-up tidak ditemukan."
                    status_banner = f"\n\n⚠️ <b>TIDAK DITEMUKAN</b> ({ts_wit})"
                elif trx.status != "pending":
                    alert_text = f"ℹ️ Top-up sudah berstatus {trx.status}."
                    status_banner = f"\n\nℹ️ <b>SUDAH {trx.status.upper()}</b> ({ts_wit})"
                else:
                    u = db.get(User, trx.user_id)
                    wallet = _get_or_create_wallet_notif(db, trx.user_id)
                    if action == "approve":
                        new_bal = int(wallet.topup_balance or 0) + int(trx.token_amount)
                        wallet.topup_balance = new_bal
                        wallet.updated_at = wit_now().replace(tzinfo=None)
                        trx.status = "approved"
                        trx.reviewed_by = sender_id or None
                        trx.reviewed_at = wit_now()
                        db.add(TokenTransaction(
                            id=str(uuid.uuid4()),
                            user_id=trx.user_id,
                            transaction_type="admin_topup",
                            amount=int(trx.token_amount),
                            balance_after=new_bal,
                            reference=f"notif_bot_{sender_id}",
                            description=f"Setujui top-up via @OMAI_Notif_Bot ({trx.token_amount:,} token)",
                            created_at=wit_now(),
                        ))
                        db.commit()
                        alert_text = f"✅ Top-up disetujui: {trx.token_amount:,} token untuk {trx.user_email}."
                        status_banner = f"\n\n✅ <b>DISETUJUI</b> ({ts_wit})"
                    else:
                        trx.status = "rejected"
                        trx.reviewed_by = sender_id or None
                        trx.reviewed_at = wit_now()
                        db.commit()
                        alert_text = f"❌ Top-up ditolak untuk {trx.user_email}."
                        status_banner = f"\n\n❌ <b>DITOLAK</b> ({ts_wit})"

                    await _tg_call(client, "answerCallbackQuery", {
                        "callback_query_id": cb_id,
                        "text": alert_text,
                        "show_alert": True,
                    })

                    if chat_id and message_id:
                        orig_text = str(msg.get("text") or "")
                        updated_text = orig_text.replace("⏳ MENUNGGU PERS ETUJUAN", "").rstrip() + status_banner
                        await _tg_call(client, "editMessageText", {
                            "chat_id": int(chat_id),
                            "message_id": message_id,
                            "text": updated_text[:3900],
                            "parse_mode": "HTML",
                            "reply_markup": {"inline_keyboard": []},
                        })
                    return {"ok": True, "action": action, "topup_id": target_id}

            # --- notif_toggle:<category> ---
            if cb_data.startswith("notif_toggle:"):
                category = cb_data.split(":", 1)[1]
                if category not in _NOTIF_DEFAULT_CATEGORIES:
                    await _tg_call(client, "answerCallbackQuery", {
                        "callback_query_id": cb_id,
                        "text": "Kategori notifikasi tidak valid.",
                        "show_alert": True,
                    })
                    return {"ok": True, "invalid_category": True}
                new_val = _toggle_notif(chat_id, category)
                status_text = "NYALA" if new_val else "MATI"
                await _tg_call(client, "answerCallbackQuery", {
                    "callback_query_id": cb_id,
                    "text": f"Notifikasi {category}: {status_text}",
                    "show_alert": True,
                })
                return {"ok": True, "category": category, "enabled": new_val}

            # --- omai_reg:approve/reject <user_id> (legacy) ---
            if cb_data.startswith("omai_reg:"):
                parts = cb_data.split(":", 2)
                action = parts[1] if len(parts) > 1 else ""
                target_uid = parts[2].strip() if len(parts) > 2 else ""

                if action not in {"approve", "reject"} or not target_uid:
                    await _tg_call(client, "answerCallbackQuery", {
                        "callback_query_id": cb_id,
                        "text": "Format aksi persetujuan akun tidak valid.",
                        "show_alert": True,
                    })
                    return {"ok": True, "invalid_action": True}

                target = db.get(User, target_uid)
                ts_wit = wit_now().strftime("%d-%m-%Y %H:%M:%S WIT")
                if target is None:
                    alert_text = "⚠️ Data pendaftar tidak ditemukan."
                    status_banner = f"\n\n⚠️ <b>TIDAK DITEMUKAN</b> ({ts_wit})"
                elif target.role == "admin":
                    alert_text = "ℹ️ Akun ini adalah Administrator."
                    status_banner = f"\n\nℹ️ <b>AKUN ADMIN</b> ({ts_wit})"
                elif target.status == "active" and action == "approve":
                    alert_text = "ℹ️ Akun ini sudah berstatus aktif."
                    status_banner = f"\n\n✅ <b>SUDAH AKTIF</b> ({ts_wit})"
                elif target.status == "rejected" and action == "reject":
                    alert_text = "ℹ️ Akun ini sudah berstatus ditolak."
                    status_banner = f"\n\n❌ <b>SUDAH DITOLAK</b> ({ts_wit})"
                else:
                    if action == "approve":
                        target.status = "active"
                        target.is_active = True
                        alert_text = "✅ Akun pendaftar disetujui & diaktifkan!"
                        status_banner = f"\n\n✅ <b>DISETUJUI & AKTIF</b> ({ts_wit})"
                    else:
                        target.status = "rejected"
                        target.is_active = False
                        alert_text = "❌ Permohonan akun ditolak."
                        status_banner = f"\n\n❌ <b>DITOLAK</b> ({ts_wit})"
                    db.commit()

                await _tg_call(client, "answerCallbackQuery", {
                    "callback_query_id": cb_id,
                    "text": alert_text,
                    "show_alert": True,
                })

                if chat_id and message_id:
                    orig_text = str(msg.get("text") or "")
                    updated_text = orig_text.replace("⏳ MENUNGGU PERS ETUJUAN", "").rstrip() + status_banner
                    await _tg_call(client, "editMessageText", {
                        "chat_id": int(chat_id),
                        "message_id": message_id,
                        "text": updated_text[:3900],
                        "parse_mode": "HTML",
                        "reply_markup": {"inline_keyboard": []},
                    })
                return {"ok": True, "action": action, "user_id": target_uid}

        return {"ok": True}

    # 2. Tangani perintah dari Admin
    message = payload.get("message")
    if isinstance(message, dict):
        chat_id = str((message.get("chat") or {}).get("id") or "")
        sender_id = str((message.get("from") or {}).get("id") or "")
        text_cmd = str(message.get("text") or "").strip()

        # /start dan /help tersedia untuk siapa saja; perintah lain hanya admin.
        is_admin_here = sender_id in allowed_admins or chat_id in allowed_admins

        async with httpx.AsyncClient(timeout=15) as client:
            # --- /start, /help ---
            if text_cmd.startswith("/start") or text_cmd.startswith("/help"):
                await _tg_call(client, "sendMessage", {
                    "chat_id": int(chat_id),
                    "text": (
                        "🔔 <b>OMAI Notifikasi Aktif</b>\n\n"
                        "Bot ini mengirim alert sistem, peringatan kuota LLM, saldo token rendah, "
                        "dan permintaan top-up yang menunggu persetujuan.\n\n"
                        "Perintah admin:\n"
                        "• /topup_pending — Daftar top-up menunggu (setujui/tolak)\n"
                        "• /lowbalance — Peringatan saldo token rendah\n"
                        "• /syshealth — Cek kesehatan sistem\n"
                        "• /digest — Ringkasan harian\n"
                        "• /notif_status — Lihat preferensi notifikasi\n"
                        "• /notif_toggle &lt;kategori&gt; — Nyalakan/matikan kategori\n"
                        "• /notify &lt;email&gt; &lt;pesan&gt; — Kirim notifikasi ke user\n"
                        "• /legacy_pending — Akun legacy yang menunggu persetujuan\n"
                    ),
                    "parse_mode": "HTML",
                })
                return {"ok": True, "command": "help"}

            if not is_admin_here:
                await _tg_call(client, "sendMessage", {
                    "chat_id": int(chat_id),
                    "text": "⛔ Akses ditolak: hanya Administrator OMAI yang boleh menggunakan perintah ini.",
                })
                return {"ok": True, "command": "unauthorized"}

            # --- /topup_pending ---
            if text_cmd.startswith("/topup_pending"):
                pendings = (
                    db.query(TopUpRequest, User)
                    .join(User, User.id == TopUpRequest.user_id)
                    .filter(TopUpRequest.status == "pending")
                    .order_by(TopUpRequest.created_at.asc())
                    .limit(20)
                    .all()
                )
                if not pendings:
                    await _tg_call(client, "sendMessage", {
                        "chat_id": int(chat_id),
                        "text": "✅ Tidak ada permintaan top-up yang menunggu persetujuan.",
                    })
                    return {"ok": True, "command": "topup_pending", "count": 0}
                for trx, u in pendings:
                    card = (
                        "💰 <b>PERMINTAAN TOP-UP OM.AI</b>\n\n"
                        f"• User: {u.email}\n"
                        f"• Jumlah: {int(trx.token_amount):,} token\n"
                        f"• Pembayaran: Rp {int(trx.amount_idr):,}\n"
                        f"• Metode: {trx.payment_method}\n"
                        f"• Diajukan: {trx.created_at.strftime('%d-%m-%Y %H:%M UTC') if trx.created_at else '-'}\n"
                        f"• ID: <code>{trx.id}</code>\n"
                        "<b>Status:</b> ⏳ MENUNGGU PERS ETUJUAN"
                    )
                    await _tg_call(client, "sendMessage", {
                        "chat_id": int(chat_id),
                        "text": card,
                        "parse_mode": "HTML",
                        "reply_markup": {
                            "inline_keyboard": [[
                                {"text": "✅ Setujui", "callback_data": f"omai_tu:approve:{trx.id}"},
                                {"text": "❌ Tolak", "callback_data": f"omai_tu:reject:{trx.id}"},
                            ]]
                        },
                    })
                return {"ok": True, "command": "topup_pending", "count": len(pendings)}

            # --- /lowbalance ---
            if text_cmd.startswith("/lowbalance"):
                result = _check_low_balance_alert(db)
                await _tg_call(client, "sendMessage", {
                    "chat_id": int(chat_id),
                    "text": result,
                    "parse_mode": "HTML",
                })
                return {"ok": True, "command": "lowbalance"}

            # --- /syshealth ---
            if text_cmd.startswith("/syshealth"):
                result = _check_system_health()
                await _tg_call(client, "sendMessage", {
                    "chat_id": int(chat_id),
                    "text": result,
                    "parse_mode": "HTML",
                })
                return {"ok": True, "command": "syshealth"}

            # --- /digest ---
            if text_cmd.startswith("/digest"):
                result = _daily_digest(db)
                await _tg_call(client, "sendMessage", {
                    "chat_id": int(chat_id),
                    "text": result,
                    "parse_mode": "HTML",
                })
                return {"ok": True, "command": "digest"}

            # --- /notif_status ---
            if text_cmd.startswith("/notif_status"):
                prefs = _get_notif_prefs(chat_id)
                lines = ["🔔 <b>PREFERENSI NOTIFIKASI</b>\n"]
                for cat, enabled in prefs.items():
                    icon = "✅" if enabled else "❌"
                    lines.append(f"{icon} {cat}")
                lines.append("\nGunakan /notif_toggle <kategori> untuk mengubah.")
                await _tg_call(client, "sendMessage", {
                    "chat_id": int(chat_id),
                    "text": "\n".join(lines),
                    "parse_mode": "HTML",
                })
                return {"ok": True, "command": "notif_status"}

            # --- /notif_toggle <category> ---
            if text_cmd.startswith("/notif_toggle"):
                parts = text_cmd.split(None, 1)
                if len(parts) < 2:
                    await _tg_call(client, "sendMessage", {
                        "chat_id": int(chat_id),
                        "text": "Format: /notif_toggle <kategori>\nKategori: registration, topup, system_alert, quota_alert, daily_digest",
                    })
                    return {"ok": True, "command": "notif_toggle", "error": "missing_category"}
                category = parts[1].strip().lower()
                if category not in _NOTIF_DEFAULT_CATEGORIES:
                    await _tg_call(client, "sendMessage", {
                        "chat_id": int(chat_id),
                        "text": f"Kategori '{category}' tidak valid. Pilihan: {', '.join(_NOTIF_DEFAULT_CATEGORIES.keys())}",
                    })
                    return {"ok": True, "command": "notif_toggle", "error": "invalid_category"}
                new_val = _toggle_notif(chat_id, category)
                status_text = "NYALA ✅" if new_val else "MATI ❌"
                await _tg_call(client, "sendMessage", {
                    "chat_id": int(chat_id),
                    "text": f"Notifikasi <b>{category}</b> sekarang {status_text}.",
                    "parse_mode": "HTML",
                })
                return {"ok": True, "command": "notif_toggle", "category": category, "enabled": new_val}

            # --- /notify <email> <pesan> ---
            if text_cmd.startswith("/notify"):
                parts = text_cmd.split(None, 2)
                if len(parts) < 3:
                    await _tg_call(client, "sendMessage", {
                        "chat_id": int(chat_id),
                        "text": "Format: /notify <email> <pesan>",
                    })
                    return {"ok": True, "command": "notify", "error": "missing_args"}
                target_email = parts[1].strip()
                notify_text = parts[2].strip()
                u = db.query(User).filter(func.lower(User.email) == target_email.lower()).first()
                if not u:
                    await _tg_call(client, "sendMessage", {
                        "chat_id": int(chat_id),
                        "text": f"❌ User '{target_email}' tidak ditemukan.",
                    })
                    return {"ok": True, "command": "notify", "error": "user_not_found"}
                # Cari link Telegram user
                tg_link = (
                    db.query(TelegramCentralLink)
                    .filter(TelegramCentralLink.user_id == u.id)
                    .filter(TelegramCentralLink.is_active.is_(True))
                    .first()
                )
                if not tg_link or not tg_link.telegram_user_id:
                    await _tg_call(client, "sendMessage", {
                        "chat_id": int(chat_id),
                        "text": f"❌ User {target_email} belum terhubung ke bot Telegram utama.",
                    })
                    return {"ok": True, "command": "notify", "error": "no_telegram_link"}
                await _tg_call(client, "sendMessage", {
                    "chat_id": int(tg_link.telegram_user_id),
                    "text": (
                        f"📢 <b>Notifikasi dari Admin OM.AI</b>\n\n{html.escape(notify_text)}"
                    ),
                    "parse_mode": "HTML",
                })
                await _tg_call(client, "sendMessage", {
                    "chat_id": int(chat_id),
                    "text": f"✅ Notifikasi terkirim ke {target_email} (Telegram ID: {tg_link.telegram_user_id}).",
                })
                return {"ok": True, "command": "notify", "target": target_email}

            # --- /legacy_pending (hanya akun legacy status pending) ---
            if text_cmd.startswith("/legacy_pending"):
                pendings = (
                    db.query(User)
                    .filter(User.status == "pending")
                    .order_by(User.created_at.asc())
                    .limit(10)
                    .all()
                )
                if not pendings:
                    await _tg_call(client, "sendMessage", {
                        "chat_id": int(chat_id),
                        "text": "✅ Tidak ada akun legacy yang menunggu persetujuan.",
                    })
                    return {"ok": True, "command": "legacy_pending", "count": 0}
                for u in pendings:
                    ts_reg = u.created_at.strftime("%d-%m-%Y %H:%M UTC") if u.created_at else "-"
                    card = (
                        "🆕 <b>AKUN LEGACY MENUNGGU PERS ETUJUAN</b>\n\n"
                        f"<b>Nama:</b> {html.escape(u.full_name or '-')}\n"
                        f"<b>Email:</b> {html.escape(u.email or '-')}\n"
                        f"<b>Profesi:</b> {html.escape(u.profession or '-')}\n"
                        f"<b>Instansi:</b> {html.escape(u.organization or '-')}\n"
                        f"<b>Daftar:</b> {ts_reg}\n"
                        f"<b>ID:</b> <code>{html.escape(str(u.id))}</code>\n"
                        "<b>Status:</b> ⏳ MENUNGGU PERS ETUJUAN"
                    )
                    await _tg_call(client, "sendMessage", {
                        "chat_id": int(chat_id),
                        "text": card,
                        "parse_mode": "HTML",
                        "reply_markup": build_registration_review_markup(str(u.id)),
                    })
                return {"ok": True, "command": "legacy_pending", "count": len(pendings)}

        return {"ok": True}

    return {"ok": True}
