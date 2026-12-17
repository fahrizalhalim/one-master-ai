import os
import tempfile
import uuid
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from fastapi.testclient import TestClient

# Database SQLite sementara harus ditentukan sebelum import aplikasi.
fd, db_path = tempfile.mkstemp(prefix="one_master_chat_e2e_", suffix=".db")
os.close(fd)
# DATABASE_URL dikelola oleh tests/conftest.py

from app.models.database import Base, get_db
from app.models.user import User
from app.models.conversation import Conversation, Message
from app.models.subscription import (
    SubscriptionPlan,
    TokenWallet,
    TokenTransaction,
    UserSubscription,
)
from app.models.token_reservation import TokenReservation
from app.models.token_reservation_result import TokenReservationResult
from app.models.token_usage import TokenUsage
from app.api.dependencies import get_current_user
from app.services.master_agent import ProviderCallError
from app.main import app

engine = create_engine(
    f"sqlite:///{db_path}",
    connect_args={"check_same_thread": False},
)
Session = sessionmaker(bind=engine, autoflush=False)


class ChatFallbackE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Base.metadata.create_all(bind=engine)

    @classmethod
    def tearDownClass(cls):
        # Jangan menghapus dependency override milik test suite lain.
        engine.dispose()
        Path(db_path).unlink(missing_ok=True)

    def setUp(self):
        # Simpan override sebelumnya agar tidak mengganggu test lain.
        self._previous_dependency_overrides = (
            app.dependency_overrides.copy()
        )
        self.db = Session()
        self.user = User(
            id=str(uuid.uuid4()),
            email=f"chat-e2e-{uuid.uuid4()}@example.invalid",
            password_hash="not-a-real-password",
            full_name="Pengguna E2E",
            profession="umum",
            role="user",
            status="active",
            is_active=True,
        )
        self.db.add(self.user)
        self.db.flush()

        self.wallet = TokenWallet(
            user_id=self.user.id,
            topup_balance=10000,
        )
        self.db.add(self.wallet)

        # Paket starter aktif: tanpa paket, batas harian pengguna = 0
        # dan reservasi chat ditolak sebelum provider dipanggil.
        from datetime import datetime, timedelta

        from app.services.token_service import wit_now

        plan = (
            self.db.query(SubscriptionPlan)
            .filter(SubscriptionPlan.code == "starter")
            .first()
        )
        if plan is None:
            plan = SubscriptionPlan(
                id=str(uuid.uuid4()), code="starter", name="Starter",
                token_amount=100000, daily_token_limit=75000,
                duration_days=30, sort_order=1, is_active=True,
            )
            self.db.add(plan)
            self.db.flush()
        now_wit = wit_now()
        self.db.add(UserSubscription(
            id=str(uuid.uuid4()), user_id=self.user.id, plan_id=plan.id,
            status="active", daily_token_limit=75000,
            current_period_start=now_wit - timedelta(days=1),
            current_period_end=now_wit + timedelta(days=29),
        ))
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
        app.dependency_overrides.update(
            self._previous_dependency_overrides
        )
        self.db.close()

    def test_groq_definitive_failure_falls_back_and_settles_once(self):
        # Jalankan master_agent dan ask_ai yang asli.
        # Hanya provider eksternal yang disimulasikan.
        # Routing saat ini: model_id chat selalu dinormalisasi ke
        # "default" oleh route, dengan rantai Groq buffer ->
        # OpenRouter (:free) -> Ai.sumopod legacy sebagai fallback.
        from app.services.llm_router import RouterFallbackError

        fallback_result = {
            "text": "Jawaban dari Ai.sumopod melalui fallback.",
            "prompt_tokens": 120,
            "completion_tokens": 60,
            "provider": "aisumopod",
            "model": "legacy-model",
            "provider_route": "fallback",
        }

        with patch(
            "app.services.llm_router.ask_groq_buffer",
            side_effect=RouterFallbackError(
                "Groq menolak permintaan", "groq_rejected"
            ),
        ) as mocked_groq, patch(
            "app.services.llm_router.ask_openrouter_primary",
            side_effect=RouterFallbackError(
                "OpenRouter menolak permintaan", "openrouter_rejected"
            ),
        ) as mocked_openrouter, patch(
            "app.services.master_agent._ask_legacy",
            return_value=fallback_result,
        ) as mocked_legacy:
            response = self.client.post(
                "/api/v1/chat",
                json={
                    "message": (
                        "Uji fallback Groq ke Ai.sumopod untuk permintaan ini yang memang "
                        "sengaja panjang dan tidak sederhana agar jalur pemilihan provider "
                        "normal berjalan seperti awal: bila Groq gagal maka dicoba OpenRouter "
                        "gratis dan bila itu pun gagal maka dialihkan ke Ai.sumopod legacy. "
                        "Uji ini menjamin penyelesaian permintaan dan settlement token tetap "
                        "benar walau provider utama bermasalah. "
                        "Kontraksi tambahan: penjelasan detail tentang alur fallback, penyelesaian "
                        "reservasi token, dan pengaturan saldo top up agar seluruh proses tetap "
                        "konsisten dan dapat diperiksa kembali oleh admin bila perlu."
                    ),
                    "model_id": "groq-gpt-oss-120b",
                },
            )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            response.json()["answer"],
            fallback_result["text"],
        )

        # Pastikan keputusan fallback benar-benar dijalankan.
        mocked_groq.assert_called_once()
        mocked_openrouter.assert_called_once()
        mocked_legacy.assert_called_once()
        self.assertEqual(
            mocked_legacy.call_args.kwargs.get("provider_route"),
            "fallback",
        )

        reservations = self.db.query(TokenReservation).filter_by(
            user_id=self.user.id
        ).all()
        self.assertEqual(len(reservations), 1)

        reservation = reservations[0]
        self.assertEqual(reservation.status, "completed")
        self.assertEqual(reservation.actual_tokens, 180)

        usages = self.db.query(TokenUsage).filter_by(
            reservation_id=reservation.id
        ).all()
        self.assertEqual(len(usages), 1)
        self.assertEqual(usages[0].total_tokens, 180)
        self.assertEqual(usages[0].prompt_tokens, 120)
        self.assertEqual(usages[0].completion_tokens, 60)

        transactions = self.db.query(TokenTransaction).filter_by(
            reservation_id=reservation.id,
            transaction_type="usage",
        ).all()

        print("transaction_amounts:", [t.amount for t in transactions])
        print("==========================================\\n")
        self.assertEqual(len(transactions), 1)
        # Seluruh pemakaian aktual dipotong dari saldo Top Up.
        self.assertEqual(transactions[0].amount, -180)

        stored_result = self.db.get(
            TokenReservationResult,
            reservation.id,
        )
        self.assertIsNotNone(stored_result)
        self.assertEqual(stored_result.status, "settled")
        self.assertEqual(stored_result.total_tokens, 180)

        # Saldo Top Up berkurang sesuai pemakaian aktual.
        wallet = self.db.query(TokenWallet).filter_by(
            user_id=self.user.id
        ).one()
        self.assertEqual(wallet.topup_balance, 9820)

        self.assertEqual(
            self.db.query(Message).filter_by(
                conversation_id=response.json()["conversation_id"],
                role="assistant",
            ).count(),
            1,
        )

        print("LULUS: endpoint chat menyimpan satu hasil dan satu settlement.")


if __name__ == "__main__":
    unittest.main()
