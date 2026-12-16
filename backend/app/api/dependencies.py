"""Dependensi FastAPI untuk autentikasi JWT."""

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.models.database import get_db
from app.models.user import User
from app.services.auth_service import decode_access_token

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login", auto_error=False)

AUTH_COOKIE_NAME = "omai_token"
REFRESH_COOKIE_NAME = "omai_refresh"


def _credentials_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Token tidak valid atau kedaluwarsa. Silakan login ulang.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _authenticate(token: str, db: Session) -> User:
    payload = decode_access_token(token)
    if payload is None:
        raise _credentials_error()

    user_id: str | None = payload.get("sub")
    if not user_id:
        raise _credentials_error()

    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise _credentials_error()

    if user.role != "admin":
        from app.services.purge_service import (
            delete_unpaid_user_account,
            is_unpaid_signup_expired,
        )
        if is_unpaid_signup_expired(db, user):
            delete_unpaid_user_account(db, user)
            raise _credentials_error()

    # Token lama tanpa klaim sv dianggap memiliki versi awal 0.
    token_version = payload.get("sv", 0)
    if not isinstance(token_version, int) or token_version != user.token_version:
        raise _credentials_error()

    return user


def get_current_user_token(
    request: Request,
    token: str | None = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> tuple[User, str, bool]:
    """Verifikasi Bearer bila ada, selain itu cookie HttpOnly.

    Mengembalikan (user, token, via_cookie) agar /auth/me dapat
    menerbitkan cookie bagi klien lama yang masih memakai Bearer.
    """
    cookie_token = request.cookies.get(AUTH_COOKIE_NAME)
    if token:
        # Bearer yang disajikan bersifat otoritatif: token tidak valid
        # harus ditolak walau cookie kebetulan ikut terkirim.
        user = _authenticate(token, db)
        return user, token, False
    if cookie_token:
        user = _authenticate(cookie_token, db)
        return user, cookie_token, True
    raise _credentials_error()


def get_current_user(
    auth: tuple[User, str, bool] = Depends(get_current_user_token),
) -> User:
    return auth[0]
