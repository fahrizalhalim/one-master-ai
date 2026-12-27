"""Regresi perbaikan lanjutan (item 4-8): rujukan dokumen, retrieval lintas
sesi, seleksi riwayat, semantic cache, dan helper ekspor/skill router.
"""

import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app.api.routes_chat import (
    _build_bounded_conversation_history,
    _sanitize_history_content,
)
from app.services import semantic_cache as sc
from app.services import web_chat_commands as wcc
from app.services.doc_reference_markers import (
    append_doc_ref_marker,
    extract_doc_ref_markers,
    render_doc_ref_markers_for_prompt,
    strip_doc_ref_markers,
)


def _msg(role, content):
    return SimpleNamespace(role=role, content=content)


def test_doc_marker_roundtrip_and_prompt_render():
    body = "Isi dokumen lengkap."
    marked = append_doc_ref_marker(
        body,
        file_id="abc123",
        title="Proposal Kegiatan",
        filename="Proposal_Kegiatan.docx",
    )
    assert "omai-doc" in marked
    assert strip_doc_ref_markers(marked).strip() == body
    markers = extract_doc_ref_markers(marked)
    assert markers == [
        {
            "id": "abc123",
            "title": "Proposal Kegiatan",
            "filename": "Proposal_Kegiatan.docx",
        }
    ]
    rendered = render_doc_ref_markers_for_prompt(marked)
    assert "omai-doc" not in rendered
    assert "Dokumen tersimpan: Proposal Kegiatan" in rendered


def test_resolver_title_then_latest_generated_doc(monkeypatch):
    import app.services.workspace_service as ws

    available = {"f1", "f2"}

    def fake_read(user_id, fid, max_chars=30000):
        if fid not in available:
            raise ws.WorkspaceError("hilang")
        return {"content": "x"}

    monkeypatch.setattr(ws, "read_file", fake_read)
    history = [
        _msg(
            "assistant",
            append_doc_ref_marker(
                "lama", file_id="f1", title="Proposal Kegiatan", filename="Proposal_Kegiatan.docx"
            ),
        ),
        _msg(
            "assistant",
            append_doc_ref_marker(
                "baru", file_id="f2", title="Laporan Keuangan", filename="Laporan_Keuangan.pdf"
            ),
        ),
    ]
    assert wcc.resolve_referenced_generated_doc("u1", "revisi Proposal Kegiatan", history) == "f1"
    assert wcc.resolve_referenced_generated_doc("u1", "revisi dokumen tadi", history) == "f2"
    assert wcc.resolve_referenced_generated_doc("u1", "tambahkan bab 3 ke dokumen tadi", history) == "f2"
    assert wcc.resolve_referenced_generated_doc("u1", "buatkan laporan baru tentang anggaran", history) is None
    assert wcc.resolve_referenced_generated_doc("u1", "revisi dokumen tadi", []) is None
    available.remove("f2")
    assert wcc.resolve_referenced_generated_doc("u1", "revisi dokumen tadi", history) == "f1"


def test_history_sanitize_renders_doc_marker_and_keeps_leading_assistant():
    marked = append_doc_ref_marker(
        "Isi proposal yang panjang. " * 80,
        file_id="f1",
        title="Proposal Kegiatan",
        filename="Proposal_Kegiatan.docx",
    )
    sanitized = _sanitize_history_content(marked, max_chars=600)
    assert "omai-doc" not in sanitized
    assert "Dokumen tersimpan: Proposal Kegiatan" in sanitized

    history = [
        _msg("assistant", "Pembuka penting dari asisten"),
        _msg("user", "lanjut"),
        _msg("assistant", "a1"),
        _msg("user", "u2"),
        _msg("assistant", "a2"),
        _msg("user", "u3"),
    ]
    text = _build_bounded_conversation_history(history, has_file=True)
    assert "Pembuka penting dari asisten" in text


def test_history_relevance_includes_older_marked_turn_on_reference():
    old_marked = append_doc_ref_marker(
        "Naskah proposal lama yang dirujuk.",
        file_id="fold",
        title="Proposal Lama",
        filename="Proposal_Lama.docx",
    )
    history = [
        _msg("user", "Buat proposal kegiatan"),
        _msg("assistant", old_marked),
    ]
    for i in range(6):
        history.append(_msg("user", f"pertanyaan {i}"))
        history.append(_msg("assistant", f"jawaban umum {i}"))

    referenced = _build_bounded_conversation_history(
        history, current_message="revisi dokumen tadi"
    )
    assert "Proposal Lama" in referenced
    assert "Dokumen tersimpan: Proposal Lama" in referenced

    unrelated = _build_bounded_conversation_history(
        history, current_message="halo apa kabar"
    )
    assert "Proposal Lama" not in unrelated


