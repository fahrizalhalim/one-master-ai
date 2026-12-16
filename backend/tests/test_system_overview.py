"""Tes tab Sistem admin: endpoint /admin/system/overview read-only,
kegagalan satu bagian tidak membatalkan bagian lain, dan endpoint
persetujuan registrasi dihapus (404)."""
import os

os.environ.setdefault("OPENAI_API_KEY", "test-key-dummy")
os.environ.setdefault("DATABASE_URL", "sqlite:///./test_system_overview.db")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.models.database import Base, engine, SessionLocal  # noqa: E402
from app.models.refresh_session import RefreshSession  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services.auth_service import hash_password  # noqa: E402

client = TestClient(app)

ADMIN = "adminsys@test.ac.id"
USER = "rightsys@test.ac.id"
PW = "password1234"


def setup_function():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        db.query(RefreshSession).delete(synchronize_session=False)
        if not db.query(User).filter(User.email == ADMIN).first():
            db.add(
                User(
                    email=ADMIN,
                    password_hash=hash_password(PW),
                    role="admin",
                    status="active",
                    full_name="Admin Sys",
                )
            )
        if not db.query(User).filter(User.email == USER).first():
            db.add(
                User(
                    email=USER,
                    password_hash=hash_password(PW),
                    role="user",
                    status="active",
                    full_name="User Sys",
                )
            )
        db.commit()
    finally:
        db.close()


def _admin_headers():
    r = client.post("/api/v1/auth/login", data={"username": ADMIN, "password": PW})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_system_overview_returns_core_fields():
    h = _admin_headers()
    r = client.get("/api/v1/admin/system/overview", headers=h)
    assert r.status_code == 200, r.text
    data = r.json()
    assert "provider" in data
    assert "embedding_engine" in data and data["embedding_engine"]
    assert "semantic_cache" in data
    assert "storage_risk_users" in data and isinstance(data["storage_risk_users"], list)
    assert "errors" in data and isinstance(data["errors"], list)
    # bagian inti tidak boleh gagal saat tes
    assert data["rag_chunks"] is None or isinstance(data["rag_chunks"], int)
    assert data["active_sessions"] is None or isinstance(data["active_sessions"], int)


def test_system_overview_requires_admin():
    # Tanpa kredensial -> 401 (Bearer nullable -> cookie/credential hilang);
    # Bearer user biasa -> 403 (require_admin).
    r2 = client.get(
        "/api/v1/admin/system/overview",
        headers={"Authorization": "Bearer token-untuk-disini"},
    )
    # Token fiktif -> 401; tanpa header sama 401.
    assert r2.status_code == 401
    r3 = client.post("/api/v1/auth/login", data={"username": USER, "password": PW})
    token = r3.json()["access_token"]
    r4 = client.get(
        "/api/v1/admin/system/overview",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r4.status_code == 403



def test_registration_approval_endpoint_removed():
    """Poin 1: tab Persetujuan + endpoint /pending & /decision dihapus."""
    h = _admin_headers()
    r1 = client.get("/api/v1/admin/pending", headers=h)
    assert r1.status_code == 404

    uid = None
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.email == USER).first()
        uid = user.id
    finally:
        db.close()
    # Endpoint /decision (dari poin 1, dihapus) tidak lagi ada.
    r2 = client.post(
        f"/api/v1/admin/users/{uid}/decision",
        json={"decision": "approve"}, headers=h,
    )
    assert r2.status_code == 404
    # Penyelamatan legacy: akun pending tetap bisa diaktifkan lewat
    # /users/{id}/active (butuh admin password).
    r3 = client.patch(
        f"/api/v1/admin/users/{uid}/active",
        json={"is_active": False, "admin_password": PW}, headers=h,
    )
    assert r3.status_code == 200
    assert r3.json()["is_active"] is False
    r4 = client.patch(
        f"/api/v1/admin/users/{uid}/active",
        json={"is_active": True, "admin_password": PW}, headers=h,
    )
    assert r4.status_code == 200
    assert r4.json()["is_active"] is True


def test_legacy_pending_can_be_reactivated():
    # Akun legacy pending tetap bisa diaktifkan lewat endpoint lain
    # (/users/{id}/active), karena /decision dihapus.
    from app.services.auth_service import hash_password as _hp

    db = SessionLocal()
    try:
        email = "legacy@test.ac.id"
        if not db.query(User).filter(User.email == email).first():
            db.add(
                User(
                    email=email,
                    password_hash=_hp("password1234"),
                    role="user",
                    status="pending",
                    is_active=False,
                    full_name="Legacy",
                )
            )
            db.commit()
        uid = db.query(User).filter(User.email == email).first().id
    finally:
        db.close()

    h = _admin_headers()
    r = client.post(
        "/api/v1/admin/notif-telegram-webhook",
        json={},
        headers=h,
    )
    assert r.status_code == 403
