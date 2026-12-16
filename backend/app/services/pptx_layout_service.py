import io
import math
import re
import textwrap
from pathlib import Path

_NAVY = (15, 23, 42)
_BLUE = (37, 99, 235)
_SKY = (56, 189, 248)
_BG = (248, 250, 252)
_WHITE = (255, 255, 255)
_TEXT = (30, 41, 59)
_MUTED = (100, 116, 139)
_BORDER = (226, 232, 240)
_TINT = (239, 246, 255)
_AMBER_BG = (254, 243, 199)
_AMBER_BD = (245, 158, 11)

_SLIDE_RE = re.compile(
    r"^(?:#{1,6}\s*)?(?:\*\*)?(?:slide|salindia)\s*(\d+)(?:\s*[—–:\-|]\s*(.+?))?(?:\*\*)?\s*$",
    re.I,
)
_DIAGRAM_RE = re.compile(
    r"^(?:[-*•]\s*)?(?:\*\*)?(?:diagram|bagan|skema|visual|gambar|ilustrasi|image(?:\s*query)?)\s*:\s*(?:\*\*)?\s*(.+)$",
    re.I,
)
_RULE_RE = re.compile(r"^[-*_─═=]{3,}$")
_CHATTER_RE = re.compile(
    r"^(halo|berikut|semoga|jika anda|kalau kamu|silakan|mau dikembangkan|catatan(?:\s+penyusunan)?\s*:|sumber bacaan pendukung)",
    re.I,
)
_TEXT_ONLY_TITLE_RE = re.compile(
    r"\b(agenda|daftar\s+isi|capaian\s+pembelajaran|tujuan\s+pembelajaran|gambaran\s+umum|"
    r"ringkasan|rangkuman|kesimpulan|penutup|terima\s+kasih|tanya\s+jawab|diskusi|"
    r"kuis|tugas|latihan|evaluasi|rubrik|referensi|daftar\s+pustaka|kontak|"
    r"definisi|pengertian|abstrak|manfaat|contoh(?:\s+penerapan|\s+kasus)?)\b",
    re.I,
)
_DIAGRAM_TITLE_RE = re.compile(
    r"\b(alur|proses|siklus|umpan\s+balik|sdlc|hierarki|piramida|dikw|tingkat\s+manajemen|"
    r"komponen|arsitektur|evolusi|tahapan|struktur|model|kerangka\s+kerja|ekosistem|integrasi)\b",
    re.I,
)


def _e(inches_val: float):
    from pptx.util import Emu, Inches
    return Emu(int(round(Inches(inches_val))))


def _rgb(t):
    from pptx.dml.color import RGBColor
    return RGBColor(*t)


def _clean(s: str) -> str:
    raw = str(s or "").strip()
    if not raw or re.fullmatch(r"[:\-_*─═=|\s]{3,}", raw):
        return ""
    if "|" in raw and re.fullmatch(r"[|\-: ]{3,}", raw):
        return ""
    if "|" in raw:
        parts = [
            ("—" if re.fullmatch(r"[:\-\s]+", c.strip()) else c.strip())
            for c in raw.strip("|").split("|")
        ]
        raw = " | ".join(p for p in parts if p != "")
    out = re.sub(r"\*\*([^*]+)\*\*", r"\1", raw)
    out = re.sub(r"\*([^ *\n][^*\n]*)\*", r"\1", out)
    out = re.sub(r"`([^`]+)`", r"\1", out)
    return out.strip()


def _is_kv(s: str) -> bool:
    if _DIAGRAM_RE.match(s.strip()):
        return False
    return bool(re.match(r"^(?:\*\*[^*]{1,36}:\*\*|[A-Za-z][A-Za-z0-9 /()-]{1,28}:)\s*\S", s.strip()))


def _strip_outro(lines: list[str]) -> list[str]:
    out = list(lines)
    while out and not out[-1].strip():
        out.pop()
    while out and _CHATTER_RE.match(_clean(out[-1])):
        out.pop()
        while out and not out[-1].strip():
            out.pop()
    for idx in range(len(out) - 1, max(-1, len(out) - 10), -1):
        if _RULE_RE.match(out[idx].strip()):
            tail = [x.strip() for x in out[idx + 1 :] if x.strip()]
            if tail and _CHATTER_RE.match(_clean(tail[0])):
                return out[:idx]
            break
    return out


def _parse_deck(title: str, body_text: str) -> tuple[dict, list[dict]]:
    lines = _strip_outro(str(body_text or "").splitlines())
    meta, raw_slides, cur = [], [], None
    has_exp = any(_SLIDE_RE.match(x.strip()) for x in lines)
    for ln in lines:
        s = ln.strip()
        if _CHATTER_RE.match(_clean(s)):
            continue
        m = _SLIDE_RE.match(s) if has_exp else None
        mh = re.match(r"^(#{1,3})\s+(.+)$", s) if not has_exp else None
        if m or mh:
            if cur and (has_exp or any(x.strip() for x in cur["lines"])):
                raw_slides.append(cur)
            num = m.group(1) if m else str(len(raw_slides) + 1)
            st = _clean((m.group(2) if m else mh.group(2)) or "")
            cur = {"num": num, "title": st, "lines": []}
        elif cur is None:
            if _is_kv(s):
                meta.append(s)
            elif not has_exp and s and not _RULE_RE.match(s):
                cur = {"num": "1", "title": title, "lines": [ln]}
        else:
            cur["lines"].append(ln)
    if cur and (has_exp or any(x.strip() for x in cur["lines"])):
        raw_slides.append(cur)
    cover = {"eyebrow": title.upper(), "title": title, "meta": list(meta)}
    if raw_slides and (
        raw_slides[0]["title"].lower() in ("judul", "cover", "title", "")
        or raw_slides[0]["title"].lower() == title.lower()
    ):
        first, hero = raw_slides.pop(0), None
        for ln in first["lines"]:
            s = ln.strip()
            if not s or _RULE_RE.match(s) or _DIAGRAM_RE.match(s):
                continue
            if re.match(r"^[-*•]\s+", s):
                item = re.sub(r"^[-*•]\s+", "", s).strip()
                if _clean(item) not in [_clean(x) for x in cover["meta"]]:
                    cover["meta"].append(item)
            elif hero is None:
                hero = _clean(s)
            elif _clean(s) not in [_clean(x) for x in cover["meta"]]:
                cover["meta"].append(s)
        if hero:
            cover["title"] = hero
    return cover, raw_slides


def _parse_items(lines: list[str]) -> dict:
    lead, bullets, nums, groups, table, note, diagram_spec = [], [], [], [], None, None, None
    i, n, cur_grp = 0, len(lines), None
    while i < n:
        raw = lines[i]
        s = raw.strip()
        if not s or _RULE_RE.match(s) or _CHATTER_RE.match(_clean(s)):
            i += 1
            continue
        mv = _DIAGRAM_RE.match(s)
        if mv:
            diagram_spec = _clean(mv.group(1)).strip("[]")
            i += 1
            continue
        if "|" in s and i + 1 < n and "|" in lines[i + 1] and re.search(r"-{2,}", lines[i + 1]):
            def _cells(r):
                return [c.strip() for c in r.strip().strip("|").split("|")]
            hdr = _cells(s)
            i += 2
            rows = [hdr]
            while i < n and "|" in lines[i] and lines[i].strip():
                r = _cells(lines[i])
                rows.append((r + [""] * len(hdr))[: len(hdr)])
                i += 1
            table, cur_grp = rows, None
            continue
        if re.match(r"^(?:[-*•]\s*)?(?:\*\*)?(?:catatan\s+dosen|kesimpulan|intisari|catatan\s+kunci|refleksi)\s*:(?:\*\*)?", s, re.I):
            cleaned_note = re.sub(r"^[-*•]\s*", "", s).strip()
            note = f"{note} {cleaned_note}".strip() if note else cleaned_note
            i += 1
            continue
        mn = re.match(r"^\d+[.)]\s+(.+)$", s)
        if mn:
            nums.append(mn.group(1).strip())
            cur_grp = None
            i += 1
            continue
        mb = re.match(r"^[-*•▪▸]\s+(.+)$", s)
        if mb:
            indent = len(raw) - len(raw.lstrip(" \t"))
            txt = mb.group(1).strip()
            (cur_grp[1] if cur_grp is not None else bullets).append((indent >= 2, txt))
            i += 1
            continue
        is_bh = bool(re.fullmatch(r"\*\*[^*]{2,54}:?\*\*:?", s))
        is_sh = s.endswith(":") and len(_clean(s)) <= 42
        nxt = next((lines[k].strip() for k in range(i + 1, n) if lines[k].strip()), "")
        if (is_bh or is_sh) and re.match(r"^[-*•▪▸]\s+", nxt):
            cur_grp = (_clean(s).rstrip(":"), [])
            groups.append(cur_grp)
            i += 1
            continue
        if bullets or groups or nums:
            if cur_grp is not None:
                cur_grp[1].append((True, s))
            else:
                note = f"{note} {s}".strip() if note else s
        else:
            lead.append(s)
        i += 1
    return {
        "lead": lead,
        "bullets": bullets,
        "nums": nums,
        "groups": groups,
        "table": table,
        "note": note,
        "diagram_spec": diagram_spec,
    }


def _fit_text(text: str, limit: int) -> str:
    """Potong pada batas kata — tidak pernah memotong kata di tengah."""
    t = " ".join(str(text or "").split())
    if len(t) <= limit:
        return t
    cut = t[:limit].rsplit(" ", 1)[0].rstrip(" ,;:—–-")
    return cut or t[:limit]


def _parse_node_pair(raw_node: str) -> tuple[str, str]:
    txt = _clean(raw_node)
    # Awalan generik "Node 1:" / "Tahap 2:" BUKAN label isi — buang agar label
    # kotak diagram adalah konsep sebenarnya dari slide (mis. dari format
    # lama model: "Node 1: Pengumpulan Data, menangkap fakta mentah").
    txt = re.sub(r"^(?:node|tahap|langkah|step)\s*\d+\s*[:\-—–.)]\s*", "", txt, flags=re.I)
    if ":" in txt:
        left, right = txt.split(":", 1)
        return _fit_text(left, 44), _fit_text(right, 80)
    m_par = re.match(r"^(.+?)\s*\(([^)]+)\)$", txt)
    if m_par:
        return _fit_text(m_par.group(1), 44), _fit_text(m_par.group(2), 80)
    if "," in txt:
        left, right = txt.split(",", 1)
        if 1 <= len(left.split()) <= 6 and len(left.strip()) <= 44:
            return _fit_text(left, 44), _fit_text(right, 80)
    return _fit_text(txt, 44), ""


_ID_STOPWORDS = {
    "dan", "yang", "untuk", "dari", "dengan", "pada", "adalah", "ini", "itu",
    "dalam", "atau", "sebagai", "oleh", "dapat", "melalui", "setiap", "secara",
    "tidak", "juga", "akan", "kepada", "antara", "serta", "pada",
}


def _sig_tokens(text: str) -> set[str]:
    return {
        t for t in re.findall(r"[a-z]{4,}", str(text or "").lower())
        if t not in _ID_STOPWORDS
    }


def _slide_corpus_tokens(slide_title: str, data: dict) -> set[str]:
    parts = [slide_title or "", " ".join(data.get("lead") or [])]
    parts += [txt for _sub, txt in data.get("bullets") or []]
    parts += list(data.get("nums") or [])
    for _gt, gi in data.get("groups") or []:
        parts += [txt for _sub, txt in gi]
    if data.get("note"):
        parts.append(str(data["note"]))
    return _sig_tokens(" ".join(parts))


def _spec_matches_slide(nodes: list[tuple[str, str]], corpus: set[str]) -> bool:
    """Spesifikasi Diagram harus benar-benar berasal dari isi slide ini:
    minimal separuh label node punya token signifikan yang muncul di slide."""
    if not nodes or not corpus:
        return False
    hits = 0
    for lbl, sub in nodes:
        toks = _sig_tokens(lbl) or _sig_tokens(sub)
        if toks and toks & corpus:
            hits += 1
    return hits / len(nodes) >= 0.5


