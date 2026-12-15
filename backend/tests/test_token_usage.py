"""Tes pencatatan dan statistik token historis."""

import uuid
from datetime import timedelta

from fastapi.testclient import TestClient

from app.main import app
from app.models.database import Base, engine, SessionLocal
from app.models.token_usage import TokenUsage
from app.models.subscription import SubscriptionPlan, TokenTransaction, UserSubscription
from app.models.user import User
from app.services.auth_service import hash_password
from app.services.token_service import wit_now

client = TestClient(app)
PW = "password1234"


def _create_user(role="user"):
    Base.metadata.create_all(bind=engine)

    email = f"token-{uuid.uuid4().hex}@test.ac.id"
    db = SessionLocal()

    try:
        user = User(
            email=email,
            password_hash=hash_password(PW),
            role=role,
            status="active",
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return email, user.id
    finally:
        db.close()


def _login(email):
    response = client.post(
        "/api/v1/auth/login",
        data={"username": email, "password": PW},
    )
    assert response.status_code == 200, response.text

    return {
        "Authorization": f"Bearer {response.json()['access_token']}"
    }


def _grant_starter(user_id):
    """Beri paket starter aktif agar daily_limit bukan 0."""
    db = SessionLocal()
    try:
        plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.code == "starter").first()
        if plan is None:
            plan = SubscriptionPlan(
                id=str(uuid.uuid4()), code="starter", name="Starter",
                token_amount=100000, daily_token_limit=75000,
                duration_days=30, sort_order=1, is_active=True,
            )
            db.add(plan)
            db.flush()
        now_wit = wit_now()
        db.add(UserSubscription(
            id=str(uuid.uuid4()), user_id=user_id, plan_id=plan.id,
            status="active", daily_token_limit=75000,
            current_period_start=now_wit - timedelta(days=1),
            current_period_end=now_wit + timedelta(days=29),
        ))
        db.commit()
    finally:
        db.close()


def _insert_usage(user_id, prompt=100, completion=50, total=150):
    db = SessionLocal()

    try:
        db.add(
            TokenUsage(
                user_id=user_id,
                skill="academic",
                prompt_tokens=prompt,
                completion_tokens=completion,
                total_tokens=total,
                # Statistik historis tidak otomatis menjadi kuota paket.
                package_tokens=0,
            )
        )
        db.commit()
    finally:
        db.close()


def test_stats_contains_total_tokens():
    admin_email, _ = _create_user(role="admin")
    headers = _login(admin_email)

    before = client.get(
        "/api/v1/admin/stats",
        headers=headers,
    )
    assert before.status_code == 200, before.text

    email, user_id = _create_user()
    _insert_usage(user_id)

    after = client.get(
        "/api/v1/admin/stats",
        headers=headers,
    )

    assert after.status_code == 200, after.text
    assert (
        after.json()["total_tokens"] - before.json()["total_tokens"]
        == 150
    )


def test_tokens_per_user():
    admin_email, _ = _create_user(role="admin")
    headers = _login(admin_email)

    email, user_id = _create_user()
    _grant_starter(user_id)
    _insert_usage(user_id)

    response = client.get(
        "/api/v1/admin/tokens",
        headers=headers,
    )

    assert response.status_code == 200, response.text
    rows = response.json()

    target = next(
        (row for row in rows if row["email"] == email),
        None,
    )

    assert target is not None
    assert target["total_tokens"] == 150
    assert target["prompt_tokens"] == 100
    assert target["completion_tokens"] == 50
    assert target["requests"] == 1

    # Statistik historis dan kuota paket harian harus terpisah.
    assert target["daily_used"] == 0
    assert target["daily_limit"] == 75000


def test_tokens_summary():
    admin_email, _ = _create_user(role="admin")
    headers = _login(admin_email)

    before = client.get(
        "/api/v1/admin/tokens/summary?days=30",
        headers=headers,
    )
    assert before.status_code == 200, before.text

    _, user_id = _create_user()
    _insert_usage(user_id)

    after = client.get(
        "/api/v1/admin/tokens/summary?days=30",
        headers=headers,
    )

    assert after.status_code == 200, after.text
    data = after.json()

    assert data["total_all_time"] - before.json()["total_all_time"] == 150
    assert isinstance(data["per_day"], list)


def test_tokens_require_admin():
    user_email, _ = _create_user(role="user")
    headers = _login(user_email)

    response = client.get(
        "/api/v1/admin/tokens",
        headers=headers,
    )

    assert response.status_code == 403



def test_admin_token_transaction_history_filters_and_paginates():
    admin_email, _ = _create_user(role="admin")
    admin_headers = _login(admin_email)

    email, user_id = _create_user()
    _, other_user_id = _create_user()

    db = SessionLocal()
    try:
        db.add_all([
            TokenTransaction(
                user_id=user_id,
                transaction_type="topup",
                amount=1000,
                balance_after=1000,
                reference="history-test-topup",
                description="Top Up pertama",
            ),
            TokenTransaction(
                user_id=user_id,
                transaction_type="usage",
                amount=-150,
                balance_after=850,
                reference="history-test-usage",
                description="Pemakaian aktual",
            ),
            TokenTransaction(
                user_id=other_user_id,
                transaction_type="topup",
                amount=500,
                balance_after=500,
                reference="history-test-other",
                description="Top Up pengguna lain",
            ),
        ])
        db.commit()
    finally:
        db.close()

    response = client.get(
        "/api/v1/admin/tokens/history",
        headers=admin_headers,
        params={"user_id": user_id, "limit": 1, "offset": 0},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["total"] == 2
    assert len(data["items"]) == 1
    assert data["limit"] == 1
    assert data["items"][0]["email"] == email

    usage_response = client.get(
        "/api/v1/admin/tokens/history",
        headers=admin_headers,
        params={"user_id": user_id, "transaction_type": "usage"},
    )
    assert usage_response.status_code == 200, usage_response.text
    usage_data = usage_response.json()
    assert usage_data["total"] == 1

    usage = usage_data["items"][0]
    assert usage["transaction_type"] == "usage"
    assert usage["amount"] == -150
    assert usage["amount_semantics"] == "actual_usage"
    assert usage["balance_after"] == 850
    assert usage["reservation_id"] is None


def test_token_transaction_history_requires_admin():
    user_email, _ = _create_user(role="user")
    response = client.get(
        "/api/v1/admin/tokens/history",
        headers=_login(user_email),
    )
    assert response.status_code == 403


def test_token_transaction_history_validates_pagination():
    admin_email, _ = _create_user(role="admin")
    headers = _login(admin_email)

    too_many = client.get(
        "/api/v1/admin/tokens/history",
        headers=headers,
        params={"limit": 201},
    )
    assert too_many.status_code == 422

    negative_offset = client.get(
        "/api/v1/admin/tokens/history",
        headers=headers,
        params={"offset": -1},
    )
    assert negative_offset.status_code == 422
