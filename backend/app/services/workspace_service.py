"""Workspace personal: daftar, pencarian, dan pembacaan file pengguna."""

import os
import re
import stat
import uuid
from pathlib import Path

from app.services.storage_service import user_storage_lock

from app.services.document_service import STORAGE_DIR


UPLOAD_ROOT = STORAGE_DIR / "uploads"
GENERATED_ROOT = STORAGE_DIR / "generated"
ALLOWED_EXTENSIONS = {
    ".pdf", ".docx", ".doc", ".txt", ".md", ".csv", ".json",
    ".xlsx", ".xls", ".pptx", ".ppt",
    ".odt", ".ods", ".odp", ".rtf",
    ".zip", ".html", ".htm", ".epub", ".eml",
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tiff", ".tif", ".heic",
    ".mp3", ".wav", ".m4a", ".ogg", ".webm", ".flac",
    ".opus", ".aac", ".wma", ".aif", ".aiff", ".oga",
    ".mp4", ".mov", ".mkv", ".avi", ".3gp",
    ".tex", ".bib", ".py", ".js", ".ts", ".jsx", ".tsx",
    ".sql", ".yaml", ".yml", ".xml", ".log", ".css", ".sh", ".toml",
    ".7z", ".rar", ".parquet", ".gz", ".dwg", ".psd",
}
FILE_ID_PATTERN = re.compile(r"^[0-9a-f]{12}$")

MAX_LIST_RESULTS = 200
MAX_READ_CHARS = 150000
MAX_READ_CHARS_CEILING = 1000000


class WorkspaceError(Exception):
    """Kesalahan operasi Workspace yang aman ditampilkan kepada pengguna."""


def _validated_user_dir(
    user_id: str,
    upload_root: Path | None = None,
    create: bool = False,
) -> Path:
    """Validasi identitas dan pastikan direktori user berada di dalam upload root."""
    try:
        normalized_id = str(uuid.UUID(str(user_id)))
    except (ValueError, TypeError, AttributeError):
        raise WorkspaceError("Identitas pengguna tidak valid.")

    base = Path(upload_root) if upload_root is not None else UPLOAD_ROOT

    try:
        if create:
            base.mkdir(parents=True, exist_ok=True)

        if not base.exists() or not base.is_dir():
            if not create:
                return base.resolve() / normalized_id
            raise WorkspaceError("Direktori penyimpanan tidak tersedia.")

        root = base.resolve(strict=True)
        candidate = root / normalized_id

        if candidate.is_symlink():
            raise WorkspaceError("Direktori Workspace tidak aman.")

        if create:
            candidate.mkdir(parents=False, exist_ok=True)

        if not candidate.exists():
            return candidate

        resolved = candidate.resolve(strict=True)

        if not resolved.is_relative_to(root) or not resolved.is_dir():
            raise WorkspaceError("Akses direktori Workspace ditolak.")

        return resolved

    except WorkspaceError:
        raise
    except OSError as exc:
        raise WorkspaceError("Direktori Workspace tidak dapat diakses.") from exc


def _original_files(user_dir: Path) -> list[Path]:
    """Temukan file asli secara rekursif tanpa mengikuti symlink."""
    user_dir = Path(user_dir)

    if not user_dir.exists():
        return []

    if user_dir.is_symlink() or not user_dir.is_dir():
        raise WorkspaceError("Direktori Workspace tidak aman.")

    root = user_dir.resolve(strict=True)
    results = []

    for current, directories, filenames in os.walk(
        root,
        topdown=True,
        followlinks=False,
    ):
        current_dir = Path(current)

        # Jangan memasuki folder tersembunyi, symlink, atau di luar root.
        safe_directories = []
        for dirname in directories:
            child = current_dir / dirname

            if dirname.startswith(".") or child.is_symlink():
                continue

            try:
                resolved = child.resolve(strict=True)
                if resolved.is_dir() and resolved.is_relative_to(root):
                    safe_directories.append(dirname)
            except (OSError, RuntimeError):
                continue

        directories[:] = safe_directories

        for filename in filenames:
            path = current_dir / filename

            if filename.startswith(".") or path.is_symlink():
                continue

            if path.suffix.lower() not in ALLOWED_EXTENSIONS:
                continue

            if not FILE_ID_PATTERN.fullmatch(path.stem):
                continue

            try:
                metadata = path.lstat()
                if path.is_file() and path.resolve(strict=True).is_relative_to(root):
                    results.append(path)
            except (OSError, RuntimeError):
                continue

    return sorted(results, key=lambda item: str(item.relative_to(root)).casefold())


