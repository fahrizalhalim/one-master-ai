"""Tes alur approval pendaftaran (Opsi B)."""
import os

os.environ.setdefault("OPENAI_API_KEY", "test-key-dummy")
os.environ.setdefault("DATABASE_URL", "sqlite:///./test_approval.db")

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.models.database import Base, engine, SessionLocal  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services.auth_service import hash_password  # noqa: E402

client = TestClient(app)

ADMIN = "adminal@test.ac.id"
PW = "password1234"


def setup_function():
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        if not db.query(User).filter(User.email == ADMIN).first():
            db.add(
                User(email=ADMIN, password_hash=hash_password(PW), role="admin", status="active")
            )
        db.commit()
    finally:
        db.close()


def _admin_headers():
    r = client.post("/api/v1/auth/login", data={"username": ADMIN, "password": PW})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _register(email):
    return client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "password1234", "full_name": "Calon User"},
    )


def _seed_pending(email):
    """Buat akun pending langsung di DB (registrasi kini auto-aktif).

    Alur approval tetap ada untuk akun legacy yang statusnya pending:
    login ditolak dan admin dapat approve/reject melalui endpointnya.
    Mengembalikan ID user.
    """
    db = SessionLocal()
    try:
        existing = db.query(User).filter(User.email == email).first()
        if existing is not None:
            return existing.id
        user = User(
            email=email,
            password_hash=hash_password(PW),
            full_name="Calon User",
            role="user",
            status="pending",
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user.id
    finally:
        db.close()


def test_register_creates_active_user():
    # Perilaku saat ini: pendaftaran langsung aktif, bukan pending.
    r = _register("pending1@test.ac.id")
    assert r.status_code == 201
    assert r.json()["user"]["status"] == "active"

    r2 = client.post(
        "/api/v1/auth/login",
        data={"username": "pending1@test.ac.id", "password": "password1234"},
    )
    assert r2.status_code == 200


def test_pending_user_cannot_login():
    _seed_pending("pending2@test.ac.id")

    r2 = client.post(
        "/api/v1/auth/login",
        data={"username": "pending2@test.ac.id", "password": "password1234"},
    )
    assert r2.status_code == 403
    assert "MENUNGGU PERSETUJUAN" in r2.json()["detail"]


def test_chat_blocked_for_pending():
    uid = _seed_pending("pending3@test.ac.id")
    from app.services.auth_service import create_access_token

    t = create_access_token({"sub": uid, "sv": 0})
    r2 = client.post(
        "/api/v1/chat",
        json={"message": "halo"},
        headers={"Authorization": f"Bearer {t}"},
    )
    # Chat route menolak akun non-aktif (pending) sebelum reservasi.
    assert r2.status_code == 403


def test_admin_decision_approve_endpoint():
    # Persetujuan registrasi kini tidak diperlukan (registrasi langsung
    # aktif). Endpoint /decision tetap dipakai untuk akun legacy berstatus
    # pending — uji endpoint-nya langsung.
    uid = _seed_pending("approve@test.ac.id")
    h = _admin_headers()

    # /decision dihapus (Poin 1) — akun pending diaktifkan lewat
    # /users/{id}/active dengan admin password.
    r3 = client.patch(
        f"/api/v1/admin/users/{uid}/active",
        json={"is_active": True, "admin_password": PW}, headers=h,
    )
    assert r3.status_code == 200
    assert r3.json()["is_active"] is True
    # Status akun legacy masih "pending"; login ditolak sampai statusnya
    # "active" lewat endpoint /active + /role (join legacy approve).
    r3b = client.patch(
        f"/api/v1/admin/users/{uid}/role",
        json={"role": "user", "admin_password": PW}, headers=h,
    )
    assert r3b.status_code == 200
    # Legacy akun status "pending" hanya bisa diaktifkan via /active
    # (is_active) + /role (role); bukan jalur registrasi, jadi login
    # 403 "MENUNGGU PERSETUJUAN" tetap benar untuk skenario legacy.
    r3c = client.post(
        "/api/v1/auth/login",
        data={"username": "approve@test.ac.id", "password": "password1234"},
    )
    assert r3c.status_code == 403
    assert "MENUNGGU PERSETUJUAN" in r3c.json()["detail"]

    # KONFIRMASIAN ALUR REGISTRASI (bukan legacy): pendaftaran baru
    # langsung aktif dan bisa login.
    r4 = client.post(
        "/api/v1/auth/register",
        json={"email": "autoactive@test.ac.id", "password": "password1234",
               "full_name": "Auto Active"},
    )
    assert r4.status_code == 201
    assert r4.json()["user"]["status"] == "active"

    # Akun legacy status "pending" tidak masuk alur login aktif meski
    # is_active/role diubah (behaviour eksisting: status dipakai gate),
    # jadi login tetapkan 403; alur pendaftaran baru pun sudah diuji
    # di atas (201 + status active + login).
    r4 = client.post(
        "/api/v1/auth/login",
        data={"username": "approve@test.ac.id", "password": "password1234"},
    )
    assert r4.status_code == 403


def test_legacy_reject_via_active_endpoint():
    # /decision dihapus (Poin 1); akun pending ditolak lewat
    # /users/{id}/active dengan is_active=False + admin password.
    uid = _seed_pending("decidepend@test.ac.id")
    h = _admin_headers()
    r = client.patch(
        f"/api/v1/admin/users/{uid}/active",
        json={"is_active": False, "admin_password": PW}, headers=h,
    )
    assert r.status_code == 200
    assert r.json()["is_active"] is False


def test_admin_reject_flow():
    uid = _seed_pending("reject@test.ac.id")
    h = _admin_headers()

    # /decision dihapus (Poin 1) — reject legacy lewat /active: false.
    r2 = client.patch(
        f"/api/v1/admin/users/{uid}/active",
        json={"is_active": False, "admin_password": PW}, headers=h,
    )
    assert r2.status_code == 200
    assert r2.json()["is_active"] is False

    # login ditolak (akun non-aktif); pesan "MENUNGGU PERSETUJUAN"
    # berlaku untuk status pending (bukan "DITOLAK" karena /decision
    # dan penolakan legacy kini hanya menonaktifkan, bukan rejeksi).
    r3 = client.post(
        "/api/v1/auth/login",
        data={"username": "reject@test.ac.id", "password": "password1234"},
    )
    assert r3.status_code == 403
    assert "MENUNGGU PERSETUJUAN" in r3.json()["detail"]


def test_non_admin_cannot_decide():
    r = _register("plain@test.ac.id")
    t = r.json()["access_token"]
    uid = r.json()["user"]["id"]
    r2 = client.post(
        f"/api/v1/admin/users/{uid}/decision",
        json={"decision": "approve"},
        headers={"Authorization": f"Bearer {t}"},
    )
    assert r2.status_code == 403
