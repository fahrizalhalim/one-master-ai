"""
Pengaman global: seluruh pytest wajib menggunakan SQLite sementara.
Jangan pernah menggunakan DATABASE_URL dari Docker Compose/produksi.
"""
import os
import tempfile
from pathlib import Path

import pytest

_TEST_DIR = Path(tempfile.mkdtemp(prefix="one-master-ai-pytest-"))
_TEST_DB = _TEST_DIR / "pytest.db"

# Paksa override, bukan setdefault.
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB}"
os.environ["DOC_STORAGE"] = str(_TEST_DIR / "storage")
os.environ.setdefault("OPENAI_API_KEY", "test-key-dummy")
os.environ.setdefault("JWT_SECRET_KEY", "pytest-ephemeral-secret-key-0123456789")

if not os.environ["DATABASE_URL"].startswith("sqlite:///"):
    raise RuntimeError(
        "BAHAYA: pytest dibatalkan karena DATABASE_URL bukan SQLite."
    )


@pytest.fixture(autouse=True)
def _reset_rate_limit_attempts():
    """Bersihkan percobaan rate-limit sebelum tiap test (B7).

    Limiter kini persisten di DB sehingga percobaan dari test sebelumnya
    (IP TestClient yang sama) tidak mencemari test berikutnya dengan 429.
    """
    try:
        from app.models.database import SessionLocal
        from app.models.rate_limit import LoginRateLimitAttempt

        db = SessionLocal()
        try:
            db.query(LoginRateLimitAttempt).delete(synchronize_session=False)
            db.commit()
        finally:
            db.close()
    except Exception:
        pass
    yield


@pytest.fixture(autouse=True)
def _storage_policy_for_route_tests(monkeypatch):
    """Izinkan upload pada status no_topup khusus di modul route/service.

    Kebijakan storage itu sendiri diuji langsung di test_storage_service
    terhadap fungsi asli. Test route/service di bawah menguji mekanika
    upload/workspace yang mendahului kebijakan top-up, jadi status
    no_topup diperlakukan sebagai aktif-tanpa-kuota di sini; status lain
    (upload_locked, purge_due, grace, dst.) tetap dari fungsi asli.
    """
    import app.api.routes_files as routes_files
    import app.api.routes_telegram as routes_telegram
    import app.services.telegram_workspace_service as telegram_workspace_service

    def wrap(original):
        def patched(db, user, now=None):
            result = original(db, user, now=now)
            if result.get("status") == "no_topup":
                result = {
                    **result,
                    "status": "active",
                    "upload_allowed": True,
                    "quota_bytes": None,
                    "quota_mb": None,
                }
            return result

        return patched

    monkeypatch.setattr(
        routes_files, "get_storage_policy", wrap(routes_files.get_storage_policy)
    )
    monkeypatch.setattr(
        routes_telegram,
        "get_storage_policy",
        wrap(routes_telegram.get_storage_policy),
    )
    monkeypatch.setattr(
        telegram_workspace_service,
        "get_storage_policy",
        wrap(telegram_workspace_service.get_storage_policy),
    )
    yield
