"""Layanan pemantauan dan pemulihan otomatis antrean Telegram Pusat."""

import asyncio
import fcntl
import json
import logging
import os
from contextlib import contextmanager
from datetime import datetime, timedelta

import httpx
from sqlalchemy import func

from app.api.routes_telegram_central import (
    _acquire_delivery_lock,
    _deliver_saved_reply_locked,
    _delivery_lock_key,
    _release_delivery_lock,
)
from app.core.config import OMAI_TELEGRAM_BOT_TOKEN
from app.models.conversation import Conversation, Message
from app.models.database import SessionLocal
from app.models.sumopod_model_quota import SumopodModelQuota
from app.models.telegram_account import TelegramAccount
from app.models.telegram_central_link import TelegramCentralLink
from app.models.telegram_central_update import TelegramCentralUpdate
from app.models.telegram_update import TelegramUpdate
from app.models.token_reservation import TokenReservation
from app.models.token_reservation_result import TokenReservationResult
from app.models.token_usage import TokenUsage
from app.models.user import User
from app.services.document_service import STORAGE_DIR

logger = logging.getLogger("oma.telegram_monitor")
MONITOR_LOCK_PATH = STORAGE_DIR / ".telegram-monitor.lock"
ALERT_STATE_PATH = STORAGE_DIR / ".telegram-admin-alerts.json"


