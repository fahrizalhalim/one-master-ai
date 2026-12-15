from fastapi import Request
"""Endpoint Top Up token melalui QRIS dengan verifikasi manual admin."""

import uuid
from datetime import timedelta
from pathlib import Path
from typing import Literal

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    UploadFile,
)
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.models.database import get_db
from app.models.subscription import (
    SubscriptionPlan,
    TokenTransaction,
    UserSubscription,
)
from app.models.topup import TopUpRequest
from app.models.user import User
from app.services.document_service import STORAGE_DIR
from app.services.topup_notification import notify_admin_new_topup
from app.services.token_service import (
    _get_wallet,
    _lock_user,
    utc_now,
    wit_now,
)


router = APIRouter(prefix="/api/v1/topup", tags=["topup"])

PROOF_DIR = STORAGE_DIR / "topup_proofs"
PACKAGE_QRIS_DIR = STORAGE_DIR / "package_qris"
MAX_PROOF_SIZE = 5 * 1024 * 1024
MAX_QRIS_SIZE = 5 * 1024 * 1024
ALLOWED_QRIS = {
    b"\x89PNG\r\n\x1a\n": (".png", "image/png"),
    b"\xff\xd8\xff": (".jpg", "image/jpeg"),
}

PLAN_CODE_ALIASES = {
    "basic": "starter",
    "pro": "regular",
    "premium": "professional",
}


def active_subscriber_count(db: Session, plan: SubscriptionPlan) -> int:
    """Hitung pengguna dengan langganan aktif yang masih dalam periode."""
    now_wit = wit_now()

    count = (
        db.query(func.count(func.distinct(UserSubscription.user_id)))
        .filter(
            UserSubscription.plan_id == plan.id,
            UserSubscription.status == "active",
            UserSubscription.current_period_start <= now_wit,
            UserSubscription.current_period_end > now_wit,
        )
        .scalar()
    )

    return int(count or 0)

ALLOWED_PROOFS = {
    b"\x89PNG\r\n\x1a\n": ".png",
    b"\xff\xd8\xff": ".jpg",
    b"%PDF-": ".pdf",
}


def require_topup_admin(
    user: User = Depends(get_current_user),
) -> User:
    if user.role != "admin":
        raise HTTPException(
            status_code=403,
            detail="Akses khusus administrator.",
        )
    return user


def request_data(item: TopUpRequest) -> dict:
    return {
        "id": item.id,
        "package_code": item.package_code,
        "amount_idr": int(item.amount_idr),
        "token_amount": int(item.token_amount),
        "payment_method": item.payment_method,
        "status": item.status,
        "admin_note": item.admin_note or "",
        "created_at": (
            item.created_at.isoformat() if item.created_at else None
        ),
        "reviewed_at": (
            item.reviewed_at.isoformat() if item.reviewed_at else None
        ),
    }


class ReviewRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    admin_note: str = Field(default="", max_length=1000)



class PlanCreateRequest(BaseModel):
    code: str = Field(
        min_length=1,
        max_length=50,
        pattern=r"^[a-z0-9][a-z0-9_-]*$",
    )
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="")
    price_idr: int = Field(gt=0)
    token_amount: int = Field(gt=0)
    daily_token_limit: int = Field(gt=0)
    duration_days: int = Field(ge=1, le=365)
    memory_limit: int = Field(default=10, ge=1, le=1000)
    max_rag_files: int = Field(default=5, ge=1, le=100)
    max_upload_mb: int = Field(default=10, ge=1, le=200)
    max_automations: int = Field(default=0, ge=0, le=100)
    telegram_access: bool = True
    badge_label: str = Field(default="", max_length=40)
    features_summary: str = Field(default="", max_length=1000)
    max_users: int | None = Field(default=10, ge=1)
    sort_order: int = Field(default=0, ge=0)
    is_active: bool = True


class PlanUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = None
    price_idr: int | None = Field(default=None, gt=0)
    token_amount: int | None = Field(default=None, gt=0)
    daily_token_limit: int | None = Field(default=None, gt=0)
    duration_days: int | None = Field(default=None, ge=1, le=365)
    memory_limit: int | None = Field(default=None, ge=1, le=1000)
    max_rag_files: int | None = Field(default=None, ge=1, le=100)
    max_upload_mb: int | None = Field(default=None, ge=1, le=200)
    max_automations: int | None = Field(default=None, ge=0, le=100)
    telegram_access: bool | None = None
    badge_label: str | None = Field(default=None, max_length=40)
    features_summary: str | None = Field(default=None, max_length=1000)
    max_users: int | None = Field(default=None, ge=1)
    sort_order: int | None = Field(default=None, ge=0)
    is_active: bool | None = None


def admin_plan_data(db: Session, plan: SubscriptionPlan) -> dict:
    active_users = active_subscriber_count(db, plan)
    max_users = (
        int(plan.max_users) if plan.max_users is not None else None
    )

    return {
        "id": plan.id,
        "code": plan.code,
        "name": plan.name,
        "description": plan.description or "",
        "price_idr": int(plan.price_idr),
        "token_amount": int(plan.token_amount),
        "daily_token_limit": int(plan.daily_token_limit),
        "duration_days": int(plan.duration_days),
        "memory_limit": int(getattr(plan, "memory_limit", 10) or 10),
        "max_rag_files": int(getattr(plan, "max_rag_files", 5) or 5),
        "max_upload_mb": int(getattr(plan, "max_upload_mb", 10) or 10),
        "max_automations": int(getattr(plan, "max_automations", 0) or 0),
        "telegram_access": bool(getattr(plan, "telegram_access", True)),
        "badge_label": str(getattr(plan, "badge_label", "") or ""),
        "features_summary": str(getattr(plan, "features_summary", "") or ""),
        "max_users": max_users,
        "active_users": active_users,
        "available_slots": (
            max(0, max_users - active_users)
            if max_users is not None else None
        ),
        "is_full": (
            max_users is not None and active_users >= max_users
        ),
        "sort_order": int(plan.sort_order),
        "is_active": bool(plan.is_active),
        "qris_image": plan.qris_image,
        "qris_image_url": (
            plan.qris_image if plan.qris_image and plan.qris_image.startswith("/qris/")
            else f"/api/v1/topup/packages/{plan.code}/qris"
            if plan.qris_image else None
        ),
        "has_qris": bool(plan.qris_image),
    }


