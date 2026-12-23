"""Chat dengan penyimpanan riwayat percakapan per user."""

import asyncio
import logging
import queue
import re
import threading
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from typing import Literal
from app.core.config import GROQ_API_KEY
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.models.conversation import Conversation, Message
from app.models.database import get_db
from app.models.user import User
from app.models.token_usage import TokenUsage
from app.models.token_reservation import TokenReservation
from app.models.token_reservation_result import TokenReservationResult
from app.models.subscription import UserSubscription, TokenWallet
from sqlalchemy import func
from app.services.master_agent import master_agent, prepare_master_prompt, ProviderCallError
from app.services.context_retrieval import search_past_conversations, search_past_files
from app.services.document_context_budget import (
    DEFAULT_DOC_PROMPT_BUDGET,
    fit_document_text_to_budget,
)
from app.services.knowledge_rag_service import (
    build_user_persona_prompt_block,
    handle_knowledge_persona_command,
    retrieve_rag_context,
)
from app.services.quota_service import daily_token_usage
from app.services.token_service import (
    WIT,
    reserve_tokens,
    cancel_reservation,
    complete_reservation,
    record_direct_usage,
)
from app.services.token_counter import estimate_image_tokens, estimate_tokens
from app.services.doc_reference_markers import (
    append_doc_ref_marker,
    extract_doc_ref_markers,
    render_doc_ref_markers_for_prompt,
)


router = APIRouter(prefix="/api/v1", tags=["chat"])
logger = logging.getLogger(__name__)

# Jumlah pesan terakhir yang dikirim sebagai konteks ke AI
HISTORY_LIMIT = 16
# Interval event status agar UI tetap menunjukkan proses berjalan saat provider lambat.
STREAM_HEARTBEAT_SECONDS = 8.0
# Batas baca teks sumber dokumen (sebelum dipadatkan ke anggaran prompt).
DOC_SOURCE_READ_LIMIT = 1000000


def _mark_reservation_needs_review(
    db: Session,
    reservation_id: str,
    reason: str,
) -> None:
    """Tahan reservasi pending untuk pemeriksaan admin (tanpa refund otomatis)."""
    try:
        reservation = (
            db.query(TokenReservation)
            .filter(TokenReservation.id == reservation_id)
            .with_for_update()
            .first()
        )
        if reservation is not None and reservation.status == "pending":
            reservation.status = "needs_review"
            reservation.description = (
                (reservation.description or "")
                + f" | Chat review: {reason}"
            )[:2000]
        db.commit()
    except Exception:
        db.rollback()
        raise

@router.get("/models")
def available_models(current_user: User = Depends(get_current_user)):
    """Daftar mode routing otomatis yang aktif untuk Web Chat dan Telegram."""
    return {
        "models": [{
            "id": "default",
            "label": "OM.AI Auto Routing",
        }]
    }



