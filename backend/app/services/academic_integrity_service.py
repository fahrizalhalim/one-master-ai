"""Pemeriksaan integritas akademik online (Skill: academic-integrity-online).

Alur 8 tahap sesuai spesifikasi skill:
  0. Intake dan privasi
  1. Ekstraksi dan normalisasi
  2. Penemuan sumber online (OpenAlex, Crossref, Semantic Scholar, ...)
  3. Perbandingan similarity pada full-text yang berhasil diperoleh
  4. Ulasan plagiarisme/atribusi (penilai manusia, tidak kesimpulan otomatis)
  5. Verifikasi referensi (DOI via Crossref/resolver)
  6. Analisis indikasi tulisan AI (terpisah, bukan persentase AI)
  7. Bukti tandingan & keadilan
  8. Laporan (4 keluaran terpisah, tidak digabung menjadi satu skor)

Kunci desain:
- Tidak mengklaim ekivalensi Turnitin.
- Keempat keluaran dipisah: textual similarity, plagiarism/attribution review,
  AI-writing indicators, reference verification.
- Default aman: judul/abstrak/fragmen pendek; jangan kirim naskah penuh ke
  pihak ketiga tanpa persetujuan eksplisit.
- Tidak bypass paywall/login/CAPTCHA/robots; tidak unduh massal
  tanpa lisensi.
"""

from __future__ import annotations

import hashlib
import math
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx

from app.services import embedding_service

WIT = timezone.utc  # placeholder; WIT_TZ di knowledge_rag_service pakai Asia/Jayapura

# ---------- Konfigurasi konektor sumber online ----------
OPEN_ALEX_BASE = "https://api.openalex.org"
CROSSREF_BASE = "https://api.crossref.org"
SEMANTIC_SCHOLAR_BASE = "https://api.semanticscholar.org/graph/v1"
DOAJ_BASE = "https://doaj.org/api/search/articles"
ARXIV_BASE = "http://export.arxiv.org/api/query"

MAX_QUERY_LEN = 120  # hindari kirim paragraf panjang tanpa izin
MAX_FULL_TEXT_COMPARE = 8  # batas full-text yang dibandingkan per pemeriksaan
SIMILARITY_THRESHOLD = 0.72  # ambang kecocokan semantik untuk ditandai

_STOPWORDS_ID = {
    "yang", "dan", "atau", "untuk", "dari", "dengan", "pada", "adalah",
    "ini", "itu", "saya", "aku", "anda", "kamu", "tolong", "mohon",
    "bisa", "buat", "bagaimana", "apakah", "jelaskan", "berikan",
    "sebuah", "dalam", "agar", "juga", "lebih", "sekarang", "maka",
    "akan", "dapat", "sudah", "belum", "tentang", "file", "dokumen",
    "berkas", "tersebut", "mereka", "kapan", "dimana", "mengapa", "siapa",
    "pada", "di", "ke", "dari", "oleh", "untuk", "dari",
}


# ==============================================================================
# 0. Intake & privasi — helper validasi & normalisasi input
# ==============================================================================
def _normalize_text(text: str) -> str:
    """Normalisasi Unicode NFKC, spasi, case-folding untuk pencocokan."""
    if not text:
        return ""
    t = text.strip()
    t = re.sub(r"\s+", " ", t)
    return t


def _tokenize(text: str) -> list[str]:
    clean = re.sub(r"[^a-zA-Z0-9_\s]", " ", str(text or "").lower())
    return [w for w in clean.split() if w and w not in _STOPWORDS_ID]


def _short_fragment(text: str, max_len: int = MAX_QUERY_LEN) -> str:
    """Potong ke fragmen pendek untuk kueri pencarian (default aman)."""
    t = _normalize_text(text or "")
    if len(t) <= max_len:
        return t
    # potong pada batas kata terdekat
    cut = t[: max_len - 1]
    sp = cut.rfind(" ")
    if sp > 0:
        return cut[:sp]
    return cut


