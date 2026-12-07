"""Model konfigurasi saldo dan meteran kredit model Sumopod."""

from datetime import datetime
from sqlalchemy import BigInteger, DateTime, Float, String
from sqlalchemy.orm import Mapped, mapped_column
from app.models.database import Base


class SumopodModelQuota(Base):
    __tablename__ = "sumopod_model_quotas"

    model_name: Mapped[str] = mapped_column(String(100), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(150), default="")
    initial_balance: Mapped[int] = mapped_column(BigInteger, default=0)
    calibrated_credit_usd: Mapped[float] = mapped_column(Float, default=0.0)
    spend_at_calibration_usd: Mapped[float] = mapped_column(Float, default=0.0)
    latest_key_spend_usd: Mapped[float] = mapped_column(Float, default=0.0)
    last_response_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    total_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    calibrated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
