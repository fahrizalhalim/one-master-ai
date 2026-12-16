"""Sesi refresh token per perangkat (B9).

Satu baris per perangkat/browser yang login. Refresh token asli hanya
ada di cookie HttpOnly klien; database hanya menyimpan hash SHA-256.
Sesi dapat dicabut per perangkat (revoked_at) dan otomatis mati bila
token_version akun berubah (logout-all / ganti password) atau kedaluwarsa.
Rotasi: setiap pemakaian refresh menerbitkan token baru dan mencabut
yang lama; pemakaian token lama di luar jendela grace dianggap reuse.
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.database import Base


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class RefreshSession(Base):
    __tablename__ = "refresh_sessions"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users_jwt.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    token_hash: Mapped[str] = mapped_column(
        String(64), unique=True, index=True, nullable=False
    )
    # Snapshot token_version akun saat sesi diterbitkan; refresh ditolak
    # bila versi akun sudah berubah (sesi lama ikut mati tanpa sapuan).
    token_version: Mapped[int] = mapped_column(Integer, nullable=False)
    user_agent: Mapped[str] = mapped_column(String(255), default="")
    ip: Mapped[str] = mapped_column(String(45), default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=_utc_now
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime, index=True, nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Alasan pencabutan: rotated (rotasi normal — satu-satunya yang
    # boleh memakai grace), logout, revoked (massal), version_bump.
    revoked_reason: Mapped[str | None] = mapped_column(
        String(20), nullable=True
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