def test_context_retrieval_keywords_drop_generic_words_and_stem():
    from app.services.context_retrieval import _keywords, _stem_id

    assert _keywords("pernah kita bahas seperti tadi") == []
    assert _stem_id("membahas") == "bahas"
    assert _stem_id("pembahasan") == "bahas"
    keywords = _keywords("membahas kampus kemarin")
    assert "kampus" in keywords
    assert "bahas" not in keywords


def test_semantic_cache_scope_prefix_and_filter(monkeypatch):
    executions = []

    class _Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, query, params=None):
            executions.append((query, params))

        def fetchone(self):
            return None

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def cursor(self):
            return _Cursor()

        def commit(self):
            pass

    class _FakePsycopg:
        @staticmethod
        def connect(*a, **k):
            return _Conn()

    monkeypatch.setattr(sc, "psycopg", _FakePsycopg)
    monkeypatch.setattr(sc, "_DSN", "postgresql://fake/db")
    monkeypatch.setattr(sc, "_get_embedding", lambda _t: [0.0] * 384)

    sc.lookup_semantic_cache("jelaskan pengertian basis data", scope="dosen")
    lookup_sql = [params for q, params in executions if "LEFT(query_text" in q]
    assert lookup_sql, "lookup ber-scope harus memfilter query_text"
    prefix = "[scope:dosen] "
    assert lookup_sql[0][1] == len(prefix)
    assert lookup_sql[0][2] == prefix

    executions.clear()
    sc.store_semantic_cache(
        "jelaskan pengertian basis data",
        "Basis data adalah kumpulan data terstruktur.",
        "groq",
        "model-uji",
        scope="dosen",
    )
    insert_sql = [params for q, params in executions if "INSERT INTO semantic_cache" in q]
    assert insert_sql and insert_sql[0][0] == "[scope:dosen] jelaskan pengertian basis data"


def test_master_agent_cache_key_skips_history_and_scopes_profession(monkeypatch):
    import app.services.llm_router as lr
    import app.services.master_agent as ma

    captured = {}

    monkeypatch.setattr(lr, "ask_openrouter_fast", lambda *a, **k: None)

    def fake_ask_ai(*a, **k):
        captured.clear()
        captured.update(k)
        return {
            "text": "Jawaban uji yang cukup panjang.",
            "prompt_tokens": 1,
            "completion_tokens": 1,
            "provider": "p",
            "model": "m",
        }

    monkeypatch.setattr(ma, "ask_ai", fake_ask_ai)
    question = "jelaskan pengertian basis data terdistribusi"
    prepared = {"skill": "general", "prompt": "P" * 3000}

    ma.master_agent(user_message=question, profession="dosen", prepared=prepared)
    assert captured.get("cache_key") == question
    assert captured.get("cache_scope") == "dosen"

    ma.master_agent(
        user_message=question,
        profession="dosen",
        history_text="User: halo",
        prepared=prepared,
    )
    assert captured.get("cache_key") is None


def test_academic_followup_cue_drops_generic_document_words():
    from app.services.academic_skill_router import _FOLLOWUP_CUE

    assert not _FOLLOWUP_CUE.search("buatkan dokumen file berkas")
    assert _FOLLOWUP_CUE.search("revisi pasal 5")


def test_export_helper_no_cross_conversation_and_clarification_confirm(monkeypatch):
    from app.models.conversation import Conversation, Message
    from app.models.database import Base, SessionLocal, engine
    from app.models.user import User
    from app.services import telegram_workspace_service as ws_tg

    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        user = User(
            email=f"ctx-{uuid.uuid4().hex}@test.local",
            password_hash="x",
            role="user",
            status="active",
            is_active=True,
        )
        db.add(user)
        db.flush()
        c1 = Conversation(user_id=user.id, title="Aktif")
        c2 = Conversation(user_id=user.id, title="Lain")
        c3 = Conversation(user_id=user.id, title="Substansi")
        db.add_all([c1, c2, c3])
        db.flush()
        now = datetime.utcnow()
        db.add(
            Message(
                conversation_id=c1.id,
                role="assistant",
                content="Mohon lengkapi nama instansi dan tanggal pelaksanaan kegiatan?",
                created_at=now,
            )
        )
        db.add(
            Message(
                conversation_id=c2.id,
                role="assistant",
                content="Jawaban panjang substantif dari percakapan lain. " * 12,
                created_at=now + timedelta(seconds=1),
            )
        )
        db.commit()

        called = []
        monkeypatch.setattr(ws_tg, "create_user_document", lambda **kw: called.append(kw) or {})

        first = wcc.try_export_last_assistant_message(db, user, c1.id, "buat pdf")
        assert first is not None
        assert "Belum ada jawaban final" in first["answer"]
        assert not called
        assert wcc._find_last_substantive_assistant_text(db, user, c1.id) is None

        db.add(
            Message(
                conversation_id=c1.id,
                role="assistant",
                content="Ringkasan kegiatan yang layak diekspor meskipun singkat. " * 4,
                created_at=now - timedelta(minutes=5),
            )
        )
        db.commit()
        confirm = wcc.try_export_last_assistant_message(db, user, c1.id, "buat ulang pdf")
        assert confirm is not None
        assert "jawaban sebelumnya" in confirm["answer"]
        assert any(a.get("value") == "/ekspor_ulang pdf" for a in confirm.get("actions", []))
        assert not called

        marked_body = (
            "Dokumen substansi lengkap dengan rincian yang cukup panjang untuk diekspor. " * 5
        )
        db.add(
            Message(
                conversation_id=c3.id,
                role="assistant",
                content=append_doc_ref_marker(
                    marked_body,
                    file_id="abcdef123456",
                    title="Dokumen Substansi",
                    filename="Dokumen_Substansi.docx",
                ),
                created_at=now,
            )
        )
        db.commit()
        import app.services.document_title_helper as dth

        monkeypatch.setattr(dth, "resolve_document_title", lambda *a, **k: "Dokumen Substansi")
        ok = wcc.try_export_last_assistant_message(db, user, c3.id, "buat pdf")
        assert ok is not None and "berhasil dibuat" in ok["answer"]
        assert called and "omai-doc" not in called[0]["body_text"]
        assert ok["doc_ref"]["file_id"] == called[0]["file_id"]
    finally:
        db.close()


