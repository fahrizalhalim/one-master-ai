"""Percobaan rate-limit auth yang persisten di database (B7).

Satu baris per percobaan login/register. Kunci bucket disimpan sebagai
hash SHA-256 agar IP/identifier mentah tidak tersimpan di DB. Karena
tersimpan di PostgreSQL, counter bertahan lintas proses/worker dan
restart backend — tidak ter-reset seperti limiter in-memory sebelumnya.
Baris kedaluwarsa dibersihkan oportunistik oleh pemanggil.
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.database import Base


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class LoginRateLimitAttempt(Base):
    __tablename__ = "login_rate_limit_attempts"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    key_hash: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, index=True, nullable=False, default=_utc_now
    )
