"""Pengujian terisolasi Telegram Bot Pusat ONE MASTER AI.

Tidak menggunakan database produksi, Telegram API, atau AI provider.
Jalankan hanya setelah isi file diperiksa.
"""

import asyncio
import json
import os
import shutil
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

# Paksa konfigurasi aplikasi menggunakan lokasi tes sementara
# sebelum modul aplikasi dan database diimpor.
_TEST_DIR = Path(tempfile.mkdtemp(prefix="omai-telegram-central-test-"))
_TEST_DB = _TEST_DIR / "central-test.db"

# Saat pytest, gunakan environment SQLite dari conftest.py.
# Saat dijalankan mandiri, paksa database dan storage sementara.
if "pytest" not in sys.modules:
    os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB}"
    os.environ["DOC_STORAGE"] = str(_TEST_DIR / "storage")

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request
from fastapi import HTTPException

# Import modul agar seluruh model dan relasi foreign key terdaftar.
import app.models.subscription
from app.models.database import Base
from app.models.user import User
from app.models.conversation import Conversation, Message
from app.models.telegram_central_link import TelegramCentralLink
from app.models.telegram_central_update import TelegramCentralUpdate
from app.models.telegram_qa_state import TelegramQaState
from app.models.token_reservation import TokenReservation
from app.models.token_reservation_result import TokenReservationResult
from app.api import routes_telegram_central as central
from app.api.routes_chat import ChatResponse


# Engine khusus tes. Tidak menggunakan engine aplikasi.
engine = create_engine(
    f"sqlite:///{_TEST_DB}",
    connect_args={"check_same_thread": False},
)
Session = sessionmaker(bind=engine, autoflush=False)


def make_request(payload):
    body = json.dumps(payload).encode()

    async def receive():
        return {
            "type": "http.request",
            "body": body,
            "more_body": False,
        }

    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/telegram-central/webhook",
            "headers": [],
            "query_string": b"",
            "server": ("testserver", 80),
            "client": ("testclient", 1234),
            "scheme": "http",
        },
        receive,
    )


