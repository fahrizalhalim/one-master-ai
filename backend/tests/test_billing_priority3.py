"""Tes regresi penagihan prioritas 3 (A6-A10).

Mencakup akumulasi usage retry Sumopod/vision, estimasi proxy berbasis
respons aktual, metering automasi sebelum truncation 64 KB, timeout n8n
yang ditahan untuk review, clamping payload usage n8n, dan kegagalan
parsing respons optimasi prompt yang tetap ditagihkan.
"""

import asyncio
import json
import os
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.main  # noqa: F401 - pastikan seluruh metadata model terdaftar
from app.api import proxy
from app.api import routes_automation
from app.api import routes_telegram_central
from app.models.automation import AutomationWorkflow
from app.models.database import Base
from app.models.subscription import TokenWallet
from app.models.token_reservation import TokenReservation
from app.models.token_reservation_result import TokenReservationResult
from app.models.token_usage import TokenUsage
from app.models.user import User
from app.services.billing_automation_service import (
    AUTOMATION_MAX_BILLABLE_TOKENS,
    extract_automation_token_usage,
)
from app.services.n8n_service import N8NServiceError
from app.services.token_counter import IMAGE_TOKEN_ESTIMATE, estimate_tokens

fd, db_path = tempfile.mkstemp(prefix="one_master_priority3_", suffix=".db")
os.close(fd)
engine = create_engine(
    f"sqlite:///{db_path}",
    connect_args={"check_same_thread": False},
)
Session = sessionmaker(bind=engine, autoflush=False)
Base.metadata.create_all(bind=engine)


def _make_user(db, *, role="admin", balance=10_000):
    user = User(
        id=str(uuid.uuid4()),
        email=f"p3-{uuid.uuid4()}@example.invalid",
        password_hash="bukan-password",
        full_name="Pengguna Prioritas 3",
        role=role,
        status="active",
        is_active=True,
        api_key=f"p3-key-{uuid.uuid4()}",
    )
    db.add(user)
    db.flush()
    db.add(TokenWallet(user_id=user.id, topup_balance=balance))
    db.commit()
    return user


def _make_workflow(db, user):
    workflow = AutomationWorkflow(
        id=str(uuid.uuid4()),
        n8n_workflow_id=f"n8n-{uuid.uuid4()}",
        name="Workflow Uji",
        webhook_path=f"/webhook/{uuid.uuid4()}",
        input_schema={},
        output_schema={},
        access_mode="selected",
        is_published=True,
        is_active=True,
        timeout_seconds=10,
        created_by=user.id,
    )
    db.add(workflow)
    db.commit()
    return workflow


def _fake_stream(events):
    class _Stream:
        def __init__(self):
            self._it = iter(events)

        def __iter__(self):
            return self

        def __next__(self):
            return next(self._it)

        def close(self):
            pass

    return _Stream()


def test_sumopod_stream_accumulates_usage_across_cached_retry(monkeypatch):
    from app.services import master_agent as ma

    first = SimpleNamespace(
        choices=[],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=2),
    )
    second = [
        SimpleNamespace(
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(content="Halo")
                )
            ],
            usage=None,
        ),
        SimpleNamespace(
            choices=[],
            usage=SimpleNamespace(prompt_tokens=12, completion_tokens=4),
        ),
    ]
    streams = [_fake_stream([first]), _fake_stream(second)]
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        return streams.pop(0)

    monkeypatch.setattr(
        ma,
        "client",
        SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=create)
            )
        ),
    )
    monkeypatch.setattr(
        ma,
        "_select_sumopod_model",
        lambda prompt: ("model-uji", prompt, False),
    )
    monkeypatch.setattr(
        ma,
        "_build_cached_chat_messages",
        lambda prompt, model: [
            {"role": "user", "content": [{"type": "text", "text": prompt}]}
        ],
    )
    monkeypatch.setattr(ma, "_sumopod_extra_body", lambda model: None)

    pieces = []
    meta = None
    for item in ma.iter_sumopod_chat_stream("Halo", max_output_tokens=100):
        if isinstance(item, dict) and item.get("__meta__"):
            meta = item
        else:
            pieces.append(item)

    assert pieces == ["Halo"]
    assert meta["prompt_tokens"] == 22
    assert meta["completion_tokens"] == 6
    assert len(calls) == 2


