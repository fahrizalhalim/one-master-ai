import os
import re
import math
import hashlib
import threading
from datetime import datetime, timedelta, timezone
from app.core.config import DATABASE_URL

try:
    import psycopg
except ImportError:
    psycopg = None  # type: ignore[assignment]

_DSN = (DATABASE_URL or "").replace("postgresql+psycopg://", "postgresql://").replace("postgres://", "postgresql://")
_SIMILARITY_THRESHOLD = float(os.getenv("SEMANTIC_CACHE_THRESHOLD", "0.82"))
_CACHE_TTL_HOURS = int(os.getenv("SEMANTIC_CACHE_TTL_HOURS", "168"))
_DIM = 1536

_STOPWORDS = {
    "apa", "itu", "yang", "dan", "di", "ke", "dari", "untuk", "pada", "dengan",
    "adalah", "jelaskan", "pengertian", "definisi", "bagaimana", "cara", "tolong",
    "sebutkan", "mengapa", "kenapa", "dalam", "atau", "ini", "tersebut", "ya", "dong",
}


class ConsecutiveCircuitBreaker:
    """Memutus jalur provider setelah gagal berturut-turut sejumlah threshold."""
    def __init__(self, threshold: int = 3, open_seconds: int = 60) -> None:
        self.threshold = threshold
        self.open_seconds = open_seconds
        self._lock = threading.Lock()
        self._streak: dict[str, int] = {}
        self._open_until: dict[str, datetime] = {}

    def is_open(self, key: str) -> bool:
        with self._lock:
            until = self._open_until.get(key)
            if not until:
                return False
            if datetime.now(timezone.utc) >= until:
                del self._open_until[key]
                self._streak[key] = 0
                return False
            return True

    def record_failure(self, key: str) -> bool:
        with self._lock:
            cnt = self._streak.get(key, 0) + 1
            self._streak[key] = cnt
            if cnt >= self.threshold:
                self._open_until[key] = datetime.now(timezone.utc) + timedelta(seconds=self.open_seconds)
                return True
            return False

    def record_success(self, key: str) -> None:
        with self._lock:
            self._streak[key] = 0
            self._open_until.pop(key, None)

    def reset(self, key: str | None = None) -> None:
        with self._lock:
            if key:
                self._streak.pop(key, None)
                self._open_until.pop(key, None)
            else:
                self._streak.clear()
                self._open_until.clear()


circuit_breaker = ConsecutiveCircuitBreaker(threshold=3, open_seconds=60)


def _normalize_text(text: str) -> list[str]:
    low = (text or "").lower()
    # Normalisasi sinonim umum teknis/akademik Indonesia-Inggris
    synonyms = {
        "database": "basis_data",
        "basis data": "basis_data",
        "perancangan": "desain",
        "pengertian": "definisi",
        "fungsi": "kegunaan",
        "manfaat": "kegunaan",
        "perbedaan": "beda",
        "beda": "beda",
    }
    for k, v in synonyms.items():
        low = low.replace(k, v)
    tokens = [t for t in re.findall(r"[a-z0-9_]+", low) if t not in _STOPWORDS and len(t) > 1]
    return tokens


def _get_embedding(text: str) -> list[float] | None:
    """Menghasilkan vektor L2-normalized 1536-dimensi lokal (word + char trigram hashing)."""
    clean = (text or "").strip()
    if len(clean) < 8 or len(clean) > 2000:
        return None
    tokens = _normalize_text(clean)
    if not tokens:
        return None

    vec = [0.0] * _DIM
    features: list[tuple[str, float]] = []
    for tok in tokens:
        features.append((f"w:{tok}", 2.0))
        padded = f"<{tok}>"
        for i in range(len(padded) - 2):
            features.append((f"c:{padded[i:i+3]}", 1.0))

    for feat, weight in features:
        h = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(h[:4], "big") % _DIM
        sign = 1.0 if (h[4] & 1) == 0 else -1.0
        vec[idx] += sign * weight

    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0.0:
        return None
    return [v / norm for v in vec]


def lookup_semantic_cache(prompt: str) -> dict | None:
    if not psycopg or not _DSN:
        return None
    emb = _get_embedding(prompt)
    if not emb:
        return None
    vec_literal = "[" + ",".join(f"{x:.6f}" for x in emb) + "]"
    try:
        with psycopg.connect(_DSN, connect_timeout=2) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, response_text, provider, model,
                           1 - (embedding <=> %s::vector) AS similarity
                    FROM semantic_cache
                    WHERE expires_at > NOW()
                      AND 1 - (embedding <=> %s::vector) >= %s
                    ORDER BY embedding <=> %s::vector ASC
                    LIMIT 1;
                    """,
                    (vec_literal, vec_literal, _SIMILARITY_THRESHOLD, vec_literal),
                )
                row = cur.fetchone()
                if row:
                    cid, ans, prov, mod, sim = row
                    cur.execute("UPDATE semantic_cache SET hit_count = hit_count + 1 WHERE id = %s;", (cid,))
                    conn.commit()
                    print(f"[semantic_cache] CACHE_HIT id={cid} sim={sim:.4f} asal={prov}:{mod}", flush=True)
                    # Cache hit tetap ditagihkan ke kuota user secara proporsional
                    # (estimasi dari panjang prompt & jawaban), bukan 0 token.
                    return {
                        "text": ans,
                        "prompt_tokens": max(1, (len(prompt) + 2) // 3),
                        "completion_tokens": max(1, (len(ans) + 2) // 3),
                        "provider": f"cache:{prov}",
                        "model": mod,
                        "provider_route": "semantic_cache",
                    }
    except Exception as exc:
        print(f"[semantic_cache] Query lookup error: {exc}", flush=True)
    return None


def store_semantic_cache(prompt: str, answer: str, provider: str, model: str) -> None:
    if not psycopg or not _DSN or not answer or len(answer.strip()) < 10:
        return
    emb = _get_embedding(prompt)
    if not emb:
        return
    vec_literal = "[" + ",".join(f"{x:.6f}" for x in emb) + "]"
    try:
        with psycopg.connect(_DSN, connect_timeout=2) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO semantic_cache (query_text, embedding, response_text, provider, model, expires_at)
                    VALUES (%s, %s::vector, %s, %s, %s, NOW() + (%s || ' hours')::INTERVAL);
                    """,
                    (prompt.strip(), vec_literal, answer.strip(), provider, model, str(_CACHE_TTL_HOURS)),
                )
            conn.commit()
    except Exception as exc:
        print(f"[semantic_cache] Store error: {exc}", flush=True)
