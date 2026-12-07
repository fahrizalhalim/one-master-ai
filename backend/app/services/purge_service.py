"""Layanan penghapusan otomatis file & memory untuk paket yang melewati +30 hari kedaluwarsa (purge_due)."""

import fcntl
import logging
import shutil
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy.orm import Session

from app.models.conversation import Conversation, Message
from app.models.database import SessionLocal
from app.models.user import User
from app.services.document_service import STORAGE_DIR
from app.services.storage_service import get_storage_policy, user_storage_lock

logger = logging.getLogger("oma.purge")

UPLOAD_DIR = STORAGE_DIR / "uploads"
PURGE_LOCK_PATH = STORAGE_DIR / ".auto-purge.lock"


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
        root_resolved = upload_root.resolve()
        user_dir = (upload_root / str(user_id)).resolve()

        if (
            not user_dir.exists()
            or not user_dir.is_dir()
            or root_resolved not in user_dir.parents
        ):
            return 0, 0

        for path in user_dir.rglob("*"):
            if path.is_file() and not path.is_symlink():
                try:
                    freed_bytes += path.stat().st_size
                except OSError:
                    pass

        for child in list(user_dir.iterdir()):
            try:
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink(missing_ok=True)
                deleted_items += 1
            except OSError as exc:
                logger.warning(
                    "Gagal menghapus item %s milik user_id=%s: %s",
                    child,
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


def purge_expired_user_data(
    db: Session | None = None,
    upload_root: Path = UPLOAD_DIR,
    dry_run: bool = False,
) -> dict:
    """Memeriksa semua user dengan status purge_due dan membersihkan file + memory."""
    with _global_purge_lock() as acquired:
        if not acquired:
            return {"status": "skipped_locked", "purged_count": 0, "details": []}

        owns_session = db is None
        session = db or SessionLocal()
        results = []

        try:
            users = session.query(User).filter(User.role != "admin").all()

            for user in users:
                policy = get_storage_policy(session, user)
                if not policy.get("purge_due", False):
                    continue

                if dry_run:
                    results.append(
                        {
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
            logger.exception("Terjadi kesalahan sat menjalankan auto-purge.")
            raise
        finally:
            if owns_session:
                session.close()
