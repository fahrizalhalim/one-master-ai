"""Tes cakupan billing: semua jalur model AI memotong kuota user.

Mencakup: semantic cache hit (dulu 0 token), endpoint thesis-review
(dulu tanpa reservasi), dan endpoint transkripsi Whisper (dulu gratis).
Model gratis (Groq/OpenRouter) yang dipakai di jalur chat sudah
ditagihkan via settlement token aktual di _chat_impl.
"""

import uuid
from datetime import timedelta

from fastapi.testclient import TestClient

from app.main import app
from app.models.database import Base, SessionLocal, engine
from app.models.subscription import (
    SubscriptionPlan,
    TokenWallet,
    UserSubscription,
)
from app.models.token_usage import TokenUsage
from app.models.user import User
from app.services.auth_service import hash_password
from app.services.token_service import wit_now

client = TestClient(app)
PW = "password1234"


def _make_user_with_wallet(balance=500000):
    Base.metadata.create_all(bind=engine)
    email = f"bill-{uuid.uuid4().hex}@test.ac.id"
    db = SessionLocal()
    try:
        user = User(
            email=email,
            password_hash=hash_password(PW),
            role="user",
            status="active",
            is_active=True,
        )
        db.add(user)
        db.flush()
        plan = (
            db.query(SubscriptionPlan)
            .filter(SubscriptionPlan.code == "starter")
            .first()
        )
        if plan is None:
            plan = SubscriptionPlan(
                id=str(uuid.uuid4()), code="starter", name="Starter",
                token_amount=100000, daily_token_limit=75000,
                duration_days=30, sort_order=1, is_active=True,
            )
            db.add(plan)
            db.flush()
        now = wit_now()
        db.add(UserSubscription(
            id=str(uuid.uuid4()), user_id=user.id, plan_id=plan.id,
            status="active", daily_token_limit=75000,
            current_period_start=now - timedelta(days=1),
            current_period_end=now + timedelta(days=29),
        ))
        db.add(TokenWallet(user_id=user.id, topup_balance=balance))
        db.commit()
        uid = str(user.id)
    finally:
        db.close()
    r = client.post("/api/v1/auth/login", data={"username": email, "password": PW})
    assert r.status_code == 200, r.text
    headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
    return uid, headers


def _wallet_balance(uid):
    db = SessionLocal()
    try:
        w = db.query(TokenWallet).filter(TokenWallet.user_id == uid).first()
        return int(w.topup_balance) if w else None
    finally:
        db.close()


def _usage_rows(uid, skill):
    db = SessionLocal()
    try:
        return (
            db.query(TokenUsage)
            .filter(TokenUsage.user_id == uid, TokenUsage.skill == skill)
            .all()
        )
    finally:
        db.close()


# --- semantic cache: hit tidak lagi 0 token ---

def test_semantic_cache_lookup_returns_billable_estimate(monkeypatch):
    import app.services.semantic_cache as sc

    answer = "Basis data adalah kumpulan data terstruktur yang dapat diakses dan dikelola."
    row = (7, answer, "groq", "openai/gpt-oss-120b", 0.95)

    class _Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, *a, **k):
            pass

        def fetchone(self):
            return row

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def cursor(self):
            return _Cursor()

        def commit(self):
            pass

    class _FakePsycopg:
        @staticmethod
        def connect(*a, **k):
            return _Conn()

    monkeypatch.setattr(sc, "psycopg", _FakePsycopg)
    monkeypatch.setattr(sc, "_DSN", "postgresql://fake/db")
    # Embedding neural kini dari embedding_service (model nyata tak ada di
    # venv tes) — stub vektor 384 pada titik _get_embedding modul ini.
    monkeypatch.setattr(sc, "_get_embedding", lambda _t: [0.0] * 384)

    hit = sc.lookup_semantic_cache("jelaskan pengertian basis data")
    from app.services.token_counter import estimate_tokens

    assert hit is not None
    assert hit["provider_route"] == "semantic_cache"
    assert hit["prompt_tokens"] == max(
        1, estimate_tokens("jelaskan pengertian basis data")
    )
    assert hit["completion_tokens"] == max(1, estimate_tokens(answer))


