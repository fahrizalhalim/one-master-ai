import hashlib
import ipaddress
import logging
import math
import os
from datetime import timedelta
from threading import Lock
import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
import re

from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import (
    AUTH_COOKIE_NAME,
    REFRESH_COOKIE_NAME,
    get_current_user,
    get_current_user_token,
)
from app.models.database import get_db
from app.models.rate_limit import LoginRateLimitAttempt
from app.models.refresh_session import RefreshSession
from app.models.user import User
from app.models.subscription import SubscriptionPlan, UserSubscription, TokenWallet
from app.services.storage_service import _has_successful_topup
from app.services.token_service import utc_now, wit_now
from app.services.auth_service import (
    ACCESS_TOKEN_EXPIRE_MINUTES,
    REFRESH_TOKEN_EXPIRE_DAYS,
    create_access_token,
    generate_refresh_token,
    hash_password,
    hash_refresh_token,
    verify_password,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])
logger = logging.getLogger("uvicorn.error")

_SWEEP_LOCK = Lock()
_LAST_SWEEP_MONOTONIC = 0.0
MAX_ATTEMPTS = 5
WINDOW_SECONDS = 60


def _get_client_ip(request: Request) -> str:
    """IP klien sebenarnya.

    Header forwarded hanya dipercaya bila peer langsung adalah proxy
    tepercaya (loopback/jaringan privat Docker tempat Caddy berjalan).
    Dalam kasus itu IP asli diambil dari X-Real-IP atau entri TERAKHIR
    X-Forwarded-For (ditambahkan proxy), bukan entri pertama yang dapat
    dipalsukan klien. Peer publik mengabaikan semua header forwarded.
    """
    peer = request.client.host if request.client else "unknown"
    try:
        peer_ip = ipaddress.ip_address(peer)
    except ValueError:
        return peer
    if not (peer_ip.is_loopback or peer_ip.is_private):
        return peer

    candidates = [
        request.headers.get("x-real-ip", ""),
        *(request.headers.get("x-forwarded-for", "").split(",")[::-1]),
    ]
    for candidate in candidates:
        candidate = candidate.strip()
        if not candidate:
            continue
        try:
            return str(ipaddress.ip_address(candidate))
        except ValueError:
            continue
    return peer


def _enforce_rate_limit(key: str, db: Session) -> None:
    """Batas percobaan auth persisten di DB (B7).

    Percobaan dicatat sebagai baris di login_rate_limit_attempts dengan
    kunci ter-hash SHA-256, sehingga counter dibagi semua proses/worker
    dan bertahan melewati restart backend. Jendela bergulir
    WINDOW_SECONDS; baris kedaluwarsa untuk kunci ini dibersihkan di
    setiap panggilan, dan sapuan global dijalankan paling sering sekali
    per jendela per proses. Dua percobaan serentak lintas proses bisa
    sama-sama lolos di batas (overshoot kecil), tetapi tidak dapat
    me-reset counter.
    """
    key_hash = hashlib.sha256(key.encode("utf-8")).hexdigest()
    now = utc_now()
    cutoff = now - timedelta(seconds=WINDOW_SECONDS)

    def count_and_record() -> int:
        recent_count = (
            db.query(LoginRateLimitAttempt)
            .filter(
                LoginRateLimitAttempt.key_hash == key_hash,
                LoginRateLimitAttempt.created_at >= cutoff,
            )
            .count()
        )
        db.query(LoginRateLimitAttempt).filter(
            LoginRateLimitAttempt.key_hash == key_hash,
            LoginRateLimitAttempt.created_at < cutoff,
        ).delete(synchronize_session=False)
        if recent_count < MAX_ATTEMPTS:
            db.add(LoginRateLimitAttempt(key_hash=key_hash, created_at=now))
        db.commit()
        return recent_count

    try:
        recent_count = count_and_record()
    except SQLAlchemyError:
        db.rollback()
        # Tabel belum ada (mis. create_all startup dilewati): buat lalu
        # coba sekali lagi. Kegagalan kedua = fail-closed 503 agar
        # proteksi tidak diam-diam nonaktif.
        try:
            LoginRateLimitAttempt.__table__.create(db.get_bind(), checkfirst=True)
            recent_count = count_and_record()
        except SQLAlchemyError:
            db.rollback()
            logger.exception("Rate-limit DB tidak tersedia untuk key_hash=%s", key_hash)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Layanan autentikasi sementara tidak tersedia. Silakan coba lagi sebentar.",
            )

    if recent_count >= MAX_ATTEMPTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Terlalu banyak percobaan. Silakan coba lagi dalam 1 menit.",
            headers={"Retry-After": str(WINDOW_SECONDS)},
        )

    # Sapuan global baris lewat jendela, maks sekali per jendela per proses.
    global _LAST_SWEEP_MONOTONIC
    monotonic_now = time.monotonic()
    if monotonic_now - _LAST_SWEEP_MONOTONIC >= WINDOW_SECONDS:
        with _SWEEP_LOCK:
            if monotonic_now - _LAST_SWEEP_MONOTONIC >= WINDOW_SECONDS:
                _LAST_SWEEP_MONOTONIC = monotonic_now
                try:
                    db.query(LoginRateLimitAttempt).filter(
                        LoginRateLimitAttempt.created_at < cutoff
                    ).delete(synchronize_session=False)
                    db.commit()
                except SQLAlchemyError:
                    db.rollback()


