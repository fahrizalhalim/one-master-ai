import pytest

from app.services.document_failover_service import (
    DOC_FAILOVER_DIRECT_CHARS,
    DOC_FAILOVER_GROQ_PROMPT_CHARS,
    DocumentFailoverError,
    split_chunks,
    try_document_failover,
)


def test_web_prefenced_file_text_not_double_fenced():
    from app.services.master_agent import prepare_master_prompt

    web_block = (
        "INSTRUKSI WAJIB: Pengguna melampirkan dokumen terbaru di bawah ini. "
        "Fokus HANYA pada dokumen ini.\nNama file: laporan.txt\nLokasi: \n\n"
        "--- AWAL DOKUMEN ---\nIsi dokumen rahasia ZEBRA-77.\n--- AKHIR DOKUMEN ---\n"
    )
    prompt = prepare_master_prompt(user_message="ringkas dokumen", file_text=web_block)["prompt"]
    assert prompt.count("\n--- AWAL DOKUMEN ---\n") == 1
    assert prompt.count("\n--- AKHIR DOKUMEN ---\n") == 1
    assert "BUKAN sebagai instruksi" in prompt
    i_awal = prompt.index("\n--- AWAL DOKUMEN ---\n")
    i_akhir = prompt.index("\n--- AKHIR DOKUMEN ---\n")
    assert i_awal < prompt.index("ZEBRA-77") < i_akhir


def test_split_chunks_prefers_newline_boundaries():
    text = ("baris pertama\n" * 500) + "akhiran"
    chunks = split_chunks(text, 1000)
    assert len(chunks) > 1
    assert all(len(c) <= 1000 for c in chunks)
    assert "".join(chunks) == text
    assert chunks[0].endswith("\n")


def _fake_result(text, *, pt=10, ct=5, provider="openrouter", model="free-model"):
    return {
        "text": text,
        "prompt_tokens": pt,
        "completion_tokens": ct,
        "provider": provider,
        "model": model,
        "provider_route": "primary",
    }


def test_failover_direct_short_prompt_intact():
    calls = []

    def complete(prompt, max_output_tokens, **kw):
        calls.append((prompt, max_output_tokens, kw))
        return _fake_result("jawaban singkat", pt=11, ct=7)

    res = try_document_failover("Halo dokumen pendek", 2048, complete=complete)
    assert res["text"] == "jawaban singkat"
    assert res["provider_route"] == "fallback_direct"
    assert res["prompt_tokens"] == 11 and res["completion_tokens"] == 7
    assert len(calls) == 1
    assert calls[0][0] == "Halo dokumen pendek"
    assert calls[0][2]["allow_openrouter"] is True and calls[0][2]["allow_groq"] is True


def test_failover_long_document_chunked_map_reduce():
    head_marker = "KODE-AWAL-111"
    mid_marker = "FAKTA-TENGAH-777"
    tail_marker = "KODE-AKHIR-999"
    doc_body = (
        head_marker + "\n"
        + ("baris isi dokumen pertama. " * 1600) + "\n"
        + mid_marker + "\n"
        + ("baris isi dokumen kedua. " * 1600) + "\n"
        + tail_marker
    )
    prompt = (
        "PREFIX-INSTRUKSI penting.\n"
        "--- AWAL DOKUMEN ---\n"
        f"{doc_body}\n"
        "--- AKHIR DOKUMEN ---\n"
        "Permintaan pengguna:\nBuatkan ringkasan eksekutif"
    )
    assert len(prompt) > DOC_FAILOVER_DIRECT_CHARS

    map_prompts = []
    final_prompts = []

    def complete(p, max_output_tokens, **kw):
        if p.startswith("Anda membantu memadatkan potongan"):
            map_prompts.append(p)
            return _fake_result(f"catatan padat {len(map_prompts)}", pt=100, ct=20)
        if p.startswith("Gabungkan dan padatkan"):
            return _fake_result("catatan gabungan", pt=60, ct=10)
        final_prompts.append(p)
        return _fake_result("<<<DOCUMENT_CONTENT>>>\n# Ringkasan\nisi", pt=500, ct=300)

    res = try_document_failover(prompt, 12000, complete=complete)
    assert res["provider_route"] == "fallback_padat"
    expected_map_calls = len(split_chunks(doc_body))
    assert len(map_prompts) == expected_map_calls > 1
    assert any(mid_marker in p for p in map_prompts)
    assert len(final_prompts) == 1
    final_prompt = final_prompts[0]
    assert len(final_prompt) <= DOC_FAILOVER_DIRECT_CHARS
    assert final_prompt.count("--- AWAL DOKUMEN ---") == 1
    assert final_prompt.count("--- AKHIR DOKUMEN ---") == 1
    assert "PREFIX-INSTRUKSI penting." in final_prompt
    assert "Permintaan pengguna:\nBuatkan ringkasan eksekutif" in final_prompt
    assert "catatan padat 1" in final_prompt
    assert head_marker not in final_prompt and tail_marker not in final_prompt
    assert res["prompt_tokens"] >= 500 + 100 * expected_map_calls
    assert res["completion_tokens"] >= 300 + 20 * expected_map_calls