def _open_workspace_regular_file(user_dir: Path, target_path: Path) -> int:
    """Buka file biasa di dalam Workspace tanpa mengikuti symlink."""
    try:
        relative = target_path.relative_to(user_dir)
    except ValueError as exc:
        raise OSError("Path berada di luar Workspace.") from exc

    if not relative.parts:
        raise OSError("Path file tidak valid.")

    directory_fd = None
    file_fd = None

    try:
        directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        nofollow = getattr(os, "O_NOFOLLOW", 0)

        directory_fd = os.open(user_dir, directory_flags | nofollow)

        metadata = os.fstat(directory_fd)
        if not stat.S_ISDIR(metadata.st_mode):
            raise OSError("Workspace bukan direktori.")

        for part in relative.parts[:-1]:
            next_fd = os.open(
                part,
                directory_flags | nofollow,
                dir_fd=directory_fd,
            )
            try:
                metadata = os.fstat(next_fd)
                if not stat.S_ISDIR(metadata.st_mode):
                    raise OSError("Komponen path bukan direktori.")
            except Exception:
                os.close(next_fd)
                raise

            os.close(directory_fd)
            directory_fd = next_fd

        file_fd = os.open(
            relative.parts[-1],
            os.O_RDONLY | nofollow,
            dir_fd=directory_fd,
        )

        metadata = os.fstat(file_fd)
        if not stat.S_ISREG(metadata.st_mode):
            raise OSError("Objek bukan file biasa.")

        result = file_fd
        file_fd = None
        return result

    finally:
        if file_fd is not None:
            os.close(file_fd)
        if directory_fd is not None:
            os.close(directory_fd)


def _write_workspace_file_exclusive(
    user_dir: Path,
    target_path: Path,
    content: bytes,
) -> None:
    """Buat file baru secara eksklusif tanpa mengikuti symlink."""
    try:
        relative = target_path.relative_to(user_dir)
    except ValueError as exc:
        raise OSError("Path berada di luar Workspace.") from exc

    if not relative.parts:
        raise OSError("Path file tidak valid.")

    directory_fd = None
    file_fd = None
    created = False
    filename = relative.parts[-1]

    try:
        directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        directory_fd = os.open(user_dir, directory_flags | nofollow)

        metadata = os.fstat(directory_fd)
        if not stat.S_ISDIR(metadata.st_mode):
            raise OSError("Workspace bukan direktori.")


        for part in relative.parts[:-1]:
            next_fd = os.open(
                part,
                directory_flags | nofollow,
                dir_fd=directory_fd,
            )
            metadata = os.fstat(next_fd)
            if not stat.S_ISDIR(metadata.st_mode):
                os.close(next_fd)
                raise OSError("Komponen path bukan direktori.")
            os.close(directory_fd)
            directory_fd = next_fd

        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | nofollow
        )
        file_fd = os.open(
            filename,
            flags,
            0o600,
            dir_fd=directory_fd,
        )
        created = True

        metadata = os.fstat(file_fd)
        if not stat.S_ISREG(metadata.st_mode):
            raise OSError("Objek yang dibuat bukan file biasa.")

        remaining = memoryview(content)
        while remaining:
            written = os.write(file_fd, remaining)
            if written <= 0:
                raise OSError("Penulisan file tidak selesai.")
            remaining = remaining[written:]

        os.fsync(file_fd)

    except Exception:
        if created and directory_fd is not None:
            try:
                os.unlink(filename, dir_fd=directory_fd)
            except OSError:
                pass
        raise

    finally:
        if file_fd is not None:
            os.close(file_fd)
        if directory_fd is not None:
            os.close(directory_fd)

