import os
import threading
from datetime import datetime, timedelta, timezone

from app.core.config import DATABASE_URL
from app.services import embedding_service
from app.services.token_counter import estimate_tokens

try:
    import psycopg
except ImportError:
    psycopg = None  # type: ignore[assignment]

_DSN = (DATABASE_URL or "").replace("postgresql+psycopg://", "postgresql://").replace("postgres://", "postgresql://")
# Threshold 0.82 dikalibrasi 16 Des 2026 pada model neural 384-dim yang sama
# dengan RAG: pasangan pertanyaan se-intent/parafrase >= 0.870, intent
# berbeda <= 0.778 (sampel terukur di container produksi).
_SIMILARITY_THRESHOLD = float(os.getenv("SEMANTIC_CACHE_THRESHOLD", "0.82"))
_CACHE_TTL_HOURS = int(os.getenv("SEMANTIC_CACHE_TTL_HOURS", "168"))
_DIM = 384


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


def _get_embedding(text: str) -> list[float] | None:
    """Vektor neural 384-dim ternormalisasi dari embedding_service.

    Satu mesin dengan RAG (E19) — kemiripan berbasis makna, bukan kata.
    Mode hashing darurat (RAG_EMBEDDING_DISABLED=1) sengaja TIDAK dipakai
    di sini: cache nonaktif (miss) daripada mencampur ruang vektor
    hashing ke tabel ruang neural. Bila model tersedia (produksi: selalu,
    di-bake ke image), perilaku normal penuh.
    """
    clean = (text or "").strip()
    if len(clean) < 8 or len(clean) > 2000:
        return None
    if embedding_service.engine_tag() == "hashing":
        return None
    vecs = embedding_service.embed_texts_384([clean])
    if not vecs:
        return None
    return vecs[0]


def _scope_prefix(scope: str | None) -> str:
    clean = "".join(ch for ch in str(scope or "").strip().lower() if ch.isalnum() or ch in "_-")[:40]
    return f"[scope:{clean}] " if clean else ""


def _scoped_text(prompt: str, scope: str | None) -> str:
    clean = (prompt or "").strip()
    prefix = _scope_prefix(scope)
    return f"{prefix}{clean}" if prefix else clean


def lookup_semantic_cache(prompt: str, scope: str | None = None) -> dict | None:
    if not psycopg or not _DSN:
        return None
    clean_prompt = (prompt or "").strip()
    scoped_prompt = _scoped_text(clean_prompt, scope)
    emb = _get_embedding(scoped_prompt)
    if not emb:
        return None
    vec_literal = "[" + ",".join(f"{x:.6f}" for x in emb) + "]"
    prefix = _scope_prefix(scope)
    try:
        with psycopg.connect(_DSN, connect_timeout=2) as conn:
            with conn.cursor() as cur:
                if prefix:
                    cur.execute(
                        """
                        SELECT id, response_text, provider, model,
                               1 - (embedding <=> %s::vector) AS similarity
                        FROM semantic_cache
                        WHERE expires_at > NOW()
                          AND LEFT(query_text, %s) = %s
                          AND 1 - (embedding <=> %s::vector) >= %s
                        ORDER BY embedding <=> %s::vector ASC
                        LIMIT 1;
                        """,
                        (
                            vec_literal,
                            len(prefix),
                            prefix,
                            vec_literal,
                            _SIMILARITY_THRESHOLD,
                            vec_literal,
                        ),
                    )
                else:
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
                    # memakai estimasi token tiktoken yang sama dengan jalur lain.
                    return {
                        "text": ans,
                        "prompt_tokens": max(1, estimate_tokens(clean_prompt)),
                        "completion_tokens": max(1, estimate_tokens(ans)),
                        "provider": f"cache:{prov}",
                        "model": mod,
                        "provider_route": "semantic_cache",
                    }
    except Exception as exc:
        print(f"[semantic_cache] Query lookup error: {exc}", flush=True)
    return None


def store_semantic_cache(
    prompt: str,
    answer: str,
    provider: str,
    model: str,
    scope: str | None = None,
) -> None:
    if not psycopg or not _DSN or not answer or len(answer.strip()) < 10:
        return
    scoped_prompt = _scoped_text(prompt, scope)
    emb = _get_embedding(scoped_prompt)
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
                    (scoped_prompt, vec_literal, answer.strip(), provider, model, str(_CACHE_TTL_HOURS)),
                )
            conn.commit()
    except Exception as exc:
        print(f"[semantic_cache] Store error: {exc}", flush=True)
