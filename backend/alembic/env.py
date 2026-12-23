from logging.config import fileConfig

from sqlalchemy import engine_from_config
from sqlalchemy import pool

from alembic import context

import os
import sys

# Pastikan paket aplikasi imporabel saat alembic dijalankan dari backend/
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

# Muat DATABASE_URL dari sumber yang sama dengan aplikasi
# (.env di root repo atau environment variable pada container).
from app.core.config import DATABASE_URL  # noqa: E402

# Metadata target untuk dukungan autogenerate.
from app.models.database import Base  # noqa: E402

# Impor semua modul model agar terdaftar pada Base.metadata
# sebelum autogenerate membandingkan skema.
import app.models.academic_integrity  # noqa: E402
import app.models.admin_action_log  # noqa: E402
import app.models.automation  # noqa: E402
import app.models.conversation  # noqa: E402
import app.models.rate_limit  # noqa: E402
import app.models.refresh_session  # noqa: E402
import app.models.subscription  # noqa: E402
import app.models.sumopod_model_quota  # noqa: E402
import app.models.telegram_account  # noqa: E402
import app.models.telegram_action_nonce  # noqa: E402
import app.models.telegram_bot_update  # noqa: E402
import app.models.telegram_central_link  # noqa: E402
import app.models.telegram_central_update  # noqa: E402
import app.models.telegram_followup_job  # noqa: E402
import app.models.telegram_qa_state  # noqa: E402
import app.models.telegram_rate_limit  # noqa: E402
import app.models.telegram_update  # noqa: E402
import app.models.token_reservation  # noqa: E402
import app.models.token_reservation_result  # noqa: E402
import app.models.token_usage  # noqa: E402
import app.models.topup  # noqa: E402
import app.models.user  # noqa: E402

target_metadata = Base.metadata

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# URL database selalu diambil dari konfigurasi aplikasi/env, bukan alembic.ini.
config.set_main_option("sqlalchemy.url", DATABASE_URL.replace("%", "%%"))

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    """
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection, target_metadata=target_metadata
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
