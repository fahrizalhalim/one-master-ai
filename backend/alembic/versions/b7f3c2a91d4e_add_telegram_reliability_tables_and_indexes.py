"""add Telegram reliability tables and indexes

Revision ID: b7f3c2a91d4e
Revises: 10cb1bf844a2
Create Date: 2026-12-23 09:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b7f3c2a91d4e'
down_revision: Union[str, Sequence[str], None] = '10cb1bf844a2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _existing_tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _existing_indexes(table_name: str) -> set[str]:
    return {
        index['name']
        for index in sa.inspect(op.get_bind()).get_indexes(table_name)
    }


def _ensure_index(
    table_name: str,
    index_name: str,
    columns: list[str],
    *,
    unique: bool = False,
) -> None:
    if index_name not in _existing_indexes(table_name):
        op.create_index(index_name, table_name, columns, unique=unique)


def upgrade() -> None:
    """Lengkapi tabel dan indeks reliabilitas Telegram secara idempoten.

    Tabel dapat sudah ada karena aplikasi memanggil ``create_all`` saat
    startup; migrasi ini mengamankan instalasi baru dan menyelaraskan indeks.
    """
    tables = _existing_tables()

    if 'telegram_followup_jobs' not in tables:
        op.create_table(
            'telegram_followup_jobs',
            sa.Column('id', sa.String(), nullable=False),
            sa.Column('callback_id', sa.String(length=128), nullable=False),
            sa.Column('user_id', sa.String(), nullable=False),
            sa.Column('chat_id', sa.String(), nullable=False),
            sa.Column('file_id', sa.String(length=32), nullable=False),
            sa.Column('option_index', sa.Integer(), nullable=False),
            sa.Column('status', sa.String(length=32), nullable=False),
            sa.Column('attempts', sa.Integer(), nullable=False),
            sa.Column('payload_json', sa.Text(), nullable=False),
            sa.Column('error_code', sa.String(length=128), nullable=True),
            sa.Column(
                'created_at',
                sa.DateTime(),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                'updated_at',
                sa.DateTime(),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column('completed_at', sa.DateTime(), nullable=True),
            sa.PrimaryKeyConstraint('id'),
        )
    _ensure_index(
        'telegram_followup_jobs',
        'ix_telegram_followup_jobs_callback_id',
        ['callback_id'],
        unique=True,
    )
    _ensure_index(
        'telegram_followup_jobs',
        'ix_telegram_followup_jobs_status',
        ['status'],
    )
    _ensure_index(
        'telegram_followup_jobs',
        'ix_telegram_followup_jobs_user_id',
        ['user_id'],
    )

    if 'telegram_bot_updates' not in tables:
        op.create_table(
            'telegram_bot_updates',
            sa.Column('id', sa.String(length=36), nullable=False),
            sa.Column('bot_key', sa.String(length=32), nullable=False),
            sa.Column('update_id', sa.BigInteger(), nullable=False),
            sa.Column(
                'created_at',
                sa.DateTime(),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint(
                'bot_key',
                'update_id',
                name='uq_telegram_bot_updates_bot_update',
            ),
        )
    _ensure_index(
        'telegram_bot_updates',
        'ix_telegram_bot_updates_created_at',
        ['created_at'],
    )

    if 'telegram_action_nonces' not in tables:
        op.create_table(
            'telegram_action_nonces',
            sa.Column('id', sa.String(length=36), nullable=False),
            sa.Column('nonce', sa.String(length=64), nullable=False),
            sa.Column('action', sa.String(length=32), nullable=False),
            sa.Column('user_id', sa.String(length=36), nullable=False),
            sa.Column('expires_at', sa.DateTime(), nullable=False),
            sa.Column('used_at', sa.DateTime(), nullable=True),
            sa.Column(
                'created_at',
                sa.DateTime(),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.ForeignKeyConstraint(
                ['user_id'],
                ['users_jwt.id'],
                ondelete='CASCADE',
            ),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint(
                'nonce',
                name='telegram_action_nonces_nonce_key',
            ),
        )
    _ensure_index(
        'telegram_action_nonces',
        'ix_telegram_action_nonces_expires_at',
        ['expires_at'],
    )

    if 'telegram_central_updates' in tables:
        _ensure_index(
            'telegram_central_updates',
            'ix_telegram_central_updates_status_created',
            ['status', 'created_at'],
        )
    if 'telegram_updates' in tables:
        _ensure_index(
            'telegram_updates',
            'ix_telegram_updates_status_created',
            ['status', 'created_at'],
        )


def downgrade() -> None:
    """Hapus objek yang ditambahkan migrasi ini bila masih ada."""
    tables = _existing_tables()
    for table_name, index_names in (
        (
            'telegram_action_nonces',
            ['ix_telegram_action_nonces_expires_at'],
        ),
        (
            'telegram_bot_updates',
            ['ix_telegram_bot_updates_created_at'],
        ),
        (
            'telegram_followup_jobs',
            [
                'ix_telegram_followup_jobs_user_id',
                'ix_telegram_followup_jobs_status',
                'ix_telegram_followup_jobs_callback_id',
            ],
        ),
    ):
        if table_name not in tables:
            continue
        existing = _existing_indexes(table_name)
        for index_name in index_names:
            if index_name in existing:
                op.drop_index(index_name, table_name=table_name)
        op.drop_table(table_name)