@router.get("/quota")
def my_quota(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Informasi kuota harian WIT dan saldo Top Up."""

    daily_limit, daily_used = daily_token_usage(db, current_user)
    daily_remaining = max(0, daily_limit - daily_used)

    wallet = (
        db.query(TokenWallet)
        .filter(TokenWallet.user_id == current_user.id)
        .first()
    )
    topup_balance = int(wallet.topup_balance or 0) if wallet else 0

    return {
        "unlimited": False,
        "daily_limit": daily_limit,
        "daily_used": daily_used,
        "daily_remaining": daily_remaining,
        "topup_balance": topup_balance,
        "total_balance": topup_balance,
        "topup_debt": max(0, -topup_balance),
        "timezone": "Asia/Jayapura",
    }


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=8000)
    model_id: str = Field(default="default", max_length=64)
    conversation_id: str | None = Field(
        default=None, description="ID percakapan (kosong = mulai baru)"
    )
    file_id: str | None = Field(
        default=None, max_length=24, description="ID file terunggah sebagai konteks"
    )
    template_id: str | None = Field(
        default=None, max_length=48, description="Preset variasi template dokumen (opsional)"
    )
    skip_file_menu: bool = Field(
        default=False,
        description="Lewati menu opsi awal bila pengguna sudah memilih aksi atau menulis instruksi langsung",
    )


class ChatResponse(BaseModel):
    conversation_id: str
    skill: str
    answer: str
    assistant_message_id: str
    reservation_id: str | None = None
    document_content: str | None = None
    actions: list[dict] | None = None
    # Konteks file yang benar-benar terlampir pada giliran ini (termasuk
    # auto-attach server) agar frontend dapat menampilkannya ke pengguna.
    file_context: dict | None = None


def _get_own_conversation(
    db: Session, conversation_id: str, user: User
) -> Conversation:
    conv = db.get(Conversation, conversation_id)
    if conv is None or conv.user_id != user.id:
        raise HTTPException(status_code=404, detail="Percakapan tidak ditemukan.")
    return conv


def _save_message(db: Session, conversation_id: str, role: str, content: str, skill: str = ""):
    conversation = db.get(Conversation, conversation_id)
    if conversation is not None:
        conversation.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)

    db.add(
        Message(
            conversation_id=conversation_id,
            role=role,
            content=content,
            skill=skill,
        )
    )




def _select_relevant_history(history: list, user_message: str) -> str:
    """Pilih riwayat berdasarkan jawaban singkat, topik, atau lanjutan."""

    if not history:
        return ""

    def normalize(value):
        value = (value or "").lower().strip()
        value = re.sub(r"\bpolibag\b|\bpoli\s*bag\b", "polybag", value)
        return value

    stopwords = {
        "yang", "dan", "atau", "untuk", "dari", "dengan",
        "pada", "adalah", "ini", "itu", "saya", "aku",
        "anda", "kamu", "tolong", "mohon", "bisa", "buat",
        "bagaimana", "apakah", "jelaskan", "berikan",
        "sebuah", "dalam", "agar", "juga", "lebih",
        "sekarang", "maka", "akan", "dapat", "sudah",
        "belum", "tentang", "pembahasan",
    }

    def words(value):
        return {
            word for word in re.findall(r"[a-z0-9_]{3,}", normalize(value))
            if word not in stopwords
        }

    current = normalize(user_message)
    current_words = words(current)

    # Kelompokkan riwayat menjadi satu rangkaian user dan jawaban asisten.
    turns = []
    i = 0

    while i < len(history):
        if history[i].role != "user":
            i += 1
            continue

        end = i + 1
        while end < len(history) and history[end].role != "user":
            end += 1

        turns.append(history[i:end])
        i = end

    if not turns:
        return ""

    selected_turns = []

    # 1. Jawaban singkat berupa pilihan media/wadah tanam.
    media_answers = {
        "polybag", "pot", "tanah", "hidroponik",
        "lahan", "bedengan", "karung", "ember",
    }

    if current in media_answers:
        for turn in reversed(turns):
            assistant_text = " ".join(
                normalize(m.content)
                for m in turn if m.role != "user"
            )
            if any(answer in words(assistant_text) for answer in media_answers & current_words):
                selected_turns = [turn]
                break

    # 2. Jawaban ukuran: cari riwayat yang benar-benar membahas ukuran.
    numeric_measurement = bool(re.fullmatch(
        r"\s*\d+(?:[.,]\d+)?\s*(?:mm|cm|m|meter|inci|inch)\s*",
        current,
    ))

    if not selected_turns and numeric_measurement:
        size_context = re.compile(
            r"ukuran|tinggi|jarak|kedalaman|diameter|panjang|lebar|"
            r"\d+\s*[x×]\s*\d+\s*(?:mm|cm|m)|"
            r"\d+(?:[.,]\d+)?\s*(?:mm|cm|meter|inci|inch)",
            re.I,
        )

        for turn in reversed(turns):
            assistant_text = " ".join(
                normalize(m.content)
                for m in turn if m.role != "user"
            )
            if size_context.search(assistant_text):
                # Sertakan giliran sebelumnya karena jawaban ukuran
                # mungkin merujuk pada ukuran yang sudah disebutkan.
                turn_index = turns.index(turn)
                selected_turns = turns[max(0, turn_index - 1):turn_index + 1]
                break

    # 3. Jawaban angka untuk pertanyaan jumlah.
    numeric_answer = bool(re.fullmatch(r"\s*\d+\s*", current))

    if not selected_turns and numeric_answer:
        quantity_context = re.compile(
            r"berapa banyak|berapa jumlah|jumlah .*berapa|"
            r"berapa .*bibit|berapa .*tanaman|berapa .*buah",
            re.I,
        )

        for turn in reversed(turns):
            assistant_text = " ".join(
                normalize(m.content)
                for m in turn if m.role != "user"
            )
            if quantity_context.search(assistant_text):
                selected_turns = [turn]
                break

    # 4. Cari topik spesifik di seluruh riwayat sebelum fallback lanjutan.
    if not selected_turns and current_words:
        matched = []

        for turn in turns:
            turn_text = " ".join(
                normalize(m.content) for m in turn
            )
            shared = current_words & words(turn_text)

            topic_match = (
                bool(shared)
                and (
                    len(shared) >= 2
                    or any(len(word) >= 5 for word in shared)
                )
                and len(shared) / max(1, len(current_words)) >= 0.10
            )

            if topic_match:
                matched.append(turn)

        if matched:
            selected_turns = matched

    # 5. Frasa lanjutan tanpa topik spesifik menggunakan konteks terbaru.
    follow_up_phrases = (
        "lanjutkan", "teruskan", "lebih detail",
        "jelaskan lagi", "contoh lainnya",
        "buatkan versi", "revisi bagian",
        "ubah bagian", "hapus bagian",
        "yang tadi", "sebelumnya",
        "bagaimana dengan", "kalau begitu",
        "maksudnya",
    )

    is_follow_up = any(
        re.search(
            r"(?<![a-z0-9_])" + re.escape(phrase) + r"(?![a-z0-9_])",
            current,
        )
        for phrase in follow_up_phrases
    )

    if not selected_turns and is_follow_up:
        selected_turns = turns[-3:]

    # Sliding window default: sertakan hingga 6 giliran terakhir (12 pesan) agar konteks terjaga.
    if not selected_turns:
        selected_turns = turns[-6:]

    selected = [
        message
        for turn in selected_turns[-6:]
        for message in turn
    ]
    while selected and getattr(selected[0], "role", "") != "user":
        selected.pop(0)

    lines = []
    for m in selected:
        clean_txt = _sanitize_history_content(m.content or "", max_chars=1800)
        if clean_txt:
            role_label = "User" if m.role == "user" else "Asisten"
            lines.append(f"{role_label}: {clean_txt}")
    return "\n".join(lines)


def _sanitize_history_content(raw_text: str, max_chars: int = 1800) -> str:
    """Bersihkan tag internal generator dokumen dan pangkas teks riwayat agar hemat token."""
    rendered = render_doc_ref_markers_for_prompt(raw_text or "")
    cleaned = re.sub(r"<<<[A-Z0-9_]+>>>", "", rendered)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if len(cleaned) > max_chars:
        # Potong TENGAH (head+tail), bukan ujung: blok opsi tindak lanjut
        # dan penutup jawaban berada di EKOR pesan — memotong dari awal
        # saja menghilangkan konteks yang dirujuk balasan angka pengguna.
        head_len = int(max_chars * 0.6)
        tail_len = max_chars - head_len
        cleaned = (
            cleaned[:head_len].rstrip()
            + "\n[... bagian tengah dipangkas ...]\n"
            + cleaned[-tail_len:].lstrip()
        )
    return cleaned


_HISTORY_REF_CUE_RE = re.compile(
    r"\b(?:tadi|sebelumnya|tersebut|di\s*atas|itu|dokumen|file|berkas|opsi|pilihan|"
    r"nomor|angka|lanjut(?:kan)?|revisi|perbaiki|lengkapi|tambah(?:kan)?|sisip(?:kan)?|"
    r"ubah|bagian|bab|subbab|halaman|slide|draft|draf|naskah|makalah|laporan|proposal|skripsi)\b",
    flags=re.IGNORECASE,
)
_HISTORY_OPTION_REF_RE = re.compile(
    r"\b(?:opsi|pilihan|nomor|angka|lanjut(?:kan)?|pilih|ke\s*-?\d+)\b",
    flags=re.IGNORECASE,
)


def _history_message_is_marked(msg) -> bool:
    content = str(getattr(msg, "content", "") or "")
    return bool(extract_doc_ref_markers(content)) or "Tindakan selanjutnya" in content or "Tindakan berikutnya" in content


def _build_bounded_conversation_history(
    history: list,
    *,
    has_file: bool = False,
    document_mode: bool = False,
    current_message: str = "",
) -> str:
    """Bangun konteks riwayat percakapan aktif secara dinamis untuk WebChat dan Telegram."""
    if not history:
        return ""
    if has_file:
        max_messages = 6
    elif document_mode:
        max_messages = 8
    else:
        max_messages = 12

    history_list = list(history)
    start_idx = max(0, len(history_list) - max_messages)
    recent = history_list[start_idx:]

    # Bila jendela diawali pesan asisten yang pasangan user-nya terpotong,
    # sertakan user tepat sebelumnya bila tersedia; jika tidak tersedia,
    # pesan asisten pembuka tetap dipertahankan (jangan dibuang).
    if recent and getattr(recent[0], "role", "") != "user":
        if start_idx > 0 and getattr(history_list[start_idx - 1], "role", "") == "user":
            start_idx -= 1
            recent = history_list[start_idx:]

    selected_entries: list[tuple[int, object]] = [
        (start_idx + offset, msg) for offset, msg in enumerate(recent)
    ]

    # Seleksi relevansi: bila pesan terbaru merujuk konteks lama, sertakan
    # hingga 2 giliran lama bertanda (penanda dokumen / blok opsi tindak lanjut).
    cur = str(current_message or "")
    if cur and _HISTORY_REF_CUE_RE.search(cur) and start_idx > 0:
        older = list(enumerate(history_list[:start_idx]))
        taken_ids = {id(msg) for _, msg in selected_entries}
        extra: list[tuple[int, object]] = []
        added_marked = 0
        for idx in range(len(older) - 1, -1, -1):
            _, msg = older[idx]
            if id(msg) in taken_ids or getattr(msg, "role", "") != "assistant":
                continue
            content = str(getattr(msg, "content", "") or "")
            if not _history_message_is_marked(msg):
                continue
            has_doc_marker = bool(extract_doc_ref_markers(content))
            is_option = "Tindakan selanjutnya" in content or "Tindakan berikutnya" in content
            if is_option and not has_doc_marker and not _HISTORY_OPTION_REF_RE.search(cur):
                continue
            extra.append((idx, msg))
            taken_ids.add(id(msg))
            if idx > 0:
                prev = older[idx - 1][1]
                if getattr(prev, "role", "") == "user" and id(prev) not in taken_ids:
                    extra.append((idx - 1, prev))
                    taken_ids.add(id(prev))
            added_marked += 1
            if added_marked >= 2 or len(extra) >= 4:
                break
        if extra:
            selected_entries = sorted(extra, key=lambda item: item[0]) + selected_entries

    lines = []
    for _, msg in selected_entries:
        clean_txt = _sanitize_history_content(getattr(msg, "content", "") or "", max_chars=1800)
        if not clean_txt:
            continue
        role_label = "User" if getattr(msg, "role", "") == "user" else "Asisten"
        lines.append(f"{role_label}: {clean_txt}")
    return "\n".join(lines)


@router.post("/chat", response_model=ChatResponse)
def chat(
    data: ChatRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _chat_impl(data, current_user, db)


_STREAM_HEARTBEAT = object()


async def _iterate_stream_pieces(stream_obj, *, heartbeat_interval: float | None = None):
    """Iterasi generator stream provider (sinkron maupun async) tanpa memblokir event loop.

    Bila heartbeat_interval diberikan untuk generator sinkron, hasilkan
    _STREAM_HEARTBEAT setiap interval selama provider belum mengirim potongan.
    """
    if hasattr(stream_obj, "__aiter__"):
        async for piece in stream_obj:
            yield piece
        return
    iterator = iter(stream_obj)
    if not heartbeat_interval:
        sentinel = object()
        while True:
            piece = await asyncio.to_thread(next, iterator, sentinel)
            if piece is sentinel:
                return
            yield piece
        return

    q: queue.Queue = queue.Queue()

    def _pump() -> None:
        try:
            for piece in iterator:
                q.put(("piece", piece))
            q.put(("done", None))
        except BaseException as exc:
            q.put(("error", exc))

    threading.Thread(target=_pump, daemon=True, name="chat-stream-pump").start()
    while True:
        try:
            kind, value = await asyncio.to_thread(q.get, True, heartbeat_interval)
        except queue.Empty:
            yield _STREAM_HEARTBEAT
            continue
        if kind == "done":
            return
        if kind == "error":
            raise value
        yield value


@router.post("/chat/stream")
async def chat_stream(
    data: ChatRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Streaming jawaban chat via SSE (text/event-stream). Setiap chunk: data: {...}\n\n."""
    import json as _json

    from app.services.master_agent import master_agent_stream

    if current_user.status != "active":
        raise HTTPException(status_code=403, detail="Akun Anda belum disetujui admin.")

    if data.conversation_id:
        conv = _get_own_conversation(db, data.conversation_id, current_user)
    else:
        conv = Conversation(user_id=current_user.id, title=data.message[:80])
        db.add(conv)
        db.flush()

    try:
        from app.services.multimodal_sync_service import sync_telegram_link_conversation
        sync_telegram_link_conversation(db, str(current_user.id), str(conv.id))
    except Exception:
        logger.debug("Auto-sync thread Web->Telegram dilewati.")

    history = (
        db.query(Message)
        .filter(Message.conversation_id == conv.id)
        .order_by(Message.created_at.desc(), Message.role.asc())
        .limit(HISTORY_LIMIT)
        .all()
    )
    history = list(reversed(history))

    prep = await asyncio.to_thread(
        _prepare_chat_turn,
        data,
        current_user,
        db,
        conv,
        history,
        is_web_chat=True,
        document_mode=False,
    )
    if prep.get("early"):
        early = prep["early"]

        async def _early_gen():
            yield f"data: {_json.dumps({'status': 'Permintaan diterima. OM.AI sedang memproses jawaban...'}, ensure_ascii=False)}\n\n"
            yield f"data: {_json.dumps({'delta': early['answer']}, ensure_ascii=False)}\n\n"
            yield f"data: {_json.dumps({'done': True, 'answer': early['answer'], 'provider': 'omai', 'model': '', 'skill': early['skill'], 'assistant_message_id': early['assistant_message_id'], 'actions': early.get('actions') or [], 'file_context': early.get('file_context')}, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            _early_gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    effective_user_message = prep["effective_user_message"]
    document_mode = prep["document_mode"]
    history_text = prep["history_text"]
    file_block = prep["file_block"]
    file_context = prep["file_context"]
    image_data_url = prep["image_data_url"]
    image_data_urls = prep["image_data_urls"]
    web_doc_request = prep["web_doc_request"]
    active_skill_labels = prep["active_skill_labels"]
    figure_review_done = prep["figure_review_done"]
    figure_inventory = prep["figure_inventory"]
    attached_ext = prep["attached_ext"]
    attached_filename = prep["attached_filename"]
    prepared = prep["prepared"]

    estimated_prompt_tokens = max(
        1,
        estimate_tokens(prepared["prompt"])
        + estimate_image_tokens(image_data_url, image_data_urls),
    )
    requested_output_tokens = 12000 if document_mode else 8192
    estimated_tokens = estimated_prompt_tokens + requested_output_tokens
    reservation = reserve_tokens(
        db=db,
        user=current_user,
        estimated_tokens=estimated_tokens,
        estimated_prompt_tokens=estimated_prompt_tokens,
        requested_output_tokens=requested_output_tokens,
        reference=f"chatstream:{current_user.id}",
        description="Chat aplikasi ONE MASTER AI (stream)",
    )
    try:
        _save_message(db, conv.id, "user", data.message)
        db.commit()
    except Exception:
        db.rollback()
        if reservation is not None:
            try:
                cancel_reservation(db, reservation.id)
            except Exception:
                db.rollback()
        raise

    allowed_output_tokens = requested_output_tokens
    if reservation is not None and getattr(reservation, "max_output_tokens", None):
        allowed_output_tokens = max(1, int(reservation.max_output_tokens))
    skill = prepared.get("skill") or "general"

    async def _gen():
        meta = None
        streamed_answer = ""
        reservation_finalized = False
        failure_exc = None
        cancel_event = threading.Event()
        started_at = time.monotonic()

        def _cancel_reservation_safely() -> None:
            nonlocal reservation_finalized
            if reservation is None or reservation_finalized:
                return
            try:
                db.rollback()
                cancel_reservation(db, reservation.id)
            except Exception:
                logger.exception(
                    "Gagal membatalkan reservasi stream %s", reservation.id
                )
                try:
                    db.rollback()
                except Exception:
                    pass
            finally:
                reservation_finalized = True

        def _settle_stream_failure(exc) -> None:
            nonlocal reservation_finalized
            if reservation is None or reservation_finalized:
                return
            if (
                isinstance(exc, ProviderCallError)
                and exc.safe_to_refund
                and not streamed_answer
            ):
                _cancel_reservation_safely()
                return

            answer_text = streamed_answer
            model = getattr(exc, "model", None) or None
            prompt_tokens = 0
            completion_tokens = 0
            if meta is not None:
                answer_text = str(meta.get("answer") or streamed_answer or "")
                prompt_tokens = max(0, int(meta.get("prompt_tokens") or 0))
                completion_tokens = max(0, int(meta.get("completion_tokens") or 0))
                model = meta.get("model") or model
            else:
                exc_pt = max(0, int(getattr(exc, "prompt_tokens", 0) or 0))
                exc_ct = max(0, int(getattr(exc, "completion_tokens", 0) or 0))
                if exc_pt + exc_ct > 0:
                    prompt_tokens, completion_tokens = exc_pt, exc_ct
                else:
                    if not answer_text and (getattr(exc, "answer", None) or "").strip():
                        answer_text = str(exc.answer)
                    prompt_tokens = max(1, estimated_prompt_tokens)
                    completion_tokens = (
                        estimate_tokens(answer_text) if answer_text else 0
                    )

            if prompt_tokens + completion_tokens <= 0:
                prompt_tokens = max(1, estimated_prompt_tokens)
                completion_tokens = (
                    estimate_tokens(answer_text) if answer_text else 0
                )
            total_tokens = prompt_tokens + completion_tokens
            if total_tokens <= 0:
                _cancel_reservation_safely()
                return

            try:
                db.rollback()
                assistant_message = None
                if answer_text.strip():
                    assistant_message = Message(
                        conversation_id=conv.id,
                        role="assistant",
                        content=answer_text,
                        skill=skill,
                    )
                    db.add(assistant_message)
                    db.flush()
                complete_reservation(
                    db=db,
                    reservation_id=reservation.id,
                    actual_tokens=total_tokens,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    skill=skill,
                    model=model,
                )
                reservation_finalized = True
                try:
                    db.add(
                        TokenReservationResult(
                            reservation_id=reservation.id,
                            user_id=current_user.id,
                            assistant_message_id=(
                                assistant_message.id if assistant_message else None
                            ),
                            response_content=answer_text,
                            skill=skill,
                            prompt_tokens=prompt_tokens,
                            completion_tokens=completion_tokens,
                            total_tokens=total_tokens,
                            status="settled",
                            settled_at=datetime.now(timezone.utc).replace(
                                tzinfo=None
                            ),
                        )
                    )
                    db.commit()
                except Exception:
                    logger.exception(
                        "Gagal menyimpan bukti hasil stream parsial reservasi %s",
                        reservation.id,
                    )
                    db.rollback()
            except Exception:
                logger.exception(
                    "Settlement token stream parsial gagal untuk reservasi %s",
                    reservation.id,
                )
                try:
                    db.rollback()
                except Exception:
                    pass
                _cancel_reservation_safely()

        try:
            yield f"data: {_json.dumps({'status': 'Permintaan diterima. OM.AI sedang memproses jawaban...'}, ensure_ascii=False)}\n\n"
            stream_obj = master_agent_stream(
                user_message=effective_user_message,
                profession=current_user.profession or "umum",
                history_text=history_text,
                file_text=file_block,
                prepared=prepared,
                model_id="default",
                document_mode=document_mode,
                max_output_tokens=allowed_output_tokens,
                image_data_url=image_data_url,
                image_data_urls=image_data_urls,
                cancel_event=cancel_event,
            )
            async for piece in _iterate_stream_pieces(
                stream_obj, heartbeat_interval=STREAM_HEARTBEAT_SECONDS
            ):
                if piece is _STREAM_HEARTBEAT:
                    elapsed = int(time.monotonic() - started_at)
                    yield f"data: {_json.dumps({'status': f'Masih memproses jawaban... ({elapsed} dtk)'}, ensure_ascii=False)}\n\n"
                    continue
                if isinstance(piece, dict) and piece.get("__meta__"):
                    meta = piece
                    continue
                streamed_answer += str(piece)
                yield f"data: {_json.dumps({'delta': piece}, ensure_ascii=False)}\n\n"

            if meta is None:
                raise RuntimeError(
                    "Metadata pemakaian token dari provider tidak tersedia."
                )

            answer = str(meta.get("answer") or streamed_answer or "")
            prompt_tokens = max(0, int(meta.get("prompt_tokens") or 0))
            completion_tokens = max(0, int(meta.get("completion_tokens") or 0))
            if prompt_tokens + completion_tokens <= 0:
                prompt_tokens = max(1, estimated_prompt_tokens)
                if answer:
                    completion_tokens = max(1, estimate_tokens(answer))
            total_tokens = int(meta.get("total_tokens") or 0)
            if total_tokens < prompt_tokens + completion_tokens:
                total_tokens = prompt_tokens + completion_tokens
            model = meta.get("model") or None
            provider = meta.get("provider") or "unknown"

            document_content = None
            doc_actions = None
            created_doc_ref: dict | None = None
            if document_mode:
                from app.services.master_agent import _looks_like_clarification, _parse_document_response

                raw_answer = answer
                answer, document_content = _parse_document_response(answer)
                if document_content and _looks_like_clarification(document_content):
                    document_content = None
                    _cleaned_raw = (
                        str(raw_answer or "")
                        .replace("<<<TELEGRAM_REPLY>>>", "")
                        .replace("<<<DOCUMENT_CONTENT>>>", "")
                        .replace("<<<END_DOCUMENT>>>", "")
                        .strip()
                    )
                    if _cleaned_raw:
                        answer = _cleaned_raw
                if web_doc_request is not None and document_content:
                    doc_fmt, raw_doc_title = web_doc_request
                    try:
                        import secrets
                        from app.services import telegram_workspace_service as ws_tg
                        from app.services.document_title_helper import (
                            extract_explicit_filename_or_title,
                            resolve_document_title,
                            safe_filename_base,
                        )
                        from app.services.template_registry import _normalize_key
                        from app.services.web_chat_commands import build_template_switch_actions, extract_template_from_text
                        from app.services.workspace_service import WorkspaceError

                        body_text = document_content.strip()
                        chosen_tpl = _normalize_key(data.template_id or "") or extract_template_from_text(data.message or "")
                        if chosen_tpl:
                            body_text = re.sub(r"^\s*<!--\s*template\s*:[^>]+-->\s*\n?", "", body_text, flags=re.I)
                            body_text = f"<!-- template: {chosen_tpl} -->\n{body_text}"
                        has_explicit_title = bool(extract_explicit_filename_or_title(data.message or ""))
                        is_surat_doc = bool(
                            re.search(
                                r"\b(surat(?:\s+(?:dinas|tugas|perintah|undangan|edaran|keputusan|keterangan|kuasa|pengantar|permohonan|pernyataan|balasan|resmi))?|nota\s+dinas|berita\s+acara|telaahan\s+staf|skripsi|tesis|disertasi|desertasi)\b",
                                data.message or "",
                                flags=re.IGNORECASE,
                            )
                        )
                        resolved_title = resolve_document_title(
                            raw_doc_title,
                            body_text,
                            conversation_id=conv.id,
                            db=db,
                            pure_export_checker=is_pure_export_command,
                            conv_model=Conversation,
                            prefer_content=(not has_explicit_title and not is_surat_doc),
                        )
                        safe_base = safe_filename_base(resolved_title or "Dokumen_AI")
                        smart_filename = f"{safe_base}.{doc_fmt}"
                        file_id = secrets.token_hex(6)
                        ws_tg.create_user_document(
                            db=db,
                            user=current_user,
                            title=resolved_title or "Dokumen AI",
                            body_text=body_text,
                            file_format=doc_fmt,
                            file_id=file_id,
                        )
                        doc_actions = [
                            {
                                "type": "download_file",
                                "label": f"📄 Unduh {smart_filename}",
                                "file_id": file_id,
                                "filename": smart_filename,
                            },
                            *build_template_switch_actions(chosen_tpl),
                            {"type": "command", "label": "📁 Daftar File", "value": "/daftar_file"},
                        ]
                        created_doc_ref = {
                            "file_id": file_id,
                            "title": resolved_title or "Dokumen AI",
                            "filename": smart_filename,
                        }
                    except WorkspaceError as ws_err:
                        answer = f"{answer}\n\n⚠️ File tidak dapat disimpan: {ws_err}"
                    except Exception:
                        logger.exception("Auto-create dokumen dari prompt web chat (stream) gagal.")

            if active_skill_labels and answer:
                _badge = "🧭 *Mode Spesialis Aktif: " + " & ".join(active_skill_labels) + "*\n\n"
                if not str(answer).lstrip().startswith("🧭"):
                    answer = _badge + str(answer).lstrip()

            response_actions = doc_actions
            if (
                file_context
                and file_block
                and not document_mode
                and not doc_actions
            ):
                try:
                    from app.services.file_followups import (
                        UNIFIED_OPTIONS_MARKER,
                        build_file_followup_block,
                        followup_actions,
                    )

                    _figure_count = (
                        len(figure_inventory)
                        if (figure_inventory and not figure_review_done)
                        else 0
                    )
                    _block = build_file_followup_block(
                        attached_ext,
                        attached_filename or "file ini",
                        profession=current_user.profession or "umum",
                        figure_count=_figure_count,
                    )
                    if UNIFIED_OPTIONS_MARKER not in answer:
                        answer = answer.rstrip() + _block
                    response_actions = followup_actions(
                        attached_ext,
                        profession=current_user.profession or "umum",
                        figure_count=_figure_count,
                    )
                except Exception:
                    logger.exception("Penyisipan opsi tindakan selanjutnya (stream) gagal.")

            stored_answer = answer
            if created_doc_ref:
                stored_answer = append_doc_ref_marker(
                    answer,
                    file_id=str(created_doc_ref.get("file_id") or ""),
                    title=str(created_doc_ref.get("title") or ""),
                    filename=str(created_doc_ref.get("filename") or ""),
                )
            assistant_message = Message(
                conversation_id=conv.id,
                role="assistant",
                content=stored_answer,
                skill=skill,
            )
            db.add(assistant_message)
            db.flush()

            if reservation is not None:
                try:
                    complete_reservation(
                        db=db,
                        reservation_id=reservation.id,
                        actual_tokens=total_tokens,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        skill=skill,
                        model=model,
                    )
                    reservation_finalized = True
                except Exception:
                    logger.exception(
                        "Settlement token stream gagal untuk reservasi %s",
                        reservation.id,
                    )
                    _cancel_reservation_safely()
                    yield f"data: {_json.dumps({'error': 'Settlement token gagal. Cadangan token telah dikembalikan; hasil AI tidak disimpan.'}, ensure_ascii=False)}\n\n"
                    return

                try:
                    db.add(
                        TokenReservationResult(
                            reservation_id=reservation.id,
                            user_id=current_user.id,
                            assistant_message_id=assistant_message.id,
                            response_content=answer,
                            skill=skill,
                            prompt_tokens=prompt_tokens,
                            completion_tokens=completion_tokens,
                            total_tokens=total_tokens,
                            status="settled",
                            settled_at=datetime.now(timezone.utc).replace(
                                tzinfo=None
                            ),
                        )
                    )
                    db.commit()
                except Exception:
                    logger.exception(
                        "Gagal menyimpan bukti hasil stream reservasi %s",
                        reservation.id,
                    )
                    db.rollback()
            else:
                record_direct_usage(
                    db,
                    current_user,
                    skill=skill,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                    model=model,
                    description="Chat streaming aplikasi ONE MASTER AI (tanpa reservasi).",
                )
                db.commit()

            yield f"data: {_json.dumps({'done': True, 'answer': answer, 'provider': provider, 'model': model or '', 'skill': skill, 'assistant_message_id': assistant_message.id, 'actions': response_actions or [], 'file_context': file_context, 'document_content': document_content}, ensure_ascii=False)}\n\n"
        except Exception as exc:
            failure_exc = exc
            logger.exception("Streaming chat gagal: %s", exc)
            try:
                db.rollback()
            except Exception:
                pass
            yield f"data: {_json.dumps({'error': str(exc)[:400] or 'Layanan AI gagal memproses permintaan.'}, ensure_ascii=False)}\n\n"
        finally:
            cancel_event.set()
            _settle_stream_failure(failure_exc)

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# === NUMBERED_OPTION_RESOLUTION_HELPER ===
_WS_RE = re.compile(r"\s+")
_NUM_REPLY_RE = re.compile(r"^\s*(?:opsi\s+|pilihan\s+|nomor\s+|no\.?\s*)?(\d{1,2})\s*[.)]?\s*$", flags=re.IGNORECASE)
_MULTI_NUM_REPLY_RE = re.compile(
    r"^\s*(?:opsi\s+|pilihan\s+|nomor\s+|no\.?\s*)?(\d{1,2}(?:\s*(?:,|&|\+|\bdan\b)\s*\d{1,2})+)\s*[.)]?\s*$",
    flags=re.IGNORECASE,
)
_ORDINAL_REPLY_RE = re.compile(
    r"^\s*(?:opsi\s+|pilihan\s+|nomor\s+|no\.?\s*)?(?:yang\s+)?"
    r"(pertama|kedua|ketiga|keempat|kelima|keenam|ketujuh|kedelapan|kesembilan|kesepuluh)"
    r"(?:\s+(?:dong|ya|aja|saja))?\s*[.!?]*$",
    flags=re.IGNORECASE,
)
_ORDINAL_WORDS = {
    "pertama": 1, "kedua": 2, "ketiga": 3, "keempat": 4, "kelima": 5,
    "keenam": 6, "ketujuh": 7, "kedelapan": 8, "kesembilan": 9, "kesepuluh": 10,
}
_LETTER_OPTION_RE = re.compile(r"^\s*(?:opsi|pilihan)\s+([a-f])\s*[.)]?\s*$", flags=re.IGNORECASE)
_OPTION_CUE_RE = re.compile(
    r"\b(pilih|pilihan|opsi|daftar|tindakan\s+selanjutnya|langkah\s+selanjutnya|"
    r"mau\s+saya|ingin\s+saya|sektor|topik)\b",
    flags=re.IGNORECASE,
)
_UNIFIED_MARKER_RE = re.compile(
    r"(?i)tindakan\s+selanjutnya[^\n]{0,80}balas\s+nomor[^\n]*"
)

# Baris opsi bernomor: dukung "1. Teks", "1) Teks", "1: Teks", "- 1. Teks",
# "Opsi 1: Teks", "Pilihan nomor 2 - Teks", "**1. Teks**", "### 1. Teks".
_ANY_NUM_LINE_RE = re.compile(
    r"(?m)^\s*(?:[-*\u2022]\s*)?(?:#{1,3}\s*)?(?:\*\*)?(?:opsi|pilihan(?:\s+nomor)?|nomor|no\.?)?\s*\d{1,2}(?:\*\*)?\s*[.)\]:\-\u2013\u2014]\s+(.+)$",
    flags=re.IGNORECASE,
)


def _option_entries(content: str) -> list[str]:
    return [
        _WS_RE.sub(" ", item).strip(" *`")
        for item in _ANY_NUM_LINE_RE.findall(content or "")
    ]


def _has_explicit_option_block(content: str) -> bool:
    """True bila pesan asisten benar-benar memuat blok pilihan bernomor.

    Paragraf biasa yang kebetulan berisi penomoran langkah di tengah teks
    tidak dianggap blok opsi agar balasan angka (kuantitas/tanggal) tidak
    salah direspon sebagai pilihan.
    """
    text = content or ""
    if _UNIFIED_MARKER_RE.search(text):
        return True
    entries = _option_entries(text)
    if len(entries) < 2:
        return False
    if _OPTION_CUE_RE.search(text):
        return True
    lines = [ln for ln in text.splitlines() if ln.strip()]
    non_list = [ln for ln in lines if not _ANY_NUM_LINE_RE.match(ln)]
    return len(non_list) == 0


def _numbered_line_for_index(content: str, idx: int) -> str | None:
    line_re = re.compile(
        rf"(?m)^\s*(?:[-*\u2022]\s*)?(?:#{{1,3}}\s*)?(?:\*\*)?(?:opsi|pilihan(?:\s+nomor)?|nomor|no\.?)?\s*{idx}(?:\*\*)?\s*[.)\]:\-\u2013\u2014]\s+(.+)$",
        flags=re.IGNORECASE,
    )
    found = line_re.findall(content or "")
    if not found:
        return None
    return _WS_RE.sub(" ", found[0]).strip(" *`")


def _unified_option_for_index(content: str, idx: int) -> str | None:
    """Ambil baris ke-idx dari blok 'Tindakan selanjutnya' pada pesan."""
    matches = list(_UNIFIED_MARKER_RE.finditer(content or ""))
    if not matches:
        return None
    tail = (content or "")[matches[-1].start():]
    lines = _ANY_NUM_LINE_RE.findall(tail)
    if idx < 1 or idx > len(lines):
        return None
    cleaned = _WS_RE.sub(" ", lines[idx - 1]).strip(" *`")
    return cleaned or None


def _parse_number_choices(raw: str) -> list[int]:
    m = _NUM_REPLY_RE.match(raw)
    if m:
        return [int(m.group(1))]
    m = _MULTI_NUM_REPLY_RE.match(raw)
    if m:
        return [int(n) for n in re.findall(r"\d{1,2}", m.group(1))]
    m = _ORDINAL_REPLY_RE.match(raw)
    if m:
        return [_ORDINAL_WORDS[m.group(1).lower()]]
    m = _LETTER_OPTION_RE.match(raw)
    if m:
        return [ord(m.group(1).lower()) - ord("a") + 1]
    return []


def _resolve_single_option(assistant_msgs: list, idx: int, raw: str = "") -> tuple[str | None, str | None, bool, str | None]:
    """Kembalikan (chosen_text, expanded_text, generic_fallback, source_id)."""
    prefix = raw or str(idx)
    if idx < 1:
        return None, None, False, None

    for msg in assistant_msgs:
        content = getattr(msg, "content", "") or ""
        unified = _unified_option_for_index(content, idx)
        if unified:
            expanded = f"{prefix} (Melanjutkan pilihan nomor {idx} dari tindakan selanjutnya: {unified})"
            return unified, expanded, False, getattr(msg, "id", None)

    figure_offer_lines = {
        1: "Ya, review semua gambar/grafik di dokumen ini",
        2: "Tidak, cukup review teksnya saja",
    }
    if idx in figure_offer_lines:
        for msg in assistant_msgs:
            content = getattr(msg, "content", "") or ""
            if "review semua gambar/grafik di dokumen ini" in content:
                chosen = figure_offer_lines[idx]
                expanded = f"{prefix} (Melanjutkan pilihan nomor {idx} dari jawaban sebelumnya: {chosen})"
                return chosen, expanded, False, getattr(msg, "id", None)

    for msg in assistant_msgs:
        content = getattr(msg, "content", "") or ""
        if not _has_explicit_option_block(content):
            continue
        chosen = _numbered_line_for_index(content, idx)
        if chosen:
            expanded = f"{prefix} (Melanjutkan pilihan nomor {idx} dari jawaban sebelumnya: {chosen})"
            return chosen, expanded, False, getattr(msg, "id", None)
        entries = _option_entries(content)
        if entries and idx <= len(entries):
            parts = [
                f"{i}. {_WS_RE.sub(' ', text).strip(' *`')[:100]}"
                for i, text in enumerate(entries[:8], start=1)
            ]
            joined = " | ".join(parts)
            expanded = f"{prefix} (Memilih nomor {idx} dari daftar opsi sebelumnya: {joined})"
            return None, expanded, True, getattr(msg, "id", None)
    return None, None, False, None


def _resolve_numbered_option_reply_ex(
    history: list, user_message: str
) -> tuple[str, str | None, str | None]:
    """Versi lengkap resolver: mengembalikan (pesan_efektif, opsi_terpilih, id_pesan_sumber)."""
    raw = (user_message or "").strip()
    choices = _parse_number_choices(raw)
    if not choices:
        return raw, None, None

    # Periksa hingga 6 pesan asisten terakhir (opsi bisa tertutup pesan
    # klarifikasi singkat sesudahnya).
    assistant_msgs = [
        msg for msg in reversed(history or [])
        if getattr(msg, "role", "") == "assistant" and str(getattr(msg, "content", "") or "").strip()
    ][:6]

    resolved = []
    for idx in dict.fromkeys(choices):
        chosen, expanded, generic, source_id = _resolve_single_option(assistant_msgs, idx, raw=raw)
        if expanded is not None:
            resolved.append((idx, chosen, expanded, generic, source_id))

    if not resolved:
        return raw, None, None

    if len(resolved) == 1:
        idx, chosen, expanded, generic, source_id = resolved[0]
        return expanded, chosen, source_id

    chosen_parts = [chosen for _, chosen, _, _, _ in resolved if chosen]
    combined_chosen = "; ".join(dict.fromkeys(chosen_parts))
    idx_text = ", ".join(str(idx) for idx, _, _, _, _ in resolved)
    if combined_chosen:
        expanded = (
            f"{raw} (Melanjutkan pilihan nomor {idx_text} dari jawaban sebelumnya: "
            f"{combined_chosen})"
        )
    else:
        expanded = "; ".join(expanded for _, _, expanded, _, _ in resolved)
    source_id = resolved[0][4]
    return expanded, combined_chosen or None, source_id


def _resolve_numbered_option_reply(history: list, user_message: str) -> tuple[str, str | None]:
    """Jika user membalas dengan angka singkat (mis. '1'), petakan ke opsi bernomor pada balasan asisten terakhir."""
    expanded, chosen, _source_id = _resolve_numbered_option_reply_ex(history, user_message)
    return expanded, chosen


_FIGURE_NOUN_RE = r"(?:gambar|grafik|chart|diagram|ilustrasi|figure|visualisasi)"
_FIGURE_VERB_RE = r"(?:review|reviu|analisis|analisa|cek|periksa|bedah|jelaskan|ulas(?:kan)?|koreksi|tampilkan|buatkan)"


def _is_figure_review_request(message: str) -> bool:
    """True bila pesan meminta review gambar/grafik tertanam di dokumen.

    Mencakup frasa tombol ("review gambar/grafik di dokumen ini") dan teks
    ekspansi resolver angka ("1 ... Ya, review semua gambar/grafik ...").
    TIDAK cocok untuk penolakan ("Tidak, cukup review teksnya saja").
    """
    text = (message or "").lower()
    if re.search(_FIGURE_VERB_RE + r"\b.{0,45}?\b" + _FIGURE_NOUN_RE + r"(?:nya)?\b", text, flags=re.DOTALL):
        return True
    if re.search(
        r"\b" + _FIGURE_NOUN_RE + r"(?:nya)?\b.{0,30}?\b(?:di|dalam|pada|dari)\s+"
        r"(?:dokumen|file|pdf|docx|xlsx|pptx|skripsi|proposal|makalah|berkas)\b",
        text,
        flags=re.DOTALL,
    ):
        return True
    return False


def _latest_document_file_id(user_id: str) -> str | None:
    """File unggahan figure-capable terbaru milik user (fallback review gambar)."""
    try:
        from app.services.embedded_figures import FIGURE_CAPABLE_EXTENSIONS
        from app.services.workspace_service import list_files

        files = list_files(user_id, limit=100)
        uploads = [
            item for item in files
            if not str(item.get("folder_path") or "").strip().lower().startswith("hasil ai")
            and str(item.get("extension") or "").lower() in FIGURE_CAPABLE_EXTENSIONS
        ]
        uploads.sort(key=lambda item: float(item.get("modified_at") or 0.0), reverse=True)
        return str(uploads[0]["id"]) if uploads else None
    except Exception:
        return None

def _compact_document_with_audit(raw_text: str) -> str:
    import re
    raw = str(raw_text or "")
    words = len(re.findall(r"\b\w+\b", raw))
    dbl_spaces = len(re.findall(r"[A-Za-z0-9.,;:] {2,}[A-Za-z0-9]", raw))
    glued = list(dict.fromkeys(
        re.findall(r"[a-z]{3,}[.;:,][A-Z][a-z]{2,}", raw)
    ))[:12]
    headings = re.findall(r"(?m)^(\d+(?:\.\d+){1,3})\s+([^\n]{3,55})", raw)
    heading_list = ", ".join(f"{n} {t.strip()}" for n, t in headings[:45])

    text = re.sub(r"\.{4,}", " ", raw)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)

    m = re.search(r"\n\s*LAMPIRAN\b", text, flags=re.IGNORECASE)
    if m and len(text) - m.start() > 2200:
        head = text[:m.start()]
        tail = text[m.start():]
        text = (
            f"{head}\n\n{tail[:1100]}\n"
            "[... bagian tengah kode/lampiran dipadatkan otomatis ...]\n"
            f"{tail[-800:]}"
        )

    audit = (
        "[HASIL AUDIT OTOMATIS SISTEM (PRE-CHECK)]\n"
        f"- Estimasi jumlah kata utuh: {words} kata\n"
        f"- Spasi ganda antar-kata terdeteksi: {dbl_spaces} titik\n"
        f"- Contoh tanda baca tanpa spasi: {', '.join(glued) if glued else 'tidak ditemukan'}\n"
        f"- Urutan nomor subbab terdeteksi: {heading_list or 'tidak terdeteksi'}\n\n"
    )
    return audit + text.strip()

