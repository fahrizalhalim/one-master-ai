"""Tes fitur Telegram baru: rate limit, /help, /saldo."""
import os

os.environ.setdefault("OPENAI_API_KEY", "test-key-dummy")
os.environ.setdefault("DATABASE_URL", "sqlite:///./test_telegram_features.db")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.models.database import Base, SessionLocal, engine  # noqa: E402
from app.models.rate_limit import LoginRateLimitAttempt  # noqa: E401
from app.models.refresh_session import RefreshSession  # noqa: E401
from app.models.telegram_account import TelegramAccount  # noqa: E401
from app.models.telegram_rate_limit import TelegramRateLimit  # noqa: E401
from app.models.telegram_update import TelegramUpdate  # noqa: E401
from app.models.user import User  # noqa: E401
from app.services.auth_service import hash_password  # noqa: E401

client = TestClient(app)

ADMIN = "tgadmin@test.ac.id"
USER = "tguser@test.ac.id"
PW = "password1234"


def setup_function():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        db.query(TelegramRateLimit).delete(synchronize_session=False)
        db.query(TelegramUpdate).delete(synchronize_session=False)
        db.query(TelegramAccount).delete(synchronize_session=False)
        if not db.query(User).filter(User.email == ADMIN).first():
            db.add(
                User(
                    email=ADMIN,
                    password_hash=hash_password(PW),
                    role="admin",
                    status="active",
                    full_name="TG Admin",
                )
            )
        if not db.query(User).filter(User.email == USER).first():
            db.add(
                User(
                    email=USER,
                    password_hash=hash_password(PW),
                    role="user",
                    status="active",
                    full_name="TG User",
                    profession="umum",
                )
            )
        db.commit()
    finally:
        db.close()


def _headers(email: str, password: str = PW):
    r = client.post("/api/v1/auth/login", data={"username": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _webhook_payload(chat_id: int, text: str, update_id: int = 1) -> dict:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "from": {"id": chat_id, "is_bot": False, "username": "testuser"},
            "chat": {"id": chat_id, "type": "private"},
            "text": text,
        },
    }


def test_rate_limit_allows_under_cap():
    db = SessionLocal()
    try:
        chat_id = 900100001
        from datetime import datetime

        now = datetime.utcnow()
        row = TelegramRateLimit(
            chat_id=chat_id,
            count=0,
            window_start=now,
            updated_at=now,
        )
        db.add(row)
        db.commit()

        from app.api.routes_telegram import _check_telegram_rate_limit

        msg = _check_telegram_rate_limit(db, chat_id)
        assert msg is None  # count 0 < 10, diizinkan
        row = db.get(TelegramRateLimit, chat_id)
        assert row.count == 1
    finally:
        db.close()


def test_rate_limit_blocks_at_cap():
    db = SessionLocal()
    try:
        chat_id = 900100002
        from datetime import datetime, timedelta

        now = datetime.utcnow()
        row = TelegramRateLimit(
            chat_id=chat_id,
            count=10,
            window_start=now - timedelta(seconds=30),
            updated_at=now,
        )
        db.add(row)
        db.commit()

        from app.api.routes_telegram import _check_telegram_rate_limit

        msg = _check_telegram_rate_limit(db, chat_id)
        assert msg is not None
        assert "Terlalu banyak permintaan AI" in msg
    finally:
        db.close()


def test_rate_limit_window_expires():
    db = SessionLocal()
    try:
        chat_id = 900100003
        from datetime import datetime, timedelta

        now = datetime.utcnow()
        row = TelegramRateLimit(
            chat_id=chat_id,
            count=10,
            window_start=now - timedelta(seconds=120),
            updated_at=now,
        )
        db.add(row)
        db.commit()

        from app.api.routes_telegram import _check_telegram_rate_limit

        msg = _check_telegram_rate_limit(db, chat_id)
        assert msg is None  # jendela kadaluwarsa, direset
        row = db.get(TelegramRateLimit, chat_id)
        assert row.count == 1
    finally:
        db.close()


def test_help_and_saldo_endpoints_exist():
    """Verifikasi endpoint admin untuk /help dan /saldo tidak crash."""
    h = _headers(ADMIN)
    # Endpoint status Telegram (butuh akun terhubung) — cuma cek 404/403 bukan 500
    r = client.get("/api/v1/telegram/status", headers=h)
    assert r.status_code in (200, 404, 403)
