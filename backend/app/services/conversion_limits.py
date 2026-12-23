"""Pembatas konkurensi proses berat: LibreOffice dan ffmpeg."""

from __future__ import annotations

import threading
from contextlib import contextmanager

from app.services import metrics_service as metrics

LIBREOFFICE_MAX_CONCURRENCY = 2
FFMPEG_MAX_CONCURRENCY = 2
LIBREOFFICE_WAIT_TIMEOUT = 120.0
FFMPEG_WAIT_TIMEOUT = 120.0

_LIBREOFFICE_SEMAPHORE = threading.BoundedSemaphore(LIBREOFFICE_MAX_CONCURRENCY)
_FFMPEG_SEMAPHORE = threading.BoundedSemaphore(FFMPEG_MAX_CONCURRENCY)


class ConversionBusyError(RuntimeError):
    """Slot konversi penuh melewati batas tunggu."""


@contextmanager
def _slot(semaphore: threading.BoundedSemaphore, name: str, timeout: float):
    acquired = semaphore.acquire(timeout=timeout)
    if not acquired:
        metrics.inc(f"conversion_busy.{name}")
        raise ConversionBusyError(
            f"Antrean konversi {name} penuh; coba lagi beberapa saat lagi."
        )
    try:
        yield
    finally:
        semaphore.release()


@contextmanager
def libreoffice_slot(timeout: float | None = None):
    with _slot(
        _LIBREOFFICE_SEMAPHORE,
        "libreoffice",
        LIBREOFFICE_WAIT_TIMEOUT if timeout is None else timeout,
    ):
        yield


@contextmanager
def ffmpeg_slot(timeout: float | None = None):
    with _slot(
        _FFMPEG_SEMAPHORE,
        "ffmpeg",
        FFMPEG_WAIT_TIMEOUT if timeout is None else timeout,
    ):
        yield
