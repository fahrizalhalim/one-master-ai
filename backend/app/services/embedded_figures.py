"""Ekstraksi gambar/grafik/diagram yang tertanam di dalam dokumen.

Dipakai untuk menawarkan "review gambar" setelah teks dokumen direview:
gambar tertanam (PDF, DOCX, PPTX, XLSX, ODF, EPUB, ZIP, HTML data-URI, EML)
diekstrak, dinormalisasi ke JPEG data-URL, lalu dikirim ke jalur vision.
Gambar kecil (ikon/spacer < 200px) dan duplikat dibuang.
"""

import base64
import hashlib
import io
import re
import zipfile
from pathlib import Path

from app.services.media_cache import TTLCache

EMBEDDED_IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tiff", ".tif",
}
FIGURE_CAPABLE_EXTENSIONS = {
    ".pdf", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp",
    ".doc", ".xls", ".ppt", ".rtf", ".epub", ".zip", ".html", ".htm", ".eml",
}
MAX_FIGURES = 8
_MAX_ENTRY_BYTES = 10 * 1024 * 1024
_MAX_ZIP_ENTRIES = 1000
_MAX_ZIP_UNCOMPRESSED = 50 * 1024 * 1024
_MIN_WIDTH = 200
_MIN_HEIGHT = 100
_MIN_PIXELS = 40_000
_MAX_SIDE = 1280
_FIGURE_CACHE = TTLCache(maxsize=16, ttl_seconds=1800, name="figures")

_OOXML_MEDIA_PREFIX = {
    ".docx": "word/media/",
    ".xlsx": "xl/media/",
    ".pptx": "ppt/media/",
}
_LEGACY_TARGET = {
    ".doc": ("docx", ".docx"),
    ".xls": ("xlsx", ".xlsx"),
    ".ppt": ("pptx", ".pptx"),
    ".rtf": ("docx", ".docx"),
}


