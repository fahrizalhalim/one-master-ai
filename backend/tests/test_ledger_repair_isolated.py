"""Pengujian terisolasi backfill ledger dan helper pemakaian langsung."""

import os
import tempfile
import unittest
import uuid
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.main import app  # noqa: F401  # memastikan seluruh model terdaftar
from app.models.database import Base
from app.models.subscription import TokenTransaction, TokenWallet
from app.models.token_reservation import TokenReservation
from app.models.token_reservation_result import TokenReservationResult
from app.models.token_usage import TokenUsage
from app.models.user import User
from app.services.ledger_repair_service import backfill_ledger
from app.services.meter_reconciliation_service import reconcile_meters
from app.services.token_service import record_direct_usage, utc_now

fd, DB_PATH = tempfile.mkstemp(prefix="omai-ledger-repair-", suffix=".db")
os.close(fd)
engine = create_engine(
    f"sqlite:///{DB_PATH}",
    connect_args={"check_same_thread": False},
)
Session = sessionmaker(bind=engine, autoflush=False)


class LedgerRepairTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Base.metadata.create_all(bind=engine)

    @classmethod
    def tearDownClass(cls):
        engine.dispose()
        Path(DB_PATH).unlink(missing_ok=True)

    def setUp(self):
        self.db = Session()
        self.db.query(TokenTransaction).delete()
        self.db.query(TokenUsage).delete()
        self.db.query(TokenReservationResult).delete()
        self.db.query(TokenReservation).delete()
        self.db.query(TokenWallet).delete()
        self.db.query(User).delete()
        self.db.commit()

        self.user = User(
            id=str(uuid.uuid4()),
            email=f"repair-{uuid.uuid4()}@example.invalid",
            password_hash="test-only",
            full_name="Pengguna Repair",
            role="user",
            status="active",
            is_active=True,
        )
        self.admin = User(
            id=str(uuid.uuid4()),
            email=f"repair-admin-{uuid.uuid4()}@example.invalid",
            password_hash="test-only",
            full_name="Admin Repair",
            role="admin",
            status="active",
            is_active=True,
        )
        self.db.add_all([self.user, self.admin])
        self.db.add_all(
            [
                TokenWallet(user_id=self.user.id, topup_balance=100),
                TokenWallet(user_id=self.admin.id, topup_balance=100),
            ]
        )
        self.db.commit()

    def tearDown(self):
        self.db.close()

    def _completed_reservation(self, *, actual_tokens, with_result):
        now = utc_now()
        reservation = TokenReservation(
            id=str(uuid.uuid4()),
            user_id=self.user.id,
            reserved_topup=actual_tokens,
            reserved_daily=0,
            actual_tokens=actual_tokens,
            status="completed",
            reference=f"repair-ref-{uuid.uuid4().hex[:10]}",
            description="uji repair",
            created_at=now,
            completed_at=now,
        )
        self.db.add(reservation)
        self.db.commit()
        if with_result:
            self.db.add(
                TokenReservationResult(
                    reservation_id=reservation.id,
                    user_id=self.user.id,
                    response_content="jawaban",
                    skill="general",
                    prompt_tokens=30,
                    completion_tokens=20,
                    total_tokens=actual_tokens,
                    status="settled",
                    created_at=now,
                    settled_at=now,
                )
            )
            self.db.commit()
        return reservation

    def test_backfill_creates_missing_rows_and_is_idempotent(self):
        res_with_result = self._completed_reservation(
            actual_tokens=50, with_result=True
        )
        res_without_result = self._completed_reservation(
            actual_tokens=30, with_result=False
        )

        for total in (70,):
            self.db.add(
                TokenUsage(
                    user_id=self.admin.id,
                    skill="hermes-admin",
                    prompt_tokens=40,
                    completion_tokens=30,
                    total_tokens=total,
                    package_tokens=0,
                    reservation_id=None,
                    created_at=utc_now(),
                )
            )
        matched_usage = TokenUsage(
            user_id=self.user.id,
            skill="open_webui",
            prompt_tokens=12,
            completion_tokens=8,
            total_tokens=20,
            package_tokens=0,
            reservation_id=None,
            created_at=utc_now(),
        )
        self.db.add(matched_usage)
        self.db.add(
            TokenTransaction(
                id=str(uuid.uuid4()),
                user_id=self.user.id,
                transaction_type="usage",
                amount=-20,
                balance_after=100,
                reference="existing-direct",
                reservation_id=None,
                description="sudah ada",
                created_at=utc_now(),
            )
        )
        self.db.commit()

        report = backfill_ledger(self.db)
        self.assertEqual(report["usage_created"], 2)
        self.assertEqual(report["reservation_transactions_created"], 2)
        self.assertEqual(report["direct_transactions_created"], 1)

        usage_result = (
            self.db.query(TokenUsage)
            .filter(TokenUsage.reservation_id == res_with_result.id)
            .one()
        )
        self.assertEqual(usage_result.total_tokens, 50)
        self.assertEqual(usage_result.prompt_tokens, 30)
        self.assertEqual(usage_result.completion_tokens, 20)
        self.assertEqual(usage_result.skill, "general")

        usage_no_result = (
            self.db.query(TokenUsage)
            .filter(TokenUsage.reservation_id == res_without_result.id)
            .one()
        )
        self.assertEqual(usage_no_result.total_tokens, 30)
        self.assertEqual(usage_no_result.prompt_tokens, 30)
        self.assertEqual(usage_no_result.completion_tokens, 0)

        for reservation in (res_with_result, res_without_result):
            tx = (
                self.db.query(TokenTransaction)
                .filter(
                    TokenTransaction.reservation_id == reservation.id,
                    TokenTransaction.transaction_type == "usage",
                )
                .one()
            )
            self.assertEqual(tx.amount, -reservation.actual_tokens)
            self.assertIsNotNone(tx.deleted_at)

        direct_tx = (
            self.db.query(TokenTransaction)
            .filter(
                TokenTransaction.user_id == self.admin.id,
                TokenTransaction.reservation_id.is_(None),
            )
            .all()
        )
        self.assertEqual(len(direct_tx), 1)
        self.assertEqual(direct_tx[0].amount, -70)
        self.assertIsNotNone(direct_tx[0].deleted_at)

        second = backfill_ledger(self.db)
        self.assertEqual(second["usage_created"], 0)
        self.assertEqual(second["reservation_transactions_created"], 0)
        self.assertEqual(second["direct_transactions_created"], 0)

        reconcil = reconcile_meters(self.db)
        self.assertEqual(reconcil["issues_count"], 0, reconcil)
        self.assertEqual(
            reconcil["reservations"]["missing_usage_count"], 0
        )
        self.assertEqual(
            reconcil["reservations"]["missing_transaction_count"], 0
        )
        self.assertTrue(reconcil["hermes_admin_usage"]["ok"])

    def test_record_direct_usage_debits_wallet_and_writes_ledger(self):
        wallet = (
            self.db.query(TokenWallet)
            .filter(TokenWallet.user_id == self.user.id)
            .one()
        )
        record_direct_usage(
            self.db,
            self.user,
            skill="general",
            prompt_tokens=15,
            completion_tokens=10,
            total_tokens=25,
            model="model-uji",
            description="uji direct",
        )
        self.db.commit()

        self.db.refresh(wallet)
        self.assertEqual(wallet.topup_balance, 75)
        usage = (
            self.db.query(TokenUsage)
            .filter(TokenUsage.user_id == self.user.id)
            .one()
        )
        self.assertEqual(usage.total_tokens, 25)
        self.assertIsNone(usage.reservation_id)
        tx = (
            self.db.query(TokenTransaction)
            .filter(TokenTransaction.user_id == self.user.id)
            .one()
        )
        self.assertEqual(tx.transaction_type, "usage")
        self.assertEqual(tx.amount, -25)
        self.assertEqual(tx.balance_after, 75)
        self.assertIsNone(tx.reservation_id)
        self.assertIsNone(tx.deleted_at)
        reconcil = reconcile_meters(self.db)
        self.assertTrue(reconcil["hermes_admin_usage"]["ok"])


if __name__ == "__main__":
    unittest.main()
