from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes_auth import router as auth_router
from app.api.routes_chat import router as chat_router
from app.api.routes_conversations import router as conversations_router
from app.api.routes_documents import router as documents_router
from app.api.routes_files import router as files_router
from app.api.routes_workspace import router as workspace_router
from app.api.routes_admin import router as admin_router
from app.api.routes_automation_admin import router as automation_admin_router
from app.api.routes_automation import router as automation_router
from app.api.routes_topup import router as topup_router
from app.api.routes_academic_integrity import router as academic_integrity_router
from app.api.routes_telegram_central import router as telegram_central_router
from app.api.routes_telegram_admin_bot import router as telegram_admin_bot_router
from app.api.routes_telegram import router as telegram_router
from app.core.config import APP_NAME, APP_VERSION, API_DOCS_PUBLIC
from app.models.admin_action_log import AdminActionLog  # noqa: F401
from app.models.conversation import Conversation, Message  # noqa: F401
from app.models.database import Base, engine
from app.models.subscription import (  # noqa: F401
    SubscriptionPlan,
    UserSubscription,
    TokenWallet,
    TokenTransaction,
)
from app.models.topup import TopUpRequest  # noqa: F401
from app.models.token_usage import TokenUsage  # noqa: F401
from app.models.sumopod_model_quota import SumopodModelQuota  # noqa: F401
from app.models.token_reservation import TokenReservation  # noqa: F401
from app.models.token_reservation_result import TokenReservationResult  # noqa: F401
from app.models.telegram_account import TelegramAccount  # noqa: F401
from app.models.telegram_rate_limit import TelegramRateLimit  # noqa: F401
from app.models.telegram_update import TelegramUpdate  # noqa: F401
from app.models.telegram_central_link import TelegramCentralLink  # noqa: F401
from app.models.telegram_central_update import TelegramCentralUpdate  # noqa: F401
from app.models.telegram_bot_update import TelegramBotUpdate  # noqa: F401
from app.models.telegram_action_nonce import TelegramActionNonce  # noqa: F401
from app.models.telegram_followup_job import TelegramFollowupJob  # noqa: F401
from app.models.telegram_qa_state import TelegramQaState  # noqa: F401
from app.models.academic_integrity import AcademicIntegrityCheck  # noqa: F401
from app.models.user import User  # noqa: F401 — pastikan model terdaftar
from app.models.rate_limit import LoginRateLimitAttempt  # noqa: F401
from app.models.refresh_session import RefreshSession  # noqa: F401
from app.models.automation import (  # noqa: F401
    AutomationWorkflow,
    AutomationWorkflowAccess,
    AutomationExecution,
)

import asyncio
import logging
from contextlib import asynccontextmanager
from app.services.purge_service import purge_expired_user_data
from app.services.telegram_monitor_service import run_telegram_monitor_cycle
from app.services.meter_reconciliation_service import run_scheduled_reconciliation

logger = logging.getLogger("oma.main")
PURGE_INTERVAL_SECONDS = 5 * 60
TELEGRAM_MONITOR_INTERVAL_SECONDS = 60
RECONCILIATION_INTERVAL_SECONDS = 60 * 60

# Buat tabel otomatis saat startup (untuk tabel baru seperti users_jwt)
Base.metadata.create_all(bind=engine)


async def _auto_purge_loop():
    await asyncio.sleep(20)
    while True:
        try:
            summary = await asyncio.to_thread(purge_expired_user_data)
            if summary.get("purged_count", 0) > 0:
                logger.info("Siklus auto-purge berhasil: %s", summary)
        except asyncio.CancelledError:
            break
        except Exception:
            logger.exception("Gagal menjalankan siklus auto-purge.")
        await asyncio.sleep(PURGE_INTERVAL_SECONDS)


async def _auto_telegram_monitor_loop():
    await asyncio.sleep(30)
    while True:
        try:
            summary = await run_telegram_monitor_cycle()
            if (
                summary.get("retried_ok", 0) > 0
                or summary.get("retried_failed", 0) > 0
                or summary.get("auto_closed", 0) > 0
            ):
                logger.info("Siklus auto-monitoring Telegram: %s", summary)
        except asyncio.CancelledError:
            break
        except Exception:
            logger.exception("Gagal menjalankan siklus auto-monitoring Telegram.")
        await asyncio.sleep(TELEGRAM_MONITOR_INTERVAL_SECONDS)


async def _auto_reconciliation_loop():
    await asyncio.sleep(45)
    while True:
        try:
            report = await asyncio.to_thread(run_scheduled_reconciliation)
            if report.get("status") == "warning":
                logger.warning(
                    "Rekonsiliasi meter berkala: issues=%s warnings=%s",
                    report.get("issues_count"),
                    report.get("warnings_count"),
                )
        except asyncio.CancelledError:
            break
        except Exception:
            logger.exception("Gagal menjalankan rekonsiliasi meter berkala.")
        await asyncio.sleep(RECONCILIATION_INTERVAL_SECONDS)


@asynccontextmanager
async def lifespan(app: FastAPI):
    purge_task = asyncio.create_task(_auto_purge_loop())
    monitor_task = asyncio.create_task(_auto_telegram_monitor_loop())
    reconcile_task = asyncio.create_task(_auto_reconciliation_loop())
    try:
        yield
    finally:
        purge_task.cancel()
        monitor_task.cancel()
        reconcile_task.cancel()
        for task in (purge_task, monitor_task, reconcile_task):
            try:
                await task
            except asyncio.CancelledError:
                pass

# Dokumentasi API (/docs, /openapi.json) hanya terbuka jika API_DOCS_PUBLIC=true.
# Default: TERTUTUP untuk publik (produksi). Set true hanya saat development.
if API_DOCS_PUBLIC:
    app = FastAPI(
        title=APP_NAME,
        description="Asisten AI multi-skill: akademik, pemerintahan, bisnis, teknologi, riset.",
        version=APP_VERSION,
        lifespan=lifespan,
    )
else:
    app = FastAPI(
        title=APP_NAME,
        version=APP_VERSION,
        docs_url=None,       # /docs dimatikan
        redoc_url=None,      # /redoc dimatikan
        openapi_url=None,    # /openapi.json dimatikan
        lifespan=lifespan,
    )

# CORS — izinkan frontend dev server & domain produksi (B10: metode/header eksplisit)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "https://onemaster.ai.id",
    ],
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key"],
)

app.include_router(auth_router)

from app.api.proxy import router as proxy_router
app.include_router(proxy_router, prefix="/api/v1", tags=["OpenAI Proxy"])

app.include_router(chat_router)
app.include_router(conversations_router)
app.include_router(documents_router)
app.include_router(workspace_router)
app.include_router(files_router)
app.include_router(admin_router)
app.include_router(automation_admin_router)
app.include_router(automation_router)
app.include_router(topup_router)
app.include_router(academic_integrity_router)
app.include_router(telegram_central_router)
app.include_router(telegram_admin_bot_router)
app.include_router(telegram_router)

@app.get("/")
def home():
    return {
        "app": APP_NAME,
        "status": "running",
    }


@app.get("/health")
def health():
    return {"status": "healthy"}


@app.on_event('startup')
async def _start_omai_automation_scheduler():
    from app.services.automation_scheduler import ensure_automation_scheduler_started
    ensure_automation_scheduler_started()

from app.api import routes_hermes_meter
app.include_router(routes_hermes_meter.router)

@app.on_event('startup')
async def _sync_telegram_menus_on_startup():
    from app.services.telegram_menu_sync import sync_telegram_bot_menus
    await asyncio.to_thread(sync_telegram_bot_menus)
