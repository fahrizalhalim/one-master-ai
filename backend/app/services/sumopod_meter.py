"""Pembaca otomatis meteran kredit Sumopod (x-litellm-key-spend)."""

import logging
import math

import httpx
from app.core.config import OPENAI_API_KEY, OPENAI_BASE_URL, OPENAI_MODEL
from app.models.database import SessionLocal
from app.models.sumopod_model_quota import SumopodModelQuota
from app.services.token_service import utc_now

logger = logging.getLogger(__name__)


def _parse_float(headers, key: str) -> float | None:
    if not headers:
        return None
    val = headers.get(key)
    if val is None:
        return None
    try:
        value = float(val)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def record_sumopod_headers(headers, model_name: str | None = None) -> None:
    """Simpan nilai x-litellm-key-spend & response-cost tanpa mengganggu chat."""
    key_spend = _parse_float(headers, "x-litellm-key-spend")
    resp_cost = _parse_float(headers, "x-litellm-response-cost")
    if key_spend is None and resp_cost is None:
        return

    default_model = (OPENAI_MODEL or "deepseek-v4-pro").strip()
    target_model = (model_name or default_model).strip() or default_model
    now = utc_now()

    db = SessionLocal()
    try:
        for mname in dict.fromkeys([default_model, target_model]):
            row = db.get(SumopodModelQuota, mname)
            if row is None:
                row = SumopodModelQuota(
                    model_name=mname,
                    display_name="Model Utama Sumopod" if mname == default_model else mname,
                    calibrated_at=now,
                    updated_at=now,
                )
                db.add(row)
            if key_spend is not None:
                row.latest_key_spend_usd = max(
                    float(row.latest_key_spend_usd or 0.0), key_spend
                )
            if resp_cost is not None and mname == target_model:
                row.last_response_cost_usd = max(0.0, resp_cost)
                row.total_cost_usd = float(row.total_cost_usd or 0.0) + max(0.0, resp_cost)
            row.updated_at = now
        db.commit()
    except Exception as exc:
        db.rollback()
        logger.warning("Gagal mencatat header meteran Sumopod: %s", exc)
    finally:
        db.close()


def sync_sumopod_meter_now() -> dict:
    """Tarik header x-litellm-key-spend terbaru dari gateway Sumopod."""
    base = (OPENAI_BASE_URL or "").rstrip("/")
    model = (OPENAI_MODEL or "deepseek-v4-pro").strip()
    headers = {
        "Authorization": f"Bearer {OPENAI_API_KEY}",
        "User-Agent": "OpenAI/Python 1.50.0",
    }
    with httpx.Client(headers=headers, timeout=15.0) as client:
        r = client.post(
            f"{base}/chat/completions",
            json={
                "model": model,
                "messages": [{"role": "user", "content": "ok"}],
                "max_tokens": 1,
            },
        )
        r.raise_for_status()
        record_sumopod_headers(r.headers, model)
        return {
            "key_spend_usd": _parse_float(r.headers, "x-litellm-key-spend"),
            "response_cost_usd": _parse_float(r.headers, "x-litellm-response-cost"),
        }