def test_master_agent_cache_hit_tokens_from_prepared_prompt(monkeypatch):
    import app.services.master_agent as ma
    from app.services.token_counter import estimate_tokens

    def _fake_ask_ai(*a, **k):
        return {
            "text": "A" * 90,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "provider": "cache:groq",
            "model": "openai/gpt-oss-120b",
            "provider_route": "semantic_cache",
        }

    from app.services import llm_router

    def _no_fast(*_a, **_k):
        raise llm_router.RouterFallbackError("dinonaktifkan dalam tes", "test")
    monkeypatch.setattr(llm_router, "ask_openrouter_fast", _no_fast)
    monkeypatch.setattr(ma, "ask_ai", _fake_ask_ai)
    result = ma.master_agent(
        user_message="jelaskan pengertian basis data",
        prepared={"skill": "general", "prompt": "P" * 3000},
        history_text="",
        file_text="",
    )
    assert result["prompt_tokens"] == max(1, estimate_tokens("P" * 3000))
    assert result["completion_tokens"] == max(1, estimate_tokens("A" * 90))
    assert result["total_tokens"] == result["prompt_tokens"] + result["completion_tokens"]


# --- thesis-review: reservasi + settlement aktual ---

def test_thesis_review_bills_actual_tokens(monkeypatch):
    uid, headers = _make_user_with_wallet(balance=500000)

    import app.services.academic_service as academic

    def _fake_review(**kwargs):
        return {
            "thesis_key": "uji",
            "version": 1,
            "is_revision": False,
            "previous_version": None,
            "diff_summary": None,
            "review_notes": "Catatan review.",
            "provider": "groq",
            "model": "openai/gpt-oss-120b",
            "prompt_tokens": 1000,
            "completion_tokens": 500,
            "total_tokens": 1500,
        }

    monkeypatch.setattr(academic, "run_thesis_revision_review", _fake_review)
    r = client.post(
        "/api/v1/documents/thesis-review",
        headers=headers,
        json={"title": "Skripsi Uji", "draft_text": "x" * 3000},
    )
    assert r.status_code == 200, r.text
    assert _wallet_balance(uid) == 500000 - 1500
    rows = _usage_rows(uid, "thesis_review")
    assert len(rows) == 1
    assert int(rows[0].total_tokens) == 1500


def test_thesis_review_without_wallet_balance_rejected(monkeypatch):
    uid, headers = _make_user_with_wallet(balance=0)

    import app.services.academic_service as academic

    called = {"n": 0}

    def _fake_review(**kwargs):
        called["n"] += 1
        return {}

    monkeypatch.setattr(academic, "run_thesis_revision_review", _fake_review)
    r = client.post(
        "/api/v1/documents/thesis-review",
        headers=headers,
        json={"title": "Skripsi Uji", "draft_text": "x" * 3000},
    )
    assert r.status_code == 429
    assert called["n"] == 0


# --- transcribe: billing proporsional panjang transkrip ---

def test_transcribe_bills_by_transcript_length(monkeypatch):
    uid, headers = _make_user_with_wallet(balance=500000)

    import app.api.routes_files as routes_files

    transcript = "satu dua tiga empat lima enam tujuh delapan"
    monkeypatch.setattr(
        routes_files, "transcribe_audio_bytes",
        lambda audio, name: transcript,
    )
    wav = b"RIFF" + (36).to_bytes(4, "little") + b"WAVEfmt " + b"\x00" * 40
    r = client.post(
        "/api/v1/files/transcribe",
        headers=headers,
        files={"file": ("vn.wav", wav, "audio/wav")},
    )
    assert r.status_code == 200, r.text
    from app.services.transcription_billing import transcript_tokens

    expected = transcript_tokens(transcript)
    assert _wallet_balance(uid) == 500000 - expected
    rows = _usage_rows(uid, "transcription")
    assert len(rows) == 1
    assert int(rows[0].total_tokens) == expected
