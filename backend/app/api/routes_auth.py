from collections import defaultdict
import logging
import math
from threading import Lock
import time

from fastapi import APIRouter, Depends, HTTPException, Request, status
import re

from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.models.database import get_db
from app.models.user import User
from app.models.subscription import SubscriptionPlan, UserSubscription, TokenWallet
from app.services.storage_service import _has_successful_topup
from app.services.token_service import utc_now, wit_now
from app.services.auth_service import (
    create_access_token,
    hash_password,
    verify_password,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
logger = logging.getLogger("uvicorn.error")

_ATTEMPTS: dict[str, list[float]] = defaultdict(list)
_RATE_LOCK = Lock()
MAX_ATTEMPTS = 5
WINDOW_SECONDS = 60


def _get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _enforce_rate_limit(key: str) -> None:
    now = time.monotonic()
    with _RATE_LOCK:
        if len(_ATTEMPTS) > 10000:
            _ATTEMPTS.clear()
        recent = [t for t in _ATTEMPTS[key] if now - t < WINDOW_SECONDS]
        if len(recent) >= MAX_ATTEMPTS:
            _ATTEMPTS[key] = recent
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Terlalu banyak percobaan. Silakan coba lagi dalam 1 menit.",
                headers={"Retry-After": str(WINDOW_SECONDS)},
            )
        recent.append(now)
        _ATTEMPTS[key] = recent


# ---------- Schemas ----------



def _normalize_phone(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = re.sub(r"[^0-9+]", "", raw.strip())
    if cleaned.startswith("+"):
        digits = cleaned[1:]
    else:
        digits = cleaned
    if not digits.isdigit():
        return None
    if digits.startswith("0"):
        digits = "62" + digits[1:]
    elif digits.startswith("8") and len(digits) >= 8:
        digits = "62" + digits
    if len(digits) < 8 or len(digits) > 20:
        return None
    return digits


def _phone_lookup_candidates(raw: str) -> list[str]:
    norm = _normalize_phone(raw)
    candidates: list[str] = []
    digits_only = re.sub(r"\D", "", raw.strip())
    if digits_only:
        candidates.append(digits_only)
    if norm and norm not in candidates:
        candidates.append(norm)
    if norm and norm.startswith("62"):
        local_zero = "0" + norm[2:]
        if local_zero not in candidates:
            candidates.append(local_zero)
    return candidates


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    full_name: str = Field(default="", max_length=255)
    profession: str = Field(default="umum", max_length=100)
    organization: str = Field(default="", max_length=255)
    phone: str | None = Field(default=None, max_length=32)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: "UserInfo"


class UserInfo(BaseModel):
    id: str
    email: str
    full_name: str
    profession: str
    organization: str
    phone: str | None = None
    role: str = "user"
    status: str = "active"
    package_code: str | None = None
    package_name: str | None = None
    package_expires_at: str | None = None
    package_days_remaining: int | None = None
    package_is_default: bool = True
    has_topup: bool = False

    class Config:
        from_attributes = True


class MessageResponse(BaseModel):
    message: str




def build_user_info(db: Session, user: User) -> UserInfo:
    """Profil pengguna beserta paket efektif berdasarkan masa berlaku WIT."""
    data = UserInfo.model_validate(user).model_dump()

    now = wit_now()
    active = (
        db.query(UserSubscription, SubscriptionPlan)
        .join(
            SubscriptionPlan,
            SubscriptionPlan.id == UserSubscription.plan_id,
        )
        .filter(
            UserSubscription.user_id == user.id,
            UserSubscription.status == "active",
            UserSubscription.current_period_start <= now,
            UserSubscription.current_period_end > now,
            SubscriptionPlan.is_active.is_(True),
        )
        .order_by(UserSubscription.current_period_start.desc())
        .first()
    )

    has_topup = _has_successful_topup(db, user.id) or (active is not None)
    if active is None:
        data.update({
            "package_code": None,
            "package_name": None,
            "package_expires_at": None,
            "package_days_remaining": None,
            "package_is_default": True,
            "has_topup": has_topup,
        })
    else:
        subscription, plan = active
        seconds_left = (
            subscription.current_period_end - now
        ).total_seconds()
        days_left = max(1, math.ceil(seconds_left / 86400))

        data.update({
            "package_code": plan.code,
            "package_name": plan.name,
            "package_expires_at": subscription.current_period_end.isoformat(),
            "package_days_remaining": days_left,
            "package_is_default": False,
            "has_topup": True,
        })

    return UserInfo(**data)

# ---------- Endpoints ----------


@router.post(
    "/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
)
def register(
    request: Request, data: RegisterRequest, db: Session = Depends(get_db)
):
    _enforce_rate_limit(f"register:{_get_client_ip(request)}")
    # Cek email sudah terdaftar
    existing = (
        db.query(User).filter(User.email == data.email.lower()).first()
    )
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email sudah terdaftar. Silakan login.",
        )

    normalized_phone: str | None = None
    if data.phone and data.phone.strip():
        normalized_phone = _normalize_phone(data.phone)
        if not normalized_phone:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Format nomor HP tidak valid (gunakan 8-20 digit).",
            )
        phone_candidates = _phone_lookup_candidates(data.phone)
        existing_phone = (
            db.query(User)
            .filter(User.phone.in_(phone_candidates))
            .first()
        )
        if existing_phone:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Nomor HP sudah terdaftar. Silakan login menggunakan nomor HP atau email Anda.",
            )

    user = User(
        email=data.email.lower(),
        password_hash=hash_password(data.password),
        full_name=data.full_name,
        profession=data.profession,
        organization=data.organization,
        phone=normalized_phone,
        status="active",
        last_login_at=utc_now(),
    )
    try:
        # Buat wallet dengan saldo Top Up awal 0 untuk setiap pendaftar baru.
        db.add(user)
        db.flush()

        db.add(
            TokenWallet(
                user_id=user.id,
                topup_balance=0,
            )
        )

        # Akun dan wallet disimpan dalam satu transaksi.
        db.commit()
        db.refresh(user)
    except Exception:
        db.rollback()
        raise

    # Akun baru langsung aktif dan dapat langsung login setelah pendaftaran.
    token = create_access_token({"sub": user.id, "sv": user.token_version})
    return TokenResponse(access_token=token, user=build_user_info(db, user))