def _unlink_workspace_file(
    user_dir: Path,
    target_path: Path,
    missing_ok: bool = True,
) -> bool:
    """Hapus file Workspace melalui directory descriptor tanpa mengikuti symlink."""
    try:
        relative = target_path.relative_to(user_dir)
    except ValueError as exc:
        raise OSError("Path berada di luar Workspace.") from exc

    if not relative.parts:
        raise OSError("Path file tidak valid.")

    directory_fd = None

    try:
        directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        nofollow = getattr(os, "O_NOFOLLOW", 0)

        directory_fd = os.open(
            user_dir,
            directory_flags | nofollow,
        )

        metadata = os.fstat(directory_fd)
        if not stat.S_ISDIR(metadata.st_mode):
            raise OSError("Workspace bukan direktori.")

        for part in relative.parts[:-1]:
            next_fd = os.open(
                part,
                directory_flags | nofollow,
                dir_fd=directory_fd,
            )
            try:
                metadata = os.fstat(next_fd)
                if not stat.S_ISDIR(metadata.st_mode):
                    raise OSError("Komponen path bukan direktori.")
            except Exception:
                os.close(next_fd)
                raise

            os.close(directory_fd)
            directory_fd = next_fd

        try:
            os.unlink(relative.parts[-1], dir_fd=directory_fd)
            return True
        except FileNotFoundError:
            if missing_ok:
                return False
            raise

    finally:
        if directory_fd is not None:
            os.close(directory_fd)

def _read_workspace_text(
    user_dir: Path,
    target_path: Path,
    max_chars: int,
    errors: str = "replace",
) -> str:
    """Baca sidecar melalui descriptor yang tidak mengikuti symlink."""
    fd = _open_workspace_regular_file(user_dir, target_path)
    with os.fdopen(fd, "r", encoding="utf-8", errors=errors) as handle:
        return handle.read(max_chars)


def _display_name(
    user_dir: Path,
    file_dir: Path,
    file_id: str,
    fallback: str,
) -> str:
    """Ambil nama asli melalui pembacaan sidecar yang aman."""
    name_path = file_dir / f"{file_id}.name.txt"

    try:
        name = _read_workspace_text(
            user_dir,
            name_path,
            max_chars=4096,
            errors="replace",
        ).strip()
    except OSError:
        return fallback

    return Path(name).name[:120] if name else fallback


def find_file_by_id(user_id: str, file_id: str) -> Path:
    """Temukan file asli berdasarkan ID di seluruh Workspace satu pengguna."""
    _, _, original = _find_file_with_root(user_id, file_id)
    return original


def _workspace_user_dirs(user_id: str) -> list[tuple[str, Path]]:
    """Direktori Workspace milik pengguna, dipisahkan menurut jenis penyimpanan."""
    locations = []
    for label, root in (("", UPLOAD_ROOT), ("Hasil AI", GENERATED_ROOT)):
        if root.is_symlink():
            raise WorkspaceError("Direktori penyimpanan tidak aman.")
        user_dir = _validated_user_dir(user_id, upload_root=root)
        if user_dir.exists():
            locations.append((label, user_dir))
    return locations


def _find_file_with_root(user_id: str, file_id: str) -> tuple[str, Path, Path]:
    """Temukan file dan direktori asalnya hanya dalam Workspace pengguna."""
    file_id = str(file_id or "").lower()
    if not FILE_ID_PATTERN.fullmatch(file_id):
        raise WorkspaceError("ID file tidak valid.")

    matches = []
    for label, user_dir in _workspace_user_dirs(user_id):
        matches.extend(
            (label, user_dir, path)
            for path in _original_files(user_dir)
            if path.stem == file_id
        )

    if not matches:
        raise WorkspaceError("File tidak ditemukan.")
    if len(matches) > 1:
        raise WorkspaceError(
            "ID file ditemukan lebih dari satu kali. Hubungi administrator."
        )
    return matches[0]


