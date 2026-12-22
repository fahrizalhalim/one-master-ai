from datetime import date, datetime, time, timedelta, timezone
import threading
from openai import OpenAI
from app.core.config import (
    DATABASE_URL, OPENAI_MODEL,
    GROQ_API_KEY, GROQ_BASE_URL, GROQ_DEFAULT_MODEL,
    GROQ_DAILY_LIMIT, GROQ_MAX_INPUT_TOKENS,
    OPENROUTER_API_KEY, OPENROUTER_BASE_URL, OPENROUTER_MODEL,
    OPENROUTER_VISION_MODEL, OPENROUTER_DAILY_LIMIT,
    OPENROUTER_SITE_URL, OPENROUTER_APP_NAME,
)
from app.services.token_counter import estimate_tokens

try:
    import psycopg
except ImportError:
    psycopg = None  # type: ignore[assignment]


class RouterFallbackError(RuntimeError):
    def __init__(self, message: str, reason: str):
        super().__init__(message)
        self.reason = reason


class RouterCancelledError(RuntimeError):
    def __init__(self, pt: int, ct: int, provider: str, model: str, route: str = "primary"):
        super().__init__("cancelled_by_user")
        self.prompt_tokens, self.completion_tokens = max(0, int(pt)), max(0, int(ct))
        self.provider, self.model, self.provider_route = provider, model, route


def _stream_chat(cli, *, model: str, messages: list, kw: dict, prompt: str, provider: str, route: str, cancel_ev) -> tuple[str, int, int, str]:
    est_pt = max(1, estimate_tokens(prompt))
    chunks, pt_act, ct_act, used_m = [], None, None, model
    stream = cli.chat.completions.create(model=model, messages=messages, stream=True, stream_options={"include_usage": True}, **kw)
    try:
        for ev in stream:
            if getattr(ev, "model", None): used_m = ev.model
            u = getattr(ev, "usage", None) or getattr(getattr(ev, "x_groq", None), "usage", None)
            if u is not None:
                pv, cv = getattr(u, "prompt_tokens", None), getattr(u, "completion_tokens", None)
                if isinstance(pv, int) and pv >= 0: pt_act = pv
                if isinstance(cv, int) and cv >= 0: ct_act = cv
            ch = getattr(ev, "choices", None)
            if ch:
                pc = getattr(getattr(ch[0], "delta", None), "content", None)
                if pc: chunks.append(pc)
            if cancel_ev is not None and cancel_ev.is_set():
                try: stream.close()
                except Exception: pass
                part = "".join(chunks)
                raise RouterCancelledError(pt_act if pt_act is not None else est_pt, ct_act if ct_act is not None else estimate_tokens(part), provider, used_m, route)
    except RouterCancelledError:
        raise
    except Exception as exc:
        if cancel_ev is not None and cancel_ev.is_set():
            part = "".join(chunks)
            raise RouterCancelledError(pt_act if pt_act is not None else est_pt, ct_act if ct_act is not None else estimate_tokens(part), provider, used_m, route) from exc
        raise
    ans = "".join(chunks).strip()
    pt = pt_act if pt_act else est_pt
    ct = ct_act if ct_act else max(1, estimate_tokens(ans))
    return ans, pt, ct, used_m


def _check_free_model(name: str) -> str:
    m = (name or "").strip() or "openrouter/free"
    if m != "openrouter/free" and not m.endswith(":free"):
        raise ValueError(f"Model OpenRouter wajib gratis (:free), bukan '{m}'")
    return m


OR_MODEL = _check_free_model(OPENROUTER_MODEL)
OR_VISION_MODEL = _check_free_model(OPENROUTER_VISION_MODEL)

or_client = OpenAI(
    api_key=OPENROUTER_API_KEY or "not-set",
    base_url=OPENROUTER_BASE_URL,
    default_headers={"HTTP-Referer": OPENROUTER_SITE_URL, "X-Title": OPENROUTER_APP_NAME},
    timeout=15.0,
    max_retries=0,
)

gr_client = OpenAI(
    api_key=GROQ_API_KEY or "not-set",
    base_url=GROQ_BASE_URL,
    timeout=20.0,
    max_retries=0,
)


def _next_utc_midnight() -> datetime:
    tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).date()
    return datetime.combine(tomorrow, time.min, tzinfo=timezone.utc)


