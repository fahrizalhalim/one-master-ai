"""Upload & ekstraksi teks file (DOCX, PDF, TXT, MD) per user."""

import asyncio
import io
import json
import mimetypes
import os
import uuid
import zipfile
from urllib.parse import quote
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.models.database import get_db
from app.models.user import User
from app.services.document_service import STORAGE_DIR
from app.services.storage_service import (
    calculate_combined_user_storage,
    calculate_storage_usage,
    get_storage_policy,
    user_storage_lock,
)
from app.services.workspace_service import (
    WorkspaceError,
    _validated_user_dir,
    _open_workspace_regular_file,
    _unlink_workspace_file,
    _original_files,
    _find_file_with_root,
    find_file_by_id,
    read_file,
    open_file_for_download,
)
from app.services._max_upload_mb import get_user_max_upload_mb
from app.services.workspace_folders import _parts, _safe_directory

router = APIRouter(prefix="/api/v1/files", tags=["files"])

UPLOAD_DIR = STORAGE_DIR / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

# Batas ukuran 5 MB, ekstensi diizinkan
from app.services.audio_transcription_service import (
    ALL_AUDIO_EXTENSIONS,
    AUDIO_MAX_BYTES,
    AUDIO_MAX_MB,
    MEDIA_EXTENSIONS,
    VIDEO_EXTENSIONS,
    VIDEO_MAX_BYTES,
    VIDEO_MAX_MB,
    TranscriptionPolicyError,
    check_transcription_rate_limit,
    transcribe_audio_bytes,
)
from app.services import metrics_service as metrics
from app.services.conversion_limits import ConversionBusyError, libreoffice_slot

MAX_SIZE = 5 * 1024 * 1024
IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tiff", ".tif", ".heic", ".psd",
}
TEXT_EXTENSIONS = {
    ".tex", ".bib", ".py", ".js", ".ts", ".jsx", ".tsx",
    ".sql", ".yaml", ".yml", ".xml", ".log", ".css", ".sh", ".toml",
}
ALLOWED_EXT = {
    ".pdf", ".docx", ".doc", ".txt", ".md", ".csv", ".json",
    ".xlsx", ".xls", ".pptx", ".ppt",
    ".odt", ".ods", ".odp", ".rtf",
    ".zip", ".html", ".htm", ".epub", ".eml",
    ".7z", ".rar", ".parquet", ".gz", ".dwg",
} | IMAGE_EXTENSIONS | MEDIA_EXTENSIONS | TEXT_EXTENSIONS

_OLE_MAGIC = bytes.fromhex("D0CF11E0A1B11AE1")
_ZIP_MAX_ENTRIES = 1000
_ZIP_MAX_UNCOMPRESSED = 50 * 1024 * 1024


