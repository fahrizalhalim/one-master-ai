"""Knowledge Base RAG berbasis File Saya dan Memori Persona Kustom per pengguna."""

import hashlib
import json
import os
import math
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.services.document_service import STORAGE_DIR

WIT_TZ = ZoneInfo("Asia/Jayapura")
KB_STATE_DIR = STORAGE_DIR / "knowledge_state"
MAX_PINNED_RAG_FILES = 5
MAX_MEMORY_FACTS = 25


def _resolve_user_plan_limits(user_id: str) -> tuple[int, int]:
    """Kembalikan (max_memory_facts, max_rag_files) berdasarkan paket langganan aktif user."""
    try:
        from app.models.database import SessionLocal
        from app.models.subscription import SubscriptionPlan, UserSubscription
        from app.models.user import User

        now = datetime.now(WIT_TZ).replace(tzinfo=None)
        db = SessionLocal()
        try:
            u = db.query(User).filter(User.id == str(user_id)).first()
            if u is not None and (getattr(u, "role", "") or "").strip().lower() == "admin":
                return 200, 30
            row = (
                db.query(SubscriptionPlan.memory_limit, SubscriptionPlan.max_rag_files)
                .join(UserSubscription, UserSubscription.plan_id == SubscriptionPlan.id)
                .filter(
                    UserSubscription.user_id == str(user_id),
                    UserSubscription.status == "active",
                    UserSubscription.current_period_start <= now,
                    UserSubscription.current_period_end > now,
                    SubscriptionPlan.is_active.is_(True),
                )
                .order_by(UserSubscription.current_period_start.desc())
                .first()
            )
            if row:
                mem_lim = max(0, int(row[0] or 0))
                rag_lim = max(0, int(row[1] or 0))
                return mem_lim, rag_lim
        finally:
            db.close()
    except Exception:
        pass
    return 0, 0

PERSONA_PRESETS: dict[str, dict[str, str]] = {
    "akademik": {
        "label": "Akademik & Riset (Formal, Terstruktur, Sistematis)",
        "instruction": (
            "Gunakan gaya bahasa akademik formal Indonesia yang baku, objektif, dan sistematis. "
            "Sertakan landasan konseptual, argumentasi runtut, dan rujukan bagian dokumen secara presisi."
        ),
    },
    "eksekutif": {
        "label": "Ringkasan Eksekutif (To-the-point, Poin Keputusan)",
        "instruction": (
            "Sajikan jawaban secara ringkas, langsung pada inti keputusan, dampak utama, dan rekomendasi tindakan konkret "
            "dengan poin-poin terstruktur tanpa basa-basi."
        ),
    },
    "teknis": {
        "label": "Arsitek & Engineer (Detail Teknis, Langkah Implementasi)",
        "instruction": (
            "Fokus pada ketepatan arsitektur teknis, spesifikasi data, edge-case, dan langkah implementasi yang siap dieksekusi."
        ),
    },
    "ringkas": {
        "label": "Singkat & Padat (Maksimal 3–5 Poin Utama)",
        "instruction": (
            "Jawab sepadat mungkin maksimal 3–5 poin inti dengan kalimat pendek dan jelas."
        ),
    },
}

_STOPWORDS = {
    "yang", "dan", "atau", "untuk", "dari", "dengan", "pada", "adalah",
    "ini", "itu", "saya", "aku", "anda", "kamu", "tolong", "mohon",
    "bisa", "buat", "bagaimana", "apakah", "jelaskan", "berikan",
    "sebuah", "dalam", "agar", "juga", "lebih", "sekarang", "maka",
    "akan", "dapat", "sudah", "belum", "tentang", "file", "dokumen",
    "berkas", "tersebut", "mereka", "kapan", "dimana", "mengapa", "siapa",
}


def _user_state_file(user_id: str) -> Path:
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", str(user_id or ""))
    KB_STATE_DIR.mkdir(parents=True, exist_ok=True)
    return KB_STATE_DIR / f"{safe_id}.json"


def _load_user_kb_state(user_id: str) -> dict[str, Any]:
    fp = _user_state_file(user_id)
    if not fp.exists():
        return {"pinned_file_ids": [], "persona": "", "persona_preset": "", "memories": []}
    try:
        data = json.loads(fp.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"pinned_file_ids": [], "persona": "", "persona_preset": "", "memories": []}
        data.setdefault("pinned_file_ids", [])
        data.setdefault("persona", "")
        data.setdefault("persona_preset", "")
        data.setdefault("memories", [])
        return data
    except Exception:
        return {"pinned_file_ids": [], "persona": "", "persona_preset": "", "memories": []}


