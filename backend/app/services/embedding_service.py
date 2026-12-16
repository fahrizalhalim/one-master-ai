"""Mesin embedding bersama (E19 + migrasi semantic cache poin 5c).

Satu sumber embedding neural lokal ONNX (fastembed) dipakai RAG
knowledge_rag_service DAN semantic_cache, agar tidak ada dua implementasi
model yang bisa divergen. Model: paraphrase-multilingual-MiniLM-L12-v2
384-dim (termasuk Bahasa Indonesia), di-bake ke image saat docker build
(RAG_EMBEDDING_CACHE_DIR) — runtime offline & aman di rootfs read_only.

Kontrak:
- embed_texts_384() mengembalikan vektor ternormalisasi 384-dim, atau None
  bila mesin neural tidak tersedia (pemanggil wajib graceful-degrade:
  RAG jatuh ke leksikal TF, semantic cache = miss biasa).
- Mode hashing (_embed_text_hashing_384) HANYA bila operator menyetel
  RAG_EMBEDDING_DISABLED=1 — ruang vektor terpisah, ditandai engine_tag()
  "hashing" dan tidak pernah boleh dicampur ke tabel ruang neural.
"""

import hashlib
import math
import os
import re
import threading

EMBED_DIM = 384
_RAG_EMBED_DIM = EMBED_DIM

_RAG_EMBEDDING_MODEL = (
    os.getenv("RAG_EMBEDDING_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2") or ""
).strip()
_RAG_EMBEDDING_CACHE_DIR = (os.getenv("RAG_EMBEDDING_CACHE_DIR", "/app/models/fastembed") or "").strip()
_RAG_EMBEDDING_DISABLED = (os.getenv("RAG_EMBEDDING_DISABLED", "") or "").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
_RAG_MODEL_LOCK = threading.Lock()
_RAG_MODEL = None
_RAG_MODEL_FAILED = False

_HASH_STOPWORDS = {
    "yang", "dan", "atau", "untuk", "dari", "dengan", "pada", "adalah",
    "ini", "itu", "saya", "aku", "anda", "kamu", "tolong", "mohon",
    "bisa", "buat", "bagaimana", "apakah", "jelaskan", "berikan",
    "sebuah", "dalam", "agar", "juga", "lebih", "sekarang", "maka",
    "akan", "dapat", "sudah", "belum", "tentang", "file", "dokumen",
    "berkas", "tersebut", "mereka", "kapan", "dimana", "mengapa", "siapa",
}


def engine_tag() -> str:
    """Namespace mesin embedding aktif — bagian dari hash konten dokumen RAG."""
    if _RAG_EMBEDDING_DISABLED:
        return "hashing"
    return f"neural:{_RAG_EMBEDDING_MODEL}"


# Backward-compatible alias (nama lama di knowledge_rag_service).
_rag_engine_tag = engine_tag


def _rag_embedding_engine():
    """Singleton model embedding neural; None bila tidak tersedia."""
    global _RAG_MODEL, _RAG_MODEL_FAILED
    if _RAG_EMBEDDING_DISABLED or _RAG_MODEL_FAILED:
        return None
    if _RAG_MODEL is not None:
        return _RAG_MODEL
    with _RAG_MODEL_LOCK:
        if _RAG_MODEL is not None:
            return _RAG_MODEL
        if _RAG_MODEL_FAILED:
            return None
        try:
            from fastembed import TextEmbedding

            kwargs: dict = {}
            if _RAG_EMBEDDING_CACHE_DIR:
                kwargs["cache_dir"] = _RAG_EMBEDDING_CACHE_DIR
            _RAG_MODEL = TextEmbedding(model_name=_RAG_EMBEDDING_MODEL, **kwargs)
        except Exception:
            _RAG_MODEL_FAILED = True
            return None
    return _RAG_MODEL


def embed_texts_384(texts: list[str]) -> list[list[float]] | None:
    """Embedding batch 384-dim ternormalisasi; None bila neural tidak tersedia.

    Mode hashing hanya bila operator menyetel RAG_EMBEDDING_DISABLED=1
    (ruang vektor terpisah oleh engine_tag — lihat engine_tag()).
    """
    items = [str(t or "") for t in texts]
    if not items:
        return None
    if _RAG_EMBEDDING_DISABLED:
        return [embed_text_hashing_384(t) for t in items]
    engine = _rag_embedding_engine()
    if engine is None:
        return None
    try:
        vecs = [[float(x) for x in v] for v in engine.embed(items, batch_size=32)]
    except Exception:
        return None
    if len(vecs) != len(items) or any(len(v) != EMBED_DIM for v in vecs):
        return None
    out: list[list[float]] = []
    for v in vecs:
        norm = math.sqrt(sum(x * x for x in v))
        if norm > 0.0:
            v = [round(x / norm, 6) for x in v]
        out.append(v)
    return out


# Backward-compatible alias (nama lama di knowledge_rag_service).
_embed_texts_384 = embed_texts_384


def embed_text_hashing_384(text: str) -> list[float]:
    """Vektor deterministik 384-dimensi (unigram, bigram & char n-gram).

    Hanya dipakai pada mode fallback eksplisit RAG_EMBEDDING_DISABLED=1.
    """
    vec = [0.0] * EMBED_DIM
    clean = re.sub(r"[^a-zA-Z0-9_\s-]+", " ", str(text or "").lower())
    words = [w for w in clean.split() if len(w) >= 2 and w not in _HASH_STOPWORDS]
    if not words:
        words = [w for w in clean.split() if len(w) >= 2]
    if not words:
        return vec

    features: list[tuple[str, float]] = []
    for w in words:
        features.append((f"w:{w}", 1.0))
        if len(w) >= 4:
            for i in range(len(w) - 2):
                features.append((f"c:{w[i:i+3]}", 0.35))
    for i in range(len(words) - 1):
        features.append((f"b:{words[i]}_{words[i+1]}", 1.25))

    for feat, weight in features:
        h = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(h[:4], "little") % EMBED_DIM
        sign = 1.0 if (h[4] & 1) == 0 else -1.0
        vec[idx] += sign * weight

    norm = math.sqrt(sum(x * x for x in vec))
    if norm > 0.0:
        vec = [round(x / norm, 6) for x in vec]
    return vec


# Backward-compatible alias (nama lama di knowledge_rag_service).
_embed_text_hashing_384 = embed_text_hashing_384
