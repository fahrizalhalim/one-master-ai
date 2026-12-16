"""E19 — embedding neural RAG: plumbing engine, normalisasi, mode fallback.

Model sungguhan (fastembed ONNX) diuji live di container; di sini engine
dan koneksi psycopg dipalsukan untuk memverifikasi kontrak:
- vektor dinormalisasi & dimensi divalidasi 384
- engine gagal/tidak tersedia -> None (pemanggil jatuh ke leksikal),
  TIDAK pernah menyimpan vektor hashing ke ruang neural
- mode hashing hanya lewat RAG_EMBEDDING_DISABLED (tag terpisah)
- hash konten menyertakan tag mesin -> ganti mesin = re-index penuh
- sinkronisasi meng-embed sebelum DELETE (baris lama utuh bila gagal)
- hasil pg kosong pada query -> retrieve jatuh ke jalur leksikal
"""

import hashlib
import math

import pytest

from app.services import knowledge_rag_service as k
from app.services import embedding_service as es


class FakeEngine:
    """Vektor semantik palsu: topik uang/kuliah berdekatan, rendang jauh."""

    def embed(self, texts, batch_size=32):
        out = []
        for t in texts:
            low = str(t).lower()
            if "rendang" in low or "masak" in low:
                out.append([0.0, 10.0] + [0.0] * 382)
            elif "uang" in low or "biaya" in low or "semester" in low or "kuliah" in low:
                out.append([3.0, 4.0] + [0.0] * 382)  # sengaja tidak ternormalisasi
            else:
                out.append([1.0] + [0.0] * 383)
        return iter(out)


class BoomEngine:
    def embed(self, texts, batch_size=32):
        raise RuntimeError("model rusak")


class WrongDimEngine:
    def embed(self, texts, batch_size=32):
        return iter([[0.1] * 128 for _ in texts])


@pytest.fixture(autouse=True)
def _reset_engine_state(monkeypatch):
    monkeypatch.setattr(es, "_RAG_MODEL", None)
    monkeypatch.setattr(es, "_RAG_MODEL_FAILED", False)
    monkeypatch.setattr(es, "_RAG_EMBEDDING_DISABLED", False)
    monkeypatch.setattr(k, "_RAG_PG_READY", False)


def test_neural_vectors_normalized_and_semantic(monkeypatch):
    monkeypatch.setattr(es, "_rag_embedding_engine", lambda: FakeEngine())
    vecs = k._embed_texts_384(["biaya kuliah naik", "cara memasak rendang"])
    assert vecs is not None
    assert [len(v) for v in vecs] == [384, 384]
    for v in vecs:
        assert math.isclose(math.sqrt(sum(x * x for x in v)), 1.0, abs_tol=1e-5)
    # [3,4] ternormalisasi -> 0.6/0.8; rendang ortogonal -> kosinus 0
    cos = sum(a * b for a, b in zip(vecs[0], vecs[1]))
    assert math.isclose(cos, 0.8, abs_tol=1e-5)


def test_engine_failure_returns_none(monkeypatch):
    monkeypatch.setattr(es, "_rag_embedding_engine", lambda: BoomEngine())
    assert k._embed_texts_384(["teks apa pun yang cukup panjang"]) is None


def test_engine_unavailable_returns_none(monkeypatch):
    monkeypatch.setattr(es, "_rag_embedding_engine", lambda: None)
    monkeypatch.setattr(es, "_RAG_MODEL_FAILED", True)
    assert k._embed_texts_384(["teks apa pun yang cukup panjang"]) is None
    assert k._rag_embedding_engine() is None


def test_wrong_dim_rejected(monkeypatch):
    monkeypatch.setattr(es, "_rag_embedding_engine", lambda: WrongDimEngine())
    assert k._embed_texts_384(["teks apa pun yang cukup panjang"]) is None


def test_hashing_only_when_disabled_explicitly(monkeypatch):
    monkeypatch.setattr(es, "_rag_embedding_engine", lambda: None)
    assert k._embed_texts_384(["biaya kuliah semester"]) is None  # neural gagal -> None
    assert k._rag_engine_tag().startswith("neural:")

    monkeypatch.setattr(es, "_RAG_EMBEDDING_DISABLED", True)
    vecs = k._embed_texts_384(["biaya kuliah semester", "uang semester"])
    assert vecs is not None and len(vecs[0]) == 384
    assert k._rag_engine_tag() == "hashing"
    # deterministik
    assert k._embed_text_hashing_384("biaya kuliah") == k._embed_text_hashing_384("biaya kuliah")


