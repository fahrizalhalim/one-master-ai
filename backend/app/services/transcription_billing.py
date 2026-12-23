"""Penagihan transkripsi yang seragam untuk semua jalur.

Transkripsi Groq gratis di sisi provider, tetapi kebijakan produk tetap
memotong saldo token pengguna. Semua jalur (endpoint eksplisit, ekstraksi
otomatis saat upload) memakai estimasi tiktoken yang sama dan label transkrip
dibuang lebih dulu agar biaya tidak menghitung preamble.
"""

import re

from sqlalchemy.orm import Session

from app.models.user import User
from app.services.token_counter import estimate_tokens
from app.services.token_service import complete_reservation, reserve_tokens

_TRANSCRIPT_LABEL_RE = re.compile(
    r"^\[Transkrip Audio:[^\]]*\]\s*", flags=re.IGNORECASE,
)


def clean_transcript(text: str) -> str:
    return _TRANSCRIPT_LABEL_RE.sub("", str(text or "")).strip()


def transcript_tokens(text: str) -> int:
    clean = clean_transcript(text)
    if not clean:
        return 0
    return max(1, estimate_tokens(clean))


def bill_transcript_text(
    db: Session,
    user: User,
    text: str,
    *,
    reference: str,
    description: str = "Transkripsi audio AI",
) -> int:
    """Reservasi + settlement transkripsi berdasarkan panjang transkrip."""
    tokens = transcript_tokens(text)
    if tokens <= 0:
        return 0
    reservation = reserve_tokens(
        db=db,
        user=user,
        estimated_tokens=tokens,
        estimated_prompt_tokens=0,
        requested_output_tokens=tokens,
        reference=reference,
        description=description,
    )
    complete_reservation(
        db=db,
        reservation_id=reservation.id,
        actual_tokens=tokens,
        prompt_tokens=0,
        completion_tokens=tokens,
        skill="transcription",
        model="whisper",
        allow_needs_review=True,
    )
    return tokens