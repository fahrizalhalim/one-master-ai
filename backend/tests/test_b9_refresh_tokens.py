"""Tes B9: token akses pendek + refresh token per perangkat (rotasi).

Mencakup: cookie refresh saat login, umur akses ±15 menit, rotasi saat
refresh, grace window tab bersamaan, reuse token lama di luar grace
mencabut semua sesi, logout per perangkat, logout-all, ganti password,
penerbitan refresh dari /auth/me untuk sesi lama, dan refresh kedaluwarsa.
"""
import base64
import json
import time

from fastapi.testclient import TestClient

from app.main import app  # noqa: E402
from app.models.database import Base, SessionLocal, engine  # noqa: E402
from app.models.refresh_session import RefreshSession  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services.auth_service import hash_password  # noqa: E402

EMAIL = "b9@test.ac.id"
PW = "password1234"


def setup_function():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        if not db.query(User).filter(User.email == EMAIL).first():
            db.add(
                User(
                    email=EMAIL,
                    password_hash=hash_password(PW),
                    role="user",
                    status="active",
                    full_name="B9 Tester",
                )
            )
            db.commit()
    finally:
        db.close()


def _fresh_client() -> TestClient:
    return TestClient(app)


def _login(client: TestClient) -> str:
    res = client.post("/api/v1/auth/login", data={"username": EMAIL, "password": PW})
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


def _set_refresh_cookie(client: TestClient, value: str) -> None:
    client.cookies.delete("omai_refresh")
    client.cookies.set("omai_refresh", value)


def _jwt_payload(token: str) -> dict:
    segment = token.split(".")[1]
    segment += "=" * (-len(segment) % 4)
    return json.loads(base64.urlsafe_b64decode(segment))


def _mutate_sessions(field: str, value) -> None:
    db = SessionLocal()
    try:
        rows = (
            db.query(RefreshSession)
            .filter(RefreshSession.user_id.is_not(None))
            .all()
        )
        user = db.query(User).filter(User.email == EMAIL).first()
        for row in rows:
            if row.user_id == user.id:
                setattr(row, field, value)
        db.commit()
    finally:
        db.close()


def test_login_sets_refresh_cookie_and_short_access_lifetime():
    client = _fresh_client()
    token = _login(client)

    payload = _jwt_payload(token)
    remaining = payload["exp"] - int(time.time())
    assert 0 < remaining <= 15 * 60 + 30

    refresh_value = client.cookies.get("omai_refresh")
    assert refresh_value


def test_refresh_rotates_token():
    client = _fresh_client()
    _login(client)
    old_refresh = client.cookies.get("omai_refresh")

    res = client.post("/api/v1/auth/refresh")
    assert res.status_code == 200, res.text
    new_access = res.json()["access_token"]
    new_refresh = client.cookies.get("omai_refresh")
    assert new_refresh and new_refresh != old_refresh

    me = client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {new_access}"}
    )
    assert me.status_code == 200


def test_refresh_grace_window_allows_concurrent_tab():
    client = _fresh_client()
    _login(client)
    old_refresh = client.cookies.get("omai_refresh")

    assert client.post("/api/v1/auth/refresh").status_code == 200
    # Tab lain yang masih memegang token lama sesaat setelah rotasi
    # diterbitkan pasangan baru, bukan dianggap pencurian.
    _set_refresh_cookie(client, old_refresh)
    res = client.post("/api/v1/auth/refresh")
    assert res.status_code == 200, res.text


def test_refresh_reuse_after_grace_revokes_all_sessions():
    client = _fresh_client()
    _login(client)
    old_refresh = client.cookies.get("omai_refresh")
    assert client.post("/api/v1/auth/refresh").status_code == 200
    newest_refresh = client.cookies.get("omai_refresh")

    # Mundurkan waktu pencabutan token lama di luar grace 10 detik.
    from datetime import datetime, timedelta, timezone

    past = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
        seconds=120
    )
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.email == EMAIL).first()
        db.query(RefreshSession).filter(
            RefreshSession.user_id == user.id,
            RefreshSession.revoked_at.is_not(None),
        ).update({"revoked_at": past}, synchronize_session=False)
        db.commit()
    finally:
        db.close()

    _set_refresh_cookie(client, old_refresh)
    res = client.post("/api/v1/auth/refresh")
    assert res.status_code == 401

    # Reuse terdeteksi: sesi terbaru pun ikut dicabut.
    _set_refresh_cookie(client, newest_refresh)
    res2 = client.post("/api/v1/auth/refresh")
    assert res2.status_code == 401


def test_logout_revokes_only_current_device():
    client1 = _fresh_client()
    client2 = _fresh_client()
    _login(client1)
    _login(client2)

    assert client1.post("/api/v1/auth/logout").status_code == 200
    assert client1.post("/api/v1/auth/refresh").status_code == 401
    # Perangkat lain tidak terpengaruh.
    assert client2.post("/api/v1/auth/refresh").status_code == 200


def test_logout_all_kills_refresh_sessions():
    client = _fresh_client()
    token = _login(client)
    refresh_value = client.cookies.get("omai_refresh")

    res = client.post(
        "/api/v1/auth/logout-all",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.status_code == 200

    _set_refresh_cookie(client, refresh_value)
    assert client.post("/api/v1/auth/refresh").status_code == 401


def test_change_password_keeps_current_device_only():
    client1 = _fresh_client()
    client2 = _fresh_client()
    token1 = _login(client1)
    _login(client2)

    res = client1.post(
        "/api/v1/auth/change-password",
        json={
            "current_password": PW,
            "new_password": "password-baru-1234",
        },
        headers={"Authorization": f"Bearer {token1}"},
    )
    assert res.status_code == 200, res.text

    # Perangkat yang ganti password menerima sesi refresh baru...
    assert client1.post("/api/v1/auth/refresh").status_code == 200
    # ...perangkat lain dicabut.
    assert client2.post("/api/v1/auth/refresh").status_code == 401

    # Kembalikan password agar test lain (satu DB bersama) tetap bisa login.
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.email == EMAIL).first()
        user.password_hash = hash_password(PW)
        user.token_version = 0
        db.commit()
    finally:
        db.close()


def test_me_issues_refresh_cookie_when_absent():
    client = _fresh_client()
    token = _login(client)
    client.cookies.delete("omai_refresh")
    assert client.cookies.get("omai_refresh") is None

    res = client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
    )
    assert res.status_code == 200
    assert client.cookies.get("omai_refresh")


def test_refresh_without_cookie_is_401():
    client = _fresh_client()
    assert client.post("/api/v1/auth/refresh").status_code == 401


def test_expired_refresh_is_401():
    client = _fresh_client()
    _login(client)

    from datetime import datetime, timedelta, timezone

    past = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1)
    _mutate_sessions("expires_at", past)

    assert client.post("/api/v1/auth/refresh").status_code == 401
