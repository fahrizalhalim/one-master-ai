import asyncio
import hashlib
import os
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from cryptography.fernet import Fernet
from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Request,
)
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.core.config import (
    TELEGRAM_ENCRYPTION_KEY,
    TELEGRAM_WEBHOOK_BASE_URL,
)
from app.models.database import get_db
from app.models.conversation import Conversation, Message
from app.models.rate_limit import LoginRateLimitAttempt
from app.models.telegram_account import TelegramAccount
from app.models.telegram_rate_limit import TelegramRateLimit
from app.models.telegram_update import TelegramUpdate
from app.models.token_usage import TokenUsage
from app.models.token_reservation import TokenReservation
from app.models.token_reservation_result import TokenReservationResult
from app.models.user import User
from app.api.routes_files import (
    ALLOWED_EXT,
    MAX_SIZE,
    TEXT_EXTENSIONS,
    _user_dir,
    _validate_upload_content,
    extract_text,
)
from app.services._max_upload_mb import get_user_max_upload_mb
from app.services.storage_service import (
    calculate_storage_usage,
    get_storage_policy,
    user_storage_lock,
)
from app.services.workspace_service import (
    WorkspaceError,
    _validated_user_dir,
    find_file_by_id,
    _unlink_workspace_file,
)
from app.services.master_agent import (
    master_agent_stream,
    prepare_master_prompt,
    ProviderCallError,
)
# Resolusi balasan angka ("1") sama persis dengan web chat (kasus opsi bernomor).
from app.api.routes_chat import (
    _build_bounded_conversation_history,
    _is_figure_review_request,
    _iterate_stream_pieces,
    _latest_document_file_id,
    _mark_reservation_needs_review,
    _pending_file_expired,
    _pending_option_bound,
    _resolve_numbered_option_reply,
    _resolve_numbered_option_reply_ex,
)
from app.services.token_service import (
    reserve_tokens,
    cancel_reservation,
    complete_reservation,
    record_direct_usage,
    utc_now,
)
from app.services.token_counter import estimate_image_tokens, estimate_tokens
from app.services.audio_transcription_service import TranscriptionPolicyError
from app.services.conversion_limits import ConversionBusyError


router = APIRouter(prefix="/api/v1/telegram", tags=["telegram"])

# Ekstensi yang dapat diekstrak teksnya untuk dibaca AI.
TEXT_EXTRACT_EXT = {".pdf", ".docx", ".txt", ".md", ".7z", ".rar", ".parquet", ".gz", ".dwg"} | TEXT_EXTENSIONS
# Paritas allowlist web (poin 5b): bot akun hanya menerima ekstensi yang
# sama dengan upload web (ALLOWED_EXT routes_files: dokumen/gambar/media/
# teks terdaftar) dan isi divalidasi magic-byte terhadap ekstensinya.
# ".sh" termasuk di dalamnya sebagai teks yang hanya dibaca, tidak pernah
# dieksekusi. Helper dipakai sebelum unduh (fail-fast) dan sesudah bytes
# tiba (validasi isi) agar perilaku identik dengan jalur web.
def _check_telegram_ext(ext: str) -> None:
    if ext not in ALLOWED_EXT:
        raise ValueError("Jenis file tidak diizinkan untuk disimpan.")


def _validate_telegram_file(ext: str, content: bytes) -> None:
    _check_telegram_ext(ext)
    try:
        _validate_upload_content(ext, content)
    except HTTPException as exc:
        raise ValueError(str(exc.detail)) from exc
# Ekstensi default untuk media Telegram non-dokumen.
_MEDIA_EXT = {
    "photo": ".jpg",
    "video": ".mp4",
    "animation": ".gif",
    "audio": ".mp3",
    "voice": ".ogg",
}

# Rate limit pesan AI per chat (B-TG1): maksimal 10 pesan AI dalam 60 detik.
TELEGRAM_RATE_LIMIT_MAX = 10
TELEGRAM_RATE_LIMIT_WINDOW_SECONDS = 60


def _check_telegram_rate_limit(db: Session, chat_id: int) -> str | None:
    """Periksa rate limit pesan AI per chat_id secara atomik.

    Mengembalikan pesan penolakan bila melebihi batas, None bila masih
    diizinkan. Baris dikunci dengan SELECT ... FOR UPDATE; bila dua
    permintaan pertama membuat baris baru bersamaan, pihak yang kalah
    mengulang dengan baris yang sudah terkunci.
    """
    now = utc_now()
    for _ in range(3):
        row = (
            db.query(TelegramRateLimit)
            .filter(TelegramRateLimit.chat_id == chat_id)
            .with_for_update()
            .first()
        )

        if row is None:
            row = TelegramRateLimit(
                chat_id=chat_id,
                count=1,
                window_start=now,
                updated_at=now,
            )
            db.add(row)
            try:
                db.commit()
                return None
            except IntegrityError:
                db.rollback()
                continue

        # Reset jendela bila sudah lewat batas waktu.
        if (
            row.window_start is None
            or (now - row.window_start).total_seconds()
            > TELEGRAM_RATE_LIMIT_WINDOW_SECONDS
        ):
            row.count = 1
            row.window_start = now
            row.updated_at = now
            db.commit()
            return None

        if row.count >= TELEGRAM_RATE_LIMIT_MAX:
            sisa = int(
                TELEGRAM_RATE_LIMIT_WINDOW_SECONDS
                - (now - row.window_start).total_seconds()
            )
            db.rollback()
            return (
                f"Terlalu banyak permintaan AI. Silakan tunggu sekitar "
                f"{max(1, sisa)} detik sebelum mencoba lagi."
            )

        row.count += 1
        row.updated_at = now
        db.commit()
        return None

    return (
        "Sistem sedang sibuk memeriksa batas permintaan. "
        "Silakan coba lagi beberapa saat lagi."
    )


def _extract_media(message: dict) -> dict | None:
    """Normalisasi pesan media Telegram (document/photo/video/audio/voice/
    animation) menjadi dict berisi file_id, file_name, file_size, ext."""
    if not isinstance(message, dict):
        return None

    doc = message.get("document")
    if isinstance(doc, dict) and doc.get("file_id"):
        name = Path(str(doc.get("file_name") or "dokumen")).name[:120] or "dokumen"
        return {
            "file_id": doc.get("file_id"),
            "file_name": name,
            "file_size": doc.get("file_size"),
            "ext": Path(name).suffix.lower(),
        }

    for key, ext in _MEDIA_EXT.items():
        media = message.get(key)
        if key == "photo":
            media = (
                max(media, key=lambda s: s.get("file_size") or 0)
                if isinstance(media, list) and media
                else None
            )
        if not isinstance(media, dict) or not media.get("file_id"):
            continue
        name = f"{key}_{str(media.get('file_id'))[:12]}{ext}"
        return {
            "file_id": media.get("file_id"),
            "file_name": name,
            "file_size": media.get("file_size"),
            "ext": ext,
        }

    return None


def _validate_declared_file_size(declared_size) -> int:
    """Validasi ukuran file yang dilaporkan Telegram (wajib int positif)."""
    if (
        isinstance(declared_size, bool)
        or not isinstance(declared_size, int)
        or declared_size < 1
    ):
        raise ValueError("Ukuran dokumen harus lebih dari 0.")
    return declared_size


