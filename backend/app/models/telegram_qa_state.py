"""State JSON QA support bot pusat agar konsisten lintas worker."""

from datetime import datetime

from sqlalchemy import Column, DateTime, String, Text

from app.models.database import Base


class TelegramQaState(Base):
    __tablename__ = "telegram_qa_state"

    id = Column(String(32), primary_key=True)
    state_json = Column(Text, nullable=False)
    updated_at = Column(
        DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )
