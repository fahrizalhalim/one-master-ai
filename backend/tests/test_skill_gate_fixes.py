"""Perbaikan poin-6 audit skill (sisa yang belum ter-cover commit sebelumnya):

1. Gate pembimbing di skill_router._review_intent: kata "pembimbing" tidak
   tertangkap pola bimbing\\w* (bukan kata berawalan bimbing), sehingga
   pertanyaan dosen pembimbing jatuh ke file generik skripsi_tesis_disertasi.
2. Katalog /skill teks biasa: blok highlight lapis-1 berada DI DALAM loop
   registry sehingga terulang sebanyak jumlah skill spesialis (6x).
"""
from app.services.academic_skill_router import format_available_skills_text
from app.services.master_agent import load_skill_instruction
from app.skills.skill_router import route_skill


def test_pembimbing_routes_to_academic():
    assert route_skill("sebagai pembimbing bagaimana menilai bab 3?", "Dosen") == "academic"


def test_pembimbing_loads_bimbingan_subskill():
    body = load_skill_instruction(
        "academic", "sebagai pembimbing bagaimana menilai bab 3?", "Dosen"
    )
    assert "Bimbingan Skripsi" in body[:200]


def test_non_review_skripsi_intent_unchanged():
    # Tanpa niat review/bimbingan, file generik tetap yang menangani.
    assert route_skill("buatkan matriks penelitian skripsi", "Mahasiswa") == "skripsi_tesis_disertasi"
    assert route_skill("periksa proposal skripsi saya", "Mahasiswa") == "academic"


def test_catalog_plain_highlights_once():
    text = format_available_skills_text(False)
    assert text.count("SKILL OTOMATIS LAINNYA") == 1
    assert "Karier, Beasiswa" in text
    assert "ASN & Pemerintahan" in text


def test_catalog_html_highlights_once():
    text = format_available_skills_text(True)
    assert text.count("SKILL OTOMATIS LAINNYA") == 1
