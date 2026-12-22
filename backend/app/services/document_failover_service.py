"""Failover aman untuk permintaan dokumen/file saat model utama (Sumopod) gagal.

Model cadangan (OpenRouter free / Groq) punya konteks jauh lebih kecil, jadi
prompt dokumen panjang tidak dipotong kasar: isi dokumen dipadatkan bertahap
per potongan (map), digabung (reduce) bila perlu, lalu prompt ringkas yang tetap
memuat instruksi asli + permintaan pengguna dikirim ke model cadangan.
"""

import re

from app.services.document_context_budget import fit_document_text_to_budget

DOC_FAILOVER_DIRECT_CHARS = 28000
DOC_FAILOVER_CHUNK_CHARS = 15000
DOC_FAILOVER_GROQ_PROMPT_CHARS = 16000
DOC_FAILOVER_MAX_NOTES_CHARS = 14000

_FENCE_BLOCK_RE = re.compile(
    r"--- AWAL DOKUMEN ---(.*?)--- AKHIR DOKUMEN ---",
    flags=re.S,
)
_MIN_BLOCK_TO_CONDENSE = 8000

_MAP_PROMPT = (
    "Anda membantu memadatkan potongan {idx}/{total} dari dokumen panjang agar muat pada model cadangan.\n"
    "Tugas: ekstrak SEMUA fakta penting, angka, nama, kode, tanggal, istilah teknis, judul/subbab, "
    "dan detail operasional dari potongan di bawah ini secara akurat dan setia pada teks asli.\n"
    "DILARANG mengarang, menambah asumsi, atau mengubah angka. Tulis catatan padat berupa poin-poin "
    "(maksimal 500 kata) dalam bahasa yang sama dengan dokumen.\n\n"
    "--- AWAL POTONGAN {idx}/{total} ---\n{chunk}\n--- AKHIR POTONGAN {idx}/{total} ---"
)

_REDUCE_PROMPT = (
    "Gabungkan dan padatkan catatan-catatan berikut menjadi satu ringkasan padat yang mempertahankan "
    "SEMUA fakta penting, angka, nama, kode, tanggal, dan istilah teknis. DILARANG mengarang atau "
    "menghilangkan angka. Tulis poin-poin padat dalam bahasa yang sama dengan catatan.\n\n"
    "--- AWAL CATATAN ---\n{chunk}\n--- AKHIR CATATAN ---"
)


class DocumentFailoverError(RuntimeError):
    """Semua provider cadangan gagal menangani permintaan dokumen."""


def _default_complete(
    prompt: str,
    max_output_tokens: int,
    *,
    allow_openrouter: bool = True,
    allow_groq: bool = True,
    image_data_url: str | None = None,
    image_data_urls: list[str] | None = None,
    cancel_event=None,
) -> dict:
    from app.services.llm_router import (
        RouterCancelledError,
        ask_groq_buffer,
        ask_openrouter_primary,
    )

    reasons: list[str] = []
    if allow_openrouter:
        try:
            return ask_openrouter_primary(
                prompt,
                max_output_tokens=max_output_tokens,
                image_data_url=image_data_url,
                image_data_urls=image_data_urls,
                cancel_event=cancel_event,
            )
        except RouterCancelledError:
            raise
        except Exception as exc:
            reasons.append(f"openrouter:{getattr(exc, 'reason', type(exc).__name__)}")
    if allow_groq and not (image_data_url or image_data_urls):
        try:
            return ask_groq_buffer(
                prompt,
                max_output_tokens=max_output_tokens,
                cancel_event=cancel_event,
            )
        except RouterCancelledError:
            raise
        except Exception as exc:
            reasons.append(f"groq:{getattr(exc, 'reason', type(exc).__name__)}")
    raise DocumentFailoverError("; ".join(reasons) or "no_backup_provider")