def _labeled_lead(item: str) -> tuple[str, str] | None:
    """Label eksplisit dari item slide (**Label**: ... / Label: ...) — verbatim."""
    s = str(item or "").strip()
    m_bold = re.match(r"^\*\*([^*]{2,44})\*\*\s*[:\-—–]?\s*(.*)$", s)
    if m_bold:
        lbl = _clean(m_bold.group(1)).rstrip(":")
        desc = _clean(m_bold.group(2))
        return (_fit_text(lbl, 44), _fit_text(re.split(r"[.;]", desc, maxsplit=1)[0], 80)) if lbl else None
    m_kv = re.match(r"^([A-Za-z][A-Za-z0-9 /()\-]{1,40}):\s+(.+)$", s)
    if m_kv:
        return _fit_text(_clean(m_kv.group(1)), 44), _fit_text(re.split(r"[.;]", _clean(m_kv.group(2)), maxsplit=1)[0], 80)
    return None


def _infer_kind(raw_hint: str) -> str:
    lo = (raw_hint or "").lower()
    if any(k in lo for k in ("piramida", "hierarki", "dikw", "tingkat")):
        return "piramida"
    if any(k in lo for k in ("siklus", "umpan balik", "feedback", "sdlc")):
        return "siklus"
    if any(k in lo for k in ("komponen", "arsitektur", "ekosistem", "struktur")):
        return "komponen"
    if any(k in lo for k in ("evolusi", "timeline", "sejarah", "era")):
        return "evolusi"
    return "alur"


def _diagram_candidate(slide_title: str, data: dict) -> tuple[dict | None, int]:
    """Kandidat diagram untuk SATU slide beserta skor kelayakannya.

    Aturan konten-sensitif (permintaan: gambar identik dengan isi slide
    aktif, tidak semua slide bergambar):
    - Jalur utama: baris `Diagram:` eksplisit dari penulis slide, node-nya
      wajib terbukti berasal dari isi slide itu (_spec_matches_slide).
      Skor tertinggi — penulis memang bermaksud menggambar slide ini.
    - Jalur inferensi (tanpa spec): HANYA dari item berlabel eksplisit
      (**Label**: ... / Label: ...) pada slide berjudul konseptual.
      Prosa panjang tanpa label TIDAK digambar — label terpotong dari
      kalimat panjang bukan representasi identik isinya, dan daftar
      bernomor itu sendiri sudah menampilkan urutan dengan jelas.
    Skor dipakai alokasi kuota deck (build_pptx_print_ready), bukan
    urutan slide — slide paling layak didahulukan.
    """
    if data["table"] or 2 <= len(data["groups"]) <= 4:
        return None, 0
    if _TEXT_ONLY_TITLE_RE.search(slide_title or ""):
        return None, 0

    spec = str(data.get("diagram_spec") or "").strip()
    kind = _infer_kind(slide_title)
    nodes: list[tuple[str, str]] = []

    if spec:
        spec_has_kind = False
        if "|" in spec:
            left, right = spec.split("|", 1)
            kind = _infer_kind(left)
            spec_has_kind = left.strip().lower() in {"siklus", "piramida", "komponen", "evolusi", "alur"}
            spec_body = right.strip()
        else:
            spec_body = spec

        has_english_only = bool(re.fullmatch(r"[A-Za-z0-9 ,_-]+", spec_body)) and "->" not in spec_body and ">" not in spec_body
        if not has_english_only:
            raw_parts = re.split(r"\s*(?:->|→|=>|>|;)\s*", spec_body)
            for p in raw_parts:
                if len(_clean(p)) >= 2:
                    nodes.append(_parse_node_pair(p))
            nodes = nodes[:5]

        if len(nodes) >= 3 and _spec_matches_slide(nodes, _slide_corpus_tokens(slide_title, data)):
            model = {"kind": kind, "title": _fit_text(_clean(slide_title), 44), "nodes": nodes}
            return model, 30 + (5 if spec_has_kind else 0)
        return None, 0

    if _DIAGRAM_TITLE_RE.search(slide_title or ""):
        source_items = list(data["nums"]) + [txt for is_sub, txt in data["bullets"] if not is_sub]
        for item in source_items:
            lead = _labeled_lead(item)
            if lead:
                nodes.append(lead)
            if len(nodes) >= 5:
                break
        if len(nodes) >= 3:
            model = {"kind": kind, "title": _fit_text(_clean(slide_title), 44), "nodes": nodes[:5]}
            return model, 20

    return None, 0


def _extract_diagram_model(slide_title: str, data: dict) -> dict | None:
    return _diagram_candidate(slide_title, data)[0]


def _load_fonts(scale: int = 2):
    from PIL import ImageFont
    bold_p = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    reg_p = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    try:
        return {
            "badge": ImageFont.truetype(bold_p, 18 * scale),
            "h1": ImageFont.truetype(bold_p, 23 * scale),
            "node_t": ImageFont.truetype(bold_p, 21 * scale),
            "node_s": ImageFont.truetype(reg_p, 16 * scale),
            "small_b": ImageFont.truetype(bold_p, 16 * scale),
            "small": ImageFont.truetype(reg_p, 15 * scale),
        }
    except Exception:
        d = ImageFont.load_default()
        return {"badge": d, "h1": d, "node_t": d, "node_s": d, "small_b": d, "small": d}


def _draw_arrow_line(draw, pts: list[tuple[int, int]], color, width: int, head_len: int = 22):
    if len(pts) < 2:
        return
    draw.line(pts, fill=color, width=width, joint="curve")
    x1, y1 = pts[-2]
    x2, y2 = pts[-1]
    ang = math.atan2(y2 - y1, x2 - x1)
    a1 = ang + math.pi * 0.82
    a2 = ang - math.pi * 0.82
    p1 = (int(x2 + head_len * math.cos(a1)), int(y2 + head_len * math.sin(a1)))
    p2 = (int(x2 + head_len * math.cos(a2)), int(y2 + head_len * math.sin(a2)))
    draw.polygon([(x2, y2), p1, p2], fill=color)


