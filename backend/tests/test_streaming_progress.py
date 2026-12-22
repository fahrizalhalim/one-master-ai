from types import SimpleNamespace

import pytest

from app.services import llm_router
from app.services import master_agent as ma


def _stream_event(content=None, usage=None):
    return SimpleNamespace(
        choices=(
            [SimpleNamespace(delta=SimpleNamespace(content=content))]
            if content is not None
            else []
        ),
        usage=usage,
    )


class _FakeStream:
    def __init__(self, events):
        self._it = iter(events)
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._it)

    def close(self):
        self.closed = True


def _collect(gen):
    pieces = []
    meta = None
    for item in gen:
        if isinstance(item, dict) and item.get("__meta__"):
            meta = item
        else:
            pieces.append(item)
    return pieces, meta


def test_iter_sumopod_chat_stream_yields_chunks_then_usage_meta(monkeypatch):
    captured = {}
    events = [
        _stream_event("Halo "),
        _stream_event("dunia"),
        _stream_event(usage=SimpleNamespace(prompt_tokens=21, completion_tokens=7)),
    ]

    def create(**kwargs):
        captured.update(kwargs)
        return _FakeStream(events)

    monkeypatch.setattr(
        ma,
        "client",
        SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=create)
            )
        ),
    )

    pieces, meta = _collect(
        ma.iter_sumopod_chat_stream("Tulis jawaban panjang", max_output_tokens=700)
    )

    assert pieces == ["Halo ", "dunia"]
    assert captured["stream"] is True
    assert captured["max_tokens"] == 700
    assert meta["answer"] == "Halo dunia"
    assert meta["prompt_tokens"] == 21
    assert meta["completion_tokens"] == 7
    assert meta["provider"] == "aisumopod"


def test_iter_sumopod_chat_stream_estimates_missing_usage_with_tiktoken(
    monkeypatch,
):
    from app.services.token_counter import estimate_tokens

    events = [_stream_event("Halo "), _stream_event("dunia")]

    monkeypatch.setattr(
        ma,
        "client",
        SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **kwargs: _FakeStream(events)
                )
            )
        ),
    )

    pieces, meta = _collect(
        ma.iter_sumopod_chat_stream(
            "Tulis jawaban panjang", max_output_tokens=700
        )
    )

    assert pieces == ["Halo ", "dunia"]
    assert meta["prompt_tokens"] == max(
        1, estimate_tokens("Tulis jawaban panjang")
    )
    assert meta["completion_tokens"] == max(1, estimate_tokens("Halo dunia"))


def test_master_agent_stream_sumopod_path_yields_progressively(monkeypatch):
    monkeypatch.setattr(llm_router, "sumopod_in_cooldown", lambda: False)

    def fake_sumopod_stream(prompt, **kwargs):
        yield "Bagian pertama "
        yield "bagian kedua"
        yield {
            "__meta__": True,
            "answer": "Bagian pertama bagian kedua",
            "prompt_tokens": 30,
            "completion_tokens": 12,
            "provider": "aisumopod",
            "model": "model-uji",
            "provider_route": "primary",
        }

    monkeypatch.setattr(ma, "iter_sumopod_chat_stream", fake_sumopod_stream)
    monkeypatch.setattr(
        ma,
        "ask_ai",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("jalur stream tidak boleh jatuh ke ask_ai buffered")
        ),
    )

    pieces, meta = _collect(
        ma.master_agent_stream(
            "buat laporan penelitian singkat",
            max_output_tokens=500,
        )
    )

    assert pieces == ["Bagian pertama ", "bagian kedua"]
    assert meta["answer"] == "Bagian pertama bagian kedua"
    assert meta["provider"] == "aisumopod"
    assert meta["model"] == "model-uji"


def test_master_agent_stream_fast_path_yields_progressively(monkeypatch):
    def fake_fast_stream(prompt, **kwargs):
        yield "Cepat "
        yield "sekali"
        yield {
            "__meta__": True,
            "prompt_tokens": 10,
            "completion_tokens": 4,
            "model": "model-cepat",
            "provider_route": "fast",
        }

    monkeypatch.setattr(llm_router, "iter_openrouter_fast", fake_fast_stream)
    monkeypatch.setattr(
        ma,
        "ask_ai",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("jalur cepat tidak boleh jatuh ke ask_ai")
        ),
    )

    pieces, meta = _collect(ma.master_agent_stream("Halo", max_output_tokens=200))

    assert pieces == ["Cepat ", "sekali"]
    assert meta["answer"] == "Cepat sekali"
    assert meta["provider"] == "openrouter"
    assert meta["provider_route"] == "fast"


