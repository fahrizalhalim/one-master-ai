"""Rekonsiliasi otomatis meteran token, reservasi, dan ledger admin."""

from __future__ import annotations

import fcntl
import json
import logging
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import and_, func
from sqlalchemy.orm import Session

from app.models.database import SessionLocal
from app.models.subscription import TokenTransaction
from app.models.sumopod_model_quota import SumopodModelQuota
from app.models.token_reservation import TokenReservation
from app.models.token_usage import TokenUsage
from app.services.document_service import STORAGE_DIR
from app.services.token_service import utc_now

logger = logging.getLogger(__name__)

RECONCILIATION_REPORT_PATH = STORAGE_DIR / "meter_reconciliation.json"
RECONCILIATION_LOCK_PATH = STORAGE_DIR / ".meter_reconciliation.lock"
STALE_PENDING_HOURS = 2
SAMPLE_LIMIT = 20


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _reconcile_hermes_direct_usage(db: Session) -> dict[str, Any]:
    usage_rows = (
        db.query(
            TokenUsage.user_id,
            func.count(TokenUsage.id),
            func.coalesce(func.sum(TokenUsage.total_tokens), 0),
        )
        .filter(TokenUsage.reservation_id.is_(None))
        .group_by(TokenUsage.user_id)
        .all()
    )
    ledger_rows = (
        db.query(
            TokenTransaction.user_id,
            func.count(TokenTransaction.id),
            func.coalesce(func.sum(-TokenTransaction.amount), 0),
        )
        .filter(
            TokenTransaction.reservation_id.is_(None),
            TokenTransaction.transaction_type == "usage",
        )
        .group_by(TokenTransaction.user_id)
        .all()
    )

    usage_by_user = {
        str(r[0]): {"rows": int(r[1] or 0), "tokens": int(r[2] or 0)} for r in usage_rows
    }
    ledger_by_user = {
        str(r[0]): {"rows": int(r[1] or 0), "tokens": int(r[2] or 0)} for r in ledger_rows
    }
    mismatches = []
    for uid in sorted(set(usage_by_user) | set(ledger_by_user)):
        u = usage_by_user.get(uid, {"rows": 0, "tokens": 0})
        l = ledger_by_user.get(uid, {"rows": 0, "tokens": 0})
        if u["tokens"] != l["tokens"] or u["rows"] != l["rows"]:
            mismatches.append({
                "user_id": uid,
                "usage_rows": u["rows"],
                "usage_tokens": u["tokens"],
                "ledger_rows": l["rows"],
                "ledger_tokens": l["tokens"],
                "delta_tokens": u["tokens"] - l["tokens"],
            })

    total_usage_rows = sum(v["rows"] for v in usage_by_user.values())
    total_usage_tokens = sum(v["tokens"] for v in usage_by_user.values())
    total_ledger_rows = sum(v["rows"] for v in ledger_by_user.values())
    total_ledger_tokens = sum(v["tokens"] for v in ledger_by_user.values())
    return {
        "ok": not mismatches,
        "direct_usage_rows": total_usage_rows,
        "direct_usage_tokens": total_usage_tokens,
        "ledger_rows": total_ledger_rows,
        "ledger_tokens": total_ledger_tokens,
        "mismatched_users_count": len(mismatches),
        "mismatched_users": mismatches[:SAMPLE_LIMIT],
    }