@router.post("/login", response_model=TokenResponse)
def login(
    request: Request,
    form: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
):
    client_ip = _get_client_ip(request)
    identifier = form.username.lower().strip()
    user_agent = request.headers.get("user-agent", "-")
    _enforce_rate_limit(f"login_ip:{client_ip}")
    _enforce_rate_limit(f"login_id:{identifier}")

    if "@" in identifier:
        user = db.query(User).filter(User.email == identifier).first()
    else:
        phone_cands = _phone_lookup_candidates(identifier)
        if phone_cands:
            user = db.query(User).filter(User.phone.in_(phone_cands)).first()
        else:
            user = db.query(User).filter(User.email == identifier).first()

    if user is None or not verify_password(form.password, user.password_hash):
        logger.warning(
            "AUTH_LOGIN_FAILED ip=%s identifier=%s ua=%s",
            client_ip,
            identifier,
            user_agent,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Email / No. HP atau password salah.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if user.status == "pending":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "Akun Anda masih MENUNGGU PERSETUJUAN admin. "
                "Silakan coba lagi nanti setelah disetujui."
            ),
        )
    if user.status == "rejected":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Pendaftaran Anda DITOLAK admin. Hubungi admin untuk info lebih lanjut.",
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Akun dinonaktifkan.",
        )

    user.last_login_at = utc_now()
    db.commit()

    if user.role == "admin":
        logger.info("AUTH_ADMIN_LOGIN ip=%s email=%s", client_ip, user.email)

    token = create_access_token({"sub": user.id, "sv": user.token_version})
    return TokenResponse(access_token=token, user=build_user_info(db, user))


@router.post("/logout-all", response_model=MessageResponse)
def logout_all(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Cabut seluruh sesi web dengan menaikkan versi token akun."""
    current_user.token_version += 1
    db.commit()
    return MessageResponse(
        message="Semua sesi akun berhasil dikeluarkan. Silakan login kembali."
    )


@router.get("/me", response_model=UserInfo)
def me(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return build_user_info(db, current_user)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)


@router.post("/change-password", response_model=MessageResponse)
def change_password(
    data: ChangePasswordRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Ubah password akun yang sedang login (admin maupun user)."""
    if not verify_password(data.current_password, current_user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password saat ini salah.",
        )
    if data.current_password == data.new_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Password baru tidak boleh sama dengan password lama.",
        )
    current_user.password_hash = hash_password(data.new_password)
    db.commit()
    return MessageResponse(message="Password berhasil diperbarui.")
