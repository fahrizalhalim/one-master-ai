import os
from pathlib import Path

# Muat .env dari file (lokal) ATAU environment variable (Docker container).
# Satu sumber kebenaran: .env di root repo. Pencarian ke atas agar tetap
# benar saat kode berjalan dari backend/app/core (lokal) maupun /app/app/core
# (container, di mana env sudah disuntik Compose dari .env root).
def _find_env_path() -> Path:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / ".env"
        if candidate.exists():
            return candidate
    return Path(__file__).resolve().parents[3] / ".env"


ENV_PATH = _find_env_path()


def load_env() -> dict:
    env = {}
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            env[key.strip()] = value.strip()
    return env


def _get(key: str, default: str = "") -> str:
    """Prioritas: environment variable (Docker) -> file .env (lokal) -> default."""
    return os.environ.get(key) or _env.get(key, default)


_env = load_env()

OPENAI_API_KEY = _get("OPENAI_API_KEY")
OPENAI_BASE_URL = _get("OPENAI_BASE_URL", "https://api.openai.com/v1")
OPENAI_MODEL = _get("OPENAI_MODEL", "gpt-4o-mini")
GROQ_API_KEY = _get("GROQ_API_KEY")
GROQ_BASE_URL = _get("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
DATABASE_URL = _get("DATABASE_URL")
if not DATABASE_URL:
    # Fail-fast: tidak ada kredensial default yang diketahui publik.
    raise RuntimeError(
        "DATABASE_URL wajib diisi pada .env root atau environment. "
        "Kredensial default tidak lagi disediakan."
    )
JWT_SECRET_KEY = _get("JWT_SECRET_KEY")
if len(JWT_SECRET_KEY) < 32 or JWT_SECRET_KEY == "ubah-ini-di-env-produksi-58f8b3c1":
    raise RuntimeError(
        "JWT_SECRET_KEY wajib diisi (minimal 32 karakter) pada .env root "
        "atau environment."
    )
# Dokumentasi API publik (/docs, /openapi.json). Default tertutup di produksi.
# Set "true" hanya saat development lokal.
API_DOCS_PUBLIC = _get("API_DOCS_PUBLIC", "false").lower() in ("1", "true", "yes")

APP_NAME = "ONE MASTER AI"
APP_VERSION = "0.1.0"

# Kunci khusus enkripsi Bot Token Telegram.
TELEGRAM_ENCRYPTION_KEY = _get("TELEGRAM_ENCRYPTION_KEY")

# URL publik backend untuk menerima webhook Telegram.
TELEGRAM_WEBHOOK_BASE_URL = _get(
    "TELEGRAM_WEBHOOK_BASE_URL",
    "https://onemaster.ai.id",
).rstrip("/")


# Konfigurasi khusus bot Telegram pusat ONE MASTER AI.
# Token dan webhook secret diisi melalui environment/.env pada tahap konfigurasi.
OMAI_TELEGRAM_BOT_TOKEN = _get("OMAI_TELEGRAM_BOT_TOKEN")
OMAI_TELEGRAM_BOT_USERNAME = _get(
    "OMAI_TELEGRAM_BOT_USERNAME",
    "OneMasterAI_Bot",
).lstrip("@")
OMAI_TELEGRAM_WEBHOOK_SECRET = _get("OMAI_TELEGRAM_WEBHOOK_SECRET")


# Koneksi internal ke n8n. API key hanya digunakan oleh backend.
N8N_BASE_URL = _get("N8N_BASE_URL").rstrip("/")
N8N_API_KEY = _get("N8N_API_KEY")
N8N_WEBHOOK_AUTH_VALUE = _get("N8N_WEBHOOK_AUTH_VALUE")

GROQ_DEFAULT_MODEL = _get("GROQ_DEFAULT_MODEL", "openai/gpt-oss-120b")
GROQ_DAILY_LIMIT = int(_get("GROQ_DAILY_LIMIT", "950") or "950")
GROQ_MAX_INPUT_TOKENS = int(_get("GROQ_MAX_INPUT_TOKENS", "5500") or "5500")

OPENROUTER_API_KEY = _get("OPENROUTER_API_KEY")
OPENROUTER_BASE_URL = _get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
OPENROUTER_MODEL = _get("OPENROUTER_MODEL", "openrouter/free")
OPENROUTER_VISION_MODEL = _get("OPENROUTER_VISION_MODEL", "openrouter/free")
OPENROUTER_DAILY_LIMIT = int(_get("OPENROUTER_DAILY_LIMIT", "48") or "48")
OPENROUTER_SITE_URL = _get("OPENROUTER_SITE_URL", "https://onemaster.ai.id")
OPENROUTER_APP_NAME = _get("OPENROUTER_APP_NAME", "OM.AI")

OPENAI_VISION_MODEL = _get("OPENAI_VISION_MODEL", "claude-haiku-5-5")
OPENAI_PRO_MODEL = _get("OPENAI_PRO_MODEL", "deepseek-v4-pro")
OMAI_PRO_TOKEN_THRESHOLD = int(_get("OMAI_PRO_TOKEN_THRESHOLD", "15000") or "15000")
OMAI_ENABLE_PROMPT_CACHE = _get("OMAI_ENABLE_PROMPT_CACHE", "true").lower() in ("1", "true", "yes")

OMAI_ADMIN_TELEGRAM_BOT_TOKEN = _get("OMAI_ADMIN_TELEGRAM_BOT_TOKEN")
OMAI_ADMIN_TELEGRAM_BOT_USERNAME = _get(
    "OMAI_ADMIN_TELEGRAM_BOT_USERNAME",
    "OMAI_admin_bot",
).lstrip("@")
OMAI_ADMIN_TELEGRAM_WEBHOOK_SECRET = _get("OMAI_ADMIN_TELEGRAM_WEBHOOK_SECRET")
OMAI_ADMIN_TELEGRAM_CHAT_IDS = _get("OMAI_ADMIN_TELEGRAM_CHAT_IDS", "")

# Akun admin yang pemakaian Hermes Admin Bot-nya dicatat langsung ke ledger.
HERMES_ADMIN_USER_ID = _get(
    "HERMES_ADMIN_USER_ID",
    "875d034a-6917-4849-b049-1a98cf26789b",
)
