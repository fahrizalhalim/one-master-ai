"""B10: CORS dipersempit eksplisit; GET / tidak mengekspos versi.

/api/v1/topup/packages tetap PUBLIK secara desain: katalog harga untuk
halaman landing (frontend memanggil tanpa token saat tamu). isinya data
pemasaran (nama/harga/kuota/keterisian slot), bukan data sensitif akun.
"""
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_root_hides_version():
    r = client.get("/")
    assert r.status_code == 200
    body = r.json()
    assert "version" not in body
    assert body["status"] == "running"


def test_cors_rejects_unknown_origin():
    r = client.options(
        "/health",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert r.headers.get("access-control-allow-origin") != "https://evil.example.com"
    assert "*" not in (r.headers.get("access-control-allow-origin") or "")


def test_cors_allows_production_origin():
    r = client.options(
        "/health",
        headers={
            "Origin": "https://gamalama-mht.my.id",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization, content-type",
        },
    )
    assert r.headers.get("access-control-allow-origin") == "https://gamalama-mht.my.id"
    allow_methods = (r.headers.get("access-control-allow-methods") or "").upper()
    assert "*" not in allow_methods
    assert "POST" in allow_methods


def test_cors_disallowed_header():
    r = client.options(
        "/health",
        headers={
            "Origin": "https://gamalama-mht.my.id",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "x-secret-header",
        },
    )
    # Header tak dikenal → preflight ditolak / tidak di-allow.
    assert "x-secret-header" not in (r.headers.get("access-control-allow-headers") or "").lower()