def _normalize(raw: bytes, source: str, *, with_data_url: bool) -> dict | None:
    """Ubah bytes gambar menjadi metadata (+ data URL JPEG bila diminta)."""
    try:
        from PIL import Image

        try:
            from pillow_heif import register_heif_opener

            register_heif_opener()
        except Exception:
            pass
        with Image.open(io.BytesIO(raw)) as img:
            if getattr(img, "is_animated", False):
                img.seek(0)
            width, height = img.size
            if width < _MIN_WIDTH or height < _MIN_HEIGHT or width * height < _MIN_PIXELS:
                return None
            figure = {
                "source": source,
                "width": width,
                "height": height,
                "data_url": None,
                "digest": hashlib.sha256(raw).hexdigest(),
            }
            if with_data_url:
                work = img.convert("RGB") if img.mode != "RGB" else img
                if max(work.size) > _MAX_SIDE:
                    work = work.copy()
                    work.thumbnail((_MAX_SIDE, _MAX_SIDE), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                work.save(buf, format="JPEG", quality=82, optimize=True)
                figure["data_url"] = (
                    "data:image/jpeg;base64,"
                    + base64.b64encode(buf.getvalue()).decode("ascii")
                )
            return figure
    except Exception:
        return None


def _from_zip_bytes(data: bytes, ext: str, *, with_data_url: bool, max_figures: int) -> list[dict]:
    figures: list[dict] = []
    seen: set[str] = set()
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except Exception:
        return figures
    with archive:
        infos = archive.infolist()
        if len(infos) > _MAX_ZIP_ENTRIES:
            return figures
        if sum(info.file_size for info in infos) > _MAX_ZIP_UNCOMPRESSED:
            return figures
        prefix = _OOXML_MEDIA_PREFIX.get(ext)
        for info in infos:
            if info.is_dir() or (info.flag_bits & 0x1):
                continue
            name = info.filename
            entry_ext = Path(name).suffix.lower()
            if entry_ext not in EMBEDDED_IMAGE_EXTENSIONS:
                continue
            if prefix and not name.startswith(prefix):
                continue
            if ext in {".odt", ".ods", ".odp"} and not (
                name.startswith("Pictures/") or name.startswith("Thumbnails/")
            ):
                continue
            if info.file_size > _MAX_ENTRY_BYTES or info.file_size == 0:
                continue
            if ext in {".odt", ".ods", ".odp"} and name.startswith("Thumbnails/"):
                continue
            try:
                raw = archive.read(name)
            except Exception:
                continue
            digest = hashlib.sha256(raw).hexdigest()
            if digest in seen:
                continue
            seen.add(digest)
            figure = _normalize(raw, name, with_data_url=with_data_url)
            if figure:
                figures.append(figure)
                if len(figures) >= max_figures:
                    break
    return figures


def _from_pdf_bytes(data: bytes, *, with_data_url: bool, max_figures: int) -> list[dict]:
    figures: list[dict] = []
    seen: set[str] = set()
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
    except Exception:
        return figures
    for page_index, page in enumerate(reader.pages, start=1):
        try:
            page_images = list(page.images)
        except Exception:
            continue
        for img in page_images:
            raw = getattr(img, "data", None)
            if not raw:
                pil = getattr(img, "image", None)
                if pil is None:
                    continue
                buf = io.BytesIO()
                try:
                    pil.save(buf, format="PNG")
                except Exception:
                    continue
                raw = buf.getvalue()
            digest = hashlib.sha256(raw).hexdigest()
            if digest in seen:
                continue
            seen.add(digest)
            name = str(getattr(img, "name", "") or "").strip()
            source = f"halaman {page_index}" + (f" ({name})" if name else "")
            figure = _normalize(raw, source, with_data_url=with_data_url)
            if figure:
                figures.append(figure)
                if len(figures) >= max_figures:
                    return figures
    return figures


def _from_legacy_bytes(data: bytes, ext: str, *, with_data_url: bool, max_figures: int) -> list[dict]:
    """Format Office lama: konversi LibreOffice ke OOXML lalu ekstrak media."""
    import subprocess
    import tempfile
    import uuid

    target, target_ext = _LEGACY_TARGET[ext]
    try:
        with tempfile.TemporaryDirectory(prefix="omai-fig-") as tmpdir:
            tmp_in = Path(tmpdir) / f"input{ext}"
            tmp_in.write_bytes(data)
            profile_dir = Path(tmpdir) / f"lo-profile-{uuid.uuid4().hex}"
            from app.services.conversion_limits import libreoffice_slot

            with libreoffice_slot():
                subprocess.run(
                    [
                        "soffice",
                        f"-env:UserInstallation={profile_dir.as_uri()}",
                        "--headless",
                        "--convert-to", target,
                        "--outdir", tmpdir,
                        str(tmp_in),
                    ],
                    capture_output=True,
                    timeout=45,
                    check=True,
                    env={"HOME": tmpdir},
                )
            converted = Path(tmpdir) / f"input{target_ext}"
            if converted.is_file():
                return _from_zip_bytes(
                    converted.read_bytes(), target_ext,
                    with_data_url=with_data_url, max_figures=max_figures,
                )
    except Exception:
        return []
    return []


def _from_html_bytes(data: bytes, *, with_data_url: bool, max_figures: int) -> list[dict]:
    figures: list[dict] = []
    seen: set[str] = set()
    text = data.decode("utf-8", errors="ignore")
    for match in re.finditer(
        r"""<img\b[^>]*\bsrc\s*=\s*["']data:image/[^;]+;base64,([A-Za-z0-9+/=\s]+)["']""",
        text,
        flags=re.IGNORECASE,
    ):
        try:
            raw = base64.b64decode(re.sub(r"\s+", "", match.group(1)), validate=True)
        except Exception:
            continue
        digest = hashlib.sha256(raw).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        figure = _normalize(
            raw, f"gambar HTML #{len(figures) + 1}", with_data_url=with_data_url,
        )
        if figure:
            figures.append(figure)
            if len(figures) >= max_figures:
                break
    return figures


def _from_eml_bytes(data: bytes, *, with_data_url: bool, max_figures: int) -> list[dict]:
    figures: list[dict] = []
    seen: set[str] = set()
    try:
        from email import policy as email_policy
        from email.parser import BytesParser

        msg = BytesParser(policy=email_policy.default).parsebytes(data)
    except Exception:
        return figures
    for part in msg.walk():
        if not part.get_content_type().startswith("image/"):
            continue
        payload = part.get_payload(decode=True)
        if not payload or len(payload) > _MAX_ENTRY_BYTES:
            continue
        digest = hashlib.sha256(payload).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        source = str(part.get_filename() or f"gambar {len(figures) + 1}")
        figure = _normalize(payload, source, with_data_url=with_data_url)
        if figure:
            figures.append(figure)
            if len(figures) >= max_figures:
                break
    return figures


def extract_embedded_figures(
    data: bytes,
    ext: str,
    *,
    with_data_url: bool = True,
    max_figures: int = MAX_FIGURES,
) -> list[dict]:
    """Ekstrak gambar tertanam dari bytes dokumen sesuai ekstensinya."""
    ext = (ext or "").lower()
    if not data or ext not in FIGURE_CAPABLE_EXTENSIONS:
        return []
    max_figures = max(1, min(int(max_figures), MAX_FIGURES))
    if ext == ".pdf":
        return _from_pdf_bytes(data, with_data_url=with_data_url, max_figures=max_figures)
    if ext in _LEGACY_TARGET:
        return _from_legacy_bytes(data, ext, with_data_url=with_data_url, max_figures=max_figures)
    if ext in {".html", ".htm"}:
        return _from_html_bytes(data, with_data_url=with_data_url, max_figures=max_figures)
    if ext == ".eml":
        return _from_eml_bytes(data, with_data_url=with_data_url, max_figures=max_figures)
    return _from_zip_bytes(data, ext, with_data_url=with_data_url, max_figures=max_figures)


def get_workspace_figures(
    user_id: str,
    file_id: str,
    *,
    with_data_url: bool = True,
    max_figures: int = MAX_FIGURES,
) -> list[dict]:
    """Ekstrak gambar tertanam dari file Workspace milik pengguna."""
    from app.services.storage_service import user_storage_lock
    from app.services.workspace_service import _find_file_with_root

    max_figures = max(1, min(int(max_figures), MAX_FIGURES))
    try:
        with user_storage_lock(user_id):
            _root, _user_dir, original = _find_file_with_root(user_id, file_id)
            ext = original.suffix.lower()
            stat = original.stat()
            cache_key = (
                str(user_id),
                str(file_id),
                ext,
                stat.st_mtime_ns,
                stat.st_size,
                bool(with_data_url),
                max_figures,
            )
            cached = _FIGURE_CACHE.get(cache_key)
            if cached is not None:
                return [dict(figure) for figure in cached]
            data = original.read_bytes()
    except Exception:
        return []

    figures = extract_embedded_figures(
        data, ext, with_data_url=with_data_url, max_figures=max_figures,
    )
    if figures:
        _FIGURE_CACHE.set(cache_key, tuple(dict(figure) for figure in figures))
    return figures


def build_figure_offer(figures: list[dict], filename: str) -> str:
    """Blok opsi pasca-review teks (nomor 1 harus cocok dengan resolver angka)."""
    labels = ", ".join(
        f"Gambar {i} ({fig['source']}, {fig['width']}×{fig['height']})"
        for i, fig in enumerate(figures, start=1)
    )
    return (
        "\n\n---\n"
        f"🖼️ Mau saya review juga gambar/grafik/diagram yang ada di dalam **{filename}**? "
        f"Terdeteksi **{len(figures)} gambar tertanam**: {labels}.\n\n"
        "1. Ya, review semua gambar/grafik di dokumen ini\n"
        "2. Tidak, cukup review teksnya saja"
    )


FIGURE_REVIEW_ACTION = {
    "type": "command",
    "label": "🖼️ Review gambar/grafik di dokumen ini",
    "value": "review gambar/grafik di dokumen ini",
}