@router.get("/admin/packages")
def get_admin_packages(
    admin: User = Depends(require_topup_admin),
    db: Session = Depends(get_db),
):
    plans = (
        db.query(SubscriptionPlan)
        .order_by(
            SubscriptionPlan.sort_order.asc(),
            SubscriptionPlan.name.asc(),
        )
        .all()
    )

    return {
        "packages": [
            admin_plan_data(db, plan)
            for plan in plans
        ]
    }


@router.post("/admin/packages")
def create_admin_package(
    body: PlanCreateRequest,
    admin: User = Depends(require_topup_admin),
    db: Session = Depends(get_db),
):
    existing = (
        db.query(SubscriptionPlan)
        .filter(SubscriptionPlan.code == body.code)
        .first()
    )

    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail="Kode paket sudah digunakan.",
        )

    plan = SubscriptionPlan(**body.model_dump())

    try:
        db.add(plan)
        db.commit()
        db.refresh(plan)

        return {
            "message": "Paket berhasil ditambahkan.",
            "package": admin_plan_data(db, plan),
        }
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Kode paket sudah digunakan.",
        )
    except Exception:
        db.rollback()
        raise


@router.patch("/admin/packages/{code}")
def update_admin_package(
    code: str,
    body: PlanUpdateRequest,
    admin: User = Depends(require_topup_admin),
    db: Session = Depends(get_db),
):
    plan = (
        db.query(SubscriptionPlan)
        .filter(SubscriptionPlan.code == code)
        .with_for_update()
        .first()
    )

    if plan is None:
        raise HTTPException(
            status_code=404,
            detail="Paket tidak ditemukan.",
        )

    changes = body.model_dump(exclude_unset=True)

    if not changes:
        raise HTTPException(
            status_code=400,
            detail="Tidak ada perubahan paket yang dikirim.",
        )

    for field, value in changes.items():
        if field != "max_users" and value is None:
            raise HTTPException(
                status_code=422,
                detail=f"Nilai {field} tidak boleh kosong.",
            )

    for field, value in changes.items():
        setattr(plan, field, value)

    if "daily_token_limit" in changes:
        db.query(UserSubscription).filter(
            UserSubscription.plan_id == plan.id,
            UserSubscription.status == "active",
            UserSubscription.current_period_end > wit_now(),
        ).update(
            {"daily_token_limit": int(plan.daily_token_limit)},
            synchronize_session=False,
        )

    try:
        db.commit()
        db.refresh(plan)

        return {
            "message": "Paket berhasil diperbarui.",
            "package": admin_plan_data(db, plan),
        }
    except Exception:
        db.rollback()
        raise


@router.post("/admin/packages/{code}/sync-subscribers")
def sync_package_to_active_subscribers(
    code: str,
    admin: User = Depends(require_topup_admin),
    db: Session = Depends(get_db),
):
    """Sinkronkan batas harian dan kuota paket standar ke seluruh pelanggan aktif paket ini."""
    from datetime import datetime
    from app.models.subscription import UserSubscription

    plan = (
        db.query(SubscriptionPlan)
        .filter(SubscriptionPlan.code == code)
        .first()
    )
    if plan is None:
        raise HTTPException(status_code=404, detail="Paket tidak ditemukan.")

    now_utc = datetime.utcnow()
    active_subs = (
        db.query(UserSubscription)
        .filter(
            UserSubscription.plan_id == plan.id,
            UserSubscription.status == "active",
            UserSubscription.current_period_end > now_utc,
        )
        .all()
    )

    for sub in active_subs:
        sub.daily_token_limit = int(plan.daily_token_limit)

    db.commit()
    return {
        "ok": True,
        "updated_count": len(active_subs),
        "message": (
            f"Standar kuota paket {plan.name} (batas harian {int(plan.daily_token_limit):,} token, "
            f"{int(getattr(plan, 'memory_limit', 10) or 10)} memori, {int(getattr(plan, 'max_rag_files', 5) or 5)} dok RAG) "
            f"berhasil disinkronkan ke {len(active_subs)} pelanggan aktif."
        ),
    }


@router.post("/admin/packages/{code}/qris")
async def upload_package_qris(
    code: str,
    image: UploadFile = File(...),
    admin: User = Depends(require_topup_admin),
    db: Session = Depends(get_db),
):
    plan = (
        db.query(SubscriptionPlan)
        .filter(SubscriptionPlan.code == code)
        .with_for_update()
        .first()
    )

    if plan is None:
        raise HTTPException(status_code=404, detail="Paket tidak ditemukan.")

    content = await image.read(MAX_QRIS_SIZE + 1)

    try:
        if not content:
            raise HTTPException(status_code=400, detail="File QRIS kosong.")

        if len(content) > MAX_QRIS_SIZE:
            raise HTTPException(
                status_code=413,
                detail="Ukuran gambar QRIS maksimal 5 MB.",
            )

        detected = next(
            (
                details
                for signature, details in ALLOWED_QRIS.items()
                if content.startswith(signature)
            ),
            None,
        )

        if detected is None:
            raise HTTPException(
                status_code=400,
                detail="Format QRIS harus berupa gambar PNG atau JPG yang valid.",
            )

        extension, media_type = detected
        PACKAGE_QRIS_DIR.mkdir(parents=True, exist_ok=True)

        filename = f"{uuid.uuid4().hex}{extension}"
        destination = PACKAGE_QRIS_DIR / filename

        try:
            destination.write_bytes(content)
            plan.qris_image = filename
            db.commit()
            db.refresh(plan)
        except Exception:
            db.rollback()
            destination.unlink(missing_ok=True)
            raise

        return {
            "message": "QRIS paket berhasil diunggah.",
            "package": admin_plan_data(db, plan),
        }
    finally:
        await image.close()