def _save_user_kb_state(user_id: str, state: dict[str, Any]) -> None:
    fp = _user_state_file(user_id)
    tmp = fp.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(fp)


# ==============================================================================
# 1. Manajemen Pin Dokumen RAG (File Saya)
# ==============================================================================
def get_pinned_rag_file_ids(user_id: str) -> list[str]:
    _, max_rag = _resolve_user_plan_limits(user_id)
    if max_rag <= 0:
        return False, "Kuota Knowledge Base RAG Anda 0 dokumen. Silakan Top Up paket terlebih dahulu."
    state = _load_user_kb_state(user_id)
    raw = state.get("pinned_file_ids") or []
    return [str(x).strip() for x in raw if str(x).strip()][:max_rag]


def pin_rag_file(user_id: str, file_id: str) -> tuple[bool, str]:
    from app.services.workspace_service import list_files

    fid = str(file_id or "").strip()
    files = list_files(user_id, limit=200)
    target = next((f for f in files if str(f.get("id") or "") == fid), None)
    if target is None:
        return False, "File tidak ditemukan di File Saya."

    ext = str(target.get("extension") or Path(str(target.get("filename") or "")).suffix).lower()
    if ext not in {".pdf", ".docx", ".doc", ".txt", ".md", ".xlsx", ".xls", ".pptx", ".ppt", ".odt", ".ods", ".odp", ".rtf", ".html", ".htm", ".epub", ".eml", ".tex", ".bib", ".py", ".js", ".ts", ".jsx", ".tsx", ".sql", ".yaml", ".yml", ".xml", ".log", ".css", ".sh", ".toml"}:
        return False, "Format file ini belum dapat diindeks sebagai referensi teks RAG."

    _, max_rag = _resolve_user_plan_limits(user_id)
    state = _load_user_kb_state(user_id)
    pinned = [str(x) for x in (state.get("pinned_file_ids") or []) if x]
    if fid in pinned:
        return True, f"File '{target.get('filename', fid)}' sudah aktif di Knowledge Base RAG."
    if len(pinned) >= max_rag:
        return False, f"Maksimal {max_rag} dokumen dapat di-pin bersamaan sesuai kuota paket Anda. Lepas salah satu terlebih dahulu."

    pinned.append(fid)
    state["pinned_file_ids"] = pinned
    _save_user_kb_state(user_id, state)
    return True, f"📌 '{target.get('filename', fid)}' ditambahkan ke Knowledge Base RAG ({len(pinned)}/{max_rag})."


def unpin_rag_file(user_id: str, file_id: str) -> tuple[bool, str]:
    fid = str(file_id or "").strip()
    state = _load_user_kb_state(user_id)
    pinned = [str(x) for x in (state.get("pinned_file_ids") or []) if x and str(x) != fid]
    state["pinned_file_ids"] = pinned
    _save_user_kb_state(user_id, state)
    return True, "Dokumen dilepas dari Knowledge Base RAG."


def toggle_rag_file(user_id: str, file_id: str, filename: str = "") -> tuple[bool, str]:
    fid = str(file_id or "").strip()
    if fid in get_pinned_rag_file_ids(user_id):
        return unpin_rag_file(user_id, fid)
    return pin_rag_file(user_id, fid)


def clear_rag_files(user_id: str) -> None:
    state = _load_user_kb_state(user_id)
    state["pinned_file_ids"] = []
    _save_user_kb_state(user_id, state)


def list_pinned_rag_files(user_id: str) -> list[dict[str, Any]]:
    from app.services.workspace_service import list_files

    pinned = get_pinned_rag_file_ids(user_id)
    if not pinned:
        return []
    files_map = {str(f.get("id") or ""): f for f in list_files(user_id, limit=200)}
    valid_ids: list[str] = []
    out: list[dict[str, Any]] = []
    for fid in pinned:
        item = files_map.get(fid)
        if item is not None:
            valid_ids.append(fid)
            out.append(item)
    if len(valid_ids) != len(pinned):
        state = _load_user_kb_state(user_id)
        state["pinned_file_ids"] = valid_ids
        _save_user_kb_state(user_id, state)
    return out


