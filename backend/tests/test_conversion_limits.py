"""Tes pembatas konkurensi konversi LibreOffice/ffmpeg."""

import pytest

from app.services import conversion_limits as cl


def test_libreoffice_slot_rejects_when_exhausted():
    sem = cl._LIBREOFFICE_SEMAPHORE
    acquired = []
    while sem.acquire(blocking=False):
        acquired.append(True)
    try:
        with pytest.raises(cl.ConversionBusyError):
            with cl.libreoffice_slot(timeout=0.01):
                pass
    finally:
        for _ in acquired:
            sem.release()
    with cl.libreoffice_slot(timeout=0.1):
        pass


def test_ffmpeg_slot_rejects_when_exhausted():
    sem = cl._FFMPEG_SEMAPHORE
    acquired = []
    while sem.acquire(blocking=False):
        acquired.append(True)
    try:
        with pytest.raises(cl.ConversionBusyError):
            with cl.ffmpeg_slot(timeout=0.01):
                pass
    finally:
        for _ in acquired:
            sem.release()
    with cl.ffmpeg_slot(timeout=0.1):
        pass
