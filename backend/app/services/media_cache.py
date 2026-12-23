"""Cache in-memory kecil untuk hasil ekstraksi media yang mahal.

Nilai cache tidak boleh dimutasi pemanggil; getter layanan media mengembalikan
salinan dangkal. Kunci menyertakan mtime+ukuran file agar file yang diganti
otomatis memakai hasil ekstraksi baru.
"""

from collections import OrderedDict
from importlib import import_module
from threading import Lock
from time import monotonic
from typing import Any

from app.services import metrics_service as metrics


class TTLCache:
    def __init__(
        self,
        *,
        maxsize: int = 16,
        ttl_seconds: float = 1800.0,
        name: str = "cache",
    ) -> None:
        self._maxsize = max(1, int(maxsize))
        self._ttl = max(0.0, float(ttl_seconds))
        self._name = str(name or "cache")
        self._lock = Lock()
        self._data: OrderedDict[Any, tuple[float, Any]] = OrderedDict()

    def get(self, key: Any, default: Any = None) -> Any:
        now = monotonic()
        with self._lock:
            item = self._data.get(key)
            if item is None:
                metrics.inc(f"cache_miss.{self._name}")
                return default
            expires_at, value = item
            if expires_at <= now:
                self._data.pop(key, None)
                metrics.inc(f"cache_miss.{self._name}")
                return default
            self._data.move_to_end(key)
            metrics.inc(f"cache_hit.{self._name}")
            return value

    def set(self, key: Any, value: Any) -> None:
        now = monotonic()
        with self._lock:
            self._data[key] = (now + self._ttl, value)
            self._data.move_to_end(key)
            while len(self._data) > self._maxsize:
                self._data.popitem(last=False)
            metrics.inc(f"cache_set.{self._name}")

    def invalidate(self, predicate) -> None:
        with self._lock:
            for key in [k for k in self._data if predicate(k)]:
                self._data.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


_MEDIA_CACHE_ATTRS = (
    ("app.services.embedded_figures", "_FIGURE_CACHE"),
    ("app.services.video_frames_service", "_VIDEO_FRAME_CACHE"),
)


def invalidate_media_cache(user_id: str, file_id: str | None = None) -> None:
    """Buang hasil ekstraksi media user (semua file atau satu file)."""
    uid = str(user_id)
    fid = None if file_id is None else str(file_id)

    def stale(key: Any) -> bool:
        if not isinstance(key, tuple) or not key:
            return False
        if str(key[0]) != uid:
            return False
        return fid is None or (len(key) > 1 and str(key[1]) == fid)

    for module_name, attr in _MEDIA_CACHE_ATTRS:
        try:
            cache = getattr(import_module(module_name), attr, None)
            if cache is not None:
                cache.invalidate(stale)
        except Exception:
            continue