def _validate_upload_content(ext: str, content: bytes) -> None:
    """Validasi magic-byte isi file terhadap ekstensinya sebelum disimpan."""
    def reject() -> None:
        raise HTTPException(
            status_code=400,
            detail=f"Isi file tidak sesuai dengan format {ext}.",
        )

    if ext == ".pdf":
        if not content.startswith(b"%PDF-"):
            reject()
    elif ext in {".docx", ".xlsx", ".pptx"}:
        required_prefix = {".docx": "word/", ".xlsx": "xl/", ".pptx": "ppt/"}[ext]
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                infos = zf.infolist()
                if len(infos) > _ZIP_MAX_ENTRIES:
                    reject()
                if sum(info.file_size for info in infos) > _ZIP_MAX_UNCOMPRESSED:
                    reject()
                names = zf.namelist()
        except HTTPException:
            raise
        except Exception:
            reject()
        if "[Content_Types].xml" not in names or not any(
            name.startswith(required_prefix) for name in names
        ):
            reject()
    elif ext in {".doc", ".xls", ".ppt"}:
        if not content.startswith(_OLE_MAGIC):
            reject()
    elif ext in {".odt", ".ods", ".odp"}:
        expected_mimetype = {
            ".odt": b"application/vnd.oasis.opendocument.text",
            ".ods": b"application/vnd.oasis.opendocument.spreadsheet",
            ".odp": b"application/vnd.oasis.opendocument.presentation",
        }[ext]
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                infos = zf.infolist()
                if len(infos) > _ZIP_MAX_ENTRIES:
                    reject()
                if sum(info.file_size for info in infos) > _ZIP_MAX_UNCOMPRESSED:
                    reject()
                mimetype = zf.read("mimetype")
        except HTTPException:
            raise
        except Exception:
            reject()
        if not mimetype.startswith(expected_mimetype):
            reject()
    elif ext == ".rtf":
        if not content.startswith(b"{\\rtf"):
            reject()
    elif ext in {".jpg", ".jpeg"}:
        if not content.startswith(b"\xff\xd8\xff"):
            reject()
    elif ext == ".png":
        if not content.startswith(b"\x89PNG\r\n\x1a\n"):
            reject()
    elif ext == ".webp":
        if not (content[:4] == b"RIFF" and content[8:12] == b"WEBP"):
            reject()
    elif ext == ".gif":
        if not (content.startswith(b"GIF87a") or content.startswith(b"GIF89a")):
            reject()
    elif ext == ".bmp":
        if not content.startswith(b"BM"):
            reject()
    elif ext in {".tiff", ".tif"}:
        if not (content.startswith(b"II*\x00") or content.startswith(b"MM\x00*")):
            reject()
    elif ext == ".heic":
        if not (content[4:8] == b"ftyp" and content[8:12] in {
            b"heic", b"heix", b"heif", b"mif1", b"mif2", b"msf1", b"heim", b"heis",
        }):
            reject()
    elif ext == ".mp3":
        if not (
            content.startswith(b"ID3")
            or (len(content) >= 2 and content[0] == 0xFF and content[1] & 0xE0 == 0xE0)
        ):
            reject()
    elif ext == ".wav":
        if not (content[:4] == b"RIFF" and content[8:12] == b"WAVE"):
            reject()
    elif ext == ".m4a":
        if content[4:8] != b"ftyp":
            reject()
    elif ext in {".ogg", ".oga", ".opus"}:
        if not content.startswith(b"OggS"):
            reject()
    elif ext == ".aac":
        if not (
            content.startswith(b"ID3")
            or (len(content) >= 2 and content[0] == 0xFF and content[1] & 0xF6 == 0xF0)
        ):
            reject()
    elif ext == ".wma":
        if not content.startswith(bytes.fromhex("3026B2758E66CF11A6D900AA0062CE6C")):
            reject()
    elif ext in {".aif", ".aiff"}:
        if not (content[:4] == b"RIFF" and content[8:12] in {b"AIFF", b"AIFC"}):
            reject()
    elif ext in {".mp4", ".mov", ".3gp"}:
        if content[4:8] not in {b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"pnot", b"styp"}:
            reject()
    elif ext == ".mkv":
        if not content.startswith(b"\x1a\x45\xdf\xa3"):
            reject()
    elif ext == ".avi":
        if not (content[:4] == b"RIFF" and content[8:12] == b"AVI "):
            reject()
    elif ext == ".flac":
        if not content.startswith(b"fLaC"):
            reject()
    elif ext == ".webm":
        if not content.startswith(b"\x1a\x45\xdf\xa3"):
            reject()
    elif ext == ".zip":
        if not content.startswith(b"PK\x03\x04"):
            reject()
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                infos = zf.infolist()
                if len(infos) > _ZIP_MAX_ENTRIES:
                    reject()
                if sum(info.file_size for info in infos) > _ZIP_MAX_UNCOMPRESSED:
                    reject()
        except HTTPException:
            raise
        except Exception:
            reject()
    elif ext == ".epub":
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                infos = zf.infolist()
                if len(infos) > _ZIP_MAX_ENTRIES:
                    reject()
                if sum(info.file_size for info in infos) > _ZIP_MAX_UNCOMPRESSED:
                    reject()
                names = zf.namelist()
                mimetype = zf.read("mimetype").strip() if "mimetype" in names else b""
        except HTTPException:
            raise
        except Exception:
            reject()
        if mimetype != b"application/epub+zip" or "META-INF/container.xml" not in names:
            reject()
    elif ext in {".html", ".htm"}:
        if b"\x00" in content:
            reject()
        head = content[:4096].lower()
        if not any(
            tag in head
            for tag in (b"<html", b"<!doctype", b"<body", b"<head", b"<title", b"<div", b"<p", b"<span", b"<a ")
        ):
            reject()
    elif ext == ".eml":
        head = content[:8192].decode("utf-8", errors="ignore")
        header_lines = [line.split(":", 1)[0].strip().lower() for line in head.splitlines()[:50]]
        known_headers = {"from", "to", "subject", "date", "mime-version", "received", "return-path", "message-id"}
        if not (set(header_lines) & known_headers):
            reject()
    elif ext in {".txt", ".md", ".csv"} | TEXT_EXTENSIONS:
        if b"\x00" in content:
            reject()
    elif ext == ".json":
        try:
            json.loads(content.decode("utf-8"))
        except Exception:
            reject()
    elif ext == ".7z":
        if not content.startswith(b"7z\xbc\xaf\x27\x1c"):
            reject()
    elif ext == ".rar":
        if not (
            content.startswith(b"Rar!\x1a\x07\x00")
            or content.startswith(b"Rar!\x1a\x07\x01\x00")
        ):
            reject()
    elif ext == ".parquet":
        if len(content) < 8 or not content.startswith(b"PAR1") or not content.endswith(b"PAR1"):
            reject()
    elif ext == ".gz":
        if not content.startswith(b"\x1f\x8b"):
            reject()
    elif ext == ".dwg":
        if not content.startswith(b"AC10"):
            reject()
    elif ext == ".psd":
        if not content.startswith(b"8BPS"):
            reject()


class FileInfo(BaseModel):
    id: str
    filename: str
    size: int
    chars: int
    created_at: str
    folder_path: str = ""
    followup_options: list[str] = Field(default_factory=list)
    followup_actions: list[dict] = Field(default_factory=list)


def _user_dir(user_id: str) -> Path:
    """Kompatibilitas direktori user dengan validasi keamanan Workspace."""
    try:
        return _validated_user_dir(
            user_id,
            upload_root=UPLOAD_DIR,
            create=True,
        )
    except WorkspaceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
def _strip_html_text(raw: str) -> str:
    """Ubah HTML/XHTML menjadi teks bersih untuk dibaca AI."""
    import html as _html
    import re as _re

    text = _re.sub(
        r"<(script|style)[^>]*>.*?</\1>", " ", raw,
        flags=_re.IGNORECASE | _re.DOTALL,
    )
    text = _re.sub(
        r"</(p|div|h[1-6]|li|tr|section|article|header|footer)>", "\n", text,
        flags=_re.IGNORECASE,
    )
    text = _re.sub(r"<br\s*/?>", "\n", text, flags=_re.IGNORECASE)
    text = _re.sub(r"<[^>]+>", " ", text)
    text = _html.unescape(text)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line.strip())


