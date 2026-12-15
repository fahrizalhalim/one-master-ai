"""Skrip verifikasi regresi terpadu ONE MASTER AI (Binary, 20 Input, 12 Output, 6 Skill)."""

from __future__ import annotations

import shutil
import tempfile
import zipfile
from pathlib import Path

from app.api.routes_files import ALLOWED_EXT, extract_text
from app.services.academic_skill_router import (
    SKILL_REGISTRY,
    format_available_skills_text,
    match_academic_skills,
    resolve_skill_context,
)
from app.services.document_service import (
    STORAGE_DIR,
    SUPPORTED_FORMATS,
    create_document,
)


def main() -> None:
    print("=== 1. VERIFIKASI BINARY SISTEM ===")
    for b in ("soffice", "ffmpeg", "pdftoppm", "tesseract"):
        path = shutil.which(b)
        assert path, f"Binary {b} tidak ditemukan!"
        print(f"  [OK] {b:10} -> {path}")

    print("\n=== 2. VERIFIKASI EKSTENSI INPUT & BACA DATA TERSTRUKTUR ===")
    assert len(ALLOWED_EXT) == 20, f"Jumlah ekstensi input tidak sesuai: {len(ALLOWED_EXT)}"
    with tempfile.TemporaryDirectory() as td:
        csv_p = Path(td) / "uji.csv"
        csv_p.write_text("kode,paket,nilai\nK01,Pembangunan Gedung,850000000\n", encoding="utf-8")
        assert "Pembangunan Gedung" in extract_text(csv_p, ".csv")

        json_p = Path(td) / "uji.json"
        json_p.write_text('{"skema":"Penelitian Dasar","tahun":2026}', encoding="utf-8")
        assert "Penelitian Dasar" in extract_text(json_p, ".json")
    print(f"  [OK] {len(ALLOWED_EXT)} ekstensi input aktif & ekstraksi CSV/JSON valid")

    print("\n=== 3. VERIFIKASI EKSPOR & BACA BALIK 12 FORMAT OUTPUT ===")
    uid = "00000000-0000-0000-0000-000000000000"
    sample_md = """# Laporan Uji Regresi Terpadu
1. Pemeriksaan Dokumen
- **Status Sistem**: Seluruh modul berjalan normal.

| Komponen | Hasil |
| --- | --- |
| OpenXML | Valid |
"""
    try:
        for fmt in sorted(SUPPORTED_FORMATS):
            out = create_document("Uji_Regresi", md := sample_md, uid, fmt)
            p = Path(out)
            assert p.is_file() and p.stat().st_size > 0, f"Output {fmt} kosong!"
            if fmt in ("docx", "xlsx", "pptx"):
                with zipfile.ZipFile(p, "r") as zf:
                    assert zf.testzip() is None, f"CRC rusak pada {fmt}"
                    assert not any("notes" in n.lower() for n in zf.namelist()), f"Sisa notes XML pada {fmt}"
            if fmt not in ("jpg", "jpeg", "png"):
                txt = extract_text(p, f".{fmt}")
                assert len(txt.strip()) > 0, f"Baca balik {fmt} kosong!"
        print(f"  [OK] {len(SUPPORTED_FORMATS)}/12 format output lulus generasi & validasi")
    finally:
        shutil.rmtree(STORAGE_DIR / "generated" / uid, ignore_errors=True)

    print("\n=== 4. VERIFIKASI 6 SKILL SPESIALIS & ROUTER KONTEKSTUAL ===")
    assert len(SKILL_REGISTRY) == 6
    tests = [
        ("Susun RPS OBE dan kisi-kisi taksonomi Bloom", "", None, "tri-dharma-perguruan-tinggi.md"),
        ("Cek konsistensi ERD dan Black-Box skripsi saya", "", None, "pendamping-mahasiswa.md"),
        ("Syarat subklasifikasi SBU KBLI 41011 dan jenjang KKNI", "", None, "manajemen-jasa-konstruksi.md"),
        ("Checklist KTA dan pelaporan SKPK anggota asosiasi konsultan", "", None, "asosiasi-jasa-konstruksi.md"),
        ("Susun kertas kerja reviu HPS dan kesiapan audit BPK untuk PPK", "", None, "tata-kelola-ppk-pengadaan.md"),
        ("Hitung HPP, BEP, dan PPh Final UMKM 0,5% SAK EMKM", "", None, "manajemen-keuangan-umkm.md"),
        # Uji deteksi dari nama file lampiran
        ("Tolong periksa poin penting dokumen ini", "KAK_Reviu_HPS_PPK_2026.pdf", None, "tata-kelola-ppk-pengadaan.md"),
        # Uji deteksi tindak lanjut dari riwayat percakapan
        ("Buatkan tabelnya dalam format Excel", "", [{"role": "user", "content": "Hitung PPh Final UMKM 0,5% dan HPP toko saya"}], "manajemen-keuangan-umkm.md"),
    ]
    for msg, fname, hist, expected in tests:
        matched = match_academic_skills(msg, filename=fname, history=hist)
        assert expected in matched, f"Gagal pada '{msg}' (file='{fname}'): dapat {matched}, harap {expected}"
    assert match_academic_skills("Cek kuota storage akun saya") == []
    block, labels = resolve_skill_context("Susun kertas kerja HPS PPK")
    assert len(block) > 1000 and len(labels) == 1
    assert "KATALOG SKILL SPESIALIS" in format_available_skills_text(is_html=True)
    print("  [OK] Seluruh 6 skill, deteksi nama file, riwayat tindak lanjut, & /skill lulus 100%")


if __name__ == "__main__":
    main()