def _reconcile_sumopod_meters(db: Session) -> dict[str, Any]:
    rows = db.query(SumopodModelQuota).order_by(SumopodModelQuota.model_name.asc()).all()
    anomalies: list[dict[str, Any]] = []
    models: list[dict[str, Any]] = []
    for row in rows:
        initial = float(row.initial_balance or 0)
        calibrated_credit = float(row.calibrated_credit_usd or 0.0)
        spend_at_cal = float(row.spend_at_calibration_usd or 0.0)
        latest_spend = float(row.latest_key_spend_usd or 0.0)
        total_cost = float(row.total_cost_usd or 0.0)
        remaining_credit = calibrated_credit - (latest_spend - spend_at_cal)
        issues: list[str] = []
        if initial < 0:
            issues.append("negative_token_balance")
        if calibrated_credit < 0 or spend_at_cal < 0 or latest_spend < 0 or total_cost < 0:
            issues.append("negative_meter_value")
        if latest_spend < spend_at_cal:
            issues.append("key_spend_regressed")
        if calibrated_credit > 0 and remaining_credit < 0:
            issues.append("credit_overdrawn")

        item = {
            "model_name": row.model_name,
            "initial_balance": int(initial),
            "calibrated_credit_usd": round(calibrated_credit, 6),
            "spend_at_calibration_usd": round(spend_at_cal, 6),
            "latest_key_spend_usd": round(latest_spend, 6),
            "remaining_credit_usd": round(remaining_credit, 6),
            "total_cost_usd": round(total_cost, 6),
            "calibrated_at": _iso(row.calibrated_at),
            "updated_at": _iso(row.updated_at),
            "issues": issues,
        }
        models.append(item)
        if issues:
            anomalies.append(item)

    return {
        "ok": not anomalies,
        "models_checked": len(models),
        "anomalies_count": len(anomalies),
        "anomalies": anomalies[:SAMPLE_LIMIT],
        "models": models[:SAMPLE_LIMIT],
    }


def _reconcile_reservations(db: Session, now: datetime) -> dict[str, Any]:
    completed_total = int(
        db.query(func.count(TokenReservation.id))
        .filter(TokenReservation.status == "completed")
        .scalar()
        or 0
    )

    missing_usage_q = (
        db.query(TokenReservation)
        .outerjoin(TokenUsage, TokenUsage.reservation_id == TokenReservation.id)
        .filter(
            TokenReservation.status == "completed",
            TokenUsage.id.is_(None),
        )
    )
    missing_usage_count = int(missing_usage_q.count())
    missing_usage_sample = [
        {
            "id": r.id,
            "user_id": r.user_id,
            "reference": r.reference,
            "actual_tokens": int(r.actual_tokens or 0),
            "completed_at": _iso(r.completed_at),
        }
        for r in missing_usage_q.limit(SAMPLE_LIMIT).all()
    ]

    missing_tx_q = (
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
    )
    missing_tx_count = int(missing_tx_q.count())
    missing_tx_sample = [
        {
            "id": r.id,
            "user_id": r.user_id,
            "reference": r.reference,
            "actual_tokens": int(r.actual_tokens or 0),
            "completed_at": _iso(r.completed_at),
        }
        for r in missing_tx_q.limit(SAMPLE_LIMIT).all()
    ]

    usage_mismatch_q = (
        db.query(TokenReservation, TokenUsage)
        .join(TokenUsage, TokenUsage.reservation_id == TokenReservation.id)
        .filter(
            TokenReservation.status == "completed",
            (
                (TokenReservation.actual_tokens != TokenUsage.total_tokens)
                | (TokenReservation.user_id != TokenUsage.user_id)
            ),
        )
    )
    usage_mismatch_count = int(usage_mismatch_q.count())
    usage_mismatch_sample = [
        {
            "id": res.id,
            "user_id": res.user_id,
            "reference": res.reference,
            "reservation_tokens": int(res.actual_tokens or 0),
            "usage_tokens": int(usage.total_tokens or 0),
            "usage_user_id": usage.user_id,
        }
        for res, usage in usage_mismatch_q.limit(SAMPLE_LIMIT).all()
    ]

    tx_mismatch_q = (
        db.query(TokenReservation, TokenTransaction)
        .join(
            TokenTransaction,
            and_(
                TokenTransaction.reservation_id == TokenReservation.id,
                TokenTransaction.transaction_type == "usage",
            ),
        )
        .filter(
            TokenReservation.status == "completed",
            (
                (TokenReservation.actual_tokens != -TokenTransaction.amount)
                | (TokenReservation.user_id != TokenTransaction.user_id)
            ),
        )
    )
    tx_mismatch_count = int(tx_mismatch_q.count())
    tx_mismatch_sample = [
        {
            "id": res.id,
            "user_id": res.user_id,
            "reference": res.reference,
            "reservation_tokens": int(res.actual_tokens or 0),
            "ledger_amount": int(tx.amount or 0),
            "ledger_user_id": tx.user_id,
        }
        for res, tx in tx_mismatch_q.limit(SAMPLE_LIMIT).all()
    ]

    stale_cutoff = now - timedelta(hours=STALE_PENDING_HOURS)
    stale_pending_q = db.query(TokenReservation).filter(
        TokenReservation.status == "pending",
        TokenReservation.created_at < stale_cutoff,
    )
    stale_pending_count = int(stale_pending_q.count())
    stale_pending_sample = [
        {
            "id": r.id,
            "user_id": r.user_id,
            "reference": r.reference,
            "reserved_topup": int(r.reserved_topup or 0),
            "created_at": _iso(r.created_at),
        }
        for r in stale_pending_q.order_by(TokenReservation.created_at.asc())
        .limit(SAMPLE_LIMIT)
        .all()
    ]

    needs_review_count = int(
        db.query(func.count(TokenReservation.id))
        .filter(TokenReservation.status == "needs_review")
        .scalar()
        or 0
    )

    ok = not (
        missing_usage_count
        or missing_tx_count
        or usage_mismatch_count
        or tx_mismatch_count
    )
    return {
        "ok": ok,
        "completed_total": completed_total,
        "missing_usage_count": missing_usage_count,
        "missing_usage_sample": missing_usage_sample,
        "missing_transaction_count": missing_tx_count,
        "missing_transaction_sample": missing_tx_sample,
        "usage_mismatch_count": usage_mismatch_count,
        "usage_mismatch_sample": usage_mismatch_sample,
        "transaction_mismatch_count": tx_mismatch_count,
        "transaction_mismatch_sample": tx_mismatch_sample,
        "stale_pending_count": stale_pending_count,
        "stale_pending_sample": stale_pending_sample,
        "needs_review_count": needs_review_count,
    }


