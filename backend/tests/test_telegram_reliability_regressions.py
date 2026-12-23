"""Regresi reliabilitas bot Telegram: rate limit, monitor, antrean persisten,
sanitasi error menu, batas media, dan pembersihan state QA.

Tidak memakai database produksi, Telegram API, atau AI provider.
"""

import asyncio
import json
import os
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.main  # noqa: F401 - mendaftarkan seluruh model
from app.models.database import Base
from app.models.conversation import Conversation, Message
from app.models.telegram_account import TelegramAccount
from app.models.telegram_central_link import TelegramCentralLink
from app.models.telegram_central_update import TelegramCentralUpdate
from app.models.telegram_followup_job import TelegramFollowupJob
from app.models.telegram_update import TelegramUpdate
from app.models.user import User
from app.api import routes_telegram_central as central
from app.services.multimodal_sync_service import detect_conversation_source
from app.services import telegram_menu_sync as menu_sync
from app.services import telegram_monitor_service as monitor
from app.services import telegram_workspace_service as workspace

_TEST_DIR = Path(tempfile.mkdtemp(prefix="omai-telegram-reliability-test-"))
engine = create_engine(
    f"sqlite:///{_TEST_DIR / 'reliability.db'}",
    connect_args={"check_same_thread": False},
)
Session = sessionmaker(bind=engine, autoflush=False)


class TelegramReliabilityRegressionTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        Base.metadata.create_all(bind=engine)

    @classmethod
    def tearDownClass(cls):
        engine.dispose()

    def setUp(self):
        self.db = Session()

    def tearDown(self):
        try:
            self.db.query(TelegramFollowupJob).delete(synchronize_session=False)
            self.db.commit()
        except Exception:
            self.db.rollback()
        self.db.close()

    def _user(self):
        user = User(
            id=str(uuid.uuid4()),
            email=f"{uuid.uuid4()}@example.invalid",
            password_hash="test-only",
            full_name="Pengguna Regresi",
            role="user",
            is_active=True,
            status="active",
        )
        self.db.add(user)
        self.db.commit()
        return user

    async def test_detect_conversation_source_uses_assistant_message_relation(self):
        user = self._user()
        conv_tg = Conversation(
            id=str(uuid.uuid4()),
            user_id=user.id,
            title="Telegram",
        )
        conv_web = Conversation(
            id=str(uuid.uuid4()),
            user_id=user.id,
            title="Web",
        )
        self.db.add_all([conv_tg, conv_web])
        self.db.flush()
        assistant = Message(
            id=str(uuid.uuid4()),
            conversation_id=conv_tg.id,
            role="assistant",
            content="Halo",
        )
        self.db.add(assistant)
        self.db.flush()
        self.db.add(
            TelegramCentralUpdate(
                update_id=uuid.uuid4().int % 10**12,
                telegram_user_id=123456,
                telegram_message_id=9876,
                user_id=user.id,
                assistant_message_id=assistant.id,
                status="completed",
            )
        )
        self.db.commit()

        self.assertEqual(
            detect_conversation_source(self.db, conv_tg.id),
            "telegram",
        )
        self.assertEqual(
            detect_conversation_source(self.db, conv_web.id),
            "web",
        )

    async def test_qa_state_prunes_ttl_caps_and_rate_limits(self):
        from app.models.database import SessionLocal as AppSessionLocal
        from app.models.telegram_qa_state import TelegramQaState

        def _clear_db_state():
            db = AppSessionLocal()
            try:
                db.query(TelegramQaState).delete()
                db.commit()
            finally:
                db.close()

        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "qa_state.json"
            _clear_db_state()
            try:
                with patch.object(central, "_QA_STATE_PATH", state_path):
                    central._qa_set_user_meta(101, "Budi")
                    db = AppSessionLocal()
                    try:
                        row = db.get(TelegramQaState, central._QA_STATE_ROW_ID)
                        self.assertIsNotNone(row)
                        state = json.loads(row.state_json)
                    finally:
                        db.close()
                    self.assertEqual(state["user_names"]["101"]["name"], "Budi")
                    self.assertIsInstance(state["user_names"]["101"]["ts"], int)
                    self.assertEqual(central._qa_get_user_name(101), "Budi")

                    _clear_db_state()
                    state_path.write_text(
                        json.dumps({"user_names": {"202": "Legacy"}}),
                        "utf-8",
                    )
                    self.assertEqual(central._qa_get_user_name(202), "Legacy")
                    central._qa_set_user_meta(203, "Baru")
                    db = AppSessionLocal()
                    try:
                        row = db.get(TelegramQaState, central._QA_STATE_ROW_ID)
                        migrated = json.loads(row.state_json)
                    finally:
                        db.close()
                    self.assertEqual(migrated["user_names"]["202"]["name"], "Legacy")
                    self.assertEqual(migrated["user_names"]["203"]["name"], "Baru")

                    for _ in range(central._QA_RATE_MAX_FORWARDS):
                        self.assertFalse(central._qa_forward_rate_limited(303))
                    self.assertTrue(central._qa_forward_rate_limited(303))
            finally:
                _clear_db_state()

        now = 10_000_000
        stale_state = {
            "pending_users": {"1": 1, "2": now},
            "auto_proposal_pending": {"1": 1},
            "admin_reply_targets": {"1": {"user_chat_id": 2, "ts": 1}},
            "user_names": {
                "1": {"name": "Lama", "ts": 1},
                "2": {"name": "Baru", "ts": now},
                "3": "Legacy",
            },
            "auto_proposal_drafts": {
                "1": {"status": "draft", "_ts": 1},
                "2": {"status": "draft", "_ts": now},
            },
            "auto_proposals": {
                "1": {"status": "APPROVED", "_ts": 1},
                "2": {"status": "PENDING_REVIEW", "_ts": now},
            },
            "qa_forward_rate": {"1": [1], "2": [now]},
        }
        central._qa_prune_state_unlocked(stale_state, now_ts=now)
        self.assertEqual(list(stale_state["pending_users"].keys()), ["2"])
        self.assertEqual(stale_state["auto_proposal_pending"], {})
        self.assertEqual(stale_state["admin_reply_targets"], {})
        self.assertEqual(
            set(stale_state["user_names"].keys()),
            {"2", "3"},
        )
        self.assertEqual(stale_state["user_names"]["3"]["name"], "Legacy")
        self.assertEqual(list(stale_state["auto_proposal_drafts"].keys()), ["2"])
        self.assertEqual(list(stale_state["auto_proposals"].keys()), ["2"])
        self.assertEqual(list(stale_state["qa_forward_rate"].keys()), ["2"])

        capped = {
            "user_names": {
                f"u{i}": {"name": f"U{i}", "ts": now}
                for i in range(central._QA_MAX_USERS + 5)
            }
        }
        central._qa_prune_state_unlocked(capped, now_ts=now)
        self.assertEqual(
            len(capped["user_names"]),
            central._QA_MAX_USERS,
        )

    async def test_menu_sync_sanitizes_bot_token_in_errors(self):
        secret = "SUPER-SECRET-BOT-TOKEN"
        with patch(
            "urllib.request.urlopen",
            side_effect=RuntimeError(
                f"https://api.telegram.org/bot{secret}/setMyCommands gagal"
            ),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                menu_sync._tg_post(secret, "setMyCommands", {})
            self.assertNotIn(secret, str(ctx.exception))

        with (
            patch.dict(
                os.environ,
                {
                    "OMAI_TELEGRAM_BOT_TOKEN": secret,
                    "TOPUP_TELEGRAM_BOT_TOKEN": "",
                    "NOTIF_TELEGRAM_BOT_TOKEN": "",
                },
                clear=False,
            ),
            patch(
                "urllib.request.urlopen",
                side_effect=RuntimeError(f"bot{secret}"),
            ),
            patch.object(menu_sync, "SessionLocal", Session),
        ):
            summary = menu_sync.sync_telegram_bot_menus()
        self.assertNotIn(secret, json.dumps(summary))

    async def test_menu_sync_aligns_all_admin_bots_and_scopes(self):
        tokens = {
            "OMAI_TELEGRAM_BOT_TOKEN": "user-token",
            "TOPUP_TELEGRAM_BOT_TOKEN": "pay-token",
            "NOTIF_TELEGRAM_BOT_TOKEN": "notif-token",
            "OMAI_ADMIN_TELEGRAM_BOT_TOKEN": "panel-token",
            "QA_TELEGRAM_BOT_TOKEN": "qa-token",
            "AUTOMATION_TELEGRAM_BOT_TOKEN": "auto-token",
            "ADMIN_APPROVAL_BOT_TOKEN": "",
            "TOPUP_TELEGRAM_ADMIN_CHAT_ID": "101,102",
            "NOTIF_TELEGRAM_ADMIN_CHAT_ID": "201",
            "OMAI_ADMIN_TELEGRAM_CHAT_IDS": "301",
            "QA_TELEGRAM_ADMIN_CHAT_ID": "401",
            "AUTOMATION_TELEGRAM_ADMIN_CHAT_ID": "501",
            "ADMIN_APPROVAL_CHAT_ID": "",
        }
        calls = []

        def fake_post(token, method, payload):
            calls.append((token, method, payload))
            return {"ok": True}

        class _EmptyQuery:
            def join(self, *args, **kwargs):
                return self

            def filter(self, *args, **kwargs):
                return self

            def all(self):
                return []

        class _EmptySession:
            def query(self, *args, **kwargs):
                return _EmptyQuery()

            def close(self):
                pass

        with (
            patch.dict(os.environ, tokens, clear=False),
            patch.object(menu_sync, "_tg_post", side_effect=fake_post),
            patch.object(menu_sync, "SessionLocal", _EmptySession),
        ):
            summary = menu_sync.sync_telegram_bot_menus()

        for key in (
            "user_bot",
            "admin_bot",
            "notif_bot",
            "admin_panel_bot",
            "qa_bot",
            "automation_bot",
        ):
            self.assertEqual(summary[key], "updated", key)
        self.assertEqual(summary["admin_chats"], 0)

        by_token = {}
        for token, method, payload in calls:
            self.assertEqual(method, "setMyCommands")
            by_token.setdefault(token, []).append(payload)

        def names(payload):
            return [item["command"] for item in payload["commands"]]

        def scope_type(payload):
            return (payload.get("scope") or {}).get("type", "default")

        user_payloads = by_token["user-token"]
        self.assertEqual(
            {scope_type(p) for p in user_payloads},
            {"default", "all_private_chats"},
        )
        for payload in user_payloads:
            self.assertEqual(
                names(payload),
                [c["command"] for c in menu_sync.USER_BOT_COMMANDS],
            )

        expected_bots = {
            "pay-token": (
                ["start", "autoverify", "verify", "pending", "rekap"],
                {101, 102},
            ),
            "notif-token": (
                [
                    "start",
                    "help",
                    "topup_pending",
                    "lowbalance",
                    "syshealth",
                    "digest",
                    "notif_status",
                    "notif_toggle",
                    "notify",
                    "legacy_pending",
                ],
                {201},
            ),
            "panel-token": (
                [
                    "start",
                    "help",
                    "stats",
                    "health",
                    "users_tg",
                    "cek_user",
                    "topup",
                    "set_paket",
                    "expiring",
                    "broadcast",
                    "dm",
                ],
                {301},
            ),
            "qa-token": (["start"], {401}),
            "auto-token": (["start"], {501}),
        }
        stale_commands = {"models", "topqueries", "setquota", "model", "template"}
        for token, (expected_names, expected_chat_ids) in expected_bots.items():
            payloads = by_token[token]
            self.assertTrue(payloads, token)
            self.assertEqual(
                {scope_type(p) for p in payloads},
                {"default", "all_private_chats", "chat"},
                token,
            )
            for payload in payloads:
                self.assertEqual(names(payload), expected_names, token)
                self.assertFalse(stale_commands.intersection(names(payload)))
            chat_ids = {
                payload["scope"]["chat_id"]
                for payload in payloads
                if scope_type(payload) == "chat"
            }
            self.assertEqual(chat_ids, expected_chat_ids, token)

    async def test_lifespan_runs_scheduler_and_menu_sync(self):
        calls = []

        def fake_scheduler():
            calls.append("scheduler")

        def fake_sync():
            calls.append("menu")
            return {"user_bot": "updated"}

        with (
            patch(
                "app.services.automation_scheduler.ensure_automation_scheduler_started",
                side_effect=fake_scheduler,
            ),
            patch(
                "app.services.telegram_menu_sync.sync_telegram_bot_menus",
                side_effect=fake_sync,
            ),
        ):
            async with app.main.lifespan(app.main.app):
                pass
        self.assertEqual(calls, ["scheduler", "menu"])

    async def test_scheduler_loop_purges_expired_reservations(self):
        from app.services import automation_scheduler as scheduler

        scheduler._LAST_TOKEN_PURGE_AT = None

        class _DummyDb:
            def close(self):
                pass

        purge_calls = []

        async def stop_after_tick(_seconds):
            raise asyncio.CancelledError

        with (
            patch.object(scheduler, "_load_schedules", return_value={}),
            patch.object(scheduler, "SessionLocal", return_value=_DummyDb()),
            patch.object(
                scheduler,
                "purge_expired_token_reservations",
                side_effect=lambda db: purge_calls.append(db) or 0,
            ),
            patch.object(scheduler.asyncio, "sleep", side_effect=stop_after_tick),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await scheduler._scheduler_loop()

        self.assertEqual(len(purge_calls), 1)
        self.assertIsNotNone(scheduler._LAST_TOKEN_PURGE_AT)
        scheduler._LAST_TOKEN_PURGE_AT = None

    async def test_workspace_rejects_oversize_and_closes_fd(self):
        handle, path = tempfile.mkstemp(dir=str(_TEST_DIR))
        os.write(handle, b"hello")
        os.close(handle)
        fd = os.open(path, os.O_RDONLY)
        with self.assertRaises(workspace.WorkspaceError):
            workspace._read_and_optimize_open_file(
                fd,
                "contoh.txt",
                "text/plain",
                declared_size=workspace.MAX_TELEGRAM_SEND_BYTES + 1,
            )
        with self.assertRaises(OSError):
            os.fstat(fd)

    async def test_followup_recovery_schedules_stale_jobs_and_dedups_callback(self):
        now = datetime.utcnow()
        stale_pending_id = str(uuid.uuid4())
        stale_processing_id = str(uuid.uuid4())
        fresh_id = str(uuid.uuid4())
        self.db.add_all(
            [
                TelegramFollowupJob(
                    id=stale_pending_id,
                    callback_id=f"cb-{uuid.uuid4()}",
                    user_id="u1",
                    chat_id="7001",
                    file_id="abcdef12",
                    option_index=1,
                    status="pending",
                    attempts=0,
                    payload_json="{}",
                    created_at=now - timedelta(minutes=10),
                    updated_at=now - timedelta(minutes=5),
                ),
                TelegramFollowupJob(
                    id=stale_processing_id,
                    callback_id=f"cb-{uuid.uuid4()}",
                    user_id="u1",
                    chat_id="7001",
                    file_id="abcdef12",
                    option_index=2,
                    status="processing",
                    attempts=1,
                    payload_json="{}",
                    created_at=now - timedelta(minutes=30),
                    updated_at=now - timedelta(minutes=15),
                ),
                TelegramFollowupJob(
                    id=fresh_id,
                    callback_id=f"cb-{uuid.uuid4()}",
                    user_id="u1",
                    chat_id="7001",
                    file_id="abcdef12",
                    option_index=3,
                    status="pending",
                    attempts=0,
                    payload_json="{}",
                    created_at=now - timedelta(minutes=1),
                    updated_at=now - timedelta(minutes=1),
                ),
            ]
        )
        self.db.commit()

        scheduled = []
        with (
            patch("app.models.database.SessionLocal", Session),
            patch.object(
                central,
                "_schedule_followup_job",
                side_effect=lambda job_id, **kwargs: scheduled.append(
                    (job_id, kwargs)
                ),
            ),
        ):
            count = await central._recover_stale_followup_jobs(now)

        self.assertEqual(count, 2)
        self.assertEqual(
            {job_id for job_id, _ in scheduled},
            {stale_pending_id, stale_processing_id},
        )
        self.assertTrue(all(kw.get("allow_stale") for _, kw in scheduled))

        duplicate_job = TelegramFollowupJob(
            id=str(uuid.uuid4()),
            callback_id="dup-callback-123",
            user_id="u1",
            chat_id="7001",
            file_id="abcdef12",
            option_index=1,
            status="pending",
            attempts=0,
            payload_json="{}",
        )
        self.db.add(duplicate_job)
        self.db.commit()

        callback_query = {
            "id": "dup-callback-123",
            "data": "fu:abcdef12:1",
            "from": {"id": 7001},
            "message": {
                "message_id": 55,
                "chat": {"id": 7001, "type": "private"},
            },
        }
        with patch.object(
            central,
            "_schedule_followup_job",
        ) as schedule_mock, patch.object(
            central,
            "_send_raw_telegram_method",
            new_callable=AsyncMock,
            return_value=True,
        ):
            result = await central._handle_file_followup_callback(
                callback_query,
                self.db,
            )
        self.assertTrue(result["duplicate_callback"])
        schedule_mock.assert_called_once_with(duplicate_job.id)

    async def test_followup_recovery_caps_attempts_and_applies_backoff(self):
        now = datetime.utcnow()
        exhausted_id = str(uuid.uuid4())
        backoff_id = str(uuid.uuid4())
        ready_id = str(uuid.uuid4())
        self.db.add_all(
            [
                TelegramFollowupJob(
                    id=exhausted_id,
                    callback_id=f"cb-{uuid.uuid4()}",
                    user_id="u1",
                    chat_id="7001",
                    file_id="abcdef12",
                    option_index=1,
                    status="pending",
                    attempts=central._FU_MAX_ATTEMPTS,
                    payload_json="{}",
                    created_at=now - timedelta(minutes=30),
                    updated_at=now - timedelta(minutes=20),
                ),
                TelegramFollowupJob(
                    id=backoff_id,
                    callback_id=f"cb-{uuid.uuid4()}",
                    user_id="u1",
                    chat_id="7001",
                    file_id="abcdef12",
                    option_index=2,
                    status="pending",
                    attempts=1,
                    payload_json="{}",
                    created_at=now - timedelta(minutes=10),
                    updated_at=now - timedelta(minutes=3),
                ),
                TelegramFollowupJob(
                    id=ready_id,
                    callback_id=f"cb-{uuid.uuid4()}",
                    user_id="u1",
                    chat_id="7001",
                    file_id="abcdef12",
                    option_index=3,
                    status="pending",
                    attempts=1,
                    payload_json="{}",
                    created_at=now - timedelta(minutes=10),
                    updated_at=now - timedelta(minutes=6),
                ),
            ]
        )
        self.db.commit()

        scheduled = []
        with (
            patch("app.models.database.SessionLocal", Session),
            patch.object(
                central,
                "_schedule_followup_job",
                side_effect=lambda job_id, **kwargs: scheduled.append(
                    (job_id, kwargs)
                ),
            ),
        ):
            count = await central._recover_stale_followup_jobs(now)

        self.assertEqual(count, 1)
        self.assertEqual([job_id for job_id, _ in scheduled], [ready_id])
        self.assertTrue(scheduled[0][1].get("allow_stale"))

        check = Session()
        try:
            exhausted = check.get(TelegramFollowupJob, exhausted_id)
            delayed = check.get(TelegramFollowupJob, backoff_id)
            self.assertEqual(exhausted.status, "failed")
            self.assertEqual(exhausted.error_code, "followup_max_attempts")
            self.assertEqual(delayed.status, "pending")
        finally:
            check.close()

    async def test_run_followup_job_refuses_attempts_beyond_cap(self):
        job_id = str(uuid.uuid4())
        self.db.add(
            TelegramFollowupJob(
                id=job_id,
                callback_id=f"cb-{uuid.uuid4()}",
                user_id="u1",
                chat_id="7001",
                file_id="abcdef12",
                option_index=1,
                status="pending",
                attempts=central._FU_MAX_ATTEMPTS,
                payload_json="{}",
            )
        )
        self.db.commit()

        with (
            patch("app.models.database.SessionLocal", Session),
            patch.object(
                central,
                "_run_sync_followup_job",
            ) as runner_mock,
        ):
            await central._run_followup_job(job_id)
        runner_mock.assert_not_called()

        check = Session()
        try:
            job = check.get(TelegramFollowupJob, job_id)
            self.assertEqual(job.status, "failed")
            self.assertEqual(job.error_code, "followup_max_attempts")
        finally:
            check.close()

    async def test_followup_callback_persists_bounded_job_payload(self):
        user = self._user()
        telegram_user_id = 880001 + (uuid.uuid4().int % 1000000)
        self.db.add(
            TelegramCentralLink(
                user_id=user.id,
                telegram_user_id=telegram_user_id,
                is_active=True,
            )
        )
        self.db.commit()

        callback_query = {
            "id": "new-callback-123456",
            "data": "fu:abcdef12:1",
            "from": {"id": telegram_user_id},
            "message": {
                "message_id": 77,
                "chat": {"id": telegram_user_id, "type": "private"},
            },
        }
        with (
            patch.object(
                central,
                "_schedule_followup_job",
            ) as schedule_mock,
            patch.object(
                central,
                "_send_raw_telegram_method",
                new_callable=AsyncMock,
                return_value=True,
            ),
            patch(
                "app.services.workspace_service.read_file",
                return_value={
                    "filename": "uji.pdf",
                    "extension": ".pdf",
                },
            ),
            patch(
                "app.services.file_followups.followup_items",
                return_value=["Ringkas Dokumen"],
            ),
            patch(
                "app.services.file_followups.map_option_to_instruction",
                return_value="Ringkas isi dokumen.",
            ),
        ):
            result = await central._handle_file_followup_callback(
                callback_query,
                self.db,
            )

        self.assertTrue(result["followup_queued"])
        job = (
            self.db.query(TelegramFollowupJob)
            .filter(TelegramFollowupJob.callback_id == "new-callback-123456")
            .first()
        )
        self.assertIsNotNone(job)
        self.assertEqual(job.status, "pending")
        payload = json.loads(job.payload_json)
        self.assertLessEqual(len(payload["res_ref"]), 100)
        self.assertTrue(payload["res_ref"].startswith("telegram-central:fu:"))
        schedule_mock.assert_called_once_with(job.id)

    async def test_monitor_retries_user_bot_and_closes_stale_processing(self):
        user = self._user()
        now = datetime.utcnow()
        account = TelegramAccount(
            id=str(uuid.uuid4()),
            user_id=user.id,
            bot_id=930001,
            bot_username="bot_monitor_regresi",
            bot_token_encrypted="encrypted-test-only",
            bot_token_hash=f"hash-{uuid.uuid4().hex}",
            webhook_secret=f"secret-{uuid.uuid4().hex}",
            telegram_owner_id=7002,
            status="active",
        )
        reply_pending = TelegramUpdate(
            id=str(uuid.uuid4()),
            account_id=account.id,
            update_id=111,
            assistant_message_id=str(uuid.uuid4()),
            status="reply_pending",
            created_at=now - timedelta(minutes=5),
            updated_at=now - timedelta(minutes=5),
        )
        stale_processing = TelegramUpdate(
            id=str(uuid.uuid4()),
            account_id=account.id,
            update_id=112,
            status="processing",
            created_at=now - timedelta(minutes=15),
            updated_at=now - timedelta(minutes=15),
        )
        self.db.add_all([account, reply_pending, stale_processing])
        self.db.commit()

        summary = {
            "user_retried_ok": 0,
            "user_retried_failed": 0,
            "user_auto_closed": 0,
        }
        async def fake_deliver(db, account, update, chat_id, token):
            update.status = "completed"
            update.error_code = None
            update.completed_at = now
            db.commit()
            return True

        deliver_mock = AsyncMock(side_effect=fake_deliver)
        with (
            patch.object(monitor, "SessionLocal", Session),
            patch(
                "app.api.routes_telegram._deliver_saved_telegram_reply",
                deliver_mock,
            ),
            patch(
                "app.api.routes_telegram.decrypt_bot_token",
                return_value="token",
            ),
        ):
            await monitor._run_per_account_update_monitor(summary, now)

        self.assertEqual(summary["user_retried_ok"], 1)
        self.assertEqual(summary["user_auto_closed"], 1)
        deliver_mock.assert_awaited_once()

        check = Session()
        try:
            rp = check.get(TelegramUpdate, reply_pending.id)
            sp = check.get(TelegramUpdate, stale_processing.id)
            self.assertEqual(rp.status, "completed")
            self.assertEqual(sp.status, "failed")
            self.assertEqual(sp.error_code, "auto_closed_stale_processing_user_bot")
        finally:
            check.close()


if __name__ == "__main__":
    unittest.main()