def _last_assistant_message(history: list):
    for msg in reversed(history or []):
        if getattr(msg, "role", "") == "assistant" and str(getattr(msg, "content", "") or "").strip():
            return msg
    return None


def _pending_file_expired(history: list, ttl_minutes: int = 30) -> bool:
    last_asst = _last_assistant_message(history)
    created = getattr(last_asst, "created_at", None) if last_asst is not None else None
    if created is None:
        return False
    if created.tzinfo is not None:
        created = created.astimezone(timezone.utc).replace(tzinfo=None)
    return datetime.now(timezone.utc).replace(tzinfo=None) - created > timedelta(minutes=ttl_minutes)


def _pending_option_bound(history: list, option_source_id: str | None) -> bool:
    """Opsi bernomor hanya boleh memproses file pending bila berasal dari menu terakhir yang masih segar."""
    if not option_source_id or _pending_file_expired(history):
        return False
    last_asst = _last_assistant_message(history)
    return last_asst is not None and getattr(last_asst, "id", None) == option_source_id


def _prepare_chat_turn(
    data: ChatRequest,
    current_user: User,
    db: Session,
    conv: Conversation,
    history: list,
    *,
    is_web_chat: bool,
    document_mode: bool = False,
) -> dict:
    """Preprocessing bersama Web Chat non-stream & stream.

    Menangani perintah chat, resolusi balasan bernomor, menu/pending file,
    konteks lampiran (dokumen/gambar/video), retrieval lintas sesi & RAG,
    skill akademik, hingga menyusun prompt master. Mengembalikan dict berisi
    "early" (respons langsung tanpa AI) atau seluruh konteks siap kirim.
    """
    from app.services.web_chat_commands import (
        automatic_upload_context_file_id,
        detect_document_request,
        handle_web_chat_command,
        is_pure_export_command,
        try_export_last_assistant_message,
    )
    from app.services.file_followups import (
        build_file_followup_block,
        followup_actions,
        map_option_to_instruction,
    )
    from app.services.workspace_service import WorkspaceError
    from app.services.audio_transcription_service import VIDEO_EXTENSIONS

    try:
        cmd_res = handle_web_chat_command(
            db, current_user, data.message, conv_id=conv.id, template_id=data.template_id
        ) if is_web_chat else None
        if cmd_res is None:
            cmd_res = handle_knowledge_persona_command(str(current_user.id), data.message)
        if cmd_res is None and is_web_chat and not data.file_id:
            cmd_res = try_export_last_assistant_message(
                db, current_user, conv.id, data.message, template_id=data.template_id
            )
    except WorkspaceError as ws_exc:
        raise HTTPException(status_code=400, detail=str(ws_exc)) from ws_exc
    if cmd_res is not None:
        _asst_content = cmd_res["answer"]
        _doc_ref = cmd_res.get("doc_ref")
        if isinstance(_doc_ref, dict) and _doc_ref.get("file_id"):
            _asst_content = append_doc_ref_marker(
                _asst_content,
                file_id=str(_doc_ref.get("file_id") or ""),
                title=str(_doc_ref.get("title") or ""),
                filename=str(_doc_ref.get("filename") or ""),
            )
        user_msg = Message(conversation_id=conv.id, role="user", content=data.message, skill=cmd_res["skill"])
        asst_msg = Message(conversation_id=conv.id, role="assistant", content=_asst_content, skill=cmd_res["skill"])
        conv.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.add(user_msg)
        db.add(asst_msg)
        db.commit()
        db.refresh(asst_msg)
        return {
            "early": {
                "skill": cmd_res["skill"],
                "answer": cmd_res["answer"],
                "assistant_message_id": asst_msg.id,
                "actions": cmd_res.get("actions"),
            }
        }

    def _clear_pending() -> None:
        conv.pending_file_content = None
        conv.pending_file_name = None
        conv.pending_file_ext = None
        conv.pending_file_id = None

    resolved_user_message, resolved_option_text, option_source_id = _resolve_numbered_option_reply_ex(
        history, data.message
    )
    effective_user_message = resolved_user_message
    _raw_low = (data.message or "").strip().lower()
    _has_pending = bool(
        conv.pending_file_content or conv.pending_file_id
    )
    if _has_pending and not data.file_id and _pending_file_expired(history):
        _clear_pending()
        db.add(conv)
        db.commit()
        _has_pending = False
    _pending_bound = _pending_option_bound(history, option_source_id)

    pending_file_block = ""
    pending_file_context: dict | None = None
    pending_image_data_urls: list[str] | None = None
    attached_ext = ""
    attached_filename = ""

    # --- Menu-first file upload flow ---
    from app.api.routes_files import IMAGE_EXTENSIONS

    _pending_selesai = bool(
        (resolved_option_text and str(resolved_option_text).strip().lower().startswith("selesai"))
        or _raw_low in {"selesai", "batal", "batal saja", "selesai ya", "cukup", "tidak usah", "gak usah"}
    )
    if _has_pending and _pending_selesai and not data.file_id:
        _done_name = conv.pending_file_name or "file"
        _clear_pending()
        _done_reply = (
            f"Baik, tidak ada tindakan tambahan untuk {_done_name}. "
            "File tetap tersimpan di File Saya dan dapat diproses kapan saja."
        )
        _save_message(db, conv.id, "user", data.message)
        _done_msg = Message(
            conversation_id=conv.id,
            role="assistant",
            content=_done_reply,
            skill="file_menu",
        )
        db.add(_done_msg)
        conv.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.add(conv)
        db.commit()
        db.refresh(_done_msg)
        return {
            "early": {
                "skill": "file_menu",
                "answer": _done_reply,
                "assistant_message_id": _done_msg.id,
                "document_content": None,
                "file_context": None,
                "actions": [],
            }
        }

    _pending_content_text = ""
    if (
        conv
        and resolved_option_text is not None
        and _pending_bound
        and (conv.pending_file_id or conv.pending_file_content)
        and (conv.pending_file_ext or "").lower() not in IMAGE_EXTENSIONS
    ):
        from app.services.pending_file_service import resolve_pending_content

        _pending_content_text = resolve_pending_content(
            str(current_user.id), conv
        )

    if _has_pending and _resolved_option_text is not None and not _pending_bound:
        # Menu sudah usang atau balasan opsi merujuk pesan lain: jangan proses file lama.
        _clear_pending()
        db.add(conv)
        db.commit()
    elif (
        conv
        and resolved_option_text is not None
        and _pending_bound
        and conv.pending_file_id
        and conv.pending_file_ext in IMAGE_EXTENSIONS
    ):
        data.file_id = conv.pending_file_id
        _clear_pending()
        db.add(conv)
        db.commit()
    elif (
        conv
        and resolved_option_text is not None
        and _pending_bound
        and (
            _pending_content_text
            or (
                conv.pending_file_id
                and (conv.pending_file_ext or "").lower() in VIDEO_EXTENSIONS
            )
        )
    ):
        option_instruction = map_option_to_instruction(resolved_option_text)
        pending_file_block = (
            f"{option_instruction}\n\n"
            f"Nama file: {conv.pending_file_name or 'dokumen'}\n\n"
            "--- AWAL DOKUMEN ---\n"
            f"{_pending_content_text}\n--- AKHIR DOKUMEN ---"
        )
        attached_ext = conv.pending_file_ext or ""
        attached_filename = conv.pending_file_name or "dokumen"
        pending_file_id = conv.pending_file_id

        # C14: ekstraksi frame visual video untuk vision saat file pending diproses.
        if pending_file_id and attached_ext in VIDEO_EXTENSIONS:
            try:
                from app.services.video_frames_service import get_workspace_video_frames

                _video_frames = get_workspace_video_frames(
                    str(current_user.id), pending_file_id
                )
            except Exception:
                _video_frames = []
            if _video_frames:
                pending_image_data_urls = _video_frames
                pending_file_context = {
                    "id": pending_file_id,
                    "filename": attached_filename,
                    "frames": len(_video_frames),
                }
                _frame_labels = "\n".join(
                    f"- Frame {i}" for i in range(1, len(_video_frames) + 1)
                )
                pending_file_block += (
                    f"\nCATATAN VIDEO VISION: {len(_video_frames)} frame dari video "
                    f"terlampir mengikuti pesan ini secara berurutan:\n{_frame_labels}\n"
                    "Frame di atas adalah cuplikan visual nyata dari video (yang tampak "
                    "di layar: slide, papan tulis, objek, teks). Gabungkan isi visual "
                    "frame dengan transkrip audio pada dokumen di atas bila membahas "
                    "video ini, sebutkan sebagai Frame 1, Frame 2, dst. sesuai urutan. "
                    "DILARANG mengarang isi frame yang tidak terlihat.\n"
                )

        _clear_pending()
        db.add(conv)
        db.commit()
        data.file_id = None
    elif data.file_id and conv and not data.skip_file_menu:
        # Unggahan file baru — simpan konteks, tampilkan opsi dulu, jangan proses AI segera.
        from pathlib import Path as _Path
        from app.services.workspace_service import read_file, WorkspaceError
        try:
            file_result = read_file(
                str(current_user.id),
                data.file_id,
                max_chars=1,
            )
            attached_ext = _Path(file_result.get("filename", "")).suffix.lower()
            attached_filename = file_result.get("filename", "file ini")
        except (WorkspaceError, OSError, ValueError):
            raise HTTPException(status_code=404, detail="Lampiran tidak ditemukan atau tidak dapat dibaca.")

        # Gambar diproses langsung melalui jalur vision (bukan ditahan di menu
        # pertama), sehingga perintah lanjutan dan balasan opsi bernomor (mis.
        # "3" untuk OCR) tetap mengikat gambar yang baru diunggah sebagai sumber
        # visual. Non-gambar tetap menggunakan alur menu pertama (paritas web).
        if attached_ext not in IMAGE_EXTENSIONS:
            from app.services.pending_file_service import set_pending_file

            set_pending_file(
                conv,
                file_id=data.file_id,
                filename=attached_filename,
                extension=attached_ext,
            )
            db.add(conv)
            db.commit()

            _figure_count = 0
            _options_block = build_file_followup_block(
                attached_ext, attached_filename, current_user.profession or "umum", _figure_count
            )
            _actions = followup_actions(attached_ext, current_user.profession or "umum", _figure_count, filename=attached_filename)

            _save_message(db, conv.id, "user", data.message)
            asst_msg = Message(
                conversation_id=conv.id,
                role="assistant",
                content=_options_block,
                skill="file_menu",
            )
            db.add(asst_msg)
            conv.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
            db.commit()
            db.refresh(asst_msg)
            return {
                "early": {
                    "skill": "file_menu",
                    "answer": _options_block,
                    "assistant_message_id": asst_msg.id,
                    "document_content": None,
                    "file_context": None,
                    "actions": _actions,
                }
            }

    history_text = _build_bounded_conversation_history(
        history,
        has_file=bool(data.file_id),
        document_mode=bool(document_mode),
        current_message=data.message or "",
    )

    # Retrieval otomatis percakapan terdahulu HANYA jika percakapan aktif masih kosong
    # atau pengguna secara eksplisit merujuk sesi/chat lain, agar topik percakapan aktif
    # (misalnya RPS mata kuliah yang baru disusun) tidak tertukar dengan sesi lain.
    explicit_cross_session = bool(
        re.search(
            r"\b(?:"
            r"percakapan\s+(?:lain|lama|terdahulu|kemarin|sebelumnya|tadi)|"
            r"chat\s+(?:lain|lama|terdahulu|kemarin|sebelumnya|tadi)|"
            r"sesi\s+(?:lain|lama|sebelumnya|kemarin|tadi)|"
            r"obrolan\s+(?:kita\s+)?(?:lain|lama|terdahulu|kemarin|sebelumnya|tadi)|"
            r"pernah\s+(?:kita|saya|aku)\s+bahas|"
            r"(?:yang\s+)?(?:tadi|kemarin)\s+kita\s+(?:bahas|bicara|diskusi)|"
            r"yang\s+(?:kita|saya|aku)\s+bahas\s+(?:tadi|kemarin|sebelumnya)|"
            r"bahas\s+(?:tadi|kemarin)|"
            r"seperti\s+yang\s+(?:tadi|kemarin|sebelumnya)(?:\s+(?:kita|saya|aku)\s+bahas)?|"
            r"seperti\s+tadi|"
            r"sebelumnya\s+kita\b|"
            r"sebelumnya\s+(?:saya|aku)\s+(?:bahas|bicara|diskusi|tanya|minta|membahas)|"
            r"yang\s+(?:saya|aku)\s+(?:minta|bahas|tanyakan)\s+(?:tadi|kemarin|sebelumnya)"
            r")\b",
            data.message or "",
            flags=re.IGNORECASE,
        )
    )
    past_history_text = ""
    if not data.file_id and (len(history) == 0 or explicit_cross_session):
        try:
            past_history_text = search_past_conversations(
                db=db,
                user_id=str(current_user.id),
                query=data.message,
                limit=5,
                max_chars=4500,
                exclude_conversation_id=str(conv.id),
            )
        except Exception:
            logger.exception("Retrieval percakapan lama gagal.")

    if past_history_text:
        history_text = "\n\n".join(
            part for part in (history_text, past_history_text) if part
        )

    # Deteksi otomatis pembuatan dokumen (semua format) & konteks unggahan terakhir untuk web chat.
    web_doc_request: tuple[str, str] | None = None
    if is_web_chat and not document_mode:
        web_doc_request = detect_document_request(effective_user_message)
        if web_doc_request is not None:
            document_mode = True

    effective_file_id = data.file_id
    _referenced_doc_id: str | None = None
    if not effective_file_id and is_web_chat:
        try:
            from app.services.web_chat_commands import resolve_referenced_generated_doc

            _referenced_doc_id = resolve_referenced_generated_doc(
                str(current_user.id),
                data.message,
                history,
                db=db,
                conversation_id=conv.id,
            )
        except Exception:
            logger.exception("Resolusi rujukan dokumen dari percakapan gagal.")
            _referenced_doc_id = None
        effective_file_id = _referenced_doc_id or automatic_upload_context_file_id(str(current_user.id), data.message)
    from_conversation_ref = bool(
        _referenced_doc_id and str(effective_file_id or "") == str(_referenced_doc_id)
    )

    # Review gambar tertanam: frasa tombol / balasan "1" pasca-review teks.
    figure_request = _is_figure_review_request(effective_user_message)
    if figure_request and not effective_file_id:
        effective_file_id = _latest_document_file_id(str(current_user.id))

    file_block = pending_file_block
    image_data_url = None
    image_data_urls = pending_image_data_urls
    file_context = pending_file_context if pending_file_context is not None else None
    figure_review_done = False
    figure_inventory: list[dict] = []
    if effective_file_id:
        from app.services.workspace_service import read_file, read_image_data_url, WorkspaceError

        try:
            file_result = read_file(
                str(current_user.id),
                effective_file_id,
                max_chars=DOC_SOURCE_READ_LIMIT,
            )
            ext = str(file_result.get("extension") or "").lower()
            attached_ext = ext
            attached_filename = file_result.get("filename") or ""
            file_context = {
                "id": str(effective_file_id),
                "filename": attached_filename,
                "auto": str(effective_file_id) != str(data.file_id or ""),
            }
            if from_conversation_ref:
                file_context["from_conversation"] = True
            from app.api.routes_files import IMAGE_EXTENSIONS
            from app.services.embedded_figures import FIGURE_CAPABLE_EXTENSIONS

            if ext in IMAGE_EXTENSIONS:
                image_data_url = read_image_data_url(str(current_user.id), effective_file_id)
                if not image_data_url:
                    raise WorkspaceError("File gambar tidak valid atau rusak.")
                file_block += (
                    "INSTRUKSI WAJIB ANALISIS GAMBAR: Pengguna melampirkan gambar terbaru di bawah ini. "
                    "Amati, baca teks/objek/grafik di dalamnya secara akurat, dan jelaskan HANYA isi visual nyata yang terlihat pada gambar terlampir ini. "
                    "DILARANG KERAS menebak, mengarang, atau mengambil konteks dari dokumen PDF/skripsi/chat sebelumnya.\n"
                    f"Nama file gambar: {file_result.get('filename', 'gambar.jpg')}\n"
                )
            elif figure_request and ext in FIGURE_CAPABLE_EXTENSIONS:
                from app.services.embedded_figures import get_workspace_figures

                figure_review_done = True
                figures = get_workspace_figures(str(current_user.id), effective_file_id)
                file_context["figures"] = len(figures)
                if figures:
                    image_data_urls = [f["data_url"] for f in figures if f.get("data_url")]
                    labels = "\n".join(
                        f"- Gambar {i}: {f['source']} ({f['width']}×{f['height']})"
                        for i, f in enumerate(figures, start=1)
                    )
                    doc_text = fit_document_text_to_budget(
                        _compact_document_with_audit(file_result.get("content") or ""),
                        20000,
                    )
                    file_block += (
                        "INSTRUKSI WAJIB REVIEW GAMBAR TERTANAM: Pengguna meminta review "
                        "gambar/grafik/diagram yang tertanam di dalam dokumen. "
                        f"{len(figures)} gambar terlampir mengikuti pesan ini secara berurutan.\n"
                        f"Daftar gambar:\n{labels}\n"
                        "Untuk SETIAP gambar (sebutkan sebagai Gambar 1, Gambar 2, dst. sesuai urutan): "
                        "jelaskan isi visualnya secara akurat — jenis grafik/gambar, judul & label sumbu, "
                        "nilai/tren/angka yang terbaca, dan kesimpulan dari gambar tersebut. "
                        "Bila ada caption atau rujukan gambar itu di teks dokumen, kaitkan. "
                        "DILARANG mengarang angka atau isi gambar yang tidak terlihat.\n\n"
                        "--- AWAL TEKS DOKUMEN (konteks caption/rujukan) ---\n"
                        f"{doc_text}\n--- AKHIR TEKS DOKUMEN ---\n"
                    )
                else:
                    file_block += (
                        "INSTRUKSI WAJIB: Pengguna meminta review gambar/grafik di dalam dokumen, "
                        "tetapi sistem TIDAK menemukan gambar tertanam yang cukup besar pada file berikut. "
                        f"Nama file: {file_result.get('filename', 'File')}\n"
                        "Jawab singkat dan jujur bahwa tidak ada gambar/grafik/diagram tertanam yang "
                        "terdeteksi pada dokumen tersebut, lalu sarankan pengguna mengunggah tangkapan "
                        "layar halaman/grafiknya sebagai file gambar terpisah pada pesan berikutnya. "
                        "DILARANG membahas atau mengarang isi gambar apa pun.\n"
                    )
            else:
                text = fit_document_text_to_budget(
                    _compact_document_with_audit(file_result.get("content") or ""),
                    DEFAULT_DOC_PROMPT_BUDGET,
                )
                if file_result.get("truncated"):
                    text += (
                        "\n\n[... DOKUMEN SUMBER TERPOTONG: ukuran melebihi batas baca "
                        f"{DOC_SOURCE_READ_LIMIT:,} karakter; bagian setelah batas tidak disertakan ...]"
                    )
                if from_conversation_ref:
                    file_block += (
                        "INSTRUKSI WAJIB REVISI/PELENGKAPAN DOKUMEN RUJUKAN: Pengguna merujuk dokumen tersimpan "
                        "dari percakapan ini (bukan unggahan baru). Gunakan naskah di bawah sebagai dokumen kerja; "
                        "lakukan perubahan yang diminta pengguna, pertahankan bagian yang tidak diminta berubah, "
                        "dan jangan mengarang isi di luar dokumen serta permintaan pengguna.\n"
                        f"Nama file: {file_result.get('filename', 'File')}\n"
                        f"Lokasi: {file_result.get('folder_path', '')}\n\n"
                        "--- AWAL DOKUMEN ---\n"
                        f"{text}\n--- AKHIR DOKUMEN ---\n"
                    )
                else:
                    file_block += (
                        "INSTRUKSI WAJIB: Pengguna melampirkan dokumen terbaru di bawah ini. "
                        "Fokus HANYA pada dokumen ini dan ABAIKAN dokumen/proposal/skripsi lain dari chat sebelumnya.\n"
                        f"Nama file: {file_result.get('filename', 'File')}\n"
                        f"Lokasi: {file_result.get('folder_path', '')}\n\n"
                        "--- AWAL DOKUMEN ---\n"
                        f"{text}\n--- AKHIR DOKUMEN ---\n"
                    )
                # C14: video turut disertakan frame visualnya (vision) bersama
                # transkrip audio — maks 8 frame tersebar merata, dideduplikasi.
                from app.services.audio_transcription_service import VIDEO_EXTENSIONS

                if ext in VIDEO_EXTENSIONS:
                    try:
                        from app.services.video_frames_service import (
                            get_workspace_video_frames,
                        )

                        _video_frames = get_workspace_video_frames(
                            str(current_user.id), effective_file_id
                        )
                    except Exception:
                        _video_frames = []
                    if _video_frames:
                        image_data_urls = _video_frames
                        file_context["frames"] = len(_video_frames)
                        _frame_labels = "\n".join(
                            f"- Frame {i}" for i in range(1, len(_video_frames) + 1)
                        )
                        file_block += (
                            f"\nCATATAN VIDEO VISION: {len(_video_frames)} frame dari video "
                            f"terlampir mengikuti pesan ini secara berurutan:\n{_frame_labels}\n"
                            "Frame di atas adalah cuplikan visual nyata dari video (yang tampak "
                            "di layar: slide, papan tulis, objek, teks). Gabungkan isi visual "
                            "frame dengan transkrip audio pada dokumen di atas bila membahas "
                            "video ini, sebutkan sebagai Frame 1, Frame 2, dst. sesuai urutan. "
                            "DILARANG mengarang isi frame yang tidak terlihat.\n"
                        )
                if ext in FIGURE_CAPABLE_EXTENSIONS and not document_mode:
                    try:
                        from app.services.embedded_figures import get_workspace_figures

                        figure_inventory = get_workspace_figures(
                            str(current_user.id), effective_file_id, with_data_url=False,
                        )
                    except Exception:
                        figure_inventory = []
        except (WorkspaceError, OSError, ValueError):
            raise HTTPException(
                status_code=404,
                detail="Lampiran tidak ditemukan atau tidak dapat dibaca.",
            )

    # Retrieval otomatis dokumen Workspace milik pengguna.
    # Hanya dijalankan jika percakapan masih baru atau pengguna secara eksplisit merujuk file tersimpan.
    explicit_workspace_ref = bool(
        re.search(
            r"\b(workspace|hasil\s+ai|file\s+(?:lama|tersimpan)|dokumen\s+(?:lama|tersimpan)|berkas\s+(?:lama|tersimpan)|gabungkan\s+file)\b",
            data.message or "",
            flags=re.IGNORECASE,
        )
    )
    if not effective_file_id and not pending_file_block and (len(history) == 0 or explicit_workspace_ref):
        try:
            rag_text = retrieve_rag_context(
                user_id=str(current_user.id),
                query=data.message,
                max_chars=9000,
            )
            if not rag_text and (len(history) == 0 or web_doc_request is None):
                rag_text = search_past_files(
                    user_id=str(current_user.id),
                    query=data.message,
                    limit=3,
                    max_chars=4500,
                )
            if rag_text:
                file_block = "\n\n".join(
                    part for part in (file_block, rag_text) if part
                )
        except Exception:
            logger.exception("Retrieval RAG dokumen gagal.")

    # Bila file terlampir, riwayat dapat membahas file/topik LAIN dari
    # giliran sebelumnya — tandai eksplisit agar model tidak mencampur
    # isi file lama ke jawaban atas file terbaru.
    if (effective_file_id or pending_file_block) and history_text:
        if from_conversation_ref:
            history_text = (
                "Catatan konteks: dokumen yang dirujuk pengguna sudah dimuat penuh pada blok dokumen; "
                "riwayat berikut hanya pelengkap untuk memahami maksud revisi/pelengkapan.\n"
                + history_text
            )
        else:
            history_text = (
                "Catatan konteks: riwayat berikut dapat membahas file/topik LAIN "
                "dari pesan sebelumnya. File terlampir pada pesan ini adalah fokus "
                "utama; abaikan isi file lama di riwayat dan gunakan riwayat hanya "
                "untuk memahami maksud percakapan (pilihan nomor, kelanjutan, koreksi).\n"
                + history_text
            )

    persona_block = build_user_persona_prompt_block(str(current_user.id))
    active_skill_labels: list[str] = []
    try:
        from app.services.academic_skill_router import resolve_skill_context

        skill_block, active_skill_labels = resolve_skill_context(
            data.message,
            filename=attached_filename or "",
            history=history,
            organization=current_user.organization or "",
            profession=current_user.profession or "umum",
            persona_block=persona_block,
            file_text=file_block,
        )
        if skill_block:
            file_block = "\n\n".join(
                part for part in (file_block, skill_block) if part
            )
    except Exception:
        logger.exception("Aktivasi academic skill router gagal.")

    prepared = prepare_master_prompt(
        user_message=effective_user_message,
        profession=current_user.profession or "umum",
        full_name=current_user.full_name or "",
        history_text=history_text,
        file_text=file_block,
        user_role=current_user.role or "user",
        document_mode=document_mode,
        persona_block=persona_block,
        organization=current_user.organization or "",
    )

    return {
        "effective_user_message": effective_user_message,
        "document_mode": document_mode,
        "history_text": history_text,
        "file_block": file_block,
        "file_context": file_context,
        "image_data_url": image_data_url,
        "image_data_urls": image_data_urls,
        "web_doc_request": web_doc_request,
        "active_skill_labels": active_skill_labels,
        "figure_review_done": figure_review_done,
        "figure_inventory": figure_inventory,
        "attached_ext": attached_ext,
        "attached_filename": attached_filename,
        "prepared": prepared,
    }