async def _download_telegram_document(
    token: str,
    document: dict,
    user_id: str,
    db: Session,
    replace_file_id: str | None = None,
) -> tuple[str, str, str, int]:
    """Unduh, periksa kuota, dan simpan file Telegram secara aman."""
    telegram_file_id = document.get("file_id")
    declared_size = _validate_declared_file_size(document.get("file_size"))
    original_name = str(document.get("file_name") or "dokumen")[:120]
    ext = str(document.get("ext") or Path(original_name).suffix.lower())

    if not isinstance(telegram_file_id, str) or not telegram_file_id:
        raise ValueError("Identitas dokumen Telegram tidak valid.")

    # Batas ukuran: audio & video terpisah, non-media mengikuti paket langganan
    from app.services.audio_transcription_service import (
        ALL_AUDIO_EXTENSIONS,
        MEDIA_EXTENSIONS,
        TELEGRAM_AUDIO_MAX_BYTES,
        TELEGRAM_AUDIO_MAX_MB,
        TELEGRAM_PUBLIC_API_MAX_BYTES,
        TELEGRAM_VIDEO_MAX_BYTES,
        TELEGRAM_VIDEO_MAX_MB,
        VIDEO_EXTENSIONS,
        check_transcription_rate_limit,
    )
    if ext in VIDEO_EXTENSIONS:
        effective_max = TELEGRAM_VIDEO_MAX_BYTES
        effective_mb = TELEGRAM_VIDEO_MAX_MB
    elif ext in ALL_AUDIO_EXTENSIONS:
        effective_max = TELEGRAM_AUDIO_MAX_BYTES
        effective_mb = TELEGRAM_AUDIO_MAX_MB
    else:
        max_plan_mb = get_user_max_upload_mb(db, user_id)
        effective_max = min(max_plan_mb * 1024 * 1024, TELEGRAM_PUBLIC_API_MAX_BYTES)
        effective_mb = max_plan_mb

    if declared_size > effective_max:
        raise ValueError(f"Ukuran dokumen maksimal {effective_mb} MB.")

    _check_telegram_ext(ext)

    if ext in MEDIA_EXTENSIONS:
        check_transcription_rate_limit(str(user_id), db)

    async with httpx.AsyncClient(timeout=30.0) as client:
        meta_response = await client.post(
            f"https://api.telegram.org/bot{token}/getFile",
            json={"file_id": telegram_file_id},
        )

        if meta_response.status_code != 200:
            raise ValueError("Telegram gagal menyiapkan dokumen.")

        meta = meta_response.json()
        file_path = (meta.get("result") or {}).get("file_path")

        if (
            not meta.get("ok")
            or not isinstance(file_path, str)
            or not file_path
            or ".." in Path(file_path).parts
            or Path(file_path).is_absolute()
        ):
            raise ValueError("Lokasi dokumen Telegram tidak valid.")

        file_url = f"https://api.telegram.org/file/bot{token}/{file_path}"
        chunks = []
        total_size = 0

        async with client.stream("GET", file_url) as response:
            if response.status_code != 200:
                raise ValueError("Gagal mengunduh dokumen dari Telegram.")

            async for chunk in response.aiter_bytes():
                total_size += len(chunk)
                if total_size > effective_max:
                    raise ValueError(f"Ukuran dokumen melebihi {effective_mb} MB.")
                chunks.append(chunk)

    if total_size == 0:
        raise ValueError("Dokumen yang dikirim kosong.")

    content = b"".join(chunks)

    # Paritas web: validasi magic-byte isi terhadap ekstensi sebelum disimpan
    # (sebelumnya hanya bila ekstensi termasuk ALLOWED_EXT; kini semua file
    # yang lolos allowlist wajib lolos validasi isi juga).
    _validate_telegram_file(ext, content)

    local_id = secrets.token_hex(6)
    user_dir = _user_dir(user_id)

    with user_storage_lock(user_id):
        user = db.get(User, user_id)
        if user is None:
            raise ValueError("Akun pengguna tidak ditemukan.")

        policy = get_storage_policy(db, user)

        if not policy.get("upload_allowed", True):
            status = policy.get("status")
            if status == "no_topup":
                raise ValueError(
                    "Media penyimpanan belum aktif. Silakan lakukan Top Up paket terlebih dahulu."
                )
            if status == "upload_locked":
                raise ValueError(
                    "Upload terkunci karena masa tenggang paket telah berakhir. "
                    "File lama tetap dapat diakses."
                )
            if status == "purge_due":
                raise ValueError(
                    "Masa penyimpanan paket telah berakhir. "
                    "Silakan lakukan Top Up sebelum mengunggah file."
                )
            raise ValueError(
                "Upload belum diizinkan karena status langganan belum tersedia."
            )

        if replace_file_id:
            old_originals = [
                path for path in user_dir.glob(f"{replace_file_id}.*")
                if path.is_file()
                and not path.is_symlink()
                and not path.name.endswith((".name.txt", ".extract.txt"))
            ]
            if len(old_originals) != 1:
                raise ValueError(
                    "File lama tidak ditemukan atau identitasnya tidak valid. "
                    "File lama tidak diubah."
                )

        used = calculate_storage_usage(
            user_dir,
            exclude_file_id=replace_file_id,
        )
        quota = policy.get("quota_bytes")

        if quota is not None and used + total_size > quota:
            remaining = max(0, quota - used)
            raise ValueError(
                "Kuota penyimpanan tidak mencukupi. "
                f"Sisa kapasitas: {remaining / 1_000_000:.3f} MB; "
                f"ukuran file baru: {total_size / 1_000_000:.3f} MB."
            )

        target_id = replace_file_id or local_id
        stage_original = user_dir / f".stage-{local_id}{ext}"
        stage_extract = user_dir / f".stage-{local_id}.extract.txt"
        stage_name = user_dir / f".stage-{local_id}.name.txt"

        staged = [stage_original, stage_extract, stage_name]
        backups = []
        installed = []

        try:
            stage_original.write_bytes(content)

            if ext in TEXT_EXTRACT_EXT or ext in MEDIA_EXTENSIONS:
                try:
                    extracted = await asyncio.to_thread(
                        extract_text, stage_original, ext
                    )
                except (TranscriptionPolicyError, ConversionBusyError):
                    from app.services import metrics_service as metrics

                    metrics.inc("extraction_failures")
                    raise
                except Exception:
                    from app.services import metrics_service as metrics

                    metrics.inc("extraction_failures")
                    extracted = ""
            else:
                extracted = ""

            if ext in MEDIA_EXTENSIONS and extracted.strip():
                from app.services.transcription_billing import bill_transcript_text

                bill_user = db.get(User, user_id)
                if bill_user is not None:
                    try:
                        bill_transcript_text(
                            db,
                            bill_user,
                            extracted,
                            reference=(
                                f"transcribe-tg:{user_id}:{target_id}:{local_id}"
                            ),
                        )
                    except Exception:
                        try:
                            db.rollback()
                        except Exception:
                            pass
                        extracted = ""
            stage_extract.write_text(extracted, encoding="utf-8")
            stage_name.write_text(original_name, encoding="utf-8")

            if replace_file_id:
                old_files = [
                    path for path in user_dir.glob(f"{replace_file_id}.*")
                    if path.is_file()
                ]

                for old_path in old_files:
                    backup_path = user_dir / (
                        f".backup-{local_id}-{old_path.name}"
                    )
                    os.replace(old_path, backup_path)
                    backups.append((backup_path, old_path))

            final_files = [
                (stage_original, user_dir / f"{target_id}{ext}"),
                (stage_extract, user_dir / f"{target_id}.extract.txt"),
                (stage_name, user_dir / f"{target_id}.name.txt"),
            ]

            for staged_path, final_path in final_files:
                os.replace(staged_path, final_path)
                installed.append(final_path)

        except Exception as original_error:
            rollback_errors = []

            for path in installed:
                try:
                    path.unlink(missing_ok=True)
                except OSError as exc:
                    rollback_errors.append(f"hapus {path.name}: {exc}")

            for backup_path, old_path in reversed(backups):
                if backup_path.exists():
                    try:
                        os.replace(backup_path, old_path)
                    except OSError as exc:
                        rollback_errors.append(
                            f"pulihkan {backup_path.name}: {exc}"
                        )

            for path in staged:
                try:
                    path.unlink(missing_ok=True)
                except OSError as exc:
                    rollback_errors.append(f"bersihkan {path.name}: {exc}")

            if rollback_errors:
                raise ValueError(
                    "Update gagal dan pemulihan belum sepenuhnya berhasil. "
                    "Backup yang gagal dipulihkan tetap disimpan; "
                    "perlu pemeriksaan administrator."
                ) from original_error

            if isinstance(original_error, (TranscriptionPolicyError, ConversionBusyError)):
                raise original_error

            raise ValueError(
                "File gagal disimpan atau diperbarui. "
                "File lama telah dipulihkan."
            ) from original_error

        # Pembersihan backup dilakukan setelah file baru terpasang.
        # Kegagalan membersihkan backup tidak membatalkan file baru.
        for backup_path, _ in backups:
            try:
                backup_path.unlink(missing_ok=True)
            except OSError:
                pass

    return target_id, original_name, extracted, total_size


async def _send_telegram_document_checked(
    token: str,
    chat_id: int,
    path: Path,
    original_name: str,
) -> bool:
    """Kirim file asli melalui Telegram dan periksa hasilnya."""
    try:
        with path.open("rb") as file_handle:
            async with httpx.AsyncClient(timeout=45.0) as client:
                response = await client.post(
                    f"https://api.telegram.org/bot{token}/sendDocument",
                    data={"chat_id": str(chat_id)},
                    files={
                        "document": (
                            Path(original_name).name[:120],
                            file_handle,
                            "application/octet-stream",
                        )
                    },
                )

        if response.status_code != 200:
            return False

        return bool(response.json().get("ok"))

    except (httpx.RequestError, OSError, ValueError):
        return False


class ConnectBotRequest(BaseModel):
    bot_token: SecretStr = Field(min_length=20, max_length=256)


def get_fernet() -> Fernet:
    if not TELEGRAM_ENCRYPTION_KEY:
        raise HTTPException(
            status_code=503,
            detail="Konfigurasi enkripsi Telegram belum tersedia.",
        )

    try:
        return Fernet(TELEGRAM_ENCRYPTION_KEY.encode())
    except (ValueError, TypeError):
        raise HTTPException(
            status_code=503,
            detail="Konfigurasi enkripsi Telegram tidak valid.",
        )


def decrypt_bot_token(account: TelegramAccount) -> str:
    try:
        return get_fernet().decrypt(
            account.bot_token_encrypted.encode()
        ).decode()
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Token bot tidak dapat dibaca. Periksa konfigurasi enkripsi.",
        )


def telegram_api(token: str, method: str, **kwargs):
    try:
        response = httpx.post(
            f"https://api.telegram.org/bot{token}/{method}",
            json=kwargs,
            timeout=15.0,
        )
        data = response.json()
    except (httpx.RequestError, ValueError):
        raise HTTPException(
            status_code=502,
            detail="Tidak dapat menghubungi layanan Telegram.",
        )

    if response.status_code != 200 or not data.get("ok"):
        raise HTTPException(
            status_code=502,
            detail="Telegram gagal memproses permintaan.",
        )

    return data.get("result")


def send_telegram_message(token: str, chat_id: int, text: str):
    # Kegagalan pengiriman pesan tidak membatalkan proses linking
    # yang sudah tersimpan di database.
    try:
        httpx.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": text,
            },
            timeout=12.0,
        )
    except httpx.RequestError:
        pass


_TABLE_LINE_RE = re.compile(r"\|\s*.*\|")


def _format_for_telegram(text: str) -> str:
    """Konversi tabel markdown menjadi blok kode monospace agar rapi di Telegram.

    Telegram tidak merender tabel markdown (karakter | muncul mentah). Fungsi ini
    mendeteksi blok baris tabel dan menampilkannya sebagai kode monospace dengan
    kolom yang rata, sementara teks di luar tabel lolos tanpa perubahan.
    """
    lines = text.split("\n")
    out = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if _TABLE_LINE_RE.search(line):
            table_lines = []
            while i < len(lines) and _TABLE_LINE_RE.search(lines[i]):
                table_lines.append(lines[i])
                i += 1
            out.append(_render_table_block(table_lines))
        else:
            out.append(line)
            i += 1
    return "\n".join(out)


def _render_table_block(rows):
    cells = []
    for row in rows:
        cleaned = re.sub(r"^\s*(?:\*|-)\s*", "", row.strip())
        inner = cleaned.strip().strip("|")
        cols = [c.strip() for c in inner.split("|")]
        cells.append(cols)
    if not cells:
        return ""
    data_rows = []
    for cols in cells:
        if all(set(c) <= {":", "-", " "} for c in cols):
            continue
        data_rows.append(cols)
    if not data_rows:
        return ""
    ncols = max(len(c) for c in data_rows)
    for cols in data_rows:
        while len(cols) < ncols:
            cols.append("")
    widths = [max(len(str(r[c])) for r in data_rows) for c in range(ncols)]
    lines_out = ["```"]
    for cols in data_rows:
        padded = [str(cols[c]).ljust(widths[c]) for c in range(ncols)]
        lines_out.append(" | ".join(padded))
    lines_out.append("```")
    return "\n".join(lines_out)


def _set_telegram_commands(token: str) -> None:
    """Daftarkan daftar perintah bot ke Telegram (setMyCommands).

    Gagal secara diam-diam agar tidak memblokir aktivasi bot.
    """
    commands = [
        {"command": "start", "description": "Mulai & sambungkan akun ONE MASTER AI"},
        {"command": "help", "description": "Bantuan & daftar perintah bot"},
        {"command": "files", "description": "Lihat file yang tersimpan di akun"},
        {"command": "download", "description": "Unduh file (gunakan ID dari /files)"},
        {"command": "delete", "description": "Hapus file (gunakan ID dari /files)"},
        {"command": "update", "description": "Perbarui file (kirim file baru + caption)"},
        {"command": "saldo", "description": "Cek saldo token & penyimpanan"},
    ]
    try:
        httpx.post(
            f"https://api.telegram.org/bot{token}/setMyCommands",
            json={"commands": commands},
            timeout=12.0,
        )
    except httpx.RequestError:
        pass


