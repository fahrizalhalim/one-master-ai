"""Tes fungsi pembersihan turunan (sync prefs) pasca-perbaikan smoke test."""

from app.services import multimodal_sync_service as sync
from app.services.purge_service import _delete_user_derived_data


def test_sync_prefs_toggle_and_purge():
    uid = "test-sync-prefs-user"
    assert sync.set_auto_sync_enabled(uid, False) is False
    assert sync.is_auto_sync_enabled(uid) is False
    assert sync.set_auto_sync_enabled(uid, True) is True
    assert sync.is_auto_sync_enabled(uid) is True

    sync.purge_user_sync_prefs(uid)
    assert sync.is_auto_sync_enabled(uid) is True  # default setelah file dihapus
    assert not sync._sync_pref_file(uid).exists()


def test_delete_user_derived_data_runs_without_error(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "app.services.knowledge_rag_service.purge_user_rag_data",
        lambda uid: calls.append(("rag", uid)) or 3,
    )
    monkeypatch.setattr(
        "app.services.academic_service.purge_thesis_review_history",
        lambda uid: calls.append(("thesis", uid)) or 2,
    )
    result = _delete_user_derived_data("u-derived")
    assert result == {"rag_chunks_deleted": 3, "thesis_reviews_deleted": 2}
    assert ("rag", "u-derived") in calls and ("thesis", "u-derived") in calls

def test_purge_stale_telegram_records_respects_status_and_cutoff():
    import tempfile
    import uuid
    from datetime import datetime, timedelta
    from pathlib import Path

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import app.main  # noqa: F401 - daftarkan seluruh model
    from app.models.database import Base
    from app.models.telegram_action_nonce import TelegramActionNonce
    from app.models.telegram_bot_update import TelegramBotUpdate
    from app.models.telegram_central_update import TelegramCentralUpdate
    from app.models.telegram_followup_job import TelegramFollowupJob
    from app.models.telegram_rate_limit import TelegramRateLimit
    from app.models.telegram_update import TelegramUpdate
    from app.services.purge_service import _purge_stale_telegram_records

    tmp = Path(tempfile.mkdtemp(prefix="omai-tg-retention-"))
    engine = create_engine(f"sqlite:///{tmp / 'retention.db'}")
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    db = Session()
    now = datetime.utcnow()
    old = now - timedelta(days=45)
    fresh = now - timedelta(days=2)
    try:
        base = dict(
            user_id="u1",
            chat_id="7001",
            file_id="abcdef12",
            option_index=1,
            attempts=0,
            payload_json="{}",
        )
        db.add_all(
            [
                TelegramFollowupJob(
                    id=str(uuid.uuid4()),
                    callback_id="old-done",
                    status="completed",
                    created_at=old,
                    updated_at=old,
                    **base,
                ),
                TelegramFollowupJob(
                    id=str(uuid.uuid4()),
                    callback_id="old-review",
                    status="needs_review",
                    created_at=old,
                    updated_at=old,
                    **base,
                ),
                TelegramCentralUpdate(
                    update_id=900001,
                    status="completed",
                    created_at=old,
                    updated_at=old,
                ),
                TelegramCentralUpdate(
                    update_id=900002,
                    status="needs_review",
                    created_at=old,
                    updated_at=old,
                ),
                TelegramUpdate(
                    id=str(uuid.uuid4()),
                    account_id="acc1",
                    update_id=1,
                    status="completed",
                    created_at=old,
                    updated_at=old,
                ),
                TelegramUpdate(
                    id=str(uuid.uuid4()),
                    account_id="acc1",
                    update_id=2,
                    status="reply_pending",
                    created_at=old,
                    updated_at=old,
                ),
                TelegramBotUpdate(
                    id=str(uuid.uuid4()),
                    bot_key="central",
                    update_id=10,
                    created_at=old,
                ),
                TelegramBotUpdate(
                    id=str(uuid.uuid4()),
                    bot_key="central",
                    update_id=11,
                    created_at=fresh,
                ),
                TelegramActionNonce(
                    id=str(uuid.uuid4()),
                    nonce="old-nonce",
                    action="DELETE",
                    user_id="u1",
                    expires_at=old,
                    created_at=old,
                ),
                TelegramActionNonce(
                    id=str(uuid.uuid4()),
                    nonce="fresh-nonce",
                    action="DELETE",
                    user_id="u1",
                    expires_at=now + timedelta(minutes=5),
                    created_at=now,
                ),
                TelegramRateLimit(
                    chat_id=7001,
                    count=1,
                    window_start=old,
                    updated_at=old,
                ),
                TelegramRateLimit(
                    chat_id=7002,
                    count=1,
                    window_start=now,
                    updated_at=now,
                ),
            ]
        )
        db.commit()

        counts = _purge_stale_telegram_records(db, now)
        assert counts == {
            "telegram_followup_jobs": 1,
            "telegram_central_updates": 1,
            "telegram_updates": 1,
            "telegram_bot_updates": 1,
            "telegram_action_nonces": 1,
            "telegram_rate_limits": 1,
        }
        assert db.query(TelegramFollowupJob).count() == 1
        assert db.query(TelegramFollowupJob).one().status == "needs_review"
        assert db.query(TelegramCentralUpdate).one().status == "needs_review"
        assert db.query(TelegramUpdate).one().status == "reply_pending"
        assert db.query(TelegramBotUpdate).one().update_id == 11
        assert db.query(TelegramActionNonce).one().nonce == "fresh-nonce"
        assert db.query(TelegramRateLimit).one().chat_id == 7002
    finally:
        db.close()
        engine.dispose()