# ==============================================================================
# 2. Chunking & Retrieval Skor Relevansi Dokumen
# ==============================================================================
def _tokenize(text: str) -> list[str]:
    tokens = re.findall(r"[a-zA-Z0-9_]{3,}", str(text or "").lower())
    return [t for t in tokens if t not in _STOPWORDS]


def _chunk_text(text: str, chunk_size: int = 950, overlap: int = 160) -> list[str]:
    clean = re.sub(r"\n{3,}", "\n\n", str(text or "").strip())
    if not clean:
        return []
    if len(clean) <= chunk_size:
        return [clean]

    paragraphs = [p.strip() for p in clean.split("\n\n") if p.strip()]
    chunks: list[str] = []
    current = ""
    for para in paragraphs:
        if len(para) > chunk_size:
            if current:
                chunks.append(current.strip())
                current = ""
            start = 0
            while start < len(para):
                end = min(len(para), start + chunk_size)
                chunks.append(para[start:end].strip())
                if end >= len(para):
                    break
                start = max(start + 1, end - overlap)
            continue

        candidate = f"{current}\n\n{para}" if current else para
        if len(candidate) <= chunk_size:
            current = candidate
        else:
            chunks.append(current.strip())
            tail = current[-overlap:].strip() if overlap > 0 and len(current) > overlap else ""
            current = f"{tail}\n\n{para}".strip() if tail else para
    if current.strip():
        chunks.append(current.strip())
    return chunks


def retrieve_rag_context(
    user_id: str,
    query: str,
    max_chars: int = 9000,
) -> str:
    """Ambil potongan dokumen paling relevan dari file RAG yang di-pin & File Saya."""
    from app.services.workspace_service import WorkspaceError, read_file, search_files

    pinned_items = list_pinned_rag_files(user_id)
    candidate_docs: dict[str, dict[str, Any]] = {}

    for item in pinned_items:
        fid = str(item.get("id") or "")
        if fid:
            candidate_docs[fid] = {"item": item, "is_pinned": True}

    q_tokens = _tokenize(query)
    if not candidate_docs and q_tokens:
        for kw in list(dict.fromkeys(q_tokens))[:5]:
            try:
                for item in search_files(user_id, query=kw, limit=6):
                    fid = str(item.get("id") or "")
                    if fid and fid not in candidate_docs:
                        candidate_docs[fid] = {"item": item, "is_pinned": False}
            except (WorkspaceError, OSError, ValueError):
                continue

    if not candidate_docs:
        return ""

    q_set = set(q_tokens)
    q_phrase = " ".join(q_tokens[:4])
    scored_chunks: list[tuple[float, str, str, str]] = []

    for fid, meta in list(candidate_docs.items())[:8]:
        item = meta["item"]
        is_pinned = bool(meta["is_pinned"])
        try:
            doc = read_file(user_id, fid, max_chars=90000)
        except (WorkspaceError, OSError, ValueError):
            continue

        fname = str(doc.get("filename") or item.get("filename") or fid)
        folder = str(doc.get("folder_path") or item.get("folder_path") or "Root")
        content = str(doc.get("content") or "").strip()
        if not content:
            continue

        chunks = _chunk_text(content, chunk_size=950, overlap=160)
        used_pg = _sync_doc_chunks_to_pgvector(user_id, fid, fname, folder, chunks)
        if used_pg:
            pg_hits = _query_pgvector_chunks(user_id, query, [fid], limit=6)
            if pg_hits:
                for sim_score, p_fname, p_folder, p_ch in pg_hits:
                    p_low = p_ch.lower()
                    phrase_bonus = 0.45 if (q_phrase and len(q_phrase) >= 5 and q_phrase in p_low) else 0.0
                    pin_bonus = 0.35 if is_pinned else 0.0
                    scored_chunks.append((sim_score + phrase_bonus + pin_bonus, p_fname, p_folder, p_ch))
                continue
        for idx, ch in enumerate(chunks[:60]):
            ch_low = ch.lower()
            ch_tokens = _tokenize(ch_low)
            if not ch_tokens:
                continue
            overlap_cnt = sum(1 for t in q_set if t in ch_tokens)
            if not is_pinned and overlap_cnt == 0:
                continue
            tf_score = overlap_cnt / math.sqrt(len(ch_tokens) + 4)
            phrase_bonus = 0.6 if (q_phrase and len(q_phrase) >= 6 and q_phrase in ch_low) else 0.0
            pin_bonus = 0.35 if is_pinned else 0.0
            lead_bonus = 0.12 if (is_pinned and idx == 0) else 0.0
            score = tf_score + phrase_bonus + pin_bonus + lead_bonus
            scored_chunks.append((score, fname, folder, ch))

    if not scored_chunks:
        return ""

    scored_chunks.sort(key=lambda x: x[0], reverse=True)
    selected: list[str] = []
    used_chars = 0
    per_doc_count: dict[str, int] = {}

    for score, fname, folder, ch in scored_chunks:
        if per_doc_count.get(fname, 0) >= 4:
            continue
        block = f"[Sumber: {fname} | Folder: {folder}]\n{ch}"
        if used_chars + len(block) + 12 > max_chars:
            if not selected:
                selected.append(block[:max_chars])
            break
        selected.append(block)
        used_chars += len(block) + 12
        per_doc_count[fname] = per_doc_count.get(fname, 0) + 1
        if len(selected) >= 8:
            break

    if not selected:
        return ""

    return (
        "KNOWLEDGE BASE DOKUMEN PENGGUNA (File Saya — Gunakan sebagai rujukan utama dan sebutkan nama file sumber saat menjawab):\n\n"
        + "\n\n---\n\n".join(selected)
    )