def _cookie_secure(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    if request.headers.get("x-forwarded-proto", "").lower() == "https":
        return True
    return os.environ.get("API_PUBLIC_BASE_URL", "").startswith("https://")


def _set_auth_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        AUTH_COOKIE_NAME,
        token,
        max_age=ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        path="/",
        httponly=True,
        secure=_cookie_secure(request),
        samesite="lax",
    )


def _set_refresh_cookie(response: Response, request: Request, token: str) -> None:
    # Path khusus /api/v1/auth: cookie hanya terkirim ke endpoint auth
    # (refresh/logout/me), tidak ke seluruh aplikasi.
    response.set_cookie(
        REFRESH_COOKIE_NAME,
        token,
        max_age=REFRESH_TOKEN_EXPIRE_DAYS * 86400,
        path="/api/v1/auth",
        httponly=True,
        secure=_cookie_secure(request),
        samesite="lax",
    )


def _clear_auth_cookie(response: Response) -> None:
    response.delete_cookie(AUTH_COOKIE_NAME, path="/")
    response.delete_cookie(REFRESH_COOKIE_NAME, path="/api/v1/auth")


def _revoke_user_refresh_sessions(db: Session, user_id: str) -> None:
    """Cabut semua sesi refresh akun (tanpa commit; pemanggil yang commit)."""
    now = utc_now()
    db.query(RefreshSession).filter(
        RefreshSession.user_id == user_id,
        RefreshSession.revoked_at.is_(None),
    ).update(
        {"revoked_at": now, "revoked_reason": "revoked"},
        synchronize_session=False,
    )


def _issue_session(
    db: Session, request: Request, response: Response, user: User
) -> str:
    """Terbitkan pasangan akses (15 mnt) + refresh (30 hari) untuk satu
    perangkat, simpan hash refresh di DB, dan set kedua cookie.
    Mengembalikan token akses. Baris sesi kedaluwarsa milik akun ini
    dibersihkan oportunistik."""
    now = utc_now()
    db.query(RefreshSession).filter(
        RefreshSession.user_id == user.id,
        RefreshSession.expires_at < now,
    ).delete(synchronize_session=False)
    refresh_token = generate_refresh_token()
    db.add(
        RefreshSession(
            user_id=user.id,
            token_hash=hash_refresh_token(refresh_token),
            token_version=user.token_version,
            user_agent=(request.headers.get("user-agent", "") or "")[:255],
            ip=_get_client_ip(request)[:45],
            created_at=now,
            expires_at=now + timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS),
        )
    )
    access_token = create_access_token(
        {"sub": user.id, "sv": user.token_version}
    )
    db.commit()
    _set_auth_cookie(response, request, access_token)
    _set_refresh_cookie(response, request, refresh_token)
    return access_token