def _draw_wrapped(draw, xy: tuple[int, int], text: str, font, fill, max_chars: int, max_lines: int, line_h: int, center: bool = False, box_w: int = 0):
    lines = textwrap.wrap(str(text or "").strip(), width=max(10, max_chars))[:max_lines]
    x, y = xy
    for idx, ln in enumerate(lines):
        dx = x
        if center and box_w > 0:
            bbox = draw.textbbox((0, 0), ln, font=font)
            tw = bbox[2] - bbox[0]
            dx = x + max(0, (box_w - tw) // 2)
        draw.text((dx, y + idx * line_h), ln, fill=fill, font=font)
    return len(lines)


def _render_schematic_png(model: dict) -> tuple[int, int, io.BytesIO]:
    """Render diagram skematik 2x supersampled anti-aliased tanpa gambar luar & tanpa teks terpotong."""
    from PIL import Image, ImageDraw
    S = 2
    W, H = 900 * S, 680 * S
    img = Image.new("RGB", (W, H), _WHITE)
    draw = ImageDraw.Draw(img)
    fonts = _load_fonts(S)

    # Bingkai kartu skematik + header navy
    draw.rounded_rectangle((4, 4, W - 5, H - 5), radius=24 * S, fill=_WHITE, outline=_BORDER, width=2 * S)
    draw.rounded_rectangle((4, 4, W - 5, 64 * S), radius=22 * S, fill=_NAVY)
    draw.rectangle((4, 42 * S, W - 5, 64 * S), fill=_NAVY)

    kind_titles = {
        "piramida": "SKEMA PIRAMIDA & TINGKATAN SISTEM",
        "siklus": "DIAGRAM SIKLUS & UMPAN BALIK TERTUTUP",
        "komponen": "ARSITEKTUR & EKOSISTEM KOMPONEN",
        "evolusi": "LINI MASA EVOLUSI & PARADIGMA",
        "alur": "DIAGRAM ALUR & TAHAPAN TRANSFORMASI",
    }
    draw.text((28 * S, 20 * S), kind_titles.get(model["kind"], "DIAGRAM SKEMATIK KONSEP"), fill=_SKY, font=fonts["badge"])

    nodes = model["nodes"]
    n = len(nodes)
    top_y = 84 * S
    bot_y = H - 24 * S
    usable_h = bot_y - top_y
    kind = model["kind"]

    if kind == "piramida":
        # Piramida bertingkat di sisi kiri + keterangan lengkap di sisi kanan (bebas pemotongan teks)
        pyr_left = 30 * S
        pyr_w = 340 * S
        pyr_cx = pyr_left + pyr_w // 2
        desc_x = 392 * S
        desc_w = W - desc_x - 28 * S
        gap = 12 * S
        tier_h = (usable_h - gap * (n - 1)) // max(1, n)
        # Urutan puncak (atas) ke dasar (bawah): balik jika node 1 adalah operasional
        ordered = list(reversed(nodes)) if any(k in nodes[0][0].lower() for k in ("operasional", "transaksi", "tps", "data")) else list(nodes)
        palette = [_NAVY, _BLUE, (14, 116, 144), (30, 64, 175), (51, 65, 85)]

        for idx, (lbl, sub) in enumerate(ordered):
            y0 = top_y + idx * (tier_h + gap)
            y1 = y0 + tier_h
            t_top = 0.24 + 0.72 * (idx / max(1, n))
            t_bot = 0.24 + 0.72 * ((idx + 1) / max(1, n))
            w_top = int(pyr_w * t_top)
            w_bot = int(pyr_w * t_bot)
            poly = [
                (pyr_cx - w_top // 2, y0),
                (pyr_cx + w_top // 2, y0),
                (pyr_cx + w_bot // 2, y1),
                (pyr_cx - w_bot // 2, y1),
            ]
            c_fill = palette[idx % len(palette)]
            draw.polygon(poly, fill=c_fill, outline=_WHITE)
            # Penanda tingkat dari label node itu sendiri (identik isi slide),
            # bukan nomor abstrak — kata pertama label, dipotong aman.
            tier_lbl = (lbl.split()[0][:12] if lbl.split() else f"T{n - idx}")
            draw.text((pyr_cx - 14 * S, y0 + tier_h // 2 - 12 * S), tier_lbl, fill=_WHITE, font=fonts["badge"])

            # Konektor horizontal ke kartu keterangan kanan
            mid_y = (y0 + y1) // 2
            _draw_arrow_line(draw, [(pyr_cx + (w_top + w_bot) // 4 + 6 * S, mid_y), (desc_x - 6 * S, mid_y)], _BLUE, 3 * S, 14 * S)

            draw.rounded_rectangle((desc_x, y0, desc_x + desc_w, y1), radius=14 * S, fill=_TINT if idx % 2 == 0 else _BG, outline=_BLUE if idx == 0 else _BORDER, width=2 * S)
            used_l = _draw_wrapped(draw, (desc_x + 14 * S, y0 + 10 * S), lbl, fonts["node_t"], _NAVY, max_chars=28, max_lines=2, line_h=24 * S)
            if sub:
                _draw_wrapped(draw, (desc_x + 14 * S, y0 + (14 + used_l * 23) * S), sub, fonts["node_s"], _TEXT, max_chars=34, max_lines=2, line_h=19 * S)

    elif kind == "siklus":
        # Bar kontrol atas berisi judul slide ini sendiri — bukan teks generik
        # yang tidak ada di konten slide.
        ctrl_h = 54 * S
        draw.rounded_rectangle((36 * S, top_y, W - 36 * S, top_y + ctrl_h), radius=14 * S, fill=_NAVY)
        _draw_wrapped(draw, (48 * S, top_y + 15 * S), model["title"].upper(), fonts["small_b"], _WHITE, max_chars=48, max_lines=1, line_h=20 * S, center=True, box_w=W - 96 * S)

        main_nodes = nodes[:4]
        m = len(main_nodes)
        box_y = top_y + ctrl_h + 52 * S
        box_h = 260 * S
        gap_x = 34 * S
        box_w = (W - 72 * S - gap_x * (m - 1)) // max(1, m)

        for idx, (lbl, sub) in enumerate(main_nodes):
            bx = 36 * S + idx * (box_w + gap_x)
            # Panah kontrol dari atas ke setiap tahap
            _draw_arrow_line(draw, [(bx + box_w // 2, top_y + ctrl_h), (bx + box_w // 2, box_y - 6 * S)], _MUTED, 3 * S, 14 * S)

            fill_c = _TINT if idx % 2 == 0 else _WHITE
            draw.rounded_rectangle((bx, box_y, bx + box_w, box_y + box_h), radius=16 * S, fill=fill_c, outline=_BLUE, width=3 * S)
            draw.rounded_rectangle((bx, box_y, bx + box_w, box_y + 42 * S), radius=14 * S, fill=_NAVY if idx == 0 else _BLUE)
            draw.rectangle((bx, box_y + 24 * S, bx + box_w, box_y + 42 * S), fill=_NAVY if idx == 0 else _BLUE)
            draw.text((bx + 14 * S, box_y + 10 * S), f"TAHAP 0{idx + 1}", fill=_WHITE, font=fonts["small_b"])

            used_l = _draw_wrapped(draw, (bx + 14 * S, box_y + 56 * S), lbl, fonts["node_t"], _NAVY, max_chars=max(12, box_w // (12 * S)), max_lines=3, line_h=25 * S)
            if sub:
                _draw_wrapped(draw, (bx + 14 * S, box_y + (66 + used_l * 25) * S), sub, fonts["node_s"], _TEXT, max_chars=max(14, box_w // (10 * S)), max_lines=4, line_h=20 * S)

            if idx < m - 1:
                mid_y = box_y + box_h // 2
                _draw_arrow_line(draw, [(bx + box_w, mid_y), (bx + box_w + gap_x - 4 * S, mid_y)], _BLUE, 4 * S, 16 * S)

        # Jalur Umpan Balik (Feedback Loop) dari Output kembali ke Input
        fb_y = box_y + box_h + 68 * S
        start_x = 36 * S + (m - 1) * (box_w + gap_x) + box_w // 2
        end_x = 36 * S + box_w // 2
        _draw_arrow_line(
            draw,
            [(start_x, box_y + box_h), (start_x, fb_y), (end_x, fb_y), (end_x, box_y + box_h + 6 * S)],
            _AMBER_BD,
            4 * S,
            18 * S,
        )
        fb_badge_w = 560 * S
        fb_bx = (W - fb_badge_w) // 2
        draw.rounded_rectangle((fb_bx, fb_y - 22 * S, fb_bx + fb_badge_w, fb_y + 22 * S), radius=12 * S, fill=_AMBER_BG, outline=_AMBER_BD, width=2 * S)
        # Label umpan balik dari node nyata slide ini (node terakhir -> node pertama).
        fb_text = f"{main_nodes[-1][0]} → {main_nodes[0][0]}"
        _draw_wrapped(draw, (fb_bx + 10 * S, fb_y - 11 * S), fb_text, fonts["small_b"], _NAVY, max_chars=52, max_lines=1, line_h=18 * S, center=True, box_w=fb_badge_w - 20 * S)

    elif kind == "komponen":
        # Hub pusat terhubung ke node-node komponen di sekelilingnya
        hub_w, hub_h = 340 * S, 96 * S
        hub_x = (W - hub_w) // 2
        hub_y = top_y + (usable_h - hub_h) // 2
        hub_cx, hub_cy = W // 2, hub_y + hub_h // 2

        positions = [
            (36 * S, top_y + 8 * S),
            (W - 36 * S - 360 * S, top_y + 8 * S),
            (36 * S, bot_y - 154 * S),
            (W - 36 * S - 360 * S, bot_y - 154 * S),
            ((W - 380 * S) // 2, top_y + 4 * S),
        ]
        # Jika 5 node, atur 2 atas, 1 tengah-samping/bawah, 2 bawah agar tidak menabrak hub
        if n == 5:
            positions = [
                (32 * S, top_y + 6 * S),
                (W - 32 * S - 375 * S, top_y + 6 * S),
                (32 * S, bot_y - 148 * S),
                (W - 32 * S - 375 * S, bot_y - 148 * S),
                ((W - 410 * S) // 2, bot_y - 148 * S),
            ]
            # Geser 2 kartu bawah ke pojok kiri-kanan atas/tengah jika 5 node
            positions = [
                (32 * S, top_y + 4 * S),
                (W - 32 * S - 375 * S, top_y + 4 * S),
                (32 * S, hub_y - 12 * S),
                (W - 32 * S - 375 * S, hub_y - 12 * S),
                ((W - 420 * S) // 2, bot_y - 142 * S),
            ]
            hub_w, hub_h = 230 * S, 118 * S
            hub_x = (W - hub_w) // 2
            hub_y = top_y + 185 * S
            hub_cx, hub_cy = W // 2, hub_y + hub_h // 2

        card_w = 290 * S if n == 5 else 365 * S
        card_h = 136 * S
        if n == 5:
            positions = [
                (32 * S, top_y + 6 * S),
                (W - 32 * S - card_w, top_y + 6 * S),
                (32 * S, hub_y - 10 * S),
                (W - 32 * S - card_w, hub_y - 10 * S),
                ((W - 380 * S) // 2, bot_y - card_h - 6 * S),
            ]

        for idx, (lbl, sub) in enumerate(nodes[:5]):
            cw_i = 380 * S if (n == 5 and idx == 4) else card_w
            cx_i, cy_i = positions[idx]
            ncx = cx_i + cw_i // 2
            ncy = cy_i + card_h // 2
            _draw_arrow_line(draw, [(hub_cx, hub_cy), (ncx, ncy)], _BLUE, 3 * S, 14 * S)

        # Gambar hub pusat di atas garis konektor
        draw.rounded_rectangle((hub_x, hub_y, hub_x + hub_w, hub_y + hub_h), radius=18 * S, fill=_NAVY, outline=_SKY, width=3 * S)
        _draw_wrapped(draw, (hub_x + 12 * S, hub_y + 24 * S), model["title"], fonts["node_t"], _WHITE, max_chars=18, max_lines=3, line_h=24 * S, center=True, box_w=hub_w - 24 * S)

        for idx, (lbl, sub) in enumerate(nodes[:5]):
            cw_i = 380 * S if (n == 5 and idx == 4) else card_w
            cx_i, cy_i = positions[idx]
            draw.rounded_rectangle((cx_i, cy_i, cx_i + cw_i, cy_i + card_h), radius=14 * S, fill=_TINT, outline=_BLUE, width=2 * S)
            draw.rectangle((cx_i, cy_i + 14 * S, cx_i + 8 * S, cy_i + card_h - 14 * S), fill=_BLUE)
            used_l = _draw_wrapped(draw, (cx_i + 18 * S, cy_i + 12 * S), f"{idx + 1}. {lbl}", fonts["node_t"], _NAVY, max_chars=max(16, cw_i // (12 * S)), max_lines=2, line_h=23 * S)
            if sub:
                _draw_wrapped(draw, (cx_i + 18 * S, cy_i + (18 + used_l * 23) * S), sub, fonts["node_s"], _TEXT, max_chars=max(20, cw_i // (10 * S)), max_lines=3, line_h=19 * S)

    else:
        # Lini masa evolusi atau alur tahapan dengan kartu penuh lebar dan konektor panah
        gap = 22 * S
        box_h = min(102 * S, (usable_h - gap * (n - 1)) // max(1, n))
        spine_x = 64 * S
        if n > 1:
            first_cy = top_y + box_h // 2
            last_cy = top_y + (n - 1) * (box_h + gap) + box_h // 2
            draw.line([(spine_x, first_cy), (spine_x, last_cy)], fill=_BLUE, width=5 * S)

        for idx, (lbl, sub) in enumerate(nodes):
            by = top_y + idx * (box_h + gap)
            cy = by + box_h // 2
            r = 24 * S
            c_node = _NAVY if idx == 0 else _BLUE
            draw.ellipse((spine_x - r, cy - r, spine_x + r, cy + r), fill=c_node, outline=_WHITE, width=3 * S)
            draw.text((spine_x - 8 * S, cy - 11 * S), f"{idx + 1}", fill=_WHITE, font=fonts["badge"])

            card_x = 108 * S
            card_w = W - card_x - 32 * S
            _draw_arrow_line(draw, [(spine_x + r, cy), (card_x - 4 * S, cy)], _BLUE, 3 * S, 12 * S)
            draw.rounded_rectangle((card_x, by, card_x + card_w, by + box_h), radius=14 * S, fill=_TINT if idx % 2 == 0 else _BG, outline=_BLUE if idx == 0 else _BORDER, width=2 * S)

            used_l = _draw_wrapped(draw, (card_x + 18 * S, by + 12 * S), lbl, fonts["node_t"], _NAVY, max_chars=38, max_lines=2, line_h=24 * S)
            if sub:
                _draw_wrapped(draw, (card_x + 18 * S, by + (16 + used_l * 24) * S), sub, fonts["node_s"], _TEXT, max_chars=46, max_lines=2, line_h=19 * S)

    out = img.resize((900, 680), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, format="PNG", optimize=True)
    buf.seek(0)
    return 900, 680, buf


def _set_bg(slide, color):
    fill = slide.background.fill
    fill.solid()
    fill.fore_color.rgb = _rgb(color)


def _rect(slide, x, y, w, h, fill, border=None, rounded=False):
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Pt
    st = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
    sh = slide.shapes.add_shape(st, _e(x), _e(y), _e(w), _e(h))
    if rounded:
        sh.adjustments[0] = 0.05
    sh.fill.solid()
    sh.fill.fore_color.rgb = _rgb(fill)
    if border:
        sh.line.color.rgb = _rgb(border)
        sh.line.width = Pt(1)
    else:
        sh.line.fill.background()
    return sh


def _runs(p, text: str, size: float, color=_TEXT, bold=False):
    from pptx.util import Pt
    for tok in re.split(r"(\*\*[^*]+\*\*|\*[^*\n]+\*|`[^`]+`)", str(text or "")):
        if not tok:
            continue
        r = p.add_run()
        r.font.name = "Calibri"
        r.font.size = Pt(size)
        r.font.color.rgb = _rgb(color)
        if tok.startswith("**") and tok.endswith("**"):
            r.text = tok[2:-2]
            r.font.bold = True
            r.font.color.rgb = _rgb(_NAVY if color == _TEXT else color)
        elif tok.startswith("*") and tok.endswith("*"):
            r.text = tok[1:-1]
            r.font.italic = True
            r.font.bold = bold
        elif tok.startswith("`") and tok.endswith("`"):
            r.text = tok[1:-1]
            r.font.name = "Courier New"
            r.font.size = Pt(max(9.5, size - 1))
        else:
            r.text = tok
            r.font.bold = bold


def _tb(slide, x, y, w, h):
    tb = slide.shapes.add_textbox(_e(x), _e(y), _e(w), _e(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = _e(0.05)
    tf.margin_top = tf.margin_bottom = _e(0.02)
    return tf


def _add_cover(prs, cover: dict, total: int):
    from pptx.util import Pt
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    _set_bg(slide, _NAVY)
    _rect(slide, 0, 0, 0.28, 7.5, _BLUE)
    _rect(slide, 9.45, 0, 3.883, 7.5, (23, 37, 84))
    _rect(slide, 9.45, 0, 0.06, 7.5, _SKY)
    tf = _tb(slide, 0.9, 1.25, 8.1, 0.5)
    _runs(tf.paragraphs[0], cover["eyebrow"], 13, _SKY, bold=True)
    tf2 = _tb(slide, 0.9, 1.85, 8.2, 2.3)
    _runs(tf2.paragraphs[0], cover["title"], 36 if len(cover["title"]) <= 45 else 29, _WHITE, bold=True)
    _rect(slide, 0.9, 4.25, 1.9, 0.07, _SKY)
    if cover["meta"]:
        mtf = _tb(slide, 0.9, 4.65, 8.1, 2.1)
        for idx, item in enumerate(cover["meta"][:5]):
            p = mtf.paragraphs[0] if idx == 0 else mtf.add_paragraph()
            p.space_after = Pt(7)
            _runs(p, item, 14, (203, 213, 225))

    _rect(slide, 9.85, 1.35, 3.1, 2.15, (30, 41, 59), border=_SKY, rounded=True)
    stf = _tb(slide, 10.0, 1.55, 2.8, 1.8)
    _runs(stf.paragraphs[0], f"{total}", 54, _SKY, bold=True)
    _runs(stf.add_paragraph(), "SLIDE BAHAN AJAR", 11.5, (203, 213, 225), bold=True)

    _rect(slide, 9.85, 3.85, 3.1, 2.25, (30, 41, 59), border=_BLUE, rounded=True)
    itf = _tb(slide, 10.05, 4.05, 2.75, 1.9)
    _runs(itf.paragraphs[0], "CAKUPAN PERKULIAHAN", 10.5, _SKY, bold=True)
    p2 = itf.add_paragraph()
    p2.space_before = Pt(8)
    _runs(p2, "Landasan Teori, Mekanisme Teknis, Studi Kasus & Evaluasi", 13, _WHITE)


def _chrome(slide, deck_title: str, slide_title: str, idx: int, total: int):
    from pptx.enum.text import PP_ALIGN
    _set_bg(slide, _BG)
    _rect(slide, 0, 0, 13.333, 0.1, _NAVY)
    _runs(_tb(slide, 0.75, 0.26, 9.5, 0.30).paragraphs[0], f"SLIDE {idx:02d}  •  {deck_title.upper()[:60]}", 9.5, _MUTED, bold=True)
    _runs(_tb(slide, 0.75, 0.54, 11.8, 0.66).paragraphs[0], slide_title, 23 if len(slide_title) <= 54 else 19.5, _NAVY, bold=True)
    _rect(slide, 0.75, 1.20, 1.15, 0.05, _BLUE)
    _rect(slide, 0.75, 6.96, 11.83, 0.015, _BORDER)
    _runs(_tb(slide, 0.75, 7.02, 7.5, 0.3).paragraphs[0], deck_title[:60], 9, _MUTED)
    p = _tb(slide, 10.5, 7.02, 2.08, 0.3).paragraphs[0]
    p.alignment = PP_ALIGN.RIGHT
    _runs(p, f"{idx} / {total}", 9.5, _NAVY, bold=True)


def _draw_callout(slide, text: str, y: float, width: float = 11.83) -> float:
    clean_len = len(_clean(text))
    h = 0.68 if clean_len <= 115 else (0.94 if clean_len <= 230 else 1.16)
    fs = 12.5 if clean_len <= 150 else 11.3
    _rect(slide, 0.75, y, width, h, _TINT, border=(191, 219, 254), rounded=True)
    _rect(slide, 0.75, y, 0.09, h, _BLUE)
    p = _tb(slide, 0.98, y + 0.08, width - 0.34, h - 0.14).paragraphs[0]
    p.line_spacing = 1.15
    _runs(p, text, fs, _NAVY)
    return y + h + 0.16


def _draw_bullets(slide, items: list[tuple[bool, str]], x: float, y: float, w: float, h: float, size: float):
    from pptx.enum.text import PP_ALIGN
    from pptx.util import Pt
    tf = _tb(slide, x, y, w, h)
    for i, (is_sub, txt) in enumerate(items):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.space_after = Pt(5.5 if size >= 12.5 else 3.8)
        p.line_spacing = 1.16
        p.level = 1 if is_sub else 0
        if len(_clean(txt)) > 110:
            p.alignment = PP_ALIGN.JUSTIFY
        _runs(p, "◦  " if is_sub else "▸  ", size, _BLUE if not is_sub else _MUTED, bold=not is_sub)
        _runs(p, txt, size - (0.8 if is_sub else 0), _TEXT)


def _render_content(slide, data: dict, slide_title: str, diagram_model: dict | None = None):
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    has_diag = diagram_model is not None and not data["table"]
    main_w = 7.15 if has_diag else 11.83
    y = _draw_callout(slide, " ".join(data["lead"]), 1.38, width=main_w) if data["lead"] else 1.38
    note_clean = _clean(data["note"] or "")
    note_h = (0.64 if len(note_clean) > 125 else 0.52) if data["note"] else 0.0
    bottom_limit = (6.84 - note_h - 0.12) if data["note"] else 6.84
    avail_h = max(1.6, bottom_limit - y)

    if has_diag:
        diag_w, diag_h, diag_buf = _render_schematic_png(diagram_model)
        box_x, box_y, box_w, box_h = 8.10, y, 4.48, avail_h
        sc = min(box_w / diag_w, box_h / diag_h)
        dw, dh = diag_w * sc, diag_h * sc
        px = box_x + (box_w - dw) / 2
        py = box_y + (box_h - dh) / 2
        slide.shapes.add_picture(diag_buf, _e(px), _e(py), width=_e(dw), height=_e(dh))

    if data["table"]:
        rows = data["table"]
        tbl = slide.shapes.add_table(
            len(rows),
            len(rows[0]),
            _e(0.75),
            _e(y),
            _e(11.83),
            _e(min(avail_h, 0.62 * len(rows) + 0.3)),
        ).table
        for r_i, row in enumerate(rows):
            for c_i, val in enumerate(row):
                cell = tbl.cell(r_i, c_i)
                cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                cell.fill.solid()
                cell.fill.fore_color.rgb = _rgb(_NAVY if r_i == 0 else (_WHITE if r_i % 2 else _BG))
                _runs(cell.text_frame.paragraphs[0], val, 11.8, _WHITE if r_i == 0 else _TEXT, bold=(r_i == 0))
    elif 2 <= len(data["groups"]) <= 4:
        grps = data["groups"]
        cols = 2 if (has_diag or len(grps) != 3) else 3
        rc = (len(grps) + cols - 1) // cols
        cw, ch = (main_w - 0.22 * (cols - 1)) / cols, (avail_h - 0.20 * (rc - 1)) / rc
        tot_grp_chars = sum(len(x[1]) for _, gi in grps for x in gi)
        fs = 11.2 if (has_diag or rc > 1 or tot_grp_chars > 650) else 12.2
        for idx, (gt, gi) in enumerate(grps):
            gx, gy = 0.75 + (idx % cols) * (cw + 0.22), y + (idx // cols) * (ch + 0.20)
            _rect(slide, gx, gy, cw, ch, _WHITE, border=_BORDER, rounded=True)
            _rect(slide, gx, gy, cw, 0.08, _BLUE if idx % 2 == 0 else _NAVY)
            _runs(_tb(slide, gx + 0.14, gy + 0.12, cw - 0.28, 0.34).paragraphs[0], gt, 13.0 if has_diag else 13.8, _NAVY, bold=True)
            _draw_bullets(slide, gi, gx + 0.14, gy + 0.48, cw - 0.28, ch - 0.54, fs)
    elif data["nums"]:
        nums = data["nums"]
        sh = min(0.96, avail_h / max(1, len(nums)))
        tot_num_chars = sum(len(_clean(t)) for t in nums)
        fs = 11.5 if (has_diag or len(nums) > 5 or tot_num_chars > 620) else 12.8
        for idx, txt in enumerate(nums):
            ny = y + idx * sh
            _rect(slide, 0.75, ny + 0.04, 0.42, 0.38, _BLUE, rounded=True)
            p = _tb(slide, 0.75, ny + 0.06, 0.42, 0.30).paragraphs[0]
            p.alignment = PP_ALIGN.CENTER
            _runs(p, f"{idx + 1:02d}", 11.0, _WHITE, bold=True)
            np_p = _tb(slide, 1.28, ny + 0.04, main_w - 0.56, sh - 0.04).paragraphs[0]
            np_p.line_spacing = 1.15
            if len(_clean(txt)) > 95:
                np_p.alignment = PP_ALIGN.JUSTIFY
            _runs(np_p, txt, fs, _TEXT)
    else:
        items = list(data["bullets"])
        for gt, gi in data["groups"]:
            items.append((False, f"**{gt}**"))
            items.extend((True, x[1]) for x in gi)
        tch = sum(len(_clean(x[1])) for x in items)
        if not has_diag and len(items) >= 4 and tch >= 480:
            mid = (len(items) + 1) // 2
            fs = 12.2 if tch <= 950 else 11.0
            _rect(slide, 0.75, y, 5.78, avail_h, _WHITE, border=_BORDER, rounded=True)
            _rect(slide, 6.80, y, 5.78, avail_h, _WHITE, border=_BORDER, rounded=True)
            _draw_bullets(slide, items[:mid], 0.94, y + 0.16, 5.40, avail_h - 0.28, fs)
            _draw_bullets(slide, items[mid:], 6.99, y + 0.16, 5.40, avail_h - 0.28, fs)
        elif items:
            if has_diag:
                fs = 12.2 if tch <= 480 else (11.2 if tch <= 760 else 10.3)
            else:
                fs = 13.5 if tch <= 620 else (12.2 if tch <= 920 else 11.2)
            _rect(slide, 0.75, y, main_w, avail_h, _WHITE, border=_BORDER, rounded=True)
            _draw_bullets(slide, items, 0.94, y + 0.18, main_w - 0.38, avail_h - 0.28, fs)

    if data["note"]:
        ny = 6.84 - note_h
        _rect(slide, 0.75, ny, 11.83, note_h, _NAVY, rounded=True)
        np = _tb(slide, 0.94, ny + 0.07, 11.45, note_h - 0.12).paragraphs[0]
        np.line_spacing = 1.12
        _runs(np, data["note"], 10.6 if note_h > 0.56 else 11.2, _WHITE)


def build_pptx_print_ready(title: str, body_text: str, path: Path) -> None:
    from pptx import Presentation
    from .template_registry import hex_to_rgb, resolve_template

    global _NAVY, _BLUE, _TINT, _BORDER, _TEXT, _MUTED
    tpl, clean_body = resolve_template(title, body_text)
    _NAVY, _BLUE = hex_to_rgb(tpl["primary"]), hex_to_rgb(tpl["accent"])
    _TINT, _BORDER = hex_to_rgb(tpl["tint"]), hex_to_rgb(tpl["border"])
    _TEXT, _MUTED = hex_to_rgb(tpl["text"]), hex_to_rgb(tpl["muted"])

    cover, raw_slides = _parse_deck(title, clean_body)
    expanded = []
    for sl in raw_slides:
        data = _parse_items(sl["lines"])
        if not data["table"] and not (2 <= len(data["groups"]) <= 4) and len(data["bullets"]) > 10:
            half = (len(data["bullets"]) + 1) // 2
            expanded.append((f"{sl['title']} (1/2)", {**data, "bullets": data["bullets"][:half], "note": None}))
            expanded.append((f"{sl['title']} (2/2)", {**data, "lead": [], "bullets": data["bullets"][half:]}))
        else:
            expanded.append((sl["title"] or title, data))

    total = 1 + len(expanded)

    # Seleksi diagram per deck berdasarkan SKOR kelayakan (bukan urutan slide):
    # kuota kecil — mayoritas slide memang tanpa gambar. Slide dengan spec
    # eksplisit yang cocok isinya didahulukan; kuota tidak dipakai untuk
    # slide inferensi lemah bila tidak ada kandidat kuat.
    candidates = []
    for pos, (s_title, data) in enumerate(expanded):
        model, score = _diagram_candidate(s_title, data)
        if model is not None and score > 0:
            candidates.append((score, pos, model))
    max_diagrams = max(2, min(5, round(len(expanded) * 0.34))) if expanded else 0
    diagram_by_pos = {
        pos: model
        for _score, pos, model in sorted(candidates, key=lambda c: (-c[0], c[1]))[:max_diagrams]
    }

    prs = Presentation()
    prs.slide_width = _e(13.333)
    prs.slide_height = _e(7.5)
    _add_cover(prs, cover, total)

    for idx, (s_title, data) in enumerate(expanded, start=2):
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        _chrome(slide, title, s_title, idx, total)
        _render_content(slide, data, s_title, diagram_model=diagram_by_pos.get(idx - 2))

    prs.save(str(path))
