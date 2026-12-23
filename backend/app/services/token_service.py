"""Layanan terpusat untuk reservasi dan pemakaian token ONE MASTER AI."""

import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.subscription import TokenWallet, TokenTransaction
from app.models.token_reservation import TokenReservation
from app.models.token_reservation_result import TokenReservationResult
from app.models.token_usage import TokenUsage
from app.models.user import User
from app.services.quota_service import daily_token_usage

WIT = ZoneInfo("Asia/Jayapura")
RESERVATION_TIMEOUT_MINUTES = 10


def wit_now() -> datetime:
    """Waktu WIT tanpa informasi timezone untuk kolom periode langganan."""
    return datetime.now(WIT).replace(tzinfo=None)


def utc_now() -> datetime:
    """Waktu UTC-naive untuk kolom timestamp database."""
    return datetime.now(timezone.utc).replace(tzinfo=None)



def _lock_user(db: Session, user_id: str) -> User | None:
    """Kunci baris pengguna untuk menyerialisasi transaksi token per user."""
    return (
        db.query(User)
        .filter(User.id == user_id)
        .with_for_update()
        .first()
    )


def _get_wallet(db: Session, user_id: str) -> TokenWallet:
    wallet = (
        db.query(TokenWallet)
        .filter(TokenWallet.user_id == user_id)
        .with_for_update()
        .first()
    )

    if wallet is None:
        db.execute(
            pg_insert(TokenWallet)
            .values(user_id=user_id, topup_balance=0)
            .on_conflict_do_nothing(index_elements=[TokenWallet.user_id])
        )
        wallet = (
            db.query(TokenWallet)
            .filter(TokenWallet.user_id == user_id)
            .with_for_update()
            .first()
        )

    if wallet is None:
        raise RuntimeError("Wallet pengguna gagal dibuat atau ditemukan.")

    return wallet



def record_direct_usage(
    db: Session,
    user: User,
    *,
    skill: str,
    prompt_tokens: int,
    completion_tokens: int,
    total_tokens: int,
    model: str | None = None,
    reference: str | None = None,
    description: str = "",
) -> TokenUsage:
    """Catat pemakaian non-reservasi sekaligus potong saldo dan ledger."""
    locked_user = _lock_user(db, user.id)
    if locked_user is None:
        raise HTTPException(status_code=404, detail="Akun pengguna tidak ditemukan.")

    wallet = _get_wallet(db, locked_user.id)
    now = utc_now()
    billed = max(0, int(total_tokens or 0))
    wallet.topup_balance = int(wallet.topup_balance or 0) - billed
    wallet.updated_at = now

    usage = TokenUsage(
        user_id=locked_user.id,
        skill=skill,
        prompt_tokens=int(prompt_tokens or 0),
        completion_tokens=int(completion_tokens or 0),
        total_tokens=billed,
        package_tokens=0,
        reservation_id=None,
        model=model,
        created_at=now,
    )
    db.add(usage)

    tx_reference = (reference or f"direct:{uuid.uuid4()}").strip()[:100]
    db.add(
        TokenTransaction(
            id=str(uuid.uuid4()),
            user_id=locked_user.id,
            transaction_type="usage",
            amount=-billed,
            balance_after=int(wallet.topup_balance),
            reference=tx_reference,
            description=(
                description
                or f"Pemakaian AI langsung: {billed} token "
                f"(prompt={usage.prompt_tokens}, completion={usage.completion_tokens})."
            ),
            reservation_id=None,
            created_at=now,
        )
    )
    return usage


