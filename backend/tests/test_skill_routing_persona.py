"""Tes routing skill persona mahasiswa/dosen/ASN pasca-perbaikan P0-P3."""

import pytest

from app.services.academic_skill_router import (
    format_available_skills_text,
    match_academic_skills,
)
from app.services.master_agent import load_skill_instruction
from app.skills.skill_router import GENERAL, route_skill


def _ins(skill, msg, profession="umum"):
    return load_skill_instruction(skill, msg, profession=profession)


def test_karier_beasiswa_route_has_content():
    for msg in (
        "tips beasiswa LPDP untuk S2",
        "buatkan curriculum vitae fresh graduate",
        "latihan soal CPNS TWK TIU TKP",
        "simulasi wawancara kerja posisi staf administrasi",
    ):
        skill = route_skill(msg)
        assert skill == "karier_beasiswa", (msg, skill)
        assert len(_ins(skill, msg)) > 1000


def test_manajemen_proyek_route_has_content():
    msg = "susun WBS dan kurva S proyek pembangunan gedung"
    skill = route_skill(msg)
    assert skill == "manajemen_proyek_risiko"
    assert len(_ins(skill, msg)) > 1000


def test_asn_employee_topics_route_to_asn():
    for msg in (
        "bagaimana cara membuat SKP kinerja tahun ini?",
        "berapa hari cuti melahirkan PNS?",
        "syarat kenaikan pangkat dari III/a ke III/b apa?",
        "perpanjangan kontrak dan perjanjian kerja PPPK bagaimana?",
    ):
        skill = route_skill(msg, profession="asn")
        assert skill == "asn", (msg, skill)
        assert "ASN" in _ins(skill, msg, profession="asn")


def test_telaahan_staf_routes_to_asn_not_notulen():
    msg = "susun telaahan staf untuk pimpinan terkait mutasi"
    skill = route_skill(msg, profession="asn")
    assert skill == "asn"
    assert "Telaahan Staf" in _ins(skill, msg, profession="asn")


def test_home_skill_fallback_when_no_keywords():
    assert route_skill("bantu memahami materi jaringan komputer", profession="mahasiswa") == "academic"
    assert route_skill("tolong jelaskan topik ini pelan-pelan", profession="dosen") == "academic"
    assert route_skill("halo apa kabar", profession="umum") == GENERAL


def test_skripsi_review_intent_not_swallowed_by_generic():
    skill = route_skill("periksa proposal skripsi saya")
    assert skill == "academic"
    ins = _ins(skill, "periksa proposal skripsi saya")
    assert "Reviewer Proposal" in ins


def test_jadwal_ujian_skripsi_routes_to_government_schedule():
    msg = "susun jadwal ujian skripsi dan pengawasnya"
    skill = route_skill(msg)
    assert skill == "government"
    assert "Jadwal" in _ins(skill, msg)


def test_apbdes_routes_to_desa_file():
    msg = "buatkan APBDes desa dan rencana Siskeudes"
    skill = route_skill(msg)
    assert skill == "government"
    assert "APBDes" in _ins(skill, msg)


def test_rps_request_loads_expanded_rps_or_dosen_not_stub():
    skill = route_skill("buatkan RPS OBE mata kuliah basis data", profession="dosen")
    assert skill == "academic"
    ins = _ins(skill, "buatkan RPS OBE mata kuliah basis data", profession="dosen")
    assert len(ins) > 2000


def test_tri_dharma_suppressed_for_daily_teaching_only():
    files = match_academic_skills("buatkan RPS OBE dan rubrik penilaian mata kuliah")
    assert "tri-dharma-perguruan-tinggi.md" not in files
    files_career = match_academic_skills("cek BKD SISTER dan angka kredit untuk kenaikan lektor")
    assert "tri-dharma-perguruan-tinggi.md" in files_career


def test_asosiasi_skill_file_exists_and_loads():
    files = match_academic_skills("asosiasi kontraktor: verifikasi KTA dan pra-SBU anggota")
    assert "asosiasi-jasa-konstruksi.md" in files


def test_catalog_includes_layer1_highlights():
    text = format_available_skills_text()
    for title in ("Karier, Beasiswa", "ASN & Pemerintahan", "Surat-Menyurat", "Akreditasi"):
        assert title in text
    html_text = format_available_skills_text(is_html=True)
    assert "SKILL OTOMATIS LAINNYA" in html_text


# --- surat-menyurat dinas ASN: jenis naskah lengkap ---

@pytest.mark.parametrize(
    "msg,needle",
    [
        ("buatkan SPPD perjalanan dinas ke Jakarta", "SPPD"),
        ("siapkan memori serah terima jabatan camat", "Memori jabatan"),
        ("buatkan lembar disposisi pimpinan untuk berkas ini", "disposisi"),
        ("nomor naskah dinas formatnya bagaimana?", "Nomor naskah"),
        ("apa arti klasifikasi surat rahasia terbatas?", "Rahasia Terbatas"),
        ("bagaimana tanda tangan elektronik tersertifikasi BSrE?", "SRIKANDI"),
        ("cara pakai SRIKANDI untuk surat masuk", "SRIKANDI"),
        ("susun surat perintah apel pagi", "Surat perintah"),
    ],
)
def test_dinas_document_types_route_to_surat_menyurat(msg, needle):
    skill = route_skill(msg, profession="asn")
    assert skill == "surat_menyurat", (msg, skill)
    ins = _ins(skill, msg, profession="asn")
    assert needle.lower() in ins.lower()
    assert len(ins) > 6000
