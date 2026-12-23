"""Pengujian terisolasi endpoint admin antrean tindak lanjut Telegram Pusat."""

import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.dependencies import get_current_user
from app.main import app
from app.models.database import Base, get_db
from app.models.subscription import TokenWallet
from app.models.telegram_followup_job import TelegramFollowupJob
from app.models.token_reservation import TokenReservation
from app.models.user import User
from app.services.auth_service import hash_password

fd, DB_PATH = tempfile.mkstemp(prefix="omai-followup-admin-", suffix=".db")
os.close(fd)
engine = create_engine(
    f"sqlite:///{DB_PATH}",
    connect_args={"check_same_thread": False},
)
Session = sessionmaker(bind=engine, autoflush=False)

ADMIN_PASSWORD = "OMAI-Test-Followup-Admin-2026"
identity = {"user": None}


def override_current_user():
    return identity["user"]


def override_get_db():
    db = Session()
    try:
        yield db
    finally:
        db.close()


class TelegramFollowupAdminTests(unittest.TestCase):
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
        self.db.query(TelegramFollowupJob).delete()
        self.db.query(TokenReservation).delete()
        self.db.query(TokenWallet).delete()
        self.db.query(User).delete()
        self.db.commit()

        self.admin = User(
            id=str(uuid.uuid4()),
            email=f"admin-{uuid.uuid4()}@example.invalid",
            password_hash=hash_password(ADMIN_PASSWORD),
            full_name="Admin Followup",
            role="admin",
            status="active",
            is_active=True,
        )
        self.user = User(
            id=str(uuid.uuid4()),
            email=f"user-{uuid.uuid4()}@example.invalid",
            password_hash="test-only",
            full_name="Pengguna Followup",
            role="user",
            status="active",
            is_active=True,
        )
        self.db.add_all([self.admin, self.user])
        self.db.add(
            TokenWallet(
                user_id=self.user.id,
                topup_balance=100,
            )
        )
        self.db.commit()
        identity["user"] = self.admin

    def tearDown(self):
        self.db.close()

    def _job(self, **overrides):
        payload = {"chosen": "Ringkas", "file_name": "uji.pdf"}
        payload.update(overrides.pop("payload", {}))
        job = TelegramFollowupJob(
            id=overrides.pop("id", str(uuid.uuid4())),
            callback_id=overrides.pop(
                "callback_id", f"cb-{uuid.uuid4().hex[:24]}"
            ),
            user_id=overrides.pop("user_id", self.user.id),
            chat_id="7001",
            file_id="abcdef12",
            option_index=1,
            status=overrides.pop("status", "failed"),
            attempts=overrides.pop("attempts", 1),
            payload_json=json.dumps(payload),
            error_code=overrides.pop("error_code", "chat_failed"),
            **overrides,
        )
        self.db.add(job)
        self.db.commit()
        return job

    def test_list_shows_jobs_counts_and_retry_eligibility(self):
        failed = self._job(
            status="failed",
            payload={"res_ref": "telegram-central:fu:ref1"},
        )
        self._job(status="completed", payload={"res_ref": "telegram-central:fu:ref2"})
        blocking = TokenReservation(
            id=str(uuid.uuid4()),
            user_id=self.user.id,
            reserved_topup=50,
            actual_tokens=10,
            status="completed",
            reference="telegram-central:fu:ref1",
            description="uji",
        )
        self.db.add(blocking)
        self.db.commit()

        response = self.client.get("/api/v1/admin/telegram-central/followup-jobs")
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["count"], 2)
        self.assertEqual(body["counts"].get("failed"), 1)
        self.assertEqual(body["counts"].get("completed"), 1)
        item = next(row for row in body["items"] if row["id"] == failed.id)
        self.assertFalse(item["retry_allowed"])
        self.assertFalse(item["close_allowed"])
        self.assertEqual(item["file_name"], "uji.pdf")

        invalid = self.client.get(
            "/api/v1/admin/telegram-central/followup-jobs",
            params={"status_filter": "unknown"},
        )
        self.assertEqual(invalid.status_code, 400)

    def test_retry_resets_and_schedules_job(self):
        job = self._job(
            status="failed",
            payload={"res_ref": "telegram-central:fu:ref3"},
        )
        bad = self.client.post(
            f"/api/v1/admin/telegram-central/followup-jobs/{job.id}/retry",
            json={"admin_password": "salah"},
        )
        self.assertEqual(bad.status_code, 401)

        with patch(
            "app.api.routes_telegram_central._schedule_followup_job"
        ) as schedule_mock:
            ok = self.client.post(
                f"/api/v1/admin/telegram-central/followup-jobs/{job.id}/retry",
                json={"admin_password": ADMIN_PASSWORD},
            )
        self.assertEqual(ok.status_code, 200, ok.text)
        schedule_mock.assert_called_once_with(job.id)
        refreshed = Session().get(TelegramFollowupJob, job.id)
        self.assertEqual(refreshed.status, "pending")
        self.assertEqual(refreshed.attempts, 0)

    def test_retry_blocked_when_reservation_has_actual_tokens(self):
        job = self._job(payload={"res_ref": "telegram-central:fu:ref4"})
        self.db.add(
            TokenReservation(
                id=str(uuid.uuid4()),
                user_id=self.user.id,
                reserved_topup=50,
                actual_tokens=7,
                status="completed",
                reference="telegram-central:fu:ref4",
                description="uji",
            )
        )
        self.db.commit()
        response = self.client.post(
            f"/api/v1/admin/telegram-central/followup-jobs/{job.id}/retry",
            json={"admin_password": ADMIN_PASSWORD},
        )
        self.assertEqual(response.status_code, 409)
        self.assertIn("penagihan ganda", response.json()["detail"])

    def test_close_releases_pending_reservation_and_marks_failed(self):
        job = self._job(
            status="needs_review",
            payload={"res_ref": "telegram-central:fu:ref5"},
        )
        reservation = TokenReservation(
            id=str(uuid.uuid4()),
            user_id=self.user.id,
            reserved_topup=40,
            actual_tokens=0,
            status="pending",
            reference="telegram-central:fu:ref5",
            description="uji",
        )
        self.db.add(reservation)
        self.db.commit()

        response = self.client.post(
            f"/api/v1/admin/telegram-central/followup-jobs/{job.id}/close",
            json={"admin_password": ADMIN_PASSWORD},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "failed")
        self.assertIn("reservasi tertunda", response.json()["detail"])

        check = Session()
        try:
            refreshed_job = check.get(TelegramFollowupJob, job.id)
            refreshed_res = check.get(TokenReservation, reservation.id)
            wallet = (
                check.query(TokenWallet)
                .filter(TokenWallet.user_id == self.user.id)
                .one()
            )
            self.assertEqual(refreshed_job.status, "failed")
            self.assertEqual(refreshed_job.error_code, "closed_by_admin")
            self.assertEqual(refreshed_res.status, "cancelled")
            self.assertEqual(wallet.topup_balance, 140)
        finally:
            check.close()


if __name__ == "__main__":
    unittest.main()