@router.get("/status")
def telegram_status(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    account = (
        db.query(TelegramAccount)
        .filter(TelegramAccount.user_id == current_user.id)
        .first()
    )

    if account is None:
        return {"connected": False, "status": "not_connected"}

    link_url = None

    # User yang sudah login dapat memperoleh tautan pengaitan.
    # Jika tautan lama kedaluwarsa, buat kode baru tanpa mengganti webhook.
    if account.status == "approved" and account.telegram_owner_id is None:
        now = datetime.utcnow()
        expired = (
            account.link_code_expires_at is None
            or account.link_code_expires_at <= now
        )

        if expired or not account.link_code_encrypted or not account.link_code_hash:
            link_code = secrets.token_urlsafe(24)
            account.link_code_hash = hashlib.sha256(
                link_code.encode()
            ).hexdigest()
            account.link_code_encrypted = get_fernet().encrypt(
                link_code.encode()
            ).decode()
            account.link_code_expires_at = now + timedelta(minutes=15)
            db.commit()
        else:
            try:
                link_code = get_fernet().decrypt(
                    account.link_code_encrypted.encode()
                ).decode()
            except Exception:
                link_code = None

        if link_code:
            link_url = (
                f"https://t.me/{account.bot_username}?start={link_code}"
            )

    return {
        "connected": account.status == "active",
        "status": account.status,
        "bot_username": account.bot_username,
        "owner_linked": account.telegram_owner_id is not None,
        "link_url": link_url,
        "link_expires_at": (
            account.link_code_expires_at.isoformat()
            if link_url and account.link_code_expires_at
            else None
        ),
    }


@router.delete("/disconnect")
def disconnect_telegram(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    # Kunci akun milik pengguna agar proses penghapusan tidak
    # berjalan bersamaan dengan aktivasi akun yang sama.
    account = (
        db.query(TelegramAccount)
        .filter(TelegramAccount.user_id == current_user.id)
        .with_for_update()
        .first()
    )

    if account is None:
        raise HTTPException(
            status_code=404,
            detail="Koneksi Telegram tidak ditemukan.",
        )

    token = decrypt_bot_token(account)

    # Hapus webhook lebih dahulu. Jangan membuang update yang masih antre.
    # Jika Telegram gagal, data koneksi lokal tetap dipertahankan.
    telegram_api(
        token,
        "deleteWebhook",
        drop_pending_updates=False,
    )

    try:
        db.delete(account)
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=(
                "Webhook Telegram sudah dilepas, tetapi data koneksi "
                "gagal dihapus. Silakan ulangi proses penghapusan."
            ),
        )

    return {
        "deleted": True,
        "message": (
            "Koneksi Telegram berhasil dihapus. "
            "Bot Token belum dicabut dari BotFather."
        ),
    }


@router.post("/connect", status_code=201)
def connect_telegram_bot(
    data: ConnectBotRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not current_user.is_active or current_user.status != "active":
        raise HTTPException(
            status_code=403,
            detail="Akun harus aktif dan disetujui admin untuk menghubungkan bot.",
        )

    existing_account = (
        db.query(TelegramAccount)
        .filter(TelegramAccount.user_id == current_user.id)
        .first()
    )
    if existing_account:
        raise HTTPException(
            status_code=409,
            detail="Akun ini sudah memiliki data bot Telegram. Putuskan koneksi lama terlebih dahulu.",
        )

    bot_token = data.bot_token.get_secret_value().strip()
    if not bot_token:
        raise HTTPException(status_code=422, detail="Bot Token tidak boleh kosong.")

    token_hash = hashlib.sha256(bot_token.encode()).hexdigest()

    duplicate_token = (
        db.query(TelegramAccount)
        .filter(TelegramAccount.bot_token_hash == token_hash)
        .first()
    )
    if duplicate_token:
        raise HTTPException(
            status_code=409,
            detail="Bot Token tersebut sudah terhubung ke akun ONE MASTER AI lain.",
        )

    try:
        response = httpx.get(
            f"https://api.telegram.org/bot{bot_token}/getMe",
            timeout=12.0,
        )
        telegram_data = response.json()
    except (httpx.TimeoutException, httpx.RequestError, ValueError):
        raise HTTPException(
            status_code=502,
            detail="Tidak dapat memvalidasi bot ke Telegram. Silakan coba lagi.",
        )

    if response.status_code != 200 or not telegram_data.get("ok"):
        raise HTTPException(
            status_code=400,
            detail="Bot Token ditolak Telegram atau tidak valid.",
        )

    bot_info = telegram_data.get("result") or {}
    bot_id = bot_info.get("id")
    bot_username = bot_info.get("username")

    if (
        not isinstance(bot_id, int)
        or not isinstance(bot_username, str)
        or not bot_username
        or bot_info.get("is_bot") is not True
    ):
        raise HTTPException(
            status_code=502,
            detail="Telegram memberikan identitas bot yang tidak valid.",
        )

    duplicate_bot = (
        db.query(TelegramAccount)
        .filter(TelegramAccount.bot_id == bot_id)
        .first()
    )
    if duplicate_bot:
        raise HTTPException(
            status_code=409,
            detail="Bot Telegram tersebut sudah terhubung ke akun lain.",
        )

    encrypted_token = get_fernet().encrypt(bot_token.encode()).decode()
    webhook_secret = secrets.token_urlsafe(32)

    account = TelegramAccount(
        user_id=current_user.id,
        bot_id=bot_id,
        bot_username=bot_username,
        bot_token_encrypted=encrypted_token,
        bot_token_hash=token_hash,
        webhook_secret=webhook_secret,
        status="pending",
    )

    db.add(account)
    try:
        db.commit()
        db.refresh(account)
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Bot atau akun sudah terhubung. Muat ulang status koneksi.",
        )

    return {
        "connected": False,
        "status": account.status,
        "bot_username": account.bot_username,
        "message": (
            "Bot berhasil divalidasi dan token disimpan secara terenkripsi. "
            "Webhook dan pengaitan pemilik belum diaktifkan."
        ),
    }


def activate_telegram_account(
    db: Session,
    account: TelegramAccount,
    *,
    approve_pending: bool = False,
):
    """Pasang webhook dan siapkan tautan pengaitan pemilik bot."""
    if account.status not in ("pending", "approved"):
        raise HTTPException(
            status_code=409,
            detail="Status permohonan Telegram tidak dapat diaktifkan.",
        )

    if account.status == "pending" and not approve_pending:
        raise HTTPException(
            status_code=409,
            detail="Bot harus disetujui administrator sebelum aktivasi.",
        )

    if account.telegram_owner_id is not None:
        raise HTTPException(
            status_code=409,
            detail="Pemilik Telegram sudah terhubung.",
        )

    token = decrypt_bot_token(account)
    webhook_url = (
        f"{TELEGRAM_WEBHOOK_BASE_URL}/api/v1/telegram/webhook/{account.id}"
    )

    try:
        response = httpx.get(
            f"https://api.telegram.org/bot{token}/getWebhookInfo",
            timeout=15.0,
        )
        info_data = response.json()
    except (httpx.RequestError, ValueError):
        raise HTTPException(
            status_code=502,
            detail="Gagal memeriksa webhook Telegram.",
        )

    if response.status_code != 200 or not info_data.get("ok"):
        raise HTTPException(
            status_code=502,
            detail="Telegram gagal memberikan informasi webhook.",
        )

    existing_url = (info_data.get("result") or {}).get("url") or ""

    if existing_url and existing_url != webhook_url:
        # Hanya izinkan migrasi webhook lama dari domain resmi OM.AI
        # dengan format path webhook UUID yang dikenal.
        try:
            old_parts = urlsplit(existing_url)
            current_parts = urlsplit(TELEGRAM_WEBHOOK_BASE_URL)

            old_path_prefix = "/api/v1/telegram/webhook/"
            old_id_text = (
                old_parts.path[len(old_path_prefix):]
                if old_parts.path.startswith(old_path_prefix)
                else ""
            )

            valid_old_uuid = (
                bool(old_id_text)
                and "/" not in old_id_text
                and str(uuid.UUID(old_id_text)) == old_id_text
            )

            legacy_omai_webhook = (
                current_parts.scheme == "https"
                and bool(current_parts.hostname)
                and old_parts.scheme == "https"
                and old_parts.hostname == current_parts.hostname
                and old_parts.port is None
                and old_parts.username is None
                and old_parts.password is None
                and not old_parts.query
                and not old_parts.fragment
                and valid_old_uuid
            )
        except (ValueError, TypeError):
            legacy_omai_webhook = False

        if not legacy_omai_webhook:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Bot sudah menggunakan webhook lain. "
                    "Webhook lama tidak diubah demi keamanan."
                ),
            )

    link_code = secrets.token_urlsafe(24)
    account.link_code_hash = hashlib.sha256(
        link_code.encode()
    ).hexdigest()
    account.link_code_encrypted = get_fernet().encrypt(
        link_code.encode()
    ).decode()
    account.link_code_expires_at = datetime.utcnow() + timedelta(minutes=15)
    account.last_error = None

    if approve_pending:
        account.status = "approved"

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Kode pengaitan gagal disimpan.",
        )

    try:
        telegram_api(
            token,
            "setWebhook",
            url=webhook_url,
            secret_token=account.webhook_secret,
            allowed_updates=["message", "edited_message"],
            drop_pending_updates=False,
        )
    except HTTPException:
        account.link_code_hash = None
        account.link_code_encrypted = None
        account.link_code_expires_at = None
        account.last_error = "set_webhook_failed"

        if approve_pending:
            account.status = "pending"

        db.commit()
        raise

    # Daftarkan perintah bot agar muncul di menu pencetakan Telegram.
    _set_telegram_commands(token)

    return {
        "status": "waiting_for_owner",
        "bot_username": account.bot_username,
        "expires_in_seconds": 900,
        "link_url": f"https://t.me/{account.bot_username}?start={link_code}",
        "message": (
            "Webhook berhasil dipasang. Buka tautan bot dan tekan Start "
            "untuk menghubungkan akun Telegram Anda."
        ),
    }