def test_engine_singleton_load_failure_is_sticky(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *a, **kw):
        if name == "fastembed":
            raise ImportError("tidak ada")
        return real_import(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert k._rag_embedding_engine() is None
    assert es._RAG_MODEL_FAILED is True
    assert k._rag_embedding_engine() is None


class _FakeCursor:
    def __init__(self, calls):
        self.calls = calls
        self.last_sql = ""

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.last_sql = " ".join(str(sql).split())
        self.calls.append((self.last_sql, params))

    def fetchone(self):
        if "pg_extension" in self.last_sql:
            return (1,)
        return (0,)

    def fetchall(self):
        return []


class _FakeConn:
    def __init__(self, calls):
        self.calls = calls
        self.committed = False

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def cursor(self):
        return _FakeCursor(self.calls)

    def commit(self):
        self.committed = True


def _fake_psycopg(calls):
    class _P:
        @staticmethod
        def connect(dsn, connect_timeout=None):
            return _FakeConn(calls)

    return _P


@pytest.fixture
def _pg_env(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@db:5432/x")
    calls = []
    import sys

    monkeypatch.setitem(sys.modules, "psycopg", _fake_psycopg(calls))
    return calls


def test_sync_embeds_neural_and_hash_has_engine_tag(monkeypatch, _pg_env):
    calls = _pg_env
    monkeypatch.setattr(es, "_rag_embedding_engine", lambda: FakeEngine())
    chunks = ["Biaya kuliah semester ini naik.", "Cara memasak rendang sapi."]
    assert k._sync_doc_chunks_to_pgvector("u1", "f1", "a.txt", "Root", chunks) is True

    sqls = [c[0] for c in calls]
    delete_at = next(i for i, s in enumerate(sqls) if s.startswith("DELETE"))
    insert_at = next(i for i, s in enumerate(sqls) if s.startswith("INSERT"))
    assert delete_at < insert_at

    expected_hash = hashlib.sha256(
        (k._rag_engine_tag() + "\n" + "\n\n".join(chunks)).encode("utf-8")
    ).hexdigest()
    insert_params = [c[1] for c in calls if c[0].startswith("INSERT")]
    assert len(insert_params) == 2
    assert all(p[5] == expected_hash for p in insert_params)
    # vektor neural ternormalisasi pertama: 0.6/0.8 pada dua dimensi awal
    first_vec = insert_params[0][7]
    assert first_vec.startswith("[0.600000,0.800000,")


def test_sync_failure_keeps_old_rows(monkeypatch, _pg_env):
    calls = _pg_env
    monkeypatch.setattr(es, "_rag_embedding_engine", lambda: BoomEngine())
    chunks = ["Biaya kuliah semester ini naik."]
    assert k._sync_doc_chunks_to_pgvector("u1", "f1", "a.txt", "Root", chunks) is False
    assert not any(c[0].startswith("DELETE") for c in calls)
    assert not any(c[0].startswith("INSERT") for c in calls)


def test_retrieve_falls_back_to_lexical_when_pg_query_empty(monkeypatch):
    monkeypatch.setattr(
        k,
        "list_pinned_rag_files",
        lambda uid: [{"id": "f1", "filename": "biaya.txt", "folder_path": "Root"}],
    )
    monkeypatch.setattr(k, "_sync_doc_chunks_to_pgvector", lambda *a, **kw: True)
    monkeypatch.setattr(k, "_query_pgvector_chunks", lambda *a, **kw: [])

    import app.services.workspace_service as ws

    def fake_read(uid, fid, max_chars=90000):
        return {
            "filename": "biaya.txt",
            "folder_path": "Root",
            "content": "Biaya kuliah semester ini naik karena UKT meningkat tajam.",
        }

    monkeypatch.setattr(ws, "read_file", fake_read)
    ctx = k.retrieve_rag_context("u1", "berapa biaya kuliah semester?")
    assert "UKT meningkat" in ctx


def test_retrieve_uses_pg_hits_when_available(monkeypatch):
    monkeypatch.setattr(
        k,
        "list_pinned_rag_files",
        lambda uid: [{"id": "f1", "filename": "biaya.txt", "folder_path": "Root"}],
    )
    monkeypatch.setattr(k, "_sync_doc_chunks_to_pgvector", lambda *a, **kw: True)
    monkeypatch.setattr(
        k,
        "_query_pgvector_chunks",
        lambda *a, **kw: [(0.77, "biaya.txt", "Root", "Potongan pgvector relevan.")],
    )

    import app.services.workspace_service as ws

    monkeypatch.setattr(
        ws,
        "read_file",
        lambda uid, fid, max_chars=90000: {
            "filename": "biaya.txt",
            "folder_path": "Root",
            "content": "isi lokal tidak dipakai",
        },
    )
    ctx = k.retrieve_rag_context("u1", "uang semester berapa?")
    assert "Potongan pgvector relevan." in ctx
    assert "isi lokal tidak dipakai" not in ctx
