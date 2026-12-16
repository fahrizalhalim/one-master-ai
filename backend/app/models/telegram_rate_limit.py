"""Rate limit per chat untuk bot Telegram pengguna.

Satu baris per chat_id. Mencatat jumlah pesan AI yang sudah diproses
dalam jendela waktu 60 detik agar satu pengguna tidak bisa membakar
token & kuota provider melalui spam pesan.
"""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Integer
from sqlalchemy.orm import Mapped, mapped_column

from app.models.database import Base


class TelegramRateLimit(Base):
    __tablename__ = "telegram_rate_limits"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    window_start: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.utcnow
    )
