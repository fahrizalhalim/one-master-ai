"""add pending_file_id to conversations

Revision ID: 0ba4edf0fff7
Revises: ae7d0a5bedce
Create Date: 2026-12-19 11:50:25.945236

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '0ba4edf0fff7'
down_revision: Union[str, Sequence[str], None] = 'ae7d0a5bedce'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('conversations_orm', sa.Column('pending_file_id', sa.String(length=36), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('conversations_orm', 'pending_file_id')