def reserve_tokens(
    db: Session,
    user: User,
    estimated_tokens: int,
    reference: str,
    description: str = "",
    *,
    estimated_prompt_tokens: int | None = None,
    requested_output_tokens: int = 4096,
) -> TokenReservation | None:
    """
    Reservasi kapasitas harian dan saldo Top Up.

    max_output_tokens disimpan sementara pada objek reservasi untuk
    membatasi output provider tanpa menambah kolom database.
    Pemanggil lama tetap dapat menggunakan signature sebelumnya.
    """

    if user.status != "active" or not user.is_active:
        raise HTTPException(status_code=403, detail="Akun belum aktif.")

    try:
        estimated_tokens = int(estimated_tokens)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Estimasi token tidak valid.")

    if estimated_tokens <= 0:
        raise HTTPException(
            status_code=400,
            detail="Estimasi token harus lebih dari nol.",
        )

    try:
        requested_output_tokens = int(requested_output_tokens)
        if estimated_prompt_tokens is not None:
            estimated_prompt_tokens = int(estimated_prompt_tokens)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=400,
            detail="Estimasi prompt atau batas output tidak valid.",
        )

    if requested_output_tokens <= 0:
        raise HTTPException(
            status_code=400,
            detail="Batas output token harus lebih dari nol.",
        )

    if (
        estimated_prompt_tokens is not None
        and estimated_prompt_tokens < 0
    ):
        raise HTTPException(
            status_code=400,
            detail="Estimasi prompt tidak valid.",
        )

    now_utc = utc_now()

    try:
        locked_user = _lock_user(db, user.id)
        if locked_user is None:
            raise HTTPException(status_code=404, detail="Pengguna tidak ditemukan.")

        db.refresh(locked_user)

        if locked_user.status != "active" or not locked_user.is_active:
            raise HTTPException(status_code=403, detail="Akun belum aktif.")

        # Kunci wallet terlebih dahulu agar pemeriksaan saldo dan kuota
        # dilakukan terhadap saldo yang sama selama reservasi.
        wallet = _get_wallet(db, locked_user.id)
        is_admin_user = getattr(locked_user, "role", "") == "admin"
        topup_available = 10**12 if is_admin_user else int(wallet.topup_balance or 0)

        if topup_available < 0:
            debt = abs(topup_available)
            raise HTTPException(
                status_code=429,
                detail=(
                    f"Saldo Top Up Anda negatif (utang {debt} token). "
                    "Silakan Top Up atau minta Admin menambahkan saldo "
                    "sebelum menggunakan AI kembali."
                ),
            )

        daily_limit, daily_used = daily_token_usage(db, locked_user)

        if daily_limit is None:
            raise RuntimeError("Batas kuota pengguna tidak valid.")

        if not is_admin_user and topup_available <= 0 and int(daily_limit or 0) <= 0:
            from app.models.subscription import UserSubscription
            from app.models.topup import TopUpRequest

            has_any_sub = (
                db.query(UserSubscription.id)
                .filter(UserSubscription.user_id == locked_user.id)
                .first()
                is not None
            )
            has_any_approved_topup = (
                db.query(TopUpRequest.id)
                .filter(
                    TopUpRequest.user_id == locked_user.id,
                    TopUpRequest.status == "approved",
                )
                .first()
                is not None
            )
            has_any_credit = (
                db.query(TokenTransaction.id)
                .filter(
                    TokenTransaction.user_id == locked_user.id,
                    TokenTransaction.amount > 0,
                )
                .first()
                is not None
            )
            if not (has_any_sub or has_any_approved_topup or has_any_credit):
                raise HTTPException(
                    status_code=429,
                    detail=(
                        "Akun Anda belum memiliki paket aktif maupun saldo token. "
                        "Silakan lakukan Top Up terlebih dahulu untuk mulai menggunakan ONE MASTER AI."
                    ),
                )

        daily_remaining = 10**12 if is_admin_user else max(0, daily_limit - daily_used)

        # Mode baru: prompt dan output dihitung terpisah agar output
        # provider tidak melampaui kapasitas harian maupun saldo Top Up.
        if estimated_prompt_tokens is not None:
            prompt_reserve = estimated_prompt_tokens

            daily_output_capacity = daily_remaining - prompt_reserve
            wallet_output_capacity = topup_available - prompt_reserve

            if daily_output_capacity <= 0:
                raise HTTPException(
                    status_code=429,
                    detail=(
                        "Sisa batas harian tidak mencukupi untuk estimasi "
                        f"prompt {prompt_reserve} token. Sisa batas: "
                        f"{daily_remaining} token."
                    ),
                )

            if wallet_output_capacity <= 0:
                raise HTTPException(
                    status_code=429,
                    detail=(
                        "Saldo Top Up tidak mencukupi untuk estimasi prompt "
                        f"{prompt_reserve} token. Saldo tersedia: "
                        f"{max(0, topup_available)} token."
                    ),
                )

            allowed_output_tokens = min(
                requested_output_tokens,
                daily_output_capacity,
                wallet_output_capacity,
            )
            reserved_daily = prompt_reserve + allowed_output_tokens
            reserved_topup = reserved_daily

        else:
            # Kompatibilitas untuk pemanggil lama yang hanya memberikan
            # estimasi total tanpa rincian prompt dan output.
            if estimated_tokens > daily_remaining:
                raise HTTPException(
                    status_code=429,
                    detail=(
                        "Batas pemakaian token harian tidak mencukupi. "
                        f"Sisa batas hari ini: {daily_remaining} token; "
                        f"estimasi permintaan: {estimated_tokens} token."
                    ),
                )

            if topup_available < estimated_tokens:
                shortage = estimated_tokens - max(0, topup_available)
                raise HTTPException(
                    status_code=429,
                    detail=(
                        "Saldo Top Up tidak mencukupi. "
                        f"Saldo tersedia: {max(0, topup_available)} token; "
                        f"Kekurangan: {shortage} token."
                    ),
                )

            allowed_output_tokens = min(
                requested_output_tokens,
                estimated_tokens,
            )
            reserved_daily = estimated_tokens
            reserved_topup = estimated_tokens

        # Batas harian hanya membatasi pemakaian.
        # Seluruh token tetap berasal dari saldo Top Up.
        wallet.topup_balance -= reserved_topup

        reservation = TokenReservation(
            id=str(uuid.uuid4()),
            user_id=locked_user.id,
            subscription_id=None,
            reserved_topup=reserved_topup,
            reserved_daily=reserved_daily,
            actual_tokens=0,
            status="pending",
            reference=reference,
            description=description,
            expires_at=now_utc + timedelta(
                minutes=RESERVATION_TIMEOUT_MINUTES
            ),
        )

        db.add(reservation)

        if reserved_topup > 0:
            db.add(
                TokenTransaction(
                    id=str(uuid.uuid4()),
                    user_id=locked_user.id,
                    transaction_type="reserve",
                    amount=-reserved_topup,
                    balance_after=int(wallet.topup_balance),
                    reference=reference,
                    reservation_id=reservation.id,
                    description=(
                        f"Reservasi AI: {reserved_daily} token paket harian, "
                        f"{reserved_topup} token Top Up."
                    ),
                )
            )

        db.commit()
        db.refresh(reservation)
        try:
            from app.services import metrics_service as metrics

            metrics.inc("reservations_created")
            metrics.inc("reserved_tokens_total", float(reserved_topup))
        except Exception:
            pass

        # Atribut sementara ini tidak disimpan ke database.
        # Pemanggil meneruskannya ke batas output provider.
        reservation.max_output_tokens = allowed_output_tokens
        return reservation

    except Exception:
        db.rollback()
        raise