def test_export_helper_falls_back_to_prior_conversation_and_ignores_notices(monkeypatch):
    from app.models.conversation import Conversation, Message
    from app.models.database import Base, SessionLocal, engine
    from app.models.user import User
    from app.services import telegram_workspace_service as ws_tg
    import app.services.document_title_helper as dth

    Base.metadata.create_all(bind=engine)
    called = []
    monkeypatch.setattr(ws_tg, "create_user_document", lambda **kw: called.append(kw) or {})
    monkeypatch.setattr(dth, "resolve_document_title", lambda *a, **k: "RPS OBE Data Science")

    db = SessionLocal()
    try:
        user = User(
            email=f"export-fallback-{uuid.uuid4().hex}@test.local",
            password_hash="x",
            role="user",
            status="active",
            is_active=True,
        )
        db.add(user)
        db.flush()

        c_old = Conversation(user_id=user.id, title="Susun RPS OBE")
        c_empty = Conversation(user_id=user.id, title="buat dalam pdf")
        c_error = Conversation(user_id=user.id, title="buat dalam word")
        c_notice = Conversation(user_id=user.id, title="RPS OBE selesai")
        db.add_all([c_old, c_empty, c_error, c_notice])
        db.flush()

        now = datetime.utcnow()
        rps_body = "Draf RPS OBE mata kuliah Data Science (3 SKS) dengan CPL dan CPMK. " * 6
        notice_body = "RPS OBE lengkap yang sudah final untuk diekspor ke file. " * 6
        db.add(
            Message(
                conversation_id=c_old.id,
                role="assistant",
                content=rps_body,
                created_at=now - timedelta(minutes=10),
            )
        )
        db.add(
            Message(
                conversation_id=c_error.id,
                role="assistant",
                content=(
                    "Belum ada jawaban atau dokumen di percakapan ini yang dapat diekspor ulang. "
                    "Buka percakapan yang memuat jawaban tersebut lalu jalankan ekspor di sana."
                ),
                created_at=now,
            )
        )
        db.add(
            Message(
                conversation_id=c_notice.id,
                role="assistant",
                content=notice_body,
                created_at=now - timedelta(minutes=20),
            )
        )
        db.add(
            Message(
                conversation_id=c_notice.id,
                role="assistant",
                content="✅ Dokumen berhasil dibuat dalam format DOCX: RPS_OBE.docx",
                created_at=now,
            )
        )
        db.commit()

        res_empty = wcc.try_export_last_assistant_message(db, user, c_empty.id, "buat dalam pdf")
        assert res_empty is not None and "berhasil dibuat" in res_empty["answer"]
        assert called[-1]["file_format"] == "pdf"
        assert "Draf RPS OBE" in called[-1]["body_text"]

        res_error = wcc.try_export_last_assistant_message(db, user, c_error.id, "buat dalam word")
        assert res_error is not None and "berhasil dibuat" in res_error["answer"]
        assert called[-1]["file_format"] == "docx"
        assert "Draf RPS OBE" in called[-1]["body_text"]

        res_notice = wcc.try_export_last_assistant_message(db, user, c_notice.id, "buat dalam pdf")
        assert res_notice is not None and "berhasil dibuat" in res_notice["answer"]
        assert "RPS OBE lengkap" in called[-1]["body_text"]
        assert "Dokumen berhasil dibuat" not in called[-1]["body_text"]
    finally:
        db.close()
