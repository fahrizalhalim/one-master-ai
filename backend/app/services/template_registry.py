"""Registri variasi template dokumen profesional & pengaturan tipografi semua ekstensi."""

import hashlib
import re

TEMPLATES: dict[str, dict] = {
    "executive_navy": {
        "id": "executive_navy", "label": "Executive Navy",
        "primary": "#172554", "accent": "#1E40AF", "tint": "#EFF6FF",
        "alt_row": "#F8FAFC", "border": "#CBD5E1", "text": "#1E293B", "muted": "#64748B",
        "docx_font": "Calibri", "pdf_font": "Helvetica", "pdf_bold": "Helvetica-Bold",
        "line_spacing": 1.22, "pdf_leading": 15.0, "justify": True,
        "banner_style": "top_bar", "txt_rule": "=",
    },
    "academic_classic": {
        "id": "academic_classic", "label": "Academic Classic",
        "primary": "#1E1B4B", "accent": "#3730A3", "tint": "#EEF2FF",
        "alt_row": "#F8FAFC", "border": "#C7D2FE", "text": "#1E293B", "muted": "#475569",
        "docx_font": "Georgia", "pdf_font": "Times-Roman", "pdf_bold": "Times-Bold",
        "line_spacing": 1.25, "pdf_leading": 15.5, "justify": True,
        "banner_style": "classic_rule", "txt_rule": "-",
    },
    "emerald_modern": {
        "id": "emerald_modern", "label": "Emerald Modern",
        "primary": "#064E3B", "accent": "#0F766E", "tint": "#ECFDF5",
        "alt_row": "#F0FDF4", "border": "#A7F3D0", "text": "#1E293B", "muted": "#475569",
        "docx_font": "Calibri", "pdf_font": "Helvetica", "pdf_bold": "Helvetica-Bold",
        "line_spacing": 1.22, "pdf_leading": 15.0, "justify": True,
        "banner_style": "tinted_card", "txt_rule": "=",
    },
    "crimson_editorial": {
        "id": "crimson_editorial", "label": "Crimson Editorial",
        "primary": "#7F1D1D", "accent": "#B45309", "tint": "#FEF2F2",
        "alt_row": "#FFFBEB", "border": "#FECACA", "text": "#1C1917", "muted": "#57534E",
        "docx_font": "Georgia", "pdf_font": "Times-Roman", "pdf_bold": "Times-Bold",
        "line_spacing": 1.25, "pdf_leading": 15.5, "justify": True,
        "banner_style": "left_stripe", "txt_rule": "*",
    },
    "tech_cyan": {
        "id": "tech_cyan", "label": "Tech Cyan",
        "primary": "#0F172A", "accent": "#0369A1", "tint": "#F0F9FF",
        "alt_row": "#F8FAFC", "border": "#BAE6FD", "text": "#0F172A", "muted": "#475569",
        "docx_font": "Calibri", "pdf_font": "Helvetica", "pdf_bold": "Helvetica-Bold",
        "line_spacing": 1.20, "pdf_leading": 14.8, "justify": True,
        "banner_style": "tinted_card", "txt_rule": "=",
    },
    "royal_plum": {
        "id": "royal_plum", "label": "Royal Plum",
        "primary": "#4C1D95", "accent": "#6D28D9", "tint": "#F5F3FF",
        "alt_row": "#FAF5FF", "border": "#DDD6FE", "text": "#1E1B4B", "muted": "#6B7280",
        "docx_font": "Calibri", "pdf_font": "Helvetica", "pdf_bold": "Helvetica-Bold",
        "line_spacing": 1.22, "pdf_leading": 15.0, "justify": True,
        "banner_style": "top_bar", "txt_rule": "-",
    },
}

_ALIASES = {
    "navy": "executive_navy", "eksekutif": "executive_navy", "korporat": "executive_navy",
    "akademik": "academic_classic", "academic": "academic_classic", "klasik": "academic_classic", "kampus": "academic_classic",
    "emerald": "emerald_modern", "hijau": "emerald_modern", "modern": "emerald_modern", "pemerintah": "emerald_modern",
    "crimson": "crimson_editorial", "editorial": "crimson_editorial", "merah": "crimson_editorial",
    "tech": "tech_cyan", "cyan": "tech_cyan", "teknologi": "tech_cyan",
    "plum": "royal_plum", "ungu": "royal_plum", "royal": "royal_plum", "kreatif": "royal_plum",
}

_DIRECTIVE_RE = re.compile(
    r"^\s*(?:<!--\s*template\s*:\s*([a-zA-Z0-9_-]+)\s*-->|(?:\*\*)?template(?:\*\*)?\s*:\s*([a-zA-Z0-9_-]+))\s*\n?",
    re.IGNORECASE,
)


def hex_to_rgb(hex_str: str) -> tuple[int, int, int]:
    h = str(hex_str or "#172554").lstrip("#")
    if len(h) != 6:
        return (23, 37, 84)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _normalize_key(raw: str) -> str | None:
    k = re.sub(r"[^a-z0-9_]", "_", str(raw or "").strip().lower()).strip("_")
    if k in TEMPLATES:
        return k
    for alias, target in _ALIASES.items():
        if alias in k:
            return target
    return None


def detect_template_from_prompt(prompt_text: str) -> str | None:
    low = str(prompt_text or "").lower()
    for key in TEMPLATES:
        if key in low or key.replace("_", " ") in low:
            return key
    for alias, target in _ALIASES.items():
        if re.search(rf"\b{re.escape(alias)}\b", low):
            return target
    return None


def suggest_template_for_request(
    prompt_text: str = "",
    title: str = "",
    body_text: str = "",
) -> str:
    """Tentukan template terbaik dari perintah eksplisit atau klasifikasi topik."""
    explicit = detect_template_from_prompt(prompt_text)
    if explicit and explicit in TEMPLATES:
        return explicit
    from .document_title_helper import classify_document_topic

    detected = classify_document_topic(
        title=title,
        body_text=body_text,
        prompt_text=prompt_text,
    )
    return detected if detected in TEMPLATES else "executive_navy"


def resolve_template(title: str, body_text: str, avoid_template: str | None = None) -> tuple[dict, str]:
    raw_body = str(body_text or "")
    chosen_key = None
    m = _DIRECTIVE_RE.match(raw_body)
    if m:
        candidate = m.group(1) or m.group(2) or ""
        chosen_key = _normalize_key(candidate)
        raw_body = raw_body[m.end():].lstrip("\n")
    if not chosen_key:
        from .document_title_helper import rank_document_templates

        ranked = rank_document_templates(title=title, body_text=raw_body)
        pool = [k for k in ranked if k in TEMPLATES] or list(TEMPLATES.keys())
        avoid_key = _normalize_key(avoid_template) if avoid_template else None
        if avoid_key and avoid_key in pool and len(pool) > 1:
            pool = [k for k in pool if k != avoid_key]
        chosen_key = pool[0]
    return TEMPLATES[chosen_key], raw_body