def cancel_reservation(
    db: Session,
    reservation_id: str,
    *,
    allow_needs_review: bool = False,
) -> None:
    """Batalkan reservasi dan kembalikan saldo Top Up tepat satu kali."""

    try:
        reservation_info = (
            db.query(TokenReservation.user_id)
            .filter(TokenReservation.id == reservation_id)
            .first()
        )

        if reservation_info is None:
            db.rollback()
            if allow_needs_review:
                raise HTTPException(
                    status_code=404,
                    detail="Reservasi tidak ditemukan.",
                )
            return

        user_id = reservation_info[0]
        if _lock_user(db, user_id) is None:
            db.rollback()
            if allow_needs_review:
                raise HTTPException(
                    status_code=404,
                    detail="Pengguna reservasi tidak ditemukan.",
                )
            return

        reservation = (
            db.query(TokenReservation)
            .filter(
                TokenReservation.id == reservation_id,
                TokenReservation.user_id == user_id,
            )
            .with_for_update()
            .first()
        )

        if reservation is None:
            db.rollback()
            if allow_needs_review:
                raise HTTPException(
                    status_code=404,
                    detail="Reservasi tidak ditemukan.",
                )
            return

        allowed_statuses = {"pending"}
        if allow_needs_review:
            allowed_statuses.add("needs_review")

        if reservation.status not in allowed_statuses:
            db.rollback()
            if allow_needs_review:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "Hanya reservasi pending atau needs_review "
                        "yang dapat dibatalkan."
                    ),
                )
            return

        # Jangan refund jika bukti hasil AI sudah tersimpan,
        # termasuk bukti dengan data token yang belum lengkap.
        stored_result = (
            db.query(TokenReservationResult.reservation_id)
            .filter(
                TokenReservationResult.reservation_id == reservation_id
            )
            .first()
        )
        if stored_result is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Bukti hasil AI sudah tersimpan. Reservasi tidak "
                    "boleh dibatalkan atau direfund."
                ),
            )

        wallet = _get_wallet(db, reservation.user_id)

        topup_refund = int(reservation.reserved_topup or 0)
        wallet.topup_balance += topup_refund

        reservation.status = "cancelled"
        reservation.completed_at = utc_now()

        if topup_refund > 0:
            db.add(
                TokenTransaction(
                    id=str(uuid.uuid4()),
                    user_id=reservation.user_id,
                    transaction_type="refund",
                    amount=topup_refund,
                    balance_after=int(wallet.topup_balance),
                    reference=reservation.reference,
                    reservation_id=reservation.id,
                    description=(
                        f"Refund reservasi: {topup_refund} token Top Up "
                        "dikembalikan."
                    ),
                )
            )

        db.commit()
        try:
            from app.services import metrics_service as metrics

            metrics.inc("reservations_cancelled")
            metrics.inc("cancelled_refund_tokens_total", float(topup_refund))
        except Exception:
            pass

    except Exception:
        db.rollback()
        raise


