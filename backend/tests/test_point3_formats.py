"""C13/C14/C15 — format arsip baru, video vision, format niche.

- C13 .7z/.rar: magic + ekstraksi teks via p7zip dengan batas paritas ZIP.
- C14 video: frame vision diambil dari video (maks 8, deduplikasi),
  transkrip tetap jalur lama.
- C15 .parquet/.gz/.dwg/.psd: validasi magic, ekstraksi skema+baris
  parquet, dekompresi gz teks, strings DWG, PSD sebagai gambar vision.
Fixture dibuat dengan binary sistem bila tersedia (7z/rar/ffmpeg) —
test terkait di-skip bila binary tidak ada (mis. di luar container).
"""

import gzip
import shutil
import subprocess

import pytest
from fastapi import HTTPException
from pathlib import Path

from app.api.routes_files import (
    ALLOWED_EXT,
    IMAGE_EXTENSIONS,
    _validate_upload_content,
    extract_text,
)


def _must_reject(ext, content):
    with pytest.raises(HTTPException):
        _validate_upload_content(ext, content)


# --- validasi magic-byte ---

def test_magic_7z_rar():
    _validate_upload_content(".7z", b"7z\xbc\xaf\x27\x1c" + b"\x00" * 32)
    _must_reject(".7z", b"bukan arsip tujuh zip sama sekali")
    _validate_upload_content(".rar", b"Rar!\x1a\x07\x01\x00" + b"\x00" * 32)
    _validate_upload_content(".rar", b"Rar!\x1a\x07\x00" + b"\x00" * 32)
    _must_reject(".rar", b"PK\x03\x04 zip menyamar jadi rar")


def test_magic_parquet_gz_dwg_psd():
    _validate_upload_content(".parquet", b"PAR1" + b"\x00" * 16 + b"PAR1")
    _must_reject(".parquet", b"PAR1 tanpa footer penutup")
    _validate_upload_content(".gz", b"\x1f\x8b\x08\x00" + b"\x00" * 16)
    _must_reject(".gz", b"teks biasa bukan gzip")
    _validate_upload_content(".dwg", b"AC1032" + b"\x00" * 32)
    _must_reject(".dwg", b"AC9999 versi tidak dikenal")
    _validate_upload_content(".psd", b"8BPS" + b"\x00" * 32)
    _must_reject(".psd", b"\x89PNG\r\n\x1a\n png menyamar")


def test_new_exts_in_allowlist_and_psd_is_image():
    for ext in (".7z", ".rar", ".parquet", ".gz", ".dwg", ".psd"):
        assert ext in ALLOWED_EXT
    assert ".psd" in IMAGE_EXTENSIONS


def test_workspace_allowlist_matches_web_allowlist():
    # Set cermin di workspace_service harus identik dengan routes_files —
    # drift di sini membuat chat/read_file 404 untuk format yang baru.
    from app.services.workspace_service import ALLOWED_EXTENSIONS

    assert ALLOWED_EXTENSIONS == ALLOWED_EXT


# --- ekstraksi C15 ---

def test_gz_text_extraction_and_binary_rejected(tmp_path):
    src = tmp_path / "catatan.txt.gz"
    src.write_bytes(gzip.compress("Isi catatan terkompresi gzip.\nBaris kedua.".encode()))
    out = extract_text(src, ".gz")
    assert "Isi catatan terkompresi gzip." in out

    bin_src = tmp_path / "arsip.tar.gz"
    bin_src.write_bytes(gzip.compress(b"tar\x00dengan\x00nol biner"))
    assert extract_text(bin_src, ".gz") == ""