def _extract_zip_entry_texts(data: bytes, outer_name: str) -> str:
    """Ekstrak teks file-file di dalam ZIP secara rekursif dengan nama temporer
    aman (anti zip-slip), melewati entri terenkripsi dan ZIP bersarang."""
    import tempfile

    chunks: list[str] = []
    total_chars = 0
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except Exception:
        return ""
    with archive:
        infos = archive.infolist()
        if len(infos) > _ZIP_MAX_ENTRIES:
            return ""
        if sum(info.file_size for info in infos) > _ZIP_MAX_UNCOMPRESSED:
            return ""
        for info in infos:
            if info.is_dir() or (info.flag_bits & 0x1):
                continue
            entry_ext = Path(info.filename).suffix.lower()
            if entry_ext not in ALLOWED_EXT or entry_ext == ".zip":
                continue
            # Media di dalam arsip tidak ditranskripsi otomatis (tanpa konteks
            # billing pengguna); transkripsi tersedia lewat endpoint /transcribe.
            if entry_ext in MEDIA_EXTENSIONS:
                continue
            entry_cap = VIDEO_MAX_BYTES if entry_ext in VIDEO_EXTENSIONS else (AUDIO_MAX_BYTES if entry_ext in ALL_AUDIO_EXTENSIONS else MAX_SIZE)
            if info.file_size > entry_cap:
                continue
            try:
                entry_bytes = archive.read(info.filename)
            except Exception:
                continue
            with tempfile.TemporaryDirectory(prefix="omai-zip-") as td:
                entry_path = Path(td) / f"entry{entry_ext}"
                entry_path.write_bytes(entry_bytes)
                try:
                    text = extract_text(entry_path, entry_ext, user_dir=None)
                except Exception:
                    text = ""
            if text.strip():
                chunks.append(f"[File dalam ZIP: {info.filename}]\n{text.strip()}")
                total_chars += len(text)
                if total_chars >= 200_000:
                    break
    return "\n\n".join(chunks)[:200_000]


def _extract_archive_entry_texts(data: bytes, ext: str) -> str:
    """Ekstrak teks dari arsip .7z/.rar via p7zip (C13), paritas ZIP:
    batas entri & ukuran dekompresi sama persis, entri bersarang dilewati,
    path traversal pada listing membatalkan seluruh ekstraksi. Arsip
    terenkripsi tidak didukung (gagal -> teks kosong, file tetap tersimpan)."""
    import shutil
    import subprocess
    import tempfile

    binary = shutil.which("7z")
    if not binary:
        return ""
    chunks: list[str] = []
    total_chars = 0
    try:
        with tempfile.TemporaryDirectory(prefix="omai-ar-") as td:
            root = Path(td)
            archive_path = root / f"arsip{ext}"
            archive_path.write_bytes(data)
            env = {**os.environ, "HOME": td}
            list_res = subprocess.run(
                [binary, "l", "-slt", "-ba", str(archive_path)],
                capture_output=True, text=True, timeout=60, env=env,
            )
            if list_res.returncode != 0:
                return ""
            entries: list[tuple[str, int]] = []
            cur: dict[str, str] = {}

            def _flush() -> None:
                p = cur.get("Path", "").strip()
                if p:
                    try:
                        size = int(cur.get("Size", "0"))
                    except ValueError:
                        size = 0
                    entries.append((p, size))

            for line in list_res.stdout.splitlines():
                if "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                if key == "Path" and cur:
                    _flush()
                    cur = {}
                cur[key] = value.strip()
            _flush()

            if not entries or len(entries) > _ZIP_MAX_ENTRIES:
                return ""
            if sum(size for _p, size in entries) > _ZIP_MAX_UNCOMPRESSED:
                return ""
            for entry_name, _size in entries:
                entry_path = Path(entry_name)
                if entry_path.is_absolute() or ".." in entry_path.parts:
                    return ""

            out_dir = root / "out"
            out_dir.mkdir()
            x_res = subprocess.run(
                [binary, "x", "-y", f"-o{out_dir}", str(archive_path)],
                capture_output=True, text=True, timeout=120, env=env,
            )
            if x_res.returncode != 0:
                return ""

            for entry_file in sorted(out_dir.rglob("*")):
                if not entry_file.is_file() or entry_file.is_symlink():
                    continue
                rel_name = str(entry_file.relative_to(out_dir))
                entry_ext = entry_file.suffix.lower()
                if entry_ext not in ALLOWED_EXT or entry_ext in {".zip", ".7z", ".rar"}:
                    continue
                if entry_ext in MEDIA_EXTENSIONS:
                    continue
                entry_cap = VIDEO_MAX_BYTES if entry_ext in VIDEO_EXTENSIONS else (AUDIO_MAX_BYTES if entry_ext in ALL_AUDIO_EXTENSIONS else MAX_SIZE)
                if entry_file.stat().st_size > entry_cap:
                    continue
                try:
                    text = extract_text(entry_file, entry_ext, user_dir=None)
                except Exception:
                    text = ""
                if text.strip():
                    chunks.append(f"[File dalam arsip: {rel_name}]\n{text.strip()}")
                    total_chars += len(text)
                    if total_chars >= 200_000:
                        break
    except Exception:
        return ""
    return "\n\n".join(chunks)[:200_000]


