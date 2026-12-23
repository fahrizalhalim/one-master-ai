"""Registry metrik runtime ringan (in-process) untuk observabilitas admin."""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any

_LOCK = threading.Lock()
_COUNTERS: dict[str, float] = {}
_OBSERVATIONS: dict[str, dict[str, float]] = {}


def inc(name: str, amount: float = 1.0) -> None:
    try:
        key = str(name or "").strip()
        if not key:
            return
        with _LOCK:
            _COUNTERS[key] = _COUNTERS.get(key, 0.0) + float(amount)
    except Exception:
        pass


def observe(name: str, value: float) -> None:
    try:
        key = str(name or "").strip()
        if not key:
            return
        val = float(value)
        with _LOCK:
            item = _OBSERVATIONS.get(key)
            if item is None:
                _OBSERVATIONS[key] = {
                    "count": 1.0,
                    "sum": val,
                    "min": val,
                    "max": val,
                }
            else:
                item["count"] += 1.0
                item["sum"] += val
                if val < item["min"]:
                    item["min"] = val
                if val > item["max"]:
                    item["max"] = val
    except Exception:
        pass


def snapshot() -> dict[str, Any]:
    with _LOCK:
        counters = dict(_COUNTERS)
        observations = {
            k: {
                "count": int(v["count"]),
                "sum": round(float(v["sum"]), 6),
                "min": round(float(v["min"]), 6),
                "max": round(float(v["max"]), 6),
                "avg": round(float(v["sum"]) / float(v["count"]), 6)
                if v["count"]
                else 0.0,
            }
            for k, v in _OBSERVATIONS.items()
        }
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "counters": counters,
        "observations": observations,
    }


def reset() -> None:
    with _LOCK:
        _COUNTERS.clear()
        _OBSERVATIONS.clear()
