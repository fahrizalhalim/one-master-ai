"""Tes anti-alert palsu dan tampilan meteran Sumopod."""

import os
import tempfile
import unittest
import uuid
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.main  # noqa: F401 - mendaftarkan seluruh model
from app.api.dependencies import get_current_user
from app.main import app
from app.models.database import Base, get_db
from app.models.sumopod_model_quota import SumopodModelQuota
from app.models.token_usage import TokenUsage
from app.models.user import User
from app.services import telegram_monitor_service as monitor

NOW = datetime(2026, 12, 23, 10, 0, 0)


def _quota(model_name, **kwargs):
    defaults = {
        "display_name": model_name,
        "initial_balance": 0,
        "calibrated_credit_usd": 0.0,
        "spend_at_calibration_usd": 0.0,
        "latest_key_spend_usd": 0.0,
        "last_response_cost_usd": 0.0,
        "total_cost_usd": 0.0,
        "calibrated_at": NOW,
        "updated_at": NOW,
    }
    defaults.update(kwargs)
    return SumopodModelQuota(model_name=model_name, **defaults)


class SumopodMonitorTests(unittest.IsolatedAsyncioTestCase):
    async def test_unconfigured_row_does_not_trigger_low_credit_alert(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(bind=engine)
        db = sessionmaker(bind=engine)()
        db.add(_quota(
            "glm-5.3-flash",
            calibrated_credit_usd=0.0,
            spend_at_calibration_usd=17.9432,
            latest_key_spend_usd=25.8811,
        ))
        db.commit()
        state = {}
        with patch.dict(os.environ, {
            "SUMOPOD_LOW_CREDIT_USD": "1.0",
            "SUMOPOD_LOW_TOKENS": "50000",
        }), patch.object(
            monitor, "_send_superadmin_telegram_alert", return_value=True
        ) as send_mock:
            sent = await monitor._check_and_notify_sumopod_quota(
                db, [123], state, NOW
            )
        self.assertEqual(sent, 0)
        send_mock.assert_not_called()
        self.assertNotIn("glm-5.3-flash", state.get("sumopod_alerts", {}))
        db.close()

    async def test_configured_row_alerts_and_respects_cooldown(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(bind=engine)
        db = sessionmaker(bind=engine)()
        row = _quota(
            "claude-haiku-5-5",
            display_name="Model Utama Sumopod",
            calibrated_credit_usd=2.0,
            spend_at_calibration_usd=25.0,
            latest_key_spend_usd=26.5,
        )
        db.add(row)
        db.commit()
        state = {}
        with patch.dict(os.environ, {
            "SUMOPOD_LOW_CREDIT_USD": "1.0",
            "SUMOPOD_LOW_TOKENS": "50000",
        }), patch.object(
            monitor, "_send_superadmin_telegram_alert", return_value=True
        ) as send_mock:
            sent = await monitor._check_and_notify_sumopod_quota(
                db, [123], state, NOW
            )
            self.assertEqual(sent, 1)
            self.assertEqual(send_mock.call_count, 1)
            self.assertIn("claude-haiku-5-5", state["sumopod_alerts"])

            sent_again = await monitor._check_and_notify_sumopod_quota(
                db, [123], state, NOW
            )
            self.assertEqual(sent_again, 0)
            self.assertEqual(send_mock.call_count, 1)
        db.close()


class SumopodAdminViewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fd, cls.db_path = tempfile.mkstemp(
            prefix="omai-sumopod-admin-", suffix=".db"
        )
        os.close(cls.fd)
        cls.engine = create_engine(
            f"sqlite:///{cls.db_path}",
            connect_args={"check_same_thread": False},
        )
        cls.Session = sessionmaker(bind=cls.engine, autoflush=False)
        Base.metadata.create_all(bind=cls.engine)
        cls.admin = User(
            id=str(uuid.uuid4()),
            email=f"admin-{uuid.uuid4()}@example.invalid",
            password_hash="test-only",
            full_name="Admin Sumopod",
            role="admin",
            status="active",
            is_active=True,
        )
        cls.previous_overrides = app.dependency_overrides.copy()

        def override_user():
            return cls.admin

        def override_db():
            db = cls.Session()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_current_user] = override_user
        app.dependency_overrides[get_db] = override_db
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        app.dependency_overrides.clear()
        app.dependency_overrides.update(cls.previous_overrides)
        cls.engine.dispose()
        Path(cls.db_path).unlink(missing_ok=True)

    def setUp(self):
        db = self.Session()
        db.query(SumopodModelQuota).delete()
        db.query(TokenUsage).delete()
        db.add_all([
            _quota(
                "unconfigured-model",
                calibrated_credit_usd=0.0,
                spend_at_calibration_usd=17.0,
                latest_key_spend_usd=18.0,
            ),
            _quota(
                "overused-model",
                initial_balance=100,
                calibrated_credit_usd=0.0,
                spend_at_calibration_usd=25.0,
                latest_key_spend_usd=26.0,
            ),
            TokenUsage(
                user_id=str(uuid.uuid4()),
                model="overused-model",
                total_tokens=150,
                created_at=datetime(2026, 12, 23, 10, 0, 0),
            ),
        ])
        db.commit()
        db.close()

    def test_unconfigured_and_overused_rows_never_show_negative(self):
        response = self.client.get("/api/v1/admin/sumopod-models")
        self.assertEqual(response.status_code, 200, response.text)
        models = {
            item["model_name"]: item
            for item in response.json()["models"]
        }

        unconfigured = models["unconfigured-model"]
        self.assertFalse(unconfigured["tokens_calibrated"])
        self.assertFalse(unconfigured["credit_calibrated"])
        self.assertFalse(unconfigured["is_configured"])
        self.assertEqual(unconfigured["remaining_tokens"], 0)
        self.assertEqual(unconfigured["remaining_credit_usd"], 0.0)

        overused = models["overused-model"]
        self.assertTrue(overused["tokens_calibrated"])
        self.assertFalse(overused["credit_calibrated"])
        self.assertTrue(overused["is_configured"])
        self.assertEqual(overused["remaining_tokens"], 0)
        self.assertEqual(overused["remaining_credit_usd"], 0.0)
        self.assertEqual(overused["used_tokens_since_calibration"], 150)


if __name__ == "__main__":
    unittest.main()