def test_vision_missing_usage_keeps_answer_and_bills_estimate(monkeypatch):
    from app.services import master_agent as ma

    response = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content="Deskripsi gambar uji"),
                finish_reason="stop",
            )
        ],
        usage=None,
    )

    class _Raw:
        headers = {}

        def parse(self):
            return response

    def create(**kwargs):
        return _Raw()

    monkeypatch.setattr(
        ma,
        "client",
        SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    with_raw_response=SimpleNamespace(create=create)
                )
            )
        ),
    )
    monkeypatch.setattr(ma, "record_sumopod_headers", lambda *a, **k: None)
    monkeypatch.setattr(ma, "_sumopod_extra_body", lambda model: None)

    result = ma._ask_legacy(
        "Jelaskan isi gambar ini",
        max_output_tokens=100,
        image_data_url="data:image/jpeg;base64,QUJD",
    )

    assert result["text"] == "Deskripsi gambar uji"
    assert result["provider_route"] == "vision"
    assert result["prompt_tokens"] >= IMAGE_TOKEN_ESTIMATE
    assert result["completion_tokens"] == max(
        1, estimate_tokens("Deskripsi gambar uji")
    )


def test_proxy_missing_usage_estimates_actual_answer_and_records_model():
    db = Session()
    try:
        user = _make_user(db, balance=5000)
        payload = {
            "id": "chatcmpl-no-usage",
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": "jawaban uji",
                    },
                    "finish_reason": "stop",
                }
            ],
        }

        class _Request:
            async def json(self):
                return {
                    "messages": [{"role": "user", "content": "uji proxy"}],
                    "max_tokens": 100,
                }

        class _Response:
            status_code = 200
            text = "ok"
            request = httpx.Request("POST", proxy.HERMES_URL)

            def raise_for_status(self):
                pass

            def json(self):
                return payload

        class _Client:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, *a, **k):
                return _Response()

        with (
            patch.object(proxy, "HERMES_API_KEY", "test-key"),
            patch.object(proxy, "get_authorized_user", return_value=user),
            patch.object(proxy.httpx, "AsyncClient", _Client),
        ):
            result = asyncio.run(
                proxy.chat_proxy(
                    _Request(),
                    authorization="Bearer test",
                    db=db,
                )
            )

        assert result["id"] == "chatcmpl-no-usage"
        expected_prompt = max(
            1,
            estimate_tokens(
                json.dumps(
                    [{"role": "user", "content": "uji proxy"}],
                    ensure_ascii=False,
                    default=str,
                )
            ),
        )
        expected_completion = max(1, estimate_tokens("jawaban uji"))
        expected_total = expected_prompt + expected_completion

        db.expire_all()
        reservation = (
            db.query(TokenReservation)
            .filter_by(user_id=user.id)
            .one()
        )
        assert reservation.status == "completed"
        assert reservation.reserved_topup == expected_prompt + 100
        assert reservation.actual_tokens == expected_total

        usage = (
            db.query(TokenUsage)
            .filter_by(reservation_id=reservation.id)
            .one()
        )
        assert usage.prompt_tokens == expected_prompt
        assert usage.completion_tokens == expected_completion
        assert usage.total_tokens == expected_total
        assert usage.model == "hermes"

        evidence = db.get(TokenReservationResult, reservation.id)
        assert evidence is not None
        assert evidence.status == "settled"
        assert evidence.total_tokens == expected_total
        wallet = db.query(TokenWallet).filter_by(user_id=user.id).one()
        assert wallet.topup_balance == 5000 - expected_total
    finally:
        db.close()


def test_extract_automation_usage_clamps_and_normalizes():
    p, c, t, model = extract_automation_token_usage(
        {
            "data": "x" * 80,
            "_omai_usage": {
                "prompt_tokens": 10**9,
                "completion_tokens": 10**9,
                "total_tokens": 10**12,
                "model": "model-nakal",
            },
        },
        {"q": "halo"},
    )
    assert model == "model-nakal"
    assert 0 < p <= AUTOMATION_MAX_BILLABLE_TOKENS
    assert 0 <= c <= AUTOMATION_MAX_BILLABLE_TOKENS
    assert t == p + c
    assert t <= AUTOMATION_MAX_BILLABLE_TOKENS

    p2, c2, t2, _ = extract_automation_token_usage(
        {
            "data": "y",
            "_omai_usage": {
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "total_tokens": 999_999,
            },
        },
        {"q": "halo"},
    )
    assert (p2, c2, t2) == (10, 5, 15)

    long_result = {"answer": "kata " * 1000}
    p3, c3, t3, model3 = extract_automation_token_usage(
        long_result, {"q": "halo"}
    )
    out_str = json.dumps(long_result, ensure_ascii=False, default=str)
    assert model3 == "automation-workflow"
    assert p3 >= 40
    assert c3 == max(40, estimate_tokens(out_str))
    assert t3 == p3 + c3