@router.get("/packages/{code}/qris")
def get_package_qris(
    code: str,
    db: Session = Depends(get_db),
):
    plan = (
        db.query(SubscriptionPlan)
        .filter(
            SubscriptionPlan.code == code,
            SubscriptionPlan.is_active.is_(True),
        )
        .first()
    )

    if plan is None or not plan.qris_image:
        raise HTTPException(status_code=404, detail="QRIS paket tidak tersedia.")

    filename = plan.qris_image

    # QRIS lama menggunakan file statis frontend /qris/.
    if filename.startswith("/qris/") or Path(filename).name != filename:
        raise HTTPException(status_code=404, detail="QRIS paket tidak tersedia.")

    qris_path = PACKAGE_QRIS_DIR / filename

    if not qris_path.is_file() or qris_path.parent != PACKAGE_QRIS_DIR:
        raise HTTPException(status_code=404, detail="File QRIS tidak ditemukan.")

    media_type = (
        "image/png" if qris_path.suffix.lower() == ".png"
        else "image/jpeg" if qris_path.suffix.lower() in {".jpg", ".jpeg"}
        else "application/octet-stream"
    )

    return FileResponse(path=qris_path, media_type=media_type)


@router.get("/packages")
def get_packages(db: Session = Depends(get_db)):
    plans = (
        db.query(SubscriptionPlan)
        .filter(SubscriptionPlan.is_active.is_(True))
        .order_by(SubscriptionPlan.sort_order.asc(), SubscriptionPlan.name.asc())
        .all()
    )

    packages = []

    for plan in plans:
        active_users = active_subscriber_count(db, plan)
        max_users = (
            int(plan.max_users) if plan.max_users is not None else None
        )
        is_full = (
            max_users is not None and active_users >= max_users
        )

        packages.append({
            "code": plan.code,
            "name": plan.name,
            "description": plan.description or "",
            "amount_idr": int(plan.price_idr),
            "token_amount": int(plan.token_amount),
            "daily_token_limit": int(plan.daily_token_limit),
            "duration_days": int(plan.duration_days),
            "memory_limit": int(getattr(plan, "memory_limit", 10) or 10),
            "max_rag_files": int(getattr(plan, "max_rag_files", 5) or 5),
            "max_upload_mb": int(getattr(plan, "max_upload_mb", 10) or 10),
            "max_automations": int(getattr(plan, "max_automations", 0) or 0),
            "telegram_access": bool(getattr(plan, "telegram_access", True)),
            "badge_label": str(getattr(plan, "badge_label", "") or ""),
            "features_summary": str(getattr(plan, "features_summary", "") or ""),
            "max_users": max_users,
            "active_users": active_users,
            "available_slots": (
                max(0, max_users - active_users)
                if max_users is not None else None
            ),
            "is_full": is_full,
            "qris_image_url": (
                plan.qris_image if plan.qris_image and plan.qris_image.startswith("/qris/")
                else f"/api/v1/topup/packages/{plan.code}/qris"
                if plan.qris_image else None
            ),
            "has_qris": bool(plan.qris_image),
        })

    return {"packages": packages}