def test_parquet_extraction_schema_and_rows(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq

    table = pa.table({
        "nama": ["Andi", "Budi"],
        "skor": [90, 75],
        "keterangan": ["lulus", "remedial"],
    })
    src = tmp_path / "nilai.parquet"
    pq.write_table(table, src)
    _validate_upload_content(".parquet", src.read_bytes())
    out = extract_text(src, ".parquet")
    assert "nama" in out and "skor" in out
    assert "Andi" in out and "90" in out and "remedial" in out


def test_dwg_strings_extraction(tmp_path):
    src = tmp_path / "gambar.dwg"
    payload = b"AC1032" + b"\x00\x01" + b"NamaLayerUtama" + b"\x00\x02" + b"Teks Anotasi Revisi" + b"\x00" * 8
    src.write_bytes(payload)
    out = extract_text(src, ".dwg")
    assert "NamaLayerUtama" in out
    assert "Teks Anotasi Revisi" in out
    assert "terbatas" in out


def test_psd_fixture_roundtrip(tmp_path):
    # PSD dibuat psd-tools; validasi + flatten composite harus berhasil —
    # jalur vision produksi memakai composite yang sama.
    import numpy as np
    from psd_tools import PSDImage

    psd = PSDImage.new(mode="RGB", size=(160, 120))
    arr = np.zeros((120, 160, 3), dtype=np.uint8)
    arr[:, :] = (30, 90, 200)
    psd.create_pixel_layer_from_array(arr, name="Lapisan Biru")
    src = tmp_path / "gambar.psd"
    with open(src, "wb") as fh:
        psd.save(fh)
    _validate_upload_content(".psd", src.read_bytes())
    comp = PSDImage.open(str(src)).composite()
    assert comp is not None and comp.size == (160, 120)


# --- C13 arsip via p7zip ---

@pytest.mark.skipif(not shutil.which("7z"), reason="binary 7z tidak tersedia")
def test_7z_extraction(tmp_path):
    inner = tmp_path / "sumber" / "dokumen.txt"
    inner.parent.mkdir()
    inner.write_text("Isi dokumen di dalam arsip 7z.", encoding="utf-8")
    arc = tmp_path / "arsip.7z"
    subprocess.run(["7z", "a", "-t7z", str(arc), str(inner)], check=True, capture_output=True)
    _validate_upload_content(".7z", arc.read_bytes())
    out = extract_text(arc, ".7z")
    assert "Isi dokumen di dalam arsip 7z." in out
    assert "dokumen.txt" in out


@pytest.mark.skipif(not shutil.which("rar") or not shutil.which("7z"), reason="rar/7z tidak tersedia")
def test_rar_extraction(tmp_path):
    inner = tmp_path / "sumber" / "catatan.md"
    inner.parent.mkdir()
    inner.write_text("# Catatan RAR\nIsi catatan di dalam arsip rar.", encoding="utf-8")
    arc = tmp_path / "arsip.rar"
    subprocess.run(["rar", "a", "-ep1", str(arc), str(inner)], check=True, capture_output=True)
    _validate_upload_content(".rar", arc.read_bytes())
    out = extract_text(arc, ".rar")
    assert "Isi catatan di dalam arsip rar." in out


# --- C14 frame video ---

@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg tidak tersedia")
def test_video_frames_spread_and_dedup(tmp_path):
    from app.services.video_frames_service import extract_video_frame_data_urls

    # Tiga segmen warna berbeda @320x240, total 3 detik.
    seg = tmp_path / "seg"
    seg.mkdir()
    parts = []
    for i, color in enumerate(("red", "green", "blue")):
        p = seg / f"p{i}.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c={color}:s=320x240:d=1",
             "-pix_fmt", "yuv420p", str(p)],
            check=True, capture_output=True,
        )
        parts.append(p)
    listing = tmp_path / "list.txt"
    listing.write_text("".join(f"file '{p.resolve()}'\n" for p in parts))
    video = tmp_path / "warna.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
         "-c", "copy", str(video)],
        check=True, capture_output=True,
    )
    urls = extract_video_frame_data_urls(video.read_bytes(), ".mp4")
    assert 2 <= len(urls) <= 3  # tiga warna unik; duplikat antar-stamp dibuang
    assert all(u.startswith("data:image/jpeg;base64,") for u in urls)

    solid = tmp_path / "merah.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=red:s=320x240:d=2",
         "-pix_fmt", "yuv420p", str(solid)],
        check=True, capture_output=True,
    )
    urls2 = extract_video_frame_data_urls(solid.read_bytes(), ".mp4")
    assert len(urls2) == 1  # semua stamp identik -> satu frame tersisa