def _list_files_unlocked(user_id: str, limit: int = 100) -> list[dict]:
    """Daftar unggahan dan hasil AI milik pengguna, terbaru lebih dulu."""
    limit = max(1, min(int(limit), MAX_LIST_RESULTS))
    entries: list[tuple[int, dict]] = []

    for label, user_dir in _workspace_user_dirs(user_id):
        for path in _original_files(user_dir):
            try:
                metadata = path.stat()
                file_id = path.stem
                relative_parent = path.parent.relative_to(user_dir).as_posix()
                folder_path = "" if relative_parent == "." else relative_parent
                if label:
                    folder_path = "/".join(
                        part for part in (label, folder_path) if part
                    )

                entries.append((
                    metadata.st_mtime_ns,
                    {
                        "id": file_id,
                        "filename": _display_name(
                            user_dir, path.parent, file_id, path.name
                        ),
                        "extension": path.suffix.lower(),
                        "size_bytes": metadata.st_size,
                        "modified_at": metadata.st_mtime,
                        "folder_path": folder_path,
                    },
                ))
            except OSError:
                continue

    entries.sort(
        key=lambda entry: (
            -entry[0],
            str(entry[1].get("filename") or "").casefold(),
            str(entry[1].get("id") or ""),
        )
    )
    return [item for _, item in entries[:limit]]


def _search_files_unlocked(
    user_id: str,
    query: str,
    limit: int = 50,
) -> list[dict]:
    """Cari unggahan dan hasil AI berdasarkan nama atau teks ekstraksi."""
    query = str(query or "").strip().casefold()
    if not query:
        raise WorkspaceError("Kata pencarian tidak boleh kosong.")

    limit = max(1, min(int(limit), 100))
    results = []

    for label, user_dir in _workspace_user_dirs(user_id):
        for path in _original_files(user_dir):
            file_id = path.stem
            filename = _display_name(user_dir, path.parent, file_id, path.name)
            extract_path = path.parent / f"{file_id}.extract.txt"

            matched = query in filename.casefold()
            if not matched:
                try:
                    content = _read_workspace_text(
                        user_dir,
                        extract_path,
                        max_chars=200000,
                        errors="ignore",
                    )
                    matched = query in content.casefold()
                except OSError:
                    matched = False

            if matched:
                try:
                    relative_parent = path.parent.relative_to(user_dir).as_posix()
                    folder_path = "" if relative_parent == "." else relative_parent
                    if label:
                        folder_path = "/".join(
                            part for part in (label, folder_path) if part
                        )

                    results.append({
                        "id": file_id,
                        "filename": filename,
                        "extension": path.suffix.lower(),
                        "size_bytes": path.stat().st_size,
                        "folder_path": folder_path,
                    })
                except OSError:
                    continue

            if len(results) >= limit:
                return results

    return results


def _extract_aux_text(user_dir: Path, original: Path, extract_path: Path) -> bool:
    """Bangun sidecar teks untuk format C13–C15 agar bisa dianalisis isinya.

    - .7z/.rar/.gz : ekstrak arsip (7z) -> gabungkan teks file dalam arsip.
    - .parquet     : baca dengan pyarrow -> tulis sebagai teks/CSV ringkas.
    - .dwg          : CAD biner; tulis catatan bahwa isi teks tidak diekstrak
                      (tanpa dependensi CAD tambahan).
    Mengembalikan True bila extract_path tersedia berisi teks.
    """
    ext = original.suffix.lower()
    try:
        if ext in {".7z", ".rar", ".gz"}:
            import shutil
            import subprocess
            import tempfile

            exe = next((c for c in ("7z", "7za", "7zr") if shutil.which(c)), None)
            if not exe:
                return False
            with tempfile.TemporaryDirectory(prefix="aux_extract_") as tmp:
                tmp_dir = Path(tmp)
                proc = subprocess.run(
                    [exe, "x", "-y", "-o" + str(tmp_dir), str(original)],
                    capture_output=True, timeout=120,
                )
                if proc.returncode != 0:
                    return False
                chunks: list[str] = []
                total = 0
                limit_chars = 120000
                files = [p for p in tmp_dir.rglob("*") if p.is_file()]
                files.sort(key=lambda p: str(p.relative_to(tmp_dir)))
                for p in files:
                    if total >= limit_chars:
                        break
                    if p.suffix.lower() in {".pdf", ".docx", ".xlsx", ".pptx", ".zip"}:
                        continue  # format biner/kompresi tambahan: lewati untuk teks
                    try:
                        if p.stat().st_size > 2_000_000:
                            continue
                        raw = p.read_text(encoding="utf-8", errors="replace")
                    except Exception:
                        continue
                    if not raw.strip():
                        continue
                    chunks.append(f"--- {p.relative_to(tmp_dir).as_posix()} ---\n{raw}")
                    total += len(raw)
                if not chunks:
                    return False
                extract_path.write_text("\n\n".join(chunks)[:limit_chars], encoding="utf-8")
                return True
        if ext == ".parquet":
            try:
                import pyarrow.parquet as pq
            except Exception:
                return False
            try:
                table = pq.read_table(str(original))
            except Exception:
                return False
            try:
                df = table.to_pandas()
                view = df.head(500)
                text = view.to_string(index=False)
            except Exception:
                cols = table.column_names
                rows = table.to_pylist()
                lines = [" | ".join(str(c) for c in cols)]
                for row in rows[:500]:
                    lines.append(" | ".join(str(row.get(c, "")) for c in cols))
                text = "\n".join(lines)
            extract_path.write_text(str(text), encoding="utf-8")
            return True
        if ext == ".dwg":
            extract_path.write_text(
                "[.dwg] File CAD binary. Analisis teks/isi otomatis tidak didukung "
                "tanpa dependensi CAD; gunakan unduhan atau konversi ke format teks "
                "(mis. DXF/PDF) bila perlu dianalisis.",
                encoding="utf-8",
            )
            return True
    except Exception:
        return False
    return False


