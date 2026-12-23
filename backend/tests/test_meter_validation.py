"""Validasi payload meter Hermes & parsing meter Sumopod."""

import pytest
from pydantic import ValidationError

from app.api.routes_hermes_meter import HermesTokenUsagePayload
from app.services.sumopod_meter import _parse_float


def _payload(**overrides):
    base = {
        "reference": "ref-hermes-1",
        "session_id": "s1",
        "model": "claude-haiku-5-5",
        "prompt_tokens": 100,
        "completion_tokens": 50,
        "total_tokens": 150,
    }
    base.update(overrides)
    return base


def test_hermes_payload_accepts_consistent_tokens():
    payload = HermesTokenUsagePayload(**_payload())
    assert payload.total_tokens == 150


def test_hermes_payload_rejects_mismatched_totals():
    with pytest.raises(ValidationError):
        HermesTokenUsagePayload(**_payload(total_tokens=999))


def test_parse_float_rejects_invalid_and_negative():
    headers = {
        "x-litellm-key-spend": "1.25",
        "x-litellm-response-cost": "-0.2",
        "x-litellm-other": "nan",
    }
    assert _parse_float(headers, "x-litellm-key-spend") == 1.25
    assert _parse_float(headers, "x-litellm-response-cost") is None
    assert _parse_float(headers, "x-litellm-other") is None
    assert _parse_float(headers, "missing") is None