def extract_text(
    path: Path,
    ext: str,
    user_dir: Path | None = None,
) -> str:
    """Ekstrak teks jika didukung; format lain tetap dapat disimpan."""
    if ext not in ALLOWED_EXT:
        raise HTTPException(status_code=400, detail="Tipe file tidak didukung.")

    # Gambar diolah melalui jalur Vision multimodal.
    if ext in IMAGE_EXTENSIONS:
        return ""

    # Konversi format Office lama/ODF (.doc, .xls, .ppt, .odt, .ods, .odp, .rtf)
    # via LibreOffice agar teksnya terbaca AI.
    if ext in {".doc", ".xls", ".ppt", ".odt", ".ods", ".odp", ".rtf"}:
        import subprocess
        import tempfile
        target_map = {
            ".doc": "docx", ".xls": "xlsx", ".ppt": "pptx",
            ".odt": "docx", ".ods": "xlsx", ".odp": "pptx", ".rtf": "docx",
        }
        target_ext = target_map[ext]
        try:
            if user_dir is None:
                raw_bytes = path.read_bytes()
            else:
                fd_leg = _open_workspace_regular_file(user_dir, path)
                with os.fdopen(fd_leg, "rb") as fh_leg:
                    raw_bytes = fh_leg.read()
            with tempfile.TemporaryDirectory(prefix="omai-leg-") as tmpdir:
                tmp_in = Path(tmpdir) / f"input{ext}"
                tmp_in.write_bytes(raw_bytes)
                profile_dir = Path(tmpdir) / f"lo-profile-{uuid.uuid4().hex}"
                with libreoffice_slot():
                    subprocess.run(
                        [
                            "soffice",
                            f"-env:UserInstallation={profile_dir.as_uri()}",
                            "--headless",
                            "--convert-to", target_ext,
                            "--outdir", tmpdir,
                            str(tmp_in),
                        ],
                        capture_output=True,
                        timeout=30,
                        check=True,
                        env={**os.environ, "HOME": tmpdir},
                    )
                converted = Path(tmpdir) / f"input.{target_ext}"
                if converted.is_file():
                    return extract_text(converted, f".{target_ext}", user_dir=None)
        except ConversionBusyError:
            raise
        except Exception:
            return ""
        return ""

    if user_dir is None:
        handle = open(path, "rb")
    else:
        fd = _open_workspace_regular_file(user_dir, path)
        handle = os.fdopen(fd, "rb")

    with handle:
        if ext in MEDIA_EXTENSIONS:
            return transcribe_audio_bytes(handle.read(), path.name)

        if ext in {".txt", ".md", ".csv", ".json"} | TEXT_EXTENSIONS:
            raw_txt = handle.read().decode("utf-8", errors="ignore")
            if ext == ".json":
                import json
                try:
                    return json.dumps(json.loads(raw_txt), indent=2, ensure_ascii=False)
                except Exception:
                    return raw_txt
            return raw_txt

        if ext == ".docx":
            from docx import Document
            doc = Document(handle)
            parts = []
            for para in doc.paragraphs:
                if para.text.strip():
                    prefix = ""
                    if para.style and para.style.name.startswith("Heading"):
                        level = "#" if "1" in para.style.name else "##"
                        prefix = f"{level} "
                    parts.append(prefix + para.text.strip())
            for table in doc.tables:
                for row in table.rows:
                    parts.append(" | ".join(cell.text.strip() for cell in row.cells))
            return "\n".join(parts)

        if ext == ".pdf":
            import shutil, subprocess, tempfile
            from pypdf import PdfReader
            pdf_bytes = handle.read()
            reader = PdfReader(io.BytesIO(pdf_bytes))
            extracted_pages = [
                txt.strip()
                for page in reader.pages
                if (txt := (page.extract_text() or "")).strip()
            ]
            joined = "\n\n".join(extracted_pages)
            if len(joined.strip()) >= 50 or not (shutil.which("pdftoppm") and shutil.which("tesseract")):
                return joined
            try:
                with tempfile.TemporaryDirectory(prefix="omai-ocr-") as td:
                    pdf_in = Path(td) / "scan.pdf"
                    pdf_in.write_bytes(pdf_bytes)
                    subprocess.run(
                        ["pdftoppm", "-png", "-r", "150", "-f", "1", "-l", "15", str(pdf_in), str(Path(td) / "page")],
                        capture_output=True,
                        timeout=45,
                        check=True,
                    )
                    ocr_parts = []
                    for img_p in sorted(Path(td).glob("page-*.png")):
                        res = subprocess.run(
                            ["tesseract", str(img_p), "stdout", "-l", "ind+eng"],
                            capture_output=True,
                            text=True,
                            timeout=30,
                        )
                        if res.returncode == 0 and res.stdout.strip():
                            ocr_parts.append(res.stdout.strip())
                    return "\n\n".join(ocr_parts) if ocr_parts else joined
            except Exception:
                return joined

        if ext == ".xlsx":
            from openpyxl import load_workbook
            workbook = load_workbook(handle, read_only=True, data_only=True)
            try:
                parts = []
                for sheet in workbook.worksheets:
                    parts.append(f"# Sheet: {sheet.title}")
                    for row in sheet.iter_rows(values_only=True):
                        values = [str(value) if value is not None else "" for value in row]
                        if any(value.strip() for value in values):
                            parts.append(" | ".join(values))
                return "\n".join(parts)
            finally:
                workbook.close()

        if ext == ".pptx":
            from pptx import Presentation
            presentation = Presentation(handle)
            parts = []
            for index, slide in enumerate(presentation.slides, start=1):
                parts.append(f"# Slide {index}")
                for shape in slide.shapes:
                    if getattr(shape, "has_text_frame", False):
                        value = shape.text.strip()
                        if value:
                            parts.append(value)
                    if getattr(shape, "has_table", False):
                        for row in shape.table.rows:
                            parts.append(" | ".join(cell.text.strip() for cell in row.cells))
            return "\n".join(parts)

        if ext == ".zip":
            return _extract_zip_entry_texts(handle.read(), path.name)

        if ext in {".7z", ".rar"}:
            return _extract_archive_entry_texts(handle.read(), ext)

        if ext == ".gz":
            # .gz tunggal: dekompresi teks dengan batas baca 10 MB; konten
            # biner (mis. tar.gz) menghasilkan teks kosong.
            import gzip

            try:
                parts: list[bytes] = []
                total = 0
                with gzip.GzipFile(fileobj=io.BytesIO(handle.read())) as gz:
                    while total <= 10 * 1024 * 1024:
                        block = gz.read(65536)
                        if not block:
                            break
                        parts.append(block)
                        total += len(block)
                raw = b"".join(parts)
            except Exception:
                return ""
            if b"\x00" in raw:
                return ""
            return raw.decode("utf-8", errors="ignore")[:200_000]

        if ext == ".parquet":
            try:
                import pyarrow.parquet as pq

                pf = pq.ParquetFile(io.BytesIO(handle.read()))
                schema = pf.schema_arrow
                lines_out = [
                    f"# Kolom ({len(schema)}): "
                    + ", ".join(f"{field.name} ({field.type})" for field in schema),
                    f"# Jumlah baris: {pf.metadata.num_rows if pf.metadata else '?'}",
                ]
                batch = next(pf.iter_batches(batch_size=200), None)
                if batch is not None:
                    lines_out.append(" | ".join(batch.column_names))
                    for row in batch.to_pylist():
                        lines_out.append(
                            " | ".join(
                                "" if value is None else str(value)[:200]
                                for value in row.values()
                            )
                        )
                return "\n".join(lines_out)[:200_000]
            except Exception:
                return ""

        if ext == ".dwg":
            # DWG adalah biner CAD proprietari tanpa renderer teks yang
            # setia — ekstraksi terbatas pada rangkaian teks yang terbaca
            # (nama layer/entitas/teks anotasi), dinyatakan apa adanya.
            import re as _re

            raw = handle.read()
            found: list[str] = []
            seen: set[str] = set()
            for match in _re.finditer(rb"[\x20-\x7e]{4,}", raw):
                s = match.group(0).decode("ascii", errors="ignore").strip()
                if s in seen or not any(ch.isalpha() for ch in s):
                    continue
                if _re.fullmatch(r"[0-9a-fA-F\s]{4,}", s):
                    continue
                seen.add(s)
                found.append(s)
                if len(found) >= 500:
                    break
            if not found:
                return ""
            header = (
                "[Ekstraksi teks terbatas dari DWG: hanya rangkaian teks yang "
                "terbaca dari biner (nama layer/entitas/anotasi); geometri CAD "
                "tidak ter-render.]"
            )
            return header + "\n\n" + "\n".join(found)[:200_000]

        if ext in {".html", ".htm"}:
            return _strip_html_text(handle.read().decode("utf-8", errors="ignore"))

        if ext == ".epub":
            chunks: list[str] = []
            try:
                with zipfile.ZipFile(io.BytesIO(handle.read())) as zf:
                    chapter_names = sorted(
                        name for name in zf.namelist()
                        if name.lower().endswith((".xhtml", ".html", ".htm"))
                        and "nav" not in Path(name).name.lower()
                    )
                    for chapter_name in chapter_names:
                        try:
                            raw_chapter = zf.read(chapter_name).decode("utf-8", errors="ignore")
                        except Exception:
                            continue
                        chapter_text = _strip_html_text(raw_chapter)
                        if chapter_text:
                            chunks.append(chapter_text)
            except Exception:
                return ""
            return "\n\n".join(chunks)[:200_000]

        if ext == ".eml":
            import tempfile
            from email import policy as _email_policy
            from email.parser import BytesParser as _BytesParser

            try:
                msg = _BytesParser(policy=_email_policy.default).parsebytes(handle.read())
            except Exception:
                return ""
            chunks = []
            for header_name in ("Subject", "From", "To", "Date"):
                header_value = str(msg.get(header_name) or "").strip()
                if header_value:
                    chunks.append(f"{header_name}: {header_value}")
            for part in msg.walk():
                content_type = part.get_content_type()
                disposition = str(part.get("Content-Disposition") or "")
                filename = part.get_filename()
                if filename and "attachment" in disposition:
                    payload = part.get_payload(decode=True)
                    attach_ext = Path(filename).suffix.lower()
                    if (
                        payload
                        and len(payload) <= MAX_SIZE
                        and attach_ext in ALLOWED_EXT
                        and attach_ext not in IMAGE_EXTENSIONS
                        and attach_ext not in MEDIA_EXTENSIONS
                        and attach_ext != ".zip"
                    ):
                        with tempfile.TemporaryDirectory(prefix="omai-eml-") as td:
                            attach_path = Path(td) / f"attachment{attach_ext}"
                            attach_path.write_bytes(payload)
                            try:
                                attach_text = extract_text(attach_path, attach_ext, user_dir=None)
                            except Exception:
                                attach_text = ""
                        if attach_text.strip():
                            chunks.append(f"[Lampiran: {filename}]\n{attach_text.strip()}")
                    continue
                if content_type == "text/plain":
                    payload_bytes = part.get_payload(decode=True)
                    if payload_bytes:
                        charset = part.get_content_charset() or "utf-8"
                        chunks.append(payload_bytes.decode(charset, errors="ignore"))
                elif content_type == "text/html":
                    payload_bytes = part.get_payload(decode=True)
                    if payload_bytes:
                        charset = part.get_content_charset() or "utf-8"
                        chunks.append(_strip_html_text(payload_bytes.decode(charset, errors="ignore")))
            return "\n\n".join(chunk.strip() for chunk in chunks if chunk.strip())[:200_000]

    return ""