def _read_file_unlocked(
    user_id: str,
    file_id: str,
    max_chars: int = MAX_READ_CHARS,
) -> dict:
    """Baca teks ekstraksi file dari lokasi aslinya di Workspace pengguna."""
    label, user_dir, original = _find_file_with_root(user_id, file_id)
    file_id = original.stem
    extract_path = original.parent / f"{file_id}.extract.txt"

    try:
        max_chars = max(1, min(int(max_chars), MAX_READ_CHARS_CEILING))

        ext_lower = original.suffix.lower()
        if ext_lower in {".mp3", ".wav", ".m4a", ".ogg", ".webm", ".flac", ".mp4", ".mov", ".mkv", ".avi", ".3gp"} and (
            not extract_path.is_file() or extract_path.stat().st_size == 0
        ):
            from app.services.audio_transcription_service import transcribe_audio_bytes
            audio_fd = _open_workspace_regular_file(user_dir, original)
            with os.fdopen(audio_fd, "rb") as audio_fh:
                audio_raw = audio_fh.read()
            disp_name = _display_name(user_dir, original.parent, file_id, original.name)
            transcribed = transcribe_audio_bytes(audio_raw, disp_name)
            if transcribed:
                extract_path.write_text(transcribed, encoding="utf-8")

        if ext_lower in {".jpg", ".jpeg", ".png"} and not extract_path.is_file():
            content = ""
        elif ext_lower in {".7z", ".rar", ".gz", ".parquet", ".dwg"} and not extract_path.is_file():
            # C13–C15: bangun sidecar teks (arsip/parquet/dwg) sebelum dibaca.
            _extract_aux_text(user_dir, original, extract_path)
            content = _read_workspace_text(
                user_dir,
                extract_path,
                max_chars=max_chars + 1,
                errors="replace",
            )
        else:
            content = _read_workspace_text(
                user_dir,
                extract_path,
                max_chars=max_chars + 1,
                errors="replace",
            )

        truncated = len(content) > max_chars
        content = content[:max_chars]

        relative_parent = original.parent.relative_to(user_dir).as_posix()
        folder_path = "" if relative_parent == "." else relative_parent
        if label:
            folder_path = "/".join(
                part for part in (label, folder_path) if part
            )

        return {
            "id": file_id,
            "filename": _display_name(
                user_dir,
                original.parent,
                file_id,
                original.name,
            ),
            "extension": original.suffix.lower(),
            "content": content,
            "chars_returned": len(content),
            "truncated": truncated,
            "folder_path": folder_path,
        }

    except OSError as exc:
        raise WorkspaceError("File tidak dapat dibaca.") from exc