def test_automation_large_output_metered_before_truncation():
    db = Session()
    try:
        user = _make_user(db, balance=10_000)
        workflow = _make_workflow(db, user)
        huge_result = {
            "data": "x" * 70_000,
            "_omai_usage": {
                "prompt_tokens": 120,
                "completion_tokens": 30,
                "total_tokens": 150,
                "model": "gpt-test",
            },
        }
        fake_exec = AsyncMock(return_value=huge_result)
        with patch.object(
            routes_automation, "execute_webhook", fake_exec
        ):
            response = asyncio.run(
                routes_automation.execute_automation_workflow(
                    workflow.id,
                    routes_automation.AutomationExecuteRequest(
                        input_data={"q": "halo"}
                    ),
                    current_user=user,
                    db=db,
                )
            )

        assert response["success"] is True
        assert response["token_usage"] == {
            "prompt_tokens": 120,
            "completion_tokens": 30,
            "total_tokens": 150,
            "model": "gpt-test",
        }
        stored = response["execution"]["result_data"]
        assert "_omai_usage" not in json.dumps(stored)
        assert "64 KB" in json.dumps(stored)

        db.expire_all()
        reservation = (
            db.query(TokenReservation)
            .filter_by(user_id=user.id)
            .one()
        )
        assert reservation.status == "completed"
        assert reservation.actual_tokens == 150
        usage = (
            db.query(TokenUsage)
            .filter_by(reservation_id=reservation.id)
            .one()
        )
        assert usage.model == "gpt-test"
        assert usage.total_tokens == 150
        wallet = db.query(TokenWallet).filter_by(user_id=user.id).one()
        assert wallet.topup_balance == 10_000 - 150
    finally:
        db.close()


def test_automation_timeout_holds_reservation_for_review():
    db = Session()
    try:
        user = _make_user(db, balance=10_000)
        workflow = _make_workflow(db, user)
        fake_exec = AsyncMock(
            side_effect=N8NServiceError("timeout menunggu webhook n8n")
        )
        with patch.object(
            routes_automation, "execute_webhook", fake_exec
        ):
            response = asyncio.run(
                routes_automation.execute_automation_workflow(
                    workflow.id,
                    routes_automation.AutomationExecuteRequest(
                        input_data={"q": "halo"}
                    ),
                    current_user=user,
                    db=db,
                )
            )

        assert response["success"] is False
        assert response["execution"]["status"] == "unknown"

        db.expire_all()
        reservation = (
            db.query(TokenReservation)
            .filter_by(user_id=user.id)
            .one()
        )
        assert reservation.status == "needs_review"
        wallet = db.query(TokenWallet).filter_by(user_id=user.id).one()
        assert wallet.topup_balance == 10_000 - 2500
    finally:
        db.close()


def test_automation_refine_parse_failure_still_bills_provider_usage():
    db = Session()
    try:
        user = _make_user(db, balance=5000)

        class _FakeResp:
            def raise_for_status(self):
                pass

            def json(self):
                return {
                    "choices": [
                        {"message": {"content": "bukan json {{"}}
                    ],
                    "usage": {
                        "prompt_tokens": 120,
                        "completion_tokens": 30,
                        "total_tokens": 150,
                    },
                }

        class _FakeClient:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, *a, **k):
                return _FakeResp()

        send_mock = AsyncMock()
        raw_mock = AsyncMock()
        with (
            patch("app.models.database.SessionLocal", Session),
            patch.dict(
                os.environ,
                {
                    "AUTOMATION_TELEGRAM_BOT_TOKEN": "test-token",
                    "AUTOMATION_TELEGRAM_ADMIN_CHAT_ID": "123456",
                },
                clear=False,
            ),
            patch(
                "app.services.automation_builder.get_llm_credentials",
                lambda: ("http://llm.invalid/v1", "key", "model-refine"),
            ),
            patch("httpx.AsyncClient", _FakeClient),
            patch.object(
                routes_telegram_central, "_send_message", send_mock
            ),
            patch.object(
                routes_telegram_central,
                "_send_raw_telegram_method",
                raw_mock,
            ),
            patch.object(
                routes_telegram_central, "_auto_prop_set_pending"
            ),
        ):
            asyncio.run(
                routes_telegram_central._preview_refined_automation_proposal(
                    123456,
                    user,
                    "Buat laporan otomatis harian dari data penjualan",
                )
            )

        db.expire_all()
        reservation = (
            db.query(TokenReservation)
            .filter_by(user_id=user.id)
            .one()
        )
        assert reservation.status == "completed"
        assert reservation.actual_tokens == 150
        usage = (
            db.query(TokenUsage)
            .filter_by(reservation_id=reservation.id)
            .one()
        )
        assert usage.skill == "automation_prompt_refine"
        assert usage.model == "model-refine"
        assert (
            usage.prompt_tokens,
            usage.completion_tokens,
            usage.total_tokens,
        ) == (120, 30, 150)
        wallet = db.query(TokenWallet).filter_by(user_id=user.id).one()
        assert wallet.topup_balance == 5000 - 150
        sent_text = " ".join(
            str(call.args[1])
            for call in send_mock.await_args_list
            if len(call.args) > 1
        )
        assert "tetap ditagihkan" in sent_text
    finally:
        db.close()


def teardown_module():
    engine.dispose()
    Path(db_path).unlink(missing_ok=True)