def split_chunks(text: str, size: int = DOC_FAILOVER_CHUNK_CHARS) -> list[str]:
    raw = str(text or "")
    if not raw:
        return []
    if len(raw) <= size:
        return [raw]
    chunks: list[str] = []
    pos = 0
    total = len(raw)
    while pos < total:
        end = min(total, pos + size)
        if end < total:
            nl = raw.rfind("\n", pos + size // 2, end)
            if nl != -1 and nl > pos:
                end = nl + 1
        chunks.append(raw[pos:end])
        pos = end
    return chunks


def _condense_document_text(text: str, complete, max_notes_chars: int, cancel_event=None) -> tuple[str, int, int]:
    total_pt = 0
    total_ct = 0
    chunks = split_chunks(text)
    total = len(chunks)
    note_parts: list[str] = []
    for idx, chunk in enumerate(chunks, start=1):
        res = complete(
            _MAP_PROMPT.format(idx=idx, total=total, chunk=chunk),
            max_output_tokens=1400,
            allow_openrouter=True,
            allow_groq=True,
            cancel_event=cancel_event,
        )
        total_pt += int(res.get("prompt_tokens", 0) or 0)
        total_ct += int(res.get("completion_tokens", 0) or 0)
        piece = str(res.get("text") or "").strip()
        if piece:
            note_parts.append(f"[Bagian {idx}/{total}]\n{piece}")
    if not note_parts:
        raise DocumentFailoverError("map_notes_empty")
    notes = "\n\n".join(note_parts)

    rounds = 0
    while len(notes) > max_notes_chars and rounds < 2:
        rounds += 1
        sub_chunks = split_chunks(notes, DOC_FAILOVER_CHUNK_CHARS)
        if len(sub_chunks) <= 1:
            break
        reduced_parts: list[str] = []
        for chunk in sub_chunks:
            res = complete(
                _REDUCE_PROMPT.format(chunk=chunk),
                max_output_tokens=1200,
                allow_openrouter=True,
                allow_groq=True,
                cancel_event=cancel_event,
            )
            total_pt += int(res.get("prompt_tokens", 0) or 0)
            total_ct += int(res.get("completion_tokens", 0) or 0)
            piece = str(res.get("text") or "").strip()
            if piece:
                reduced_parts.append(piece)
        if not reduced_parts:
            break
        merged = "\n\n".join(reduced_parts)
        if len(merged) >= len(notes):
            break
        notes = merged

    if len(notes) > max_notes_chars:
        notes = fit_document_text_to_budget(notes, max_notes_chars)
    return notes, total_pt, total_ct


def _complete_final(
    compact_prompt: str,
    max_output_tokens: int,
    complete,
    cancel_event=None,
) -> dict:
    try:
        return complete(
            compact_prompt,
            max_output_tokens=max_output_tokens,
            allow_openrouter=True,
            allow_groq=False,
            cancel_event=cancel_event,
        )
    except DocumentFailoverError as openrouter_err:
        groq_prompt = compact_prompt
        if len(groq_prompt) > DOC_FAILOVER_GROQ_PROMPT_CHARS:
            groq_prompt = fit_document_text_to_budget(groq_prompt, DOC_FAILOVER_GROQ_PROMPT_CHARS)
        try:
            return complete(
                groq_prompt,
                max_output_tokens=max_output_tokens,
                allow_openrouter=False,
                allow_groq=True,
                cancel_event=cancel_event,
            )
        except DocumentFailoverError:
            raise openrouter_err


def try_document_failover(
    prompt: str,
    max_output_tokens: int = 4096,
    *,
    complete=None,
    image_data_url: str | None = None,
    image_data_urls: list[str] | None = None,
    cancel_event=None,
) -> dict | None:
    """Coba selesaikan prompt dokumen/file memakai provider cadangan.

    Mengembalikan dict respons provider (dengan prompt_tokens/completion_tokens
    gabungan termasuk panggilan pemadatan) atau melempar DocumentFailoverError.
    RouterCancelledError dari provider diteruskan apa adanya.
    """
    raw = str(prompt or "")
    if not raw.strip():
        return None
    complete = complete or _default_complete
    out_cap = max(1, min(int(max_output_tokens or 4096), 4096))

    if image_data_url or image_data_urls:
        res = dict(complete(
            raw,
            max_output_tokens=out_cap,
            allow_openrouter=True,
            allow_groq=False,
            image_data_url=image_data_url,
            image_data_urls=image_data_urls,
            cancel_event=cancel_event,
        ))
        res["provider_route"] = "fallback_vision"
        return res

    if len(raw) <= DOC_FAILOVER_DIRECT_CHARS:
        res = dict(complete(
            raw,
            max_output_tokens=out_cap,
            allow_openrouter=True,
            allow_groq=True,
            cancel_event=cancel_event,
        ))
        res["provider_route"] = "fallback_direct"
        return res

    extra_pt = 0
    extra_ct = 0
    blocks = [
        m for m in _FENCE_BLOCK_RE.finditer(raw)
        if len(m.group(1)) > _MIN_BLOCK_TO_CONDENSE
    ]
    if blocks:
        pieces: list[str] = []
        cursor = 0
        total_doc_chars = sum(len(m.group(1)) for m in blocks)
        for m in blocks:
            inner = m.group(1)
            pieces.append(raw[cursor:m.start()])
            overhead = len(raw) - total_doc_chars
            notes_budget = min(
                DOC_FAILOVER_MAX_NOTES_CHARS,
                max(4000, DOC_FAILOVER_DIRECT_CHARS - overhead - 400),
            )
            notes, pt, ct = _condense_document_text(inner, complete, notes_budget, cancel_event=cancel_event)
            extra_pt += pt
            extra_ct += ct
            pieces.append(
                "--- AWAL DOKUMEN ---\n"
                "[ISI DOKUMEN ASLI DIPADATKAN BERTAHAP UNTUK MODEL CADANGAN - "
                "catatan berikut merangkum seluruh bagian dokumen secara berurutan]\n"
                f"{notes}\n--- AKHIR DOKUMEN ---"
            )
            cursor = m.end()
        pieces.append(raw[cursor:])
        compact = "".join(pieces)
        route = "fallback_padat"
    else:
        compact = raw
        route = "fallback_padat"

    if len(compact) > DOC_FAILOVER_DIRECT_CHARS:
        compact = fit_document_text_to_budget(compact, DOC_FAILOVER_DIRECT_CHARS)

    res = dict(_complete_final(compact, out_cap, complete, cancel_event=cancel_event))
    res["prompt_tokens"] = int(res.get("prompt_tokens", 0) or 0) + extra_pt
    res["completion_tokens"] = int(res.get("completion_tokens", 0) or 0) + extra_ct
    res["provider_route"] = route
    return res
