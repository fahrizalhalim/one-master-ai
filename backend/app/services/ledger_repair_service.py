"""Backfill idempoten ledger token untuk reservasi lama dan pemakaian langsung.

Catatan hasil backfill ditandai ``deleted_at`` agar tersembunyi dari riwayat
admin namun tetap terverifikasi oleh rekonsiliasi meter. Jalankan ulang aman.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections import Counter
from typing import Any

from sqlalchemy import and_
from sqlalchemy.orm import Session

from app.models.database import SessionLocal
from app.models.subscription import TokenTransaction, TokenWallet
from app.models.token_reservation import TokenReservation
from app.models.token_reservation_result import TokenReservationResult
from app.models.token_usage import TokenUsage
from app.services.token_service import utc_now

logger = logging.getLogger(__name__)


def _wallet_balance(db: Session, user_id: str, cache: dict[str, int]) -> int:
    if user_id not in cache:
        wallet = (
            db.query(TokenWallet)
            .filter(TokenWallet.user_id == user_id)
            .first()
        )
        cache[user_id] = int(wallet.topup_balance or 0) if wallet else 0
    return cache[user_id]


def backfill_ledger(db: Session) -> dict[str, Any]:
    """Lengkapi TokenUsage/TokenTransaction yang hilang secara idempoten."""
    now = utc_now()
    wallet_cache: dict[str, int] = {}
    report: dict[str, Any] = {
        "usage_created": 0,
        "reservation_transactions_created": 0,
        "direct_transactions_created": 0,
    }

    try:
        missing_usage = (
            db.query(TokenReservation)
            .outerjoin(
                TokenUsage,
                TokenUsage.reservation_id == TokenReservation.id,
            )
            .filter(
                TokenReservation.status == "completed",
                TokenUsage.id.is_(None),
            )
            .order_by(TokenReservation.completed_at.asc(), TokenReservation.id.asc())
            .all()
        )
        for reservation in missing_usage:
            result = db.get(TokenReservationResult, reservation.id)
            actual = max(0, int(reservation.actual_tokens or 0))
            if result is not None and (
                result.prompt_tokens is not None
                or result.completion_tokens is not None
            ):
                prompt_tokens = max(0, int(result.prompt_tokens or 0))
                completion_tokens = max(0, int(result.completion_tokens or 0))
            else:
                prompt_tokens = actual
                completion_tokens = 0
            db.add(
                TokenUsage(
                    user_id=reservation.user_id,
                    skill=str(getattr(result, "skill", None) or "legacy_backfill")[:50],
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=actual,
                    package_tokens=0,
                    reservation_id=reservation.id,
                    model=None,
                    created_at=(
                        reservation.completed_at
                        or reservation.created_at
                        or now
                    ),
                )
            )
            report["usage_created"] += 1

        missing_tx = (
            db.query(TokenReservation)
            .outerjoin(
                TokenTransaction,
                and_(
                    TokenTransaction.reservation_id == TokenReservation.id,
                    TokenTransaction.transaction_type == "usage",
                ),
            )
            .filter(
                TokenReservation.status == "completed",
                TokenTransaction.id.is_(None),
            )
            .order_by(TokenReservation.completed_at.asc(), TokenReservation.id.asc())
            .all()
        )
        for reservation in missing_tx:
            actual = max(0, int(reservation.actual_tokens or 0))
            balance = _wallet_balance(db, reservation.user_id, wallet_cache)
            db.add(
                TokenTransaction(
                    id=str(uuid.uuid4()),
                    user_id=reservation.user_id,
                    transaction_type="usage",
                    amount=-actual,
                    balance_after=balance,
                    reference=(
                        reservation.reference
                        or f"legacy-reservation:{reservation.id}"
                    )[:100],
                    description=(
                        "Backfill ledger reservasi selesai "
                        f"({actual} token; diarsipkan untuk audit)."
                    ),
                    reservation_id=reservation.id,
                    created_at=(
                        reservation.completed_at
                        or reservation.created_at
                        or now
                    ),
                    deleted_at=now,
                )
            )
            report["reservation_transactions_created"] += 1

        direct_usage = (
            db.query(TokenUsage)
            .filter(TokenUsage.reservation_id.is_(None))
            .order_by(TokenUsage.created_at.asc(), TokenUsage.id.asc())
            .all()
        )
        direct_tx = (
            db.query(TokenTransaction)
            .filter(
                TokenTransaction.reservation_id.is_(None),
                TokenTransaction.transaction_type == "usage",
            )
            .all()
        )
        available_ledger = Counter(
            (str(tx.user_id), abs(int(tx.amount or 0))) for tx in direct_tx
        )
        existing_refs = {
            str(tx.reference or "") for tx in direct_tx if tx.reference
        }
        for usage in direct_usage:
            key = (str(usage.user_id), max(0, int(usage.total_tokens or 0)))
            if available_ledger[key] > 0:
                available_ledger[key] -= 1
                continue
            reference = f"backfill-direct:{usage.id}"[:100]
            if reference in existing_refs:
                continue
            balance = _wallet_balance(db, str(usage.user_id), wallet_cache)
            db.add(
                TokenTransaction(
                    id=str(uuid.uuid4()),
                    user_id=usage.user_id,
                    transaction_type="usage",
                    amount=-max(0, int(usage.total_tokens or 0)),
                    balance_after=balance,
                    reference=reference,
                    description=(
                        "Backfill ledger pemakaian langsung "
                        f"({int(usage.total_tokens or 0)} token; diarsipkan untuk audit)."
                    ),
                    reservation_id=None,
                    created_at=usage.created_at or now,
                    deleted_at=now,
                )
            )
            existing_refs.add(reference)
            report["direct_transactions_created"] += 1

        db.commit()
    except Exception:
        db.rollback()
        raise

    logger.info(
        "Backfill ledger selesai: usage=%s reservasi_tx=%s direct_tx=%s",
        report["usage_created"],
        report["reservation_transactions_created"],
        report["direct_transactions_created"],
    )
    return report


def main() -> None:
    from app.services.meter_reconciliation_service import (
        reconcile_meters,
        save_reconciliation_report,
    )

    db = SessionLocal()
    try:
        repair = backfill_ledger(db)
        reconciliation = reconcile_meters(db)
        reconciliation["trigger"] = "ledger_repair"
        save_reconciliation_report(reconciliation)
        print(
            json.dumps(
                {
                    "repair": repair,
                    "reconciliation": {
                        "status": reconciliation.get("status"),
                        "issues_count": reconciliation.get("issues_count"),
                        "warnings_count": reconciliation.get("warnings_count"),
                    },
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
