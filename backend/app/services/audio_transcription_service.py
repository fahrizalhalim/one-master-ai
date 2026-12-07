"""Transkripsi file audio gratis menggunakan Groq Whisper (whisper-large-v3-turbo)."""

import logging
import mimetypes
import httpx
from app.core.config import GROQ_API_KEY, GROQ_BASE_URL

logger = logging.getLogger(__name__)

AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".ogg", ".webm", ".flac"}
AUDIO_MAX_BYTES = 25 * 1024 * 1024  # Batas maksimal Groq Whisper free tier (25 MB)
GROQ_WHISPER_MODEL = "whisper-large-v3-turbo"


def transcribe_audio_bytes(audio_bytes: bytes, filename: str) -> str:
    """Kirim byte audio ke Groq Whisper dan kembalikan teks transkrip berlabel."""
    if not GROQ_API_KEY:
        raise RuntimeError("GROQ_API_KEY belum dikonfigurasi.")
    if not audio_bytes:
        return ""
    if len(audio_bytes) > AUDIO_MAX_BYTES:
        raise RuntimeError("Ukuran file audio melebihi batas 25 MB.")

    mime_type = mimetypes.guess_type(filename)[0] or "audio/mpeg"
    url = f"{GROQ_BASE_URL.rstrip('/')}/audio/transcriptions"

    try:
        with httpx.Client(timeout=120.0) as client:
            resp = client.post(
                url,
                headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
                files={"file": (filename, audio_bytes, mime_type)},
                data={
                    "model": GROQ_WHISPER_MODEL,
                    "response_format": "json",
                },
            )
        if resp.status_code >= 400:
            logger.warning(
                "Groq Whisper gagal (%s): %s",
                resp.status_code,
                resp.text[:300],
            )
            raise RuntimeError(f"Groq Whisper HTTP {resp.status_code}")

        payload = resp.json()
        transcript = str(payload.get("text") or "").strip()
        if not transcript:
            return ""
        return f"[Transkrip Audio: {filename}]\n\n{transcript}"
    except Exception as exc:
        logger.warning("Transkripsi audio gagal untuk %s: %s", filename, exc)
        raise