# ==============================================================================
# 2B. Penyimpanan & Pencarian Semantik pgvector (PostgreSQL 17)
# ==============================================================================
_RAG_EMBED_DIM = 384
_RAG_PG_READY = False

# E19 — embedding neural lokal (ONNX via fastembed): model multilingual
# 384-dim (termasuk Bahasa Indonesia), sama dimensi dengan tabel lama
# sehingga tidak perlu migrasi kolom vector(384) — cukup re-index.
# Model di-bake ke image saat docker build (RAG_EMBEDDING_CACHE_DIR);
# runtime tidak butuh jaringan dan aman di rootfs read_only (B8).
# Bila model neural tidak tersedia, _embed_texts_384 mengembalikan None
# dan pemanggil jatuh ke pencarian leksikal TF — vektor hashing tidak
# pernah dicampur ke tabel yang berisi vektor neural (dan sebaliknya):
# hash konten dokumen menyertakan tag mesin embedding, sehingga ganti
# mesin otomatis memicu DELETE + re-index pada sinkronisasi berikutnya.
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


def _rag_engine_tag() -> str:
    """Namespace mesin embedding aktif — bagian dari hash konten dokumen."""
    if _RAG_EMBEDDING_DISABLED:
        return "hashing"
    return f"neural:{_RAG_EMBEDDING_MODEL}"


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

            kwargs: dict[str, Any] = {}
            if _RAG_EMBEDDING_CACHE_DIR:
                kwargs["cache_dir"] = _RAG_EMBEDDING_CACHE_DIR
            _RAG_MODEL = TextEmbedding(model_name=_RAG_EMBEDDING_MODEL, **kwargs)
        except Exception:
            _RAG_MODEL_FAILED = True
            return None
    return _RAG_MODEL


def _embed_texts_384(texts: list[str]) -> list[list[float]] | None:
    """Embedding batch 384-dim ternormalisasi; None bila neural tidak tersedia.

    Mode hashing hanya bila operator menyetel RAG_EMBEDDING_DISABLED=1
    (ruang vektor terpisah oleh tag hash — lihat _rag_engine_tag).
    """
    items = [str(t or "") for t in texts]
    if not items:
        return None
    if _RAG_EMBEDDING_DISABLED:
        return [_embed_text_hashing_384(t) for t in items]
    engine = _rag_embedding_engine()
    if engine is None:
        return None
    try:
        vecs = [[float(x) for x in v] for v in engine.embed(items, batch_size=32)]
    except Exception:
        return None
    if len(vecs) != len(items) or any(len(v) != _RAG_EMBED_DIM for v in vecs):
        return None
    out: list[list[float]] = []
    for v in vecs:
        norm = math.sqrt(sum(x * x for x in v))
        if norm > 0.0:
            v = [round(x / norm, 6) for x in v]
        out.append(v)
    return out


