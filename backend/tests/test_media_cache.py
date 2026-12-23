"""Tes cache ekstraksi media (TTL, invalidasi mtime, salinan aman)."""

import time
from types import SimpleNamespace

import pytest

from app.services import embedded_figures, media_cache


def test_ttl_cache_get_set_and_copy_semantics():
    cache = media_cache.TTLCache(maxsize=2, ttl_seconds=60)
    cache.set("a", ({"figures": [1]},))
    assert cache.get("a") == ({"figures": [1]},)

    cache.set("b", ("b",))
    cache.set("c", ("c",))
    assert cache.get("a") is None  # evicted LRU


def test_ttl_cache_expires(monkeypatch):
    clock = {"now": 100.0}
    monkeypatch.setattr(media_cache, "monotonic", lambda: clock["now"])
    cache = media_cache.TTLCache(maxsize=2, ttl_seconds=10)
    cache.set("k", "v")
    clock["now"] += 5
    assert cache.get("k") == "v"
    clock["now"] += 6
    assert cache.get("k") is None


def test_invalidate_media_cache_by_user_and_file(monkeypatch):
    from app.services import video_frames_service

    figure_cache = media_cache.TTLCache(maxsize=8, ttl_seconds=60)
    video_cache = media_cache.TTLCache(maxsize=8, ttl_seconds=60)
    monkeypatch.setattr(embedded_figures, "_FIGURE_CACHE", figure_cache)
    monkeypatch.setattr(video_frames_service, "_VIDEO_FRAME_CACHE", video_cache)

    figure_cache.set(("u1", "f1", ".pdf", 1, 10), ("fig",))
    figure_cache.set(("u1", "f2", ".pdf", 1, 10), ("fig2",))
    video_cache.set(("u1", "f1", 1, 10), ("frame",))
    video_cache.set(("u2", "f1", 1, 10), ("other",))

    media_cache.invalidate_media_cache("u1", "f1")
    assert figure_cache.get(("u1", "f1", ".pdf", 1, 10)) is None
    assert figure_cache.get(("u1", "f2", ".pdf", 1, 10)) is not None
    assert video_cache.get(("u1", "f1", 1, 10)) is None
    assert video_cache.get(("u2", "f1", 1, 10)) is not None

    media_cache.invalidate_media_cache("u1")
    assert figure_cache.get(("u1", "f2", ".pdf", 1, 10)) is None


def test_workspace_figures_cached_until_file_changes(tmp_path, monkeypatch):
    original = tmp_path / "dokumen.pdf"
    original.write_bytes(b"v1")
    user_dir = tmp_path

    monkeypatch.setattr(
        "app.services.workspace_service._find_file_with_root",
        lambda user_id, file_id: (tmp_path, user_dir, original),
    )
    calls = {"n": 0}
    figures = [{"source": "halaman 1", "width": 800, "height": 600, "data_url": "data:x"}]

    def fake_extract(data, ext, *, with_data_url=True, max_figures=8):
        calls["n"] += 1
        return [dict(fig) for fig in figures]

    monkeypatch.setattr(embedded_figures, "extract_embedded_figures", fake_extract)
    embedded_figures._FIGURE_CACHE.clear()

    first = embedded_figures.get_workspace_figures("u1", "f1")
    second = embedded_figures.get_workspace_figures("u1", "f1")
    assert calls["n"] == 1
    assert first == second == figures
    assert first[0] is not second[0]  # salinan, bukan objek cache bersama

    time.sleep(0.01)
    original.write_bytes(b"v2-longer")
    embedded_figures.get_workspace_figures("u1", "f1")
    assert calls["n"] == 2