def reconcile_meters(db: Session) -> dict[str, Any]:
    """Periksa konsistensi usage admin, meter Sumopod, dan reservasi token."""
    now = utc_now()
    hermes = _reconcile_hermes_direct_usage(db)
    sumopod = _reconcile_sumopod_meters(db)
    reservations = _reconcile_reservations(db, now)
    issues = 0
    if not hermes.get("ok"):
        issues += 1
    if not sumopod.get("ok"):
        issues += 1
    if not reservations.get("ok"):
        issues += 1
    warnings = int(reservations.get("stale_pending_count", 0) or 0) + int(
        reservations.get("needs_review_count", 0) or 0
    )
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": "ok" if issues == 0 else "warning",
        "issues_count": issues,
        "warnings_count": warnings,
        "hermes_admin_usage": hermes,
        "sumopod_meters": sumopod,
        "reservations": reservations,
    }


def save_reconciliation_report(report: dict[str, Any]) -> Path:
    RECONCILIATION_REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = RECONCILIATION_REPORT_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(RECONCILIATION_REPORT_PATH)
    return RECONCILIATION_REPORT_PATH


def load_last_reconciliation_report() -> dict[str, Any] | None:
    try:
        if not RECONCILIATION_REPORT_PATH.is_file():
            return None
        return json.loads(RECONCILIATION_REPORT_PATH.read_text(encoding="utf-8"))
    except Exception:
        return None


@contextmanager
def _reconciliation_file_lock():
    RECONCILIATION_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    handle = open(RECONCILIATION_LOCK_PATH, "a+")
    locked = False
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except BlockingIOError:
            locked = False
        yield locked
    finally:
        if locked:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


def run_scheduled_reconciliation() -> dict[str, Any]:
    """Jalankan rekonsiliasi berkala dengan kunci file agar tidak tumpang tindih."""
    with _reconciliation_file_lock() as locked:
        if not locked:
            return {"status": "skipped", "reason": "lock_held"}
        db = SessionLocal()
        try:
            report = reconcile_meters(db)
            report["trigger"] = "scheduled"
            save_reconciliation_report(report)
            if report.get("status") != "ok":
                logger.warning(
                    "Rekonsiliasi meter menemukan %s kelompok masalah (warning=%s).",
                    report.get("issues_count"),
                    report.get("warnings_count"),
                )
            return report
        finally:
            db.close()