def _is_daily_err(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(k in msg for k in ("free-models-per-day", "per-day", "daily", "tpd", "insufficient credits", "negative balance"))


class _QuotaTracker:
    def __init__(self) -> None:
        self._dsn = (DATABASE_URL or "").replace("postgresql+psycopg://", "postgresql://").replace("postgres://", "postgresql://")
        self._lock = threading.Lock()
        self._ready = False
        self._counts: dict[tuple[date, str], int] = {}
        self._blocked: dict[tuple[date, str], datetime] = {}
        self._cooldown: dict[str, datetime] = {}

    def in_cooldown(self, p: str) -> bool:
        with self._lock:
            u = self._cooldown.get(p)
            return bool(u and datetime.now(timezone.utc) < u)

    def set_cooldown(self, p: str, sec: int) -> None:
        with self._lock:
            self._cooldown[p] = datetime.now(timezone.utc) + timedelta(seconds=sec)

    def clear_cooldown(self, p: str | None = None) -> None:
        with self._lock:
            if p:
                self._cooldown.pop(p, None)
            else:
                self._cooldown.clear()

    def _conn(self):
        if not psycopg or not self._dsn:
            return None
        c = psycopg.connect(self._dsn, connect_timeout=3)
        if not self._ready:
            with c.cursor() as cur:
                cur.execute("CREATE TABLE IF NOT EXISTS llm_daily_quota (utc_date DATE NOT NULL, provider VARCHAR(32) NOT NULL, request_count INT NOT NULL DEFAULT 0, blocked_until TIMESTAMPTZ NULL, PRIMARY KEY (utc_date, provider));")
            c.commit()
            self._ready = True
        return c

    def try_consume(self, p: str, limit: int) -> tuple[bool, int]:
        now, today = datetime.now(timezone.utc), datetime.now(timezone.utc).date()
        try:
            c = self._conn()
            if c is not None:
                with c, c.cursor() as cur:
                    cur.execute("SELECT request_count, blocked_until FROM llm_daily_quota WHERE utc_date=%s AND provider=%s FOR UPDATE", (today, p))
                    row = cur.fetchone()
                    if row:
                        cnt, blk = int(row[0]), row[1]
                        if (blk and now < blk) or cnt >= limit:
                            if not blk:
                                cur.execute("UPDATE llm_daily_quota SET blocked_until=%s WHERE utc_date=%s AND provider=%s", (_next_utc_midnight(), today, p))
                            return False, cnt
                    cur.execute("INSERT INTO llm_daily_quota (utc_date, provider, request_count) VALUES (%s, %s, 1) ON CONFLICT (utc_date, provider) DO UPDATE SET request_count = llm_daily_quota.request_count + 1 RETURNING request_count;", (today, p))
                    return True, int(cur.fetchone()[0])
        except Exception as exc:
            print(f"[llm_router] DB quota fallback memori: {exc}", flush=True)
        with self._lock:
            key = (today, p)
            blk, cur_cnt = self._blocked.get(key), self._counts.get(key, 0)
            if (blk and now < blk) or cur_cnt >= limit:
                self._blocked[key] = _next_utc_midnight()
                return False, cur_cnt
            self._counts[key] = cur_cnt + 1
            return True, cur_cnt + 1

    def mark_blocked(self, p: str) -> None:
        now, until = datetime.now(timezone.utc), _next_utc_midnight()
        try:
            c = self._conn()
            if c is not None:
                with c, c.cursor() as cur:
                    cur.execute("INSERT INTO llm_daily_quota (utc_date, provider, request_count, blocked_until) VALUES (%s, %s, 0, %s) ON CONFLICT (utc_date, provider) DO UPDATE SET blocked_until=%s;", (now.date(), p, until, until))
                return
        except Exception:
            pass
        with self._lock:
            self._blocked[(now.date(), p)] = until

    def get_usage(self, p: str) -> dict:
        now = datetime.now(timezone.utc)
        try:
            c = self._conn()
            if c is not None:
                with c, c.cursor() as cur:
                    cur.execute("SELECT request_count, blocked_until FROM llm_daily_quota WHERE utc_date=%s AND provider=%s", (now.date(), p))
                    row = cur.fetchone()
                    if not row:
                        return {"used": 0, "blocked_until_utc": None, "cooldown": self.in_cooldown(p)}
                    blk = row[1] if (row[1] and now < row[1]) else None
                    return {"used": int(row[0]), "blocked_until_utc": blk.isoformat() if blk else None, "cooldown": self.in_cooldown(p)}
        except Exception:
            pass
        blk = self._blocked.get((now.date(), p))
        blk = blk if (blk and now < blk) else None
        return {"used": self._counts.get((now.date(), p), 0), "blocked_until_utc": blk.isoformat() if blk else None, "cooldown": self.in_cooldown(p)}


tracker = _QuotaTracker()


def _parse_usage(resp, prompt: str, answer: str) -> tuple[int, int]:
    u = getattr(resp, "usage", None)
    pt, ct = getattr(u, "prompt_tokens", None), getattr(u, "completion_tokens", None)
    if isinstance(pt, int) and isinstance(ct, int) and not isinstance(pt, bool) and not isinstance(ct, bool) and pt >= 0 and ct >= 0 and (pt + ct) > 0:
        return pt, ct
    return max(1, estimate_tokens(prompt)), max(1, estimate_tokens(answer))


def ask_openrouter_primary(prompt: str, max_output_tokens: int = 4096, image_data_url: str | None = None, cancel_event=None, image_data_urls: list[str] | None = None) -> dict:
    if cancel_event is not None and cancel_event.is_set():
        raise RouterCancelledError(0, 0, "openrouter", OR_MODEL, "primary")
    if not OPENROUTER_API_KEY:
        raise RouterFallbackError("OpenRouter key belum diset", "not_configured")
    ok, used = tracker.try_consume("openrouter", OPENROUTER_DAILY_LIMIT)
    if not ok:
        raise RouterFallbackError("Limit harian OpenRouter tercapai", "daily_limit")
    safe_prompt = prompt
    if len(safe_prompt) > 32000:
        safe_prompt = (
            safe_prompt[:20000]
            + "\n\n[... Potongan tengah dokumen panjang diringkas agar sesuai batas konteks model gratis ...]\n\n"
            + safe_prompt[-11500:]
        )
    _all_urls: list[str] = []
    if image_data_url:
        _all_urls.append(image_data_url)
    for _u in (image_data_urls or []):
        if _u and _u not in _all_urls:
            _all_urls.append(_u)
    cands = [OR_VISION_MODEL, "google/gemma-4-31b-it:free", "nvidia/nemotron-3.5-super-vl:free", "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"] if _all_urls else [OR_MODEL, "google/gemma-4-31b-it:free", "nvidia/nemotron-3-ultra-550b-a55b:free", "nvidia/nemotron-3.5-super-vl:free", "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free"]
    models = list(dict.fromkeys(cands))[:5]
    if _all_urls:
        _blocks: list[dict] = [{"type": "text", "text": safe_prompt}]
        for _u in _all_urls:
            _blocks.append({"type": "image_url", "image_url": {"url": _u}})
        msgs = [{"role": "user", "content": _blocks}]
    else:
        msgs = [{"role": "user", "content": safe_prompt}]
    last_err, last_reason = None, "cooldown"
    for m in models:
        if tracker.in_cooldown(f"or:{m}"):
            continue
        if cancel_event is not None and cancel_event.is_set():
            raise RouterCancelledError(0, 0, "openrouter", m, "primary")
        try:
            if cancel_event is not None:
                ans, pt, ct, used_model = _stream_chat(or_client, model=m, messages=msgs, kw={"max_tokens": max(1, min(int(max_output_tokens), 4096))}, prompt=safe_prompt, provider="openrouter", route="primary", cancel_ev=cancel_event)
            else:
                resp = or_client.chat.completions.create(model=m, messages=msgs, max_tokens=max(1, min(int(max_output_tokens), 4096)))
                ans = (getattr(resp.choices[0].message, "content", None) or "").strip() if getattr(resp, "choices", None) else ""
                pt, ct = _parse_usage(resp, safe_prompt, ans)
                used_model = getattr(resp, "model", None) or m
        except RouterCancelledError:
            raise
        except Exception as exc:
            code = getattr(exc, "status_code", None)
            err_low = str(exc).lower()
            print(f"[llm_router] OpenRouter {m} error ({used}/{OPENROUTER_DAILY_LIMIT}): {exc}", flush=True)
            if _is_daily_err(exc):
                tracker.mark_blocked("openrouter")
                raise RouterFallbackError(str(exc), "daily_exhausted") from exc
            is_ctx_err = code == 413 or any(k in err_low for k in ("context_length", "maximum context", "too many tokens", "too large"))
            if not is_ctx_err:
                tracker.set_cooldown(f"or:{m}", 300 if code == 429 else 45)
            last_err, last_reason = exc, ("context_too_large" if is_ctx_err else f"error_{code or 'unknown'}")
            continue
        if not ans:
            tracker.set_cooldown(f"or:{m}", 30)
            last_reason = "empty_answer"
            continue
        print(f"[llm_router] Lapis 2 OK -> openrouter:{used_model} ({used}/{OPENROUTER_DAILY_LIMIT})", flush=True)
        return {"text": ans, "prompt_tokens": pt, "completion_tokens": ct, "provider": "openrouter", "model": used_model, "provider_route": "primary"}
    raise RouterFallbackError(str(last_err or "Semua model gratis OpenRouter sibuk"), last_reason)


def iter_openrouter_primary(
    prompt: str,
    max_output_tokens: int = 4096,
    image_data_url: str | None = None,
    image_data_urls: list[str] | None = None,
    cancel_event=None,
):
    """Generator: yield potongan teks dari OpenRouter (:free), sekaligus
    menghitung usage di akhir. Yield akhir berupa dict metadata:
        {"__meta__": True, "prompt_tokens": .., "completion_tokens": ..,
         "model": .., "provider_route": "primary"}
    Bila semua model gagal, melempar RouterFallbackError.
    """
    if cancel_event is not None and cancel_event.is_set():
        raise RouterCancelledError(0, 0, "openrouter", "primary", "stream")
    if not OPENROUTER_API_KEY:
        raise RouterFallbackError("OpenRouter key belum diset", "not_configured")
    ok, used = tracker.try_consume("openrouter", OPENROUTER_DAILY_LIMIT)
    if not ok:
        raise RouterFallbackError("Limit harian OpenRouter tercapai", "daily_limit")
    safe_prompt = prompt
    if len(safe_prompt) > 32000:
        safe_prompt = (
            safe_prompt[:20000]
            + "\n\n[... Potongan tengah dokumen panjang dipangkas otomatis agar sesuai batas konteks model gratis ...]\n\n"
            + safe_prompt[-11500:]
        )
    _all_urls: list[str] = []
    if image_data_url:
        _all_urls.append(image_data_url)
    for _u in (image_data_urls or []):
        if _u and _u not in _all_urls:
            _all_urls.append(_u)
    cands = [OR_VISION_MODEL, "google/gemma-4-31b-it:free", "nvidia/nemotron-3.5-super-vl:free"] if _all_urls else [OR_MODEL, "google/gemma-4-31b-it:free", "nvidia/nemotron-3-ultra-550b-a55b:free", "nvidia/nemotron-3.5-super-vl:free"]
    models = list(dict.fromkeys(cands))[:5]
    if _all_urls:
        _blocks: list[dict] = [{"type": "text", "text": safe_prompt}]
        for _u in _all_urls:
            _blocks.append({"type": "image_url", "image_url": {"url": _u}})
        msgs = [{"role": "user", "content": _blocks}]
    else:
        msgs = [{"role": "user", "content": safe_prompt}]
    last_err, last_reason = None, "cooldown"
    for m in models:
        if tracker.in_cooldown(f"or:{m}"):
            continue
        if cancel_event is not None and cancel_event.is_set():
            raise RouterCancelledError(0, 0, "openrouter", m, "stream")
        try:
            stream = or_client.chat.completions.create(
                model=m,
                messages=msgs,
                stream=True,
                stream_options={"include_usage": True},
                max_tokens=max(1, min(int(max_output_tokens), 4096)),
            )
            pt_act, ct_act, used_m = None, None, m
            emitted_parts: list[str] = []
            emitted_text = False
            try:
                for ev in stream:
                    if getattr(ev, "model", None):
                        used_m = ev.model
                    u = getattr(ev, "usage", None)
                    if u is not None:
                        pv, cv = getattr(u, "prompt_tokens", None), getattr(u, "completion_tokens", None)
                        if isinstance(pv, int) and pv >= 0:
                            pt_act = pv
                        if isinstance(cv, int) and cv >= 0:
                            ct_act = cv
                    ch = getattr(ev, "choices", None)
                    if ch:
                        pc = getattr(getattr(ch[0], "delta", None), "content", None)
                        if pc:
                            if pc.strip():
                                emitted_text = True
                            emitted_parts.append(pc)
                            yield pc
                    if cancel_event is not None and cancel_event.is_set():
                        try:
                            stream.close()
                        except Exception:
                            pass
                        raise RouterCancelledError(
                            pt_act if pt_act is not None else max(1, estimate_tokens(safe_prompt)),
                            ct_act if ct_act is not None else estimate_tokens("".join(emitted_parts)),
                            "openrouter",
                            used_m,
                            "stream",
                        )
            finally:
                if cancel_event is not None and cancel_event.is_set():
                    try:
                        stream.close()
                    except Exception:
                        pass
            if cancel_event is not None and cancel_event.is_set():
                raise RouterCancelledError(
                    pt_act if pt_act is not None else max(1, estimate_tokens(safe_prompt)),
                    ct_act if ct_act is not None else estimate_tokens("".join(emitted_parts)),
                    "openrouter",
                    used_m,
                    "stream",
                )
            if not emitted_text:
                tracker.set_cooldown(f"or:{m}", 30)
                last_reason = "empty_answer"
                print(f"[llm_router] stream OpenRouter {m} kosong (tanpa teks jawaban)", flush=True)
                continue
            if not pt_act:
                pt_act = max(1, estimate_tokens(safe_prompt))
            if not ct_act:
                ct_act = max(1, estimate_tokens("".join(emitted_parts)))
            yield {
                "__meta__": True,
                "prompt_tokens": pt_act,
                "completion_tokens": ct_act,
                "model": used_m,
                "provider_route": "primary",
            }
            return
        except RouterCancelledError:
            raise
        except Exception as exc:
            code = getattr(exc, "status_code", None)
            err_low = str(exc).lower()
            print(f"[llm_router] stream OpenRouter {m} error ({used}/{OPENROUTER_DAILY_LIMIT}): {exc}", flush=True)
            if _is_daily_err(exc):
                tracker.mark_blocked("openrouter")
                raise RouterFallbackError(str(exc), "daily_exhausted") from exc
            is_ctx_err = code == 413 or any(
                k in err_low
                for k in ("context_length", "maximum context", "too many tokens", "too large")
            )
            if not is_ctx_err:
                tracker.set_cooldown(f"or:{m}", 300 if code == 429 else 45)
            last_err, last_reason = exc, ("context_too_large" if is_ctx_err else f"error_{code or 'unknown'}")
            continue
    raise RouterFallbackError(str(last_err or "Semua model gratis OpenRouter sibuk"), last_reason)


def ask_groq_buffer(prompt: str, max_output_tokens: int = 4096, cancel_event=None) -> dict:
    if cancel_event is not None and cancel_event.is_set():
        raise RouterCancelledError(0, 0, "groq", GROQ_DEFAULT_MODEL, "fallback_groq")
    if not GROQ_API_KEY:
        raise RouterFallbackError("Groq key belum diset", "not_configured")
    est_in = max(1, estimate_tokens(prompt))
    if est_in > max(GROQ_MAX_INPUT_TOKENS, 6500):
        raise RouterFallbackError("Konteks melebihi batas TPM Groq", "context_too_large")
    max_out_capacity = 7500 - est_in
    if max_out_capacity <= 0:
        raise RouterFallbackError("Konteks melebihi batas TPM Groq", "context_too_large")
    if tracker.in_cooldown("groq"):
        raise RouterFallbackError("Groq cooldown", "cooldown")
    ok, used = tracker.try_consume("groq", GROQ_DAILY_LIMIT)
    if not ok:
        raise RouterFallbackError("Limit harian Groq tercapai", "daily_limit")
    safe_out = max(1, min(int(max_output_tokens), max_out_capacity))
    try:
        if cancel_event is not None:
            ans, pt, ct, _ = _stream_chat(gr_client, model=GROQ_DEFAULT_MODEL, messages=[{"role": "user", "content": prompt}], kw={"max_completion_tokens": safe_out}, prompt=prompt, provider="groq", route="fallback_groq", cancel_ev=cancel_event)
        else:
            resp = gr_client.chat.completions.create(model=GROQ_DEFAULT_MODEL, messages=[{"role": "user", "content": prompt}], max_completion_tokens=safe_out)
            ans = (getattr(resp.choices[0].message, "content", None) or "").strip() if getattr(resp, "choices", None) else ""
            pt, ct = _parse_usage(resp, prompt, ans)
    except RouterCancelledError:
        raise
    except Exception as exc:
        code = getattr(exc, "status_code", None)
        print(f"[llm_router] Groq fallback error ({used}/{GROQ_DAILY_LIMIT}): {exc}", flush=True)
        if _is_daily_err(exc):
            tracker.mark_blocked("groq")
            raise RouterFallbackError(str(exc), "daily_exhausted") from exc
        tracker.set_cooldown("groq", 60 if code == 429 else 30)
        raise RouterFallbackError(str(exc), f"error_{code or 'unknown'}") from exc
    if not ans:
        tracker.set_cooldown("groq", 30)
        raise RouterFallbackError("Respons Groq kosong", "empty_answer")
    print(f"[llm_router] Lapis 1 OK -> groq:{GROQ_DEFAULT_MODEL} ({used}/{GROQ_DAILY_LIMIT})", flush=True)
    return {"text": ans, "prompt_tokens": pt, "completion_tokens": ct, "provider": "groq", "model": GROQ_DEFAULT_MODEL, "provider_route": "fallback_groq"}


# Model gratis cepat untuk prompt ringan (tanpa file/gambar/dokumen besar).
# Dipakai "fast routing" sebelum provider cadangan yang lebih lambat.
# Reasoning dimatikan karena model reasoning-only menghabiskan max_tokens
# tanpa sempat mengeluarkan teks jawaban.
_OR_FAST_MODELS = (
    "nvidia/nemotron-3.5-super-vl:free",
)
_OR_FAST_EXTRA_BODY = {"reasoning": {"enabled": False}}


def ask_openrouter_fast(
    prompt: str,
    max_output_tokens: int = 1024,
    cancel_event=None,
) -> dict:
    """Jalur cepat untuk prompt ringan: coba model super-vl tanpa reasoning.

    Mengembalikan dict hasil seperti ask_openrouter_primary, atau melempar
    RouterFallbackError bila model cepat gagal (caller fall through).
    """
    if cancel_event is not None and cancel_event.is_set():
        raise RouterCancelledError(0, 0, "openrouter", "fast", "primary")
    if not OPENROUTER_API_KEY:
        raise RouterFallbackError("OpenRouter key belum diset", "not_configured")
    ok, used = tracker.try_consume("openrouter", OPENROUTER_DAILY_LIMIT)
    if not ok:
        raise RouterFallbackError("Limit harian OpenRouter tercapai", "daily_limit")
    safe_prompt = prompt
    if len(safe_prompt) > 32000:
        safe_prompt = (
            safe_prompt[:20000]
            + "\n\n[... Potongan tengah dokumen panjang dipangkas otomatis ...]\n\n"
            + safe_prompt[-11500:]
        )
    msgs = [{"role": "user", "content": safe_prompt}]
    last_err, last_reason = None, "cooldown"
    for m in _OR_FAST_MODELS:
        if tracker.in_cooldown(f"or:{m}"):
            continue
        if cancel_event is not None and cancel_event.is_set():
            raise RouterCancelledError(0, 0, "openrouter", m, "primary")
        try:
            ans, pt, ct, used_model = _stream_chat(
                or_client,
                model=m,
                messages=msgs,
                kw={
                    "max_tokens": max(1, min(int(max_output_tokens), 1024)),
                    "extra_body": _OR_FAST_EXTRA_BODY,
                },
                prompt=safe_prompt,
                provider="openrouter",
                route="fast",
                cancel_ev=cancel_event,
            )
        except RouterCancelledError:
            raise
        except Exception as exc:
            code = getattr(exc, "status_code", None)
            err_low = str(exc).lower()
            print(f"[llm_router] fast {m} error ({used}/{OPENROUTER_DAILY_LIMIT}): {exc}", flush=True)
            if _is_daily_err(exc):
                tracker.mark_blocked("openrouter")
                raise RouterFallbackError(str(exc), "daily_exhausted") from exc
            is_ctx_err = code == 413 or any(
                k in err_low
                for k in ("context_length", "maximum context", "too many tokens", "too large")
            )
            if not is_ctx_err:
                tracker.set_cooldown(f"or:{m}", 300 if code == 429 else 45)
            last_err, last_reason = exc, ("context_too_large" if is_ctx_err else f"error_{code or 'unknown'}")
            continue
        if not ans:
            tracker.set_cooldown(f"or:{m}", 30)
            last_reason = "empty_answer"
            continue
        print(f"[llm_router] Lapis fast OK -> openrouter:{used_model} ({used}/{OPENROUTER_DAILY_LIMIT})", flush=True)
        return {
            "text": ans,
            "prompt_tokens": pt,
            "completion_tokens": ct,
            "provider": "openrouter",
            "model": used_model,
            "provider_route": "fast",
        }
    raise RouterFallbackError(str(last_err or "Semua model cepat OpenRouter sibuk"), last_reason)


def iter_openrouter_fast(
    prompt: str,
    max_output_tokens: int = 1024,
    cancel_event=None,
):
    """Generator streaming jalur cepat OpenRouter: yield potongan teks lalu metadata."""
    if cancel_event is not None and cancel_event.is_set():
        raise RouterCancelledError(0, 0, "openrouter", "fast", "primary")
    if not OPENROUTER_API_KEY:
        raise RouterFallbackError("OpenRouter key belum diset", "not_configured")
    ok, used = tracker.try_consume("openrouter", OPENROUTER_DAILY_LIMIT)
    if not ok:
        raise RouterFallbackError("Limit harian OpenRouter tercapai", "daily_limit")
    safe_prompt = prompt
    if len(safe_prompt) > 32000:
        safe_prompt = (
            safe_prompt[:20000]
            + "\n\n[... Potongan tengah dokumen panjang dipangkas otomatis ...]\n\n"
            + safe_prompt[-11500:]
        )
    msgs = [{"role": "user", "content": safe_prompt}]
    last_err, last_reason = None, "cooldown"
    for m in _OR_FAST_MODELS:
        if tracker.in_cooldown(f"or:{m}"):
            continue
        if cancel_event is not None and cancel_event.is_set():
            raise RouterCancelledError(0, 0, "openrouter", m, "fast")
        try:
            stream = or_client.chat.completions.create(
                model=m,
                messages=msgs,
                stream=True,
                stream_options={"include_usage": True},
                max_tokens=max(1, min(int(max_output_tokens), 1024)),
                extra_body=_OR_FAST_EXTRA_BODY,
            )
            pt_act, ct_act, used_m = None, None, m
            emitted_parts: list[str] = []
            emitted_text = False
            try:
                for ev in stream:
                    if getattr(ev, "model", None):
                        used_m = ev.model
                    u = getattr(ev, "usage", None)
                    if u is not None:
                        pv, cv = getattr(u, "prompt_tokens", None), getattr(u, "completion_tokens", None)
                        if isinstance(pv, int) and pv >= 0:
                            pt_act = pv
                        if isinstance(cv, int) and cv >= 0:
                            ct_act = cv
                    ch = getattr(ev, "choices", None)
                    if ch:
                        pc = getattr(getattr(ch[0], "delta", None), "content", None)
                        if pc:
                            if pc.strip():
                                emitted_text = True
                            emitted_parts.append(pc)
                            yield pc
                    if cancel_event is not None and cancel_event.is_set():
                        try:
                            stream.close()
                        except Exception:
                            pass
                        raise RouterCancelledError(
                            pt_act if pt_act is not None else max(1, estimate_tokens(safe_prompt)),
                            ct_act if ct_act is not None else estimate_tokens("".join(emitted_parts)),
                            "openrouter",
                            used_m,
                            "fast",
                        )
            finally:
                if cancel_event is not None and cancel_event.is_set():
                    try:
                        stream.close()
                    except Exception:
                        pass
            if cancel_event is not None and cancel_event.is_set():
                raise RouterCancelledError(
                    pt_act if pt_act is not None else max(1, estimate_tokens(safe_prompt)),
                    ct_act if ct_act is not None else estimate_tokens("".join(emitted_parts)),
                    "openrouter",
                    used_m,
                    "fast",
                )
            if not emitted_text:
                tracker.set_cooldown(f"or:{m}", 30)
                last_reason = "empty_answer"
                print(f"[llm_router] stream fast {m} kosong (tanpa teks jawaban)", flush=True)
                continue
            if not pt_act:
                pt_act = max(1, estimate_tokens(safe_prompt))
            if not ct_act:
                ct_act = max(1, estimate_tokens("".join(emitted_parts)))
            yield {
                "__meta__": True,
                "prompt_tokens": pt_act,
                "completion_tokens": ct_act,
                "model": used_m,
                "provider_route": "fast",
            }
            return
        except RouterCancelledError:
            raise
        except Exception as exc:
            code = getattr(exc, "status_code", None)
            err_low = str(exc).lower()
            print(f"[llm_router] stream fast {m} error ({used}/{OPENROUTER_DAILY_LIMIT}): {exc}", flush=True)
            if _is_daily_err(exc):
                tracker.mark_blocked("openrouter")
                raise RouterFallbackError(str(exc), "daily_exhausted") from exc
            is_ctx_err = code == 413 or any(
                k in err_low
                for k in ("context_length", "maximum context", "too many tokens", "too large")
            )
            if not is_ctx_err:
                tracker.set_cooldown(f"or:{m}", 300 if code == 429 else 45)
            last_err, last_reason = exc, ("context_too_large" if is_ctx_err else f"error_{code or 'unknown'}")
            continue
    raise RouterFallbackError(str(last_err or "Semua model cepat OpenRouter sibuk"), last_reason)


_sumopod_alert_lock = threading.Lock()
_sumopod_last_alert_at: dict[str, datetime] = {}


def is_sumopod_quota_or_balance_error(exc: Exception) -> bool:
    code = getattr(exc, "status_code", None)
    if code == 402:
        return True
    msg = f"{exc} {getattr(exc, 'reason', '')}".lower()
    return any(
        k in msg
        for k in (
            "insufficient_quota",
            "insufficient credits",
            "negative balance",
            "exceeded your current quota",
            "billing",
            "credit",
            "saldo",
            "402",
        )
    )


def sumopod_in_cooldown() -> bool:
    return tracker.in_cooldown("sumopod")


def mark_sumopod_unavailable(reason: str, is_billing: bool = False) -> None:
    """Aktifkan cooldown Sumopod & kirim peringatan ke @OMAI_Notif_Bot (maks 1x/15 menit per kategori)."""
    import html
    import os
    import httpx

    ttl = 1800 if is_billing else 90
    tracker.set_cooldown("sumopod", ttl)

    category = "billing" if is_billing else "gateway"
    now = datetime.now(timezone.utc)
    with _sumopod_alert_lock:
        last = _sumopod_last_alert_at.get(category)
        if last and (now - last).total_seconds() < 900:
            return
        _sumopod_last_alert_at[category] = now

    tok = (os.getenv("NOTIF_TELEGRAM_BOT_TOKEN") or "").strip()
    cids = [x.strip() for x in (os.getenv("NOTIF_TELEGRAM_ADMIN_CHAT_ID") or "").split(",") if x.strip().isdigit()]
    if not tok or not cids:
        return

    title = (
        "⚠️ <b>SALDO / KUOTA SUMOPOD HABIS — AUTO-FAILOVER AKTIF</b>"
        if is_billing
        else "⚠️ <b>GANGGUAN GATEWAY SUMOPOD — AUTO-FAILOVER AKTIF</b>"
    )
    txt = (
        f"{title}\n\n"
        f"<b>Model Utama:</b> <code>{html.escape(OPENAI_MODEL)}</code>\n"
        f"<b>Penyebab:</b> <code>{html.escape(str(reason)[:180])}</code>\n"
        f"<b>Jeda Cooldown:</b> {ttl // 60} menit {ttl % 60} detik\n"
        "<b>Tindakan Otomatis:</b> Permintaan dialihkan ke OpenRouter (:free) / Groq agar layanan pengguna tetap berjalan."
    )
    try:
        with httpx.Client(timeout=8.0) as client:
            for cid in cids:
                client.post(
                    f"https://api.telegram.org/bot{tok}/sendMessage",
                    json={"chat_id": int(cid), "text": txt, "parse_mode": "HTML"},
                )
    except Exception:
        pass


def get_llm_router_status() -> dict:
    return {
        "openrouter": {"configured": bool(OPENROUTER_API_KEY), "model": OR_MODEL, "daily_limit": OPENROUTER_DAILY_LIMIT, **tracker.get_usage("openrouter")},
        "groq": {"configured": bool(GROQ_API_KEY), "model": GROQ_DEFAULT_MODEL, "daily_limit": GROQ_DAILY_LIMIT, **tracker.get_usage("groq")},
        "sumopod_fallback": {"model": OPENAI_MODEL, "cooldown": tracker.in_cooldown("sumopod")},
    }


def reset_llm_circuit_breakers() -> dict:
    from app.services.semantic_cache import circuit_breaker

    circuit_breaker.reset()
    tracker.clear_cooldown()
    return get_llm_router_status()
