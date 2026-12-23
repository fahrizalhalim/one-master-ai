"""Antrean persisten untuk job tindak lanjut file bot Telegram pusat."""

from datetime import datetime

from sqlalchemy import Column, DateTime, Integer, String, Text

from app.models.database import Base


class TelegramFollowupJob(Base):
    __tablename__ = "telegram_followup_jobs"

    id = Column(String, primary_key=True)
    callback_id = Column(String(128), nullable=False, unique=True, index=True)
    user_id = Column(String, nullable=False, index=True)
    chat_id = Column(String, nullable=False)
    file_id = Column(String(32), nullable=False)
    option_index = Column(Integer, nullable=False)
    status = Column(String(32), nullable=False, default="pending", index=True)
    attempts = Column(Integer, nullable=False, default=0)
    payload_json = Column(Text, nullable=False)
    error_code = Column(String(128), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )
    completed_at = Column(DateTime, nullable=True)