def _embed_text_hashing_384(text: str) -> list[float]:
    """Vektor deterministik 384-dimensi (unigram, bigram & char n-gram).

    Hanya dipakai pada mode fallback eksplisit RAG_EMBEDDING_DISABLED=1.
    """
    vec = [0.0] * _RAG_EMBED_DIM
    clean = re.sub(r"[^a-zA-Z0-9_\s-]+", " ", str(text or "").lower())
    words = [w for w in clean.split() if len(w) >= 2 and w not in _STOPWORDS]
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
        idx = int.from_bytes(h[:4], "little") % _RAG_EMBED_DIM
        sign = 1.0 if (h[4] & 1) == 0 else -1.0
        vec[idx] += sign * weight

    norm = math.sqrt(sum(x * x for x in vec))
    if norm > 0.0:
        vec = [round(x / norm, 6) for x in vec]
    return vec


def _rag_pg_dsn() -> str:
    raw = (os.getenv("DATABASE_URL") or "").strip()
    return raw.replace("postgresql+psycopg://", "postgresql://").replace("postgres://", "postgresql://")


def _vec_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"


def _ensure_rag_pg_table(conn) -> bool:
    global _RAG_PG_READY
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
        if not cur.fetchone():
            return False
        if not _RAG_PG_READY:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS rag_document_chunks (
                    id BIGSERIAL PRIMARY KEY,
                    user_id VARCHAR(128) NOT NULL,
                    file_id VARCHAR(128) NOT NULL,
                    filename VARCHAR(255) NOT NULL,
                    folder_path VARCHAR(255) NOT NULL DEFAULT 'Root',
                    chunk_index INT NOT NULL,
                    content_hash VARCHAR(64) NOT NULL,
                    chunk_text TEXT NOT NULL,
                    embedding vector(384) NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    UNIQUE (user_id, file_id, chunk_index)
                );
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_rag_chunks_user_file
                ON rag_document_chunks (user_id, file_id);
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_rag_chunks_embedding_hnsw
                ON rag_document_chunks USING hnsw (embedding vector_cosine_ops);
                """
            )
            _RAG_PG_READY = True
    conn.commit()
    return True


def _sync_doc_chunks_to_pgvector(
    user_id: str,
    file_id: str,
    filename: str,
    folder_path: str,
    chunks: list[str],
) -> bool:
    """Sinkronkan chunk & embedding dokumen ke pgvector jika hash konten berubah."""
    dsn = _rag_pg_dsn()
    if not dsn or not chunks:
        return False
    try:
        import psycopg
    except ImportError:
        return False

    limited_chunks = chunks[:60]
    # Tag mesin embedding ikut ke hash: ganti mesin (hashing->neural atau
    # ganti model) membuat hash lama tidak cocok -> DELETE + re-index penuh.
    doc_hash = hashlib.sha256(
        (_rag_engine_tag() + "\n" + "\n\n".join(limited_chunks)).encode("utf-8")
    ).hexdigest()

    try:
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            if not _ensure_rag_pg_table(conn):
                return False
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT COUNT(*)
                    FROM rag_document_chunks
                    WHERE user_id = %s AND file_id = %s AND content_hash = %s AND chunk_index < %s
                    """,
                    (user_id, file_id, doc_hash, len(limited_chunks)),
                )
                existing_cnt = int((cur.fetchone() or [0])[0])
                if existing_cnt == len(limited_chunks):
                    return True

                # Embedding batch SEBELUM DELETE: bila gagal, baris lama utuh
                # dan pemanggil jatuh ke pencarian leksikal.
                vecs = _embed_texts_384(limited_chunks)
                if vecs is None:
                    return False

                cur.execute(
                    "DELETE FROM rag_document_chunks WHERE user_id = %s AND file_id = %s",
                    (user_id, file_id),
                )
                for idx, ch in enumerate(limited_chunks):
                    emb_lit = _vec_literal(vecs[idx])
                    cur.execute(
                        """
                        INSERT INTO rag_document_chunks
                            (user_id, file_id, filename, folder_path, chunk_index, content_hash, chunk_text, embedding)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s::vector)
                        """,
                        (user_id, file_id, filename, folder_path, idx, doc_hash, ch, emb_lit),
                    )
            conn.commit()
        return True
    except Exception:
        return False


