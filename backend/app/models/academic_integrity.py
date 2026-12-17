"""Model hasil pemeriksaan integritas akademik online."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.database import Base


class AcademicIntegrityCheck(Base):
    """Hasil pemeriksaan integritas akademik (online source discovery + similarity)."""

    __tablename__ = "academic_integrity_checks"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True,
        default=lambda: str(uuid.uuid4())
    )

    user_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("users_jwt.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # Referensi file yang diperiksa (jika ada, dari File Saya).
    file_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    filename: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Metadata intake.
    doc_type: Mapped[str] = mapped_column(String(40), nullable=False, default="skripsi")
    language: Mapped[str] = mapped_column(String(10), nullable=False, default="id")
    field: Mapped[str | None] = mapped_column(String(100), nullable=True)
    title: Mapped[str | None] = mapped_column(String(500), nullable=True)

    # Konsentrasi privasi: apakah pengguna mengizinkan kueri fragmen teks.
    allow_fragment_queries: Mapped[bool] = mapped_column(default=False)

    # Keempat keluaran terpisah (tidak digabung menjadi satu skor).
    similarity: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    attribution: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    ai_indicators: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    reference_verification: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)

    # Ringkasan pencarian sumber online.
    sources_searched: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    full_texts_compared: Mapped[int] = mapped_column(default=0)
    metadata_leads: Mapped[int] = mapped_column(default=0)

    # Keterbatasan dan catatan.
    limitations: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    excluded_sections: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)

    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), nullable=False
    )
