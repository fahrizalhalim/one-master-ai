"""Model paket langganan dan saldo token."""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    Index,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.database import Base


class SubscriptionPlan(Base):
    __tablename__ = "subscription_plans"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    code: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    price_idr: Mapped[int] = mapped_column(BigInteger, default=0)
    token_amount: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0
    )
    daily_token_limit: Mapped[int] = mapped_column(BigInteger, nullable=False)
    duration_days: Mapped[int] = mapped_column(Integer, default=30)
    memory_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    max_rag_files: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    max_upload_mb: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    max_automations: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    telegram_access: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    badge_label: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    features_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    max_users: Mapped[int | None] = mapped_column(
        BigInteger, nullable=True, default=None
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    qris_image: Mapped[str | None] = mapped_column(
        String(255), nullable=True, default=None
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )


class UserSubscription(Base):
    __tablename__ = "user_subscriptions"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users_jwt.id", ondelete="CASCADE"),
        nullable=False, index=True
    )
    plan_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("subscription_plans.id"),
        nullable=False
    )
    status: Mapped[str] = mapped_column(String(20), default="active")
    daily_token_limit: Mapped[int] = mapped_column(
        BigInteger, nullable=False
    )
    current_period_start: Mapped[datetime] = mapped_column(
        DateTime, nullable=False
    )
    current_period_end: Mapped[datetime] = mapped_column(
        DateTime, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )


class TokenWallet(Base):
    __tablename__ = "token_wallets"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users_jwt.id", ondelete="CASCADE"),
        primary_key=True
    )
    topup_balance: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class TokenTransaction(Base):
    __tablename__ = "token_transactions"

    __table_args__ = (
        Index(
            "uq_token_transactions_reservation_type",
            "reservation_id",
            "transaction_type",
            unique=True,
            postgresql_where=text("reservation_id IS NOT NULL"),
        ),
        Index(
            "ix_token_transactions_deleted_at_created_at",
            "deleted_at",
            "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users_jwt.id", ondelete="CASCADE"),
        nullable=False, index=True
    )
    transaction_type: Mapped[str] = mapped_column(String(30), nullable=False)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    balance_after: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reference: Mapped[str] = mapped_column(String(100), default="")
    reservation_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True
    )
    description: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )
