"""Pemadatan teks dokumen panjang agar bagian awal dan akhir tetap masuk konteks prompt."""

import re

DEFAULT_DOC_PROMPT_BUDGET = 120000
_HEAD_RATIO = 0.6
_MAX_OUTLINE_CHARS = 4000


def _extract_outline(text: str, max_chars: int = _MAX_OUTLINE_CHARS) -> str:
    lines: list[str] = []
    seen: set[str] = set()
    total = 0
    for raw in (text or "").splitlines():
        s = raw.strip()
        if not s or len(s) > 100:
            continue
        is_heading = bool(
            re.match(r"^#{1,6}\s+\S", s)
            or re.match(r"^(?:\d+(?:\.\d+)*[.)]?|[IVXLC]+[.)])\s+\S", s)
            or (s.isupper() and 4 <= len(s) <= 70)
        )
        if not is_heading:
            continue
        item = s.lstrip("#").strip()
        key = item.lower()
        if key in seen:
            continue
        piece = f"- {item}"
        if total + len(piece) + 1 > max_chars:
            break
        seen.add(key)
        lines.append(piece)
        total += len(piece) + 1
    return "\n".join(lines)


def _cut_at_newline(text: str, index: int, *, from_end: bool) -> int:
    if index <= 0 or index >= len(text):
        return index
    if from_end:
        nl = text.find("\n", index, min(len(text), index + 200))
        return nl if nl != -1 else index
    nl = text.rfind("\n", max(0, index - 200), index)
    return nl if nl != -1 else index


def fit_document_text_to_budget(text: str, max_chars: int = DEFAULT_DOC_PROMPT_BUDGET) -> str:
    """Untuk teks > max_chars: pertahankan kepala + ekor dokumen, sisipkan peta
    judul/subbab dari bagian tengah yang dipadatkan. Teks <= max_chars apa adanya."""
    raw = str(text or "")
    if max_chars <= 0 or len(raw) <= max_chars:
        return raw

    reserve = 1600
    usable = max(2000, max_chars - reserve)
    head_end = _cut_at_newline(raw, int(usable * _HEAD_RATIO), from_end=False)
    tail_start = _cut_at_newline(raw, len(raw) - (usable - int(usable * _HEAD_RATIO)), from_end=True)
    if tail_start <= head_end:
        head_end = int(usable * _HEAD_RATIO)
        tail_start = len(raw) - (usable - head_end)

    middle = raw[head_end:tail_start]
    outline = _extract_outline(middle)
    notice = (
        f"\n\n[... BAGIAN TENGAH DOKUMEN DIPADATKAN OTOMATIS: {len(middle)} karakter tidak disertakan. "
        "Gunakan daftar judul/subbab berikut sebagai peta bagian tengah; "
        "jangan mengarang isi yang tidak terlihat ...]\n"
    )
    if outline:
        notice += f"Judul/subbab terdeteksi di bagian tengah:\n{outline}\n"
    notice += "\n"

    usable = max_chars - len(notice)
    if usable < 4000:
        notice = (
            f"\n\n[... BAGIAN TENGAH DOKUMEN ({len(middle)} karakter) DIPADATKAN OTOMATIS ...]\n\n"
        )
        usable = max(1000, max_chars - len(notice))

    head_budget = int(usable * _HEAD_RATIO)
    tail_budget = usable - head_budget
    head_end = _cut_at_newline(raw, head_budget, from_end=False)
    tail_start = _cut_at_newline(raw, len(raw) - tail_budget, from_end=True)
    if tail_start <= head_end:
        head_end = head_budget
        tail_start = len(raw) - tail_budget

    head = raw[:head_end].rstrip()
    tail = raw[tail_start:].lstrip()
    result = f"{head}{notice}{tail}"
    return result[:max_chars] if len(result) > max_chars else result
