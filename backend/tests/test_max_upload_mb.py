from datetime import datetime, timedelta
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.database import Base
from app.models.subscription import SubscriptionPlan, UserSubscription
from app.services._max_upload_mb import (
    DEFAULT_MAX_UPLOAD_MB,
    get_user_max_upload_mb,
)
from app.services.quota_service import WIT

PLAN_LIMITS = {
    "starter": 5,
    "regular": 10,
    "professional": 15,
    "business": 20,
}


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _now():
    return datetime.now(WIT).replace(tzinfo=None)


def _make_plan(db, code, max_upload_mb=10, is_active=True):
    plan = SubscriptionPlan(
        id=str(uuid.uuid4()),
        code=code,
        name=code.title(),
        token_amount=1000,
        daily_token_limit=1000,
        duration_days=30,
        max_upload_mb=max_upload_mb,
        is_active=is_active,
    )
    db.add(plan)
    db.flush()
    return plan


def _subscribe(
    db,
    user_id,
    plan,
    *,
    status="active",
    start=None,
    end=None,
):
    now = _now()
    sub = UserSubscription(
        id=str(uuid.uuid4()),
        user_id=user_id,
        plan_id=plan.id,
        status=status,
        daily_token_limit=1000,
        current_period_start=start or (now - timedelta(days=1)),
        current_period_end=end or (now + timedelta(days=29)),
    )
    db.add(sub)
    db.flush()
    return sub


def test_default_without_subscription_is_5_mb(db):
    assert DEFAULT_MAX_UPLOAD_MB == 5
    assert get_user_max_upload_mb(db, str(uuid.uuid4())) == 5


@pytest.mark.parametrize("code,expected", sorted(PLAN_LIMITS.items()))
def test_plan_limits(db, code, expected):
    uid = str(uuid.uuid4())
    _subscribe(db, uid, _make_plan(db, code, max_upload_mb=expected))
    assert get_user_max_upload_mb(db, uid) == expected


def test_expired_subscription_falls_back_to_5_mb(db):
    uid = str(uuid.uuid4())
    now = _now()
    _subscribe(
        db,
        uid,
        _make_plan(db, "business", max_upload_mb=20),
        start=now - timedelta(days=40),
        end=now - timedelta(days=1),
    )
    assert get_user_max_upload_mb(db, uid) == 5


def test_future_subscription_falls_back_to_5_mb(db):
    uid = str(uuid.uuid4())
    now = _now()
    _subscribe(
        db,
        uid,
        _make_plan(db, "professional", max_upload_mb=15),
        start=now + timedelta(days=1),
        end=now + timedelta(days=30),
    )
    assert get_user_max_upload_mb(db, uid) == 5


def test_inactive_subscription_status_falls_back_to_5_mb(db):
    uid = str(uuid.uuid4())
    _subscribe(
        db,
        uid,
        _make_plan(db, "regular", max_upload_mb=10),
        status="cancelled",
    )
    assert get_user_max_upload_mb(db, uid) == 5


def test_inactive_plan_falls_back_to_5_mb(db):
    uid = str(uuid.uuid4())
    _subscribe(
        db,
        uid,
        _make_plan(db, "business", max_upload_mb=20, is_active=False),
    )
    assert get_user_max_upload_mb(db, uid) == 5


def test_latest_ending_active_subscription_wins(db):
    uid = str(uuid.uuid4())
    now = _now()
    _subscribe(
        db,
        uid,
        _make_plan(db, "starter", max_upload_mb=5),
        start=now - timedelta(days=1),
        end=now + timedelta(days=2),
    )
    _subscribe(
        db,
        uid,
        _make_plan(db, "business", max_upload_mb=20),
        start=now - timedelta(days=1),
        end=now + timedelta(days=20),
    )
    assert get_user_max_upload_mb(db, uid) == 20
