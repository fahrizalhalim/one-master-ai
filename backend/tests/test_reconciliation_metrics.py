"""Tes rekonsiliasi meteran dan registry metrik runtime."""

from datetime import timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.models.subscription import TokenTransaction, TokenWallet
from app.models.sumopod_model_quota import SumopodModelQuota
from app.models.token_reservation import TokenReservation
from app.models.token_usage import TokenUsage
from app.services import metrics_service as metrics
from app.services.meter_reconciliation_service import reconcile_meters


def _db():
    engine = create_engine("sqlite:///:memory:")
    for model in (TokenUsage, TokenTransaction, TokenReservation, SumopodModelQuota, TokenWallet):
        model.__table__.create(engine)
    return sessionmaker(bind=engine)()


def test_reconciliation_clean_database_is_ok():
    db = _db()
    res = TokenReservation(
        id="r1", user_id="u1", reserved_topup=100, reserved_daily=100,
        actual_tokens=80, status="completed", reference="ref1",
    )
    db.add(res)
    db.add(TokenUsage(
        user_id="u1", skill="general", prompt_tokens=30, completion_tokens=50,
        total_tokens=80, package_tokens=80, reservation_id="r1", model="m1",
    ))
    db.add(TokenTransaction(
        user_id="u1", transaction_type="usage", amount=-80, balance_after=20,
        reference="ref1", reservation_id="r1",
    ))
    # Direct Hermes usage + ledger seimbang.
    db.add(TokenUsage(
        user_id="admin", skill="hermes-admin", prompt_tokens=10,
        completion_tokens=15, total_tokens=25, package_tokens=0,
        reservation_id=None, model="m1",
    ))
    db.add(TokenTransaction(
        user_id="admin", transaction_type="usage", amount=-25, balance_after=75,
        reference="hermes-1", reservation_id=None,
    ))
    db.add(SumopodModelQuota(
        model_name="m1", display_name="M1", initial_balance=1000,
        calibrated_credit_usd=10.0, spend_at_calibration_usd=1.0,
        latest_key_spend_usd=2.0, last_response_cost_usd=0.1,
        total_cost_usd=1.0, calibrated_at=res.completed_at or __import__("datetime").datetime.utcnow(),
        updated_at=__import__("datetime").datetime.utcnow(),
    ))
    db.commit()
    report = reconcile_meters(db)
    assert report["status"] == "ok"
    assert report["hermes_admin_usage"]["ok"] is True
    assert report["sumopod_meters"]["ok"] is True
    assert report["reservations"]["ok"] is True


def test_reconciliation_detects_mismatches_and_anomalies():
    from datetime import datetime, timezone

    db = _db()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add(TokenReservation(
        id="r-missing", user_id="u1", reserved_topup=50, reserved_daily=50,
        actual_tokens=40, status="completed", reference="ref-missing",
        completed_at=now,
    ))
    db.add(TokenReservation(
        id="r-stale", user_id="u1", reserved_topup=10, reserved_daily=10,
        actual_tokens=0, status="pending", reference="ref-stale",
        created_at=now - timedelta(hours=5), expires_at=now - timedelta(hours=3),
    ))
    db.add(TokenUsage(
        user_id="admin", skill="hermes-admin", prompt_tokens=5,
        completion_tokens=5, total_tokens=10, package_tokens=0,
        reservation_id=None, model="m1",
    ))
    db.add(TokenTransaction(
        user_id="admin", transaction_type="usage", amount=-7, balance_after=93,
        reference="hermes-x", reservation_id=None,
    ))
    db.add(SumopodModelQuota(
        model_name="m-bad", display_name="Bad", initial_balance=-5,
        calibrated_credit_usd=10.0, spend_at_calibration_usd=5.0,
        latest_key_spend_usd=2.0, last_response_cost_usd=0.1,
        total_cost_usd=0.5, calibrated_at=now, updated_at=now,
    ))
    db.commit()
    report = reconcile_meters(db)
    assert report["status"] == "warning"
    assert report["hermes_admin_usage"]["ok"] is False
    assert report["hermes_admin_usage"]["mismatched_users_count"] == 1
    assert report["sumopod_meters"]["anomalies_count"] == 1
    issues = report["sumopod_meters"]["anomalies"][0]["issues"]
    assert "negative_token_balance" in issues
    assert "key_spend_regressed" in issues
    assert report["reservations"]["ok"] is False
    assert report["reservations"]["missing_usage_count"] == 1
    assert report["reservations"]["missing_transaction_count"] == 1
    assert report["reservations"]["stale_pending_count"] == 1


def test_metrics_registry_and_cache():
    metrics.reset()
    metrics.inc("demo_counter", 2)
    metrics.inc("demo_counter", 1.5)
    metrics.observe("demo_latency", 0.5)
    metrics.observe("demo_latency", 1.5)
    snap = metrics.snapshot()
    assert snap["counters"]["demo_counter"] == 3.5
    assert snap["observations"]["demo_latency"]["count"] == 2
    assert snap["observations"]["demo_latency"]["avg"] == 1.0

    from app.services.media_cache import TTLCache

    cache = TTLCache(maxsize=2, ttl_seconds=60, name="demo")
    assert cache.get("x") is None
    cache.set("x", 1)
    assert cache.get("x") == 1
    snap = metrics.snapshot()
    assert snap["counters"]["cache_miss.demo"] == 1
    assert snap["counters"]["cache_hit.demo"] == 1
