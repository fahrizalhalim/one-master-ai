"""Penanda rujukan dokumen tersimpan pada konten pesan asisten.

Marker disimpan di ekor konten Message (DB) agar percakapan berikutnya bisa
menemukan file Workspace hasil generasi AI sebelumnya, lalu dibersihkan dari
tampilan UI dan diganti label ringkas saat masuk prompt model.
"""

import json
import re

_DOC_MARKER_RE = re.compile(
    r"\n?[ \t]*<!--\s*omai-doc:\s*(\{.*?\})\s*-->[ \t]*\n?",
    re.S,
)


def append_doc_ref_marker(text: str, *, file_id: str, title: str = "", filename: str = "") -> str:
    base = strip_doc_ref_markers(text).rstrip()
    payload = json.dumps(
        {
            "id": str(file_id or "").strip(),
            "title": str(title or "").strip(),
            "filename": str(filename or "").strip(),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).replace("-->", "--\\u003e")
    return f"{base}\n\n<!-- omai-doc: {payload} -->"


def extract_doc_ref_markers(text: str) -> list[dict]:
    markers: list[dict] = []
    for match in _DOC_MARKER_RE.finditer(str(text or "")):
        try:
            data = json.loads(match.group(1))
        except Exception:
            continue
        file_id = str(data.get("id") or "").strip()
        if not file_id:
            continue
        markers.append(
            {
                "id": file_id,
                "title": str(data.get("title") or "").strip(),
                "filename": str(data.get("filename") or "").strip(),
            }
        )
    return markers


def strip_doc_ref_markers(text: str) -> str:
    return _DOC_MARKER_RE.sub("", str(text or ""))


def render_doc_ref_markers_for_prompt(text: str) -> str:
    raw = str(text or "")
    markers = extract_doc_ref_markers(raw)
    cleaned = strip_doc_ref_markers(raw).strip()
    if not markers:
        return cleaned
    seen: set[str] = set()
    labels: list[str] = []
    for marker in markers:
        file_id = marker["id"]
        if file_id in seen:
            continue
        seen.add(file_id)
        desc = marker["title"] or marker["filename"] or file_id
        if marker["filename"] and marker["filename"] != desc:
            desc = f"{desc} ({marker['filename']})"
        labels.append(f"[Dokumen tersimpan: {desc} · ID: {file_id}]")
    if not cleaned:
        return " ".join(labels)
    return cleaned + "\n\n" + " ".join(labels)
