"""Tes resolusi lampiran pending dari Workspace + fallback kolom lama."""

from app.models.conversation import Conversation
from app.services import pending_file_service as svc


def test_set_pending_stores_metadata_only():
    conv = Conversation(user_id="u1", title="t")
    conv.pending_file_content = "isi lama"
    svc.set_pending_file(conv, file_id="f-1", filename="a.pdf", extension=".pdf")
    assert conv.pending_file_id == "f-1"
    assert conv.pending_file_name == "a.pdf"
    assert conv.pending_file_ext == ".pdf"
    assert conv.pending_file_content is None


def test_resolve_reads_workspace_and_falls_back_to_legacy(monkeypatch):
    calls = []

    def fake_read_file(uid, fid, max_chars=0):
        calls.append((uid, fid, max_chars))
        return {"content": "Isi dokumen baru", "truncated": False}

    monkeypatch.setattr("app.services.workspace_service.read_file", fake_read_file)
    conv = Conversation(user_id="u1", title="t")
    conv.pending_file_id = "f-9"
    conv.pending_file_content = "isi lama"
    text = svc.resolve_pending_content("u1", conv, budget=10000)
    assert "Isi dokumen baru" in text
    assert calls and calls[0][0] == "u1" and calls[0][1] == "f-9"

    def failing_read_file(*args, **kwargs):
        raise OSError("boom")

    monkeypatch.setattr("app.services.workspace_service.read_file", failing_read_file)
    assert svc.resolve_pending_content("u1", conv) == "isi lama"


def test_resolve_legacy_without_file_id(monkeypatch):
    conv = Conversation(user_id="u1", title="t")
    conv.pending_file_content = "legacy text"
    assert svc.resolve_pending_content("u1", conv) == "legacy text"
    svc.clear_pending_fields(conv)
    assert conv.pending_file_content is None and conv.pending_file_id is None
