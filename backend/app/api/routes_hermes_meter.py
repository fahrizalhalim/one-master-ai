import os
import secrets
import uuid
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from app.core.config import HERMES_ADMIN_USER_ID
from app.models.database import get_db
from app.models.sumopod_model_quota import SumopodModelQuota
from app.models.subscription import TokenTransaction, TokenWallet
from app.models.token_usage import TokenUsage
from app.models.user import User
from app.services.token_service import _get_wallet, _lock_user, utc_now

router = APIRouter(prefix="/api/v1/admin/internal", tags=["hermes-meter"])


class HermesTokenUsagePayload(BaseModel):
    reference: str = Field(..., min_length=4, max_length=100)
    session_id: str = Field(..., min_length=1, max_length=120)
    turn_id: str | None = Field(default=None, max_length=120)
    model: str = Field(default="claude-haiku-5-5", min_length=1, max_length=120)
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(..., ge=1)
    skill: str = Field(default="hermes-admin", max_length=60)

    @model_validator(mode="after")
    def _validate_token_consistency(self):
        parts = int(self.prompt_tokens) + int(self.completion_tokens)
        if parts > 0 and parts != int(self.total_tokens):
            raise ValueError(
                "total_tokens harus sama dengan prompt_tokens + completion_tokens."
            )
        if parts == 0 and int(self.total_tokens) <= 0:
            raise ValueError("total_tokens harus lebih besar dari 0.")
        return self


def _expected_secret() -> str:
    env_sec = (os.getenv("ADMIN_APPROVAL_SECRET") or "").strip()
    if env_sec:
        return env_sec
    env_sec = (os.getenv("ADMIN_APPROVAL_INTERNAL_SECRET") or "").strip()
    if env_sec:
        return env_sec
    for path in ("/run/secrets/omai_approval_secret", "/app/storage/.hermes_approval_secret"):
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as f:
                val = f.read().strip()
                if val:
                    return val
    return ""


@router.post("/hermes-token-usage")
def record_hermes_admin_usage(
    payload: HermesTokenUsagePayload,
    db: Session = Depends(get_db),
    x_admin_approval_secret: str | None = Header(default=None, alias="X-Admin-Approval-Secret"),
):
    expected = _expected_secret()
    if not expected or not x_admin_approval_secret or not secrets.compare_digest(x_admin_approval_secret.strip(), expected):
        raise HTTPException(status_code=401, detail="Secret internal tidak valid.")

    existing_tx = (
        db.query(TokenTransaction)
        .filter(
            TokenTransaction.user_id == HERMES_ADMIN_USER_ID,
            TokenTransaction.reference == payload.reference,
            TokenTransaction.transaction_type == "usage",
        )
        .first()
    )
    if existing_tx is not None:
        wallet = db.query(TokenWallet).filter(TokenWallet.user_id == HERMES_ADMIN_USER_ID).first()
        return {
            "ok": True,
            "idempotent": True,
            "deducted_tokens": abs(int(existing_tx.amount)),
            "balance_after": int(wallet.topup_balance) if wallet else int(existing_tx.balance_after),
        }

    try:
        user: User | None = _lock_user(db, HERMES_ADMIN_USER_ID)
        if user is None:
            raise HTTPException(status_code=404, detail="Akun admin OM.AI tidak ditemukan.")

        wallet = _get_wallet(db, HERMES_ADMIN_USER_ID)
        now = utc_now()

        # Admin tetap melewati batas harian & blokir saldo, namun saldo dompet tetap dipotong.
        wallet.topup_balance = int(wallet.topup_balance) - int(payload.total_tokens)
        wallet.updated_at = now

        model_name = (payload.model or "").strip() or "claude-haiku-5-5"
        model_quota = db.get(SumopodModelQuota, model_name) or db.get(
            SumopodModelQuota, "claude-haiku-5-5"
        )
        if model_quota is not None:
            model_quota.initial_balance = int(model_quota.initial_balance or 0) - int(payload.total_tokens)
            model_quota.updated_at = now

        db.add(
            TokenUsage(
                user_id=HERMES_ADMIN_USER_ID,
                skill=payload.skill,
                prompt_tokens=int(payload.prompt_tokens),
                completion_tokens=int(payload.completion_tokens),
                total_tokens=int(payload.total_tokens),
                package_tokens=0,
                reservation_id=None,
                model=payload.model,
                created_at=now,
            )
        )

        db.add(
            TokenTransaction(
                id=str(uuid.uuid4()),
                user_id=HERMES_ADMIN_USER_ID,
                transaction_type="usage",
                amount=-int(payload.total_tokens),
                balance_after=int(wallet.topup_balance),
                reference=payload.reference,
                description=(
                    f"Hermes Admin Bot ({payload.model}) turn={payload.turn_id or '-'} "
                    f"session={payload.session_id}: {payload.total_tokens} token "
                    f"(prompt={payload.prompt_tokens}, completion={payload.completion_tokens})."
                ),
                reservation_id=None,
            )
        )

        db.commit()
        return {
            "ok": True,
            "idempotent": False,
            "deducted_tokens": int(payload.total_tokens),
            "balance_after": int(wallet.topup_balance),
        }
    except Exception:
        db.rollback()
        raise