@contextmanager
def _global_monitor_lock():
    """Mencegah dua worker menjalankan siklus monitoring secara bersamaan."""
    MONITOR_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(MONITOR_LOCK_PATH, "w") as lock_file:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _load_alert_state() -> dict:
    try:
        if ALERT_STATE_PATH.is_file():
            data = json.loads(ALERT_STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("notified_updates", {})
                data.setdefault("sumopod_alerts", {})
                return data
    except Exception:
        pass
    return {"notified_updates": {}, "sumopod_alerts": {}}


def _save_alert_state(state: dict) -> None:
    try:
        ALERT_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        ALERT_STATE_PATH.write_text(
            json.dumps(state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as exc:
        logger.warning("Gagal menyimpan state alert admin: %s", exc)


def _get_superadmin_telegram_ids(db) -> list[int]:
    chat_ids: set[int] = set()
    rows = (
        db.query(TelegramCentralLink.telegram_user_id)
        .join(User, User.id == TelegramCentralLink.user_id)
        .filter(
            User.role == "admin",
            User.is_active.is_(True),
            TelegramCentralLink.is_active.is_(True),
            TelegramCentralLink.telegram_user_id.isnot(None),
        )
        .all()
    )
    for (tg_id,) in rows:
        if isinstance(tg_id, int) and not isinstance(tg_id, bool) and tg_id > 0:
            chat_ids.add(tg_id)

    for env_key in (
        "ADMIN_TELEGRAM_CHAT_ID",
        "OMAI_ADMIN_TELEGRAM_IDS",
        "ADMIN_APPROVAL_CHAT_ID",
        "AUTOMATION_TELEGRAM_ADMIN_CHAT_ID",
        "TOPUP_TELEGRAM_ADMIN_CHAT_ID",
        "NOTIF_TELEGRAM_ADMIN_CHAT_ID",
    ):
        for part in (os.getenv(env_key) or "").split(","):
            val = part.strip()
            if val.isdigit() and int(val) > 0:
                chat_ids.add(int(val))

    return sorted(chat_ids)


def _send_superadmin_telegram_alert(chat_ids: list[int], text: str) -> bool:
    notif_tok = (os.getenv("NOTIF_TELEGRAM_BOT_TOKEN") or "").strip()
    if not notif_tok or not chat_ids:
        logger.warning("NOTIF_TELEGRAM_BOT_TOKEN atau daftar admin chat_id kosong.")
        return False
    sent_any = False
    try:
        with httpx.Client(timeout=10.0) as client:
            for cid in chat_ids:
                try:
                    resp = client.post(
                        f"https://api.telegram.org/bot{notif_tok}/sendMessage",
                        json={
                            "chat_id": cid,
                            "text": text[:3900],
                            "disable_web_page_preview": True,
                        },
                    )
                    data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
                    if resp.status_code == 200 and data.get("ok"):
                        sent_any = True
                    else:
                        logger.warning(
                            "@OMAI_Notif_Bot gagal mengirim alert ke admin %s (HTTP %s)",
                            cid,
                            resp.status_code,
                        )
                except Exception as exc:
                    logger.warning(
                        "@OMAI_Notif_Bot gagal kirim alert ke admin %s: %s",
                        cid,
                        type(exc).__name__,
                    )
    except Exception as exc:
        logger.warning(
            "Koneksi HTTP @OMAI_Notif_Bot gagal: %s",
            type(exc).__name__,
        )
    return sent_any


async def _check_and_notify_sumopod_quota(
    db,
    admin_chat_ids: list[int],
    state: dict,
    now: datetime,
) -> int:
    if not admin_chat_ids:
        return 0
    try:
        low_usd = float(os.getenv("SUMOPOD_LOW_CREDIT_USD", "1.0"))
    except ValueError:
        low_usd = 1.0
    try:
        low_tokens = int(os.getenv("SUMOPOD_LOW_TOKENS", "50000"))
    except ValueError:
        low_tokens = 50000

    alerts_sent = 0
    sumopod_alerts = state.setdefault("sumopod_alerts", {})
    quotas = db.query(SumopodModelQuota).order_by(SumopodModelQuota.model_name.asc()).all()

    for q in quotas:
        init_tok = int(q.initial_balance or 0)
        cal_usd = float(q.calibrated_credit_usd or 0.0)
        base_usd = float(q.spend_at_calibration_usd or 0.0)
        latest_usd = float(q.latest_key_spend_usd or 0.0)

        reasons: list[str] = []
        if cal_usd > 0:
            spent_usd = max(0.0, latest_usd - base_usd)
            rem_usd = round(cal_usd - spent_usd, 4)
            if rem_usd <= low_usd:
                reasons.append(f"Sisa kredit USD: ${rem_usd:.4f} (ambang ${low_usd:.2f})")

        if init_tok > 0:
            used_tok = (
                db.query(func.coalesce(func.sum(TokenUsage.total_tokens), 0))
                .filter(
                    TokenUsage.model == q.model_name,
                    TokenUsage.created_at >= q.calibrated_at,
                )
                .scalar()
                or 0
            )
            rem_tok = init_tok - int(used_tok)
            if rem_tok <= low_tokens:
                reasons.append(f"Sisa token terkalibrasi: {rem_tok:,} token (ambang {low_tokens:,})")

        if not reasons:
            sumopod_alerts.pop(q.model_name, None)
            continue

        last_iso = sumopod_alerts.get(q.model_name)
        if last_iso:
            try:
                if now - datetime.fromisoformat(last_iso) < timedelta(hours=6):
                    continue
            except ValueError:
                pass

        msg = (
            "⚠️ PERINGATAN SALDO SUMOPOD MENIPIS\n\n"
            f"Model: {q.display_name or q.model_name} ({q.model_name})\n"
            + "\n".join(f"• {r}" for r in reasons)
            + "\n\nSegera isi ulang atau kalibrasi ulang meteran di panel /admin."
        )
        if await asyncio.to_thread(_send_superadmin_telegram_alert, admin_chat_ids, msg):
            sumopod_alerts[q.model_name] = now.isoformat()
            alerts_sent += 1

    return alerts_sent


async def _run_per_account_update_monitor(
    summary: dict,
    now: datetime,
) -> None:
    """Pulihkan antrean TelegramUpdate milik bot per akun (reply_pending/processing)."""
    from app.api.routes_telegram import (
        _deliver_saved_telegram_reply,
        decrypt_bot_token,
    )

    min_age_cutoff = now - timedelta(minutes=2)
    stale_processing_cutoff = now - timedelta(minutes=10)

    db = SessionLocal()
    try:
        candidates = (
            db.query(TelegramUpdate.id)
            .filter(
                TelegramUpdate.status.in_(("reply_pending", "processing")),
                TelegramUpdate.created_at <= min_age_cutoff,
            )
            .order_by(
                func.coalesce(
                    TelegramUpdate.updated_at,
                    TelegramUpdate.created_at,
                ).asc(),
                TelegramUpdate.created_at.asc(),
            )
            .limit(50)
            .all()
        )
        update_ids = [row[0] for row in candidates]
    finally:
        db.close()

    for update_id in update_ids:
        db = SessionLocal()
        try:
            update = (
                db.query(TelegramUpdate)
                .filter(TelegramUpdate.id == update_id)
                .populate_existing()
                .with_for_update()
                .first()
            )
            if update is None or update.status in ("completed", "failed"):
                continue

            account = db.get(TelegramAccount, update.account_id)
            if account is None or account.status != "active":
                update.updated_at = now
                db.commit()
                continue

            if update.status == "reply_pending":
                if not update.assistant_message_id:
                    update.status = "needs_review"
                    update.error_code = "reply_pending_without_message"
                    update.updated_at = now
                    db.commit()
                    continue
                owner_chat_id = account.telegram_owner_id
                if (
                    not isinstance(owner_chat_id, int)
                    or isinstance(owner_chat_id, bool)
                    or owner_chat_id <= 0
                ):
                    update.updated_at = now
                    db.commit()
                    continue
                try:
                    token = decrypt_bot_token(account)
                except Exception:
                    update.updated_at = now
                    db.commit()
                    continue
                delivered = await _deliver_saved_telegram_reply(
                    db,
                    account,
                    update,
                    owner_chat_id,
                    token,
                )
                if delivered:
                    summary["user_retried_ok"] += 1
                    continue
                summary["user_retried_failed"] += 1
                if update.status == "reply_pending":
                    update.updated_at = now
                    db.commit()
                continue

            # status == "processing"
            if update.assistant_message_id:
                owner_chat_id = account.telegram_owner_id
                if (
                    not isinstance(owner_chat_id, int)
                    or isinstance(owner_chat_id, bool)
                    or owner_chat_id <= 0
                ):
                    update.updated_at = now
                    db.commit()
                    continue
                try:
                    token = decrypt_bot_token(account)
                except Exception:
                    update.updated_at = now
                    db.commit()
                    continue
                update.status = "reply_pending"
                update.error_code = "auto_delivery_in_progress"
                db.commit()
                delivered = await _deliver_saved_telegram_reply(
                    db,
                    account,
                    update,
                    owner_chat_id,
                    token,
                )
                if delivered:
                    summary["user_retried_ok"] += 1
                else:
                    summary["user_retried_failed"] += 1
                    if update.status == "reply_pending":
                        update.updated_at = now
                        db.commit()
                continue

            if update.created_at <= stale_processing_cutoff:
                if update.reservation_id:
                    update.status = "needs_review"
                    update.error_code = "stale_processing_reservation_exists"
                    update.completed_at = None
                else:
                    update.status = "failed"
                    update.error_code = "auto_closed_stale_processing_user_bot"
                    update.completed_at = now
                update.updated_at = now
                db.commit()
                summary["user_auto_closed"] += 1
                continue

            update.updated_at = now
            db.commit()
        except Exception:
            db.rollback()
            logger.exception(
                "Gagal memproses auto-monitoring TelegramUpdate id=%s",
                update_id,
            )
        finally:
            db.close()


async def run_telegram_monitor_cycle() -> dict:
    """Evaluasi antrean Telegram Pusat: auto-retry, auto-close, dan alert SuperAdmin."""
    summary = {
        "retried_ok": 0,
        "retried_failed": 0,
        "auto_closed": 0,
        "skipped_anomaly": 0,
        "admin_alerts_sent": 0,
        "user_retried_ok": 0,
        "user_retried_failed": 0,
        "user_auto_closed": 0,
        "followup_jobs_recovered": 0,
    }

    with _global_monitor_lock() as acquired:
        if not acquired:
            return summary

        now = datetime.utcnow()
        min_age_cutoff = now - timedelta(minutes=2)
        stale_processing_cutoff = now - timedelta(minutes=10)
        stale_anomaly_cutoff = now - timedelta(hours=24)
        anomaly_items: list[dict] = []

        db = SessionLocal()
        try:
            candidates = (
                db.query(TelegramCentralUpdate.update_id)
                .filter(
                    TelegramCentralUpdate.status.in_(
                        ("needs_review", "reply_pending", "processing")
                    ),
                    TelegramCentralUpdate.created_at <= min_age_cutoff,
                )
                .order_by(
                    func.coalesce(
                        TelegramCentralUpdate.updated_at,
                        TelegramCentralUpdate.created_at,
                    ).asc(),
                    TelegramCentralUpdate.created_at.asc(),
                )
                .limit(50)
                .all()
            )
            update_ids = [row[0] for row in candidates]
        finally:
            db.close()

        for update_id in update_ids:
            connection = _acquire_delivery_lock(update_id)
            if connection is None:
                continue
            connection.info["telegram_central_delivery_lock_key"] = _delivery_lock_key(update_id)

            db = SessionLocal()
            try:
                update = (
                    db.query(TelegramCentralUpdate)
                    .filter(TelegramCentralUpdate.update_id == update_id)
                    .with_for_update()
                    .first()
                )
                if update is None or update.status in ("completed", "failed"):
                    continue

                reference = f"telegram-central:{update_id}"
                reservations = (
                    db.query(TokenReservation)
                    .filter(TokenReservation.reference == reference)
                    .all()
                )
                reservation = reservations[0] if len(reservations) == 1 else None
                result = (
                    db.query(TokenReservationResult)
                    .filter(TokenReservationResult.reservation_id == reservation.id)
                    .first()
                    if reservation is not None
                    else None
                )

                # 1. Cek apakah memenuhi syarat auto-retry pengiriman jawaban tersimpan
                can_recover = False
                if (
                    update.document_delivery_status == "not_required"
                    and update.user_id is not None
                    and isinstance(update.telegram_user_id, int)
                    and not isinstance(update.telegram_user_id, bool)
                    and update.telegram_user_id > 0
                    and reservation is not None
                    and reservation.user_id == update.user_id
                    and reservation.status == "completed"
                    and (reservation.actual_tokens or 0) > 0
                    and result is not None
                    and result.user_id == update.user_id
                    and result.status == "settled"
                    and result.assistant_message_id is not None
                ):
                    user = db.get(User, update.user_id)
                    link = (
                        db.query(TelegramCentralLink)
                        .filter(
                            TelegramCentralLink.user_id == update.user_id,
                            TelegramCentralLink.telegram_user_id == update.telegram_user_id,
                            TelegramCentralLink.is_active.is_(True),
                        )
                        .first()
                    )
                    assistant_msg = db.get(Message, result.assistant_message_id)
                    conversation = (
                        db.get(Conversation, assistant_msg.conversation_id)
                        if assistant_msg is not None
                        else None
                    )
                    if (
                        user is not None
                        and user.role == "user"
                        and user.is_active
                        and user.status == "active"
                        and link is not None
                        and assistant_msg is not None
                        and assistant_msg.role == "assistant"
                        and assistant_msg.content == result.response_content
                        and conversation is not None
                        and conversation.user_id == update.user_id
                    ):
                        can_recover = True

                if can_recover:
                    update.reservation_id = reservation.id
                    update.assistant_message_id = result.assistant_message_id
                    update.status = "processing"
                    update.error_code = "auto_delivery_in_progress"
                    update.completed_at = None
                    db.commit()

                    sent = await _deliver_saved_reply_locked(
                        db,
                        update,
                        update.telegram_user_id,
                    )
                    if sent:
                        summary["retried_ok"] += 1
                    else:
                        summary["retried_failed"] += 1
                    continue

                # 2. Auto-close jika reservasi sudah cancelled (0 token) & tidak ada hasil AI
                if (
                    update.status in ("needs_review", "reply_pending")
                    and reservation is not None
                    and reservation.status == "cancelled"
                    and (reservation.actual_tokens or 0) == 0
                    and result is None
                ):
                    update.status = "failed"
                    update.error_code = "auto_closed_no_answer"
                    db.commit()
                    summary["auto_closed"] += 1
                    continue

                # 3. Auto-close antrean processing yang macet > 10 menit tanpa hasil settled
                if (
                    update.status == "processing"
                    and update.created_at <= stale_processing_cutoff
                ):
                    if result is None and (
                        reservation is None
                        or (
                            reservation.status == "cancelled"
                            and (reservation.actual_tokens or 0) == 0
                        )
                    ):
                        update.status = "failed"
                        update.error_code = "auto_closed_stale_processing"
                        update.updated_at = now
                        db.commit()
                        summary["auto_closed"] += 1
                        continue

                    # Reservasi sudah settled/ada bukti tetapi pengiriman belum
                    # terverifikasi: pindahkan ke needs_review agar tidak
                    # menahan antrean processing sekaligus tetap dapat diaudit.
                    update.status = "needs_review"
                    update.error_code = (
                        "processing_with_settled_reservation"
                        if reservation is not None
                        and reservation.status == "completed"
                        else "stale_processing_requires_review"
                    )
                    update.completed_at = None
                    update.updated_at = now
                    db.commit()
                    summary["skipped_anomaly"] += 1
                    continue

                # 3.5. Auto-close anomali yang telah menunggu > 24 jam tanpa solusi
                if (
                    update.status in ("needs_review", "reply_pending")
                    and update.created_at <= stale_anomaly_cutoff
                ):
                    update.status = "failed"
                    update.error_code = "auto_closed_stale_anomaly"
                    update.updated_at = now
                    db.commit()
                    summary["auto_closed"] += 1
                    continue

                # 4. Kumpulkan kasus anomali untuk notifikasi ke Telegram SuperAdmin
                summary["skipped_anomaly"] += 1
                update.updated_at = now
                db.commit()
                user_obj = db.get(User, update.user_id) if update.user_id else None
                anomaly_items.append(
                    {
                        "update_id": update.update_id,
                        "status": update.status,
                        "error_code": update.error_code or "-",
                        "telegram_user_id": update.telegram_user_id or "-",
                        "user_email": user_obj.email if user_obj else "Tidak terhubung",
                    }
                )
            except Exception:
                db.rollback()
                logger.exception(
                    "Gagal memproses auto-monitoring untuk update_id=%s",
                    update_id,
                )
            finally:
                db.close()
                _release_delivery_lock(connection)

        # 5. Kirim alert Telegram ke SuperAdmin untuk anomali baru & saldo Sumopod menipis
        db = SessionLocal()
        try:
            admin_chat_ids = _get_superadmin_telegram_ids(db)
            state = _load_alert_state()
            notified_updates = state.setdefault("notified_updates", {})
            active_anomaly_keys = {str(it["update_id"]) for it in anomaly_items}
            for k in list(notified_updates.keys()):
                if k not in active_anomaly_keys:
                    notified_updates.pop(k, None)

            fresh_anomalies: list[dict] = []
            for it in anomaly_items:
                key = str(it["update_id"])
                prev_iso = notified_updates.get(key)
                if prev_iso:
                    try:
                        if now - datetime.fromisoformat(prev_iso) < timedelta(hours=24):
                            continue
                    except ValueError:
                        pass
                fresh_anomalies.append(it)

            if fresh_anomalies and admin_chat_ids:
                lines = [
                    f"🚨 ANOMALI TELEGRAM PUSAT ({len(fresh_anomalies)} KASUS)\n"
                ]
                for it in fresh_anomalies[:10]:
                    lines.append(
                        f"• Update ID: {it['update_id']}\n"
                        f"  User: {it['user_email']} (TG: {it['telegram_user_id']})\n"
                        f"  Status: {it['status']} | Error: {it['error_code']}"
                    )
                lines.append("\nPeriksa atau tutup kasus melalui panel /admin → Telegram Pusat.")
                if await asyncio.to_thread(
                    _send_superadmin_telegram_alert,
                    admin_chat_ids,
                    "\n".join(lines),
                ):
                    for it in fresh_anomalies:
                        notified_updates[str(it["update_id"])] = now.isoformat()
                    summary["admin_alerts_sent"] += len(fresh_anomalies)

            summary["admin_alerts_sent"] += await _check_and_notify_sumopod_quota(
                db, admin_chat_ids, state, now
            )
            _save_alert_state(state)
        except Exception:
            logger.exception("Gagal mengevaluasi alert SuperAdmin Telegram")
        finally:
            db.close()

        await _run_per_account_update_monitor(summary, now)

        try:
            from app.api.routes_telegram_central import _recover_stale_followup_jobs

            summary["followup_jobs_recovered"] = await _recover_stale_followup_jobs(now)
        except Exception:
            logger.exception("Gagal memulihkan job tindak lanjut Telegram Pusat")

    return summary
