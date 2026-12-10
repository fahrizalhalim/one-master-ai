import html
from datetime import datetime, timedelta, timezone
from sqlalchemy import func
from sqlalchemy.orm import Session
from app.core.config import DATABASE_URL
from app.models.subscription import SubscriptionPlan, UserSubscription
from app.models.token_usage import TokenUsage
from app.models.user import User
from app.services.llm_router import get_llm_router_status
from app.services.semantic_cache import circuit_breaker

try:
    import psycopg
except ImportError:
    psycopg = None  # type: ignore[assignment]

_DSN = (DATABASE_URL or "").replace("postgresql+psycopg://", "postgresql://").replace("postgres://", "postgresql://")


def build_admin_stats_html(db: Session) -> str:
    """Menyusun laporan /stats untuk Bot Admin Telegram."""
    since_24h = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=24)

    total_reqs = int(
        db.query(func.count(TokenUsage.id)).filter(TokenUsage.created_at >= since_24h).scalar() or 0
    )
    total_tokens = int(
        db.query(func.coalesce(func.sum(TokenUsage.total_tokens), 0))
        .filter(TokenUsage.created_at >= since_24h)
        .scalar()
        or 0
    )

    cache_entries, cache_hits = 0, 0
    if psycopg and _DSN:
        try:
            with psycopg.connect(_DSN, connect_timeout=2) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT COUNT(*), COALESCE(SUM(hit_count), 0) FROM semantic_cache WHERE expires_at > NOW();")
                    row = cur.fetchone()
                    if row:
                        cache_entries, cache_hits = int(row[0]), int(row[1])
        except Exception:
            pass

    est_saved_tokens = cache_hits * 450
    hit_ratio = (cache_hits / max(1, total_reqs + cache_hits)) * 100.0

    router_st = get_llm_router_status()
    cb_groq = "OPEN (60s)" if circuit_breaker.is_open("groq") else ("COOLDOWN" if router_st["groq"]["cooldown"] else "OK")
    cb_or = "OPEN (60s)" if circuit_breaker.is_open("openrouter") else "OK"
    cb_sp = "COOLDOWN" if router_st["sumopod_fallback"]["cooldown"] else "OK"

    admin_dosen_cnt = int(
        db.query(func.count(User.id))
        .filter(User.is_active.is_(True), (User.role == "admin") | (func.lower(User.profession) == "dosen"))
        .scalar()
        or 0
    )
    mhs_cnt = int(
        db.query(func.count(User.id))
        .filter(User.is_active.is_(True), func.lower(User.profession) == "mahasiswa")
        .scalar()
        or 0
    )
    umum_cnt = int(
        db.query(func.count(User.id))
        .filter(User.is_active.is_(True), User.role != "admin", func.lower(User.profession) != "dosen", func.lower(User.profession) != "mahasiswa")
        .scalar()
        or 0
    )

    return (
        "📡 <b>OM.AI SYSTEM OBSERVABILITY (24 JAM)</b>\n\n"
        "<b>1. Routing & Semantic Cache</b>\n"
        f"• Permintaan LLM Tercatat: <b>{total_reqs:,}</b> req ({total_tokens:,} token)\n"
        f"• Semantic Cache Hit: <b>{cache_hits:,}</b> hit (Rasio: {hit_ratio:.1f}% | Entri Aktif: {cache_entries})\n"
        f"• Estimasi Hemat Token: <b>~{est_saved_tokens:,}</b> token (0 kuota terpotong)\n\n"
        "<b>2. Status Circuit Breaker & Kuota API</b>\n"
        f"• Groq (Lapis 1): <code>{cb_groq}</code> ({router_st['groq']['used']}/{router_st['groq']['daily_limit']})\n"
        f"• OpenRouter (Lapis 2): <code>{cb_or}</code> ({router_st['openrouter']['used']}/{router_st['openrouter']['daily_limit']})\n"
        f"• Sumopod (Paid Tier): <code>{cb_sp}</code>\n\n"
        "<b>3. Distribusi Peran Pengguna Aktif</b>\n"
        f"• Admin / Dosen (Prioritas): <b>{admin_dosen_cnt}</b> akun\n"
        f"• Mahasiswa Terdaftar: <b>{mhs_cnt}</b> akun\n"
        f"• Pengguna Umum: <b>{umum_cnt}</b> akun"
    )


