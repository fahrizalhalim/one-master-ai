"""add soft delete column to token transactions

Revision ID: d5f9a2b3c4e6
Revises: c4e8f1a2b3d4
Create Date: 2026-12-23 11:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd5f9a2b3c4e6'
down_revision: Union[str, Sequence[str], None] = 'c4e8f1a2b3d4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


INDEX_NAME = 'ix_token_transactions_deleted_at_created_at'


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {
        column['name'] for column in inspector.get_columns('token_transactions')
    }
    if 'deleted_at' not in columns:
        op.add_column(
            'token_transactions',
            sa.Column('deleted_at', sa.DateTime(), nullable=True),
        )
    indexes = {
        index['name'] for index in inspector.get_indexes('token_transactions')
    }
    if INDEX_NAME not in indexes:
        op.create_index(
            INDEX_NAME,
            'token_transactions',
            ['deleted_at', 'created_at'],
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    indexes = {
        index['name'] for index in inspector.get_indexes('token_transactions')
    }
    if INDEX_NAME in indexes:
        op.drop_index(INDEX_NAME, table_name='token_transactions')
    columns = {
        column['name'] for column in inspector.get_columns('token_transactions')
    }
    if 'deleted_at' in columns:
        op.drop_column('token_transactions', 'deleted_at')