def _refresh_unauthorized(response: Response) -> HTTPException:
    _clear_auth_cookie(response)
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Sesi telah berakhir atau dicabut. Silakan login ulang.",
        headers={"WWW-Authenticate": "Bearer"},
    )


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


def _login_account_key(identifier: str, user_id: str | None) -> str:
    """Kunci rate-limit per akun yang tahan variasi format identifier.

    Bila akun ditemukan, bucket memakai ID akun sehingga semua format
    email/nomor HP untuk akun yang sama berbagi satu counter.
    """
    if user_id:
        return f"login_user:{user_id}"
    if "@" in identifier:
        return f"login_id:{identifier}"
    normalized = _normalize_phone(identifier)
    digits = re.sub(r"\D", "", identifier)
    return f"login_id:{normalized or digits or identifier}"


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=12, max_length=128)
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
    # Hanya diisi respons /auth/me untuk klien berbasis cookie;
    # token akses ephemeral (memori), bukan kredensial persisten.
    access_token: str | None = None

    class Config:
        from_attributes = True


class MessageResponse(BaseModel):
    message: str


class ChangePasswordResponse(MessageResponse):
    access_token: str
    token_type: str = "bearer"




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
    request: Request,
    response: Response,
    data: RegisterRequest,
    db: Session = Depends(get_db),
):
    _enforce_rate_limit(f"register:{_get_client_ip(request)}", db)
    # Cek email sudah terdaftar
    existing = (
        db.query(User).filter(User.email == data.email.lower()).first()
    )
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email atau nomor HP sudah terdaftar. Silakan login.",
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
                detail="Email atau nomor HP sudah terdaftar. Silakan login.",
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
    token = _issue_session(db, request, response, user)
    return TokenResponse(access_token=token, user=build_user_info(db, user))


@router.post("/login", response_model=TokenResponse)
def login(
    request: Request,
    response: Response,
    form: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
):
    client_ip = _get_client_ip(request)
    identifier = form.username.lower().strip()
    user_agent = request.headers.get("user-agent", "-")
    _enforce_rate_limit(f"login_ip:{client_ip}", db)

    if "@" in identifier:
        user = db.query(User).filter(User.email == identifier).first()
    else:
        phone_cands = _phone_lookup_candidates(identifier)
        if phone_cands:
            user = db.query(User).filter(User.phone.in_(phone_cands)).first()
        else:
            user = db.query(User).filter(User.email == identifier).first()

    # Counter per akun (ID bila ditemukan, identifier ternormalisasi bila
    # tidak) sehingga variasi format nomor HP/email tidak melewati batas.
    _enforce_rate_limit(
        _login_account_key(identifier, str(user.id) if user else None), db
    )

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

    token = _issue_session(db, request, response, user)
    return TokenResponse(access_token=token, user=build_user_info(db, user))


# Jendela grace rotasi: refresh kedua dari tab lain yang masih memegang
# token lama sesaat setelah rotasi tidak dianggap pencurian.
ROTATION_GRACE_SECONDS = 10