@router.post("/activate")
def activate_telegram(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not current_user.is_active or current_user.status != "active":
        raise HTTPException(
            status_code=403,
            detail="Akun belum aktif dan disetujui administrator.",
        )

    account = (
        db.query(TelegramAccount)
        .filter(TelegramAccount.user_id == current_user.id)
        .with_for_update()
        .first()
    )

    if account is None:
        raise HTTPException(
            status_code=404,
            detail="Bot Telegram belum didaftarkan.",
        )

    return activate_telegram_account(db, account)



async def _send_telegram_message_id(
    token: str,
    chat_id: int,
    text: str,
) -> int | None:
    """Kirim pesan dan kembalikan message_id Telegram (bila berhasil)."""
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={
                    "chat_id": chat_id,
                    "text": _format_for_telegram(text)[:4000],
                },
            )
        if response.status_code != 200:
            return None
        data = response.json()
        if not data.get("ok"):
            return None
        return int((data.get("result") or {}).get("message_id") or 0) or None
    except (httpx.RequestError, ValueError, TypeError):
        return None


async def _edit_telegram_message(
    token: str,
    chat_id: int,
    message_id: int,
    text: str,
) -> bool:
    """Edit pesan lama (placeholder) menjadi jawaban final."""
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.post(
                f"https://api.telegram.org/bot{token}/editMessageText",
                json={
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "text": _format_for_telegram(text)[:4000],
                },
            )
        return response.status_code == 200 and response.json().get("ok")
    except (httpx.RequestError, ValueError):
        return False


async def _send_telegram_message_checked(
    token: str,
    chat_id: int,
    text: str,
) -> bool:
    """Kirim pesan dan periksa respons aktual Telegram."""
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={
                    "chat_id": chat_id,
                    "text": _format_for_telegram(text)[:4000],
                },
            )

        if response.status_code != 200:
            return False

        data = response.json()
        return bool(data.get("ok"))

    except (httpx.RequestError, ValueError):
        return False


async def _deliver_saved_telegram_reply(
    db: Session,
    account: TelegramAccount,
    update: TelegramUpdate,
    chat_id: int,
    token: str,
) -> bool:
    """
    Kirim jawaban yang sudah tersimpan.
    Tidak pernah memanggil AI kembali.
    """
    if account.status != "active":
        return False

    locked_update = (
        db.query(TelegramUpdate)
        .filter(TelegramUpdate.id == update.id)
        .populate_existing()
        .with_for_update()
        .first()
    )
    if locked_update is None:
        return False
    update = locked_update

    if update.status == "completed":
        return True

    if not update.assistant_message_id:
        return False

    assistant_message = db.get(Message, update.assistant_message_id)
    if assistant_message is None:
        update.status = "needs_review"
        update.error_code = "assistant_message_missing"
        db.commit()
        return False

    # Verifikasi hasil dan reservasi sebelum jawaban dikirim.
    if update.reservation_id:
        stored_result = db.get(
            TokenReservationResult,
            update.reservation_id,
        )

        if stored_result is None:
            update.status = "needs_review"
            update.error_code = "reservation_result_missing"
            db.commit()
            return False

        if stored_result.status == "needs_review":
            update.status = "needs_review"
            update.error_code = "provider_result_needs_review"
            db.commit()
            return False

        if stored_result.status not in {"received", "settled"}:
            update.status = "needs_review"
            update.error_code = "invalid_reservation_result_status"
            db.commit()
            return False

        reservation = db.get(
            TokenReservation,
            update.reservation_id,
        )

        if (
            reservation is None
            or stored_result.user_id != reservation.user_id
            or stored_result.assistant_message_id != update.assistant_message_id
        ):
            update.status = "needs_review"
            update.error_code = "reservation_result_identity_mismatch"
            db.commit()
            return False

        # Status settled hanya sah jika reservasi sudah completed.
        # Jangan melakukan settlement baru untuk hasil yang mengaku settled.
        if (
            stored_result.status == "settled"
            and reservation.status != "completed"
        ):
            update.status = "needs_review"
            update.error_code = "settled_reservation_not_completed"
            db.commit()
            return False

        # Ketiga nilai wajib tersedia. Nilai nol tetap sah.
        token_values = (
            stored_result.prompt_tokens,
            stored_result.completion_tokens,
            stored_result.total_tokens,
        )

        if any(value is None for value in token_values):
            update.status = "needs_review"
            update.error_code = "reservation_token_usage_incomplete"
            db.commit()
            return False

        # Token dari provider harus berupa integer nonnegatif.
        # Total harus konsisten dengan prompt + completion.
        valid_token_values = all(
            isinstance(value, int)
            and not isinstance(value, bool)
            and value >= 0
            for value in token_values
        )

        if not valid_token_values:
            update.status = "needs_review"
            update.error_code = "reservation_token_usage_invalid"
            db.commit()
            return False

        if stored_result.total_tokens != (
            stored_result.prompt_tokens + stored_result.completion_tokens
        ):
            update.status = "needs_review"
            update.error_code = "reservation_token_usage_mismatch"
            db.commit()
            return False

        try:
            # Fungsi ini idempotent: jika sudah completed, bukti settlement
            # diperiksa tanpa melakukan pemotongan saldo kedua kali.
            complete_reservation(
                db=db,
                reservation_id=update.reservation_id,
                actual_tokens=int(stored_result.total_tokens),
                prompt_tokens=int(stored_result.prompt_tokens),
                completion_tokens=int(stored_result.completion_tokens),
                skill=stored_result.skill,
            )

            db.refresh(reservation)

            if reservation.status != "completed":
                raise RuntimeError("Reservasi belum berstatus completed.")

            if stored_result.status == "received":
                stored_result.status = "settled"
                stored_result.settled_at = datetime.utcnow()
                db.commit()

        except Exception:
            db.rollback()
            update.status = "needs_review"
            update.error_code = "reservation_settlement_verification_failed"
            db.commit()
            return False

    # Periksa kembali status sebelum mengirim.
    db.refresh(update)
    if update.status == "completed":
        return True

    sent = await _send_telegram_message_checked(
        token,
        chat_id,
        assistant_message.content,
    )

    if not sent:
        update.status = "reply_pending"
        update.error_code = "telegram_send_failed"
        db.commit()
        return False

    update.status = "completed"
    update.error_code = None
    update.response_sent_at = datetime.utcnow()
    update.completed_at = datetime.utcnow()
    db.commit()
    return True


