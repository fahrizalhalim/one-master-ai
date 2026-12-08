"""Layanan penghapusan otomatis data kedaluwarsa & akun baru belum top-up (> 6 jam)."""

import fcntl
import logging
import shutil
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy.orm import Session

from app.models.automation import AutomationExecution, AutomationWorkflowAccess
from app.models.conversation import Conversation, Message
from app.models.database import SessionLocal
from app.models.subscription import (
    TokenTransaction,
    TokenWallet,
    UserSubscription,
)
from app.models.telegram_account import TelegramAccount
from app.models.telegram_central_link import TelegramCentralLink
from app.models.telegram_update import TelegramUpdate
from app.models.token_reservation import TokenReservation
from app.models.token_reservation_result import TokenReservationResult
from app.models.token_usage import TokenUsage
from app.models.topup import TopUpRequest
from app.models.user import User
from app.services.document_service import STORAGE_DIR
from app.services.storage_service import (
    _has_successful_topup,
    get_storage_policy,
    user_storage_lock,
)

logger = logging.getLogger("oma.purge")

UPLOAD_DIR = STORAGE_DIR / "uploads"
PURGE_LOCK_PATH = STORAGE_DIR / ".auto-purge.lock"
UNPAID_SIGNUP_TTL = timedelta(hours=6)


def _utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@contextmanager
def _global_purge_lock():
    """Mencegah dua worker menjalankan siklus purge secara bersamaan."""
    PURGE_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(PURGE_LOCK_PATH, "w") as lock_file:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _delete_user_files(user_id: str, upload_root: Path) -> tuple[int, int]:
    """Menghapus seluruh file & folder di dalam direktori personal user."""
    deleted_items = 0
    freed_bytes = 0

    with user_storage_lock(user_id):
        for base_dir in (
            upload_root,
            STORAGE_DIR / "generated",
            STORAGE_DIR / "topup_proofs",
        ):
            root_resolved = base_dir.resolve()
            user_dir = (base_dir / str(user_id)).resolve()

            if (
                not user_dir.exists()
                or not user_dir.is_dir()
                or root_resolved not in user_dir.parents
            ):
                continue

            for path in user_dir.rglob("*"):
                if path.is_file() and not path.is_symlink():
                    try:
                        freed_bytes += path.stat().st_size
                    except OSError:
                        pass

            try:
                shutil.rmtree(user_dir)
                deleted_items += 1
            except OSError as exc:
                logger.warning(
                    "Gagal menghapus direktori %s milik user_id=%s: %s",
                    user_dir,
                    user_id,
                    exc,
                )

    return deleted_items, freed_bytes


def _delete_user_memory(db: Session, user_id: str) -> tuple[int, int]:
    """Menghapus seluruh riwayat percakapan & memory pesan milik user di PostgreSQL."""
    conv_ids = [
        row[0]
        for row in (
            db.query(Conversation.id)
            .filter(Conversation.user_id == str(user_id))
            .all()
        )
    ]

    if not conv_ids:
        return 0, 0

    deleted_messages = (
        db.query(Message)
        .filter(Message.conversation_id.in_(conv_ids))
        .delete(synchronize_session=False)
    )
    deleted_conversations = (
        db.query(Conversation)
        .filter(Conversation.id.in_(set(conv_ids)))
        .delete(synchronize_session=False)
    )

    return int(deleted_conversations or 0), int(deleted_messages or 0)


def is_unpaid_signup_expired(
    db: Session,
    user: User,
    now_utc: datetime | None = None,
) -> bool:
    """True jika akun non-admin melewati 6 jam sejak daftar tanpa top-up/paket."""
    if getattr(user, "role", None) == "admin":
        return False

    created_at = getattr(user, "created_at", None)
    if created_at is None:
        return False

    now_utc = now_utc or _utc_now_naive()
    if now_utc - created_at < UNPAID_SIGNUP_TTL:
        return False

    if _has_successful_topup(db, user.id):
        return False

    has_sub = (
        db.query(UserSubscription.id)
        .filter(UserSubscription.user_id == user.id)
        .first()
        is not None
    )
    if has_sub:
        return False

    wallet = (
        db.query(TokenWallet)
        .filter(TokenWallet.user_id == user.id)
        .first()
    )
    if wallet is not None and int(wallet.topup_balance or 0) > 0:
        return False

    pending_cutoff = now_utc - timedelta(hours=12)
    has_recent_pending = (
        db.query(TopUpRequest.id)
        .filter(
            TopUpRequest.user_id == user.id,
            TopUpRequest.status == "pending",
            TopUpRequest.created_at >= pending_cutoff,
        )
        .first()
        is not None
    )
    if has_recent_pending:
        return False

    return True


