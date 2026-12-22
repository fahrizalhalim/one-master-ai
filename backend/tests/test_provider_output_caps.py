import threading
from types import SimpleNamespace

from app.services import llm_router
from app.services import master_agent as ma


def _fake_sumopod_chat_client(captured):
    def create(**kwargs):
        captured.append(kwargs)
        response = SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=20, completion_tokens=10),
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content="jawaban"),
                    finish_reason="stop",
                )
            ],
        )
        return SimpleNamespace(headers={}, parse=lambda: response)

    return SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                with_raw_response=SimpleNamespace(create=create)
            )
        )
    )


def _fake_sumopod_responses_client(captured):
    def create(**kwargs):
        captured.append(kwargs)
        response = SimpleNamespace(
            usage=SimpleNamespace(input_tokens=20, output_tokens=10),
            output_text="jawaban",
        )
        return SimpleNamespace(headers={}, parse=lambda: response)

    return SimpleNamespace(
        responses=SimpleNamespace(
            with_raw_response=SimpleNamespace(create=create)
        )
    )


def test_ask_legacy_chat_respects_small_reserved_output(monkeypatch):
    captured = []
    monkeypatch.setattr(
        ma, "client", _fake_sumopod_chat_client(captured)
    )

    result = ma._ask_legacy(
        "--- AWAL DOKUMEN ---\nIsi dokumen.",
        max_output_tokens=200,
    )

    assert len(captured) == 1
    assert captured[0]["max_tokens"] == 200
    assert result["completion_tokens"] == 10


def test_ask_legacy_responses_respects_small_reserved_output(monkeypatch):
    captured = []
    monkeypatch.setattr(
        ma, "client", _fake_sumopod_responses_client(captured)
    )

    result = ma._ask_legacy("Halo", max_output_tokens=150)

    assert len(captured) == 1
    assert captured[0]["max_output_tokens"] == 150
    assert result["text"] == "jawaban"


def test_ask_legacy_keeps_upper_cap(monkeypatch):
    captured = []
    monkeypatch.setattr(
        ma, "client", _fake_sumopod_chat_client(captured)
    )

    ma._ask_legacy("--- AWAL DOKUMEN ---\nIsi.", max_output_tokens=50000)

    assert captured[0]["max_tokens"] == 16000


def test_groq_buffer_respects_small_reserved_output(monkeypatch):
    monkeypatch.setattr(llm_router, "GROQ_API_KEY", "test-key")
    monkeypatch.setattr(llm_router.tracker, "in_cooldown", lambda _p: False)
    monkeypatch.setattr(
        llm_router.tracker, "try_consume", lambda _p, _limit: (True, 1)
    )
    captured = {}

    def fake_stream_chat(
        cli, *, model, messages, kw, prompt, provider, route, cancel_ev
    ):
        captured.update(kw)
        captured["model"] = model
        return "jawaban", 12, 5, model

    monkeypatch.setattr(llm_router, "_stream_chat", fake_stream_chat)

    result = llm_router.ask_groq_buffer(
        "Halo", max_output_tokens=180, cancel_event=threading.Event()
    )

    assert captured["max_completion_tokens"] == 180
    assert result["text"] == "jawaban"
    assert result["completion_tokens"] == 5


def test_groq_buffer_rejects_prompt_exceeding_tpm_capacity(monkeypatch):
    monkeypatch.setattr(llm_router, "GROQ_API_KEY", "test-key")
    monkeypatch.setattr(llm_router, "GROQ_MAX_INPUT_TOKENS", 20000)
    long_prompt = "x" * 100000

    try:
        llm_router.ask_groq_buffer(long_prompt, max_output_tokens=200)
    except llm_router.RouterFallbackError as exc:
        assert exc.reason == "context_too_large"
    else:
        raise AssertionError("prompt terlalu panjang seharusnya ditolak")


def test_master_agent_document_mode_does_not_inflate_reserved_output(monkeypatch):
    captured = {}

    def fake_ask_ai(prompt, **kwargs):
        captured.update(kwargs)
        return {
            "text": (
                "<<<TELEGRAM_REPLY>>>\nBerikut dokumennya.\n"
                "<<<DOCUMENT_CONTENT>>>\n# Judul\n"
                + ("Isi dokumen lengkap yang substantif. " * 8)
                + "\n<<<END_DOCUMENT>>>"
            ),
            "prompt_tokens": 10,
            "completion_tokens": 20,
            "provider": "test",
            "model": "test-model",
            "provider_route": "primary",
        }

    monkeypatch.setattr(ma, "ask_ai", fake_ask_ai)

    res = ma.master_agent(
        "buatkan laporan penelitian",
        document_mode=True,
        max_output_tokens=300,
    )

    assert captured["max_output_tokens"] == 300
    assert res["document_content"]


def test_master_agent_stream_document_mode_does_not_inflate_reserved_output(
    monkeypatch,
):
    captured = {}

    def fake_ask_ai(prompt, **kwargs):
        captured.update(kwargs)
        return {
            "text": "jawaban",
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "provider": "test",
            "model": "test-model",
            "provider_route": "primary",
        }

    monkeypatch.setattr(ma, "ask_ai", fake_ask_ai)

    pieces = list(
        ma.master_agent_stream(
            user_message="buatkan laporan penelitian",
            document_mode=True,
            max_output_tokens=250,
        )
    )

    assert captured["max_output_tokens"] == 250
    assert any(isinstance(p, dict) and p.get("__meta__") for p in pieces)
