"""Dedup durable update webhook untuk bot admin, QA, dan automation."""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.database import Base


class TelegramBotUpdate(Base):
    __tablename__ = "telegram_bot_updates"

    __table_args__ = (
        UniqueConstraint(
            "bot_key",
            "update_id",
            name="uq_telegram_bot_updates_bot_update",
        ),
        Index("ix_telegram_bot_updates_created_at", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    bot_key: Mapped[str] = mapped_column(String(32), nullable=False)
    update_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False
    )