def delete_unpaid_user_account(
    db: Session,
    user: User,
    upload_root: Path = UPLOAD_DIR,
) -> dict:
    """Hapus permanen akun baru yang melewati 6 jam tanpa top-up beserta relasinya."""
    uid = str(user.id)
    email = getattr(user, "email", "")

    deleted_items, freed_bytes = _delete_user_files(uid, upload_root)
    deleted_convs, deleted_msgs = _delete_user_memory(db, uid)

    tg_ids = [
        row[0]
        for row in db.query(TelegramAccount.id)
        .filter(TelegramAccount.user_id == uid)
        .all()
    ]
    if tg_ids:
        db.query(TelegramUpdate).filter(
            TelegramUpdate.telegram_account_id.in_(tg_ids)
        ).delete(synchronize_session=False)

    db.query(TelegramAccount).filter(TelegramAccount.user_id == uid).delete(
        synchronize_session=False
    )
    db.query(TelegramCentralLink).filter(
        TelegramCentralLink.user_id == uid
    ).delete(synchronize_session=False)
    db.query(AutomationExecution).filter(
        AutomationExecution.user_id == uid
    ).delete(synchronize_session=False)
    db.query(AutomationWorkflowAccess).filter(
        AutomationWorkflowAccess.user_id == uid
    ).delete(synchronize_session=False)
    db.query(TokenReservationResult).filter(
        TokenReservationResult.user_id == uid
    ).delete(synchronize_session=False)
    db.query(TokenReservation).filter(TokenReservation.user_id == uid).delete(
        synchronize_session=False
    )
    db.query(TokenUsage).filter(TokenUsage.user_id == uid).delete(
        synchronize_session=False
    )
    db.query(TokenTransaction).filter(TokenTransaction.user_id == uid).delete(
        synchronize_session=False
    )
    db.query(TokenWallet).filter(TokenWallet.user_id == uid).delete(
        synchronize_session=False
    )
    db.query(UserSubscription).filter(UserSubscription.user_id == uid).delete(
        synchronize_session=False
    )
    db.query(TopUpRequest).filter(TopUpRequest.reviewed_by == uid).update(
        {"reviewed_by": None}, synchronize_session=False
    )
    db.query(TopUpRequest).filter(TopUpRequest.user_id == uid).delete(
        synchronize_session=False
    )

    db.delete(user)
    db.commit()

    info = {
        "action": "deleted_unpaid_signup_6h",
        "user_id": uid,
        "email": email,
        "deleted_fs_items": deleted_items,
        "freed_bytes": freed_bytes,
        "deleted_conversations": deleted_convs,
        "deleted_messages": deleted_msgs,
    }
    logger.info("Akun baru belum top-up > 6 jam dihapus otomatis: %s", info)
    return info


def purge_expired_user_data(
    db: Session | None = None,
    upload_root: Path = UPLOAD_DIR,
    dry_run: bool = False,
) -> dict:
    """Membersihkan akun baru belum top-up (> 6 jam) dan data paket kedaluwarsa (+30 hari)."""
    with _global_purge_lock() as acquired:
        if not acquired:
            return {"status": "skipped_locked", "purged_count": 0, "details": []}

        owns_session = db is None
        session = db or SessionLocal()
        results = []

        try:
            users = session.query(User).filter(User.role != "admin").all()
            now_utc = _utc_now_naive()

            for user in users:
                if is_unpaid_signup_expired(session, user, now_utc=now_utc):
                    if dry_run:
                        results.append(
                            {
                                "action": "deleted_unpaid_signup_6h",
                                "user_id": user.id,
                                "email": getattr(user, "email", ""),
                                "created_at": user.created_at.isoformat() if user.created_at else None,
                                "dry_run": True,
                            }
                        )
                    else:
                        results.append(
                            delete_unpaid_user_account(session, user, upload_root=upload_root)
                        )
                    continue

                policy = get_storage_policy(session, user)
                if not policy.get("purge_due", False):
                    continue

                if dry_run:
                    results.append(
                        {
                            "action": "purged_expired_storage",
                            "user_id": user.id,
                            "email": getattr(user, "email", ""),
                            "package_code": policy.get("package_code"),
                            "purge_at": policy.get("purge_at"),
                            "dry_run": True,
                        }
                    )
                    continue

                deleted_items, freed_bytes = _delete_user_files(user.id, upload_root)
                deleted_convs, deleted_msgs = _delete_user_memory(session, user.id)
                session.commit()

                info = {
                    "action": "purged_expired_storage",
                    "user_id": user.id,
                    "email": getattr(user, "email", ""),
                    "package_code": policy.get("package_code"),
                    "deleted_fs_items": deleted_items,
                    "freed_bytes": freed_bytes,
                    "deleted_conversations": deleted_convs,
                    "deleted_messages": deleted_msgs,
                }
                results.append(info)
                logger.info("Auto-purge selesai: %s", info)

            return {
                "status": "ok",
                "dry_run": dry_run,
                "purged_count": len(results),
                "details": results,
            }
        except Exception:
            session.rollback()
            logger.exception("Terjadi kesalahan saat menjalankan auto-purge.")
            raise
        finally:
            if owns_session:
                session.close()
