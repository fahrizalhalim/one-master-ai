"""Tes kesiapan keamanan: webhook signature & higiene rotasi secret."""

import hashlib
import hmac
import json

from app.services import security_readiness_service as sec
from app.services.billing_automation_service import verify_payment_webhook_signature


def test_payment_webhook_hmac_verification(monkeypatch):
    monkeypatch.setenv("PAYMENT_WEBHOOK_SECRET", "super-secret-payment-value-123")
    monkeypatch.delenv("MIDTRANS_SERVER_KEY", raising=False)
    monkeypatch.delenv("TRIPAY_PRIVATE_KEY", raising=False)
    monkeypatch.delenv("XENDIT_CALLBACK_TOKEN", raising=False)
    body = json.dumps({"order_id": "o1", "status": "paid"}).encode()
    sig = hmac.new(b"super-secret-payment-value-123", body, hashlib.sha256).hexdigest()
    ok, provider = verify_payment_webhook_signature(
        body, {"order_id": "o1", "status": "paid"},
        {"X-OMAI-Payment-Signature": sig},
    )
    assert ok is True and provider == "hmac_sha256"
    bad_ok, _ = verify_payment_webhook_signature(
        body, {"order_id": "o1", "status": "paid"},
        {"X-OMAI-Payment-Signature": "0" * 64},
    )
    assert bad_ok is False


def test_security_readiness_flags_missing_and_placeholder(monkeypatch):
    from app.core import config as app_config

    for spec in sec.SPECS:
        for env_name in spec["env"]:
            monkeypatch.setenv(env_name, "")
            if hasattr(app_config, env_name):
                monkeypatch.setattr(app_config, env_name, "")
    result = sec.get_secret_rotation_readiness()
    assert result["ready"] is False
    assert result["status"] == "error"
    by_id = {item["id"]: item for item in result["secrets"]}
    assert by_id["jwt_secret"]["status"] == "missing"
    assert all("value" not in item for item in result["secrets"])
    # Nilai secret tidak boleh ikut dikembalikan.
    dumped = json.dumps(result)
    assert "super-secret" not in dumped

    monkeypatch.setenv("JWT_SECRET_KEY", "x" * 40)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db:5432/omai")
    result2 = sec.get_secret_rotation_readiness()
    by_id2 = {item["id"]: item for item in result2["secrets"]}
    assert by_id2["jwt_secret"]["status"] == "ok"
    assert result2["ready"] is True