@router.get("/storage")
def get_storage_status(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Informasi kuota dan pemakaian storage personal."""
    policy = get_storage_policy(db, current_user)
    if policy.get("status") == "no_topup":
        return {
            "status": "no_topup",
            "eligible": False,
            "exemption_reason": None,
            "package_code": None,
            "used_bytes": 0,
            "used_mb": 0.0,
            "quota_bytes": 0,
            "quota_mb": 0,
            "remaining_bytes": 0,
            "remaining_mb": 0.0,
            "upload_allowed": False,
            "purge_due": False,
            "expires_at": None,
        }
    user_dir = _user_dir(current_user.id)
    used = calculate_combined_user_storage(STORAGE_DIR, current_user.id)
    quota = policy.get("quota_bytes")

    return {
        "status": policy.get("status"),
        "eligible": policy.get("eligible", False),
        "exemption_reason": policy.get("exemption_reason"),
        "package_code": policy.get("package_code"),
        "used_bytes": used,
        "used_mb": round(used / 1_000_000, 3),
        "quota_bytes": quota,
        "quota_mb": policy.get("quota_mb"),
        "remaining_bytes": max(0, quota - used) if quota is not None else None,
        "remaining_mb": (
            round(max(0, quota - used) / 1_000_000, 3)
            if quota is not None else None
        ),
        "upload_allowed": policy.get("upload_allowed", True),
        "purge_due": policy.get("purge_due", False),
        "expires_at": policy.get("expires_at"),
        "grace_ends_at": policy.get("grace_ends_at"),
        "purge_at": policy.get("purge_at"),
    }


@router.post("/upload", response_model=FileInfo)
async def upload_file(
    file: UploadFile = File(...),
    folder_path: str = Form(""),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    raw_filename = str(file.filename or "").replace("\\\\", "/")
    safe_filename = raw_filename.rsplit("/", 1)[-1]
    safe_filename = "".join(
        char for char in safe_filename if char.isprintable()
    ).strip()

    if not safe_filename:
        raise HTTPException(status_code=400, detail="Nama file tidak valid.")

    safe_filename = safe_filename[:120]
    ext = Path(safe_filename).suffix.lower()

    if ext not in ALLOWED_EXT:
        raise HTTPException(
            status_code=400,
            detail=f"Tipe file tidak didukung. Gunakan: {', '.join(sorted(ALLOWED_EXT))}",
        )

    content = await file.read()
    if ext in VIDEO_EXTENSIONS:
        max_bytes = VIDEO_MAX_BYTES
        max_mb = VIDEO_MAX_MB
    elif ext in ALL_AUDIO_EXTENSIONS:
        max_bytes = AUDIO_MAX_BYTES
        max_mb = AUDIO_MAX_MB
    else:
        max_plan_mb = get_user_max_upload_mb(db, current_user.id)
        max_bytes = max_plan_mb * 1024 * 1024
        max_mb = max_plan_mb
    if len(content) > max_bytes:
        raise HTTPException(status_code=413, detail=f"Ukuran file maksimal {max_mb} MB.")

    if not content:
        raise HTTPException(status_code=400, detail="File kosong tidak dapat diunggah.")

    _validate_upload_content(ext, content)

    user_dir = _user_dir(current_user.id)

    try:
        folder_parts = _parts(folder_path)
    except WorkspaceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Lock yang sama akan digunakan oleh upload web dan Telegram.
    with user_storage_lock(current_user.id):
        policy = get_storage_policy(db, current_user)

        if not policy.get("upload_allowed", True):
            status = policy.get("status")
            if status == "no_topup":
                detail = (
                    "Media penyimpanan belum aktif. "
                    "Silakan lakukan Top Up paket terlebih dahulu."
                )
            elif status == "upload_locked":
                detail = (
                    "Masa tenggang 7 hari telah berakhir. "
                    "Upload dikunci, tetapi file lama tetap dapat diakses."
                )
            elif status == "purge_due":
                detail = (
                    "Masa penyimpanan telah mencapai hari ke-30. "
                    "Upload dikunci. File belum dihapus."
                )
            else:
                detail = (
                    "Status paket belum dapat diverifikasi. "
                    "Silakan hubungi administrator."
                )

            raise HTTPException(status_code=403, detail=detail)

        try:
            target_dir = _safe_directory(user_dir, folder_parts)
        except WorkspaceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        used = calculate_combined_user_storage(STORAGE_DIR, current_user.id)
        quota = policy.get("quota_bytes")

        if quota is not None and used + len(content) > quota:
            remaining = max(0, quota - used)
            raise HTTPException(
                status_code=413,
                detail=(
                    f"Kuota storage tidak mencukupi. "
                    f"Terpakai {used} byte, sisa {remaining} byte, "
                    f"ukuran file {len(content)} byte."
                ),
            )

        if ext in MEDIA_EXTENSIONS:
            try:
                check_transcription_rate_limit(str(current_user.id), db)
            except TranscriptionPolicyError as exc:
                raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

        existing_ids = {item.stem for item in _original_files(user_dir)}
        file_id = uuid.uuid4().hex[:12]
        while file_id in existing_ids:
            file_id = uuid.uuid4().hex[:12]

        path = target_dir / f"{file_id}{ext}"
        extract_path = target_dir / f"{file_id}.extract.txt"
        name_path = target_dir / f"{file_id}.name.txt"

        try:
            path.write_bytes(content)
        except Exception as exc:
            path.unlink(missing_ok=True)
            raise HTTPException(
                status_code=500,
                detail="File gagal disimpan.",
            ) from exc

        # Preview bersifat opsional. File asli tetap disimpan jika ekstraksi gagal,
        # kecuali penolakan kebijakan transkripsi/antrean konversi yang harus dilaporkan.
        try:
            text = await asyncio.to_thread(extract_text, path, ext)
        except TranscriptionPolicyError as exc:
            metrics.inc("extraction_failures")
            path.unlink(missing_ok=True)
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
        except ConversionBusyError as exc:
            metrics.inc("extraction_failures")
            path.unlink(missing_ok=True)
            raise HTTPException(status_code=503, detail=str(exc)) from None
        except Exception:
            metrics.inc("extraction_failures")
            text = ""

        if ext in MEDIA_EXTENSIONS and text.strip():
            # Transkripsi otomatis tetap ditagih seperti endpoint /transcribe.
            from app.services.transcription_billing import bill_transcript_text

            try:
                await asyncio.to_thread(
                    bill_transcript_text,
                    db,
                    current_user,
                    text,
                    reference=f"transcribe-upload:{current_user.id}:{file_id}",
                )
            except HTTPException:
                db.rollback()
                path.unlink(missing_ok=True)
                raise
            except Exception as exc:
                db.rollback()
                path.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=429,
                    detail=f"Transkripsi file tidak dapat ditagihkan: {exc}",
                ) from None

        try:
            extract_path.write_text(text, encoding="utf-8")
            name_path.write_text(safe_filename, encoding="utf-8")
        except Exception as exc:
            path.unlink(missing_ok=True)
            extract_path.unlink(missing_ok=True)
            name_path.unlink(missing_ok=True)
            raise HTTPException(
                status_code=500,
                detail="Metadata file gagal disimpan.",
            ) from exc

    from app.services.file_followups import followup_items

    _fu_options = [
        opt
        for opt in followup_items(
            ext,
            getattr(current_user, "profession", None) or "umum",
            figure_count=0,
            filename=safe_filename,
        )
        if not opt.lower().startswith("selesai")
    ]
    _fu_actions = [
        {"type": "command", "label": opt, "value": opt}
        for opt in _fu_options
    ]

    return FileInfo(
        id=file_id,
        filename=safe_filename,
        size=len(content),
        chars=len(text),
        created_at=datetime.now().isoformat(),
        folder_path="/".join(folder_parts),
        followup_options=_fu_options,
        followup_actions=_fu_actions,
    )


@router.get("/{file_id}/download")
def download_user_file(
    file_id: str,
    current_user: User = Depends(get_current_user),
):
    """Unduh file asli milik pengguna yang sedang login."""
    if len(file_id) != 12 or any(
        char not in "0123456789abcdef" for char in file_id.lower()
    ):
        raise HTTPException(status_code=400, detail="ID file tidak valid.")

    file_id = file_id.lower()

    try:
        with user_storage_lock(current_user.id):
            fd, filename, extension, size = open_file_for_download(
                current_user.id,
                file_id,
            )
    except WorkspaceError as exc:
        message = str(exc).lower()
        if "lebih dari satu" in message:
            status = 409
        elif "tidak valid" in message:
            status = 400
        else:
            status = 404
        raise HTTPException(status_code=status, detail=str(exc)) from exc

    except OSError as exc:
        raise HTTPException(
            status_code=404,
            detail="File tidak dapat dibuka.",
        ) from exc

    def stream_file():
        try:
            while True:
                chunk = os.read(fd, 64 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            os.close(fd)

    media_type = (
        mimetypes.guess_type(filename)[0]
        or "application/octet-stream"
    )
    ascii_name = filename.encode("ascii", "ignore").decode("ascii").replace('"', "_") or "dokumen"
    disposition = f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"

    return StreamingResponse(
        stream_file(),
        media_type=media_type,
        headers={
            "Content-Disposition": disposition,
            "Content-Length": str(size),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{file_id}")
def get_file_text(
    file_id: str,
    current_user: User = Depends(get_current_user),
):
    """Ambil metadata + pratinjau teks file di seluruh Workspace pengguna."""
    try:
        data = read_file(current_user.id, file_id)
    except WorkspaceError as exc:
        status = 400 if "tidak valid" in str(exc).lower() else 404
        raise HTTPException(status_code=status, detail=str(exc)) from exc

    text = data["content"]

    return {
        "id": data["id"],
        "filename": data["filename"],
        "folder_path": data["folder_path"],
        "chars": data["chars_returned"],
        "preview": text[:500],
        "total_text": text,
    }


@router.delete("/{file_id}")
def delete_user_file(
    file_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Hapus file personal beserta sidecar dari folder tempat file berada."""
    if len(file_id) != 12 or any(
        char not in "0123456789abcdef" for char in file_id.lower()
    ):
        raise HTTPException(status_code=400, detail="ID file tidak valid.")

    file_id = file_id.lower()

    with user_storage_lock(current_user.id):
        try:
            _, user_dir, original = _find_file_with_root(
                current_user.id,
                file_id,
            )
        except WorkspaceError as exc:
            status = 400 if "tidak valid" in str(exc).lower() else 404
            raise HTTPException(status_code=status, detail=str(exc)) from exc

        parent = original.parent
        candidates = [
            original,
            parent / f"{file_id}.extract.txt",
            parent / f"{file_id}.name.txt",
        ]

        deleted = 0
        for candidate in candidates:
            try:
                if _unlink_workspace_file(user_dir, candidate):
                    deleted += 1
            except OSError as exc:
                raise HTTPException(
                    status_code=500,
                    detail="File gagal dihapus dengan aman.",
                ) from exc

    # Bersihkan data turunan: pin/chunk RAG, referensi lampiran percakapan,
    # dan cache ekstraksi media (gambar/frame) milik file ini.
    from app.models.conversation import Conversation
    from app.services.knowledge_rag_service import delete_rag_file_data
    from app.services.media_cache import invalidate_media_cache

    delete_rag_file_data(str(current_user.id), file_id)
    db.query(Conversation).filter(
        Conversation.user_id == str(current_user.id),
        Conversation.pending_file_id == file_id,
    ).update(
        {
            Conversation.pending_file_content: None,
            Conversation.pending_file_name: None,
            Conversation.pending_file_ext: None,
            Conversation.pending_file_id: None,
        },
        synchronize_session=False,
    )
    db.commit()
    invalidate_media_cache(str(current_user.id), file_id)

    return {
        "ok": True,
        "id": file_id,
        "deleted_files": deleted,
        "message": "File dan data ekstraksinya berhasil dihapus.",
    }


@router.post("/transcribe")
async def transcribe_web_audio(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Transkripsi cepat rekaman suara / Voice Note dari Web App menggunakan Groq Whisper."""
    if not current_user.is_active or current_user.status != "active":
        raise HTTPException(status_code=403, detail="Akun belum aktif.")

    fname = Path(file.filename or "voice_note.webm").name
    ext = Path(fname).suffix.lower() or ".webm"
    if ext not in MEDIA_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail="Format media tidak didukung. Gunakan audio (MP3, WAV, M4A, OGG, WEBM, FLAC, OPUS, AAC, WMA, AIF, OGA) atau video (MP4, MOV, MKV, AVI, 3GP).",
        )

    audio_bytes = await file.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="File audio kosong.")
    media_max_bytes = VIDEO_MAX_BYTES if ext in VIDEO_EXTENSIONS else AUDIO_MAX_BYTES
    media_max_mb = VIDEO_MAX_MB if ext in VIDEO_EXTENSIONS else AUDIO_MAX_MB
    if len(audio_bytes) > media_max_bytes:
        media_label = "video" if ext in VIDEO_EXTENSIONS else "audio"
        raise HTTPException(status_code=413, detail=f"Ukuran {media_label} maksimal {media_max_mb} MB.")

    _validate_upload_content(ext, audio_bytes)

    from app.services.transcription_billing import transcript_tokens

    try:
        check_transcription_rate_limit(str(current_user.id), db)
    except TranscriptionPolicyError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    # Billing transkripsi: reservasi dulu, settlement proporsional panjang
    # transkrip (Whisper tidak melaporkan token, estimasi tiktoken sama
    # dengan jalur ekstraksi otomatis upload).
    from app.services.token_service import (
        cancel_reservation,
        complete_reservation,
        reserve_tokens,
    )

    reservation = reserve_tokens(
        db=db,
        user=current_user,
        estimated_tokens=1025,
        estimated_prompt_tokens=1,
        requested_output_tokens=1024,
        reference=f"transcribe:{current_user.id}",
        description="Transkripsi audio AI",
    )
    try:
        raw_transcript = await asyncio.to_thread(transcribe_audio_bytes, audio_bytes, fname)
    except TranscriptionPolicyError as exc:
        try:
            cancel_reservation(db, reservation.id)
        except Exception:
            db.rollback()
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    except ConversionBusyError as exc:
        try:
            cancel_reservation(db, reservation.id)
        except Exception:
            db.rollback()
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except Exception as exc:
        try:
            cancel_reservation(db, reservation.id)
        except Exception:
            db.rollback()
        raise HTTPException(status_code=502, detail=f"Transkripsi audio gagal: {exc}") from None

    from app.services.transcription_billing import clean_transcript

    clean_text = clean_transcript(raw_transcript)
    actual_tokens = max(1, transcript_tokens(clean_text)) if clean_text else 1
    complete_reservation(
        db=db,
        reservation_id=reservation.id,
        actual_tokens=actual_tokens,
        prompt_tokens=0,
        completion_tokens=actual_tokens,
        skill="transcription",
        model="whisper",
    )
    return {
        "ok": True,
        "filename": fname,
        "transcript": clean_text,
        "chars": len(clean_text),
    }
