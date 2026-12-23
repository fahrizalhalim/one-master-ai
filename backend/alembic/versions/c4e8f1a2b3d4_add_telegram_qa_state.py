"""add Telegram QA state table

Revision ID: c4e8f1a2b3d4
Revises: b7f3c2a91d4e
Create Date: 2026-12-23 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c4e8f1a2b3d4'
down_revision: Union[str, Sequence[str], None] = 'b7f3c2a91d4e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Buat tabel state QA pusat jika belum tersedia."""
    inspector = sa.inspect(op.get_bind())
    if 'telegram_qa_state' not in set(inspector.get_table_names()):
        op.create_table(
            'telegram_qa_state',
            sa.Column('id', sa.String(length=32), nullable=False),
            sa.Column('state_json', sa.Text(), nullable=False),
            sa.Column(
                'updated_at',
                sa.DateTime(),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.PrimaryKeyConstraint('id'),
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if 'telegram_qa_state' in set(inspector.get_table_names()):
        op.drop_table('telegram_qa_state')
