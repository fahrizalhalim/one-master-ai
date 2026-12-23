"""Tes kebijakan transkripsi: batas durasi & rate limit."""

import pytest

from app.services import audio_transcription_service as ts
from app.services.transcription_billing import clean_transcript, transcript_tokens


def test_transcript_label_is_not_billed():
    raw = "[Transkrip Audio: rekaman.mp3]\n\nHalo semua"
    assert clean_transcript(raw) == "Halo semua"
    assert 1 <= transcript_tokens(raw) < 100


def test_duration_limit_rejects_long_media(monkeypatch):
    monkeypatch.setattr(ts, "_probe_duration_bytes", lambda data, name: 901.0)
    with pytest.raises(ts.TranscriptionPolicyError):
        ts.enforce_media_duration(b"x", "panjang.mp3")


def test_duration_limit_allows_short_media(monkeypatch):
    monkeypatch.setattr(ts, "_probe_duration_bytes", lambda data, name: 120.0)
    assert ts.enforce_media_duration(b"x", "pendek.mp3") == 120.0


def _usage_db():
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.models.token_usage import TokenUsage

    engine = create_engine("sqlite:///:memory:")
    TokenUsage.__table__.create(engine)
    db = sessionmaker(bind=engine)()
    return db, TokenUsage, datetime.now(timezone.utc).replace(tzinfo=None), timedelta


def test_rate_limit_per_hour_persistent(monkeypatch):
    db, TokenUsage, now, timedelta = _usage_db()
    monkeypatch.setattr(ts, "TRANSCRIBE_MAX_PER_HOUR", 2)
    db.add(
        TokenUsage(
            user_id="user-a",
            skill="transcription",
            model="whisper",
            created_at=now - timedelta(hours=2, minutes=1),
        )
    )
    db.commit()
    ts.check_transcription_rate_limit("user-a", db)
    db.add(
        TokenUsage(
            user_id="user-a",
            skill="transcription",
            model="whisper",
            created_at=now - timedelta(minutes=5),
        )
    )
    db.commit()
    ts.check_transcription_rate_limit("user-a", db)
    db.add(
        TokenUsage(
            user_id="user-a",
            skill="transcription",
            model="whisper",
            created_at=now - timedelta(minutes=1),
        )
    )
    db.commit()
    with pytest.raises(ts.TranscriptionPolicyError):
        ts.check_transcription_rate_limit("user-a", db)
    ts.check_transcription_rate_limit("user-b", db)


def test_bounded_queue_rejects_when_full(monkeypatch):
    monkeypatch.setattr(ts, "TRANSCRIBE_MAX_QUEUE", 0)
    monkeypatch.setattr(ts, "_TRANSCRIBE_QUEUED", 0)
    monkeypatch.setattr(ts, "enforce_media_duration", lambda data, name: 1.0)
    with pytest.raises(ts.TranscriptionPolicyError):
        ts.transcribe_audio_bytes(b"x", "a.mp3")
