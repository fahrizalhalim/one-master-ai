"""Audit log untuk aksi administrasi Telegram (top-up, paket, broadcast, DM)."""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.database import Base


class AdminActionLog(Base):
    __tablename__ = "admin_action_logs"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    admin_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users_jwt.id", ondelete="SET NULL"), nullable=True, index=True
    )
    admin_tg_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    target_email: Mapped[str | None] = mapped_column(String(254), nullable=True, index=True)
    detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)

    __table_args__ = (
        Index("ix_admin_action_logs_admin_created", "admin_user_id", "created_at"),
    )