def _query_pgvector_chunks(
    user_id: str,
    query: str,
    file_ids: list[str],
    limit: int = 16,
) -> list[tuple[float, str, str, str]]:
    """Ambil kandidat chunk berdasarkan kemiripan kosinus pgvector (<=>)."""
    dsn = _rag_pg_dsn()
    if not dsn or not file_ids:
        return []
    try:
        import psycopg
    except ImportError:
        return []

    q_vecs = _embed_texts_384([query])
    if not q_vecs:
        return []
    q_lit = _vec_literal(q_vecs[0])
    try:
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            if not _ensure_rag_pg_table(conn):
                return []
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        filename,
                        folder_path,
                        chunk_text,
                        1.0 - (embedding <=> %s::vector) AS cosine_sim
                    FROM rag_document_chunks
                    WHERE user_id = %s AND file_id = ANY(%s)
                    ORDER BY embedding <=> %s::vector ASC
                    LIMIT %s
                    """,
                    (q_lit, user_id, file_ids, q_lit, limit),
                )
                rows = cur.fetchall()
        out: list[tuple[float, str, str, str]] = []
        for fname, folder, ch_text, sim in rows:
            sim_val = max(0.0, float(sim or 0.0))
            out.append((sim_val, str(fname), str(folder), str(ch_text)))
        return out
    except Exception:
        return []


# ==============================================================================
# 3. Memori Lintas-Sesi & Persona Kustom
# ==============================================================================
def get_user_persona_and_memory(user_id: str) -> dict[str, Any]:
    state = _load_user_kb_state(user_id)
    return {
        "persona": str(state.get("persona") or "").strip(),
        "persona_preset": str(state.get("persona_preset") or "").strip(),
        "memories": list(state.get("memories") or []),
        "pinned_files": list_pinned_rag_files(user_id),
    }


def set_user_persona(user_id: str, persona_text: str) -> tuple[str, str]:
    raw = str(persona_text or "").strip()
    key = raw.lower()
    state = _load_user_kb_state(user_id)
    if key in PERSONA_PRESETS:
        preset = PERSONA_PRESETS[key]
        state["persona"] = preset["instruction"]
        state["persona_preset"] = key
        _save_user_kb_state(user_id, state)
        return preset["label"], preset["instruction"]

    cleaned = raw[:1500]
    state["persona"] = cleaned
    state["persona_preset"] = "custom"
    _save_user_kb_state(user_id, state)
    return "Persona Kustom", cleaned


def clear_user_persona(user_id: str) -> None:
    state = _load_user_kb_state(user_id)
    state["persona"] = ""
    state["persona_preset"] = ""
    _save_user_kb_state(user_id, state)


def add_user_memory_fact(user_id: str, fact_text: str) -> list[dict[str, str]]:
    fact = re.sub(r"\s+", " ", str(fact_text or "")).strip()[:400]
    if not fact:
        return list(_load_user_kb_state(user_id).get("memories") or [])
    state = _load_user_kb_state(user_id)
    memories = list(state.get("memories") or [])
    memories = [m for m in memories if str(m.get("text") or "").lower() != fact.lower()]
    memories.append({
        "text": fact,
        "saved_at": datetime.now(WIT_TZ).strftime("%d-%m-%Y %H:%M WIT"),
    })
    max_mem, _ = _resolve_user_plan_limits(user_id)
    if max_mem <= 0:
        return []
    state["memories"] = memories[-max_mem:]
    _save_user_kb_state(user_id, state)
    return state["memories"]


def clear_user_memory_facts(user_id: str) -> None:
    state = _load_user_kb_state(user_id)
    state["memories"] = []
    _save_user_kb_state(user_id, state)


def build_user_persona_prompt_block(user_id: str) -> str:
    info = get_user_persona_and_memory(user_id)
    parts: list[str] = []
    if info["persona"]:
        parts.append(
            "PERSONA & GAYA JAWAB TETAP PENGGUNA (WAJIB DIIKUTI):\n"
            + info["persona"]
        )
    if info["memories"]:
        mem_lines = [f"- {m.get('text', '')}" for m in info["memories"] if m.get("text")]
        if mem_lines:
            parts.append(
                "MEMORI KONTEKS LINTAS-SESI PENGGUNA:\n"
                + "\n".join(mem_lines)
            )
    return "\n\n".join(parts).strip()


def handle_knowledge_persona_command(user_id: str, message: str) -> dict[str, Any] | None:
    """Tangani perintah /persona, /ingat, /memori, dan /rag pada Web maupun Telegram."""
    raw = str(message or "").strip()
    if not raw.startswith("/"):
        return None

    parts = raw.split(maxsplit=1)
    cmd = parts[0].lower().split("@")[0]
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd == "/persona":
        if not arg:
            info = get_user_persona_and_memory(user_id)
            cur = info["persona"] or "(Belum diatur — menggunakan mode standar OM.AI)"
            presets_txt = "\n".join(
                f"• /persona {k} — {v['label']}" for k, v in PERSONA_PRESETS.items()
            )
            ans = (
                "🎭 PERSONA & GAYA ASISTEN TETAP\n\n"
                f"Persona Aktif Saat Ini:\n{cur}\n\n"
                "Preset Cepat:\n"
                f"{presets_txt}\n\n"
                "Atau atur instruksi kustom Anda sendiri:\n"
                "Contoh: /persona Gunakan bahasa Indonesia formal akademik dengan analisis sistematis.\n"
                "Reset: /persona reset"
            )
            return {"skill": "persona_memory", "answer": ans}

        if arg.lower() in {"reset", "hapus", "off", "nonaktif"}:
            clear_user_persona(user_id)
            return {"skill": "persona_memory", "answer": "✅ Persona kustom berhasil direset ke pengaturan standar OM.AI."}

        label, saved_inst = set_user_persona(user_id, arg)
        return {
            "skill": "persona_memory",
            "answer": f"✅ Persona aktif diperbarui ({label}):\n\n{saved_inst}",
        }

    if cmd == "/ingat":
        if not arg:
            return {
                "skill": "persona_memory",
                "answer": (
                    "🧠 SIMPAN MEMORI LINTAS-SESI\n\n"
                    "Gunakan perintah: /ingat [catatan/konteks kerja Anda]\n"
                    "Contoh: /ingat Saya dosen Teknik Informatika dan menyusun RPS berbasis OBE."
                ),
            }
        max_mem, _ = _resolve_user_plan_limits(user_id)
        if max_mem <= 0:
            return {
                "skill": "persona_memory",
                "answer": "⚠️ Kuota memori lintas-sesi Anda 0. Silakan Top Up paket terlebih dahulu untuk menggunakan fitur /ingat.",
            }
        mems = add_user_memory_fact(user_id, arg)
        return {
            "skill": "persona_memory",
            "answer": f"🧠 Tersimpan ke memori lintas-sesi ({len(mems)}/{max_mem} catatan aktif):\n• {arg}",
        }

    if cmd in {"/memori", "/memory"}:
        if arg.lower() in {"hapus", "reset", "clear"}:
            clear_user_memory_facts(user_id)
            return {"skill": "persona_memory", "answer": "🗑️ Seluruh memori lintas-sesi Anda telah dihapus."}
        info = get_user_persona_and_memory(user_id)
        mems = info["memories"]
        if not mems:
            return {
                "skill": "persona_memory",
                "answer": "🧠 Belum ada catatan memori lintas-sesi.\nGunakan /ingat <catatan> untuk menyimpan konteks tetap.",
            }
        lines = ["🧠 MEMORI LINTAS-SESI TERSIMPAN", ""]
        for i, m in enumerate(mems, start=1):
            lines.append(f"{i}. {m.get('text', '')} ({m.get('saved_at', '')})")
        lines.append("\nKetik /memori hapus untuk membersihkan semua catatan.")
        return {"skill": "persona_memory", "answer": "\n".join(lines)}

    if cmd == "/rag":
        if arg.lower() in {"reset", "hapus", "clear"}:
            clear_rag_files(user_id)
            return {"skill": "knowledge_rag", "answer": "📌 Semua pin dokumen Knowledge Base RAG telah dilepas."}
        pinned = list_pinned_rag_files(user_id)
        if not pinned:
            return {
                "skill": "knowledge_rag",
                "answer": (
                    "📚 KNOWLEDGE BASE RAG (FILE SAYA)\n\n"
                    "Belum ada dokumen yang di-pin.\n"
                    "Buka menu 📁 File Saya lalu klik [ Pin RAG ] pada dokumen PDF/DOCX/XLSX/TXT "
                    "agar otomatis dijadikan referensi setiap kali Anda bertanya."
                ),
            }
        _, max_rag_cnt = _resolve_user_plan_limits(user_id)
        lines = [f"📚 KNOWLEDGE BASE RAG AKTIF ({len(pinned)}/{max_rag_cnt} dokumen)", ""]
        for i, f in enumerate(pinned, start=1):
            lines.append(f"{i}. {f.get('filename') or f.get('name')} (ID: {f.get('id')})")
        lines.append("\nKetik /rag reset untuk melepas semua pin, atau atur melalui menu 📁 File Saya.")
        return {"skill": "knowledge_rag", "answer": "\n".join(lines)}

    return None
