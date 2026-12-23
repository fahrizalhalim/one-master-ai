import os
import tempfile
import uuid
import unittest
from unittest.mock import patch
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from fastapi.testclient import TestClient

# Database sementara: tidak menggunakan database production.
fd, db_path = tempfile.mkstemp(
    prefix="one_master_telegram_admin_",
    suffix=".db",
)
os.close(fd)
# DATABASE_URL dikelola oleh tests/conftest.py
from app.services.auth_service import hash_password
from app.models.telegram_central_update import TelegramCentralUpdate
from app.main import app
from app.api.dependencies import get_current_user
from app.models.database import Base, get_db
from app.models.user import User
from app.models.telegram_account import TelegramAccount

engine = create_engine(
    f"sqlite:///{db_path}",
    connect_args={"check_same_thread": False},
)
Session = sessionmaker(bind=engine, autoflush=False)

identity = {"user": None}


def override_current_user():
    return identity["user"]


def override_get_db():
    db = Session()
    try:
        yield db
    finally:
        db.close()

TEST_ADMIN_PASSWORD = "OMAI-Test-Admin-2026"
TEST_ADMIN_PASSWORD_HASH = hash_password(TEST_ADMIN_PASSWORD)


class TelegramAdminApprovalTests(unittest.TestCase):
    _admin_update_seq = 1000

    @classmethod
    def setUpClass(cls):
        cls.previous_dependency_overrides = (
            app.dependency_overrides.copy()
        )
        app.dependency_overrides[get_current_user] = override_current_user
        app.dependency_overrides[get_db] = override_get_db
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        app.dependency_overrides.clear()
        app.dependency_overrides.update(
            cls.previous_dependency_overrides
        )
        engine.dispose()
        Path(db_path).unlink(missing_ok=True)

    def setUp(self):
        Base.metadata.drop_all(bind=engine)
        Base.metadata.create_all(bind=engine)

        self.db = Session()

        self.admin = User(
            id=str(uuid.uuid4()),
            email=f"admin-{uuid.uuid4()}@example.invalid",
            password_hash=TEST_ADMIN_PASSWORD_HASH,
            full_name="Admin Tes",
            role="admin",
            status="active",
            is_active=True,
        )

        self.regular_user = User(
            id=str(uuid.uuid4()),
            email=f"user-{uuid.uuid4()}@example.invalid",
            password_hash="test-only",
            full_name="Pengguna Tes",
            role="user",
            status="active",
            is_active=True,
        )

        self.owner1 = User(
            id=str(uuid.uuid4()),
            email=f"owner1-{uuid.uuid4()}@example.invalid",
            password_hash="test-only",
            full_name="Pemilik Bot Satu",
            role="user",
            status="active",
            is_active=True,
        )

        self.owner2 = User(
            id=str(uuid.uuid4()),
            email=f"owner2-{uuid.uuid4()}@example.invalid",
            password_hash="test-only",
            full_name="Pemilik Bot Dua",
            role="user",
            status="active",
            is_active=True,
        )

        self.db.add_all([
            self.admin,
            self.regular_user,
            self.owner1,
            self.owner2,
        ])
        self.db.flush()

        self.account1 = self.make_account(self.owner1, 910001, "bot_tes_satu")
        self.account2 = self.make_account(self.owner2, 910002, "bot_tes_dua")

        self.db.add_all([self.account1, self.account2])
        self.db.commit()

        identity["user"] = self.admin

    def tearDown(self):
        self.db.close()

    def make_account(self, owner, bot_id, username):
        return TelegramAccount(
            id=str(uuid.uuid4()),
            user_id=owner.id,
            bot_id=bot_id,
            bot_username=username,
            bot_token_encrypted="test-encrypted-value",
            bot_token_hash=f"test-hash-{uuid.uuid4().hex}",
            webhook_secret=f"test-secret-{uuid.uuid4().hex}",
            status="pending",
        )

    def test_01_admin_can_list_pending_accounts_without_secrets(self):
        response = self.client.get("/api/v1/admin/telegram/pending")

        self.assertEqual(response.status_code, 200)
        data = response.json()

        self.assertEqual(len(data), 2)
        self.assertEqual(
            {item["bot_username"] for item in data},
            {"bot_tes_satu", "bot_tes_dua"},
        )

        for item in data:
            self.assertNotIn("bot_token_encrypted", item)
            self.assertNotIn("bot_token_hash", item)
            self.assertNotIn("webhook_secret", item)

        print("LULUS: admin melihat daftar pending tanpa membocorkan secret")

    def test_02_regular_user_is_forbidden(self):
        identity["user"] = self.regular_user

        response = self.client.get("/api/v1/admin/telegram/pending")

        self.assertEqual(response.status_code, 403)
        print("LULUS: pengguna biasa ditolak dengan HTTP 403")

    def test_03_admin_can_approve_and_cannot_repeat(self):
        url = f"/api/v1/admin/telegram/{self.account1.id}/decision"

        def fake_activate(db, account, approve_pending=False):
            self.assertTrue(approve_pending)
            account.status = "approved"
            db.commit()

        with patch(
            "app.api.routes_admin.activate_telegram_account",
            side_effect=fake_activate,
        ):
            response = self.client.post(
                url,
                json={"decision": "approve"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "approved")

        self.db.expire_all()
        saved = self.db.get(TelegramAccount, self.account1.id)
        self.assertEqual(saved.status, "approved")

        repeated = self.client.post(
            url,
            json={"decision": "approve"},
        )
        self.assertEqual(repeated.status_code, 409)

        print("LULUS: persetujuan tersimpan dan pemrosesan ulang ditolak")


    def test_04_admin_can_reject_account(self):
        url = f"/api/v1/admin/telegram/{self.account2.id}/decision"

        response = self.client.post(url, json={"decision": "reject"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "rejected")

        self.db.expire_all()
        saved = self.db.get(TelegramAccount, self.account2.id)
        self.assertEqual(saved.status, "rejected")

        print("LULUS: penolakan tersimpan di database")

    def test_05_unknown_account_returns_404(self):
        url = f"/api/v1/admin/telegram/{uuid.uuid4()}/decision"

        response = self.client.post(url, json={"decision": "approve"})

        self.assertEqual(response.status_code, 404)
        print("LULUS: ID koneksi yang tidak ada menghasilkan HTTP 404")

    def test_06_invalid_decision_returns_422(self):
        url = f"/api/v1/admin/telegram/{self.account1.id}/decision"

        response = self.client.post(url, json={"decision": "activate"})

        self.assertEqual(response.status_code, 422)
        print("LULUS: keputusan di luar approve/reject ditolak")


    def make_central_update(
        self,
        update_id,
        status="needs_review",
        error_code="telegram_delivery_uncertain",
    ):
        update = TelegramCentralUpdate(
            update_id=update_id,
            telegram_user_id=920001,
            telegram_message_id=930001,
            user_id=self.owner1.id,
            status=status,
            error_code=error_code,
        )
        self.db.add(update)
        self.db.commit()
        return update

    def test_07_admin_can_see_uncertain_delivery(self):
        self.make_central_update(940001)

        response = self.client.get(
            "/api/v1/admin/telegram-central/review"
        )

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["count"], 1)

        item = data["items"][0]
        self.assertEqual(item["update_id"], 940001)
        self.assertEqual(item["error_code"], "telegram_delivery_uncertain")
        self.assertEqual(item["status"], "needs_review")

    def test_08_regular_user_cannot_access_central_review(self):
        self.make_central_update(940002)
        identity["user"] = self.regular_user

        response = self.client.get(
            "/api/v1/admin/telegram-central/review"
        )

        self.assertEqual(response.status_code, 403)

    def test_09_uncertain_delivery_cannot_be_retried(self):
        from types import SimpleNamespace
        from app.api import routes_telegram_central

        self.make_central_update(940003)
        fake_connection = SimpleNamespace(info={})

        with patch.object(
            routes_telegram_central,
            "_acquire_delivery_lock",
            return_value=fake_connection,
        ), patch.object(
            routes_telegram_central,
            "_release_delivery_lock",
        ) as release_lock, patch.object(
            routes_telegram_central,
            "_deliver_saved_reply_locked",
        ) as deliver:
            response = self.client.post(
                "/api/v1/admin/telegram-central/940003/retry-delivery",
                json={"admin_password": TEST_ADMIN_PASSWORD},
            )

        self.assertEqual(response.status_code, 409)
        deliver.assert_not_called()
        release_lock.assert_called_once()


    def post_central_set_webhook(self, fake_api, base_url="https://onemaster.ai.id"):
        from app.api import routes_admin

        with patch.object(routes_admin, "OMAI_TELEGRAM_BOT_TOKEN", "test-central-token"), \
             patch.object(routes_admin, "OMAI_TELEGRAM_BOT_USERNAME", "OnMasterAI_Bot"), \
             patch.object(routes_admin, "OMAI_TELEGRAM_WEBHOOK_SECRET", "test-webhook-secret"), \
             patch.object(routes_admin, "TELEGRAM_WEBHOOK_BASE_URL", base_url), \
             patch.object(routes_admin, "telegram_api", side_effect=fake_api):
            return self.client.post(
                "/api/v1/admin/telegram-central/set-webhook",
                json={"admin_password": TEST_ADMIN_PASSWORD},
            )

    def test_10_central_webhook_can_be_set_and_verified(self):
        calls = []

        def fake_api(token, method, **kwargs):
            calls.append((method, kwargs))

            if method == "getMe":
                return {"username": "OnMasterAI_Bot"}

            if method == "getWebhookInfo":
                count = sum(1 for item in calls if item[0] == "getWebhookInfo")
                if count == 1:
                    return {"url": ""}
                return {
                    "url": "https://onemaster.ai.id/api/v1/telegram-central/webhook",
                    "pending_update_count": 0,
                    "allowed_updates": ["message"],
                }

            if method == "setWebhook":
                return True

            raise AssertionError(f"Metode Telegram tidak terduga: {method}")

        response = self.post_central_set_webhook(fake_api)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])

        set_calls = [item for item in calls if item[0] == "setWebhook"]
        self.assertEqual(len(set_calls), 1)

        kwargs = set_calls[0][1]
        self.assertEqual(
            kwargs["url"],
            "https://onemaster.ai.id/api/v1/telegram-central/webhook",
        )
        self.assertEqual(kwargs["secret_token"], "test-webhook-secret")
        self.assertEqual(kwargs["allowed_updates"], ["message"])
        self.assertFalse(kwargs["drop_pending_updates"])

        print("LULUS: webhook pusat dipasang dan diverifikasi melalui mock")

    def test_11_wrong_bot_identity_is_rejected(self):
        calls = []

        def fake_api(token, method, **kwargs):
            calls.append(method)
            if method == "getMe":
                return {"username": "BotLain"}
            raise AssertionError("Seharusnya tidak melanjutkan pemeriksaan webhook")

        response = self.post_central_set_webhook(fake_api)

        self.assertEqual(response.status_code, 409)
        self.assertNotIn("setWebhook", calls)

        print("LULUS: identitas bot yang salah ditolak")

    def test_12_existing_different_webhook_is_not_overwritten(self):
        calls = []

        def fake_api(token, method, **kwargs):
            calls.append(method)
            if method == "getMe":
                return {"username": "OnMasterAI_Bot"}
            if method == "getWebhookInfo":
                return {"url": "https://other.example/webhook"}
            raise AssertionError("Webhook berbeda tidak boleh ditimpa")

        response = self.post_central_set_webhook(fake_api)

        self.assertEqual(response.status_code, 409)
        self.assertNotIn("setWebhook", calls)

        print("LULUS: webhook lama dengan URL berbeda tidak ditimpa")

    def test_13_wrong_admin_password_is_rejected(self):
        from app.api import routes_admin

        with patch.object(routes_admin, "telegram_api") as telegram_mock:
            response = self.client.post(
                "/api/v1/admin/telegram-central/set-webhook",
                json={"admin_password": "password-salah"},
            )

        self.assertEqual(response.status_code, 401)
        telegram_mock.assert_not_called()

        print("LULUS: password Admin salah ditolak sebelum menghubungi Telegram")

    def test_14_unapproved_base_url_is_rejected(self):
        calls = []

        def fake_api(token, method, **kwargs):
            calls.append(method)
            raise AssertionError("Telegram tidak boleh dihubungi")

        response = self.post_central_set_webhook(
            fake_api,
            base_url="https://evil.example",
        )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(calls, [])

        print("LULUS: URL dasar di luar domain resmi ditolak")

    # --- Audit log & rate limit admin bot ---

    def test_15_admin_action_log_written_for_topup(self):
        from app.api.routes_telegram_admin_bot import _log_admin_action
        from app.models.admin_action_log import AdminActionLog

        _log_admin_action(
            self.db,
            action="/topup",
            target_email=self.regular_user.email,
            detail="delta=+100 bal=100",
            admin_tg_id=999999,
        )
        self.db.commit()
        rows = self.db.query(AdminActionLog).filter(AdminActionLog.action == "/topup").all()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].target_email, self.regular_user.email)
        self.assertEqual(rows[0].admin_tg_id, 999999)
        print("LULUS: audit log topup tersimpan")

    def test_16_admin_rate_limit_blocks_after_threshold(self):
        from app.api.routes_telegram_admin_bot import _check_admin_rate_limit

        # /topup limit 20/jam -> jauh di bawah, harus None
        self.assertIsNone(
            _check_admin_rate_limit(self.db, "/topup", 123456)
        )

        # Isi hingga batas untuk action /dm (limit 30/jam) -> pakai row yang lebih kecil
        # Kita uji logika dengan action yang limit kecil: /broadcast (10/jam)
        from app.models.admin_action_log import AdminActionLog
        from app.api.routes_telegram_admin_bot import ADMIN_ACTION_RATE_LIMIT

        max_calls, window = ADMIN_ACTION_RATE_LIMIT["/broadcast"]
        for i in range(max_calls):
            self.db.add(
                AdminActionLog(
                    admin_tg_id=777777,
                    action="/broadcast",
                    detail=f"fill-{i}",
                )
            )
        self.db.commit()

        err = _check_admin_rate_limit(self.db, "/broadcast", 777777)
        self.assertIsNotNone(err, "seharusnya kena rate limit")
        self.assertIn("Batas", err)
        print("LULUS: rate limit broadcast kena setelah threshold")

    def test_17_registration_notification_has_no_approval_buttons(self):
        from app.services.registration_notification import (
            notify_admin_new_registration,
        )
        # Fungsi ini tidak boleh error saat tidak ada token/chat id (mengembalikan False)
        result = notify_admin_new_registration(self.regular_user)
        self.assertFalse(result, "tanpa konfigurasi token -> False")
        print("LULUS: notifikasi registrasi tidak crash tanpa konfigurasi")

    # --- Admin bot: unlinked admin boleh operasional, pribadi butuh link ---

    def _post_admin_webhook(
        self,
        tg_user_id,
        text,
        secret="test-admin-secret",
        chat_id=None,
        update_id=None,
        chat_type="private",
    ):
        from app.api import routes_telegram_admin_bot as adm

        sent = []
        if update_id is None:
            seq = TelegramAdminApprovalTests._admin_update_seq + 1
            TelegramAdminApprovalTests._admin_update_seq = seq
        else:
            seq = update_id

        async def fake_send(token, chat_id_arg, msg):
            sent.append(msg)
            return True, "ok"

        allowed = str(chat_id if chat_id is not None else tg_user_id)
        with patch.object(adm, "OMAI_ADMIN_TELEGRAM_WEBHOOK_SECRET", secret), \
             patch.object(adm, "OMAI_ADMIN_TELEGRAM_BOT_TOKEN", "123:test"), \
             patch.object(adm, "OMAI_ADMIN_TELEGRAM_CHAT_IDS", allowed), \
             patch.object(adm, "OMAI_TELEGRAM_BOT_TOKEN", "456:test-user"), \
             patch.object(adm, "_tg_send", side_effect=fake_send):
            response = self.client.post(
                "/api/v1/telegram-admin/webhook",
                json={
                    "update_id": seq,
                    "message": {
                        "message_id": 1,
                        "from": {"id": tg_user_id, "is_bot": False, "first_name": "T"},
                        "chat": {"id": tg_user_id, "type": chat_type},
                        "date": 0,
                        "text": text,
                    },
                },
                headers={"X-Telegram-Bot-Api-Secret-Token": secret},
            )
        self.assertEqual(response.status_code, 200)
        return sent

    def test_18_unlinked_admin_can_use_operational_commands(self):
        # Admin whitelist TAPI belum ter-link: /stats harus jalan tanpa /start link.
        sent = self._post_admin_webhook(888001, "/stats")
        self.assertTrue(any("STATISTIK" in m for m in sent),
                        f"admin unlinked harus dapat stats, dapat: {sent}")
        print("LULUS: admin unlinked bisa /stats tanpa link")

    def test_19_unlinked_admin_file_and_saldo_rejected(self):
        # /saldo dan /files (pribadi) DIHAPUS dari bot admin: tolak dengan pesan
        # "tidak dikelola di bot admin ini", bukan minta link.
        for cmd in ("/saldo", "/files", "/files somebody@example.com",
                    "/download somebody@example.com 1a2b3c4d",
                    "/delete somebody@example.com 1a2b3c4d"):
            sent = self._post_admin_webhook(888002, cmd)
            self.assertTrue(
                any("tidak dikelola di bot admin" in m.lower() for m in sent),
                f"admin unlinked {cmd} harus tolak (bukan minta link), dapat: {sent}",
            )
        print("LULUS: admin unlinked /files & /saldo ditolak (bukan minta link)")

    def test_20_non_admin_file_by_email_rejected(self):
        # /files <email> untuk non-admin: tolak "hanya untuk administrator".
        sent = self._post_admin_webhook(888004, f"/files {self.owner1.email}", chat_id=888001)
        self.assertTrue(
            any("hanya untuk administrator" in m.lower() for m in sent),
            f"non-admin /files <email> harus ditolak, dapat: {sent}",
        )
        print("LULUS: non-admin /files <email> ditolak")

    def test_21_non_admin_unlinked_is_rejected(self):
        # ID 888005 bukan admin whitelist: kirim /stats -> tolak.
        sent = self._post_admin_webhook(888005, "/stats", chat_id=888001)
        self.assertTrue(
            any("hanya untuk administrator" in m.lower() for m in sent),
            f"non-admin unlinked harus tolak, dapat: {sent}",
        )
        print("LULUS: non-admin unlinked ditolak")

    def test_22_admin_help_has_no_file_commands(self):
        # /help untuk admin tidak boleh menyebut perintah file/saldo pribadi.
        sent = self._post_admin_webhook(888006, "/help")
        joined = " ".join(sent).lower()
        self.assertNotIn("/files", joined, "HELP admin tidak boleh menyebut /files")
        self.assertNotIn("/download", joined, "HELP admin tidak boleh menyebut /download")
        self.assertNotIn("/delete", joined, "HELP admin tidak boleh menyebut /delete")
        self.assertNotIn("/saldo", joined, "HELP admin tidak boleh menyebut /saldo")
        print("LULUS: HELP admin tanpa perintah file/saldo")


    def test_23_admin_webhook_ignores_edited_duplicate_and_non_private(self):
        from app.api import routes_telegram_admin_bot as adm

        sent = []

        async def fake_send(token, chat_id_arg, msg):
            sent.append(msg)
            return True, "ok"

        seq = TelegramAdminApprovalTests._admin_update_seq + 1
        TelegramAdminApprovalTests._admin_update_seq = seq
        with patch.object(adm, "OMAI_ADMIN_TELEGRAM_WEBHOOK_SECRET", "test-admin-secret"), \
             patch.object(adm, "OMAI_ADMIN_TELEGRAM_BOT_TOKEN", "123:test"), \
             patch.object(adm, "OMAI_ADMIN_TELEGRAM_CHAT_IDS", "888010"), \
             patch.object(adm, "_tg_send", side_effect=fake_send):
            response = self.client.post(
                "/api/v1/telegram-admin/webhook",
                json={
                    "update_id": seq,
                    "edited_message": {
                        "message_id": 2,
                        "from": {"id": 888010, "is_bot": False},
                        "chat": {"id": 888010, "type": "private"},
                        "date": 0,
                        "text": "/stats",
                    },
                },
                headers={"X-Telegram-Bot-Api-Secret-Token": "test-admin-secret"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(sent, [], "edited_message harus diabaikan")

        first = self._post_admin_webhook(888010, "/stats", update_id=seq + 1)
        self.assertTrue(first, "update pertama harus diproses")
        duplicate = self._post_admin_webhook(888010, "/stats", update_id=seq + 1)
        self.assertEqual(duplicate, [], "retry update_id sama harus diabaikan")

        non_private = self._post_admin_webhook(888010, "/stats", chat_type="group")
        self.assertEqual(non_private, [], "chat non-pribadi harus diabaikan")
        print("LULUS: webhook admin menolak edited/duplikat/non-pribadi")

    def test_24_admin_topup_updates_wallet_and_rate_limit_enforced(self):
        from app.models.admin_action_log import AdminActionLog
        from app.models.subscription import TokenTransaction, TokenWallet

        sent = self._post_admin_webhook(
            888020, f"/topup {self.regular_user.email} 1500"
        )
        self.assertTrue(any("diperbarui" in m for m in sent), sent)
        wallet = (
            self.db.query(TokenWallet)
            .filter(TokenWallet.user_id == self.regular_user.id)
            .first()
        )
        self.assertEqual(int(wallet.topup_balance), 1500)
        txs = (
            self.db.query(TokenTransaction)
            .filter(TokenTransaction.user_id == self.regular_user.id)
            .all()
        )
        self.assertEqual(len(txs), 1)
        self.assertEqual(int(txs[0].amount), 1500)
        self.assertEqual(int(txs[0].balance_after), 1500)

        for i in range(20):
            self.db.add(
                AdminActionLog(
                    admin_user_id=self.admin.id,
                    admin_tg_id=888021,
                    action="/topup",
                    detail=f"fill-{i}",
                )
            )
        self.db.commit()
        limited = self._post_admin_webhook(
            888021, f"/topup {self.regular_user.email} 100"
        )
        self.assertTrue(any("Batas" in m for m in limited), limited)
        self.db.expire_all()
        wallet = self.db.query(TokenWallet).filter_by(user_id=self.regular_user.id).one()
        self.assertEqual(int(wallet.topup_balance), 1500, "rate limit tidak boleh mengubah saldo")
        print("LULUS: topup atomik dan rate limit admin bekerja")

    def test_25_admin_set_paket_single_active_no_duplicate_bonus(self):
        from app.models.subscription import (
            SubscriptionPlan,
            TokenTransaction,
            TokenWallet,
            UserSubscription,
        )

        plan_a = SubscriptionPlan(
            id=str(uuid.uuid4()),
            code="reguler_tes",
            name="Reguler Tes",
            token_amount=500,
            daily_token_limit=1000,
            duration_days=30,
            is_active=True,
        )
        plan_b = SubscriptionPlan(
            id=str(uuid.uuid4()),
            code="pro_tes",
            name="Pro Tes",
            token_amount=300,
            daily_token_limit=2000,
            duration_days=30,
            is_active=True,
        )
        self.db.add_all([plan_a, plan_b])
        self.db.commit()

        sent = self._post_admin_webhook(
            888030, f"/set_paket {self.regular_user.email} reguler_tes"
        )
        self.assertTrue(any("diaktifkan" in m.lower() for m in sent), sent)
        subs = (
            self.db.query(UserSubscription)
            .filter(UserSubscription.user_id == self.regular_user.id)
            .all()
        )
        self.assertEqual(len(subs), 1)
        first_id = subs[0].id
        wallet = self.db.query(TokenWallet).filter_by(user_id=self.regular_user.id).one()
        self.assertEqual(int(wallet.topup_balance), 500)
        tx_count = (
            self.db.query(TokenTransaction)
            .filter(TokenTransaction.user_id == self.regular_user.id)
            .count()
        )
        self.assertEqual(tx_count, 1)

        sent_repeat = self._post_admin_webhook(
            888030, f"/set_paket {self.regular_user.email} reguler_tes"
        )
        self.assertTrue(any("diperpanjang" in m.lower() for m in sent_repeat), sent_repeat)
        self.db.expire_all()
        subs = (
            self.db.query(UserSubscription)
            .filter(UserSubscription.user_id == self.regular_user.id)
            .all()
        )
        self.assertEqual(len(subs), 1)
        self.assertEqual(subs[0].id, first_id)
        wallet = self.db.query(TokenWallet).filter_by(user_id=self.regular_user.id).one()
        self.assertEqual(int(wallet.topup_balance), 500, "paket sama tidak boleh bonus dobel")
        self.assertEqual(
            self.db.query(TokenTransaction)
            .filter(TokenTransaction.user_id == self.regular_user.id)
            .count(),
            1,
        )

        self._post_admin_webhook(
            888030, f"/set_paket {self.regular_user.email} pro_tes"
        )
        self.db.expire_all()
        subs = (
            self.db.query(UserSubscription)
            .filter(UserSubscription.user_id == self.regular_user.id)
            .all()
        )
        active = [s for s in subs if s.status == "active"]
        cancelled = [s for s in subs if s.status == "cancelled"]
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0].plan_id, plan_b.id)
        self.assertEqual(len(cancelled), 1)
        wallet = self.db.query(TokenWallet).filter_by(user_id=self.regular_user.id).one()
        self.assertEqual(int(wallet.topup_balance), 800)
        print("LULUS: set_paket hanya satu langganan aktif dan bonus tidak dobel")

    def test_26_admin_dm_rate_limit_blocks_before_send(self):
        from app.models.admin_action_log import AdminActionLog

        for i in range(30):
            self.db.add(
                AdminActionLog(
                    admin_user_id=self.admin.id,
                    admin_tg_id=888040,
                    action="/dm",
                    detail=f"fill-{i}",
                )
            )
        self.db.commit()
        sent = self._post_admin_webhook(888040, "/dm 910001 halo")
        self.assertTrue(any("Batas" in m for m in sent), sent)
        self.assertFalse(any("Pesan dari Admin" in m for m in sent), sent)
        print("LULUS: rate limit /dm menolak sebelum mengirim pesan")


if __name__ == "__main__":
    try:
        unittest.main(verbosity=2)
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
        Path(db_path).unlink(missing_ok=True)