@router.post("/requests")
async def create_topup_request(
    package_code: str = Form(...),
    proof: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    package_code = package_code.strip().lower()
    canonical_package_code = PLAN_CODE_ALIASES.get(
        package_code, package_code
    )

    plan = (
        db.query(SubscriptionPlan)
        .filter(
            SubscriptionPlan.code == canonical_package_code,
            SubscriptionPlan.is_active.is_(True),
        )
        .first()
    )

    if plan is None:
        raise HTTPException(
            status_code=400,
            detail="Paket Top Up tidak tersedia atau sudah dinonaktifkan.",
        )

    if not plan.qris_image:
        raise HTTPException(
            status_code=400,
            detail="QRIS untuk paket ini belum tersedia.",
        )

    active_users = active_subscriber_count(db, plan)

    if (
        plan.max_users is not None
        and active_users >= int(plan.max_users)
    ):
        raise HTTPException(
            status_code=409,
            detail="Kapasitas paket sudah penuh. Silakan pilih paket lain.",
        )

    content = await proof.read(MAX_PROOF_SIZE + 1)
    if not content:
        raise HTTPException(
            status_code=400,
            detail="File bukti pembayaran kosong.",
        )

    if len(content) > MAX_PROOF_SIZE:
        raise HTTPException(
            status_code=413,
            detail="Ukuran bukti pembayaran maksimal 5 MB.",
        )

    extension = next(
        (
            ext
            for signature, ext in ALLOWED_PROOFS.items()
            if content.startswith(signature)
        ),
        None,
    )

    if extension is None:
        raise HTTPException(
            status_code=400,
            detail="Format bukti harus JPG, PNG, atau PDF yang valid.",
        )

    user_dir = PROOF_DIR / str(user.id)
    user_dir.mkdir(parents=True, exist_ok=True)

    filename = f"{uuid.uuid4().hex}{extension}"
    destination = user_dir / filename

    try:
        destination.write_bytes(content)

        item = TopUpRequest(
            id=str(uuid.uuid4()),
            user_id=user.id,
            package_code=canonical_package_code,
            amount_idr=int(plan.price_idr),
            token_amount=int(plan.token_amount),
            payment_method="qris",
            proof_file=filename,
            status="pending",
        )

        db.add(item)
        db.commit()
        db.refresh(item)

        auto_outcome: dict | None = None
        try:
            from app.services.topup_auto_verifier import run_auto_topup_verification
            auto_outcome = await run_auto_topup_verification(db=db, user=user, plan=plan, item=item)
        except Exception:
            auto_outcome = None

        if not (isinstance(auto_outcome, dict) and auto_outcome.get("handled")):
            try:
                await notify_admin_new_topup(user, plan, item)
            except Exception:
                pass

        db.refresh(item)
        response_msg = (
            str(auto_outcome.get("message"))
            if isinstance(auto_outcome, dict) and auto_outcome.get("message")
            else "Pengajuan Top Up berhasil dikirim dan menunggu verifikasi admin."
        )
        return {
            "message": response_msg,
            "request": request_data(item),
        }

    except Exception:
        db.rollback()
        destination.unlink(missing_ok=True)
        raise

    finally:
        await proof.close()


@router.get("/requests")
def get_my_topup_requests(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    items = (
        db.query(TopUpRequest)
        .filter(TopUpRequest.user_id == user.id)
        .order_by(TopUpRequest.created_at.desc())
        .limit(100)
        .all()
    )

    return {"requests": [request_data(item) for item in items]}


@router.get("/admin/requests")
def get_admin_topup_requests(
    status_filter: Literal["pending", "approved", "rejected", "all"] = "pending",
    admin: User = Depends(require_topup_admin),
    db: Session = Depends(get_db),
):
    query = (
        db.query(TopUpRequest, User)
        .join(User, User.id == TopUpRequest.user_id)
    )

    if status_filter != "all":
        query = query.filter(TopUpRequest.status == status_filter)

    rows = (
        query.order_by(TopUpRequest.created_at.desc())
        .limit(200)
        .all()
    )

    return {
        "requests": [
            {
                **request_data(item),
                "user_id": item.user_id,
                "user_name": account.full_name,
                "user_email": account.email,
            }
            for item, account in rows
        ]
    }


@router.get("/admin/requests/{request_id}/proof")
def get_admin_topup_proof(
    request_id: str,
    admin: User = Depends(require_topup_admin),
    db: Session = Depends(get_db),
):
    item = (
        db.query(TopUpRequest)
        .filter(TopUpRequest.id == request_id)
        .first()
    )

    if item is None:
        raise HTTPException(status_code=404, detail="Pengajuan tidak ditemukan.")

    if Path(item.proof_file).name != item.proof_file:
        raise HTTPException(status_code=404, detail="Bukti pembayaran tidak ditemukan.")

    user_dir = PROOF_DIR / str(item.user_id)
    proof_path = user_dir / item.proof_file

    if not proof_path.is_file() or proof_path.parent != user_dir:
        raise HTTPException(status_code=404, detail="Bukti pembayaran tidak ditemukan.")

    media_types = {
        ".jpg": "image/jpeg",
        ".png": "image/png",
        ".pdf": "application/pdf",
    }

    return FileResponse(
        path=proof_path,
        media_type=media_types.get(proof_path.suffix.lower(), "application/octet-stream"),
        filename=proof_path.name,
    )


def process_topup_review_decision(
    db: Session,
    request_id: str,
    decision: Literal["approved", "rejected"],
    reviewed_by_id: str | None = None,
    admin_note: str = "",
) -> dict:
    try:
        # Urutan lock: User -> Wallet -> TopUpRequest -> SubscriptionPlan.
        initial = (
            db.query(TopUpRequest.user_id)
            .filter(TopUpRequest.id == request_id)
            .first()
        )

        if initial is None:
            raise HTTPException(
                status_code=404,
                detail="Pengajuan Top Up tidak ditemukan.",
            )

        user_id = initial[0]

        if _lock_user(db, user_id) is None:
            raise HTTPException(
                status_code=404,
                detail="Pengguna tidak ditemukan.",
            )

        wallet = _get_wallet(db, user_id)

        item = (
            db.query(TopUpRequest)
            .filter(TopUpRequest.id == request_id)
            .with_for_update()
            .first()
        )

        if item is None:
            raise HTTPException(
                status_code=404,
                detail="Pengajuan Top Up tidak ditemukan.",
            )

        if item.status != "pending":
            raise HTTPException(
                status_code=409,
                detail=f"Pengajuan sudah diproses dengan status {item.status}.",
            )

        subscription_changed = False
        subscription_note = ""
        plan = None

        if decision == "approved":
            legacy_code = item.package_code.strip().lower()
            canonical_code = PLAN_CODE_ALIASES.get(
                legacy_code, legacy_code
            )

            plan = (
                db.query(SubscriptionPlan)
                .filter(SubscriptionPlan.code == canonical_code)
                .with_for_update()
                .first()
            )

            if plan is None:
                raise HTTPException(
                    status_code=409,
                    detail="Paket pada pengajuan tidak ditemukan.",
                )

            if not plan.is_active:
                raise HTTPException(
                    status_code=409,
                    detail="Paket sudah dinonaktifkan. Pengajuan belum dapat disetujui.",
                )

            now_wit = wit_now()

            active_rows = (
                db.query(UserSubscription)
                .filter(
                    UserSubscription.user_id == user_id,
                    UserSubscription.status == "active",
                )
                .order_by(UserSubscription.current_period_start.desc())
                .all()
            )

            current_subscription = next(
                (
                    row for row in active_rows
                    if row.current_period_start <= now_wit
                    and row.current_period_end > now_wit
                ),
                None,
            )

            should_activate = current_subscription is None

            if current_subscription is not None:
                current_plan = (
                    db.query(SubscriptionPlan)
                    .filter(
                        SubscriptionPlan.id == current_subscription.plan_id
                    )
                    .first()
                )

                current_order = (
                    int(current_plan.sort_order)
                    if current_plan is not None else 99
                )

                if int(plan.sort_order) > current_order:
                    should_activate = True

            if should_activate and plan.max_users is not None:
                active_count = active_subscriber_count(db, plan)

                if active_count >= int(plan.max_users):
                    raise HTTPException(
                        status_code=409,
                        detail=(
                            "Kapasitas paket sudah penuh. "
                            "Pengajuan tetap pending dan saldo tidak berubah."
                        ),
                    )

            credited_tokens = int(item.token_amount)
            wallet.topup_balance += credited_tokens

            db.add(
                TokenTransaction(
                    id=str(uuid.uuid4()),
                    user_id=user_id,
                    transaction_type="topup",
                    amount=credited_tokens,
                    balance_after=int(wallet.topup_balance),
                    reference=f"topup:{item.id}",
                    description=(
                        f"Top Up QRIS disetujui: "
                        f"{item.package_code}, "
                        f"Rp{int(item.amount_idr):,}."
                    ),
                )
            )

            if should_activate:
                for old_subscription in active_rows:
                    old_subscription.status = (
                        "expired"
                        if old_subscription.current_period_end <= now_wit
                        else "replaced"
                    )

                db.add(
                    UserSubscription(
                        user_id=user_id,
                        plan_id=plan.id,
                        status="active",
                        daily_token_limit=int(plan.daily_token_limit),
                        current_period_start=now_wit,
                        current_period_end=(
                            now_wit + timedelta(days=int(plan.duration_days))
                        ),
                    )
                )

                subscription_changed = True
                subscription_note = (
                    f"Paket {plan.name} aktif selama "
                    f"{int(plan.duration_days)} hari."
                )

            elif current_subscription is not None:
                subscription_note = (
                    "Saldo Top Up ditambahkan. Paket aktif dipertahankan "
                    "karena paket yang dibeli sama atau lebih rendah."
                )

        item.status = decision
        item.admin_note = admin_note.strip()
        item.reviewed_by = reviewed_by_id
        item.reviewed_at = utc_now()

        db.commit()
        db.refresh(item)

        receipt_ready = False
        if decision == "approved":
            try:
                from app.services.billing_automation_service import generate_and_dispatch_topup_receipt
                pdf_p = generate_and_dispatch_topup_receipt(
                    db=db,
                    item=item,
                    plan_name=plan.name if plan else item.package_code.upper(),
                    balance_after=int(wallet.topup_balance),
                )
                receipt_ready = bool(pdf_p)
            except Exception:
                receipt_ready = False

        return {
            "message": (
                "Top Up disetujui dan saldo berhasil ditambahkan. "
                + subscription_note
                if decision == "approved"
                else "Pengajuan Top Up ditolak."
            ),
            "subscription_changed": subscription_changed,
            "receipt_generated": receipt_ready,
            "receipt_url": f"/api/v1/topup/requests/{item.id}/receipt" if receipt_ready else None,
            "request": request_data(item),
        }

    except Exception:
        db.rollback()
        raise


@router.post("/admin/requests/{request_id}/review")
def review_topup_request(
    request_id: str,
    body: ReviewRequest,
    admin: User = Depends(require_topup_admin),
    db: Session = Depends(get_db),
):
    return process_topup_review_decision(
        db=db,
        request_id=request_id,
        decision=body.decision,
        reviewed_by_id=admin.id,
        admin_note=body.admin_note,
    )


@router.get("/requests/{request_id}/receipt")
def download_topup_receipt(
    request_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Unduh Kwitansi Pembayaran PDF untuk transaksi Top Up yang telah disetujui."""
    from app.services.billing_automation_service import (
        RECEIPTS_DIR,
        generate_topup_receipt_pdf,
    )

    item = db.query(TopUpRequest).filter(TopUpRequest.id == request_id).first()
    if item is None:
        raise HTTPException(status_code=404, detail="Transaksi Top Up tidak ditemukan.")
    if str(item.user_id) != str(current_user.id) and current_user.role != "admin":
        raise HTTPException(status_code=403, detail="Akses ditolak.")
    if item.status != "approved":
        raise HTTPException(status_code=400, detail="Kwitansi hanya tersedia untuk transaksi yang disetujui.")

    pdf_path = RECEIPTS_DIR / f"{item.id}.pdf"
    if not pdf_path.is_file():
        owner = db.get(User, item.user_id)
        if owner is not None:
            pdf_path = generate_topup_receipt_pdf(db=db, item=item, user=owner) or pdf_path

    if not pdf_path or not pdf_path.is_file():
        raise HTTPException(status_code=404, detail="File kwitansi belum tersedia.")

    inv_no = f"INV-OMAI-{item.id[:8].upper()}"
    return FileResponse(
        path=pdf_path,
        media_type="application/pdf",
        filename=f"{inv_no}.pdf",
    )


@router.post("/webhook/payment")
async def payment_gateway_webhook(
    request: Request,
    db: Session = Depends(get_db),
):
    """Webhook otomatis Payment Gateway (Midtrans / Xendit / Tripay / HMAC-SHA256)."""
    from app.services.billing_automation_service import (
        process_payment_webhook_settlement,
        verify_payment_webhook_signature,
    )

    raw_body = await request.body()
    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Payload JSON webhook tidak valid.") from None

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Payload webhook harus berupa objek JSON.")

    valid, provider_or_err = verify_payment_webhook_signature(
        raw_body=raw_body,
        payload=payload,
        headers=dict(request.headers),
    )
    if not valid:
        raise HTTPException(status_code=403, detail=provider_or_err)

    return process_payment_webhook_settlement(db, payload, provider_or_err)


@router.post("/telegram-webhook")
async def omai_pay_telegram_webhook(
    request: Request,
    db: Session = Depends(get_db),
):
    """Webhook resmi OMAI Pay (@OmAIpay_Bot) untuk persetujuan Top Up langsung oleh Admin."""
    import html
    import os
    import secrets
    import httpx
    from fastapi import Header
    from app.models.telegram_central_link import TelegramCentralLink
    from app.services.topup_notification import build_topup_review_markup

    expected_secret = (os.getenv("TOPUP_TELEGRAM_WEBHOOK_SECRET") or "").strip()
    incoming_secret = (request.headers.get("X-Telegram-Bot-Api-Secret-Token") or "").strip()
    if not expected_secret:
        raise HTTPException(status_code=403, detail="Webhook secret OMAI Pay belum dikonfigurasi di server.")
    if not incoming_secret or not secrets.compare_digest(incoming_secret, expected_secret):
        raise HTTPException(status_code=403, detail="Webhook secret OMAI Pay tidak valid.")

    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Payload JSON tidak valid.") from None

    if not isinstance(payload, dict):
        return {"ok": True}

    bot_token = (os.getenv("TOPUP_TELEGRAM_BOT_TOKEN") or "").strip()
    allowed_admins = {
        x.strip()
        for x in (os.getenv("TOPUP_TELEGRAM_ADMIN_CHAT_ID") or "").split(",")
        if x.strip()
    }
    if not bot_token:
        return {"ok": False, "reason": "bot_token_missing"}

    async def _tg_call(client: httpx.AsyncClient, method: str, body: dict) -> dict:
        try:
            r = await client.post(f"https://api.telegram.org/bot{bot_token}/{method}", json=body)
            return r.json()
        except Exception:
            return {"ok": False}

    # 1. Tangani klik tombol inline Setujui / Tolak Top Up
    cb = payload.get("callback_query")
    if isinstance(cb, dict):
        cb_id = str(cb.get("id") or "")
        cb_data = str(cb.get("data") or "")
        sender = cb.get("from") or {}
        sender_id = str(sender.get("id") or "")
        msg = cb.get("message") or {}
        chat_id = str((msg.get("chat") or {}).get("id") or "")
        message_id = msg.get("message_id")

        async with httpx.AsyncClient(timeout=15) as client:
            if sender_id not in allowed_admins and chat_id not in allowed_admins:
                await _tg_call(client, "answerCallbackQuery", {
                    "callback_query_id": cb_id,
                    "text": "⛔ Akses ditolak: hanya Administrator OMAI Pay.",
                    "show_alert": True,
                })
                return {"ok": True, "unauthorized": True}

            if cb_data.startswith("omai_topup:"):
                parts = cb_data.split(":", 2)
                action = parts[1] if len(parts) > 1 else ""
                req_id = parts[2].strip() if len(parts) > 2 else ""

                if action not in {"approve", "reject"} or not req_id:
                    await _tg_call(client, "answerCallbackQuery", {
                        "callback_query_id": cb_id,
                        "text": "Format aksi Top Up tidak valid.",
                        "show_alert": True,
                    })
                    return {"ok": True, "invalid_action": True}

                decision: Literal["approved", "rejected"] = (
                    "approved" if action == "approve" else "rejected"
                )

                # Cari ID user admin di database untuk pencatatan reviewed_by
                admin_user_id: str | None = None
                if sender_id.isdigit():
                    link_row = (
                        db.query(TelegramCentralLink)
                        .filter(TelegramCentralLink.telegram_user_id == int(sender_id))
                        .first()
                    )
                    if link_row:
                        linked_u = db.get(User, link_row.user_id)
                        if linked_u and linked_u.role == "admin":
                            admin_user_id = linked_u.id
                if admin_user_id is None:
                    fallback_admin = (
                        db.query(User)
                        .filter(User.role == "admin", User.is_active.is_(True))
                        .order_by(User.created_at.asc())
                        .first()
                    )
                    if fallback_admin:
                        admin_user_id = fallback_admin.id

                ts_wit = wit_now().strftime("%d-%m-%Y %H:%M:%S WIT")
                try:
                    res = process_topup_review_decision(
                        db=db,
                        request_id=req_id,
                        decision=decision,
                        reviewed_by_id=admin_user_id,
                        admin_note=f"Diverifikasi via OMAI Pay Telegram ({ts_wit})",
                    )
                    status_banner = (
                        f"\n\n✅ <b>DISETUJUI</b> ({ts_wit})\n{html.escape(res['message'])}"
                        if decision == "approved"
                        else f"\n\n❌ <b>DITOLAK</b> ({ts_wit})"
                    )
                    alert_text = (
                        "✅ Top Up disetujui & saldo ditambahkan!"
                        if decision == "approved"
                        else "❌ Pengajuan Top Up ditolak."
                    )
                except HTTPException as exc:
                    detail_txt = str(exc.detail or "Gagal memproses.")
                    status_banner = f"\n\nℹ️ <b>INFO:</b> {html.escape(detail_txt)}"
                    alert_text = detail_txt[:180]

                await _tg_call(client, "answerCallbackQuery", {
                    "callback_query_id": cb_id,
                    "text": alert_text,
                    "show_alert": True,
                })

                # Perbarui tampilan pesan & hapus tombol inline
                if chat_id and message_id:
                    is_media = bool(msg.get("photo") or msg.get("document") or msg.get("caption") is not None)
                    base_raw = (msg.get("caption") if is_media else msg.get("text")) or ""
                    cleaned_base = html.escape(base_raw).replace(
                        "Status: ⏳ MENUNGGU VERIFIKASI", ""
                    ).replace("Status: MENUNGGU VERIFIKASI", "").strip()
                    updated_html = f"{cleaned_base}{status_banner}"
                    if is_media:
                        await _tg_call(client, "editMessageCaption", {
                            "chat_id": chat_id,
                            "message_id": message_id,
                            "caption": updated_html[:1024],
                            "parse_mode": "HTML",
                            "reply_markup": {"inline_keyboard": []},
                        })
                    else:
                        await _tg_call(client, "editMessageText", {
                            "chat_id": chat_id,
                            "message_id": message_id,
                            "text": updated_html[:4096],
                            "parse_mode": "HTML",
                            "reply_markup": {"inline_keyboard": []},
                        })

                return {"ok": True, "processed": decision, "request_id": req_id}

    # 2. Tangani perintah teks Admin (/start, /pending) di @OmAIpay_Bot
    message = payload.get("message")
    if isinstance(message, dict):
        chat_id = str((message.get("chat") or {}).get("id") or "")
        sender_id = str((message.get("from") or {}).get("id") or "")
        text_msg = str(message.get("text") or "").strip()

        async with httpx.AsyncClient(timeout=15) as client:
            if sender_id not in allowed_admins and chat_id not in allowed_admins:
                await _tg_call(client, "sendMessage", {
                    "chat_id": chat_id,
                    "text": "⛔ Bot ini khusus Administrator OMAI Pay.",
                })
                return {"ok": True, "unauthorized": True}

            if text_msg.startswith("/pending"):
                rows = (
                    db.query(TopUpRequest, User)
                    .join(User, User.id == TopUpRequest.user_id)
                    .filter(TopUpRequest.status == "pending")
                    .order_by(TopUpRequest.created_at.asc())
                    .limit(10)
                    .all()
                )
                if not rows:
                    await _tg_call(client, "sendMessage", {
                        "chat_id": chat_id,
                        "text": "✅ Tidak ada pengajuan Top Up yang menunggu verifikasi saat ini.",
                    })
                else:
                    for item_req, u_acc in rows:
                        amt = f"Rp {int(item_req.amount_idr):,}".replace(",", ".")
                        toks = f"{int(item_req.token_amount):,}".replace(",", ".")
                        card_html = (
                            "⏳ <b>TOP UP PENDING</b>\n\n"
                            f"<b>Nama:</b> {html.escape(u_acc.full_name or '-')}\n"
                            f"<b>Email:</b> {html.escape(u_acc.email or '-')}\n"
                            f"<b>Paket:</b> {html.escape(item_req.package_code.upper())}\n"
                            f"<b>Nominal:</b> {amt} ({toks} token)\n"
                            f"<b>ID:</b> <code>{html.escape(str(item_req.id))}</code>"
                        )
                        await _tg_call(client, "sendMessage", {
                            "chat_id": chat_id,
                            "text": card_html,
                            "parse_mode": "HTML",
                            "reply_markup": build_topup_review_markup(str(item_req.id)),
                        })
                return {"ok": True, "pending_count": len(rows)}

            if text_msg.startswith("/rekap"):
                from datetime import datetime, time, timedelta
                from zoneinfo import ZoneInfo

                wit_tz = ZoneInfo("Asia/Jayapura")
                now_wit = datetime.now(wit_tz)
                start_wit = datetime.combine(now_wit.date(), time.min, tzinfo=wit_tz)
                end_wit = start_wit + timedelta(days=1)
                start_utc_naive = start_wit.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
                end_utc_naive = end_wit.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)

                approved_rows = (
                    db.query(TopUpRequest, User)
                    .join(User, User.id == TopUpRequest.user_id)
                    .filter(
                        TopUpRequest.status == "approved",
                        TopUpRequest.reviewed_at.isnot(None),
                        TopUpRequest.reviewed_at >= start_utc_naive,
                        TopUpRequest.reviewed_at < end_utc_naive,
                    )
                    .order_by(TopUpRequest.reviewed_at.desc())
                    .limit(20)
                    .all()
                )

                total_revenue_idr = sum(int(r.amount_idr or 0) for r, _ in approved_rows)
                total_tokens_sold = sum(int(r.token_amount or 0) for r, _ in approved_rows)
                pending_cnt = int(
                    db.query(func.count(TopUpRequest.id))
                    .filter(TopUpRequest.status == "pending")
                    .scalar()
                    or 0
                )
                active_users_cnt = int(
                    db.query(func.count(User.id))
                    .filter(User.is_active.is_(True))
                    .scalar()
                    or 0
                )

                rev_fmt = f"Rp {total_revenue_idr:,}".replace(",", ".")
                tok_fmt = f"{total_tokens_sold:,}".replace(",", ".")
                tgl_label = now_wit.strftime("%d-%m-%Y WIT")

                detail_lines = []
                for req_item, u_item in approved_rows[:8]:
                    amt_item = f"Rp {int(req_item.amount_idr or 0):,}".replace(",", ".")
                    detail_lines.append(
                        f"• {html.escape(u_item.full_name or u_item.email or '-')} — <b>{amt_item}</b> ({html.escape((req_item.package_code or '').upper())})"
                    )
                rincian_txt = "\n".join(detail_lines) if detail_lines else "• Belum ada transaksi Top Up disetujui hari ini."

                rekap_html = (
                    f"📊 <b>REKAP KEUANGAN HARIAN OMAI PAY</b> ({tgl_label})\n\n"
                    f"💰 <b>Pendapatan Disetujui:</b> {rev_fmt}\n"
                    f"🧾 <b>Transaksi Disetujui:</b> {len(approved_rows)} transaksi\n"
                    f"🪙 <b>Token Terdistribusi:</b> {tok_fmt} token\n"
                    f"⏳ <b>Antrean Pending:</b> {pending_cnt}\n"
                    f"👥 <b>Pengguna Aktif:</b> {active_users_cnt} akun\n\n"
                    f"<b>Rincian Transaksi Hari Ini:</b>\n{rincian_txt}"
                )
                await _tg_call(client, "sendMessage", {
                    "chat_id": chat_id,
                    "text": rekap_html[:4096],
                    "parse_mode": "HTML",
                })
                return {"ok": True, "command": "rekap", "approved_count": len(approved_rows)}

            if text_msg.startswith("/stats"):
                from app.services.admin_observability_service import build_admin_stats_html
                stats_html = build_admin_stats_html(db)
                await _tg_call(client, "sendMessage", {
                    "chat_id": chat_id,
                    "text": stats_html[:4096],
                    "parse_mode": "HTML",
                })
                return {"ok": True, "command": "stats"}

            if text_msg.startswith("/models"):
                from app.services.admin_observability_service import build_admin_models_html
                models_html = build_admin_models_html(db)
                await _tg_call(client, "sendMessage", {
                    "chat_id": chat_id,
                    "text": models_html[:4096],
                    "parse_mode": "HTML",
                })
                return {"ok": True, "command": "models"}

            if text_msg.startswith("/topqueries"):
                from app.services.admin_observability_service import build_top_queries_html
                tq_html = build_top_queries_html()
                await _tg_call(client, "sendMessage", {
                    "chat_id": chat_id,
                    "text": tq_html[:4096],
                    "parse_mode": "HTML",
                })
                return {"ok": True, "command": "topqueries"}

            if text_msg.startswith("/setquota"):
                from app.services.admin_observability_service import admin_set_user_daily_quota
                parts = text_msg.split()
                if len(parts) < 3 or not parts[2].isdigit():
                    reply_sq = "⚠️ Format salah. Gunakan:\n<code>/setquota email@domain.com 100000</code>"
                else:
                    reply_sq = admin_set_user_daily_quota(db, parts[1], int(parts[2]))
                await _tg_call(client, "sendMessage", {
                    "chat_id": chat_id,
                    "text": reply_sq[:4096],
                    "parse_mode": "HTML",
                })
                return {"ok": True, "command": "setquota"}

            if text_msg.startswith("/autoverify"):
                import os as _os
                enabled = (_os.getenv("TOPUP_AUTO_VERIFY_ENABLED") or "true").strip().lower() in {"1", "true", "yes", "on"}
                auto_app = (_os.getenv("TOPUP_AUTO_APPROVE_ENABLED") or "true").strip().lower() in {"1", "true", "yes", "on"}
                status_ai = "AKTIF" if enabled else "NONAKTIF"
                status_dec = "AKTIF" if auto_app else "HANYA PRA-VALIDASI"
                min_c = (_os.getenv("TOPUP_MIN_CONFIDENCE") or "0.85").strip()
                v_model = (_os.getenv("OPENAI_VISION_MODEL") or _os.getenv("OPENROUTER_VISION_MODEL") or "-").strip()
                auto_ok_cnt = int(
                    db.query(func.count(TopUpRequest.id))
                    .filter(TopUpRequest.status == "approved", TopUpRequest.admin_note.ilike("%[AUTO-APPROVED%"))
                    .scalar() or 0
                )
                auto_rej_cnt = int(
                    db.query(func.count(TopUpRequest.id))
                    .filter(TopUpRequest.status == "rejected", TopUpRequest.admin_note.ilike("%[AUTO-REJECTED%"))
                    .scalar() or 0
                )
                await _tg_call(client, "sendMessage", {
                    "chat_id": chat_id,
                    "text": (
                        "🤖 <b>STATUS AUTO-VERIFIER OMAI PAY</b>\n\n"
                        f"• Verifikasi AI: <b>{status_ai}</b>\n"
                        f"• Keputusan Otomatis: <b>{status_dec}</b>\n"
                        f"• Model Vision: <code>{html.escape(v_model)}</code>\n"
                        f"• Ambang Confidence: <b>{html.escape(min_c)}</b>\n"
                        f"• Disetujui Otomatis: <b>{auto_ok_cnt}</b> transaksi\n"
                        f"• Ditolak Otomatis: <b>{auto_rej_cnt}</b> transaksi\n\n"
                        "Gunakan <code>/verify</code> untuk memproses ulang seluruh antrean pending."
                    ),
                    "parse_mode": "HTML",
                })
                return {"ok": True, "command": "autoverify"}

            if text_msg.startswith("/verify"):
                from app.services.topup_auto_verifier import run_auto_topup_verification
                parts_v = text_msg.split(maxsplit=1)
                target_id = parts_v[1].strip() if len(parts_v) == 2 else ""
                q_pend = (
                    db.query(TopUpRequest, User)
                    .join(User, User.id == TopUpRequest.user_id)
                    .filter(TopUpRequest.status == "pending")
                )
                if target_id:
                    q_pend = q_pend.filter(TopUpRequest.id == target_id)
                pending_list = q_pend.order_by(TopUpRequest.created_at.asc()).limit(10).all()
                if not pending_list:
                    await _tg_call(client, "sendMessage", {
                        "chat_id": chat_id,
                        "text": "ℹ️ Tidak ada pengajuan Top Up pending yang ditemukan untuk diverifikasi.",
                    })
                    return {"ok": True, "command": "verify", "count": 0}
                for req_obj, usr_obj in pending_list:
                    c_code = PLAN_CODE_ALIASES.get(req_obj.package_code.strip().lower(), req_obj.package_code.strip().lower())
                    pln_obj = db.query(SubscriptionPlan).filter(SubscriptionPlan.code == c_code).first()
                    if pln_obj:
                        await run_auto_topup_verification(db=db, user=usr_obj, plan=pln_obj, item=req_obj)
                return {"ok": True, "command": "verify", "count": len(pending_list)}

            if text_msg.startswith("/start"):
                pending_total = (
                    db.query(func.count(TopUpRequest.id))
                    .filter(TopUpRequest.status == "pending")
                    .scalar()
                ) or 0
                await _tg_call(client, "sendMessage", {
                    "chat_id": chat_id,
                    "text": (
                        "💳 <b>OMAI Pay Admin Bot Aktif (Mode Verifikasi Otomatis)</b>\n\n"
                        f"Chat ID Admin: <code>{html.escape(chat_id)}</code>\n"
                        f"Antrean Top Up Pending: <b>{int(pending_total)}</b>\n\n"
                        "Setiap bukti Top Up baru diverifikasi otomatis oleh AI (nominal, status, waktu, dan anti-duplikat).\n"
                        "• Bukti valid langsung disetujui &amp; saldo ditambahkan.\n"
                        "• Bukti tidak valid ditolak otomatis.\n"
                        "• Bukti meragukan dikirim ke sini dengan tombol tinjauan manual.\n\n"
                        "Perintah: /autoverify | /verify | /pending | /rekap"
                    ),
                    "parse_mode": "HTML",
                })
                return {"ok": True, "started": True}

    return {"ok": True}
