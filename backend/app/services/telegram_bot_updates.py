"""Klaim update webhook secara idempoten lintas retry Telegram."""

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.telegram_bot_update import TelegramBotUpdate


def claim_telegram_bot_update(db: Session, bot_key: str, update_id: int) -> bool:
    """True hanya untuk update_id pertama yang tercatat untuk bot tersebut."""
    db.add(TelegramBotUpdate(bot_key=str(bot_key), update_id=int(update_id)))
    try:
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        return False
