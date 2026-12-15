"""Test isolated: skill khusus admin (tulisan natural) + routing skill baru.

Tanpa DB — hanya routing & gate role.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.skills.skill_router import route_skill  # noqa: E402
from app.services.master_agent import (  # noqa: E402
    ADMIN_ONLY_SKILLS,
    prepare_master_prompt,
)


def test_route_admin_folder():
    assert route_skill("humanisasi tulisan ini") == "admin"
    assert route_skill("buat tulisan natural, jangan kesan ai") == "admin"
    assert route_skill("edit agar terdengar natural") == "admin"


def test_admin_skill_blocked_for_user_role():
    prepared = prepare_master_prompt(
        "humanisasi tulisan ini", user_role="user"
    )
    assert prepared["skill"] == "general"
    assert "Tulisan Natural" not in prepared["prompt"]


def test_admin_skill_allowed_for_admin_role():
    prepared = prepare_master_prompt(
        "humanisasi tulisan ini", user_role="admin"
    )
    assert prepared["skill"] == "admin"
    assert "Tulisan Natural" in prepared["prompt"]


def test_admin_folder_in_admin_only_set():
    assert "admin" in ADMIN_ONLY_SKILLS


def test_routing_new_skills():
    assert route_skill("saya peneliti mau bikin systematic review") == "research"
    assert route_skill("hitung ukuran sampel power analysis") == "research"
    assert route_skill("desain penelitian fenomenologi") == "research"
    assert route_skill("jawab reviewer 2 jurnal saya") == "research"
    assert route_skill("saya mau ikut satria 2026") == "research"
    assert route_skill("bantu saya belajar untuk ujian") == "academic"
    assert route_skill("buat cv dan surat lamaran magang") == "academic"
    assert route_skill("susun bahan ajar dan rubrik penilaian") == "academic"
    assert route_skill("bkd dan angka kredit untuk lektor") == "academic"


def test_subskill_selection_within_research():
    prepared = prepare_master_prompt(
        "saya peneliti mau bikin systematic review meta-analisis",
        user_role="user",
    )
    assert "Peneliti Profesional" in prepared["prompt"]


def test_subskill_penelitian_dosen_still_wins_satria():
    prepared = prepare_master_prompt(
        "buatkan proposal satria pembelajaran transformatif",
        user_role="user",
    )
    assert "Penelitian Dosen" in prepared["prompt"]


def test_document_response_parser():
    from app.services.master_agent import _parse_document_response

    raw = (
        "<<<TELEGRAM_REPLY>>>\n"
        "Dokumen berhasil disiapkan.\n"
        "<<<DOCUMENT_CONTENT>>>\n"
        "# Laporan\n\n"
        "## Pendahuluan\n"
        "Isi laporan lengkap yang ditulis cukup panjang agar memenuhi "
        "syarat panjang minimum dokumen yang dapat diterima oleh parser "
        "respons dokumen dari master agent pada sistem ini.\n"
        "<<<END_DOCUMENT>>>"
    )

    reply, document = _parse_document_response(raw)

    assert reply == "Dokumen berhasil disiapkan."
    assert document.startswith("# Laporan")
    assert "Isi laporan lengkap yang ditulis cukup panjang" in document


def test_document_response_parser_rejects_incomplete_output():
    from app.services.master_agent import _parse_document_response

    reply, document = _parse_document_response(
        "Ini hanya jawaban biasa tanpa penanda dokumen."
    )

    assert document is None
    assert "belum dapat diproses" in reply


def test_document_mode_prompt_contains_output_contract():
    prepared = prepare_master_prompt(
        "Buatkan laporan dalam PDF",
        document_mode=True,
    )

    assert "<<<TELEGRAM_REPLY>>>" in prepared["prompt"]
    assert "<<<DOCUMENT_CONTENT>>>" in prepared["prompt"]
    assert "<<<END_DOCUMENT>>>" in prepared["prompt"]
    assert "Jangan mengarang sumber" in prepared["prompt"]


def test_normal_chat_prompt_does_not_enable_document_contract():
    prepared = prepare_master_prompt(
        "Jelaskan apa itu kecerdasan buatan",
        document_mode=False,
    )

    assert "<<<TELEGRAM_REPLY>>>" not in prepared["prompt"]
    assert "<<<DOCUMENT_CONTENT>>>" not in prepared["prompt"]