def _chat_impl(
    data: ChatRequest,
    current_user: User,
    db: Session,
    *,
    reservation_reference: str | None = None,
    document_mode: bool = False,
    cancel_event=None,
):
    # Samakan urutan routing model Web Chat & Telegram secara otomatis.
    data.model_id = "default"
    is_web_chat = reservation_reference is None

    # Pemeriksaan status akun. Kuota ditangani token_service.
    if current_user.status != "active":
        raise HTTPException(
            status_code=403,
            detail=(
                "Akun Anda belum disetujui admin. "
                "Status: menunggu persetujuan."
            ),
        )

    # Ambil atau buat percakapan
    if data.conversation_id:
        conv = _get_own_conversation(db, data.conversation_id, current_user)
    else:
        conv = Conversation(
            user_id=current_user.id,
            title=data.message[:80],  # judul = awal pesan pertama
        )
        db.add(conv)
        db.flush()

    if reservation_reference is None:
        try:
            from app.services.multimodal_sync_service import sync_telegram_link_conversation
            sync_telegram_link_conversation(db, str(current_user.id), str(conv.id))
        except Exception:
            logger.debug("Auto-sync thread Web->Telegram dilewati.")

    # Konteks: N pesan terakhir percakapan ini
    history = (
        db.query(Message)
        .filter(Message.conversation_id == conv.id)
        .order_by(Message.created_at.desc(), Message.role.asc())
        .limit(HISTORY_LIMIT)
        .all()
    )
    history = list(reversed(history))

    prep = _prepare_chat_turn(
        data,
        current_user,
        db,
        conv,
        history,
        is_web_chat=reservation_reference is None,
        document_mode=document_mode,
    )
    if prep.get("early"):
        early = prep["early"]
        return ChatResponse(
            conversation_id=conv.id,
            skill=early["skill"],
            answer=early["answer"],
            assistant_message_id=early["assistant_message_id"],
            document_content=early.get("document_content"),
            actions=early.get("actions"),
            file_context=early.get("file_context"),
        )

    effective_user_message = prep["effective_user_message"]
    document_mode = prep["document_mode"]
    history_text = prep["history_text"]
    file_block = prep["file_block"]
    file_context = prep["file_context"]
    image_data_url = prep["image_data_url"]
    image_data_urls = prep["image_data_urls"]
    web_doc_request = prep["web_doc_request"]
    active_skill_labels = prep["active_skill_labels"]
    figure_review_done = prep["figure_review_done"]
    figure_inventory = prep["figure_inventory"]
    attached_ext = prep["attached_ext"]
    attached_filename = prep["attached_filename"]
    prepared = prep["prepared"]

    # Estimasi prompt (termasuk gambar/frame vision) dipisahkan dari kapasitas output provider.
    estimated_prompt_tokens = max(
        1,
        estimate_tokens(prepared["prompt"])
        + estimate_image_tokens(image_data_url, image_data_urls),
    )
    _has_attached_context = bool(
        (file_block or "").strip() or image_data_url or image_data_urls
    )
    requested_output_tokens = (
        12000 if document_mode else (4096 if _has_attached_context else 2048)
    )
    estimated_tokens = estimated_prompt_tokens + requested_output_tokens

    # Reservasi saldo paket/top-up dan batas harian sebelum memanggil AI.
    reservation = reserve_tokens(
        db=db,
        user=current_user,
        estimated_tokens=estimated_tokens,
        estimated_prompt_tokens=estimated_prompt_tokens,
        requested_output_tokens=requested_output_tokens,
        reference=reservation_reference or f"chat:{conv.id}",
        description=(
            "Chat Telegram pusat ONE MASTER AI"
            if reservation_reference
            else "Chat aplikasi ONE MASTER AI"
        ),
    )

    # Simpan pesan user setelah reservasi berhasil.
    _save_message(db, conv.id, "user", data.message)

    try:
        result = master_agent(
            user_message=effective_user_message,
            profession=current_user.profession or "umum",
            history_text=history_text,
            file_text=file_block,
            prepared=prepared,
            model_id=data.model_id,
            document_mode=document_mode,
            max_output_tokens=(
                reservation.max_output_tokens
                if reservation is not None
                else (12000 if document_mode else 8192)
            ),
            image_data_url=image_data_url,
            image_data_urls=image_data_urls,
            cancel_event=cancel_event,
        )
    except ProviderCallError as exc:
        db.commit()

        if reservation is not None:
            if exc.safe_to_refund:
                cancel_reservation(db, reservation.id)
                raise HTTPException(
                    status_code=502,
                    detail=(
                        "Provider menolak permintaan. Reservasi token "
                        "telah dikembalikan."
                    ),
                ) from exc

            # Tagih pemakaian aktual yang dikembalikan provider; bila usage
            # tidak tersedia pada kegagalan ambigu, tagih estimasi tiktoken
            # agar pemakaian model (termasuk model gratis) tidak bocor.
            used_pt = max(0, int(getattr(exc, "prompt_tokens", 0) or 0))
            used_ct = max(0, int(getattr(exc, "completion_tokens", 0) or 0))
            used_total = used_pt + used_ct
            answer_text = getattr(exc, "answer", None) or ""

            if used_total <= 0:
                used_pt = max(1, estimated_prompt_tokens)
                used_ct = estimate_tokens(answer_text) if answer_text else 0
                used_total = used_pt + used_ct

            # Tampilkan jawaban parsial yang dikembalikan provider (jika ada)
            # tanpa memotong cadangan penuh.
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
                locked_reservation = (
                    db.query(TokenReservation)
                    .filter(TokenReservation.id == reservation.id)
                    .with_for_update()
                    .first()
                )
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
                        try:
                            db.add(
                                TokenReservationResult(
                                    reservation_id=reservation.id,
                                    user_id=current_user.id,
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
                            logger.exception(
                                "Gagal menyimpan bukti hasil error provider %s",
                                reservation.id,
                            )
                            db.rollback()
                    else:
                        cancel_reservation(db, reservation.id)
                    db.commit()
                else:
                    db.rollback()
            except Exception:
                db.rollback()

            raise HTTPException(
                status_code=502,
                detail=(
                    "Penyedia AI gagal memproses permintaan. Pemakaian token "
                    "yang dapat ditentukan telah ditagihkan dan sisa cadangan "
                    "dikembalikan."
                ),
            ) from exc

        raise HTTPException(
            status_code=502,
            detail="Layanan AI sedang tidak tersedia.",
        ) from exc

    except Exception as exc:
        if type(exc).__name__ == "ProviderCancelledError":
            used_pt = max(0, int(getattr(exc, "prompt_tokens", 0) or 0))
            used_ct = max(0, int(getattr(exc, "completion_tokens", 0) or 0))
            used_total = used_pt + used_ct
            used_model = getattr(exc, "model", None)
            if reservation is not None:
                try:
                    complete_reservation(db=db, reservation_id=reservation.id, actual_tokens=used_total, prompt_tokens=used_pt, completion_tokens=used_ct, skill=prepared["skill"], model=used_model)
                except Exception:
                    db.rollback()
            elif used_total > 0:
                record_direct_usage(
                    db,
                    current_user,
                    skill=prepared["skill"],
                    prompt_tokens=used_pt,
                    completion_tokens=used_ct,
                    total_tokens=used_total,
                    model=used_model,
                    description="Chat aplikasi dibatalkan pengguna (tanpa reservasi).",
                )
                db.commit()
            raise HTTPException(status_code=499, detail=f"cancelled_by_user:{used_total}") from exc

        # Exception yang tidak dikenal tidak dianggap aman untuk refund.
        db.commit()

        if reservation is not None:
            try:
                _mark_reservation_needs_review(
                    db,
                    reservation.id,
                    f"ambiguous_{type(exc).__name__}",
                )
            except Exception:
                db.rollback()

            raise HTTPException(
                status_code=503,
                detail=(
                    "Hasil pemrosesan AI belum dapat dipastikan. "
                    "Reservasi ditahan untuk pemeriksaan admin dan tidak "
                    "direfund otomatis."
                ),
            ) from exc

        raise HTTPException(
            status_code=502,
            detail="Layanan AI sedang tidak tersedia.",
        ) from exc

    # Catat provider aktual tanpa merekam prompt, jawaban, atau API key.
    logger.warning(
        "chat_provider provider=%s model=%s route=%s prompt_tokens=%s completion_tokens=%s",
        result.get("provider", "unknown"),
        result.get("model", "unknown"),
        result.get("provider_route", "unknown"),
        result.get("prompt_tokens"),
        result.get("completion_tokens"),
    )

    # Simpan pesan assistant terlebih dahulu agar memiliki ID permanen.
    assistant_message = Message(
        conversation_id=conv.id,
        role="assistant",
        content=result["answer"],
        skill=result["skill"],
    )
    db.add(assistant_message)
    db.flush()

    if reservation is not None:
        # Semua rute provider ditagihkan sesuai pemakaian aktual tercatat,
        # termasuk model gratis (Groq/OpenRouter) dan semantic cache hit.
        billed_total = result["total_tokens"]
        billed_prompt = result["prompt_tokens"]
        billed_comp = result["completion_tokens"]

        try:
            complete_reservation(
                db=db,
                reservation_id=reservation.id,
                actual_tokens=billed_total,
                prompt_tokens=billed_prompt,
                completion_tokens=billed_comp,
                skill=result["skill"],
                model=result.get("model"),
            )
        except Exception as exc:
            # Settlement gagal: kembalikan seluruh cadangan dan jangan
            # simpan hasil AI, agar potongan sesuai pemakaian (nol).
            try:
                cancel_reservation(db, reservation.id)
            except Exception:
                db.rollback()
            raise HTTPException(
                status_code=503,
                detail=(
                    "Settlement token gagal. Cadangan token telah "
                    "dikembalikan; hasil AI tidak disimpan."
                ),
            ) from exc

        # Simpan hasil AI dan tandai sebagai settled setelah settlement berhasil.
        db.add(
            TokenReservationResult(
                reservation_id=reservation.id,
                user_id=current_user.id,
                assistant_message_id=assistant_message.id,
                response_content=result["answer"],
                skill=result["skill"],
                prompt_tokens=billed_prompt,
                completion_tokens=billed_comp,
                total_tokens=billed_total,
                status="settled",
                settled_at=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        )
        db.commit()

    else:
        # Jalur non-reservasi tetap mencatat statistik dan memotong saldo.
        record_direct_usage(
            db,
            current_user,
            skill=result["skill"],
            prompt_tokens=result["prompt_tokens"],
            completion_tokens=result["completion_tokens"],
            total_tokens=result["total_tokens"],
            model=result.get("model"),
            description="Chat aplikasi ONE MASTER AI (tanpa reservasi).",
        )
        db.commit()

    # --- AUTO DOC ACTIONS (PARITAS BOT TELEGRAM UNTUK SEMUA FORMAT FILE) ---
    doc_actions: list[dict] | None = None
    created_doc_ref: dict | None = None
    if active_skill_labels and isinstance(result, dict) and result.get("answer"):
        _badge = "🧭 *Mode Spesialis Aktif: " + " & ".join(active_skill_labels) + "*\n\n"
        if not str(result["answer"]).lstrip().startswith("🧭"):
            result["answer"] = _badge + str(result["answer"]).lstrip()
    final_answer = result["answer"]
    if is_web_chat and web_doc_request is not None:
        doc_fmt, raw_doc_title = web_doc_request
        body_text = (result.get("document_content") or "").strip()
        if not body_text:
            # Jalur ekspor-murni (tanpa document_content dari agen): teks
            # jawaban hanya dipakai bila terbukti BUKAN klarifikasi yang
            # meminta data — teks pertanyaan tidak pernah menjadi file.
            _ans = (result.get("answer") or "").strip()
            from app.services.master_agent import _looks_like_clarification

            if (
                _ans
                and len(_ans) >= 100
                and "belum dapat diproses" not in _ans
                and not _looks_like_clarification(_ans)
            ):
                body_text = _ans
        if body_text:
            try:
                import secrets
                from app.services import telegram_workspace_service as ws_tg
                from app.services.document_title_helper import resolve_document_title, safe_filename_base
                from app.services.template_registry import _normalize_key
                from app.services.web_chat_commands import build_template_switch_actions, extract_template_from_text
                from app.services.workspace_service import WorkspaceError

                chosen_tpl = _normalize_key(data.template_id or "") or extract_template_from_text(data.message or "")
                if chosen_tpl:
                    body_text = re.sub(r"^\s*<!--\s*template\s*:[^>]+-->\s*\n?", "", body_text, flags=re.I)
                    body_text = f"<!-- template: {chosen_tpl} -->\n{body_text}"

                from app.services.document_title_helper import extract_explicit_filename_or_title
                has_explicit_title = bool(extract_explicit_filename_or_title(data.message or ""))
                is_surat_doc = bool(
                    re.search(
                        r"\b(surat(?:\s+(?:dinas|tugas|perintah|undangan|edaran|keputusan|keterangan|kuasa|pengantar|permohonan|pernyataan|balasan|resmi))?|nota\s+dinas|berita\s+acara|telaahan\s+staf|skripsi|tesis|disertasi|desertasi)\b",
                        data.message or "",
                        flags=re.IGNORECASE,
                    )
                )
                resolved_title = resolve_document_title(
                    raw_doc_title,
                    body_text,
                    conversation_id=conv.id,
                    db=db,
                    pure_export_checker=is_pure_export_command,
                    conv_model=Conversation,
                    prefer_content=(not has_explicit_title and not is_surat_doc),
                )
                safe_base = safe_filename_base(resolved_title or "Dokumen_AI")
                smart_filename = f"{safe_base}.{doc_fmt}"
                file_id = secrets.token_hex(6)

                ws_tg.create_user_document(
                    db=db,
                    user=current_user,
                    title=resolved_title or "Dokumen AI",
                    body_text=body_text,
                    file_format=doc_fmt,
                    file_id=file_id,
                )
                doc_actions = [
                    {
                        "type": "download_file",
                        "label": f"📄 Unduh {smart_filename}",
                        "file_id": file_id,
                        "filename": smart_filename,
                    },
                    *build_template_switch_actions(chosen_tpl),
                    {"type": "command", "label": "📁 Daftar File", "value": "/daftar_file"},
                ]
                created_doc_ref = {
                    "file_id": file_id,
                    "title": resolved_title or "Dokumen AI",
                    "filename": smart_filename,
                }
            except WorkspaceError as ws_err:
                final_answer = f"{final_answer}\n\n⚠️ File tidak dapat disimpan: {ws_err}"
            except Exception:
                logger.exception("Auto-create dokumen dari prompt web chat gagal.")

    # Opsi tindakan selanjutnya: selalu tampilkan setelah file diproses
    # (ekstensi apa pun), disesuaikan profesi user; slot review gambar
    # menjadi opsi pertama bila ada gambar tertanam yang belum direview.
    response_actions = doc_actions
    if (
        file_context
        and file_block
        and not document_mode
        and not doc_actions
    ):
        try:
            from app.services.file_followups import (
                UNIFIED_OPTIONS_MARKER,
                build_file_followup_block,
                followup_actions,
            )

            _figure_count = (
                len(figure_inventory)
                if (figure_inventory and not figure_review_done)
                else 0
            )
            _block = build_file_followup_block(
                attached_ext,
                attached_filename or "file ini",
                profession=current_user.profession or "umum",
                figure_count=_figure_count,
            )
            if UNIFIED_OPTIONS_MARKER not in final_answer:
                final_answer = final_answer.rstrip() + _block
                try:
                    assistant_message.content = final_answer
                    db.commit()
                except Exception:
                    db.rollback()
            response_actions = followup_actions(
                attached_ext,
                profession=current_user.profession or "umum",
                figure_count=_figure_count,
            )
        except Exception:
            logger.exception("Penyisipan opsi tindakan selanjutnya gagal.")

    if created_doc_ref:
        try:
            assistant_message.content = append_doc_ref_marker(
                final_answer,
                file_id=str(created_doc_ref.get("file_id") or ""),
                title=str(created_doc_ref.get("title") or ""),
                filename=str(created_doc_ref.get("filename") or ""),
            )
            db.commit()
        except Exception:
            db.rollback()

    return ChatResponse(
        conversation_id=conv.id,
        skill=result["skill"],
        answer=final_answer,
        assistant_message_id=assistant_message.id,
        reservation_id=reservation.id if reservation is not None else None,
        document_content=result.get("document_content"),
        file_context=file_context,
            actions=response_actions,
    )
