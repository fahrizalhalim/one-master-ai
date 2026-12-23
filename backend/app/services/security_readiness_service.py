"""Pemeriksaan kesiapan rotasi & higiene rahasia tanpa membocorkan nilai."""

from __future__ import annotations

import hashlib
import os
from datetime import datetime, timezone
from typing import Any

from app.core import config as app_config

_PLACEHOLDERS = {
    "secret",
    "changeme",
    "change-me",
    "password",
    "ubah-ini-di-env-produksi-58f8b3c1",
    "your-secret",
    "your-secret-key",
    "replace-me",
    "test",
    "dev",
    "development",
    "admin",
}

SPECS: tuple[dict[str, Any], ...] = (
    {
        "id": "jwt_secret",
        "label": "JWT Secret Key",
        "env": ("JWT_SECRET_KEY",),
        "min_length": 32,
        "required": True,
        "rotation_note": "Rotasi JWT mengakhiri sesi login lama; jadwalkan window singkat.",
    },
    {
        "id": "database_url",
        "label": "Database URL",
        "env": ("DATABASE_URL",),
        "min_length": 12,
        "required": True,
        "rotation_note": "Gunakan ALTER ROLE ... PASSWORD lalu perbarui DATABASE_URL dan restart backend.",
    },
    {
        "id": "telegram_encryption",
        "label": "Kunci Enkripsi Bot Token",
        "env": ("TELEGRAM_ENCRYPTION_KEY",),
        "min_length": 32,
        "required": False,
        "rotation_note": "Rotasi memerlukan re-enkripsi token bot yang tersimpan (Fernet key baru).",
    },
    {
        "id": "admin_approval_secret",
        "label": "Secret Internal Hermes/Admin",
        "env": ("ADMIN_APPROVAL_SECRET", "ADMIN_APPROVAL_INTERNAL_SECRET"),
        "min_length": 24,
        "required": False,
        "rotation_note": "Perbarui secret di backend dan konfigurasi Hermes secara bersamaan.",
    },
    {
        "id": "payment_webhook",
        "label": "Secret Webhook Pembayaran",
        "env": (
            "PAYMENT_WEBHOOK_SECRET",
            "MIDTRANS_SERVER_KEY",
            "TRIPAY_PRIVATE_KEY",
            "XENDIT_CALLBACK_TOKEN",
        ),
        "min_length": 16,
        "required": False,
        "rotation_note": "Perbarui secret di dashboard payment gateway sebelum mengganti di server.",
    },
    {
        "id": "telegram_webhook_secret",
        "label": "Secret Webhook Bot Pusat",
        "env": ("OMAI_TELEGRAM_WEBHOOK_SECRET",),
        "min_length": 16,
        "required": False,
        "rotation_note": "Set webhook ulang Telegram (setWebhook dengan secret_token baru).",
    },
    {
        "id": "telegram_admin_webhook_secret",
        "label": "Secret Webhook Bot Admin",
        "env": ("OMAI_ADMIN_TELEGRAM_WEBHOOK_SECRET",),
        "min_length": 16,
        "required": False,
        "rotation_note": "Set webhook ulang bot admin dengan secret_token baru.",
    },
    {
        "id": "groq_api_key",
        "label": "API Key Groq",
        "env": ("GROQ_API_KEY",),
        "min_length": 10,
        "required": False,
        "rotation_note": "Buat key baru di dashboard Groq lalu cabut key lama setelah deploy.",
    },
    {
        "id": "openai_api_key",
        "label": "API Key Sumopod/OpenAI-compatible",
        "env": ("OPENAI_API_KEY",),
        "min_length": 10,
        "required": False,
        "rotation_note": "Rotasi key di dashboard penyedia lalu sinkronkan kalibrasi meter.",
    },
    {
        "id": "openrouter_api_key",
        "label": "API Key OpenRouter",
        "env": ("OPENROUTER_API_KEY",),
        "min_length": 10,
        "required": False,
        "rotation_note": "Buat key baru di OpenRouter lalu hapus key lama.",
    },
    {
        "id": "n8n_api_key",
        "label": "API Key Internal n8n",
        "env": ("N8N_API_KEY", "N8N_WEBHOOK_AUTH_VALUE"),
        "min_length": 10,
        "required": False,
        "rotation_note": "Ganti token akses n8n dan sesuaikan konfigurasi backend.",
    },
)


def _read_secret(env_names: tuple[str, ...]) -> tuple[str | None, str]:
    for name in env_names:
        raw = os.environ.get(name)
        if raw is None:
            raw = getattr(app_config, name, None)
        if raw is None:
            raw = getattr(app_config, "_env", {}).get(name)
        val = str(raw or "").strip()
        if val:
            return val, name
    return None, env_names[0] if env_names else ""


def get_secret_rotation_readiness() -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    errors = 0
    warnings = 0
    seen_digests: dict[str, str] = {}
    for spec in SPECS:
        value, active_env = _read_secret(spec["env"])
        configured = bool(value)
        status = "ok"
        message = "Terkonfigurasi."
        if not configured:
            status = "missing" if spec["required"] else "not_configured"
            message = (
                "Wajib diisi."
                if spec["required"]
                else "Belum dikonfigurasi (opsional)."
            )
            if spec["required"]:
                errors += 1
            else:
                warnings += 1
        else:
            if len(value) < int(spec["min_length"]):
                status = "weak"
                message = f"Terlalu pendek (minimal {spec['min_length']} karakter)."
                errors += 1
            elif value.lower() in _PLACEHOLDERS or value.lower().startswith("ubah-ini"):
                status = "placeholder"
                message = "Nilai masih placeholder/contoh dan harus diganti."
                errors += 1
            digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]
            if digest in seen_digests:
                status = "duplicate"
                message = (
                    "Nilai sama dengan secret lain ("
                    f"{seen_digests[digest]}); gunakan nilai terpisah."
                )
                warnings += 1
            else:
                seen_digests[digest] = spec["id"]

        items.append({
            "id": spec["id"],
            "label": spec["label"],
            "env": list(spec["env"]),
            "active_env": active_env if configured else None,
            "required": bool(spec["required"]),
            "configured": configured,
            "status": status,
            "message": message,
            "rotation_note": spec["rotation_note"],
            "length": len(value) if value else 0,
        })

    return {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "status": "error" if errors else ("attention" if warnings else "ok"),
        "ready": errors == 0,
        "errors_count": errors,
        "warnings_count": warnings,
        "secrets": items,
        "rotation_checklist": [
            "Simpan secret hanya di .env root/secret store; jangan commit atau tampilkan di log.",
            "Siapkan nilai baru, deploy ke backend, lalu verifikasi /health dan endpoint admin.",
            "Untuk webhook Telegram/pembayaran, perbarui sisi eksternal bersamaan agar tidak ada downtime.",
            "Cabut nilai lama di penyedia setelah verifikasi tanda tangan webhook/login berhasil.",
            "Catat waktu & alasan rotasi pada catatan operasional; rotasi berkala minimal 90 hari.",
        ],
    }
