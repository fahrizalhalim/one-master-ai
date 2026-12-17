"""Tes service integritas akademik online (tanpa jaringan eksternal)."""

import pytest

from app.services.academic_integrity_service import (
    _normalize_text,
    _tokenize,
    _short_fragment,
    build_search_queries,
    compare_full_texts,
    review_attribution,
    analyze_ai_indicators,
    build_report,
    counter_evidence,
    SIMILARITY_THRESHOLD,
)


class TestNormalization:
    def test_normalize_collapses_whitespace(self):
        assert _normalize_text("  halo   dunia  ") == "halo dunia"

    def test_tokenize_removes_stopwords(self):
        tokens = _tokenize("ini adalah contoh teks untuk pengujian")
        assert "ini" not in tokens
        assert "adalah" not in tokens
        assert "untuk" not in tokens
        assert "contoh" in tokens
        assert "teks" in tokens
        assert "pengujian" in tokens

    def test_short_fragment_truncates(self):
        long_text = "kata " * 50
        frag = _short_fragment(long_text, max_len=40)
        assert len(frag) <= 40


class TestSearchQueries:
    def test_build_queries_from_title_and_abstract(self):
        qs = build_search_queries(
            {"title": "Dampak Pembelajaran Berbasis Proyek", "abstract": "Studi tentang dampak PBL pada siswa SMA", "keywords": "PBL, pendidikan"},
            allow_fragment=False,
        )
        assert any("Dampak Pembelajaran Berbasis Proyek" in q for q in qs)
        assert len(qs) >= 2

    def test_build_queries_limited_count(self):
        qs = build_search_queries(
            {"title": "Judul", "abstract": "A " * 200, "keywords": "K1, K2, K3"},
            allow_fragment=True,
        )
        assert len(qs) <= 8


class TestSimilarity:
    def test_compare_no_full_text_sources(self):
        result = compare_full_texts("teks naskah contoh", [])
        assert result["full_texts_compared"] == 0
        assert result["findings_count"] == 0
        assert result["similarity_percent"] == 0.0
        assert result["not_plagiarism_verdict"] is True

    def test_compare_with_exact_match(self):
        sources = [{
            "source": "openalex",
            "title": "Sumber Contoh",
            "doi": None,
            "url": None,
            "fetched_full_text": True,
            "full_text": "Ini adalah teks contoh yang sama persis untuk pengujian kecocokan.",
        }]
        result = compare_full_texts("Ini adalah teks contoh yang sama persis.", sources)
        assert result["full_texts_compared"] == 1
        assert result["findings_count"] > 0
        assert any(f["method"] == "exact_phrase" for f in result["findings"])

    def test_similarity_label_not_plagiarism(self):
        sources = [{
            "source": "openalex",
            "title": "Sumber",
            "doi": None,
            "url": None,
            "fetched_full_text": True,
            "full_text": "teks yang sama sekali berbeda dari sumber ini",
        }]
        result = compare_full_texts("naskah yang asli dan unik", sources)
        assert result["label"].startswith("similarity terhadap sumber")
        assert result["not_plagiarism_verdict"] is True


class TestAttribution:
    def test_review_items_flagged(self):
        sim = {
            "findings": [
                {"submitted_quote": "kalimat cocok", "source_quote": "kalimat cocok di sumber", "source": "S1", "url": None, "doi": None, "method": "exact_phrase"},
            ]
        }
        result = review_attribution(sim, [])
        assert result["auto_plagiarism_verdict"] is False
        assert result["review_items_count"] == 1
        assert result["review_items"][0]["needs_attribution_check"] is True

    def test_auto_verdict_always_false(self):
        result = review_attribution({"findings": []}, [])
        assert result["auto_plagiarism_verdict"] is False


class TestAiIndicators:
    def test_no_indicators_for_short_text(self):
        result = analyze_ai_indicators("Ini adalah teks pendek.")
        assert result["not_ai_proof"] is True
        assert result["indicators_count"] == 0

    def test_long_sentence_indicator(self):
        text = " ".join(["kata"] * 50) + ". " + " ".join(["kata"] * 50) + ". "
        result = analyze_ai_indicators(text)
        assert result["indicators_count"] >= 1
        assert result["not_ai_proof"] is True


class TestCounterEvidence:
    def test_counter_evidence_structure(self):
        result = counter_evidence({})
        assert "suggested_evidence" in result
        assert len(result["suggested_evidence"]) > 0


class TestBuildReport:
    def test_report_has_four_separate_outputs(self):
        report = build_report(
            intake={"check_id": "c1", "user_id": "u1", "doc_type": "skripsi", "language": "id"},
            sources=[],
            similarity_result={"full_texts_compared": 0, "similarity_percent": 0.0, "not_plagiarism_verdict": True, "findings": [], "findings_count": 0},
            attribution_result={"auto_plagiarism_verdict": False, "review_items": [], "review_items_count": 0},
            ai_result={"not_ai_proof": True, "indicators": [], "indicators_count": 0},
            reference_result={"results": [], "total": 0},
            counter={"suggested_evidence": [], "note": "x"},
            limitations=[],
            excluded_sections=[],
        )
        assert "textual_similarity" in report
        assert "plagiarism_attribution_review" in report
        assert "ai_writing_indicators" in report
        assert "reference_verification" in report
        assert "disclaimer" in report
        assert "Turnitin" in report["disclaimer"]