def purge_expired_token_reservations(db: Session) -> int:
    """Batalkan reservasi pending yang kadaluarsa dan tidak punya bukti
    hasil AI, lalu refund cadangan Top Up. Reservasi needs_review sengaja
    ditahan untuk pemeriksaan Admin (tidak direfund otomatis).
    Mengembalikan jumlah reservasi yang dibatalkan."""
    now = utc_now()
    cutoff = now - timedelta(minutes=RESERVATION_TIMEOUT_MINUTES)

    expired = (
        db.query(TokenReservation)
        .filter(
            TokenReservation.status == "pending",
            (
                (TokenReservation.expires_at.isnot(None)
                 & (TokenReservation.expires_at < now))
                | (TokenReservation.expires_at.is_(None)
                   & (TokenReservation.created_at < cutoff))
            ),
        )
        .all()
    )

    purged = 0
    for res in expired:
        # Lewati kalau sudah ada bukti hasil AI (ditangani di alur lain).
        has_result = (
            db.query(TokenReservationResult)
            .filter(TokenReservationResult.reservation_id == res.id)
            .first()
        )
        if has_result is not None:
            continue

        wallet = _get_wallet(db, res.user_id)
        topup_refund = int(res.reserved_topup or 0)
        wallet.topup_balance += topup_refund

        res.status = "cancelled"
        res.completed_at = now

        if topup_refund > 0:
            db.add(
                TokenTransaction(
                    id=str(uuid.uuid4()),
                    user_id=res.user_id,
                    transaction_type="refund",
                    amount=topup_refund,
                    balance_after=int(wallet.topup_balance),
                    reference=res.reference,
                    reservation_id=res.id,
                    description=(
                        f"Refund reservasi kadaluarsa: {topup_refund} token "
                        "Top Up dikembalikan otomatis."
                    ),
                )
            )

        purged += 1

    if purged > 0:
        db.commit()
        try:
            from app.services import metrics_service as metrics

            metrics.inc("reservations_expired_cancelled", float(purged))
        except Exception:
            pass

    return purged