async def _telegram_webhook_impl(
    account_id: str,
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(
        default=None,
        alias="X-Telegram-Bot-Api-Secret-Token",
    ),
    db: Session = Depends(get_db),
):
    account = db.get(TelegramAccount, account_id)

    if account is None:
        raise HTTPException(status_code=404, detail="Webhook tidak ditemukan.")

    if (
        not x_telegram_bot_api_secret_token
        or not secrets.compare_digest(
            x_telegram_bot_api_secret_token,
            account.webhook_secret,
        )
    ):
        raise HTTPException(status_code=403, detail="Webhook secret tidak valid.")

    # Akun yang dinonaktifkan tidak boleh memproses update Telegram.
    if account.status == "disabled":
        return {"ok": True, "ignored": True, "reason": "account_disabled"}

    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Payload Telegram tidak valid.")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Payload Telegram harus berupa objek.")

    update_id = payload.get("update_id")
    if isinstance(update_id, bool) or not isinstance(update_id, int):
        raise HTTPException(status_code=400, detail="Update ID tidak valid.")

    message = payload.get("message")
    if not isinstance(message, dict):
        return {"ok": True, "ignored": True}

    sender = message.get("from")
    chat = message.get("chat")

    if not isinstance(sender, dict):
        sender = {}
    if not isinstance(chat, dict):
        chat = {}

    sender_id = sender.get("id")
    chat_id = chat.get("id")
    text = message.get("text")
    telegram_message_id = message.get("message_id")

    private_chat = (
        chat.get("type") == "private"
        and isinstance(sender_id, int)
        and not isinstance(sender_id, bool)
        and isinstance(chat_id, int)
        and not isinstance(chat_id, bool)
        and sender_id == chat_id
    )

    # Catat update terlebih dahulu. Unique constraint menjadi pagar
    # terhadap dua webhook dengan update_id yang sama.
    update = TelegramUpdate(
        id=str(uuid.uuid4()),
        account_id=account.id,
        update_id=update_id,
        telegram_message_id=(
            telegram_message_id
            if isinstance(telegram_message_id, int)
            and not isinstance(telegram_message_id, bool)
            else None
        ),
        status="processing",
    )

    db.add(update)

    try:
        db.commit()
        db.refresh(update)
    except IntegrityError:
        db.rollback()

        existing = (
            db.query(TelegramUpdate)
            .filter(
                TelegramUpdate.account_id == account.id,
                TelegramUpdate.update_id == update_id,
            )
            .first()
        )

        if existing is None:
            return {"ok": True, "duplicate": True}

        # Hanya reply_pending yang boleh dilanjutkan.
        # Status processing tidak diulang karena provider mungkin
        # sudah menerima permintaan sebelum proses sebelumnya terhenti.
        if (
            existing.status == "reply_pending"
            and private_chat
            and sender_id == account.telegram_owner_id
        ):
            token = decrypt_bot_token(account)
            delivered = await _deliver_saved_telegram_reply(
                db,
                account,
                existing,
                chat_id,
                token,
            )
            return {
                "ok": True,
                "duplicate": True,
                "reply_retried": delivered,
            }

        return {
            "ok": True,
            "duplicate": True,
            "status": existing.status,
        }

    now = datetime.utcnow()

    media = _extract_media(message)
    caption = message.get("caption")
    caption_text = caption.strip() if isinstance(caption, str) else ""

    if not private_chat or (not isinstance(text, str) and media is None):
        update.status = "completed"
        update.completed_at = now
        update.error_code = "ignored_non_private_or_unsupported_message"
        db.commit()
        return {"ok": True, "ignored": True}

    parts = text.strip().split(maxsplit=1) if isinstance(text, str) else caption_text.split(maxsplit=1)
    command = parts[0].split("@", 1)[0].lower() if parts else ""

    # Proses linking /start tetap dipisahkan dari chat AI.
    if command == "/start":
        code = parts[1].strip() if len(parts) == 2 else ""
        linked = False

        if code and len(code) <= 64:
            locked_account = (
                db.query(TelegramAccount)
                .filter(TelegramAccount.id == account_id)
                .with_for_update()
                .first()
            )

            supplied_hash = hashlib.sha256(code.encode()).hexdigest()

            valid_code = (
                locked_account is not None
                and locked_account.status == "approved"
                and locked_account.telegram_owner_id is None
                and locked_account.link_code_hash is not None
                and locked_account.link_code_expires_at is not None
                and locked_account.link_code_expires_at > now
                and secrets.compare_digest(
                    locked_account.link_code_hash,
                    supplied_hash,
                )
            )

            if valid_code:
                locked_account.telegram_owner_id = sender_id

                username = sender.get("username")
                locked_account.telegram_owner_username = (
                    username[:64] if isinstance(username, str) else None
                )

                locked_account.link_code_hash = None
                locked_account.link_code_encrypted = None
                locked_account.link_code_expires_at = None
                locked_account.status = "active"
                locked_account.last_error = None
                linked = True

        update.status = "completed"
        update.completed_at = now
        db.commit()

        if linked:
            try:
                token = decrypt_bot_token(account)
                send_telegram_message(
                    token,
                    sender_id,
                    "Akun Telegram Anda berhasil terhubung dengan ONE MASTER AI.",
                )
            except HTTPException:
                pass
        elif code:
            try:
                token = decrypt_bot_token(account)
                await _send_telegram_message_checked(
                    token,
                    sender_id,
                    "Kode tautan tidak valid atau sudah kedaluwarsa. "
                    "Minta tautan pengaitan baru kepada admin, lalu kirim ulang /start KODE.",
                )
            except HTTPException:
                pass

        return {"ok": True, "linked": linked}

    # Perintah bantu — tersedia tanpa perlu linking pemilik.
    if command == "/help":
        token = decrypt_bot_token(account)
        sent = await _send_telegram_message_checked(
            token,
            chat_id,
            (
                "📖 *BOT ONE MASTER AI — Panduan Penggunaan*\n\n"
                "*1. /start — Mulai & sambungkan akun*\n"
                "   - Jika akun Anda sudah disiapkan admin, kirim tautan pengaitan t.me/<bot>?start=<kode> (berlaku 15 menit).\n"
                "   - Setelah terhubung, kirim pesan/file apa pun untuk berobrol dengan AI.\n\n"
                "*2. /help — Tampilkan bantuan ini*\n"
                "   - Menampilkan daftar perintah dan contoh penggunaan.\n\n"
                "*3. /files — Lihat file tersimpan*\n"
                "   - Menampilkan daftar file dengan ID, nama, dan ukuran.\n\n"
                "*4. /download ID — Unduh file*\n"
                "   - Contoh: /download 1a2b3c4d\n"
                "   - Ambil ID dari hasil /files.\n\n"
                "*5. /delete ID — Hapus file*\n"
                "   - Contoh: /delete 1a2b3c4d\n"
                "   - File dihapus permanen (tidak dapat dibalik).\n\n"
                "*6. /update ID — Perbarui file*\n"
                "   - Kirim file baru sebagai balasan/caption dengan format: /update <ID>\n"
                "   - Contoh: kirim file + caption berisi /update 1a2b3c4d.\n\n"
                "*7. /saldo — Cek saldo token & penyimpanan*\n"
                "   - Menampilkan paket, kuota upload, dan pemakaian penyimpanan.\n\n"
                "*8. Obrolan AI (pesan biasa)*\n"
                "   - Kirim teks, gambar, dokumen (PDF/DOCX/XLSX/PPT), atau audio untuk dianalisis/dibuat.\n"
                "   - Bisa meminta tabel, ringkasan, surat, skripsi, presentasi, dll.\n\n"
                "Catatan: perintah file (/files, /download, /delete, /update) hanya berlaku setelah akun terhubung.\n"
                "Butuh bantuan lebih lanjut? Hubungi admin ONE MASTER AI."
            ),
        )
        update.status = "completed" if sent else "failed"
        update.error_code = None if sent else "telegram_send_failed"
        update.completed_at = datetime.utcnow()
        db.commit()
        return {"ok": True, "command": "help", "sent": sent}

    # Semua pesan AI dan data akun hanya boleh berasal dari pemilik bot aktif.
    if (
        account.status != "active"
        or account.telegram_owner_id is None
        or sender_id != account.telegram_owner_id
    ):
        update.status = "completed"
        update.completed_at = now
        update.error_code = "unauthorized_sender_or_inactive_bot"
        db.commit()
        return {"ok": True, "ignored": True}

    if command == "/saldo":
        token = decrypt_bot_token(account)
        user = db.get(User, account.user_id)
        if user is None or not user.is_active or user.status != "active":
            await _send_telegram_message_checked(
                token,
                chat_id,
                "Akun ONE MASTER AI belum aktif. Silakan hubungi admin.",
            )
            update.status = "completed"
            update.completed_at = datetime.utcnow()
            db.commit()
            return {"ok": True, "command": "saldo", "sent": True}

        from app.api.routes_files import _user_dir, calculate_storage_usage
        from app.services.storage_service import get_storage_policy

        policy = get_storage_policy(db, user)
        quota = policy.get("quota_bytes")
        udir = _user_dir(user.id)
        used = calculate_storage_usage(udir)

        quota_mb = (quota / 1_000_000) if quota else None
        used_mb = used / 1_000_000

        reply = (
            "💰 *Saldo & Penyimpanan*\n\n"
            f"Status paket: {policy.get('status', '—')}\n"
            f"Upload diizinkan: {'Ya' if policy.get('upload_allowed') else 'Tidak'}\n"
        )
        if quota_mb is not None:
            reply += f"Penyimpanan: {used_mb:.2f} / {quota_mb:.2f} MB\n"
        else:
            reply += f"Penyimpanan terpakai: {used_mb:.2f} MB (tidak terbatas)\n"

        await _send_telegram_message_checked(token, chat_id, reply)
        update.status = "completed"
        update.completed_at = datetime.utcnow()
        db.commit()
        return {"ok": True, "command": "saldo", "sent": True}

    user = db.get(User, account.user_id)

    if user is None or not user.is_active or user.status != "active":
        update.status = "failed"
        update.error_code = "user_inactive"
        update.completed_at = now
        db.commit()

        token = decrypt_bot_token(account)
        await _send_telegram_message_checked(
            token,
            chat_id,
            "Akun ONE MASTER AI belum aktif. Silakan hubungi admin.",
        )
        return {"ok": True, "error": "user_inactive"}

    # Perintah pengelolaan file tidak menggunakan AI atau token.
    if command == "/files":
        entries = []
        with user_storage_lock(user.id):
            user_dir = _user_dir(user.id)
            for path in sorted(user_dir.iterdir(), key=lambda item: item.stat().st_mtime, reverse=True):
                if not path.is_file():
                    continue
                if not path.stem.isalnum():
                    continue

                name_path = user_dir / f"{path.stem}.name.txt"
                original_name = (
                    name_path.read_text(encoding="utf-8", errors="ignore").strip()
                    if name_path.is_file()
                    else path.name
                )
                entries.append(
                    f"ID: {path.stem}\nNama: {original_name[:120]}\nUkuran: {path.stat().st_size} byte"
                )

        if entries:
            reply = "FILE ANDA (maksimal 20 terbaru):\n\n" + "\n\n".join(entries[:20])
            reply += "\n\nUnduh: /download ID_FILE · Hapus: /delete ID_FILE · Perbarui: kirim file + caption /update ID_FILE"
        else:
            reply = "Belum ada file tersimpan. Kirim file apa pun (PDF, DOCX, TXT, gambar, video, audio, ZIP, dll.) maksimal 5 MB ke bot."

        token = decrypt_bot_token(account)
        sent = await _send_telegram_message_checked(token, chat_id, reply)
        update.status = "completed" if sent else "failed"
        update.error_code = None if sent else "telegram_send_failed"
        update.completed_at = datetime.utcnow()
        db.commit()
        return {"ok": True, "command": "files", "sent": sent}

    if command == "/download":
        file_id = parts[1].strip().lower() if len(parts) == 2 else ""

        if len(file_id) != 12 or any(c not in "0123456789abcdef" for c in file_id.lower()):
            reply = "Format perintah: /download ID_FILE\nGunakan /files untuk melihat ID."
            token = decrypt_bot_token(account)
            sent = await _send_telegram_message_checked(token, chat_id, reply)
            update.status = "completed" if sent else "failed"
            update.error_code = None if sent else "telegram_send_failed"
            update.completed_at = datetime.utcnow()
            db.commit()
            return {"ok": True, "command": "download", "sent": sent}

        user_dir = _user_dir(user.id)
        matches = [
            p
            for p in user_dir.glob(f"{file_id}.*")
            if p.is_file()
            and not p.name.endswith(".name.txt")
            and not p.name.endswith(".extract.txt")
        ]

        if len(matches) != 1:
            token = decrypt_bot_token(account)
            sent = await _send_telegram_message_checked(
                token, chat_id, "File tidak ditemukan di akun Anda."
            )
            update.status = "completed" if sent else "failed"
            update.error_code = None if sent else "telegram_send_failed"
            update.completed_at = datetime.utcnow()
            db.commit()
            return {"ok": True, "command": "download", "sent": sent}

        path = matches[0]
        if path.stat().st_size > MAX_SIZE:
            reply = "File melebihi batas pengiriman 5 MB."
            token = decrypt_bot_token(account)
            sent = await _send_telegram_message_checked(token, chat_id, reply)
        else:
            name_path = user_dir / f"{file_id}.name.txt"
            original_name = (
                name_path.read_text(encoding="utf-8", errors="ignore").strip()
                if name_path.is_file()
                else path.name
            )
            token = decrypt_bot_token(account)
            sent = await _send_telegram_document_checked(
                token, chat_id, path, original_name
            )

        update.status = "completed" if sent else "failed"
        update.error_code = None if sent else "telegram_send_failed"
        update.completed_at = datetime.utcnow()
        db.commit()
        return {"ok": True, "command": "download", "sent": sent}

    if command == "/delete":
        file_id = parts[1].strip().lower() if len(parts) == 2 else ""

        if len(file_id) != 12 or any(c not in "0123456789abcdef" for c in file_id.lower()):
            reply = "Format perintah: /delete ID_FILE\nGunakan /files untuk melihat ID."
            token = decrypt_bot_token(account)
            sent = await _send_telegram_message_checked(token, chat_id, reply)
            update.status = "completed" if sent else "failed"
            update.error_code = None if sent else "telegram_send_failed"
            update.completed_at = datetime.utcnow()
            db.commit()
            return {"ok": True, "command": "delete", "sent": sent}

        with user_storage_lock(user.id):
            try:
                original = find_file_by_id(user.id, file_id)
                user_dir = _validated_user_dir(user.id)
            except WorkspaceError:
                original = None

            if original is None:
                reply = (
                    "File tidak ditemukan atau ID file tidak dapat "
                    "dipastikan. Periksa kembali perintah /files."
                )
            else:
                targets = [
                    original.parent / f"{file_id}.extract.txt",
                    original.parent / f"{file_id}.name.txt",
                    original,
                ]

                try:
                    for target in targets:
                        _unlink_workspace_file(user_dir, target)
                    reply = "File berhasil dihapus."
                except OSError:
                    reply = (
                        "Penghapusan file tidak selesai dengan aman. "
                        "Silakan hubungi administrator."
                    )
        token = decrypt_bot_token(account)
        sent = await _send_telegram_message_checked(token, chat_id, reply)
        update.status = "completed" if sent else "failed"
        update.error_code = None if sent else "telegram_send_failed"
        update.completed_at = datetime.utcnow()
        db.commit()
        return {"ok": True, "command": "delete", "sent": sent}

    if command == "/update":
        if media is None:
            reply = "Kirim file baru dengan caption /update ID_FILE.\nGunakan /files untuk melihat ID."
            token = decrypt_bot_token(account)
            sent = await _send_telegram_message_checked(token, chat_id, reply)
            update.status = "completed" if sent else "failed"
            update.error_code = None if sent else "telegram_send_failed"
            update.completed_at = datetime.utcnow()
            db.commit()
            return {"ok": True, "command": "update", "sent": sent}

        file_id = parts[1].strip().lower() if len(parts) == 2 else ""
        if len(file_id) != 12 or any(c not in "0123456789abcdef" for c in file_id.lower()):
            reply = "Format perintah: /update ID_FILE\nKirim file baru dengan caption /update ID_FILE."
            token = decrypt_bot_token(account)
            sent = await _send_telegram_message_checked(token, chat_id, reply)
            update.status = "completed" if sent else "failed"
            update.error_code = None if sent else "telegram_send_failed"
            update.completed_at = datetime.utcnow()
            db.commit()
            return {"ok": True, "command": "update", "sent": sent}

        token = decrypt_bot_token(account)
        try:
            new_id, original_name, _, file_size = await _download_telegram_document(
                token=token,
                document=media,
                user_id=user.id,
                db=db,
                replace_file_id=file_id,
            )
        except (
            ValueError,
            httpx.RequestError,
            TranscriptionPolicyError,
            ConversionBusyError,
        ) as exc:
            update.status = "failed"
            update.error_code = "telegram_document_download_failed"
            update.completed_at = datetime.utcnow()
            db.commit()
            await _send_telegram_message_checked(
                token,
                chat_id,
                (
                    str(exc)
                    if isinstance(
                        exc,
                        (
                            ValueError,
                            TranscriptionPolicyError,
                            ConversionBusyError,
                        ),
                    )
                    else "File gagal diunduh dari Telegram. Silakan coba lagi."
                ),
            )
            return {"ok": True, "status": "update_failed"}
        except Exception as exc:
            update.status = "failed"
            update.error_code = "telegram_update_processing_failed"
            update.completed_at = datetime.utcnow()
            db.commit()
            print(
                f"[telegram] /update error: {type(exc).__name__}",
                flush=True,
            )
            await _send_telegram_message_checked(
                token,
                chat_id,
                "Pembaruan file gagal diproses. File lama tidak diubah. "
                "Silakan coba lagi atau hubungi admin.",
            )
            return {"ok": True, "status": "update_failed"}

        reply = (
            f"File {new_id} berhasil diperbarui "
            f"({original_name}, {file_size} byte)."
        )
        sent = await _send_telegram_message_checked(token, chat_id, reply)
        update.status = "completed" if sent else "failed"
        update.error_code = None if sent else "telegram_send_failed"
        update.completed_at = datetime.utcnow()
        db.commit()
        return {"ok": True, "command": "update", "sent": sent}

    file_text = ""
    image_data_urls: list[str] | None = None
    figure_file_id: str | None = None
    figure_filename = ""
    figure_review_done = False

    if media is not None:
        token = decrypt_bot_token(account)

        try:
            file_id, original_name, extracted_text, file_size = (
                await _download_telegram_document(
                    token=token,
                    document=media,
                    user_id=user.id,
                    db=db,
                )
            )
        except (ValueError, httpx.RequestError, TranscriptionPolicyError, ConversionBusyError) as exc:
            update.status = "failed"
            update.error_code = "telegram_document_download_failed"
            update.completed_at = datetime.utcnow()
            db.commit()
            await _send_telegram_message_checked(
                token,
                chat_id,
                (
                    str(exc)
                    if isinstance(exc, (ValueError, TranscriptionPolicyError, ConversionBusyError))
                    else "File gagal diunduh dari Telegram. Silakan coba lagi."
                ),
            )
            return {"ok": True, "status": "document_failed"}

        caption = message.get("caption")
        user_message = (
            caption.strip()
            if isinstance(caption, str) and caption.strip()
            else "Mohon analisis dokumen yang saya kirimkan."
        )
        user_message += (
            f"\n\n[Dokumen terlampir: {original_name}; "
            f"ID file: {file_id}; ukuran: {file_size} byte]"
        )
        file_text = (
            "INSTRUKSI WAJIB ANALISIS DOKUMEN: Pengguna melampirkan dokumen "
            "terbaru di bawah ini. Fokus HANYA pada dokumen ini dan ABAIKAN "
            "dokumen/file lain dari percakapan sebelumnya.\n"
            f"Nama file: {original_name}\n\n"
            "--- AWAL DOKUMEN ---\n"
            f"{extracted_text[:12000]}\n"
            "--- AKHIR DOKUMEN ---"
        )
        # C14: video dari Telegram turut disertakan frame visualnya.
        _media_ext = Path(original_name).suffix.lower()
        if _media_ext in {".mp4", ".mov", ".mkv", ".avi", ".3gp"}:
            try:
                from app.services.video_frames_service import get_workspace_video_frames

                _video_frames = await asyncio.to_thread(
                    get_workspace_video_frames, str(user.id), file_id
                )
            except Exception:
                _video_frames = []
            if _video_frames:
                image_data_urls = _video_frames
                file_text += (
                    f"\nCATATAN VIDEO VISION: {len(_video_frames)} frame dari video terlampir "
                    "mengikuti pesan ini secara berurutan (Frame 1, Frame 2, dst.). "
                    "Gabungkan isi visual frame dengan transkrip audio pada dokumen di atas "
                    "bila membahas video ini. DILARANG mengarang isi frame yang tidak terlihat.\n"
                )
        figure_file_id = file_id
        figure_filename = original_name

    else:
        user_message = text.strip()

    if not user_message:
        update.status = "completed"
        update.completed_at = now
        db.commit()
        return {"ok": True, "ignored": True}

    # Buat atau gunakan percakapan khusus bot ini.
    conv = None
    if account.conversation_id:
        conv = db.get(Conversation, account.conversation_id)
        if conv is not None and conv.user_id != user.id:
            conv = None

    if conv is None:
        conv = Conversation(
            user_id=user.id,
            title=f"Telegram - @{account.bot_username}",
        )
        db.add(conv)
        db.flush()
        account.conversation_id = conv.id
        db.commit()
        db.refresh(conv)

    history = (
        db.query(Message)
        .filter(Message.conversation_id == conv.id)
        .order_by(Message.created_at.desc())
        .limit(10)
        .all()
    )
    history = list(reversed(history))

    # Balasan angka singkat ("1") dipetakan ke opsi jawaban asisten
    # sebelumnya — sama seperti web chat — BUKAN untuk pesan ber-caption
    # dokumen (regex hanya cocok bila seluruh pesan berupa angka).
    _raw_incoming = (user_message or "").strip().lower()
    user_message, _chosen_option, _option_source_id = _resolve_numbered_option_reply_ex(
        history, user_message
    )
    _has_pending = bool(conv and (conv.pending_file_content or conv.pending_file_id))
    if _has_pending and not media and _pending_file_expired(history):
        conv.pending_file_content = None
        conv.pending_file_name = None
        conv.pending_file_ext = None
        conv.pending_file_id = None
        db.add(conv)
        db.commit()
        _has_pending = False

    # --- Menu-first file upload flow (paritas web chat) ---
    # Jika ada file yang tertunda (pending) dan pengguna memilih opsi dari menu
    # terakhir yang masih segar, proses file pending tersebut.
    _pending_selesai = bool(
        (_chosen_option and str(_chosen_option).strip().lower().startswith("selesai"))
        or _raw_incoming in {"selesai", "batal", "batal saja", "selesai ya", "cukup", "tidak usah", "gak usah"}
    )
    if _has_pending and _pending_selesai:
        _done_name = conv.pending_file_name or "file"
        conv.pending_file_content = None
        conv.pending_file_name = None
        conv.pending_file_ext = None
        conv.pending_file_id = None
        _done_reply = (
            f"Baik, tidak ada tindakan tambahan untuk {_done_name}. "
            "File tetap tersimpan di File Saya dan dapat diproses kapan saja."
        )
        from app.models.conversation import Message as _Message
        db.add(_Message(conversation_id=conv.id, role="user", content=user_message))
        _done_msg = _Message(
            conversation_id=conv.id,
            role="assistant",
            content=_done_reply,
            skill="file_menu",
        )
        db.add(_done_msg)
        conv.updated_at = datetime.utcnow()
        db.commit()
        token = decrypt_bot_token(account)
        sent = await _send_telegram_message_checked(token, chat_id, _done_reply)
        update.status = "completed" if sent else "failed"
        update.error_code = None if sent else "telegram_send_failed"
        update.completed_at = datetime.utcnow()
        db.commit()
        return {"ok": True, "status": "file_menu_done", "sent": sent}

    _pending_bound = _pending_option_bound(history, _option_source_id)
    if _has_pending and _chosen_option and not _pending_bound:
        # Menu usang atau opsi merujuk pesan lain: jangan proses file pending.
        conv.pending_file_content = None
        conv.pending_file_name = None
        conv.pending_file_ext = None
        conv.pending_file_id = None
        db.add(conv)
        db.commit()
    elif _has_pending and _chosen_option and _pending_bound:
        from app.services.file_followups import map_option_to_instruction
        from app.services.pending_file_service import resolve_pending_content

        option_instruction = map_option_to_instruction(_chosen_option)
        _pending_doc_text = resolve_pending_content(str(user.id), conv)
        if conv.pending_file_id:
            figure_file_id = conv.pending_file_id
            figure_filename = conv.pending_file_name or figure_filename
        file_text = (
            f"{option_instruction}\n\n"
            f"Nama file: {conv.pending_file_name or 'dokumen'}\n\n"
            "--- AWAL DOKUMEN ---\n"
            f"{_pending_doc_text}\n--- AKHIR DOKUMEN ---"
        )
        conv.pending_file_content = None
        conv.pending_file_name = None
        conv.pending_file_ext = None
        conv.pending_file_id = None
        db.add(conv)
        db.commit()
    elif file_text and conv:
        # Unggahan file baru — simpan konteks, tampilkan opsi dulu, jangan proses AI segera.
        # Bila ada file pending tanpa pilihan opsi (mis. pengguna mengirim file baru
        # sebelum menutup menu sebelumnya), file baru menggantikan file pending dan
        # menu tetap ditampilkan — paritas dengan web chat Condition B.
        from app.services.file_followups import (
            build_file_followup_block,
            followup_actions,
            map_option_to_instruction,
        )
        from pathlib import Path as _Path

        attached_ext = _Path(figure_filename or "").suffix.lower()
        attached_filename = figure_filename or "file ini"
        from app.services.pending_file_service import set_pending_file

        set_pending_file(
            conv,
            file_id=figure_file_id,
            filename=attached_filename,
            extension=attached_ext,
        )
        db.add(conv)
        db.commit()

        # Kosongkan file_text agar master_agent tidak memprosesnya segera
        file_text = ""
        image_data_urls = None

        # Tampilkan opsi tindakan selanjutnya dan hentikan alur di sini
        _figure_count = 0
        _options_block = build_file_followup_block(
            attached_ext, attached_filename, user.profession or "umum", _figure_count
        )
        _actions = followup_actions(
            attached_ext, user.profession or "umum", _figure_count
        )

        from app.models.conversation import Message as _Message
        _save_msg = _Message(
            conversation_id=conv.id,
            role="user",
            content=user_message,
        )
        db.add(_save_msg)

        asst_msg = _Message(
            conversation_id=conv.id,
            role="assistant",
            content=_options_block,
            skill="file_menu",
        )
        db.add(asst_msg)
        conv.updated_at = datetime.utcnow()
        db.commit()
        db.refresh(asst_msg)

        token = decrypt_bot_token(account)
        sent = await _send_telegram_message_checked(
            token,
            chat_id,
            _options_block,
        )
        update.status = "completed" if sent else "failed"
        update.error_code = None if sent else "telegram_send_failed"
        update.completed_at = datetime.utcnow()
        db.commit()
        return {"ok": True, "status": "file_menu", "sent": sent}

    # Review gambar tertanam (paritas web): frasa "review gambar..." atau
    # balasan "1" atas opsi pasca-review teks -> ekstrak gambar dokumen
    # terakhir dan kirim ke jalur vision multi-image.
    if _is_figure_review_request(user_message):
        if figure_file_id is None:
            figure_file_id = _latest_document_file_id(str(user.id))
            figure_filename = figure_filename or "dokumen terakhir"
        if figure_file_id:
            try:
                from app.services.embedded_figures import get_workspace_figures

                _figures = await asyncio.to_thread(
                    get_workspace_figures, str(user.id), figure_file_id
                )
            except Exception:
                _figures = []
            figure_review_done = True
            if _figures:
                image_data_urls = [f["data_url"] for f in _figures if f.get("data_url")]
                _labels = "\n".join(
                    f"- Gambar {i}: {f['source']} ({f['width']}×{f['height']})"
                    for i, f in enumerate(_figures, start=1)
                )
                _fig_instruction = (
                    "INSTRUKSI WAJIB REVIEW GAMBAR TERTANAM: Pengguna meminta review "
                    "gambar/grafik/diagram yang tertanam di dalam dokumen. "
                    f"{len(_figures)} gambar terlampir mengikuti pesan ini secara berurutan.\n"
                    f"Daftar gambar:\n{_labels}\n"
                    "Untuk SETIAP gambar (sebutkan sebagai Gambar 1, Gambar 2, dst. sesuai urutan): "
                    "jelaskan isi visualnya secara akurat — jenis grafik/gambar, judul & label sumbu, "
                    "nilai/tren/angka yang terbaca, dan kesimpulan dari gambar tersebut. "
                    "DILARANG mengarang angka atau isi gambar yang tidak terlihat.\n"
                )
                file_text = f"{_fig_instruction}\n{file_text}" if file_text else _fig_instruction
            elif not file_text:
                file_text = (
                    "INSTRUKSI WAJIB: Pengguna meminta review gambar/grafik di dalam dokumen, "
                    "tetapi sistem TIDAK menemukan gambar tertanam yang cukup besar pada dokumen "
                    "terakhir. Jawab singkat dan jujur bahwa tidak ada gambar tertanam yang "
                    "terdeteksi, lalu sarankan pengguna mengirim tangkapan layar halaman/grafiknya "
                    "sebagai foto/gambar terpisah. DILARANG mengarang isi gambar apa pun.\n"
                )

    # Riwayat dibangun dengan helper yang sama seperti web chat (batas
    # 1800 char/pesan dengan potong-tengah head+tail) agar blok opsi di
    # EKOR pesan asisten dan isi yang dirujuk opsi tetap terbaca model.
    # Pemangkasan lama [:500] dari awal pesan menghilangkan ekor opsi
    # sehingga balasan angka kehilangan rujukannya (kasus nyata 15 Des:
    # opsi "Jelaskan isi gambar ini secara detail" dijawab soal lain).
    history_text = _build_bounded_conversation_history(
        history, has_file=bool(file_text), current_message=user_message
    )
    if file_text and history_text:
        history_text = (
            "Catatan konteks: riwayat berikut dapat membahas file/topik LAIN. "
            "Dokumen terlampir pada pesan ini adalah fokus utama; abaikan isi "
            "file lama di riwayat.\n" + history_text
        )

    prepared = prepare_master_prompt(
        user_message=user_message,
        profession=user.profession or "umum",
        full_name=user.full_name or "",
        history_text=history_text,
        file_text=file_text,
        user_role=user.role or "user",
    )

    estimated_prompt_tokens = max(
        1,
        estimate_tokens(prepared["prompt"])
        + estimate_image_tokens(None, image_data_urls),
    )
    requested_output_tokens = 2048
    estimated_tokens = estimated_prompt_tokens + requested_output_tokens

    # Rate limit pesan AI per chat (mencegah spam membakar token/provider).
    rate_limit_msg = _check_telegram_rate_limit(db, sender_id)
    if rate_limit_msg is not None:
        token = decrypt_bot_token(account)
        await _send_telegram_message_checked(token, chat_id, rate_limit_msg)
        update.status = "completed"
        update.completed_at = datetime.utcnow()
        db.commit()
        return {"ok": True, "error": "telegram_rate_limited"}

    reservation = None

    try:
        reservation = reserve_tokens(
            db=db,
            user=user,
            estimated_tokens=estimated_tokens,
            estimated_prompt_tokens=estimated_prompt_tokens,
            requested_output_tokens=requested_output_tokens,
            reference=f"telegram:{account.id}:{update_id}",
            description="Chat Telegram ONE MASTER AI",
        )
    except HTTPException as exc:
        update.status = "failed"
        update.error_code = f"reservation_rejected_{exc.status_code}"
        update.completed_at = datetime.utcnow()
        db.commit()

        token = decrypt_bot_token(account)
        await _send_telegram_message_checked(
            token,
            chat_id,
            str(exc.detail)[:3500],
        )
        return {"ok": True, "error": "reservation_rejected"}

    db.add(
        Message(
            conversation_id=conv.id,
            role="user",
            content=user_message,
        )
    )
    db.commit()

    _accum = ""
    _meta = None
    _ph_msg_id: int | None = None

    try:
        # Indikator "mengetik" + placeholder agar pengguna tahu bot sedang memproses.
        try:
            httpx.post(
                f"https://api.telegram.org/bot{token}/sendChatAction",
                json={"chat_id": chat_id, "action": "typing"},
                timeout=8.0,
            )
        except httpx.RequestError:
            pass

        try:
            _ph_msg_id = await _send_telegram_message_id(
                token,
                chat_id,
                "⏳ Sedang memproses pesan Anda...",
            )
        except Exception:
            _ph_msg_id = None

        # Streaming hasil bertahap: edit placeholder "Sedang memproses..."
        # seiring generate agar pengguna tahu bot aktif meski jawaban panjang.
        import time as _time

        _last_edit = 0.0
        _last_sent = 0

        async for _piece in _iterate_stream_pieces(
            master_agent_stream(
                user_message=user_message,
                profession=user.profession or "umum",
                history_text=history_text,
                file_text=file_text,
                prepared=prepared,
                model_id="default",
                max_output_tokens=(
                    reservation.max_output_tokens
                    if reservation is not None
                    else 4096
                ),
                image_data_urls=image_data_urls,
            )
        ):
            if isinstance(_piece, dict) and _piece.get("__meta__"):
                _meta = _piece
                continue
            if isinstance(_piece, str):
                _accum += _piece
                _now = _time.monotonic()
                if _ph_msg_id is not None and (
                    _now - _last_edit >= 2.0
                    or len(_accum) - _last_sent >= 60
                ):
                    await _edit_telegram_message(
                        token,
                        chat_id,
                        _ph_msg_id,
                        _accum + "...",
                    )
                    _last_edit = _now
                    _last_sent = len(_accum)

        # Akhir streaming: tampilkan jawaban final + opsi tindakan selanjutnya.
        if _meta is not None:
            _pt = max(0, int(_meta.get("prompt_tokens", 0) or 0))
            _ct = max(0, int(_meta.get("completion_tokens", 0) or 0))
            answer = _meta.get("answer", "") or _accum
            if _pt + _ct <= 0:
                _pt = max(1, estimated_prompt_tokens)
                if answer:
                    _ct = max(1, estimate_tokens(answer))
            _tt = _meta.get("total_tokens")
        else:
            if not _accum.strip():
                raise RuntimeError(
                    "Metadata pemakaian token dari provider tidak tersedia."
                )
            answer = _accum
            _pt = max(1, estimated_prompt_tokens)
            _ct = max(1, estimate_tokens(answer))
            _tt = None
        if not _tt or int(_tt) < _pt + _ct:
            _tt = _pt + _ct
        result = {
            "answer": answer,
            "skill": prepared["skill"],
            "provider_route": (_meta or {}).get("provider_route"),
            "prompt_tokens": _pt,
            "completion_tokens": _ct,
            "total_tokens": _tt,
            "model": (_meta or {}).get("model"),
            "provider": (_meta or {}).get("provider", "unknown"),
        }

    except ProviderCallError as exc:
        if reservation is not None and exc.safe_to_refund and not _accum.strip():
            try:
                cancel_reservation(db, reservation.id)
            except Exception:
                update.status = "needs_review"
                update.error_code = "safe_refund_failed"
                db.commit()
                return {"ok": True, "status": "needs_review"}

            update.status = "failed"
            update.error_code = "provider_safe_failure"
            update.completed_at = datetime.utcnow()
            db.commit()

            token = decrypt_bot_token(account)
            await _send_telegram_message_checked(
                token,
                chat_id,
                "Provider AI sedang gagal memproses permintaan. "
                "Reservasi token telah dikembalikan. Silakan coba lagi.",
            )
            return {"ok": True, "status": "failed_refunded"}

        # Tagih pemakaian aktual yang dikembalikan provider; bila usage tidak
        # tersedia pada kegagalan ambigu, tagih estimasi tiktoken agar
        # pemakaian model (termasuk model gratis) tidak bocor.
        used_pt = max(0, int(getattr(exc, "prompt_tokens", 0) or 0))
        used_ct = max(0, int(getattr(exc, "completion_tokens", 0) or 0))
        used_total = used_pt + used_ct
        answer_text = exc.answer or _accum

        if used_total <= 0:
            used_pt = max(1, estimated_prompt_tokens)
            used_ct = estimate_tokens(answer_text) if answer_text else 0
            used_total = used_pt + used_ct

        assistant_message = None
        if answer_text:
            assistant_message = Message(
                conversation_id=conv.id,
                role="assistant",
                content=answer_text,
                skill=prepared["skill"],
            )
            db.add(assistant_message)
            db.flush()

        try:
            locked_reservation = db.get(TokenReservation, reservation.id)
            if locked_reservation is not None and locked_reservation.status == "pending":
                if used_total > 0:
                    complete_reservation(
                        db=db,
                        reservation_id=reservation.id,
                        actual_tokens=used_total,
                        prompt_tokens=used_pt,
                        completion_tokens=used_ct,
                        skill=prepared["skill"],
                        model=getattr(exc, "model", None),
                    )
                    update.status = "completed"
                    update.error_code = None
                    try:
                        db.add(
                            TokenReservationResult(
                                reservation_id=reservation.id,
                                user_id=user.id,
                                assistant_message_id=(
                                    assistant_message.id
                                    if assistant_message
                                    else None
                                ),
                                response_content=answer_text,
                                skill=prepared["skill"],
                                prompt_tokens=used_pt,
                                completion_tokens=used_ct,
                                total_tokens=used_total,
                                status="settled",
                                settled_at=datetime.now(timezone.utc).replace(
                                    tzinfo=None
                                ),
                            )
                        )
                        db.commit()
                    except Exception:
                        db.rollback()
                else:
                    cancel_reservation(db, reservation.id)
                    update.status = "failed_refunded"
                    update.error_code = None
        except Exception:
            db.rollback()

        db.commit()
        return {"ok": True, "status": update.status}

    except Exception as exc:
        if reservation is not None:
            try:
                if _accum.strip():
                    used_pt = max(1, estimated_prompt_tokens)
                    used_ct = max(1, estimate_tokens(_accum))
                    used_total = used_pt + used_ct
                    assistant_message = Message(
                        conversation_id=conv.id,
                        role="assistant",
                        content=_accum,
                        skill=prepared["skill"],
                    )
                    db.add(assistant_message)
                    db.flush()
                    locked_reservation = db.get(TokenReservation, reservation.id)
                    if (
                        locked_reservation is not None
                        and locked_reservation.status == "pending"
                    ):
                        complete_reservation(
                            db=db,
                            reservation_id=reservation.id,
                            actual_tokens=used_total,
                            prompt_tokens=used_pt,
                            completion_tokens=used_ct,
                            skill=prepared["skill"],
                        )
                        try:
                            db.add(
                                TokenReservationResult(
                                    reservation_id=reservation.id,
                                    user_id=user.id,
                                    assistant_message_id=assistant_message.id,
                                    response_content=_accum,
                                    skill=prepared["skill"],
                                    prompt_tokens=used_pt,
                                    completion_tokens=used_ct,
                                    total_tokens=used_total,
                                    status="settled",
                                    settled_at=datetime.now(timezone.utc).replace(
                                        tzinfo=None
                                    ),
                                )
                            )
                            db.commit()
                        except Exception:
                            db.rollback()
                        update.status = "completed"
                        update.error_code = "provider_partial_settled"
                    else:
                        db.rollback()
                else:
                    _mark_reservation_needs_review(
                        db,
                        reservation.id,
                        f"telegram_ambiguous_{type(exc).__name__}",
                    )
                    update.status = "needs_review"
                    update.error_code = "provider_outcome_unknown"
            except Exception:
                db.rollback()
        else:
            update.status = "failed"
            update.error_code = "unexpected_admin_provider_error"

        db.commit()
        token = decrypt_bot_token(account)
        await _send_telegram_message_checked(
            token,
            chat_id,
            "Maaf, terjadi kesalahan saat memproses pesan Anda. "
            "Silakan coba lagi dalam beberapa saat.",
        )
        return {"ok": True, "status": update.status}

    # Tagih sesuai pemakaian aktual dan simpan hasil AI.
    billed_total = result.get("total_tokens") or 0
    billed_prompt = result.get("prompt_tokens") or 0
    billed_comp = result.get("completion_tokens") or 0
    try:
        complete_reservation(
            db=db,
            reservation_id=reservation.id,
            actual_tokens=billed_total,
            prompt_tokens=billed_prompt,
            completion_tokens=billed_comp,
            skill=result.get("skill", "general"),
            model=result.get("model"),
        )
    except Exception as exc:
        # Settlement gagal: kembalikan seluruh cadangan, jangan simpan
        # hasil AI, dan beri tahu pengguna agar tidak mencoba ulang segera.
        try:
            cancel_reservation(db, reservation.id)
        except Exception:
            db.rollback()
        update.status = "failed"
        update.error_code = "settlement_failed"
        db.commit()
        token = decrypt_bot_token(account)
        await _send_telegram_message_checked(
            token,
            chat_id,
            "Settlement token gagal. Cadangan token telah dikembalikan; "
            "hasil AI tidak disimpan.",
        )
        return {"ok": True, "status": "failed_refunded"}

    # Opsi tindakan selanjutnya: selalu tampilkan setelah file diproses,
    # disesuaikan ekstensi file & profesi user (slot review gambar pertama
    # bila ada gambar tertanam yang belum direview).
    if figure_file_id and isinstance(result, dict):
        try:
            from app.services.file_followups import (
                UNIFIED_OPTIONS_MARKER,
                build_file_followup_block,
            )

            _inventory: list = []
            if not figure_review_done:
                from app.services.embedded_figures import get_workspace_figures

                _inventory = await asyncio.to_thread(
                    get_workspace_figures,
                    str(user.id),
                    figure_file_id,
                    with_data_url=False,
                )
            from pathlib import Path as _Path

            _ext = _Path(figure_filename or "").suffix.lower()
            _answer = str(result.get("answer") or "").rstrip()
            if not _answer:
                _answer = (
                    "Maaf, analisis dokumen ini tidak menghasilkan isi ulasan. "
                    "Berikut opsi tindakan selanjutnya yang dapat Anda pilih:"
                )
                result["answer"] = _answer
            if UNIFIED_OPTIONS_MARKER not in _answer:
                result["answer"] = (
                    _answer
                    + build_file_followup_block(
                        _ext,
                        figure_filename or "file ini",
                        profession=user.profession or "umum",
                        figure_count=len(_inventory),
                    )
                )
        except Exception:
            pass

    # Ganti placeholder "sedang memproses" dengan jawaban final (bila placeholder tersimpan).
    placeholder_delivered = False
    if _ph_msg_id is not None:
        try:
            placeholder_delivered = bool(
                await _edit_telegram_message(
                    token,
                    chat_id,
                    _ph_msg_id,
                    str(result["answer"]),
                )
            )
        except Exception:
            placeholder_delivered = False

    # Simpan jawaban sebelum settlement dan sebelum mengirim ke Telegram.
    assistant_message = Message(
        conversation_id=conv.id,
        role="assistant",
        content=result["answer"],
        skill=result["skill"],
    )
    db.add(assistant_message)
    db.flush()

    update.assistant_message_id = assistant_message.id
    update.reservation_id = reservation.id if reservation else None
    update.status = "reply_pending"
    update.error_code = None

    if reservation is not None:
        # Sudah di-settle di atas; tandai hasil sebagai settled.
        db.add(
            TokenReservationResult(
                reservation_id=reservation.id,
                user_id=user.id,
                assistant_message_id=assistant_message.id,
                response_content=result["answer"],
                skill=result["skill"],
                prompt_tokens=result["prompt_tokens"],
                completion_tokens=result["completion_tokens"],
                total_tokens=result["total_tokens"],
                status="settled",
                settled_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )
    else:
        record_direct_usage(
            db,
            user,
            skill=result["skill"],
            prompt_tokens=result["prompt_tokens"],
            completion_tokens=result["completion_tokens"],
            total_tokens=result["total_tokens"],
            model=result.get("model"),
            description="Pemakaian bot Telegram (tanpa reservasi).",
        )

    db.commit()

    if placeholder_delivered:
        now_sent = datetime.utcnow()
        update.status = "completed"
        update.error_code = None
        update.response_sent_at = now_sent
        update.completed_at = now_sent
        db.commit()
        delivered = True
    else:
        token = decrypt_bot_token(account)
        delivered = await _deliver_saved_telegram_reply(
            db,
            account,
            update,
            chat_id,
            token,
        )

    if not delivered:
        raise HTTPException(
            status_code=503,
            detail="Jawaban tersimpan namun belum terkirim ke Telegram.",
        )

    return {
        "ok": True,
        "status": "completed",
    }


@router.post("/webhook/{account_id}")
async def telegram_webhook(
    account_id: str,
    request: Request,
    x_telegram_bot_api_secret_token: str | None = Header(
        default=None,
        alias="X-Telegram-Bot-Api-Secret-Token",
    ),
    db: Session = Depends(get_db),
):
    try:
        return await _telegram_webhook_impl(
            account_id=account_id,
            request=request,
            x_telegram_bot_api_secret_token=x_telegram_bot_api_secret_token,
            db=db,
        )
    except HTTPException:
        raise
    except Exception as exc:
        print(
            f"[telegram] unexpected webhook error account={account_id}: "
            f"{type(exc).__name__}",
            flush=True,
        )
        try:
            db.rollback()
        except Exception:
            pass
        try:
            payload = await request.json()
            update_id = payload.get("update_id") if isinstance(payload, dict) else None
            account = db.get(TelegramAccount, account_id)
            if (
                account is not None
                and isinstance(update_id, int)
                and not isinstance(update_id, bool)
            ):
                row = (
                    db.query(TelegramUpdate)
                    .filter(
                        TelegramUpdate.account_id == account.id,
                        TelegramUpdate.update_id == update_id,
                    )
                    .first()
                )
                if row is not None and row.status == "processing":
                    row.status = "needs_review"
                    row.error_code = "unexpected_processing_error"
                    row.completed_at = None
                    db.commit()
        except Exception:
            try:
                db.rollback()
            except Exception:
                pass
        raise HTTPException(
            status_code=500,
            detail="Terjadi kesalahan internal saat memproses update Telegram.",
        )