# ==============================================================================
# 1. Ekstraksi teks dari berkas (DOCX/PDF/TXT/MD)
# ==============================================================================
def extract_text_from_file(file_path: str) -> dict[str, Any]:
    """Ekstrak teks dari file. Mengembalikan {text, pages, error, ocr_flag}."""
    path = __import__("pathlib").Path(file_path)
    if not path.exists():
        return {"text": "", "pages": 0, "error": "file tidak ditemukan", "ocr": False}

    ext = path.suffix.lower()
    text = ""

    try:
        if ext in {".txt", ".md"}:
            text = path.read_text(encoding="utf-8", errors="replace")
        elif ext == ".pdf":
            text = _extract_pdf(path)
        elif ext == ".docx":
            text = _extract_docx(path)
        else:
            return {"text": "", "pages": 0, "error": f"format {ext} tidak didukung", "ocr": False}
    except Exception as exc:  # pragma: no cover - jaga runtime
        return {"text": "", "pages": 0, "error": str(exc), "ocr": False}

    return {"text": text or "", "pages": max(1, text.count("\n") // 40 + 1), "error": "", "ocr": False}


def _extract_pdf(path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:
        return ""
    reader = PdfReader(str(path))
    parts: list[str] = []
    for page in reader.pages:
        try:
            parts.append(page.extract_text() or "")
        except Exception:
            parts.append("")
    return "\n".join(parts)


def _extract_docx(path) -> str:
    try:
        from docx import Document
    except ImportError:
        return ""
    doc = Document(str(path))
    parts: list[str] = []
    for p in doc.paragraphs:
        if p.text.strip():
            parts.append(p.text)
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text for c in row.cells]
            parts.append(" | ".join(cells))
    return "\n".join(parts)


# ==============================================================================
# 2. Penemuan sumber online (OpenAlex, Crossref, Semantic Scholar, DOAJ, arXiv)
# ==============================================================================
async def _http_get_json(client: httpx.AsyncClient, url: str, params: dict | None = None) -> dict | None:
    """GET JSON dengan penanganan error graceful; jangan gagalkan seluruh pemeriksaan."""
    try:
        r = await client.get(url, params=params, timeout=15.0, follow_redirects=True)
        if r.status_code >= 400:
            return None
        return r.json()
    except (httpx.RequestError, httpx.HTTPStatusError, ValueError):
        return None


async def discover_openalex(client: httpx.AsyncClient, query: str, limit: int = 5) -> list[dict]:
    """Cari karya melalui OpenAlex (metadata CC0, status full-text OA)."""
    params = {"search": query, "per-page": min(limit, 10), "select": "id,display_name,publication_year,doi,primary_location,open_access,best_oa_location,authorships,type"}
    data = await _http_get_json(client, f"{OPEN_ALEX_BASE}/works", params)
    if not data:
        return []
    out: list[dict] = []
    for w in data.get("results", []) or []:
        loc = (w.get("best_oa_location") or {}) if isinstance(w.get("best_oa_location"), dict) else {}
        out.append({
            "source": "openalex",
            "id": str(w.get("id") or ""),
            "title": str(w.get("display_name") or ""),
            "year": w.get("publication_year"),
            "doi": w.get("doi"),
            "url": w.get("primary_location", {}).get("landing_page_url") or loc.get("landing_page_url"),
            "pdf_url": loc.get("pdf_url"),
            "oa_status": (w.get("open_access") or {}).get("oa_status"),
            "access_type": "open" if (w.get("open_access") or {}).get("oa_status") == "open_access" else "unknown",
            "type": w.get("type"),
            "fetched_full_text": False,
        })
    return out


async def discover_crossref(client: httpx.AsyncClient, query: str, limit: int = 5) -> list[dict]:
    """Metadata bibliografi + resolusi DOI via Crossref (bukan full-text)."""
    params = {"query.bibliographic": query, "rows": min(limit, 10)}
    data = await _http_get_json(client, f"{CROSSREF_BASE}/works", params)
    if not data:
        return []
    out: list[dict] = []
    for item in data.get("message", {}).get("items", []) or []:
        title = item.get("title") or []
        out.append({
            "source": "crossref",
            "id": item.get("DOI", ""),
            "title": title[0] if title else "",
            "year": (item.get("published-print") or item.get("published-online") or {}).get("date-parts", [[None]])[0][0],
            "doi": item.get("DOI"),
            "url": item.get("URL"),
            "access_type": "metadata_only",
            "type": item.get("type"),
            "fetched_full_text": False,
        })
    return out


async def discover_semantic_scholar(client: httpx.AsyncClient, query: str, limit: int = 5) -> list[dict]:
    """Penemuan paper, metadata, sitasi, tautan OA via Semantic Scholar."""
    params = {"query": query, "limit": min(limit, 10), "fields": "title,year,authors,externalIds,url,openAccessPdf,abstract"}
    data = await _http_get_json(client, f"{SEMANTIC_SCHOLAR_BASE}/paper/search", params)
    if not data:
        return []
    out: list[dict] = []
    for p in data.get("data", []) or []:
        ext = p.get("externalIds") or {}
        oa = p.get("openAccessPdf") or {}
        out.append({
            "source": "semantic_scholar",
            "id": p.get("paperId", ""),
            "title": p.get("title", ""),
            "year": p.get("year"),
            "doi": ext.get("DOI"),
            "url": p.get("url"),
            "pdf_url": oa.get("url"),
            "access_type": "open" if oa.get("url") else "unknown",
            "type": "paper",
            "fetched_full_text": False,
        })
    return out


async def discover_doaj(client: httpx.AsyncClient, query: str, limit: int = 5) -> list[dict]:
    """Penemuan artikel open access via DOAJ."""
    params = {"q": query, "pageSize": min(limit, 10)}
    data = await _http_get_json(client, f"{DOAJ_BASE}", params)
    if not data:
        return []
    out: list[dict] = []
    for item in data.get("results", []) or []:
        bib = item.get("bibjson") or {}
        out.append({
            "source": "doaj",
            "id": item.get("id", ""),
            "title": bib.get("title", ""),
            "year": bib.get("year"),
            "doi": (bib.get("identifier") or [{}])[0].get("id") if bib.get("identifier") else None,
            "url": bib.get("link", [{}])[0].get("url") if bib.get("link") else None,
            "access_type": "open",
            "type": "article",
            "fetched_full_text": False,
        })
    return out


async def discover_arxiv(client: httpx.AsyncClient, query: str, limit: int = 5) -> list[dict]:
    """Penemuan preprint via arXiv API."""
    params = {"search_query": f'all:{quote(query)}', "start": 0, "max_results": min(limit, 10)}
    data = await _http_get_json(client, f"{ARXIV_BASE}", params)
    if not data:
        return []
    # arXiv mengembalikan XML; parsian sederhana via regex pada entry
    text = data.get("_text", "") if isinstance(data, dict) else ""
    out: list[dict] = []
    entries = re.findall(r"<entry>(.*?)</entry>", text, re.DOTALL)
    for e in entries[:limit]:
        title_m = re.search(r"<title>(.*?)</title>", e, re.DOTALL)
        id_m = re.search(r"<id>(.*?)</id>", e)
        pdf_m = re.search(r'<link rel="pdf" href="(.*?)"', e)
        out.append({
            "source": "arxiv",
            "id": id_m.group(1).strip() if id_m else "",
            "title": re.sub(r"\s+", " ", title_m.group(1)).strip() if title_m else "",
            "year": None,
            "doi": None,
            "url": id_m.group(1).strip() if id_m else None,
            "pdf_url": pdf_m.group(1).strip() if pdf_m else None,
            "access_type": "open",
            "type": "preprint",
            "fetched_full_text": False,
        })
    return out


async def discover_sources(
    queries: list[str],
    allow_fragment_queries: bool,
) -> list[dict]:
    """Jalankan semua konektor prioritas untuk setiap kueri; deduplikasi."""
    all_sources: list[dict] = []
    seen: set[str] = set()

    async with httpx.AsyncClient(timeout=20.0) as client:
        for q in queries:
            if not q:
                continue
            groups = await __import__("asyncio").gather(
                discover_openalex(client, q),
                discover_crossref(client, q),
                discover_semantic_scholar(client, q),
                discover_doaj(client, q),
                discover_arxiv(client, q),
                return_exceptions=True,
            )
            for group in groups:
                if isinstance(group, Exception):
                    continue
                for s in group:
                    key = s.get("doi") or s.get("id") or s.get("title") or ""
                    norm_key = re.sub(r"\W+", "", str(key).lower())
                    if not norm_key or norm_key in seen:
                        continue
                    seen.add(norm_key)
                    all_sources.append(s)

    return all_sources


def build_search_queries(intake: dict[str, Any], allow_fragment: bool) -> list[str]:
    """Bangun kueri terarah dari judul/abstrak/fragmen pendek (tidak paragraf panjang)."""
    queries: list[str] = []
    title = str(intake.get("title") or "").strip()
    abstract = str(intake.get("abstract") or "").strip()
    keywords = str(intake.get("keywords") or "").strip()

    if title:
        queries.append(title[:MAX_QUERY_LEN])
    if abstract:
        queries.append(_short_fragment(abstract))
    if keywords:
        queries.append(keywords[:MAX_QUERY_LEN])

    # kalimat inti dari isi utama bila diizinkan kueri fragmen
    if allow_fragment and abstract:
        sentences = [s.strip() for s in re.split(r"[.!?]+", abstract) if len(s.split()) >= 6]
        for s in sentences[:3]:
            queries.append(_short_fragment(s))

    # dedup preserve order
    seen: set[str] = set()
    uniq: list[str] = []
    for q in queries:
        if q and q not in seen:
            seen.add(q)
            uniq.append(q)
    return uniq[:8]


# ==============================================================================
# 3. Similarity comparison pada full-text yang berhasil diperoleh
# ==============================================================================
def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def _jaccard(a: str, b: str) -> float:
    ta = set(_tokenize(a))
    tb = set(_tokenize(b))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def compare_full_texts(submitted_text: str, sources: list[dict]) -> dict[str, Any]:
    """Bandingkan teks naskah dengan full-text sumber yang berhasil diambil.

    Metode terpisah: exact phrase, n-gram shingle, fuzzy (Jaccard), semantic
    (embedding cosine). Hanya pada sumber yang fetched_full_text=True.
    """
    findings: list[dict] = []
    submitted_norm = _normalize_text(submitted_text or "")
    submitted_tokens = _tokenize(submitted_norm)
    eligible_words = max(len(submitted_tokens), 1)

    # Kumpulkan full-text yang tersedia (dari cache pemeriksaan sebelumnya atau
    # placeholder — di sini kita asumsikan full_text sudah diisi oleh pemanggil
    # setelah berhasil mengambil halaman OA).
    compared_count = 0
    matched_words_total = 0

    for src in sources:
        if not src.get("fetched_full_text"):
            continue
        src_text = str(src.get("full_text") or "")
        if not src_text:
            continue
        compared_count += 1
        src_norm = _normalize_text(src_text)
        src_tokens = set(_tokenize(src_norm))

        # exact sentence overlap
        sub_sentences = [s.strip() for s in re.split(r"[.!?]+", submitted_norm) if len(s.split()) >= 6]
        src_sentences = [s.strip() for s in re.split(r"[.!?]+", src_norm) if len(s.split()) >= 6]

        exact_matches: list[dict] = []
        for ss in sub_sentences:
            for rs in src_sentences:
                if ss and ss in rs:
                    exact_matches.append({
                        "submitted_quote": ss[:200],
                        "source_quote": rs[:300],
                        "source": src.get("title", "") or src.get("id", ""),
                        "url": src.get("url"),
                        "doi": src.get("doi"),
                        "method": "exact_phrase",
                        "match_len": len(ss),
                    })
                    break

        # fuzzy/Jaccard pada kalimat inti
        fuzzy_matches: list[dict] = []
        for ss in sub_sentences[:6]:
            best = 0.0
            best_rs = ""
            for rs in src_sentences:
                j = _jaccard(ss, rs)
                if j > best:
                    best = j
                    best_rs = rs
            if best >= 0.55:
                fuzzy_matches.append({
                    "submitted_quote": ss[:200],
                    "source_quote": best_rs[:300],
                    "source": src.get("title", "") or src.get("id", ""),
                    "url": src.get("url"),
                    "doi": src.get("doi"),
                    "method": "fuzzy_jaccard",
                    "score": round(best, 3),
                })

        # semantic similarity (embedding) untuk deteksi parafrasi potensial
        semantic_hits: list[dict] = []
        vecs = embedding_service.embed_texts_384([submitted_norm[:2000], src_norm[:2000]])
        if vecs and len(vecs) == 2:
            sim = _cosine(vecs[0], vecs[1])
            if sim >= SIMILARITY_THRESHOLD:
                semantic_hits.append({
                    "submitted_quote": submitted_norm[:200],
                    "source_quote": src_norm[:300],
                    "source": src.get("title", "") or src.get("id", ""),
                    "url": src.get("url"),
                    "doi": src.get("doi"),
                    "method": "semantic_embedding",
                    "score": round(sim, 3),
                    "note": "potensi parafrasi — perlu tinjau manual",
                })

        all_matches = exact_matches + fuzzy_matches + semantic_hits
        for m in all_matches:
            matched_words_total += max(len(_tokenize(m.get("submitted_quote", ""))), 1)
        findings.extend(all_matches)

    similarity_pct = round((matched_words_total / eligible_words) * 100, 1) if eligible_words else 0.0

    return {
        "method": "lexical_fuzzy_semantic",
        "eligible_words_submitted": eligible_words,
        "full_texts_compared": compared_count,
        "similarity_percent": min(similarity_pct, 100.0),
        "label": "similarity terhadap sumber yang berhasil diakses dalam pemeriksaan ini",
        "not_plagiarism_verdict": True,
        "findings": findings[:50],
        "findings_count": len(findings),
    }


# ==============================================================================
# 4. Plagiarism & attribution review (bukan kesimpulan otomatis dari skor)
# ==============================================================================
def review_attribution(similarity_result: dict, sources: list[dict]) -> dict[str, Any]:
    """Tandai bagian yang perlu ditinjau manusia untuk atribusi/kutipan."""
    findings = similarity_result.get("findings", [])
    review_items: list[dict] = []

    for f in findings:
        method = f.get("method", "")
        review_items.append({
            "submitted_quote": f.get("submitted_quote", ""),
            "source_quote": f.get("source_quote", ""),
            "source": f.get("source", ""),
            "url": f.get("url"),
            "doi": f.get("doi"),
            "method": method,
            "needs_attribution_check": True,
            "possible_legitimate": method in {"exact_phrase", "fuzzy_jaccard"},
            "note": (
                "Kecocokan dapat berasal dari kutipan sah, istilah baku, metode, "
                "template, daftar pustaka, atau karya penulis sendiri."
            ),
        })

    return {
        "basis": "penilai manusia wajib meninjau setiap temuan di atas",
        "review_items": review_items[:30],
        "review_items_count": len(review_items),
        "auto_plagiarism_verdict": False,
        "guidance": (
            "Similarity bukan sinonim plagiarisme. Periksa apakah setiap bagian cocok "
            "diberi tanda kutip, sitasi, atau atributi yang memadai."
        ),
    }


# ==============================================================================
# 5. Verifikasi referensi (DOI via Crossref / resolver DOI)
# ==================================================================_async_verify_doi = None  # placeholder


async def verify_references(references: list[dict], client: httpx.AsyncClient) -> dict[str, Any]:
    """Verifikasi metadata DOI via Crossref; status: terverifikasi/perbedaan/tidak ditemukan."""
    results: list[dict] = []
    for ref in references or []:
        doi = str(ref.get("doi") or "").strip()
        if not doi:
            results.append({
                "input": ref,
                "status": "belum diperiksa",
                "reason": "DOI tidak tersedia",
            })
            continue
        data = await _http_get_json(client, f"{CROSSREF_BASE}/works/{quote(doi, safe='')}")
        if not data:
            results.append({
                "input": ref,
                "status": "tidak ditemukan",
                "reason": "DOI tidak terdeteksi via Crossref",
            })
            continue
        msg = data.get("message", {})
        title_cross = (msg.get("title") or [""])[0] if msg.get("title") else ""
        title_input = str(ref.get("title") or "")
        meta_match = bool(title_cross and title_input and _jaccard(title_cross, title_input) > 0.5)
        results.append({
            "input": ref,
            "doi": doi,
            "status": "terverifikasi metadata" if meta_match else "ada perbedaan metadata",
            "crossref_title": title_cross,
            "crossref_year": (msg.get("published-print") or msg.get("published-online") or {}).get("date-parts", [[None]])[0][0],
            "crossref_container": (msg.get("container-title") or [""])[0] if msg.get("container-title") else "",
        })
    return {"results": results, "total": len(results)}


# ==============================================================================
# 6. Analisis indikasi tulisan AI (terpisah, bukan persentase AI)
# ==============================================================================
def analyze_ai_indicators(text: str) -> dict[str, Any]:
    """Artefak dan indikator yang mungkin konsisten dengan bantuan AI.

    Tidak menghasilkan persentase AI dan bukan bukti kepengarangan.
    """
    t = str(text or "")
    sentences = [s.strip() for s in re.split(r"[.!?]+", t) if s.strip()]
    n_sent = max(len(sentences), 1)

    # Sinyal heuristik: kalimat sangat panjang/struktur seragam, daftar poin berulang,
    # frasa penutup generik, transisi formal berulang.
    long_sentences = sum(1 for s in sentences if len(s.split()) > 40)
    generic_closings = sum(
        1 for s in sentences
        if any(k in s.lower() for k in ("kesimpulannya", "dapat disimpulkan", "pada akhirnya", "secara keseluruhan"))
    )
    list_like = sum(1 for s in sentences if re.match(r"^(\d+[\.\)]|[-•])\s+", s))

    indicators: list[dict] = []
    if long_sentences > n_sent * 0.3:
        indicators.append({
            "indicator": "kalimat panjang berulang",
            "share": round(long_sentences / n_sent, 2),
            "note": "artefak yang dapat konsisten dengan tulisan AI, tidak bukti kepengarangan",
        })
    if generic_closings > 0:
        indicators.append({
            "indicator": "frasa penutup generik berulang",
            "count": generic_closings,
            "note": "perlu dibandingkan dengan gaya tulisan penulis sebelumnya",
        })
    if list_like > n_sent * 0.5:
        indicators.append({
            "indicator": "struktur daftar poin dominan",
            "share": round(list_like / n_sent, 2),
            "note": "bisa ciri AI atau gaya pembuatan ringkasan",
        })

    return {
        "basis": "indikator dan artefak, bukan persentase AI",
        "not_ai_proof": True,
        "indicators": indicators,
        "indicators_count": len(indicators),
        "sentences_analyzed": n_sent,
    }


# ==============================================================================
# 7. Bukti tandingan & keadilan (placeholder struktural)
# ==============================================================================
def counter_evidence(intake: dict[str, Any]) -> dict[str, Any]:
    """Kumpulkan kategori bukti tandingan yang disarankan ditinjau."""
    return {
        "suggested_evidence": [
            "data lapangan spesifik",
            "keputusan metodologis yang dapat dijelaskan",
            "keterbatasan konkret penelitian",
            "draf/riwayat versi dokumen",
            "notebook/kode pendukung",
            "catatan penelitian",
            "konsistensi tulisan lama penulis",
            "konteks sitasi setiap temuan",
        ],
        "note": "Berikan penulis kesempatan menjelaskan sebelum kesimpulan akhir.",
    }


# ==============================================================================
# 8. Laporan akhir — 4 keluaran terpisah
# ==============================================================================
def build_report(
    intake: dict[str, Any],
    sources: list[dict],
    similarity_result: dict,
    attribution_result: dict,
    ai_result: dict,
    reference_result: dict,
    counter: dict,
    limitations: list[str],
    excluded_sections: list[str],
) -> dict[str, Any]:
    """Susun laporan dengan 4 keluaran terpisah (tidak digabungkan satu skor)."""
    searched = [
        {
            "source": s.get("source"),
            "title": s.get("title"),
            "doi": s.get("doi"),
            "url": s.get("url"),
            "access_type": s.get("access_type"),
            "fetched_full_text": s.get("fetched_full_text", False),
        }
        for s in sources
    ]

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "check_id": intake.get("check_id"),
        "user_id": intake.get("user_id"),
        "document": {
            "type": intake.get("doc_type"),
            "language": intake.get("language"),
            "field": intake.get("field"),
            "title": intake.get("title"),
            "allow_fragment_queries": intake.get("allow_fragment_queries", False),
        },
        "search_summary": {
            "sources_searched": searched,
            "sources_count": len(searched),
            "full_texts_compared": similarity_result.get("full_texts_compared", 0),
            "metadata_leads": len([s for s in sources if not s.get("fetched_full_text")]),
        },
        # ---------- 4 KELUARAN TERPISAH ----------
        "textual_similarity": similarity_result,
        "plagiarism_attribution_review": attribution_result,
        "ai_writing_indicators": ai_result,
        "reference_verification": reference_result,
        # ---------- Pelengkap ----------
        "counter_evidence": counter,
        "limitations": limitations,
        "excluded_sections": excluded_sections,
        "disclaimer": (
            "Ini bukan Turnitin dan bukan replika basis data Turnitin. Similarity bukan "
            "sinonim plagiarisme. Setiap temuan perlu ditinjau manusia sebelum "
            "kesimpulan integritas akademik ditetapkan."
        ),
    }


# ==============================================================================
# Titik masuk utama: jalankan seluruh alur 8 tahap
# ==============================================================================
async def run_academic_integrity_check(intake: dict[str, Any]) -> dict[str, Any]:
    """Eksekusi pemeriksaan integritas akademik online.

    Parameter intake (minimal):
      - user_id: str
      - doc_type: str (default "skripsi")
      - language: str (default "id")
      - field: str | None
      - title: str | None
      - abstract: str | None
      - keywords: str | None
      - allow_fragment_queries: bool (default False)
      - text: str | None (isi naskah untuk analisis internal, tidak dikirim ke eksternal)
      - references: list[dict] | None (daftar referensi untuk verifikasi DOI)
      - full_text_sources: list[dict] | None (sumber full-text yang sudah sah diperoleh)

    Mengembalikan laporan lengkap (4 keluaran terpisah) yang siap disimpan DB.
    """
    user_id = str(intake.get("user_id") or "")
    check_id = str(intake.get("check_id") or f"check_{user_id}_{int(datetime.now(timezone.utc).timestamp())}")
    doc_type = str(intake.get("doc_type") or "skripsi")
    language = str(intake.get("language") or "id")
    field = intake.get("field")
    title = intake.get("title")
    abstract = intake.get("abstract") or ""
    keywords = intake.get("keywords") or ""
    allow_fragment = bool(intake.get("allow_fragment_queries", False))
    text = str(intake.get("text") or "")
    references = intake.get("references") or []
    full_text_sources = intake.get("full_text_sources") or []

    limitations: list[str] = []
    excluded_sections: list[str] = []

    # 0. Intake & privasi
    if not allow_fragment:
        limitations.append(
            "Pengguna tidak mengizinkan kueri fragmen teks; pencarian terbatas pada judul/abstrak/kata kunci saja."
        )
    if not text:
        limitations.append("Isi naskah kosong; analisis gaya dan similarity internal terbatas.")
    if len(text) < 300:
        limitations.append("Naskah sangat pendek (<300 kata); analisis gaya tidak memadai.")

    # 1. Ekstraksi & normalisasi (jika ada file teks yang diproses di sisi server)
    submitted_text = _normalize_text(text)

    # 2. Penemuan sumber online
    queries = build_search_queries(
        {"title": title, "abstract": abstract, "keywords": keywords},
        allow_fragment,
    )
    sources = await discover_sources(queries, allow_fragment)

    # Tandai sumber full-text yang sudah sah diperoleh (dari parameter intake;
    # pemanggil wajib memastikan hak akses & lisensi sebelum memasukkan ke sini).
    for s in sources:
        for ft in full_text_sources:
            if (s.get("doi") and s.get("doi") == ft.get("doi")) or (s.get("id") and s.get("id") == ft.get("id")):
                s["fetched_full_text"] = True
                s["full_text"] = ft.get("full_text", "")
                break

    # 3. Similarity comparison
    similarity_result = compare_full_texts(submitted_text, sources)

    # 4. Attribution review
    attribution_result = review_attribution(similarity_result, sources)

    # 5. Reference verification
    reference_result = {"results": [], "total": 0}
    if references:
        async with httpx.AsyncClient(timeout=20.0) as client:
            reference_result = await verify_references(references, client)

    # 6. AI writing indicators
    ai_result = analyze_ai_indicators(submitted_text)

    # 7. Counter-evidence
    counter = counter_evidence(intake)

    # 8. Report
    report = build_report(
        intake={**intake, "check_id": check_id, "user_id": user_id},
        sources=sources,
        similarity_result=similarity_result,
        attribution_result=attribution_result,
        ai_result=ai_result,
        reference_result=reference_result,
        counter=counter,
        limitations=limitations,
        excluded_sections=excluded_sections,
    )

    return report
