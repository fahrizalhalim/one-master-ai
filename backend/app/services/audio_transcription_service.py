"""Transkripsi file audio gratis menggunakan Groq Whisper (whisper-large-v3-turbo)."""

import json
import logging
import mimetypes
import shutil
import subprocess
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import monotonic
import httpx
from sqlalchemy.orm import Session
from app.core.config import GROQ_API_KEY, GROQ_BASE_URL
from app.services import metrics_service as metrics
from app.services.conversion_limits import ffmpeg_slot

logger = logging.getLogger(__name__)

AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".ogg", ".webm", ".flac"}
EXTRA_AUDIO_EXTENSIONS = {".opus", ".aac", ".wma", ".aif", ".aiff", ".oga"}
ALL_AUDIO_EXTENSIONS = AUDIO_EXTENSIONS | EXTRA_AUDIO_EXTENSIONS
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".avi", ".3gp"}
MEDIA_EXTENSIONS = ALL_AUDIO_EXTENSIONS | VIDEO_EXTENSIONS
WHISPER_NATIVE_EXTENSIONS = AUDIO_EXTENSIONS
AUDIO_MAX_MB = 25
VIDEO_MAX_MB = 26
AUDIO_MAX_BYTES = AUDIO_MAX_MB * 1024 * 1024  # Batas upload audio Web API / Groq Whisper
VIDEO_MAX_BYTES = VIDEO_MAX_MB * 1024 * 1024  # Batas upload & ekstraksi frame video Web API
TELEGRAM_PUBLIC_API_MAX_BYTES = 20 * 1000000
TELEGRAM_AUDIO_MAX_MB = 20
TELEGRAM_VIDEO_MAX_MB = 20
TELEGRAM_AUDIO_MAX_BYTES = TELEGRAM_AUDIO_MAX_MB * 1000000
TELEGRAM_VIDEO_MAX_BYTES = TELEGRAM_VIDEO_MAX_MB * 1000000
GROQ_WHISPER_MODEL = "whisper-large-v3-turbo"

TRANSCRIBE_MAX_SECONDS = 15 * 60
TRANSCRIBE_MAX_PER_HOUR = 10
TRANSCRIBE_MAX_QUEUE = 8
TRANSCRIBE_QUEUE_TIMEOUT = 180.0
_TRANSCRIBE_SEMAPHORE = threading.BoundedSemaphore(2)
_TRANSCRIBE_QUEUE_LOCK = threading.Lock()
_TRANSCRIBE_QUEUED = 0


class TranscriptionPolicyError(RuntimeError):
    """Transkripsi ditolak kebijakan (durasi terlalu panjang / rate limit)."""

    def __init__(self, message: str, *, status_code: int = 422):
        super().__init__(message)
        self.status_code = int(status_code)


def _probe_duration_bytes(data: bytes, filename: str) -> float | None:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe or not data:
        return None
    suffix = Path(filename).suffix.lower() or ".bin"
    try:
        with tempfile.TemporaryDirectory(prefix="omai-probe-") as td:
            src = Path(td) / f"in{suffix}"
            src.write_bytes(data)
            res = subprocess.run(
                [
                    ffprobe, "-v", "error", "-show_entries", "format=duration",
                    "-of", "json", str(src),
                ],
                capture_output=True, text=True, timeout=30,
            )
            if res.returncode != 0:
                return None
            duration = float(
                (json.loads(res.stdout or "{}").get("format") or {}).get("duration") or 0
            )
            return duration if duration > 0 else None
    except Exception:
        return None


def enforce_media_duration(data: bytes, filename: str) -> float | None:
    """Tolak media yang lebih panjang dari TRANSCRIBE_MAX_SECONDS."""
    duration = _probe_duration_bytes(data, filename)
    if duration is not None and duration > TRANSCRIBE_MAX_SECONDS:
        metrics.inc("transcription_policy_rejected.duration")
        raise TranscriptionPolicyError(
            f"Durasi media {duration / 60:.1f} menit melebihi batas "
            f"{TRANSCRIBE_MAX_SECONDS // 60} menit."
        )
    return duration


def check_transcription_rate_limit(
    user_id: str,
    db: Session | None = None,
) -> None:
    """Batas transkripsi per pengguna per jam berbasis riwayat TokenUsage."""
    from sqlalchemy import func

    from app.models.token_usage import TokenUsage

    owns_session = False
    if db is None:
        from app.models.database import SessionLocal

        db = SessionLocal()
        owns_session = True
    try:
        since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1)
        used = (
            db.query(func.count(TokenUsage.id))
            .filter(
                TokenUsage.user_id == str(user_id),
                TokenUsage.skill == "transcription",
                TokenUsage.created_at >= since,
            )
            .scalar()
            or 0
        )
    finally:
        if owns_session:
            db.close()
    if int(used) >= TRANSCRIBE_MAX_PER_HOUR:
        metrics.inc("transcription_policy_rejected.rate_limit")
        raise TranscriptionPolicyError(
            f"Batas transkripsi {TRANSCRIBE_MAX_PER_HOUR} per jam tercapai. "
            "Coba lagi nanti.",
            status_code=429,
        )


