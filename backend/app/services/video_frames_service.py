"""C14 — frame video untuk jalur vision.

Video sebelumnya hanya ditranskripsikan audionya (Whisper). Layanan ini
mengekstrak sejumlah frame representatif (maks 8, tersebar merata
sepanjang durasi) sebagai data URL JPEG ternormalisasi, deduplikasi
frame identik (mis. slide statis yang sama), untuk dikirim ke model
vision bersama transkrip — pola yang sama dengan gambar tertanam.
"""

import json
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

from app.services.media_cache import TTLCache

logger = logging.getLogger(__name__)

VIDEO_FRAME_MAX = 8
_VIDEO_MAX_BYTES = 26 * 1024 * 1024
_VIDEO_FRAME_CACHE = TTLCache(maxsize=8, ttl_seconds=1800, name="video_frames")


def _probe_duration(path: Path) -> float | None:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        res = subprocess.run(
            [
                ffprobe, "-v", "error", "-show_entries", "format=duration",
                "-of", "json", str(path),
            ],
            capture_output=True, text=True, timeout=30,
        )
        if res.returncode != 0:
            return None
        dur = float((json.loads(res.stdout or "{}").get("format") or {}).get("duration") or 0)
        return dur if dur > 0 else None
    except Exception:
        return None


def extract_video_frame_data_urls(video_bytes: bytes, ext: str) -> list[str]:
    """Ambil maks 8 frame tersebar merata dari bytes video; [] bila gagal."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not video_bytes:
        return []
    suffix = ext.lower() if ext and ext.startswith(".") else ".mp4"
    urls: list[str] = []
    seen_digests: set[str] = set()
    try:
        from app.services.embedded_figures import _normalize

        with tempfile.TemporaryDirectory(prefix="omai-vfr-") as td:
            src = Path(td) / f"video{suffix}"
            src.write_bytes(video_bytes)
            duration = _probe_duration(src)
            if duration:
                stamps = [
                    duration * (0.05 + 0.9 * (i / max(1, VIDEO_FRAME_MAX - 1)))
                    for i in range(VIDEO_FRAME_MAX)
                ] if VIDEO_FRAME_MAX > 1 else [duration * 0.5]
            else:
                stamps = [1.0]
            for idx, ts in enumerate(stamps):
                frame_path = Path(td) / f"frame{idx}.jpg"
                try:
                    from app.services.conversion_limits import ffmpeg_slot

                    with ffmpeg_slot():
                        subprocess.run(
                            [
                                ffmpeg, "-y", "-ss", f"{ts:.2f}", "-i", str(src),
                                "-frames:v", "1", "-vf", "scale='min(1280,iw)':-2",
                                "-q:v", "3", str(frame_path),
                            ],
                            capture_output=True, timeout=45, check=True,
                        )
                except Exception:
                    continue
                if not frame_path.is_file() or frame_path.stat().st_size == 0:
                    continue
                fig = _normalize(
                    frame_path.read_bytes(), f"frame-{idx + 1}",
                    with_data_url=True,
                )
                if not fig or not fig.get("data_url"):
                    continue
                if fig.get("digest") in seen_digests:
                    continue
                seen_digests.add(fig.get("digest"))
                urls.append(fig["data_url"])
                if len(urls) >= VIDEO_FRAME_MAX:
                    break
    except Exception as exc:
        logger.warning("Ekstraksi frame video dilewati: %s", exc)
        return urls
    return urls


def get_workspace_video_frames(user_id: str, file_id: str) -> list[str]:
    """Frame video milik pengguna dari workspace (kunci storage yang sama)."""
    from app.services.audio_transcription_service import VIDEO_EXTENSIONS, VIDEO_MAX_BYTES
    from app.services.storage_service import user_storage_lock
    from app.services.workspace_service import _find_file_with_root

    try:
        with user_storage_lock(user_id):
            _root, _user_dir, original = _find_file_with_root(user_id, file_id)
            ext = original.suffix.lower()
            if ext not in VIDEO_EXTENSIONS:
                return []
            stat = original.stat()
            if stat.st_size > VIDEO_MAX_BYTES:
                return []
            cache_key = (str(user_id), str(file_id), stat.st_mtime_ns, stat.st_size)
            cached = _VIDEO_FRAME_CACHE.get(cache_key)
            if cached is not None:
                return list(cached)
            data = original.read_bytes()
    except Exception:
        return []

    urls = extract_video_frame_data_urls(data, ext)
    if urls:
        _VIDEO_FRAME_CACHE.set(cache_key, tuple(urls))
    return urls
