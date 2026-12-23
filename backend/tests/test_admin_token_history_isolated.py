"""Pengujian terisolasi soft-delete riwayat transaksi dan proteksi admin."""

import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.dependencies import get_current_user
from app.main import app
from app.models.admin_action_log import AdminActionLog
from app.models.database import Base, get_db
from app.models.rate_limit import LoginRateLimitAttempt
from app.models.subscription import TokenTransaction, TokenWallet
from app.models.user import User
from app.services.auth_service import hash_password
from app.services.token_service import utc_now

fd, DB_PATH = tempfile.mkstemp(prefix="omai-history-admin-", suffix=".db")
os.close(fd)
engine = create_engine(
    f"sqlite:///{DB_PATH}",
    connect_args={"check_same_thread": False},
)
Session = sessionmaker(bind=engine, autoflush=False)

ADMIN_PASSWORD = "OMAI-Test-History-Admin-2026"
identity = {"user": None}


def override_current_user():
    return identity["user"]


def override_get_db():
    db = Session()
    try:
        yield db
    finally:
        db.close()


class AdminTokenHistoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Base.metadata.create_all(bind=engine)
        cls.previous_overrides = app.dependency_overrides.copy()
        app.dependency_overrides[get_current_user] = override_current_user
        app.dependency_overrides[get_db] = override_get_db
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        app.dependency_overrides.clear()
        app.dependency_overrides.update(cls.previous_overrides)
        engine.dispose()
        Path(DB_PATH).unlink(missing_ok=True)

    def setUp(self):
        self.db = Session()
        self.db.query(AdminActionLog).delete()
        self.db.query(LoginRateLimitAttempt).delete()
        self.db.query(TokenTransaction).delete()
        self.db.query(TokenWallet).delete()
        self.db.query(User).delete()
        self.db.commit()

        self.admin = User(
            id=str(uuid.uuid4()),
            email=f"admin-{uuid.uuid4()}@example.invalid",
            password_hash=hash_password(ADMIN_PASSWORD),
            full_name="Admin History",
            role="admin",
            status="active",
            is_active=True,
        )
        self.user = User(
            id=str(uuid.uuid4()),
            email=f"user-{uuid.uuid4()}@example.invalid",
            password_hash="test-only",
            full_name="Pengguna History",
            role="user",
            status="active",
            is_active=True,
        )
        self.db.add_all([self.admin, self.user])
        self.db.add(TokenWallet(user_id=self.user.id, topup_balance=500))
        self.db.commit()
        identity["user"] = self.admin

    def tearDown(self):
        self.db.close()

    def _tx(self, *, deleted_at=None, amount=-25):
        tx = TokenTransaction(
            id=str(uuid.uuid4()),
            user_id=self.user.id,
            transaction_type="usage",
            amount=amount,
            balance_after=500 + amount,
            reference=f"ref-{uuid.uuid4().hex[:12]}",
            description="uji",
            created_at=utc_now(),
            deleted_at=deleted_at,
        )
        self.db.add(tx)
        self.db.commit()
        return tx

    def _fresh(self):
        db = Session()
        self.addCleanup(db.close)
        return db

    def test_history_hides_soft_deleted_rows(self):
        active = self._tx()
        self._tx(deleted_at=utc_now())

        response = self.client.get("/api/v1/admin/tokens/history")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["total"], 1)
        self.assertEqual([item["id"] for item in body["items"]], [active.id])

    def test_delete_selected_soft_deletes_and_writes_audit(self):
        first = self._tx()
        second = self._tx()

        bad = self.client.post(
            "/api/v1/admin/tokens/history/delete",
            json={
                "transaction_ids": [first.id, second.id],
                "admin_password": "salah",
            },
        )
        self.assertEqual(bad.status_code, 401)

        ok = self.client.post(
            "/api/v1/admin/tokens/history/delete",
            json={
                "transaction_ids": [first.id, second.id],
                "admin_password": ADMIN_PASSWORD,
            },
        )
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertEqual(ok.json()["deleted_count"], 2)

        db = self._fresh()
        rows = (
            db.query(TokenTransaction)
            .filter(TokenTransaction.id.in_([first.id, second.id]))
            .all()
        )
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row.deleted_at is not None for row in rows))

        logs = db.query(AdminActionLog).all()
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0].action, "token_history_delete")
        self.assertEqual(logs[0].admin_user_id, self.admin.id)
        detail = json.loads(logs[0].detail)
        self.assertEqual(detail["deleted_count"], 2)
        self.assertEqual(
            sorted(detail["transaction_ids"]), sorted([first.id, second.id])
        )

        again = self.client.post(
            "/api/v1/admin/tokens/history/delete",
            json={
                "transaction_ids": [first.id],
                "admin_password": ADMIN_PASSWORD,
            },
        )
        self.assertEqual(again.status_code, 404)

    def test_delete_all_only_soft_deletes_active_rows(self):
        active_one = self._tx()
        active_two = self._tx()
        already = self._tx(deleted_at=utc_now())

        response = self.client.post(
            "/api/v1/admin/tokens/history/delete-all",
            json={"admin_password": ADMIN_PASSWORD},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["deleted_count"], 2)

        db = self._fresh()
        rows = {
            row.id: row
            for row in db.query(TokenTransaction)
            .filter(
                TokenTransaction.id.in_(
                    [active_one.id, active_two.id, already.id]
                )
            )
            .all()
        }
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(row.deleted_at is not None for row in rows.values()))
        logs = db.query(AdminActionLog).all()
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0].action, "token_history_delete_all")
        self.assertEqual(json.loads(logs[0].detail)["deleted_count"], 2)

    def test_wrong_password_locks_after_five_attempts(self):
        tx = self._tx()
        for _ in range(5):
            response = self.client.post(
                "/api/v1/admin/tokens/history/delete-all",
                json={"admin_password": "salah"},
            )
            self.assertEqual(response.status_code, 401)

        locked = self.client.post(
            "/api/v1/admin/tokens/history/delete-all",
            json={"admin_password": ADMIN_PASSWORD},
        )
        self.assertEqual(locked.status_code, 429)
        self.assertEqual(locked.headers.get("Retry-After"), "900")

        db = self._fresh()
        row = db.get(TokenTransaction, tx.id)
        self.assertIsNotNone(row)
        self.assertIsNone(row.deleted_at)
        self.assertEqual(db.query(AdminActionLog).count(), 0)

    def test_successful_password_clears_failures(self):
        self._tx()
        for _ in range(4):
            response = self.client.post(
                "/api/v1/admin/tokens/history/delete-all",
                json={"admin_password": "salah"},
            )
            self.assertEqual(response.status_code, 401)

        ok = self.client.post(
            "/api/v1/admin/tokens/history/delete-all",
            json={"admin_password": ADMIN_PASSWORD},
        )
        self.assertEqual(ok.status_code, 200, ok.text)

        db = self._fresh()
        self.assertEqual(
            db.query(LoginRateLimitAttempt)
            .filter(LoginRateLimitAttempt.key_hash.like("%"))
            .count(),
            0,
        )

        self._tx()
        for _ in range(5):
            failed = self.client.post(
                "/api/v1/admin/tokens/history/delete-all",
                json={"admin_password": "salah"},
            )
            self.assertEqual(failed.status_code, 401)
        locked = self.client.post(
            "/api/v1/admin/tokens/history/delete-all",
            json={"admin_password": ADMIN_PASSWORD},
        )
        self.assertEqual(locked.status_code, 429)


if __name__ == "__main__":
    unittest.main()