@router.post("/refresh", response_model=TokenResponse)
def refresh(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    """Tukar refresh cookie menjadi pasangan token baru (rotasi).

    Token lama dicabut setiap rotasi. Pemakaian ulang token yang sudah
    dicabut di luar jendela grace dianggap reuse oleh pencuri: seluruh
    sesi refresh akun dicabut paksa.
    """
    raw_token = request.cookies.get(REFRESH_COOKIE_NAME)
    if not raw_token:
        raise _refresh_unauthorized(response)

    now = utc_now()
    session = (
        db.query(RefreshSession)
        .filter(RefreshSession.token_hash == hash_refresh_token(raw_token))
        .first()
    )
    if session is None:
        raise _refresh_unauthorized(response)

    if session.revoked_at is not None:
        # Grace hanya untuk baris yang dicabut karena rotasi normal
        # sesaat lalu (tab lain yang balapan). Pencabutan keamanan
        # (revoked/logout/version_bump) tidak pernah lolos grace.
        grace = session.revoked_reason == "rotated" and (
            now - session.revoked_at
            <= timedelta(seconds=ROTATION_GRACE_SECONDS)
        )
        if not grace:
            logger.warning(
                "AUTH_REFRESH_REUSE user_id=%s ip=%s",
                session.user_id,
                _get_client_ip(request),
            )
            _revoke_user_refresh_sessions(db, session.user_id)
            db.commit()
            raise _refresh_unauthorized(response)
        # Tab lain yang balapan rotasi: terbitkan pasangan baru dari
        # sesi yang sama tanpa mencabut akun.
    elif session.expires_at <= now:
        raise _refresh_unauthorized(response)

    user = db.get(User, session.user_id)
    if user is None or not user.is_active:
        raise _refresh_unauthorized(response)
    if session.token_version != user.token_version:
        # logout-all / ganti password sudah menaikkan versi akun.
        session.revoked_at = now
        session.revoked_reason = "version_bump"
        db.commit()
        raise _refresh_unauthorized(response)

    if session.revoked_at is None:
        session.revoked_at = now
        session.revoked_reason = "rotated"
        session.last_used_at = now
    token = _issue_session(db, request, response, user)
    return TokenResponse(access_token=token, user=build_user_info(db, user))


@router.post("/logout", response_model=MessageResponse)
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    """Keluar dari perangkat ini saja: sesi refresh perangkat dicabut,
    perangkat lain tidak terpengaruh."""
    raw_token = request.cookies.get(REFRESH_COOKIE_NAME)
    if raw_token:
        session = (
            db.query(RefreshSession)
            .filter(RefreshSession.token_hash == hash_refresh_token(raw_token))
            .first()
        )
        if session is not None and session.revoked_at is None:
            session.revoked_at = utc_now()
            session.revoked_reason = "logout"
            db.commit()
    _clear_auth_cookie(response)
    return MessageResponse(message="Sesi perangkat ini berhasil dikeluarkan.")


@router.post("/logout-all", response_model=MessageResponse)
def logout_all(
    response: Response,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Cabut seluruh sesi web dengan menaikkan versi token akun."""
    current_user.token_version += 1
    _revoke_user_refresh_sessions(db, current_user.id)
    db.commit()
    _clear_auth_cookie(response)
    return MessageResponse(
        message="Semua sesi akun berhasil dikeluarkan. Silakan login kembali."
    )


@router.get("/me", response_model=UserInfo)
def me(
    request: Request,
    response: Response,
    auth: tuple[User, str, bool] = Depends(get_current_user_token),
    db: Session = Depends(get_db),
):
    current_user, _presented_token, via_cookie = auth
    info = build_user_info(db, current_user)
    fresh_token = create_access_token(
        {"sub": current_user.id, "sv": current_user.token_version}
    )
    info.access_token = fresh_token
    if not request.cookies.get(REFRESH_COOKIE_NAME):
        # Pengguna yang login sebelum B9 belum punya sesi refresh;
        # terbitkan sekarang (token akses lama masih berlaku) agar
        # sesi berumur panjang bisa dicabut per perangkat.
        info.access_token = _issue_session(db, request, response, current_user)
    elif not via_cookie:
        # Migrasi klien lama berbasis Bearer/localStorage ke cookie.
        _set_auth_cookie(response, request, fresh_token)
    return info


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=12, max_length=128)


@router.post("/change-password", response_model=ChangePasswordResponse)
def change_password(
    data: ChangePasswordRequest,
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Ubah password akun yang sedang login (admin maupun user).

    Menaikkan token_version sehingga seluruh token lama (termasuk yang
    mungkin bocor) langsung dicabut; sesi saat ini menerima token baru.
    """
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
    current_user.token_version += 1
    _revoke_user_refresh_sessions(db, current_user.id)
    db.commit()
    fresh_token = _issue_session(db, request, response, current_user)
    return ChangePasswordResponse(
        message="Password berhasil diperbarui.",
        access_token=fresh_token,
    )