def _compress_audio_if_needed(audio_bytes: bytes, filename: str) -> tuple[bytes, str]:
    """Padatkan audio > 8 MB menjadi mono 16 kHz agar unggahan ke Whisper cepat dan stabil."""
    if len(audio_bytes) <= 8 * 1024 * 1024 or not shutil.which("ffmpeg"):
        return audio_bytes, filename
    suffix = Path(filename).suffix.lower() or ".mp3"
    try:
        with tempfile.TemporaryDirectory(prefix="omai-aud-") as td:
            src = Path(td) / f"in{suffix}"
            dst = Path(td) / "out.mp3"
            src.write_bytes(audio_bytes)
            with ffmpeg_slot():
                subprocess.run(
                    ["ffmpeg", "-y", "-i", str(src), "-ac", "1", "-ar", "16000", "-b:a", "32k", str(dst)],
                    capture_output=True,
                    timeout=60,
                    check=True,
                )
            if dst.is_file() and dst.stat().st_size > 0:
                return dst.read_bytes(), f"{Path(filename).stem}.mp3"
    except Exception as exc:
        logger.warning("Kompresi ffmpeg dilewati untuk %s: %s", filename, exc)
    return audio_bytes, filename


def _extract_audio_with_ffmpeg(audio_bytes: bytes, filename: str) -> tuple[bytes, str]:
    """Ekstrak/konversi audio & video (opus/aac/wma/aiff/oga/mp4/mov/mkv/avi/3gp)
    menjadi MP3 mono 16 kHz yang diterima Whisper, memakai ffmpeg lokal."""
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg tidak tersedia untuk memproses format media ini.")
    suffix = Path(filename).suffix.lower() or ".bin"
    with tempfile.TemporaryDirectory(prefix="omai-audx-") as td:
        src = Path(td) / f"in{suffix}"
        dst = Path(td) / "out.mp3"
        src.write_bytes(audio_bytes)
        try:
            with ffmpeg_slot():
                subprocess.run(
                    ["ffmpeg", "-y", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k", str(dst)],
                    capture_output=True,
                    timeout=300,
                    check=True,
                )
        except Exception as exc:
            raise RuntimeError(f"Gagal mengekstrak audio dengan ffmpeg: {exc}") from exc
        if not dst.is_file() or dst.stat().st_size == 0:
            raise RuntimeError("Hasil ekstraksi audio ffmpeg kosong.")
        return dst.read_bytes(), f"{Path(filename).stem}.mp3"


def transcribe_audio_bytes(audio_bytes: bytes, filename: str) -> str:
    """Kirim byte audio ke Groq Whisper (antrean terbatas + batas durasi)."""
    global _TRANSCRIBE_QUEUED
    enforce_media_duration(audio_bytes, filename)
    with _TRANSCRIBE_QUEUE_LOCK:
        if _TRANSCRIBE_QUEUED >= TRANSCRIBE_MAX_QUEUE:
            metrics.inc("transcription_policy_rejected.queue_full")
            raise TranscriptionPolicyError(
                "Antrean transkripsi sedang penuh. Coba lagi beberapa saat lagi.",
                status_code=429,
            )
        _TRANSCRIBE_QUEUED += 1
    acquired = False
    try:
        acquired = _TRANSCRIBE_SEMAPHORE.acquire(timeout=TRANSCRIBE_QUEUE_TIMEOUT)
        if not acquired:
            metrics.inc("transcription_policy_rejected.queue_timeout")
            raise TranscriptionPolicyError(
                "Antrean transkripsi penuh terlalu lama. Coba lagi beberapa saat lagi.",
                status_code=429,
            )
        started = monotonic()
        try:
            return _transcribe_audio_bytes_impl(audio_bytes, filename)
        except TranscriptionPolicyError:
            raise
        except Exception:
            metrics.inc("transcription_failures")
            raise
        finally:
            metrics.observe("transcription_duration_seconds", monotonic() - started)
    finally:
        with _TRANSCRIBE_QUEUE_LOCK:
            _TRANSCRIBE_QUEUED = max(0, _TRANSCRIBE_QUEUED - 1)
        if acquired:
            _TRANSCRIBE_SEMAPHORE.release()


def _transcribe_audio_bytes_impl(audio_bytes: bytes, filename: str) -> str:
    """Kirim byte audio ke Groq Whisper dan kembalikan teks transkrip berlabel."""
    if not GROQ_API_KEY:
        raise RuntimeError("GROQ_API_KEY belum dikonfigurasi.")
    if not audio_bytes:
        return ""
    suffix = Path(filename).suffix.lower()
    if suffix in VIDEO_EXTENSIONS:
        if len(audio_bytes) > VIDEO_MAX_BYTES:
            raise RuntimeError(f"Ukuran file video melebihi batas {VIDEO_MAX_MB} MB.")
        audio_bytes, filename = _extract_audio_with_ffmpeg(audio_bytes, filename)
        audio_bytes, filename = _compress_audio_if_needed(audio_bytes, filename)
        if len(audio_bytes) > AUDIO_MAX_BYTES:
            raise RuntimeError(
                f"Ukuran trek audio hasil ekstraksi video melebihi batas {AUDIO_MAX_MB} MB."
            )
    else:
        if len(audio_bytes) > AUDIO_MAX_BYTES:
            raise RuntimeError(f"Ukuran file audio melebihi batas {AUDIO_MAX_MB} MB.")
        if suffix not in WHISPER_NATIVE_EXTENSIONS:
            audio_bytes, filename = _extract_audio_with_ffmpeg(audio_bytes, filename)
        audio_bytes, filename = _compress_audio_if_needed(audio_bytes, filename)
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
