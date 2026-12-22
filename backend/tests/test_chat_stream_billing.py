import os
import tempfile
import time
import uuid
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

fd, db_path = tempfile.mkstemp(prefix="one_master_chat_stream_", suffix=".db")
os.close(fd)

from app.api.dependencies import get_current_user
from app.main import app
from app.models.conversation import Conversation, Message
from app.models.database import Base, get_db
from app.models.subscription import (
    SubscriptionPlan,
    TokenWallet,
    UserSubscription,
)
from app.models.token_reservation import TokenReservation
from app.models.token_reservation_result import TokenReservationResult
from app.models.token_usage import TokenUsage
from app.models.user import User
from app.services.token_service import wit_now
from app.services.token_counter import estimate_tokens as real_estimate_tokens

engine = create_engine(
    f"sqlite:///{db_path}",
    connect_args={"check_same_thread": False},
)
Session = sessionmaker(bind=engine, autoflush=False)


class ChatStreamBillingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Base.metadata.create_all(bind=engine)

    @classmethod
    def tearDownClass(cls):
        engine.dispose()
        Path(db_path).unlink(missing_ok=True)

    def setUp(self):
        self._previous_dependency_overrides = app.dependency_overrides.copy()
        self.db = Session()
        self.user = User(
            id=str(uuid.uuid4()),
            email=f"stream-billing-{uuid.uuid4()}@example.invalid",
            password_hash="not-a-real-password",
            full_name="Pengguna Stream",
            profession="umum",
            role="user",
            status="active",
            is_active=True,
        )
        self.db.add(self.user)
        self.db.flush()
        self.db.add(TokenWallet(user_id=self.user.id, topup_balance=5000))

        plan = (
            self.db.query(SubscriptionPlan)
            .filter(SubscriptionPlan.code == "starter")
            .first()
        )
        if plan is None:
            plan = SubscriptionPlan(
                id=str(uuid.uuid4()),
                code="starter",
                name="Starter",
                token_amount=100000,
                daily_token_limit=75000,
                duration_days=30,
                sort_order=1,
                is_active=True,
            )
            self.db.add(plan)
            self.db.flush()
        now_wit = wit_now()
        self.db.add(
            UserSubscription(
                id=str(uuid.uuid4()),
                user_id=self.user.id,
                plan_id=plan.id,
                status="active",
                daily_token_limit=75000,
                current_period_start=now_wit - timedelta(days=1),
                current_period_end=now_wit + timedelta(days=29),
            )
        )
        self.db.commit()

        def override_db():
            yield self.db

        def override_user():
            return self.user

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_current_user] = override_user
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        app.dependency_overrides.clear()
        app.dependency_overrides.update(self._previous_dependency_overrides)
        self.db.close()

    @staticmethod
    def _events(response):
        import json

        events = []
        for raw in response.text.split("\n\n"):
            for line in raw.split("\n"):
                if line.startswith("data: "):
                    events.append(json.loads(line[6:]))
        return events

    def _topup_balance(self):
        self.db.expire_all()
        return (
            self.db.query(TokenWallet)
            .filter_by(user_id=self.user.id)
            .one()
            .topup_balance
        )

    def test_stream_uses_reserved_output_and_settles_actual_meta(self):
        captured = {}

        def fake_stream(**kwargs):
            captured.update(kwargs)
            yield "Halo "
            yield "dunia"
            yield {
                "__meta__": True,
                "answer": "Halo dunia",
                "prompt_tokens": 120,
                "completion_tokens": 30,
                "provider": "openrouter",
                "model": "openrouter/free",
                "provider_route": "primary",
            }

        with patch(
            "app.services.master_agent.master_agent_stream", fake_stream
        ), patch("app.api.routes_chat.estimate_tokens", lambda _: 100):
            response = self.client.post(
                "/api/v1/chat/stream", json={"message": "Halo"}
            )

        self.assertEqual(response.status_code, 200, response.text)
        events = self._events(response)
        deltas = [e["delta"] for e in events if "delta" in e]
        self.assertEqual("".join(deltas), "Halo dunia")
        done = next(e for e in events if e.get("done"))
        self.assertEqual(done["answer"], "Halo dunia")
        self.assertEqual(done["provider"], "openrouter")
        self.assertEqual(done["model"], "openrouter/free")

        # Saham wallet 5000, estimasi prompt 100 -> batas output reservasi
        # 4900, bukan 8192 default endpoint stream.
        self.assertEqual(captured["max_output_tokens"], 4900)

        self.db.expire_all()
        reservation = (
            self.db.query(TokenReservation)
            .filter_by(user_id=self.user.id)
            .one()
        )
        self.assertEqual(reservation.status, "completed")
        self.assertEqual(reservation.actual_tokens, 150)

        usage = (
            self.db.query(TokenUsage)
            .filter_by(reservation_id=reservation.id)
            .one()
        )
        self.assertEqual(
            (usage.prompt_tokens, usage.completion_tokens, usage.total_tokens),
            (120, 30, 150),
        )
        self.assertEqual(usage.model, "openrouter/free")

        stored = self.db.get(TokenReservationResult, reservation.id)
        self.assertIsNotNone(stored)
        self.assertEqual(stored.status, "settled")
        self.assertEqual(stored.response_content, "Halo dunia")
        self.assertEqual(stored.total_tokens, 150)

        assistant = self.db.get(Message, stored.assistant_message_id)
        self.assertIsNotNone(assistant)
        self.assertEqual(assistant.content, "Halo dunia")
        self.assertEqual(
            self.db.query(Message)
            .filter_by(conversation_id=assistant.conversation_id)
            .count(),
            2,
        )
        # 5000 - 150 pemakaian aktual (bukan estimasi penuh 5000).
        self.assertEqual(self._topup_balance(), 4850)

    def test_stream_emits_initial_status_and_heartbeat_while_provider_slow(self):
        def fake_stream(**kwargs):
            yield "Halo"
            time.sleep(0.12)
            yield " dunia"
            yield {
                "__meta__": True,
                "answer": "Halo dunia",
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "provider": "aisumopod",
                "model": "model-uji",
                "provider_route": "primary",
            }

        with patch(
            "app.services.master_agent.master_agent_stream", fake_stream
        ), patch(
            "app.api.routes_chat.STREAM_HEARTBEAT_SECONDS", 0.03
        ), patch("app.api.routes_chat.estimate_tokens", lambda _: 100):
            response = self.client.post(
                "/api/v1/chat/stream", json={"message": "Halo"}
            )

        self.assertEqual(response.status_code, 200, response.text)
        events = self._events(response)
        statuses = [e["status"] for e in events if "status" in e]
        self.assertGreaterEqual(len(statuses), 2)
        self.assertTrue(any("Permintaan diterima" in s for s in statuses))
        self.assertTrue(any("Masih memproses" in s for s in statuses))
        self.assertEqual(
            "".join(e["delta"] for e in events if "delta" in e),
            "Halo dunia",
        )
        self.assertTrue(any(e.get("done") for e in events))

    @staticmethod
    def _estimate_patch(real_estimate_tokens):
        return patch(
            "app.api.routes_chat.estimate_tokens",
            side_effect=lambda text: (
                100 if len(str(text)) > 200 else real_estimate_tokens(text)
            ),
        )

    def test_stream_provider_error_charges_partial_estimate(self):
        def fake_stream(**kwargs):
            yield "sebagian"
            raise RuntimeError("provider mati")

        with patch(
            "app.services.master_agent.master_agent_stream", fake_stream
        ), self._estimate_patch(real_estimate_tokens):
            response = self.client.post(
                "/api/v1/chat/stream", json={"message": "Halo"}
            )

        self.assertEqual(response.status_code, 200, response.text)
        events = self._events(response)
        self.assertTrue(
            any("provider mati" in e.get("error", "") for e in events)
        )
        self.assertFalse(any(e.get("done") for e in events))

        expected_ct = real_estimate_tokens("sebagian")
        expected_total = 100 + expected_ct
        self.db.expire_all()
        reservation = (
            self.db.query(TokenReservation)
            .filter_by(user_id=self.user.id)
            .one()
        )
        self.assertEqual(reservation.status, "completed")
        self.assertEqual(reservation.actual_tokens, expected_total)

        usage = (
            self.db.query(TokenUsage)
            .filter_by(reservation_id=reservation.id)
            .one()
        )
        self.assertEqual(
            (usage.prompt_tokens, usage.completion_tokens, usage.total_tokens),
            (100, expected_ct, expected_total),
        )
        stored = self.db.get(TokenReservationResult, reservation.id)
        self.assertIsNotNone(stored)
        self.assertEqual(stored.status, "settled")
        self.assertEqual(stored.response_content, "sebagian")

        assistant = self.db.get(Message, stored.assistant_message_id)
        self.assertIsNotNone(assistant)
        self.assertEqual(assistant.content, "sebagian")
        self.assertEqual(self._topup_balance(), 5000 - expected_total)

    def test_stream_missing_meta_charges_estimated_usage(self):
        def fake_stream(**kwargs):
            yield "tanpa metadata"

        with patch(
            "app.services.master_agent.master_agent_stream", fake_stream
        ), self._estimate_patch(real_estimate_tokens):
            response = self.client.post(
                "/api/v1/chat/stream", json={"message": "Halo"}
            )

        events = self._events(response)
        self.assertTrue(
            any("Metadata pemakaian token" in e.get("error", "") for e in events)
        )
        self.assertFalse(any(e.get("done") for e in events))
        expected_ct = real_estimate_tokens("tanpa metadata")
        expected_total = 100 + expected_ct

        self.db.expire_all()
        reservation = (
            self.db.query(TokenReservation)
            .filter_by(user_id=self.user.id)
            .one()
        )
        self.assertEqual(reservation.status, "completed")
        self.assertEqual(reservation.actual_tokens, expected_total)
        stored = self.db.get(TokenReservationResult, reservation.id)
        self.assertIsNotNone(stored)
        self.assertEqual(stored.response_content, "tanpa metadata")
        self.assertEqual(self._topup_balance(), 5000 - expected_total)

    def test_chat_definitive_provider_error_refunds(self):
        from app.services.master_agent import ProviderCallError

        def fake_agent(**kwargs):
            raise ProviderCallError(
                "ditolak", safe_to_refund=True, reason="http_400"
            )

        with patch(
            "app.api.routes_chat.master_agent", side_effect=fake_agent
        ), patch("app.api.routes_chat.estimate_tokens", lambda _: 100):
            response = self.client.post(
                "/api/v1/chat", json={"message": "Halo"}
            )

        self.assertEqual(response.status_code, 502, response.text)
        self.db.expire_all()
        reservation = (
            self.db.query(TokenReservation)
            .filter_by(user_id=self.user.id)
            .one()
        )
        self.assertEqual(reservation.status, "cancelled")
        self.assertEqual(self._topup_balance(), 5000)
        self.assertEqual(
            self.db.query(TokenUsage)
            .filter_by(user_id=self.user.id)
            .count(),
            0,
        )

    def test_chat_ambiguous_provider_error_charges_prompt_estimate(self):
        from app.services.master_agent import ProviderCallError

        def fake_agent(**kwargs):
            raise ProviderCallError(
                "timeout", safe_to_refund=False, reason="timeout"
            )

        with patch(
            "app.api.routes_chat.master_agent", side_effect=fake_agent
        ), patch("app.api.routes_chat.estimate_tokens", lambda _: 100):
            response = self.client.post(
                "/api/v1/chat", json={"message": "Halo"}
            )

        self.assertEqual(response.status_code, 502, response.text)
        self.assertIn("ditagihkan", response.json()["detail"])
        self.db.expire_all()
        reservation = (
            self.db.query(TokenReservation)
            .filter_by(user_id=self.user.id)
            .one()
        )
        self.assertEqual(reservation.status, "completed")
        self.assertEqual(reservation.actual_tokens, 100)
        usage = (
            self.db.query(TokenUsage)
            .filter_by(reservation_id=reservation.id)
            .one()
        )
        self.assertEqual(
            (usage.prompt_tokens, usage.completion_tokens, usage.total_tokens),
            (100, 0, 100),
        )
        self.assertEqual(self._topup_balance(), 4900)

    def test_chat_unknown_error_holds_reservation_for_review_without_auto_refund(
        self,
    ):
        from datetime import datetime, timedelta

        from app.services.token_service import (
            purge_expired_token_reservations,
            utc_now,
        )

        def fake_agent(**kwargs):
            raise RuntimeError("ledakan tak dikenal")

        with patch(
            "app.api.routes_chat.master_agent", side_effect=fake_agent
        ), patch("app.api.routes_chat.estimate_tokens", lambda _: 100):
            response = self.client.post(
                "/api/v1/chat", json={"message": "Halo"}
            )

        self.assertEqual(response.status_code, 503, response.text)
        self.assertIn("ditahan", response.json()["detail"])
        self.db.expire_all()
        reservation = (
            self.db.query(TokenReservation)
            .filter_by(user_id=self.user.id)
            .one()
        )
        self.assertEqual(reservation.status, "needs_review")
        held_balance = self._topup_balance()
        self.assertLess(held_balance, 5000)
        self.assertEqual(
            self.db.query(TokenUsage)
            .filter_by(user_id=self.user.id)
            .count(),
            0,
        )

        reservation.expires_at = utc_now() - timedelta(minutes=30)
        self.db.commit()
        purge_expired_token_reservations(self.db)
        self.db.expire_all()
        reservation = (
            self.db.query(TokenReservation)
            .filter_by(user_id=self.user.id)
            .one()
        )
        self.assertEqual(reservation.status, "needs_review")
        self.assertEqual(self._topup_balance(), held_balance)

    def test_stream_settlement_failure_refunds_and_discards_result(self):
        def fake_stream(**kwargs):
            yield "jawaban"
            yield {
                "__meta__": True,
                "answer": "jawaban",
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "provider": "openrouter",
                "model": "openrouter/free",
                "provider_route": "primary",
            }

        with patch(
            "app.services.master_agent.master_agent_stream", fake_stream
        ), patch(
            "app.api.routes_chat.complete_reservation",
            side_effect=RuntimeError("settlement gagal"),
        ), patch("app.api.routes_chat.estimate_tokens", lambda _: 100):
            response = self.client.post(
                "/api/v1/chat/stream", json={"message": "Halo"}
            )

        events = self._events(response)
        self.assertTrue(
            any("Settlement token gagal" in e.get("error", "") for e in events)
        )
        self.assertFalse(any(e.get("done") for e in events))

        self.db.expire_all()
        reservation = (
            self.db.query(TokenReservation)
            .filter_by(user_id=self.user.id)
            .one()
        )
        self.assertEqual(reservation.status, "cancelled")
        self.assertEqual(self._topup_balance(), 5000)
        self.assertEqual(
            self.db.query(Message)
            .join(Conversation, Message.conversation_id == Conversation.id)
            .filter(
                Conversation.user_id == self.user.id,
                Message.role == "assistant",
            )
            .count(),
            0,
        )
        self.assertEqual(
            self.db.query(TokenUsage)
            .filter_by(user_id=self.user.id)
            .count(),
            0,
        )
        self.assertEqual(
            self.db.query(TokenReservationResult)
            .filter_by(user_id=self.user.id)
            .count(),
            0,
        )


def test_image_token_estimate_dedupes_unique_frames():
    from app.services.token_counter import (
        IMAGE_TOKEN_ESTIMATE,
        estimate_image_tokens,
    )

    assert estimate_image_tokens() == 0
    assert estimate_image_tokens("a") == IMAGE_TOKEN_ESTIMATE
    assert (
        estimate_image_tokens("a", ["a", "b", "b", "", None])
        == 2 * IMAGE_TOKEN_ESTIMATE
    )


if __name__ == "__main__":
    unittest.main()