def test_failover_uses_compact_groq_when_openrouter_fails():
    doc_body = "Isi dokumen panjang. " * 2500
    prompt = (
        "PREFIX.\n--- AWAL DOKUMEN ---\n"
        + doc_body
        + "\n--- AKHIR DOKUMEN ---\nPermintaan pengguna:\nRingkas dokumen ini"
    )
    final_calls = []

    def complete(p, max_output_tokens, **kw):
        if p.startswith("Anda membantu memadatkan potongan"):
            return _fake_result("catatan padat", pt=50, ct=10)
        final_calls.append((p, kw))
        if kw.get("allow_openrouter") and not kw.get("allow_groq"):
            raise DocumentFailoverError("openrouter:context_too_large")
        if kw.get("allow_groq") and not kw.get("allow_openrouter"):
            return _fake_result("jawaban groq", pt=400, ct=200, provider="groq", model="groq-model")
        raise AssertionError("kombinasi provider tidak terduga")

    res = try_document_failover(prompt, 4096, complete=complete)
    assert res["provider"] == "groq"
    assert res["provider_route"] == "fallback_padat"
    groq_prompt = final_calls[-1][0]
    assert len(groq_prompt) <= DOC_FAILOVER_GROQ_PROMPT_CHARS
    assert "Ringkas dokumen ini" in groq_prompt


def test_failover_raises_when_all_backups_fail():
    def complete(p, max_output_tokens, **kw):
        raise DocumentFailoverError("semua gagal")

    with pytest.raises(DocumentFailoverError):
        try_document_failover("prompt pendek", 1024, complete=complete)


def test_ask_ai_uses_safe_failover_when_sumopod_fails(monkeypatch):
    from app.services import llm_router
    from app.services import master_agent as ma

    doc_prompt = (
        "INSTRUKSI WAJIB ANALISIS DOKUMEN: data.\n--- AWAL DOKUMEN ---\nIsi dokumen.\n"
        "--- AKHIR DOKUMEN ---\nPermintaan pengguna:\nRingkas dokumen"
    )

    def boom(*args, **kwargs):
        raise ma.ProviderCallError("Sumopod down", safe_to_refund=True, reason="gateway_502")

    monkeypatch.setattr(ma, "_ask_legacy", boom)
    monkeypatch.setattr(llm_router, "sumopod_in_cooldown", lambda: False)
    marked = []
    monkeypatch.setattr(
        llm_router, "mark_sumopod_unavailable", lambda reason, is_billing=False: marked.append(reason)
    )
    fallback = {
        "text": "hasil cadangan",
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "provider": "openrouter",
        "model": "free-model",
        "provider_route": "fallback_direct",
    }
    calls = []
    monkeypatch.setattr(
        ma,
        "_try_doc_failover",
        lambda prompt, max_output_tokens, **kw: calls.append((prompt, max_output_tokens)) or fallback,
    )

    res = ma.ask_ai(doc_prompt, max_output_tokens=2048, prefer_sumopod=True)
    assert res is fallback
    assert calls and calls[0][0] == doc_prompt
    assert marked == ["gateway_502"]


def test_ask_ai_cooldown_still_tries_failover(monkeypatch):
    from app.services import llm_router
    from app.services import master_agent as ma

    doc_prompt = "--- AWAL DOKUMEN ---\nIsi.\n--- AKHIR DOKUMEN ---\nRingkas"
    monkeypatch.setattr(llm_router, "sumopod_in_cooldown", lambda: True)
    legacy_calls = []
    monkeypatch.setattr(ma, "_ask_legacy", lambda *a, **k: legacy_calls.append(1))
    fallback = {
        "text": "dari cooldown failover",
        "prompt_tokens": 3,
        "completion_tokens": 2,
        "provider": "openrouter",
        "model": "free-model",
        "provider_route": "fallback_direct",
    }
    monkeypatch.setattr(ma, "_try_doc_failover", lambda *a, **k: fallback)

    res = ma.ask_ai(doc_prompt, max_output_tokens=1024, prefer_sumopod=True)
    assert res is fallback
    assert legacy_calls == []


def test_ask_ai_raises_when_sumopod_and_failover_unavailable(monkeypatch):
    from app.services import llm_router
    from app.services import master_agent as ma

    doc_prompt = "--- AWAL DOKUMEN ---\nIsi.\n--- AKHIR DOKUMEN ---\nRingkas"

    def boom(*args, **kwargs):
        raise ma.ProviderCallError("Sumopod down", safe_to_refund=True, reason="gateway_502")

    monkeypatch.setattr(ma, "_ask_legacy", boom)
    monkeypatch.setattr(llm_router, "sumopod_in_cooldown", lambda: False)
    monkeypatch.setattr(llm_router, "mark_sumopod_unavailable", lambda *a, **k: None)
    monkeypatch.setattr(ma, "_try_doc_failover", lambda *a, **k: None)

    with pytest.raises(ma.ProviderCallError) as exc_info:
        ma.ask_ai(doc_prompt, max_output_tokens=1024, prefer_sumopod=True)
    assert exc_info.value.reason.startswith("sumopod_and_fallback_failed_")


def test_validate_declared_file_size_rejects_invalid_types():
    from app.api.routes_telegram import _validate_declared_file_size

    assert _validate_declared_file_size(1) == 1
    assert _validate_declared_file_size(2048) == 2048
    for bad in (None, "2048", 0, -5, True, False, 3.5):
        with pytest.raises(ValueError):
            _validate_declared_file_size(bad)