def complete_reservation(
    db: Session,
    reservation_id: str,
    actual_tokens: int,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    skill: str = "general",
    model: str | None = None,
    *,
    allow_needs_review: bool = False,
    allow_cancelled: bool = False,
) -> None:
    """Settlement idempotent dengan pemisahan kuota paket dan Top Up."""

    actual_tokens = max(0, int(actual_tokens))
    prompt_tokens = max(0, int(prompt_tokens))
    completion_tokens = max(0, int(completion_tokens))

    try:
        reservation_info = (
            db.query(TokenReservation.user_id)
            .filter(TokenReservation.id == reservation_id)
            .first()
        )

        if reservation_info is None:
            raise HTTPException(
                status_code=409,
                detail="Reservasi tidak ditemukan.",
            )

        user_id = reservation_info[0]

        locked_user = _lock_user(db, user_id)
        if locked_user is None:
            raise HTTPException(
                status_code=404,
                detail="Pengguna reservasi tidak ditemukan.",
            )

        reservation = (
            db.query(TokenReservation)
            .filter(
                TokenReservation.id == reservation_id,
                TokenReservation.user_id == user_id,
            )
            .with_for_update()
            .first()
        )

        if reservation is None:
            raise HTTPException(
                status_code=409,
                detail="Reservasi tidak ditemukan.",
            )

        reserved_daily = int(reservation.reserved_daily or 0)
        reserved_topup = int(reservation.reserved_topup or 0)

        # Semua token aktual dihitung ke batas harian dan ditagihkan
        # ke saldo Top Up untuk semua pengguna termasuk admin.
        package_tokens = actual_tokens
        topup_actual = actual_tokens

        if reservation.status == "completed":
            usage = (
                db.query(TokenUsage)
                .filter(TokenUsage.reservation_id == reservation_id)
                .first()
            )
            transaction = (
                db.query(TokenTransaction)
                .filter(
                    TokenTransaction.reservation_id == reservation_id,
                    TokenTransaction.transaction_type == "usage",
                )
                .first()
            )

            settlement_matches = (
                usage is not None
                and transaction is not None
                and usage.user_id == user_id
                and transaction.user_id == user_id
                and transaction.transaction_type == "usage"
                and int(reservation.actual_tokens or 0) == actual_tokens
                and int(usage.total_tokens) == actual_tokens
                and int(usage.package_tokens or 0) == package_tokens
                and int(usage.prompt_tokens) == prompt_tokens
                and int(usage.completion_tokens) == completion_tokens
                and int(transaction.amount) == -topup_actual
            )

            if settlement_matches:
                db.rollback()
                return

            raise HTTPException(
                status_code=409,
                detail=(
                    "Reservasi sudah selesai, tetapi bukti settlement "
                    "tidak cocok. Tidak dilakukan pemotongan ulang."
                ),
            )

        allowed_statuses = {"pending"}
        if allow_needs_review:
            allowed_statuses.add("needs_review")
        if allow_cancelled:
            allowed_statuses.add("cancelled")

        if reservation.status not in allowed_statuses:
            raise HTTPException(
                status_code=409,
                detail="Status reservasi tidak diizinkan untuk settlement.",
            )

        wallet = _get_wallet(db, user_id)

        # Jika reservasi sudah berstatus cancelled, saldo cadangan sudah dikembalikan
        # saat pembatalan sehingga tidak boleh direfund ulang.
        effective_reserved_topup = 0 if reservation.status == "cancelled" else reserved_topup
        topup_refund = max(0, effective_reserved_topup - topup_actual)
        extra = max(0, topup_actual - effective_reserved_topup)

        # Settlement selalu membukukan seluruh pemakaian aktual.
        # Jika kelebihan reservasi melampaui saldo, selisih menjadi utang.
        # Top Up atau kredit Admin berikutnya akan melunasi utang tersebut.
        wallet.topup_balance += topup_refund - extra

        reservation.actual_tokens = actual_tokens
        reservation.status = "completed"
        reservation.completed_at = utc_now()

        db.add(
            TokenUsage(
                user_id=user_id,
                skill=skill,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=actual_tokens,
                package_tokens=package_tokens,
                reservation_id=reservation.id,
                model=model,
                created_at=utc_now(),
            )
        )

        db.add(
            TokenTransaction(
                id=str(uuid.uuid4()),
                user_id=user_id,
                transaction_type="usage",
                amount=-topup_actual,
                balance_after=int(wallet.topup_balance),
                reference=reservation.reference,
                description=(
                    f"Pemakaian aktual AI: {actual_tokens} token; "
                    f"paket harian: {package_tokens}; "
                    f"Top Up: {topup_actual}; "
                    f"refund Top Up: {topup_refund}; "
                    f"kelebihan reservasi: {extra}."
                ),
                reservation_id=reservation.id,
            )
        )

        db.commit()
        try:
            from app.services import metrics_service as metrics

            metrics.inc("reservation_settlements")
            metrics.inc("settlement_reserved_tokens_total", float(effective_reserved_topup))
            metrics.inc("settled_tokens_total", float(topup_actual))
            if topup_refund > 0:
                metrics.inc("settlement_refund_tokens_total", float(topup_refund))
            if extra > 0:
                metrics.inc("settlement_overage_count")
                metrics.inc("settlement_overage_tokens_total", float(extra))
        except Exception:
            pass

    except Exception:
        db.rollback()
        raise