class TelegramCentralIsolatedTests(unittest.IsolatedAsyncioTestCase):

    @classmethod
    def setUpClass(cls):
        Base.metadata.create_all(bind=engine)

    @classmethod
    def tearDownClass(cls):
        engine.dispose()
        shutil.rmtree(_TEST_DIR, ignore_errors=True)

    def setUp(self):
        self.db = Session()
        try:
            self.db.query(TelegramQaState).delete()
            self.db.commit()
        except Exception:
            self.db.rollback()

    def tearDown(self):
        self.db.close()

    def create_user(self, role="user", active=True, status="active"):
        user = User(
            id=str(uuid.uuid4()),
            email=f"{uuid.uuid4()}@example.invalid",
            password_hash="test-only",
            full_name="Pengguna Tes",
            role=role,
            is_active=active,
            status=status,
        )
        self.db.add(user)
        self.db.commit()
        self.db.refresh(user)
        return user

    def create_conversation(self, user):
        conversation = Conversation(
            id=str(uuid.uuid4()),
            user_id=user.id,
            title="Percakapan pengujian",
        )
        self.db.add(conversation)
        self.db.commit()
        return conversation

    def test_01_link_code_stores_hash_not_plain_code(self):
        user = self.create_user()

        with patch.object(
            central, "OMAI_TELEGRAM_BOT_USERNAME", "OneMasterAI_Bot"
        ):
            result = central.create_central_link_code(user, self.db)

        link = self.db.query(TelegramCentralLink).filter_by(
            user_id=user.id
        ).one()

        code = result["link"].split("?start=", 1)[1]

        self.assertEqual(result["expires_in_seconds"], 900)
        self.assertNotEqual(link.link_code_hash, code)
        self.assertEqual(link.link_code_hash, central._hash_code(code))
        self.assertIsNotNone(link.link_code_expires_at)
        print("LULUS: kode pengaitan hanya disimpan dalam bentuk hash")

    def test_02_inactive_user_cannot_create_link_code(self):
        user = self.create_user(active=False)

        with self.assertRaises(HTTPException) as error:
            central.create_central_link_code(user, self.db)

        self.assertEqual(error.exception.status_code, 403)
        print("LULUS: akun nonaktif ditolak")

    def test_03_unlink_preserves_conversation_and_messages(self):
        user = self.create_user()
        conversation = self.create_conversation(user)

        message = Message(
            id=str(uuid.uuid4()),
            conversation_id=conversation.id,
            role="assistant",
            skill="general",
            content="Riwayat yang harus dipertahankan",
        )
        link = TelegramCentralLink(
            user_id=user.id,
            telegram_user_id=123456789,
            telegram_username="pengguna_tes",
            conversation_id=conversation.id,
            link_code_hash="a" * 64,
            link_code_expires_at=datetime.utcnow() + timedelta(minutes=5),
            linked_at=datetime.utcnow(),
            is_active=True,
        )
        self.db.add_all([message, link])
        self.db.commit()

        result = central.unlink_central_telegram(user, self.db)

        self.db.refresh(link)
        self.assertFalse(link.is_active)
        self.assertIsNone(link.telegram_user_id)
        self.assertIsNone(link.telegram_username)
        self.assertIsNone(link.link_code_hash)
        self.assertEqual(link.conversation_id, conversation.id)

        saved_message = self.db.query(Message).filter_by(
            id=message.id
        ).one()
        self.assertEqual(
            saved_message.content,
            "Riwayat yang harus dipertahankan",
        )
        self.assertFalse(result["linked"])
        print("LULUS: unlink tidak menghapus percakapan atau pesan")

    async def test_04_webhook_rejects_wrong_secret(self):
        request = make_request({"update_id": 1001})

        with patch.object(
            central, "OMAI_TELEGRAM_WEBHOOK_SECRET", "secret-benar"
        ):
            with self.assertRaises(HTTPException) as error:
                await central.central_telegram_webhook(
                    request, "secret-salah", self.db
                )

        self.assertEqual(error.exception.status_code, 403)
        print("LULUS: webhook menolak secret yang salah")

    async def test_05_start_command_links_valid_account(self):
        user = self.create_user()
        code = "kode-pengujian-yang-tidak-dipakai-produksi"

        link = TelegramCentralLink(
            user_id=user.id,
            link_code_hash=central._hash_code(code),
            link_code_expires_at=datetime.utcnow() + timedelta(minutes=5),
            is_active=False,
        )
        self.db.add(link)
        self.db.commit()

        payload = {
            "update_id": 1002,
            "message": {
                "message_id": 55,
                "text": f"/start {code}",
                "from": {"id": 7654321, "username": "tester"},
                "chat": {"id": 7654321, "type": "private"},
            },
        }

        with (
            patch.object(
                central, "OMAI_TELEGRAM_WEBHOOK_SECRET", "secret-tes"
            ),
            patch.object(
                central, "_send_message", new_callable=AsyncMock
            ) as send_mock,
        ):
            result = await central.central_telegram_webhook(
                make_request(payload), "secret-tes", self.db
            )

        self.db.refresh(link)
        self.assertTrue(result["linked"])
        self.assertTrue(link.is_active)
        self.assertEqual(link.telegram_user_id, 7654321)
        self.assertEqual(link.telegram_username, "tester")
        self.assertIsNone(link.link_code_hash)
        send_mock.assert_awaited_once()
        print("LULUS: /start menghubungkan akun aktif")

    async def test_06_duplicate_processing_update_does_not_call_ai(self):
        user = self.create_user()

        existing = TelegramCentralUpdate(
            update_id=1003,
            telegram_user_id=7654321,
            telegram_message_id=56,
            user_id=user.id,
            status="processing",
        )
        self.db.add(existing)
        self.db.commit()

        payload = {
            "update_id": 1003,
            "message": {
                "message_id": 56,
                "text": "Jangan proses dua kali",
                "from": {"id": 7654321},
                "chat": {"id": 7654321, "type": "private"},
            },
        }

        with (
            patch.object(
                central, "OMAI_TELEGRAM_WEBHOOK_SECRET", "secret-tes"
            ),
            patch.object(central, "_chat_impl") as chat_mock,
        ):
            result = await central.central_telegram_webhook(
                make_request(payload), "secret-tes", self.db
            )

        self.assertTrue(result["duplicate"])
        self.assertEqual(result["status"], "processing")
        chat_mock.assert_not_called()
        print("LULUS: update processing duplikat tidak memanggil AI")

    async def test_07_duplicate_reply_pending_reuses_saved_reply(self):
        existing = TelegramCentralUpdate(
            update_id=1004,
            telegram_user_id=7654321,
            telegram_message_id=57,
            status="reply_pending",
        )
        self.db.add(existing)
        self.db.commit()

        payload = {
            "update_id": 1004,
            "message": {
                "message_id": 57,
                "text": "Pesan duplikat",
                "from": {"id": 7654321},
                "chat": {"id": 7654321, "type": "private"},
            },
        }

        with (
            patch.object(
                central, "OMAI_TELEGRAM_WEBHOOK_SECRET", "secret-tes"
            ),
            patch.object(
                central,
                "_deliver_saved_reply",
                new_callable=AsyncMock,
                return_value=True,
            ) as delivery_mock,
            patch.object(central, "_chat_impl") as chat_mock,
        ):
            result = await central.central_telegram_webhook(
                make_request(payload), "secret-tes", self.db
            )

        self.assertTrue(result["duplicate"])
        self.assertTrue(result["reply_retried"])
        delivery_mock.assert_awaited_once()
        chat_mock.assert_not_called()
        print("LULUS: reply_pending memakai jawaban tersimpan")

    async def test_08_normal_message_calls_chat_once_and_saves_reply(self):
        user = self.create_user()
        conversation = self.create_conversation(user)

        link = TelegramCentralLink(
            user_id=user.id,
            telegram_user_id=7654328,
            telegram_username="tester",
            conversation_id=conversation.id,
            linked_at=datetime.utcnow(),
            is_active=True,
        )

        assistant_message = Message(
            id=str(uuid.uuid4()),
            conversation_id=conversation.id,
            role="assistant",
            skill="general",
            content="Jawaban simulasi",
        )

        reservation_id = str(uuid.uuid4())
        reservation = TokenReservation(
            id=reservation_id,
            user_id=user.id,
            subscription_id=None,
            reserved_topup=0,
            reserved_daily=100,
            actual_tokens=0,
            status="pending",
            reference="telegram-central:1005",
            description="Tes terisolasi",
        )

        self.db.add_all([link, assistant_message, reservation])
        self.db.commit()

        fake_result = ChatResponse(
            conversation_id=conversation.id,
            skill="general",
            answer="Jawaban simulasi",
            assistant_message_id=assistant_message.id,
            reservation_id=reservation_id,
        )

        payload = {
            "update_id": 1005,
            "message": {
                "message_id": 58,
                "text": "Uji pemanggilan AI",
                "from": {"id": 7654328},
                "chat": {"id": 7654328, "type": "private"},
            },
        }

        with (
            patch.object(
                central, "OMAI_TELEGRAM_WEBHOOK_SECRET", "secret-tes"
            ),
            patch.object(
                central,
                "_chat_impl",
                new_callable=Mock,
                return_value=fake_result,
            ) as chat_mock,
            patch.object(
                central,
                "_deliver_saved_reply",
                new_callable=AsyncMock,
                return_value=True,
            ),
        ):
            result = await central.central_telegram_webhook(
                make_request(payload), "secret-tes", self.db
            )

        update = self.db.query(TelegramCentralUpdate).filter_by(
            update_id=1005
        ).one()
        self.db.refresh(link)

        self.assertTrue(result["processed"])
        self.assertTrue(result["reply_sent"])
        chat_mock.assert_called_once()
        self.assertEqual(update.status, "reply_pending")
        self.assertEqual(update.user_id, user.id)
        self.assertEqual(update.assistant_message_id, assistant_message.id)
        self.assertEqual(update.reservation_id, reservation_id)
        self.assertEqual(link.conversation_id, conversation.id)
        print("LULUS: pesan normal memanggil alur chat satu kali")


    def create_saved_document_update(self, file_format, update_id):
        user = self.create_user()
        conversation = self.create_conversation(user)

        telegram_user_id = 8800000 + update_id
        link = TelegramCentralLink(
            user_id=user.id,
            telegram_user_id=telegram_user_id,
            telegram_username="document_tester",
            conversation_id=conversation.id,
            linked_at=datetime.utcnow(),
            is_active=True,
        )

        assistant_message = Message(
            id=str(uuid.uuid4()),
            conversation_id=conversation.id,
            role="assistant",
            skill="general",
            content="Isi dokumen pengujian ONE MASTER AI.\n"
                    "Baris kedua untuk memastikan isi tersimpan.",
        )

        reservation_id = str(uuid.uuid4())
        reservation = TokenReservation(
            id=reservation_id,
            user_id=user.id,
            subscription_id=None,
            reserved_topup=0,
            reserved_daily=100,
            actual_tokens=5,
            status="completed",
            reference=f"telegram-central:{update_id}",
            description="Pengujian dokumen Telegram",
            completed_at=datetime.utcnow(),
        )

        self.db.add_all([link, assistant_message, reservation])
        self.db.commit()

        stored_result = TokenReservationResult(
            reservation_id=reservation_id,
            user_id=user.id,
            assistant_message_id=assistant_message.id,
            response_content=assistant_message.content,
            skill="general",
            prompt_tokens=2,
            completion_tokens=3,
            total_tokens=5,
            status="settled",
            settled_at=datetime.utcnow(),
        )

        update = TelegramCentralUpdate(
            update_id=update_id,
            telegram_user_id=telegram_user_id,
            telegram_message_id=update_id,
            user_id=user.id,
            reservation_id=reservation_id,
            assistant_message_id=assistant_message.id,
            document_format=file_format,
            document_title="Dokumen Integrasi",
            document_content=(
                "# Laporan Pengujian\n\n"
                "Ini isi dokumen yang seharusnya masuk ke PDF atau DOCX."
            ),
            generated_file_id=uuid.uuid4().hex[:12],
            document_delivery_status="pending",
            status="reply_pending",
        )

        self.db.add_all([stored_result, update])
        self.db.commit()
        self.db.refresh(update)

        return user, update, assistant_message

    async def test_09_document_generation_and_delivery_is_idempotent(self):
        from app.services.document_service import STORAGE_DIR

        for index, file_format in enumerate(("docx", "pdf")):
            with self.subTest(file_format=file_format):
                user, update, assistant_message = (
                    self.create_saved_document_update(
                        file_format,
                        9100 + index,
                    )
                )

                with (
                    patch.object(
                        central,
                        "_send_message",
                        new_callable=AsyncMock,
                        return_value=True,
                    ) as message_mock,
                    patch.object(
                        central,
                        "send_generated_document",
                        new_callable=AsyncMock,
                        return_value=True,
                    ) as document_mock,
                ):
                    delivered = await central._deliver_saved_reply_locked(
                        self.db,
                        update,
                        update.telegram_user_id,
                    )

                    self.assertTrue(delivered)

                    self.db.refresh(update)
                    self.assertEqual(update.status, "completed")
                    self.assertEqual(
                        update.document_delivery_status,
                        "sent",
                    )
                    self.assertIsNotNone(update.response_sent_at)

                    generated_path = (
                        STORAGE_DIR
                        / "generated"
                        / user.id
                        / f"{update.generated_file_id}.{file_format}"
                    )
                    self.assertTrue(generated_path.is_file())
                    self.assertGreater(generated_path.stat().st_size, 0)

                    # Dua pesan teks: jawaban AI + konfirmasi file terkirim.
                    self.assertEqual(message_mock.await_count, 2)
                    self.assertIn(
                        "File terkirim",
                        message_mock.await_args_list[1].args[1],
                    )
                    # Penamaan content-first: judul isi (heading pertama)
                    # mengalahkan judul tersimpan dari prompt/deteksi.
                    document_mock.assert_awaited_once_with(
                        chat_id=update.telegram_user_id,
                        user_id=user.id,
                        file_id=update.generated_file_id,
                        file_format=file_format,
                        title="Laporan Pengujian",
                    )

                    # Simulasi pemanggilan ulang setelah status completed.
                    duplicate_result = (
                        await central._deliver_saved_reply_locked(
                            self.db,
                            update,
                            update.telegram_user_id,
                        )
                    )

                    self.assertTrue(duplicate_result)
                    self.assertEqual(message_mock.await_count, 2)
                    document_mock.assert_awaited_once()

        print(
            "LULUS: DOCX dan PDF dibuat, dikirim, "
            "dan tidak dikirim ulang saat retry."
        )

    async def test_10_uncertain_document_delivery_is_not_retried(self):
        user, update, _ = self.create_saved_document_update(
            "pdf",
            9200,
        )

        # Simulasikan proses sebelumnya sudah memulai pengiriman,
        # tetapi hasil Telegram tidak diketahui.
        update.document_delivery_status = "sending"
        update.response_sent_at = datetime.utcnow()
        self.db.commit()

        with (
            patch.object(
                central,
                "_send_message",
                new_callable=AsyncMock,
                return_value=True,
            ) as message_mock,
            patch.object(
                central,
                "send_generated_document",
                new_callable=AsyncMock,
                return_value=True,
            ) as document_mock,
        ):
            delivered = await central._deliver_saved_reply_locked(
                self.db,
                update,
                update.telegram_user_id,
            )

        self.db.refresh(update)

        self.assertFalse(delivered)
        self.assertEqual(update.status, "needs_review")
        self.assertEqual(
            update.error_code,
            "telegram_document_delivery_uncertain",
        )
        self.assertEqual(update.document_delivery_status, "sending")

        document_mock.assert_not_awaited()
        message_mock.assert_not_awaited()

        print(
            "LULUS: pengiriman tidak pasti masuk needs_review "
            "dan lampiran tidak dikirim ulang."
        )


    def create_filesaya_update(self, user):
        update = TelegramCentralUpdate(
            update_id=uuid.uuid4().int % 10**12,
            telegram_user_id=8800000 + (uuid.uuid4().int % 1000000),
            telegram_message_id=uuid.uuid4().int % 10**9,
            user_id=user.id,
            status="processing",
        )
        self.db.add(update)
        self.db.commit()
        self.db.refresh(update)
        return update

    async def test_11_filesaya_download_confirmed(self):
        user = self.create_user()
        update = self.create_filesaya_update(user)

        with (
            patch.object(
                central, "send_user_file",
                new_callable=AsyncMock, return_value=True,
            ) as file_mock,
            patch.object(
                central, "_send_message",
                new_callable=AsyncMock, return_value=True,
            ) as message_mock,
        ):
            handled = await central._handle_filesaya_command(
                "/unduh abc123", self.db, user,
                update.telegram_user_id, update,
            )

        self.db.refresh(update)
        self.assertTrue(handled)
        self.assertEqual(update.status, "completed")
        self.assertIsNone(update.error_code)
        file_mock.assert_awaited_once_with(
            update.telegram_user_id, user.id, "abc123"
        )
        message_mock.assert_awaited_once()
        print("LULUS: unduh terkonfirmasi dicatat completed.")

    async def test_12_filesaya_download_rejected(self):
        user = self.create_user()
        update = self.create_filesaya_update(user)

        with (
            patch.object(
                central, "send_user_file",
                new_callable=AsyncMock, return_value=False,
            ) as file_mock,
            patch.object(
                central, "_send_message",
                new_callable=AsyncMock, return_value=True,
            ) as message_mock,
        ):
            handled = await central._handle_filesaya_command(
                "/unduh abc123", self.db, user,
                update.telegram_user_id, update,
            )

        self.db.refresh(update)
        self.assertTrue(handled)
        self.assertEqual(update.status, "failed")
        self.assertEqual(
            update.error_code, "telegram_file_delivery_failed"
        )
        file_mock.assert_awaited_once()
        message_mock.assert_awaited_once()
        print("LULUS: penolakan unduh dicatat failed, bukan sukses.")

    async def test_13_filesaya_download_uncertain_not_retried(self):
        user = self.create_user()
        update = self.create_filesaya_update(user)

        with (
            patch.object(
                central, "send_user_file",
                new_callable=AsyncMock, return_value=None,
            ) as file_mock,
            patch.object(
                central, "_send_message",
                new_callable=AsyncMock,
            ) as message_mock,
        ):
            handled = await central._handle_filesaya_command(
                "/unduh abc123", self.db, user,
                update.telegram_user_id, update,
            )

        self.db.refresh(update)
        self.assertTrue(handled)
        self.assertEqual(update.status, "needs_review")
        self.assertEqual(
            update.error_code, "telegram_file_delivery_uncertain"
        )
        self.assertIsNone(update.completed_at)
        file_mock.assert_awaited_once()
        message_mock.assert_not_awaited()
        print("LULUS: hasil unduh tidak pasti masuk needs_review tanpa kirim ulang.")

    async def test_14_filesaya_confirmation_uncertain_after_file_sent(self):
        user = self.create_user()
        update = self.create_filesaya_update(user)

        with (
            patch.object(
                central, "send_user_file",
                new_callable=AsyncMock, return_value=True,
            ) as file_mock,
            patch.object(
                central, "_send_message",
                new_callable=AsyncMock, return_value=None,
            ) as message_mock,
        ):
            handled = await central._handle_filesaya_command(
                "/unduh abc123", self.db, user,
                update.telegram_user_id, update,
            )

        self.db.refresh(update)
        self.assertTrue(handled)
        self.assertEqual(update.status, "needs_review")
        self.assertEqual(
            update.error_code, "telegram_file_confirmation_uncertain"
        )
        file_mock.assert_awaited_once()
        message_mock.assert_awaited_once()
        print("LULUS: konfirmasi tidak pasti setelah file terkirim masuk needs_review.")

    async def test_15_filesaya_image_preview_uncertain(self):
        user = self.create_user()
        update = self.create_filesaya_update(user)

        with (
            patch.object(
                central, "get_user_file_extension",
                return_value=".png",
            ),
            patch.object(
                central, "send_user_image_preview",
                new_callable=AsyncMock, return_value=None,
            ) as image_mock,
            patch.object(
                central, "_send_message",
                new_callable=AsyncMock,
            ) as message_mock,
        ):
            handled = await central._handle_filesaya_command(
                "/baca abc123", self.db, user,
                update.telegram_user_id, update,
            )

        self.db.refresh(update)
        self.assertTrue(handled)
        self.assertEqual(update.status, "needs_review")
        self.assertEqual(
            update.error_code, "telegram_file_delivery_uncertain"
        )
        image_mock.assert_awaited_once_with(
            update.telegram_user_id, user.id, "abc123"
        )
        message_mock.assert_not_awaited()
        print("LULUS: preview gambar tidak pasti masuk needs_review.")


    def create_active_link(self, user, tg_id, conversation_id=None):
        link = TelegramCentralLink(
            user_id=user.id,
            telegram_user_id=tg_id,
            telegram_username="pengguna_tes",
            conversation_id=conversation_id,
            linked_at=datetime.utcnow(),
            is_active=True,
        )
        self.db.add(link)
        self.db.commit()
        self.db.refresh(link)
        return link

    def make_callback(self, data, tg_id, chat_type="private", cb_id=None):
        return {
            "id": cb_id or f"cb-{uuid.uuid4().hex[:12]}",
            "from": {"id": tg_id, "is_bot": False, "first_name": "T"},
            "message": {
                "message_id": 55,
                "chat": {"id": tg_id, "type": chat_type},
            },
            "data": data,
        }

    async def test_16_filesaya_delete_all_requires_single_use_user_bound_nonce(self):
        from app.models.telegram_action_nonce import TelegramActionNonce
        from app.services import telegram_workspace_service as ws

        user = self.create_user()
        other = self.create_user()
        self.create_active_link(user, 910001)
        self.create_active_link(other, 910002)

        with (
            patch.object(
                central, "_send_raw_telegram_method",
                new_callable=AsyncMock, return_value={"ok": True},
            ),
            patch.object(
                ws, "delete_all_user_files",
                return_value={
                    "deleted_files": 1,
                    "deleted_components": 1,
                    "freed_bytes": 10,
                    "cleared_rag": 0,
                    "failed_files": 0,
                },
            ) as delete_mock,
            patch.object(ws, "_storage_footer", return_value=""),
        ):
            legacy = await central._handle_filesaya_callback(
                self.make_callback("fdelall:confirm", 910001), self.db
            )
            self.assertTrue(legacy.get("invalid_nonce"))
            delete_mock.assert_not_called()

            nonce = central._issue_action_nonce(self.db, "fdelall", user.id)
            self.assertFalse(
                central._consume_action_nonce(self.db, nonce, "fdelall", other.id),
                "nonce tidak boleh dipakai user lain",
            )
            self.assertFalse(
                central._consume_action_nonce(self.db, nonce, "cdedup", user.id),
                "nonce tidak boleh dipakai aksi lain",
            )

            ok_res = await central._handle_filesaya_callback(
                self.make_callback(f"fdelall:confirm:{nonce}", 910001), self.db
            )
            self.assertTrue(ok_res.get("deleted_all"))
            delete_mock.assert_called_once_with(user.id)

            replay = await central._handle_filesaya_callback(
                self.make_callback(f"fdelall:confirm:{nonce}", 910001), self.db
            )
            self.assertTrue(replay.get("invalid_nonce"))
            delete_mock.assert_called_once()

            expired_nonce = central._issue_action_nonce(self.db, "fdelall", user.id)
            row = (
                self.db.query(TelegramActionNonce)
                .filter(TelegramActionNonce.nonce == expired_nonce)
                .one()
            )
            row.expires_at = datetime.utcnow() - timedelta(seconds=1)
            self.db.commit()
            expired_res = await central._handle_filesaya_callback(
                self.make_callback(f"fdelall:confirm:{expired_nonce}", 910001), self.db
            )
            self.assertTrue(expired_res.get("invalid_nonce"))
            delete_mock.assert_called_once()
        print("LULUS: hapus semua file butuh nonce sekali pakai, terikat user & aksi, dan TTL")

    async def test_17_conversation_cdedup_requires_confirmation_nonce(self):
        from app.models.telegram_action_nonce import TelegramActionNonce
        from app.services import multimodal_sync_service as mms

        user = self.create_user()
        conv_active = self.create_conversation(user)
        conv_active.title = "Sesi Duplikat"
        self.db.commit()
        conv_dup = self.create_conversation(user)
        conv_dup.title = "Sesi Duplikat"
        self.db.commit()
        conv_dup_id = conv_dup.id
        self.create_active_link(user, 910003, conversation_id=conv_active.id)

        with (
            patch.object(
                central, "_send_raw_telegram_method",
                new_callable=AsyncMock, return_value={"ok": True},
            ) as send_mock,
            patch.object(
                mms, "build_unified_conversations_payload",
                return_value=("history", {"inline_keyboard": []}),
            ),
        ):
            prompt = await central._handle_conversation_callback(
                self.make_callback("cdedup", 910003), self.db
            )
            self.assertEqual(prompt.get("dedup_confirm_sent"), 1)
            self.assertIsNotNone(self.db.get(Conversation, conv_dup_id))
            texts = " ".join(str(call.args[1].get("text") or "") for call in send_mock.await_args_list)
            self.assertNotIn("🧹", texts, "klik awal tidak boleh langsung menghapus")

            nonce_row = (
                self.db.query(TelegramActionNonce)
                .filter_by(action="cdedup", user_id=user.id)
                .one()
            )
            confirmed = await central._handle_conversation_callback(
                self.make_callback(f"cdedup:confirm:{nonce_row.nonce}", 910003), self.db
            )
            self.assertEqual(confirmed.get("dedup_removed"), 1)
            self.assertIsNone(self.db.get(Conversation, conv_dup_id))
            self.assertIsNotNone(self.db.get(Conversation, conv_active.id))

            replay = await central._handle_conversation_callback(
                self.make_callback(f"cdedup:confirm:{nonce_row.nonce}", 910003), self.db
            )
            self.assertTrue(replay.get("invalid_nonce"))
        print("LULUS: pembersihan sesi duplikat wajib konfirmasi nonce sekali pakai")

    async def test_18_wcmd_callback_prefix_reaches_dispatcher(self):
        user = self.create_user()
        self.create_active_link(user, 910004)
        with (
            patch.object(
                central, "_send_raw_telegram_method",
                new_callable=AsyncMock, return_value={"ok": True},
            ),
            patch.object(
                central, "_try_dispatch_webchat_command_for_telegram",
                new_callable=AsyncMock, return_value=True,
            ) as dispatch_mock,
        ):
            ok_res = await central._handle_filesaya_callback(
                self.make_callback("wcmd:/menu", 910004), self.db
            )
            self.assertEqual(ok_res.get("wcmd"), "/menu")
            dispatch_mock.assert_awaited_once()

            bad_res = await central._handle_filesaya_callback(
                self.make_callback("wcmd:bukanperintah", 910004), self.db
            )
            self.assertTrue(bad_res.get("ignored"))
            dispatch_mock.assert_awaited_once()
        print("LULUS: callback wcmd: kini mencapai dispatcher dan menolak non-perintah")

    async def test_19_pmenu_callback_requires_private_chat_owner(self):
        user = self.create_user()
        self.create_active_link(user, 910005)
        with patch.object(
            central, "_send_raw_telegram_method",
            new_callable=AsyncMock, return_value={"ok": True},
        ) as send_mock:
            res_group = await central._handle_automation_callback(
                self.make_callback("pmenu:prof", 910005, chat_type="group"),
                self.db,
            )
            self.assertTrue(res_group.get("ignored"))
            forged = self.make_callback("pmenu:prof", 910005)
            forged["from"]["id"] = 910006
            res_forged = await central._handle_automation_callback(forged, self.db)
            self.assertTrue(res_forged.get("ignored"))
            methods = [call.args[0] for call in send_mock.await_args_list]
            self.assertNotIn("editMessageText", methods)
        print("LULUS: callback pmenu: hanya chat pribadi milik akun terhubung")

    async def test_20_central_webhook_callback_dedup(self):
        user = self.create_user()
        self.create_conversation(user)
        self.create_active_link(user, 910007)
        update_id = uuid.uuid4().int % 10**12
        payload = {
            "update_id": update_id,
            "callback_query": self.make_callback("cnoop", 910007),
        }
        with (
            patch.object(central, "OMAI_TELEGRAM_WEBHOOK_SECRET", "secret-tes"),
            patch.object(
                central, "_send_raw_telegram_method",
                new_callable=AsyncMock, return_value={"ok": True},
            ),
        ):
            first = await central.central_telegram_webhook(
                make_request(payload), "secret-tes", self.db
            )
            second = await central.central_telegram_webhook(
                make_request(payload), "secret-tes", self.db
            )
        self.assertTrue(first.get("noop"))
        self.assertTrue(second.get("duplicate"))
        row = (
            self.db.query(TelegramCentralUpdate)
            .filter_by(update_id=update_id)
            .one()
        )
        self.assertEqual(row.status, "completed")
        print("LULUS: callback pusat dideduplikasi lewat update_id dan ditandai completed")

    async def test_21_qa_state_lock_atomic_and_concurrent(self):
        import threading

        with patch.object(central, "SessionLocal", Session):
            def worker():
                for _ in range(40):
                    def mutate(st):
                        st["counter"] = int(st.get("counter", 0)) + 1
                    central._qa_mutate_state(mutate)

            threads = [threading.Thread(target=worker) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            check = Session()
            try:
                row = check.get(TelegramQaState, central._QA_STATE_ROW_ID)
                data = json.loads(row.state_json)
            finally:
                check.close()
            self.assertEqual(data.get("counter"), 240)
        print("LULUS: state QA aman dari race dan tersimpan atomik di database")

    async def test_22_automation_and_qa_webhook_separation_auth_dedup(self):
        from urllib.error import URLError

        real_qa_bot_api_json = central._qa_bot_api_json
        env_patch = {
            "AUTOMATION_TELEGRAM_WEBHOOK_SECRET": "auto-secret",
            "QA_TELEGRAM_WEBHOOK_SECRET": "qa-secret",
            "AUTOMATION_TELEGRAM_BOT_TOKEN": "auto-token",
            "AUTOMATION_TELEGRAM_ADMIN_CHAT_ID": "555",
            "QA_TELEGRAM_BOT_TOKEN": "qa-token",
            "QA_TELEGRAM_ADMIN_CHAT_ID": "777",
        }
        with (
            patch.dict(os.environ, env_patch, clear=False),
            patch.object(central, "SessionLocal", Session),
            patch.object(
                central, "_qa_bot_api_json",
                Mock(return_value={"ok": True}),
            ) as qa_api_mock,
            patch.object(
                central, "_send_raw_telegram_method",
                new_callable=AsyncMock, return_value={"ok": True},
            ) as raw_send_mock,
        ):
            def auto_payload(update_id, callback):
                return {"update_id": update_id, "callback_query": callback}

            cb_admin = self.make_callback("auto_adm:approve:AUTO-123456", 555, cb_id="cb-auto-1")
            with self.assertRaises(HTTPException) as err:
                await central.automation_admin_telegram_webhook(
                    make_request(auto_payload(1001, cb_admin)),
                    "qa-secret",
                    self.db,
                )
            self.assertEqual(err.exception.status_code, 401)

            cb_unauth = self.make_callback("auto_adm:approve:AUTO-123456", 999, cb_id="cb-auto-2")
            unauth_res = await central.automation_admin_telegram_webhook(
                make_request(auto_payload(1002, cb_unauth)),
                "auto-secret",
                self.db,
            )
            self.assertTrue(unauth_res.get("ignored"))

            central._auto_prop_save_ticket(
                "AUTO-123456",
                {
                    "ticket_id": "AUTO-123456",
                    "user_id": "u-test",
                    "user_chat_id": 910100,
                    "user_label": "Pengguna Tes",
                    "spec_text": "Webhook RSS -> AI -> Telegram",
                    "reservation_id": "",
                    "token_fee": 1000,
                    "status": "PENDING_REVIEW",
                },
            )
            with patch.object(
                central, "_run_automation_ticket_approval",
                new_callable=AsyncMock,
            ) as bg_mock:
                approve_res = await central.automation_admin_telegram_webhook(
                    make_request(auto_payload(1003, cb_admin)),
                    "auto-secret",
                    self.db,
                )
                self.assertTrue(approve_res.get("approval_queued"))
                await asyncio.sleep(0)
                self.assertEqual(
                    central._auto_prop_get_ticket("AUTO-123456").get("status"),
                    "PROCESSING_APPROVAL",
                )
                bg_mock.assert_awaited_once_with(
                    "AUTO-123456", "555", 55, "auto-token"
                )

                repeat = await central.automation_admin_telegram_webhook(
                    make_request(auto_payload(1004, cb_admin)),
                    "auto-secret",
                    self.db,
                )
                self.assertTrue(repeat.get("already_processed"))
                await asyncio.sleep(0)
                bg_mock.assert_awaited_once()

            central._auto_prop_save_ticket(
                "AUTO-654321",
                {
                    "ticket_id": "AUTO-654321",
                    "user_id": "u-test",
                    "user_chat_id": 910101,
                    "user_label": "Pengguna Tes",
                    "spec_text": "Workflow ditolak",
                    "reservation_id": "",
                    "token_fee": 1000,
                    "status": "PENDING_REVIEW",
                },
            )
            cb_reject = self.make_callback("auto_adm:reject:AUTO-654321", 555, cb_id="cb-auto-3")
            reject_res = await central.automation_admin_telegram_webhook(
                make_request(auto_payload(1005, cb_reject)),
                "auto-secret",
                self.db,
            )
            self.assertTrue(reject_res.get("rejected"))
            self.assertEqual(
                central._auto_prop_get_ticket("AUTO-654321").get("status"),
                "REJECTED",
            )

            start_payload = {
                "update_id": 1006,
                "message": {
                    "message_id": 9,
                    "from": {"id": 555, "is_bot": False},
                    "chat": {"id": 555, "type": "private"},
                    "text": "/start",
                },
            }
            await central.automation_admin_telegram_webhook(
                make_request(start_payload), "auto-secret", self.db
            )
            call_count = qa_api_mock.call_count
            dup_start = await central.automation_admin_telegram_webhook(
                make_request(start_payload), "auto-secret", self.db
            )
            self.assertTrue(dup_start.get("duplicate"))
            self.assertEqual(qa_api_mock.call_count, call_count)

            # QA secret terpisah dari automation
            raw_send_mock.reset_mock()
            qa_api_mock.reset_mock()
            with self.assertRaises(HTTPException) as qa_err:
                await central.qa_admin_telegram_webhook(
                    make_request({"update_id": 1100}), "auto-secret", self.db
                )
            self.assertEqual(qa_err.exception.status_code, 403)

            cb_qa_unauth = self.make_callback("qa_admin:reply:910200", 888, chat_type="group")
            qa_unauth = await central.qa_admin_telegram_webhook(
                make_request({"update_id": 1101, "callback_query": cb_qa_unauth}),
                "qa-secret",
                self.db,
            )
            self.assertTrue(qa_unauth.get("ignored"))

            msg_unauth_payload = {
                "update_id": 1102,
                "message": {
                    "message_id": 10,
                    "from": {"id": 888, "is_bot": False},
                    "chat": {"id": 888, "type": "private"},
                    "text": "Halo",
                },
            }
            msg_unauth = await central.qa_admin_telegram_webhook(
                make_request(msg_unauth_payload), "qa-secret", self.db
            )
            self.assertTrue(msg_unauth.get("ignored"))
            raw_send_mock.assert_not_awaited()

            cb_qa_reply = self.make_callback("qa_admin:reply:910200", 777, cb_id="cb-qa-1")
            reply_cb_payload = {"update_id": 1103, "callback_query": cb_qa_reply}
            qa_reply_ok = await central.qa_admin_telegram_webhook(
                make_request(reply_cb_payload), "qa-secret", self.db
            )
            self.assertTrue(qa_reply_ok.get("ok"))
            self.assertEqual(central._qa_pop_admin_reply_target("777"), 910200)
            qa_reply_dup = await central.qa_admin_telegram_webhook(
                make_request(reply_cb_payload), "qa-secret", self.db
            )
            self.assertTrue(qa_reply_dup.get("duplicate"))
            self.assertIsNone(central._qa_pop_admin_reply_target("777"))

            central._qa_set_admin_reply_target("777", 910201)
            admin_msg_payload = {
                "update_id": 1104,
                "message": {
                    "message_id": 11,
                    "from": {"id": 777, "is_bot": False},
                    "chat": {"id": 777, "type": "private"},
                    "text": "Balasan admin",
                },
            }
            await central.qa_admin_telegram_webhook(
                make_request(admin_msg_payload), "qa-secret", self.db
            )
            sent_payloads = [c.args[1] for c in raw_send_mock.await_args_list]
            self.assertTrue(
                any(p.get("chat_id") == 910201 for p in sent_payloads),
                sent_payloads,
            )
            raw_count = raw_send_mock.await_count
            dup_reply_msg = await central.qa_admin_telegram_webhook(
                make_request(admin_msg_payload), "qa-secret", self.db
            )
            self.assertTrue(dup_reply_msg.get("duplicate"))
            self.assertEqual(raw_send_mock.await_count, raw_count)

            with patch(
                "urllib.request.urlopen",
                side_effect=URLError(
                    "boom https://api.telegram.org/bot123:SUPERSECRET/sendMessage"
                ),
            ):
                with self.assertRaises(RuntimeError) as runtime_err:
                    real_qa_bot_api_json("123:SUPERSECRET", "sendMessage", {})
            self.assertNotIn("SUPERSECRET", str(runtime_err.exception))
            self.assertIn("sendMessage", str(runtime_err.exception))
        print("LULUS: webhook automation & QA terpisah, terotorisasi, berdedup, dan error tersanitasi")

    async def test_23_callback_proposal_unknown_action_and_qa_support_auth(self):
        with (
            patch.object(central, "SessionLocal", Session),
            patch.object(
                central, "_send_raw_telegram_method",
                new_callable=AsyncMock, return_value={"ok": True},
            ),
            patch.object(
                central, "_send_message",
                new_callable=AsyncMock, return_value=True,
            ),
        ):
            user = self.create_user()
            self.create_active_link(user, 910006)
            central._auto_prop_save_draft(
                "DRAFT9999",
                {"user_chat_id": 910006, "refined_prompt": "Workflow uji"},
            )
            bad_action = await central._handle_automation_proposal_callback(
                self.make_callback("aprop:rusak:DRAFT9999", 910006),
                self.db,
            )
            self.assertTrue(bad_action.get("ignored"))
            state = central._qa_load_state()
            self.assertIn("DRAFT9999", state.get("auto_proposal_drafts") or {})

            unlinked = await central._handle_automation_proposal_callback(
                self.make_callback("aprop:cancel:DRAFT9999", 910099),
                self.db,
            )
            self.assertTrue(unlinked.get("unlinked"))
            state = central._qa_load_state()
            self.assertIn("DRAFT9999", state.get("auto_proposal_drafts") or {})

            unlinked_qa = await central._handle_qa_support_callback(
                self.make_callback("qa_support:start", 910099),
                self.db,
            )
            self.assertTrue(unlinked_qa.get("unlinked"))

            linked_qa = await central._handle_qa_support_callback(
                self.make_callback("qa_support:start", 910006),
                self.db,
            )
            self.assertEqual(linked_qa.get("qa_support"), "started")
            self.assertTrue(central._qa_is_pending(910006))
        print("LULUS: aksi proposal tak dikenal tidak menghapus draf & callback QA wajib akun aktif")


if __name__ == "__main__":
    unittest.main(verbosity=2)

