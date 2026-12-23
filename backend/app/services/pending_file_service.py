"""Resolusi lampiran pending percakapan langsung dari Workspace.

Isi dokumen tidak lagi diduplikasi di kolom Conversation.pending_file_content;
cukup simpan ID/nama/ekstensi file, lalu baca teks ekstraksi saat opsi dipilih.
Kolom lama tetap dibaca sebagai fallback untuk baris yang sudah telanjur tersimpan.
"""

import logging

from sqlalchemy.orm import Session

from app.models.conversation import Conversation

logger = logging.getLogger(__name__)

DOC_SOURCE_READ_LIMIT = 1_000_000


def load_pending_document_text(
    user_id: str,
    file_id: str,
    *,
    budget: int | None = None,
) -> str:
    """Baca, padatkan, dan sesuaikan teks dokumen Workspace dengan anggaran prompt."""
    from app.api.routes_chat import DOC_SOURCE_READ_LIMIT as _READ_LIMIT
    from app.api.routes_chat import _compact_document_with_audit
    from app.services.document_context_budget import (
        DEFAULT_DOC_PROMPT_BUDGET,
        fit_document_text_to_budget,
    )
    from app.services.workspace_service import read_file

    result = read_file(
        str(user_id),
        str(file_id),
        max_chars=_READ_LIMIT or DOC_SOURCE_READ_LIMIT,
    )
    raw = str(result.get("content") or "")
    if not raw:
        return ""
    text = fit_document_text_to_budget(
        _compact_document_with_audit(raw),
        int(budget or DEFAULT_DOC_PROMPT_BUDGET),
    )
    if result.get("truncated"):
        text += (
            "\n\n[... DOKUMEN SUMBER TERPOTONG: ukuran melebihi batas baca "
            f"{DOC_SOURCE_READ_LIMIT:,} karakter; bagian setelah batas tidak disertakan ...]"
        )
    return text


def resolve_pending_content(
    user_id: str,
    conv: Conversation,
    *,
    budget: int | None = None,
) -> str:
    """Ambil teks pending dari Workspace (utama) atau kolom lama sebagai fallback."""
    file_id = getattr(conv, "pending_file_id", None)
    legacy = str(getattr(conv, "pending_file_content", None) or "")
    if file_id:
        try:
            text = load_pending_document_text(str(user_id), str(file_id), budget=budget)
            if text:
                return text
        except Exception as exc:
            logger.warning(
                "Gagal membaca lampiran pending %s dari Workspace: %s",
                file_id,
                exc,
            )
    return legacy


def clear_pending_fields(conv: Conversation) -> None:
    conv.pending_file_content = None
    conv.pending_file_name = None
    conv.pending_file_ext = None
    conv.pending_file_id = None


def set_pending_file(
    conv: Conversation,
    *,
    file_id: str | None,
    filename: str,
    extension: str,
) -> None:
    """Simpan metadata pending tanpa menyalin isi dokumen ke database."""
    conv.pending_file_id = str(file_id) if file_id else None
    conv.pending_file_name = filename
    conv.pending_file_ext = extension
    conv.pending_file_content = None