def list_files(user_id: str, limit: int = 100) -> list[dict]:
    """Daftar file dengan penguncian storage per pengguna."""
    with user_storage_lock(user_id):
        return _list_files_unlocked(user_id, limit=limit)


def search_files(
    user_id: str,
    query: str,
    limit: int = 50,
) -> list[dict]:
    """Cari file dengan penguncian storage per pengguna."""
    with user_storage_lock(user_id):
        return _search_files_unlocked(user_id, query=query, limit=limit)


def read_file(
    user_id: str,
    file_id: str,
    max_chars: int = MAX_READ_CHARS,
) -> dict:
    """Baca teks file dengan penguncian storage per pengguna."""
    with user_storage_lock(user_id):
        return _read_file_unlocked(
            user_id,
            file_id,
            max_chars=max_chars,
        )


def open_file_for_download(user_id: str, file_id: str) -> tuple[int, str, str, int]:
    """Buka file asli secara aman tanpa mengikuti symlink pada komponen path."""
    _, user_dir, original = _find_file_with_root(user_id, file_id)

    try:
        relative = original.relative_to(user_dir)
    except ValueError as exc:
        raise WorkspaceError("Akses file ditolak.") from exc

    directory_fd = None
    file_fd = None

    try:
        directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        nofollow = getattr(os, "O_NOFOLLOW", 0)

        directory_fd = os.open(user_dir, directory_flags | nofollow)

        for part in relative.parts[:-1]:
            next_fd = os.open(
                part,
                directory_flags | nofollow,
                dir_fd=directory_fd,
            )
            os.close(directory_fd)
            directory_fd = next_fd

        file_fd = os.open(
            relative.parts[-1],
            os.O_RDONLY | nofollow,
            dir_fd=directory_fd,
        )

        metadata = os.fstat(file_fd)
        if not stat.S_ISREG(metadata.st_mode):
            raise WorkspaceError("Objek yang diminta bukan file biasa.")

        filename = _display_name(
            user_dir,
            original.parent,
            original.stem,
            original.name,
        )

        result = (file_fd, filename, original.suffix.lower(), metadata.st_size)
        file_fd = None
        return result

    except WorkspaceError:
        raise
    except OSError as exc:
        raise WorkspaceError("File tidak dapat dibuka dengan aman.") from exc
    finally:
        if file_fd is not None:
            os.close(file_fd)
        if directory_fd is not None:
            os.close(directory_fd)



def read_image_data_url(user_id: str, file_id: str) -> str | None:
    """Baca file gambar Workspace sebagai data URL JPEG base64."""
    import base64
    import io
    from PIL import Image

    with user_storage_lock(user_id):
        _, _, original = _find_file_with_root(user_id, file_id)
        if original.suffix.lower() not in {
            ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tiff", ".tif", ".heic", ".psd",
        }:
            return None
        try:
            if original.suffix.lower() == ".heic":
                try:
                    from pillow_heif import register_heif_opener

                    register_heif_opener()
                except Exception:
                    pass
            if original.suffix.lower() == ".psd":
                # PSD berlapis: ratakan kompositnya menjadi gambar biasa
                # sebelum dinormalisasi JPEG untuk model vision (C15).
                from psd_tools import PSDImage

                psd_img = PSDImage.open(str(original)).composite()
                if psd_img is None:
                    return None
                img = psd_img if psd_img.mode == "RGB" else psd_img.convert("RGB")
                max_side = 1280
                if max(img.size) > max_side:
                    img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=85, optimize=True)
                b64 = base64.b64encode(buf.getvalue()).decode("ascii")
                return f"data:image/jpeg;base64,{b64}"
            with Image.open(original) as img:
                if getattr(img, "is_animated", False):
                    img.seek(0)
                if img.mode != "RGB":
                    img = img.convert("RGB")
                max_side = 1280
                if max(img.size) > max_side:
                    img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=85, optimize=True)
                b64 = base64.b64encode(buf.getvalue()).decode("ascii")
                return f"data:image/jpeg;base64,{b64}"
        except Exception:
            return None