def test_iter_openrouter_fast_retries_next_model_when_stream_empty(monkeypatch):
    calls = []
    seen_kwargs = []
    cooldowns = {}
    streams = [
        _FakeStream(
            [_stream_event(usage=SimpleNamespace(prompt_tokens=10, completion_tokens=1024))]
        ),
        _FakeStream(
            [
                _stream_event("Jawaban"),
                _stream_event(usage=SimpleNamespace(prompt_tokens=8, completion_tokens=2)),
            ]
        ),
    ]

    def create(**kwargs):
        calls.append(kwargs["model"])
        seen_kwargs.append(kwargs)
        return streams.pop(0)

    monkeypatch.setattr(
        llm_router,
        "or_client",
        SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        ),
    )
    monkeypatch.setattr(llm_router, "OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(
        llm_router, "_OR_FAST_MODELS", ("model-kosong", "model-isi")
    )
    monkeypatch.setattr(llm_router.tracker, "in_cooldown", lambda _p: False)
    monkeypatch.setattr(
        llm_router.tracker,
        "set_cooldown",
        lambda p, sec: cooldowns.setdefault(p, sec),
    )
    monkeypatch.setattr(
        llm_router.tracker, "try_consume", lambda *_a, **_k: (True, 0)
    )

    pieces, meta = _collect(
        llm_router.iter_openrouter_fast("Halo", max_output_tokens=100)
    )

    assert pieces == ["Jawaban"]
    assert meta["model"] == "model-isi"
    assert calls == ["model-kosong", "model-isi"]
    assert cooldowns["or:model-kosong"] == 30
    assert seen_kwargs[0]["extra_body"] == {"reasoning": {"enabled": False}}


def test_iter_openrouter_fast_estimates_missing_usage_with_tiktoken(monkeypatch):
    from app.services.token_counter import estimate_tokens

    monkeypatch.setattr(
        llm_router,
        "or_client",
        SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **kwargs: _FakeStream([_stream_event("Jawaban")])
                )
            )
        ),
    )
    monkeypatch.setattr(llm_router, "OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(llm_router, "_OR_FAST_MODELS", ("model-uji",))
    monkeypatch.setattr(llm_router.tracker, "in_cooldown", lambda _p: False)
    monkeypatch.setattr(llm_router.tracker, "set_cooldown", lambda _p, _sec: None)
    monkeypatch.setattr(
        llm_router.tracker, "try_consume", lambda *_a, **_k: (True, 0)
    )

    pieces, meta = _collect(
        llm_router.iter_openrouter_fast("Halo", max_output_tokens=100)
    )

    assert pieces == ["Jawaban"]
    assert meta["prompt_tokens"] == max(1, estimate_tokens("Halo"))
    assert meta["completion_tokens"] == max(1, estimate_tokens("Jawaban"))


def test_iter_openrouter_primary_rejects_empty_stream(monkeypatch):
    def create(**_kwargs):
        return _FakeStream(
            [_stream_event(usage=SimpleNamespace(prompt_tokens=5, completion_tokens=1024))]
        )

    monkeypatch.setattr(
        llm_router,
        "or_client",
        SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        ),
    )
    monkeypatch.setattr(llm_router, "OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(llm_router.tracker, "in_cooldown", lambda _p: False)
    monkeypatch.setattr(llm_router.tracker, "set_cooldown", lambda _p, _sec: None)
    monkeypatch.setattr(
        llm_router.tracker, "try_consume", lambda *_a, **_k: (True, 0)
    )

    with pytest.raises(llm_router.RouterFallbackError) as exc:
        _collect(llm_router.iter_openrouter_primary("Halo", max_output_tokens=100))

    assert exc.value.reason == "empty_answer"


def test_master_agent_stream_fast_empty_falls_back_to_primary(monkeypatch):
    monkeypatch.setattr(llm_router, "sumopod_in_cooldown", lambda: False)

    def fake_fast_stream(prompt, **kwargs):
        raise llm_router.RouterFallbackError("kosong", "empty_answer")
        yield  # pragma: no cover

    def fake_primary_stream(prompt, **kwargs):
        yield "Cadangan "
        yield "utama"
        yield {
            "__meta__": True,
            "prompt_tokens": 9,
            "completion_tokens": 3,
            "model": "model-utama",
            "provider_route": "primary",
        }

    monkeypatch.setattr(llm_router, "iter_openrouter_fast", fake_fast_stream)
    monkeypatch.setattr(
        llm_router, "iter_openrouter_primary", fake_primary_stream
    )

    pieces, meta = _collect(ma.master_agent_stream("Halo", max_output_tokens=200))

    assert pieces == ["Cadangan ", "utama"]
    assert meta["answer"] == "Cadangan utama"
    assert meta["provider_route"] == "primary"


def test_ask_openrouter_fast_without_cancel_event_streams_successfully(monkeypatch):
    monkeypatch.setattr(
        llm_router,
        "or_client",
        SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **kwargs: _FakeStream(
                        [
                            _stream_event("Jawaban"),
                            _stream_event(
                                usage=SimpleNamespace(
                                    prompt_tokens=12, completion_tokens=3
                                )
                            ),
                        ]
                    )
                )
            )
        ),
    )
    monkeypatch.setattr(llm_router, "OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(llm_router, "_OR_FAST_MODELS", ("model-cepat",))
    monkeypatch.setattr(llm_router.tracker, "in_cooldown", lambda _p: False)
    monkeypatch.setattr(llm_router.tracker, "set_cooldown", lambda _p, _sec: None)
    monkeypatch.setattr(
        llm_router.tracker, "try_consume", lambda *_a, **_k: (True, 0)
    )

    result = llm_router.ask_openrouter_fast(
        "Halo", max_output_tokens=100, cancel_event=None
    )

    assert result["text"] == "Jawaban"
    assert result["provider_route"] == "fast"
    assert (result["prompt_tokens"], result["completion_tokens"]) == (12, 3)
