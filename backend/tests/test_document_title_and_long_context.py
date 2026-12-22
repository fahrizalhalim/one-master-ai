from app.services.document_context_budget import (
    DEFAULT_DOC_PROMPT_BUDGET,
    fit_document_text_to_budget,
)
from app.services.document_title_helper import (
    extract_title_from_content,
    is_generic_title,
    resolve_document_title,
    safe_filename_base,
)


def test_summary_h1_with_subject_is_used_as_title():
    body = (
        "<!-- template: executive_navy -->\n"
        "# Ringkasan Eksekutif Laporan Kegiatan Program MENTARI-7391\n\n"
        "## Konteks Program\n\nProgram MENTARI-7391 dilaksanakan di Desa Waiheru.\n"
    )
    expected = "Ringkasan Eksekutif Laporan Kegiatan Program MENTARI-7391"
    assert extract_title_from_content(body) == expected
    title = resolve_document_title("dokumen", body, prefer_content=True)
    assert title == expected
    assert "MENTARI_7391" in safe_filename_base(title)


def test_summary_h1_without_subject_still_generic():
    body = (
        "# Ringkasan Eksekutif\n\n"
        "## Konteks Program\n\nProgram MENTARI-7391 dilaksanakan di Desa Waiheru.\n"
    )
    assert extract_title_from_content(body) == "Konteks Program"


def test_is_generic_title_with_subject_vs_bare():
    assert is_generic_title("Ringkasan Eksekutif") is True
    assert is_generic_title("Ringkasan Eksekutif Laporan Kegiatan Program MENTARI-7391") is False
    assert is_generic_title("Ringkasan Eksekutif - Laporan Kegiatan Program SAMUDRA-4826") is False


def test_resolve_title_colon_summary_heading():
    body = (
        "<!-- template: executive_navy -->\n"
        "# Ringkasan Eksekutif: Laporan Kegiatan Program SAMUDRA-4826\n\n"
        "## Latar Belakang dan Ruang Lingkup\n\nIsi.\n"
    )
    title = resolve_document_title("Dokumen", body, prefer_content=True)
    assert "SAMUDRA-4826" in title
    assert safe_filename_base(title) == "Ringkasan_Eksekutif_Laporan_Kegiatan_Program_SAMUDRA_4826"


def test_long_document_keeps_head_tail_and_outline():
    head_marker = "AWAL-UNIK-111"
    tail_marker = "AKHIR-UNIK-999"
    middle_line = "## Bab Tengah 7.3 Anggaran Tahunan"
    body = (
        head_marker + "\n" + ("isi awal. " * 8000)
        + "\n" + middle_line + "\n" + ("isi tengah. " * 12000)
        + "\n" + tail_marker + "\n"
    )
    assert len(body) > DEFAULT_DOC_PROMPT_BUDGET
    out = fit_document_text_to_budget(body, DEFAULT_DOC_PROMPT_BUDGET)
    assert len(out) <= DEFAULT_DOC_PROMPT_BUDGET
    assert head_marker in out
    assert tail_marker in out
    assert "BAGIAN TENGAH DOKUMEN DIPADATKAN OTOMATIS" in out
    assert "Bab Tengah 7.3 Anggaran Tahunan" in out


def test_short_document_unchanged():
    body = "Isi pendek. " * 10
    assert fit_document_text_to_budget(body, 1000) == body
