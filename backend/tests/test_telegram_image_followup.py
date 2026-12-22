"""Uji bahwa unggahan GAMBAR tidak diblokir menu pertama, melainkan diproses
langsung melalui jalur vision (image_data_urls), sehingga perintah lanjutan
mis. "3" (OCR) dan balasan teks tetap mengikat gambar yang diunggah.

Kasus nyata (19 Des 2026, Telegram pusat): pengguna mengirim foto + "Urutkan
berdasarkan angka dalam kurung", bot membalikkan menu 5 opsi dan balasan lanjutan
bilan mengikat gambar -> "tidak dapat memproses gambar".
"""

import uuid
from types import SimpleNamespace
from unittest.mock import Mock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.routes_chat import ChatRequest, _chat_impl
from app.models.conversation import Conversation
from app.models.database import Base
from app.models.user import User


def _make_engine():
    return create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
    )


def _setup():
    engine = _make_engine()
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False)
    db = Session()
    user = User(
        id=str(uuid.uuid4()),
        email=f"{uuid.uuid4()}@example.invalid",
        password_hash="test-only",
        full_name="Pengguna Tes",
        role="user",
        is_active=True,
        status="active",
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    conv = Conversation(id=str(uuid.uuid4()), user_id=user.id, title="Tes")
    db.add(conv)
    db.commit()
    return db, user, conv, Session, engine


def _reservation():
    return SimpleNamespace(
        id=str(uuid.uuid4()),
        user_id="u",
        max_output_tokens=4096,
        reserved_topup=0,
        reserved_daily=0,
        actual_tokens=0,
        status="pending",
        reference="x",
        description="x",
    )


def test_image_file_id_processes_vision_not_menu():
    """file_id gambar harus menghasilkan master_agent dengan image_data_urls,
    bukan balasan menu pertama (skill file_menu)."""
    db, user, conv, Session, engine = _setup()
    try:
        reserved = {}

        def _fake_reserve(**kwargs):
            reserved.update(kwargs)
            return _reservation()

        with (
            patch(
                "app.services.workspace_service.read_file",
                return_value={
                    "filename": "telegram_photo_test.jpg",
                    "extension": ".jpg",
                    "content": "",
                },
            ),
            patch(
                "app.services.workspace_service.read_image_data_url",
                return_value="data:image/jpeg;base64,QUJD",
            ),
            patch("app.api.routes_chat.reserve_tokens", side_effect=_fake_reserve),
            patch("app.api.routes_chat.complete_reservation"),
            patch("app.api.routes_chat.cancel_reservation"),
            patch(
                "app.api.routes_chat.prepare_master_prompt",
                return_value={"skill": "general", "prompt": "x"},
            ),
            patch("app.api.routes_chat.master_agent", return_value={
                "answer": "Jawaban vision",
                "skill": "general",
                "total_tokens": 100,
                "prompt_tokens": 50,
                "completion_tokens": 50,
            },
            ) as master_mock,
        ):
            result = _chat_impl(
                ChatRequest(
                    message="Urutkan berdasarkan angka dalam kurung",
                    conversation_id=conv.id,
                    file_id="img_file_id",
                ),
                current_user=user,
                db=db,
                reservation_reference="test:image",
            )

        assert result.skill != "file_menu", "Gambar tidak boleh tahan di menu pertama"
        assert "Jawaban vision" in (result.answer or "")

        from app.services.token_counter import IMAGE_TOKEN_ESTIMATE

        assert reserved["estimated_prompt_tokens"] >= IMAGE_TOKEN_ESTIMATE + 1

        # master_agent harus menerima image_data_url (vision) dan file_block
        # instruksi analisis gambar.
        kwargs = master_mock.call_args.kwargs
        assert kwargs.get("image_data_url") == "data:image/jpeg;base64,QUJD"
        assert kwargs.get("image_data_urls") is None
        assert "ANALISIS GAMBAR" in (kwargs.get("file_text") or "")
        assert "Urutkan berdasarkan angka dalam kurung" in kwargs.get("user_message", "")
    finally:
        db.close()
        engine.dispose()


def test_image_text_followup_without_new_file_uses_auto_context():
    """Balasan teks lanjutan (tanpa unggahan baru) yang merujuk gambar
    masih menempelkan konteks gambar lewat automatic_upload_context_file_id."""
    db, user, conv, Session, engine = _setup()
    try:
        with (
            patch(
                "app.services.workspace_service.read_file",
                return_value={
                    "filename": "telegram_photo_test.jpg",
                    "extension": ".jpg",
                    "content": "",
                },
            ),
            patch("app.services.workspace_service.read_image_data_url",
                return_value="data:image/jpeg;base64,QUJD",
            ),
            patch(
                "app.api.routes_chat.reserve_tokens",
                return_value=_reservation(),
            ),
            patch("app.api.routes_chat.complete_reservation"),
            patch("app.api.routes_chat.cancel_reservation"),
            patch(
                "app.api.routes_chat.prepare_master_prompt",
                return_value={"skill": "general", "prompt": "x"},
            ),
            patch("app.api.routes_chat.master_agent", return_value={
                "answer": "Jawaban vision lanjutan",
                "skill": "general",
                "total_tokens": 100,
                "prompt_tokens": 50,
                "completion_tokens": 50,
            },
            ) as master_mock,
        ):
            # Mensimulasikan Telegram pusat yang menempelkan konteks foto terbaru
            # (attached_file_id) ke _chat_impl pada pesan lanjutan pengguna.
            result = _chat_impl(
                ChatRequest(
                    message="Lakukan ekstraksi teks (OCR) dari gambar terlampir.",
                    conversation_id=conv.id,
                    file_id="img_file_id",
                ),
                current_user=user,
                db=db,
                reservation_reference="test:image-followup",
            )

        assert result.skill != "file_menu"
        kwargs = master_mock.call_args.kwargs
        assert kwargs.get("image_data_url") == "data:image/jpeg;base64,QUJD"
        assert "ANALISIS GAMBAR" in (kwargs.get("file_text") or "")
    finally:
        db.close()
        engine.dispose()
