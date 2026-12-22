"""Tes resolusi balasan angka & konteks file otomatis (kasus nyata pengguna).

1. Pengguna mengetik "1" untuk opsi bernomor pada jawaban asisten sebelumnya
   dalam berbagai format -> pesan diperluas ke opsi yang dimaksud.
2. Pesan review umum ("tolong review ini") -> file unggahan terbaru ditempel,
   sedangkan permintaan pembuatan baru tidak menempel apa pun.
"""

from types import SimpleNamespace

import pytest

from app.api.routes_chat import _resolve_numbered_option_reply
from app.services import web_chat_commands as wcc


def _msg(role, content):
    return SimpleNamespace(role=role, content=content)


def test_numeric_reply_plain_list():
    history = [
        _msg("user", "sebutkan sektornya"),
        _msg("assistant", "Pilih sektor:\n1. E-commerce\n2. Kesehatan\n3. Pendidikan"),
    ]
    expanded, chosen = _resolve_numbered_option_reply(history, "2")
    assert chosen == "Kesehatan"
    assert "Memilih" not in expanded
    assert "pilihan nomor 2" in expanded


def test_numeric_reply_opsi_label_format():
    history = [
        _msg("assistant", "Silakan pilih:\nOpsi 1: Ringkasan singkat\nOpsi 2: Analisis mendalam"),
    ]
    expanded, chosen = _resolve_numbered_option_reply(history, "2")
    assert chosen == "Analisis mendalam"


def test_numeric_reply_bullet_number_format():
    history = [
        _msg("assistant", "Daftar topik:\n- 1. Pengantar\n- 2. Metodologi"),
    ]
    expanded, chosen = _resolve_numbered_option_reply(history, "1")
    assert chosen is not None and "Pengantar" in chosen


def test_numeric_reply_searches_recent_assistant_messages():
    history = [
        _msg("assistant", "1. Alpha\n2. Beta"),
        _msg("assistant", "Baik, ada yang lain?"),
    ]
    expanded, chosen = _resolve_numbered_option_reply(history, "2")
    assert chosen == "Beta"


def test_numeric_reply_no_match_unchanged():
    history = [_msg("assistant", "Jawaban berupa paragraf biasa tanpa daftar.")]
    expanded, chosen = _resolve_numbered_option_reply(history, "1")
    assert expanded == "1"
    assert chosen is None


def test_non_numeric_message_unchanged():
    history = [_msg("assistant", "1. Alpha\n2. Beta")]
    expanded, chosen = _resolve_numbered_option_reply(history, "jelaskan nomor 2")
    assert expanded == "jelaskan nomor 2"
    assert chosen is None


def _fake_workspace(monkeypatch, files):
    import app.services.workspace_service as ws

    monkeypatch.setattr(ws, "list_files", lambda user_id, limit=100: files)
    monkeypatch.setattr(
        ws,
        "read_file",
        lambda user_id, fid, max_chars=30000: {
            "extension": ".pdf",
            "content": "isi dokumen contoh yang cukup panjang",
        },
    )


def test_auto_attach_review_ini(monkeypatch):
    _fake_workspace(monkeypatch, [{"id": "f1", "folder_path": "", "modified_at": 10}])
    assert wcc.automatic_upload_context_file_id("u1", "tolong review ini") == "f1"
    assert wcc.automatic_upload_context_file_id("u1", "cek itu dong") == "f1"
    assert wcc.automatic_upload_context_file_id("u1", "mohon direview ya") == "f1"
    assert wcc.automatic_upload_context_file_id("u1", "review dokumennya") == "f1"


def test_auto_attach_creation_is_not_attached(monkeypatch):
    _fake_workspace(monkeypatch, [{"id": "f1", "folder_path": "", "modified_at": 10}])
    assert wcc.automatic_upload_context_file_id("u1", "buatkan proposal penelitian baru") is None
    assert wcc.automatic_upload_context_file_id("u1", "halo apa kabar") is None


def test_quantity_number_ignored_for_procedural_list():
    history = [
        _msg("assistant", "Langkah singkat:\n1. Buka menu\n2. Simpan berkas\n3. Tutup aplikasi"),
    ]
    expanded, chosen = _resolve_numbered_option_reply(history, "10")
    assert expanded == "10"
    assert chosen is None


def test_resolver_out_of_range_number_not_claimed():
    history = [
        _msg("assistant", "Pilih salah satu:\n1. Alpha\n2. Beta"),
    ]
    expanded, chosen = _resolve_numbered_option_reply(history, "9")
    assert expanded == "9"
    assert chosen is None


def test_resolver_ordinal_and_multi_choice():
    history = [
        _msg("assistant", "Silakan pilih:\n1. Alpha\n2. Beta\n3. Gamma"),
    ]
    _, chosen = _resolve_numbered_option_reply(history, "kedua")
    assert chosen == "Beta"
    expanded, chosen_multi = _resolve_numbered_option_reply(history, "1 dan 3")
    assert chosen_multi == "Alpha; Gamma"
    assert "pilihan nomor 1, 3" in expanded


def test_pending_option_bound_to_latest_fresh_assistant():
    from datetime import datetime, timedelta
    from types import SimpleNamespace as SN
    from app.api.routes_chat import _pending_option_bound

    now = datetime.utcnow()
    menu = SN(role="assistant", content="menu", id="menu-1", created_at=now)
    history = [SN(role="user", content="upload"), menu]
    assert _pending_option_bound(history, "menu-1") is True
    assert _pending_option_bound(history, "menu-lain") is False
    old_menu = SN(role="assistant", content="menu", id="menu-1", created_at=now - timedelta(hours=2))
    assert _pending_option_bound([SN(role="user", content="upload"), old_menu], "menu-1") is False
