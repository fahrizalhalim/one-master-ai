"""Helper batas maksimal ukuran sekali unggah (per file) sesuai paket langganan."""

from datetime import datetime
from sqlalchemy.orm import Session

from app.models.subscription import SubscriptionPlan, UserSubscription
from app.services.quota_service import WIT

# Batas per sekali unggah: starter 5 MB, regular 10 MB, professional 15 MB, business 20 MB.
DEFAULT_MAX_UPLOAD_MB = 5  # setara paket Starter


def get_user_max_upload_mb(db: Session, user_id: str) -> int:
    """Batas maksimal ukuran SEKALI unggah (per file, MB) sesuai paket aktif user.

    Default 5 MB (setara paket Starter) bila user tidak memiliki langganan aktif.
    """
    now_wit = datetime.now(WIT).replace(tzinfo=None)
    sub_row = (
        db.query(UserSubscription, SubscriptionPlan)
        .join(SubscriptionPlan, UserSubscription.plan_id == SubscriptionPlan.id)
        .filter(
            UserSubscription.user_id == user_id,
            UserSubscription.status == "active",
            UserSubscription.current_period_start <= now_wit,
            UserSubscription.current_period_end > now_wit,
            SubscriptionPlan.is_active.is_(True),
        )
        .order_by(UserSubscription.current_period_end.desc())
        .first()
    )
    if sub_row:
        _, plan = sub_row
        return int(getattr(plan, "max_upload_mb", DEFAULT_MAX_UPLOAD_MB))
    return DEFAULT_MAX_UPLOAD_MB
