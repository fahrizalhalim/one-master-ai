"""set max_upload_mb per subscription plan

Revision ID: 10cb1bf844a2
Revises: 0ba4edf0fff7
Create Date: 2026-12-20 17:31:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '10cb1bf844a2'
down_revision: Union[str, Sequence[str], None] = '0ba4edf0fff7'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PLANS = [
    {'code': 'starter', 'max_upload_mb': 5},
    {'code': 'regular', 'max_upload_mb': 10},
    {'code': 'professional', 'max_upload_mb': 15},
    {'code': 'business', 'max_upload_mb': 20},
]


def upgrade() -> None:
    """Set max_upload_mb per subscription plan."""
    bind = op.get_bind()
    for p in PLANS:
        bind.execute(
            sa.text(
                "UPDATE subscription_plans SET max_upload_mb = :mb WHERE code = :code"
            ),
            {'mb': p['max_upload_mb'], 'code': p['code']},
        )


def downgrade() -> None:
    """Kembalikan max_upload_mb ke default 10 untuk keempat paket."""
    bind = op.get_bind()
    for p in PLANS:
        bind.execute(
            sa.text(
                "UPDATE subscription_plans SET max_upload_mb = 10 WHERE code = :code"
            ),
            {'code': p['code']},
        )
