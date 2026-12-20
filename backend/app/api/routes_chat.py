"""Chat dengan penyimpanan riwayat percakapan per user."""

import logging
import re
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
)
from app.services.token_counter import estimate_tokens


router = APIRouter(prefix="/api/v1", tags=["chat"])
logger = logging.getLogger(__name__)

# Jumlah pesan terakhir yang dikirim sebagai konteks ke AI
HISTORY_LIMIT = 16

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
    cleaned = re.sub(r"<<<[A-Z0-9_]+>>>", "", str(raw_text or ""))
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


def _build_bounded_conversation_history(
    history: list,
    *,
    has_file: bool = False,
    document_mode: bool = False,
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

    recent = list(history[-max_messages:])
    while recent and getattr(recent[0], "role", "") != "user":
        recent.pop(0)

    lines = []
    for msg in recent:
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


@router.post("/chat/stream")
async def chat_stream(
    data: ChatRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Streaming jawaban chat via SSE (text/event-stream). Setiap chunk: data: {...}\n\n."""
    import json as _json

    from app.services.master_agent import master_agent_stream, prepare_master_prompt
    from app.services.token_service import reserve_tokens, complete_reservation
    from app.services.knowledge_rag_service import build_user_persona_prompt_block

    if current_user.status != "active":
        raise HTTPException(status_code=403, detail="Akun Anda belum disetujui admin.")

    if data.conversation_id:
        conv = _get_own_conversation(db, data.conversation_id, current_user)
    else:
        conv = Conversation(user_id=current_user.id, title=data.message[:80])
        db.add(conv)
        db.flush()

    _save_message(db, conv.id, "user", data.message)

    history = (
        db.query(Message)
        .filter(Message.conversation_id == conv.id)
        .order_by(Message.id.asc())
        .all()
    )
    history_text = _build_bounded_conversation_history(
        history, has_file=bool(data.file_id), document_mode=False
    )
    persona_block = build_user_persona_prompt_block(str(current_user.id))
    prepared = prepare_master_prompt(
        user_message=data.message,
        profession=current_user.profession or "umum",
        full_name=current_user.full_name or "",
        history_text=history_text,
        file_text="",
        user_role=current_user.role or "user",
        document_mode=False,
        persona_block=persona_block,
        organization=current_user.organization or "",
    )
    estimated_prompt_tokens = max(1, estimate_tokens(prepared["prompt"]))
    requested_output_tokens = 8192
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

    async def _gen():
        meta = None
        try:
            async for piece in master_agent_stream(
                user_message=data.message,
                profession=current_user.profession or "umum",
                history_text=history_text,
                file_text="",
                prepared=prepared,
                model_id="default",
                document_mode=False,
                max_output_tokens=requested_output_tokens,
                image_data_url=None,
                image_data_urls=None,
            ):
                if isinstance(piece, dict) and piece.get("__meta__"):
                    meta = piece
                    continue
                yield f"data: {_json.dumps({'delta': piece}, ensure_ascii=False)}\n\n"
            answer = (meta or {}).get("answer", "")
            yield f"data: {_json.dumps({'done': True, 'answer': answer, 'provider': (meta or {}).get('provider', 'unknown'), 'model': (meta or {}).get('model', '')}, ensure_ascii=False)}\n\n"
        except Exception as exc:
            yield f"data: {_json.dumps({'error': str(exc)[:400]}, ensure_ascii=False)}\n\n"
        finally:
            if reservation is not None:
                try:
                    complete_reservation(
                        db,
                        reservation.id,
                        actual_tokens=(meta or {}).get("total_tokens", estimated_tokens),
                        prompt_tokens=(meta or {}).get("prompt_tokens", estimated_prompt_tokens),
                        completion_tokens=(meta or {}).get("completion_tokens", requested_output_tokens),
                    )
                except Exception:
                    pass

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )

# === NUMBERED_OPTION_RESOLUTION_HELPER ===
_WS_RE = re.compile(r"\s+")
_NUM_REPLY_RE = re.compile(r"^\s*(?:opsi\s+|pilihan\s+|nomor\s+|no\.?\s*)?(\d{1,2})\s*[.)]?\s*$", flags=re.IGNORECASE)
# Baris opsi bernomor: dukung "1. Teks", "1) Teks", "1: Teks", "- 1. Teks",
# "Opsi 1: Teks", "Pilihan nomor 2 - Teks", "**1. Teks**", "### 1. Teks".
_ANY_NUM_LINE_RE = re.compile(
    r"(?m)^\s*(?:[-*•]\s*)?(?:#{1,3}\s*)?(?:\*\*)?(?:opsi|pilihan(?:\s+nomor)?|nomor|no\.?)?\s*\d{1,2}(?:\*\*)?\s*[.)\]:\-–—]\s+(.+)$",
    flags=re.IGNORECASE,
)


def _numbered_line_for_index(content: str, idx: int) -> str | None:
    line_re = re.compile(
        rf"(?m)^\s*(?:[-*•]\s*)?(?:#{{1,3}}\s*)?(?:\*\*)?(?:opsi|pilihan(?:\s+nomor)?|nomor|no\.?)?\s*{idx}(?:\*\*)?\s*[.)\]:\-–—]\s+(.+)$",
        flags=re.IGNORECASE,
    )
    found = line_re.findall(content or "")
    if not found:
        return None
    return _WS_RE.sub(" ", found[0]).strip(" *`")


def _unified_option_for_index(content: str, idx: int) -> str | None:
    """Ambil baris ke-idx dari blok 'Tindakan selanjutnya' pada pesan."""
    marker = "Tindakan selanjutnya"
    pos = (content or "").rfind(marker)
    if pos < 0:
        return None
    tail = content[pos:]
    lines = _ANY_NUM_LINE_RE.findall(tail)
    if idx < 1 or idx > len(lines):
        return None
    cleaned = _WS_RE.sub(" ", lines[idx - 1]).strip(" *`")
    return cleaned or None


def _resolve_numbered_option_reply(history: list, user_message: str) -> tuple[str, str | None]:
    """Jika user membalas dengan angka singkat (mis. '1'), petakan ke opsi bernomor pada balasan asisten terakhir."""
    raw = (user_message or "").strip()
    m = _NUM_REPLY_RE.match(raw)
    if not m:
        return raw, None
    idx = int(m.group(1))
    if idx < 1 or not history:
        return raw, None

    # Periksa hingga 3 pesan asisten terakhir (opsi bisa tertutup pesan
    # klarifikasi singkat sesudahnya).
    assistant_msgs = [
        msg for msg in reversed(history)
        if getattr(msg, "role", "") == "assistant" and str(getattr(msg, "content", "") or "").strip()
    ][:3]

    # Prioritas tertinggi: blok opsi terpadu "Tindakan selanjutnya"
    # (file_followups) di akhir pesan — nomornya persis urutan daftar itu,
    # didahulukan dari daftar bernomor mana pun di badan jawaban.
    for msg in assistant_msgs:
        content = getattr(msg, "content", "") or ""
        unified = _unified_option_for_index(content, idx)
        if unified:
            expanded = f"{raw} (Melanjutkan pilihan nomor {idx} dari tindakan selanjutnya: {unified})"
            return expanded, unified

    # Berikutnya: opsi review gambar format lama (build_figure_offer).
    # Daftar bernomor di badan review bisa berisi baris "1. ..." lain yang
    # lebih dulu muncul — balasan "1"/"2" atas pertanyaan penutup ini harus
    # menang dari daftar isi tersebut.
    _figure_offer_lines = {
        1: "Ya, review semua gambar/grafik di dokumen ini",
        2: "Tidak, cukup review teksnya saja",
    }
    if idx in _figure_offer_lines:
        for msg in assistant_msgs:
            content = getattr(msg, "content", "") or ""
            if "review semua gambar/grafik di dokumen ini" in content:
                chosen = _figure_offer_lines[idx]
                expanded = f"{raw} (Melanjutkan pilihan nomor {idx} dari jawaban sebelumnya: {chosen})"
                return expanded, chosen

    for msg in assistant_msgs:
        chosen = _numbered_line_for_index(getattr(msg, "content", "") or "", idx)
        if chosen:
            expanded = f"{raw} (Melanjutkan pilihan nomor {idx} dari jawaban sebelumnya: {chosen})"
            return expanded, chosen

    # Fallback generik dari pesan asisten terbaru yang memuat daftar bernomor.
    for msg in assistant_msgs:
        any_numbered = _ANY_NUM_LINE_RE.findall(getattr(msg, "content", "") or "")
        if any_numbered:
            parts = []
            for i, t in enumerate(any_numbered[:8]):
                cleaned_t = _WS_RE.sub(" ", t).strip(" *`")[:100]
                parts.append(f"{i+1}. {cleaned_t}")
            joined = " | ".join(parts)
            expanded = f"{raw} (Memilih nomor {idx} dari daftar opsi sebelumnya: {joined})"
            return expanded, None
    return raw, None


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
    is_web_chat = reservation_reference is None
    try:
        cmd_res = handle_web_chat_command(db, current_user, data.message, conv_id=conv.id, template_id=data.template_id) if is_web_chat else None
        if cmd_res is None:
            cmd_res = handle_knowledge_persona_command(str(current_user.id), data.message)
        if cmd_res is None and is_web_chat and not data.file_id:
            cmd_res = try_export_last_assistant_message(db, current_user, conv.id, data.message, template_id=data.template_id)
    except WorkspaceError as ws_exc:
        raise HTTPException(status_code=400, detail=str(ws_exc)) from ws_exc
    if cmd_res is not None:
        user_msg = Message(conversation_id=conv.id, role="user", content=data.message, skill=cmd_res["skill"])
        asst_msg = Message(conversation_id=conv.id, role="assistant", content=cmd_res["answer"], skill=cmd_res["skill"])
        conv.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.add(user_msg)
        db.add(asst_msg)
        db.commit()
        db.refresh(asst_msg)
        return ChatResponse(
            conversation_id=conv.id,
            skill=cmd_res["skill"],
            answer=cmd_res["answer"],
            assistant_message_id=asst_msg.id,
            actions=cmd_res.get("actions"),
        )

    # Konteks: N pesan terakhir percakapan ini
    history = (
        db.query(Message)
        .filter(Message.conversation_id == conv.id)
        .order_by(Message.created_at.desc(), Message.role.asc())
        .limit(HISTORY_LIMIT)
        .all()
    )
    history = list(reversed(history))

    # Baca konteks riwayat aktif secara dinamis (12 pesan umum, 8 dokumen, 6 dengan lampiran).
    resolved_user_message, _resolved_option_text = _resolve_numbered_option_reply(history, data.message)
    effective_user_message = resolved_user_message

    # --- Menu-first file upload flow ---
    # Jika ada file yang tertunda (pending) dan pengguna memilih opsi, proses file pending tersebut.
    if conv and _resolved_option_text and (
        conv.pending_file_content
        or (conv.pending_file_id and conv.pending_file_ext in VIDEO_EXTENSIONS)
    ):
        option_instruction = map_option_to_instruction(_resolved_option_text)
        file_block = (
            f"{option_instruction}\n\n"
            f"Nama file: {conv.pending_file_name or 'dokumen'}\n\n"
            "--- AWAL DOKUMEN ---\n"
            f"{conv.pending_file_content}\n--- AKHIR DOKUMEN ---"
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
                image_data_urls = _video_frames
                file_context = {
                    "id": pending_file_id,
                    "filename": attached_filename,
                    "frames": len(_video_frames),
                }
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

        conv.pending_file_content = None
        conv.pending_file_name = None
        conv.pending_file_ext = None
        conv.pending_file_id = None
        db.add(conv)
        db.commit()
        data.file_id = None
    elif data.file_id and conv:
        # Unggahan file baru — simpan konteks, tampilkan opsi dulu, jangan proses AI segera.
        from pathlib import Path as _Path
        from app.services.workspace_service import read_file, WorkspaceError
        try:
            file_result = read_file(
                str(current_user.id),
                data.file_id,
            )
            attached_ext = _Path(file_result.get("filename", "")).suffix.lower()
            attached_filename = file_result.get("filename", "file ini")
        except (WorkspaceError, OSError, ValueError):
            raise HTTPException(status_code=404, detail="Lampiran tidak ditemukan atau tidak dapat dibaca.")

        from app.api.routes_files import IMAGE_EXTENSIONS

        # Gambar diproses langsung melalui jalur vision (bukan ditahan di menu
        # pertama), sehingga perintah lanjutan dan balasan opsi bernomor (mis.
        # "3" untuk OCR) tetap mengikat gambar yang baru diunggah sebagai sumber
        # visual. Non-gambar tetap menggunakan alur menu pertama (paritas web).
        if attached_ext not in IMAGE_EXTENSIONS:
            text = _compact_document_with_audit(file_result.get("content") or "")
            conv.pending_file_content = text
            conv.pending_file_name = attached_filename
            conv.pending_file_ext = attached_ext
            conv.pending_file_id = data.file_id
            db.add(conv)
            db.commit()

            _figure_count = 0
            _options_block = build_file_followup_block(
                attached_ext, attached_filename, current_user.profession or "umum", _figure_count
            )
            _actions = followup_actions(attached_ext, current_user.profession or "umum", _figure_count)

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
            return ChatResponse(
                conversation_id=conv.id,
                skill="file_menu",
                answer=_options_block,
                assistant_message_id=asst_msg.id,
                document_content=None,
                file_context=None,
                actions=_actions,
            )

    history_text = _build_bounded_conversation_history(
        history,
        has_file=bool(data.file_id),
        document_mode=bool(document_mode),
    )

    # Retrieval otomatis percakapan terdahulu HANYA jika percakapan aktif masih kosong
    # atau pengguna secara eksplisit merujuk sesi/chat lain, agar topik percakapan aktif
    # (misalnya RPS mata kuliah yang baru disusun) tidak tertukar dengan sesi lain.
    explicit_cross_session = bool(
        re.search(
            r"\b(percakapan\s+(?:lain|lama|terdahulu|kemarin)|chat\s+(?:lain|lama|kemarin)|sesi\s+(?:lain|lama|sebelumnya)|pernah\s+kita\s+bahas)\b",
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
    if not effective_file_id and is_web_chat:
        effective_file_id = automatic_upload_context_file_id(str(current_user.id), data.message)

    # Review gambar tertanam: frasa tombol / balasan "1" pasca-review teks.
    figure_request = _is_figure_review_request(effective_user_message)
    if figure_request and not effective_file_id:
        effective_file_id = _latest_document_file_id(str(current_user.id))

    file_block = ""
    image_data_url = None
    image_data_urls: list[str] | None = None
    file_context: dict | None = None
    figure_review_done = False
    figure_inventory: list[dict] = []
    attached_ext = ""
    attached_filename = ""
    if effective_file_id:
        from app.services.workspace_service import read_file, read_image_data_url, WorkspaceError

        try:
            file_result = read_file(
                str(current_user.id),
                effective_file_id,
                max_chars=120000,
            )
            ext = str(file_result.get("extension") or "").lower()
            attached_ext = ext
            attached_filename = file_result.get("filename") or ""
            file_context = {
                "id": str(effective_file_id),
                "filename": attached_filename,
                "auto": str(effective_file_id) != str(data.file_id or ""),
            }
            from app.api.routes_files import IMAGE_EXTENSIONS
            from app.services.embedded_figures import FIGURE_CAPABLE_EXTENSIONS

            if ext in IMAGE_EXTENSIONS:
                image_data_url = read_image_data_url(str(current_user.id), effective_file_id)
                if not image_data_url:
                    raise WorkspaceError("File gambar tidak valid atau rusak.")
                file_block = (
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
                    doc_text = _compact_document_with_audit(
                        file_result.get("content") or ""
                    )[:20000]
                    file_block = (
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
                    file_block = (
                        "INSTRUKSI WAJIB: Pengguna meminta review gambar/grafik di dalam dokumen, "
                        "tetapi sistem TIDAK menemukan gambar tertanam yang cukup besar pada file berikut. "
                        f"Nama file: {file_result.get('filename', 'File')}\n"
                        "Jawab singkat dan jujur bahwa tidak ada gambar/grafik/diagram tertanam yang "
                        "terdeteksi pada dokumen tersebut, lalu sarankan pengguna mengunggah tangkapan "
                        "layar halaman/grafiknya sebagai file gambar terpisah pada pesan berikutnya. "
                        "DILARANG membahas atau mengarang isi gambar apa pun.\n"
                    )
            else:
                text = _compact_document_with_audit(file_result.get("content") or "")
                file_block = (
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
    if not effective_file_id and (len(history) == 0 or explicit_workspace_ref):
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
    if effective_file_id and history_text:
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

        _fr = locals().get("file_result")
        attached_fname = str(_fr.get("filename") or "") if isinstance(_fr, dict) else ""
        skill_block, active_skill_labels = resolve_skill_context(
            data.message,
            filename=attached_fname,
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

    # Siapkan prompt lengkap sebelum reservasi.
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

    # Estimasi prompt dipisahkan dari kapasitas output provider.
    estimated_prompt_tokens = max(1, estimate_tokens(prepared["prompt"]))
    requested_output_tokens = 12000 if document_mode else 2048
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
        import sys as _sys
        _debug_frames = len(image_data_urls or [])
        _debug_file_block = len(file_block or "")
        print(f"[C14_DEBUG] image_data_urls={_debug_frames} file_block_len={_debug_file_block} effective_user_message={effective_user_message[:60]!r}", file=_sys.stderr)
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

            # Tagih hanya pemakaian aktual yang dikembalikan provider;
            # sisanya dikembalikan ke saldo agar potongan sesuai pemakaian.
            used_pt = max(0, int(getattr(exc, "prompt_tokens", 0) or 0))
            used_ct = max(0, int(getattr(exc, "completion_tokens", 0) or 0))
            used_total = used_pt + used_ct

            # Tampilkan jawaban parsial yang dikembalikan provider (jika ada)
            # tanpa memotong cadangan penuh.
            if exc.answer:
                assistant_message = Message(
                    conversation_id=conv.id,
                    role="assistant",
                    content=exc.answer,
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
                    "Penyedia AI gagal memproses permintaan. "
                    "Cadangan token yang tidak terpakai telah dikembalikan."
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
                db.add(TokenUsage(user_id=current_user.id, skill=prepared["skill"], prompt_tokens=used_pt, completion_tokens=used_ct, total_tokens=used_total, model=used_model))
                db.commit()
            raise HTTPException(status_code=499, detail=f"cancelled_by_user:{used_total}") from exc

        # Exception yang tidak dikenal tidak dianggap aman untuk refund.
        db.commit()

        if reservation is not None:
            try:
                locked_reservation = (
                    db.query(TokenReservation)
                    .filter(TokenReservation.id == reservation.id)
                    .with_for_update()
                    .first()
                )
                if locked_reservation is not None and locked_reservation.status == "pending":
                    # Kembalikan seluruh cadangan karena pemakaian aktual
                    # tidak dapat ditentukan pada error tak terduga.
                    cancel_reservation(db, reservation.id)
                    db.commit()
                else:
                    db.rollback()
            except Exception:
                db.rollback()

            raise HTTPException(
                status_code=503,
                detail=(
                    "Hasil pemrosesan AI belum dapat dipastikan. "
                    "Reservasi ditahan untuk pemeriksaan admin."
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
        # Admin tidak menggunakan reservasi, tetapi statistik tetap dicatat.
        db.add(
            TokenUsage(
                user_id=current_user.id,
                skill=result["skill"],
                prompt_tokens=result["prompt_tokens"],
                completion_tokens=result["completion_tokens"],
                total_tokens=result["total_tokens"],
                model=result.get("model"),
            )
        )
        db.commit()

    # --- AUTO DOC ACTIONS (PARITAS BOT TELEGRAM UNTUK SEMUA FORMAT FILE) ---
    doc_actions: list[dict] | None = None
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