def build_admin_models_html(db: Session) -> str:
    """Menyusun rincian pemakaian token per model (/models)."""
    since_24h = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=24)
    rows = (
        db.query(
            TokenUsage.model,
            func.count(TokenUsage.id).label("cnt"),
            func.coalesce(func.sum(TokenUsage.prompt_tokens), 0).label("pt"),
            func.coalesce(func.sum(TokenUsage.completion_tokens), 0).label("ct"),
            func.coalesce(func.sum(TokenUsage.total_tokens), 0).label("tt"),
        )
        .filter(TokenUsage.created_at >= since_24h)
        .group_by(TokenUsage.model)
        .order_by(func.sum(TokenUsage.total_tokens).desc())
        .limit(10)
        .all()
    )
    if not rows:
        return "🤖 <b>STATISTIK MODEL (24 JAM)</b>\n\nBelum ada pemakaian token tercatat dalam 24 jam terakhir."

    lines = ["🤖 <b>STATISTIK PEMAKAIAN MODEL (24 JAM)</b>\n"]
    for mod, cnt, pt, ct, tt in rows:
        m_label = html.escape(str(mod or "unknown"))
        lines.append(
            f"• <code>{m_label}</code>\n"
            f"  Req: <b>{int(cnt):,}</b> | In: {int(pt):,} | Out: {int(ct):,} | Total: <b>{int(tt):,}</b> tkn"
        )
    return "\n".join(lines)


def build_top_queries_html() -> str:
    """Menampilkan 5 pertanyaan dengan hit_count tertinggi di semantic_cache (/topqueries)."""
    if not psycopg or not _DSN:
        return "⚠️ Koneksi pgvector tidak tersedia."
    rows = []
    try:
        with psycopg.connect(_DSN, connect_timeout=2) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT query_text, hit_count, provider
                    FROM semantic_cache
                    WHERE expires_at > NOW()
                    ORDER BY hit_count DESC, created_at DESC
                    LIMIT 5;
                    """
                )
                rows = cur.fetchall()
    except Exception as exc:
        return f"⚠️ Gagal membaca semantic_cache: {html.escape(str(exc))}"

    if not rows:
        return "📈 <b>TOP QUERIES (SEMANTIC CACHE)</b>\n\nBelum ada data cache aktif saat ini."

    lines = ["📈 <b>5 PERTANYAAN TERPOPULER (SEMANTIC CACHE)</b>\n"]
    for idx, (qtxt, hits, prov) in enumerate(rows, start=1):
        preview = html.escape((qtxt or "").strip()[:110])
        lines.append(f"{idx}. <b>[{int(hits)}x hit]</b> ({html.escape(str(prov))})\n   <i>\"{preview}\"</i>")
    return "\n".join(lines)


def admin_set_user_daily_quota(db: Session, identifier: str, new_daily_limit: int) -> str:
    """Mengubah batas kuota harian pengguna via perintah /setquota <email_atau_id> <jumlah>."""
    ident = (identifier or "").strip().lower()
    target = (
        db.query(User)
        .filter((func.lower(User.email) == ident) | (User.id == identifier.strip()))
        .first()
    )
    if not target:
        return f"❌ Pengguna <code>{html.escape(identifier)}</code> tidak ditemukan."

    now_wit_naive = datetime.now(timezone(timedelta(hours=9))).replace(tzinfo=None)
    active_sub = (
        db.query(UserSubscription)
        .filter(UserSubscription.user_id == target.id, UserSubscription.status == "active")
        .order_by(UserSubscription.current_period_end.desc())
        .first()
    )

    if active_sub:
        active_sub.daily_token_limit = max(0, int(new_daily_limit))
    else:
        plan = db.query(SubscriptionPlan).filter(SubscriptionPlan.is_active.is_(True)).first()
        if not plan:
            return "❌ Tidak ada paket langganan aktif di database untuk ditautkan."
        new_sub = UserSubscription(
            user_id=target.id,
            plan_id=plan.id,
            status="active",
            daily_token_limit=max(0, int(new_daily_limit)),
            current_period_start=now_wit_naive,
            current_period_end=now_wit_naive + timedelta(days=365),
        )
        db.add(new_sub)

    db.commit()
    return (
        "✅ <b>KUOTA HARIAN BERHASIL DIPERBARUI</b>\n\n"
        f"• Pengguna: <b>{html.escape(target.full_name or target.email)}</b> (<code>{html.escape(target.email)}</code>)\n"
        f"• Peran/Profesi: <code>{html.escape(target.role)} / {html.escape(target.profession)}</code>\n"
        f"• Batas Harian Baru: <b>{int(new_daily_limit):,} token/hari</b>"
    )
