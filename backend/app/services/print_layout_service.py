from .template_registry import hex_to_rgb, resolve_template
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

_WIT = timezone(timedelta(hours=9))
_SECTIONS = (
    "pendahuluan", "latar belakang", "rumusan masalah", "tujuan", "manfaat",
    "tinjauan pustaka", "landasan teori", "metode", "metodologi", "hasil",
    "pembahasan", "kesimpulan", "saran", "daftar pustaka", "referensi",
    "lampiran", "penutup", "abstrak",
)

def _now_label() -> str:
    return datetime.now(_WIT).strftime("%d/%m/%Y %H:%M WIT")

_GLYPH_MAP = {
    "→": "->", "←": "<-", "↔": "<->", "⇒": "=>",
    "≥": ">=", "≤": "<=", "≠": "!=", "≈": "~",
    "✓": "[Ya]", "✔": "[Ya]", "✗": "[Tidak]", "✘": "[Tidak]",
    "•": "-", "▪": "-", "▸": "-", "►": "-",
    "—": " - ", "–": "-", "…": "...",
}
_BAD_GLYPH = re.compile(r"[🀀-🫿☀-➿■-◿⬀-⯿︎️]")

def _strip_orphan_bold(text: str) -> str:
    val = str(text or "").strip()
    if val.count("**") % 2 == 1:
        if re.match(r"^[^*\n]{2,80}\*\*", val):
            val = "**" + val
        else:
            val = val.replace("**", "")
    return val.strip()

def _strip_html_tags(t: str) -> str:
    v = str(t or "")
    v = re.sub(r"<br\d*(?:\s[^>]*)?/?>", "\n", v, flags=re.I)
    v = re.sub(r"</p>\s*<p[^>]*>", "\n\n", v, flags=re.I)
    v = re.sub(r"</?(?:p|div|span|b|strong|i|em|u|ul|ol|li|table|tr|td|th|thead|tbody)[^>]*>", " ", v, flags=re.I)
    v = v.replace(" ", " ").replace("&", "&").replace("<", "<").replace(">", ">")
    return v

def _clean_txt(t: str) -> str:
    v = _strip_html_tags(t)
    for a, b in _GLYPH_MAP.items():
        v = v.replace(a, b)
    v = _BAD_GLYPH.sub("", v)
    v = re.sub(r"\$\s*\\pm\s*([0-9.,]+)\s*\$", r"+/- \1", v)
    v = re.sub(r"\$([^$]{1,24})\$", r"\1", v)
    v = re.sub(r"[ \t]{2,}", " ", v)
    v = re.sub(r"\s+([,.;:!?])", lambda m: m.group(1), v)
    return _strip_orphan_bold(v)

def _clean_cell_text(val: str) -> str:
    txt = _clean_txt(str(val or ""))
    txt = re.sub(r"\*\*([^*]+)\*\*", r"\1", txt)
    txt = re.sub(r"\*([^*\n]+)\*", r"\1", txt)
    txt = re.sub(r"`([^`]+)`", r"\1", txt)
    return txt.strip()

def _clean_item(raw: str) -> tuple[bool, str]:
    sub = bool(re.match(r"^(?:\s{2,}|\t+)", raw))
    st = raw.strip()
    had_lead_bold = bool(re.match(r"^\*\*\s*(?:\d+[.)]|[-*•▪▸►]+)\s*", st))
    c = re.sub(r"^\s*(?:\*\*\s*)?(?:\d+[.)]|[-*•▪▸►]+)\s*", "", raw)
    c = re.sub(r"^(?:[-*•▪▸►]+)\s*", "", _clean_txt(c)).strip()
    if had_lead_bold and "**" in c and not c.startswith("**"):
        c = "**" + c
    return sub, _strip_orphan_bold(c)

def _split_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"): s = s[1:]
    if s.endswith("|"): s = s[:-1]
    return [c.strip() for c in s.split("|")]

def _is_sep(line: str) -> bool:
    s = str(line or "").strip()
    if "|" not in s:
        return False
    cells = [c.strip() for c in s.strip("|").split("|")]
    non_empty = [c for c in cells if c]
    if not non_empty:
        return False
    return all(bool(re.fullmatch(r":?[-=\u2500-\u257F]{1,}:?", c)) for c in non_empty)

def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()

def _is_kv(line: str) -> bool:
    return bool(re.match(r"^(?:\*\*[^*]{1,40}:\*\*|[A-Za-z][A-Za-z0-9 /()-]{1,32}:)\s*", line.strip()))

def _strip_dup_title(title: str, blocks: list[tuple]) -> list[tuple]:
    if blocks and blocks[0][0] in ("title", "h2", "p") and _norm(blocks[0][1]) == _norm(title):
        return blocks[1:]
    return blocks

_SQL_HEAD_RE = re.compile(
    r"^(?:SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM|CREATE\s+(?:DATABASE|TABLE|VIEW|INDEX|UNIQUE\s+INDEX|USER|OR\s+REPLACE)|"
    r"ALTER\s+TABLE|DROP\s+(?:DATABASE|TABLE|VIEW|INDEX|USER)|TRUNCATE\s+TABLE|RENAME\s+TABLE|"
    r"USE|SHOW|GRANT|REVOKE|FLUSH\s+PRIVILEGES|START\s+TRANSACTION|COMMIT|ROLLBACK|SAVEPOINT|mysql\s+-u|EXIT;)\b",
    re.I,
)
_SQL_TAIL_RE = re.compile(
    r"^(?:FROM|WHERE|SET|VALUES|JOIN|INNER\s+JOIN|LEFT\s+JOIN|RIGHT\s+JOIN|ON|GROUP\s+BY|HAVING|ORDER\s+BY|LIMIT|"
    r"CASE|WHEN|ELSE|END|PRIMARY\s+KEY|FOREIGN\s+KEY|CONSTRAINT|\);|\)|\')\b",
    re.I,
)

def _protect_sql_and_tables(md: str) -> str:
    lines, out, fence, sql, depth = str(md or "").splitlines(), [], False, [], 0
    def flush():
        nonlocal depth
        if sql:
            out.extend(["", "```sql", *sql, "```", ""])
            sql.clear()
            depth = 0
    i, n = 0, len(lines)
    while i < n:
        ln, st = lines[i], lines[i].strip()
        if st.startswith("```"):
            flush(); fence = not fence; out.append(ln); i += 1; continue
        if fence:
            out.append(ln); i += 1; continue
        if _SQL_HEAD_RE.match(st):
            clean_ln = re.sub(r"\$([^$\n]{1,24})\$", r"\1", ln)
            sql.append(clean_ln)
            depth += clean_ln.count("(") - clean_ln.count(")")
            i += 1
            while i < n and lines[i].strip():
                nxt = re.sub(r"\$([^$\n]{1,24})\$", r"\1", lines[i])
                nst = nxt.strip()
                if depth > 0 or _SQL_HEAD_RE.match(nst) or _SQL_TAIL_RE.match(nst) or nxt.startswith(("    ", "\t")):
                    sql.append(nxt)
                    depth += nxt.count("(") - nxt.count(")")
                    i += 1
                    if depth <= 0 and nst.endswith(";") and not (i < n and _SQL_HEAD_RE.match(lines[i].strip())):
                        break
                else:
                    break
            flush(); continue
        if "|" in st and st.count("|") >= 2 and i + 1 < n and "|" in lines[i + 1] and not _is_sep(lines[i + 1]):
            cols = _split_row(st)
            out.extend(["| " + " | ".join(cols) + " |", "| " + " | ".join(["---"] * len(cols)) + " |"])
            i += 1
            while i < n and "|" in lines[i] and lines[i].strip():
                if _is_sep(lines[i]):
                    i += 1
                    continue
                r = _split_row(lines[i])
                r += [""] * max(0, len(cols) - len(r))
                out.append("| " + " | ".join(r[:len(cols)]) + " |")
                i += 1
            continue
        out.append(ln); i += 1
    flush()
    return "\n".join(out)


def _normalize_markdown_lists(text: str) -> str:
    text = _protect_sql_and_tables(text)
    """Pecah bullet '-' yang menempel di akhir kalimat atau tepat setelah judul/paragraf."""
    out = []
    for raw in str(text or "").splitlines():
        st = raw.strip()
        if not st or st.startswith(("```", "|", ">", "#")):
            out.append(raw)
            continue
        # Jika di dalam satu baris ada pola ': - Poin' atau '. - Poin', pecah menjadi baris bullet baru
        split_inline = re.sub(r"([.:;!?])\s+-\s+(?=[A-Z0-9*\"'(])", r"\1\n- ", raw)
        for sub_ln in split_inline.splitlines():
            out.append(sub_ln)
    return "\n".join(out)


def _html_tables_to_markdown(text: str) -> str:
    """Ubah tabel HTML (<table><tr><td>) dari output model menjadi tabel
    Markdown agar terdeteksi parser blok dan dirender sebagai tabel asli
    di DOCX/PDF (bukan teks paragraf yang berantakan)."""
    if "<table" not in (text or "").lower():
        return text

    def _cell(c: str) -> str:
        c = re.sub(r"<br\d*(?:\s[^>]*)?/?>", " ", c, flags=re.I)
        c = re.sub(r"</?(?:p|div|span|b|strong|i|em|u|ul|ol|li)[^>]*>", " ", c, flags=re.I)
        c = _clean_txt(c)
        c = re.sub(r"\s+", " ", c).strip()
        return c.replace("|", "/")

    def _tbl(m: re.Match) -> str:
        rows = []
        for rm in re.finditer(r"<tr[^>]*>(.*?)</tr>", m.group(1), flags=re.I | re.S):
            cells = re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", rm.group(1), flags=re.I | re.S)
            if cells:
                rows.append([_cell(c) for c in cells])
        if not rows:
            return ""
        n = max(len(r) for r in rows)
        rows = [r + [""] * (n - len(r)) for r in rows]
        out = ["| " + " | ".join(rows[0]) + " |", "| " + " | ".join(["---"] * n) + " |"]
        out += ["| " + " | ".join(r) + " |" for r in rows[1:]]
        return "\n" + "\n".join(out) + "\n"

    return re.sub(r"<table[^>]*>(.*?)</table>", _tbl, text, flags=re.I | re.S)


def strip_html_linebreaks(text: str) -> str:
    """Ubah tag pemecah baris HTML yang bocor dari output model
    (<br>, <br/>, <br2>, <p>, </p>, <hr>) menjadi newline asli.
    Isi blok kode berpagar dibiarkan utuh."""
    if not text or "<" not in text:
        return text or ""
    parts = re.split(r"(```.*?```)", text, flags=re.S)

    def _clean(seg: str) -> str:
        out_lines = []
        for ln in seg.split("\n"):
            if "|" in ln:
                # Baris tabel: <br> di dalam sel menjadi SPASI — newline akan
                # memecah baris tabel dan menggeser isi sel antarbaris.
                ln = re.sub(r"</p\s*>", " ", ln, flags=re.I)
                ln = re.sub(r"<p(?:\s[^>]*)?>", " ", ln, flags=re.I)
                ln = re.sub(r"<br\d*(?:\s[^>]*)?/?>", " ", ln, flags=re.I)
                ln = re.sub(r"<hr(?:\s[^>]*)?/?>", " ", ln, flags=re.I)
                ln = re.sub(r"[ \t]{2,}", " ", ln)
            else:
                ln = re.sub(r"</p\s*>", "\n\n", ln, flags=re.I)
                ln = re.sub(r"<p(?:\s[^>]*)?>", "\n\n", ln, flags=re.I)
                ln = re.sub(r"<br\d*(?:\s[^>]*)?/?>", "\n", ln, flags=re.I)
                ln = re.sub(r"<hr(?:\s[^>]*)?/?>", "\n\n---\n\n", ln, flags=re.I)
            out_lines.append(ln)
        return "\n".join(out_lines)

    out = "".join(seg if seg.startswith("```") else _clean(seg) for seg in parts)
    return re.sub(r"\n{3,}", "\n\n", out)


def parse_rich_blocks(text: str) -> list[tuple]:
    lines = _normalize_markdown_lists(strip_html_linebreaks(_html_tables_to_markdown(text))).splitlines()
    blocks, i, n = [], 0, len(lines)
    in_section = False
    ol_seq = 0
    while i < n:
        raw = lines[i]
        s = raw.strip()
        if not s: i += 1; continue
        if s.startswith("```"):
            lang = s[3:].strip().split()[0].lower() if s[3:].strip() else ""
            buf = []; i += 1
            while i < n and not lines[i].strip().startswith("```"):
                buf.append(lines[i]); i += 1
            if i < n: i += 1
            if buf:
                code_str = "\n".join(buf)
                from .diagram_renderer import is_diagram_code
                if is_diagram_code(lang, code_str):
                    blocks.append(("diagram", (lang, code_str)))
                else:
                    blocks.append(("code", code_str))
            continue
        if "|" in s and i + 1 < n and _is_sep(lines[i + 1]):
            hdr = _split_row(s); i += 2; rows = [hdr]
            while i < n and "|" in lines[i] and lines[i].strip():
                if _is_sep(lines[i]):
                    i += 1
                    continue
                r = _split_row(lines[i])
                if len(r) < len(hdr): r += [""] * (len(hdr) - len(r))
                rows.append(r[:len(hdr)]); i += 1
            blocks.append(("table", rows)); continue
        if re.fullmatch(r"[-*_\u2500-\u257F=]{3,}", s):
            blocks.append(("rule", "")); i += 1; continue
        if s.startswith(">"):
            q = []
            while i < n and lines[i].strip().startswith(">"):
                ql = _clean_txt(re.sub(r"^>\s?", "", lines[i].strip()))
                if ql: q.append(ql)
                i += 1
            if q: blocks.append(("quote", "\n".join(q)))
            continue
        if re.match(r"^(?:BAB\s+[IVXLCDM0-9]+\b|KATA\s+PENGANTAR|DAFTAR\s+ISI|LEMBAR\s+PERSETUJUAN|LAMPIRAN\b|\d+\.\s+[A-Z0-9][A-Z0-9\s&()/-]{3,})$", s):
            in_section = True
            ol_seq = 0
            blocks.append(("h2", s)); i += 1; continue
        mh = re.match(r"^(#{1,6})\s+(.+)$", s)
        if mh:
            lv = len(mh.group(1))
            in_section = True
            ol_seq = 0
            blocks.append(("title" if lv == 1 else ("h2" if lv == 2 else "h3"), mh.group(2).strip()))
            i += 1; continue
        if s.startswith("|") or re.match(r"^(?:Penutup|Kesimpulan:|Catatan:|Tips:|Referensi:)\b", s, re.I):
            ol_seq = 0
        indent = len(raw) - len(raw.lstrip(" \t"))
        mnh = re.match(r"^(\d+(?:\.\d+)*)(?:[.)])?\s+(.+)$", s)
        if mnh and indent == 0:
            num, lbl = mnh.group(1), mnh.group(2).strip()
            lo = lbl.lower().rstrip(":.")
            # Sub-bab desimal (mis. 1.1, 2.1) selalu jadi h3; judul section utama hanya jadi h2 jika belum masuk sub-list
            if "." in num:
                ol_seq = 0
                blocks.append(("h3", f"{num}. {lbl}"))
                i += 1; continue
            if not in_section and any(lo == k or lo.startswith(k + " ") for k in _SECTIONS):
                in_section = True
                ol_seq = 0
                blocks.append(("h2", f"{num}. {lbl}"))
                i += 1; continue
        mol = re.match(r"^(\d+)[.)]\s+", s)
        if mol:
            start_num = int(mol.group(1))
            in_section = True
            items = []
            expected_num = start_num
            while i < n:
                m_item = re.match(r"^\s*(\d+)[.)]\s+", lines[i])
                if not m_item:
                    break
                cur_num = int(m_item.group(1))
                # Jika nomor melompat kembali ke 1 (sub-list baru) atau tidak berurutan, pisahkan bloknya
                if items and cur_num != expected_num:
                    break
                _, ci = _clean_item(lines[i])
                if ci:
                    items.append(ci)
                expected_num = cur_num + 1
                i += 1
            blocks.append(("ol", (start_num, items))); continue
        if re.match(r"^[-*•▪▸►]\s+", s):
            items = []
            while i < n and re.match(r"^\s*[-*•▪▸►]\s+", lines[i]):
                sub, ci = _clean_item(lines[i])
                if ci: items.append(("sub", ci) if sub else ("main", ci))
                i += 1
            blocks.append(("ul", items)); continue
        m_subh = re.match(r"^\*\*([a-zA-Z])\.\s+([^*]{3,110}?)\*\*:?$", s)
        if m_subh and not m_subh.group(2).strip().endswith("."):
            blocks.append(("h4", f"{m_subh.group(1)}. {m_subh.group(2).strip()}"))
            i += 1; continue
        if _is_kv(s):
            blocks.append(("p", s)); i += 1; continue
        para = [s]; prev_br = raw.endswith("  "); i += 1
        while i < n and not prev_br and lines[i].strip():
            nxt = lines[i].strip()
            if re.match(r"^(#{1,6}\s|[-*•▪▸►]\s|\d+[.)]\s|>|```|[-*_]{3,}$)", nxt) or _is_kv(nxt): break
            if "|" in nxt and i + 1 < n and _is_sep(lines[i + 1]): break
            para.append(nxt); prev_br = lines[i].endswith("  "); i += 1
        blocks.append(("p", " ".join(para)))
    return blocks



def _is_formal_letter(title: str, body_text: str) -> bool:
    sample = f"{title}\n{str(body_text or '')[:1200]}".lower()
    if re.search(r"\b(surat\s+(?:permintaan|permohonan|tugas|keputusan|edaran|undangan|keterangan|pengantar|pemberitahuan|dinas|resmi)|nota\s+dinas)\b", sample):
        return True
    if "kepada yth" in sample and ("perihal" in sample or "nomor" in sample):
        return True
    return False

def _clean_formal_letter_body(title: str, body_text: str) -> str:
    """Buang sapaan pembuka chat, subjudul meta, dan tips/penutup AI dari naskah surat resmi."""
    text = _strip_html_tags(body_text)
    if not _is_formal_letter(title, text):
        return text

    lines = text.splitlines()
    # 1. Cari awal naskah surat (Kop Surat atau identitas surat)
    start_idx = 0
    for idx, raw in enumerate(lines[:25]):
        st = raw.strip().lstrip("#* ").strip()
        if re.match(
            r"^(?:PEMERINTAH\b|KEMENTERIAN\b|BADAN\b|DINAS\b|SEKRETARIAT\b|UNIVERSITAS\b|FAKULTAS\b|"
            r"YAYASAN\b|PT\.?\s+|CV\.?\s+|KOP\s+SURAT|Nomor\s*:|Perihal\s*:|Kepada\s+Yth)",
            st,
            re.I,
        ):
            start_idx = idx
            break
    lines = lines[start_idx:]

    # 2. Potong bagian meta/tips/obrolan penutup di akhir surat
    end_idx = len(lines)
    for idx, raw in enumerate(lines):
        st = raw.strip().lstrip("#* ").strip()
        if idx > 5 and re.match(
            r"^(?:Tips\s+Penyesuaian|Catatan\s+Penting|Panduan\s+Pengisian|"
            r"Cara\s+Menggunakan\s+Template|Contoh\s+Format\s+PDF|Semoga\s+(?:surat|template)\s+ini|"
            r"Jika\s+ada\s+bagian\s+yang\s+perlu\s+disesuaikan|Apabila\s+ada\s+data\s+spesifik|"
            r"Selamat\s+bekerja!?$)",
            st,
            re.I,
        ):
            end_idx = idx
            break
    raw_sub = lines[:end_idx]

    # 3. Bersihkan heading kerangka seperti "### 2. Nomor, Lampiran, Perihal" atau "1. Kop Surat"
    #    dan ekstrak isi dari tabel kerangka "| 1 | **Pembuka** | \"...\" |" jika LLM masih membuatnya
    normalized_lines = []
    for raw in raw_sub:
        st = raw.strip()
        # Buang heading section kerangka
        if re.match(
            r"^#{1,4}\s*(?:\d+\.\s*)?(?:Kop\s+Surat|Nomor,\s*Lampiran,\s*Perihal|Alamat\s+Tujuan|Isi\s+Surat|Penutup\s*&\s*Tanda\s+Tangan)\b",
            st,
            re.I,
        ):
            continue
        # Buang header/separator tabel kerangka No | Paragraf | Isi
        if re.match(r"^\|?\s*No\s*\|\s*Paragraf\s*\|", st, re.I) or re.fullmatch(r"[|:\-\s]{3,}", st):
            continue
        # Jika baris berupa "| 1 | **Pembuka** | \"isi paragraf...\" |", ambil isi paragrafnya saja
        m_draft_row = re.match(r'^\|?\s*\d+\s*\|\s*\*{0,2}[^|]+\*{0,2}\s*\|\s*"?(.+?)"?\s*\|?$', st)
        if m_draft_row:
            extracted = m_draft_row.group(1).strip().strip('"')
            normalized_lines.append(extracted)
            normalized_lines.append("")
            continue
        normalized_lines.append(raw)

    cleaned = "\n".join(normalized_lines).strip()

    # 3. Normalisasi baris tabel yang terpotong agar tetap valid atau rapi sebagai daftar
    fixed_lines = []
    for ln in cleaned.splitlines():
        st = ln.strip()
        if re.fullmatch(r"[|:\-\s]{3,}", st) and "|" in st:
            # Pastikan separator tabel punya jumlah kolom yang wajar
            fixed_lines.append(st)
        else:
            fixed_lines.append(ln)
    out_lines = []
    for ln in fixed_lines:
        st = ln.strip()
        if (
            st
            and len(st) <= 85
            and not st.startswith(("#", "-", "*", ">", "|", "```"))
            and not re.match(r"^\d+[.)]\s+", st)
            and not st.endswith((".", "!", "?"))
        ):
            out_lines.append(ln.rstrip() + "  ")
        else:
            out_lines.append(ln)
    return "\n".join(out_lines).strip()

def detect_paper_size(title: str, body_text: str) -> tuple[str, float, float]:
    """Kembalikan (nama_kertas, lebar_cm, tinggi_cm). Default A4 (21.0 x 29.7 cm)."""
    sample = f"{title}\n{str(body_text or '')[:1500]}".lower()
    if re.search(r"\b(?:f4|folio|215\s*x\s*330|21[.,]5\s*x\s*33)\b", sample):
        return ("F4", 21.5, 33.0)
    if re.search(r"\b(?:legal|216\s*x\s*356|21[.,]6\s*x\s*35[.,]6)\b", sample):
        return ("Legal", 21.59, 35.56)
    if re.search(r"\b(?:letter|kuarto|quarto|216\s*x\s*279)\b", sample):
        return ("Letter", 21.59, 27.94)
    return ("A4", 21.0, 29.7)

def detect_orientation(title: str, body_text: str, blocks: list[tuple], for_xlsx: bool = False) -> str:
    t = _norm(title)
    if any(k in t for k in ("landscape", "lanskap", "matriks", "rekap", "jadwal")):
        return "landscape"
    after_ol = False
    for kind, content in blocks:
        if kind in ("h2", "h3", "title", "rule", "table"):
            after_ol = False
        if kind == "table" and content:
            cols = len(content[0])
            if cols >= (7 if for_xlsx else 6): return "landscape"
            max_w = sum(max((len(str(r[c])) for r in content), default=0) for c in range(cols))
            if max_w >= (92 if for_xlsx else 78): return "landscape"
    return "portrait"

def _docx_runs(p, text: str, size=None, color=None, bold=False):
    from docx.shared import Pt
    for tok in re.split(r"(\*\*[^*]+\*\*|\*[^*\n]+\*|`[^`]+`)", str(text or "")):
        if not tok: continue
        if tok.startswith("**") and tok.endswith("**"):
            r = p.add_run(tok[2:-2]); r.bold = True
        elif tok.startswith("*") and tok.endswith("*"):
            r = p.add_run(tok[1:-1]); r.italic = True; r.bold = bold
        elif tok.startswith("`") and tok.endswith("`"):
            r = p.add_run(tok[1:-1]); r.font.name = "Courier New"
            r.font.size = Pt((size or 10.5) - 1)
        else:
            r = p.add_run(tok); r.bold = bold
        if size and not (tok.startswith("`") and tok.endswith("`")): r.font.size = Pt(size)
        if color: r.font.color.rgb = color

def _shade_cell(cell, hex_color: str) -> None:
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    cell._tc.get_or_add_tcPr().append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="{hex_color}"/>'))

def _add_page_footer(footer, muted) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt
    p = footer.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    r0 = p.add_run("Halaman "); r0.font.size = Pt(8.5); r0.font.color.rgb = muted
    for part in ("begin", "instr", "separate", "end"):
        r = p.add_run(); r.font.size = Pt(8.5); r.font.color.rgb = muted
        el = OxmlElement("w:instrText" if part == "instr" else "w:fldChar")
        if part == "instr":
            el.set(qn("xml:space"), "preserve"); el.text = " PAGE "
        else:
            el.set(qn("w:fldCharType"), part)
        r._r.append(el)

_NUM_CELL_RE = re.compile(r"^(?:Rp\.?\s*)?[+-]?\d{1,3}(?:[.,]\d{3})*(?:[.,]\d+)?(?:\s*(?:%|orang|pax|paket|lembar|hari|eksemplar|unit|buah|kali|jam|sks))?$", re.I)

def _analyze_table(rows: list[list[str]]) -> dict:
    cols = len(rows[0]) if rows else 0
    widths = []
    for c in range(cols):
        hdr_len = len(str(rows[0][c]).strip()) if rows else 6
        max_cell = max((len(str(r[c])) for r in rows), default=6)
        min_w = max(8, hdr_len + 3)
        widths.append(max(min_w, min(44, max_cell)))
    body = rows[1:] if len(rows) > 1 else []
    right_cols = set()
    center_cols = set()
    for c in range(cols):
        vals = [str(r[c]).strip() for r in body if str(r[c]).strip() and str(r[c]).strip() not in ("-", "—")]
        if not vals:
            continue
        hdr_l = str(rows[0][c]).strip().lower()
        if hdr_l in ("no", "no.", "kode", "nim", "tahun", "angkatan"):
            center_cols.add(c)
        elif sum(1 for v in vals if _NUM_CELL_RE.match(v)) >= max(1, int(len(vals) * 0.6)):
            right_cols.add(c)
    flat_all = " ".join(" ".join(r) for r in rows).lower()
    is_signature = ("tanda tangan" in flat_all or "mengetahui" in flat_all) and len(rows) <= 5
    return {"widths": widths, "right_cols": right_cols, "center_cols": center_cols, "is_signature": is_signature}

def _style_docx_table(tbl, rows: list[list[str]], pri_hex: str, alt_hex: str, brd_hex: str, white, font_name: str, total_w_cm: float) -> None:
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    from docx.shared import Cm

    meta = _analyze_table(rows)
    w_sum = max(1, sum(meta["widths"]))
    col_cms = [Cm(total_w_cm * (w / w_sum)) for w in meta["widths"]]
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False

    if meta["is_signature"]:
        tblPr = tbl._tbl.tblPr
        tblPr.append(parse_xml(
            f'<w:tblBorders {nsdecls("w")}>'
            '<w:top w:val="none"/><w:left w:val="none"/><w:bottom w:val="none"/><w:right w:val="none"/>'
            '<w:insideH w:val="none"/><w:insideV w:val="none"/></w:tblBorders>'
        ))
    else:
        # Border eksplisit: jangan hanya mengandalkan gaya "Table Grid" —
        # di sebagian renderer tabel tanpa border langsung hanya tampak
        # garis grid putus-putus dan struktur tabel hilang.
        _bh = brd_hex if re.fullmatch(r"[0-9A-Fa-f]{6}", str(brd_hex or "")) else "BFBFBF"
        _bdr = "".join(
            f'<w:{edge} w:val="single" w:sz="4" w:space="0" w:color="{_bh}"/>'
            for edge in ("top", "left", "bottom", "right", "insideH", "insideV")
        )
        tbl._tbl.tblPr.append(parse_xml(f'<w:tblBorders {nsdecls("w")}>{_bdr}</w:tblBorders>'))

    for r_idx, row in enumerate(rows):
        trPr = tbl.rows[r_idx]._tr.get_or_add_trPr()
        trPr.append(parse_xml(f'<w:cantSplit {nsdecls("w")}/>'))
        if r_idx == 0 and not meta["is_signature"]:
            trPr.append(parse_xml(f'<w:tblHeader {nsdecls("w")}/>'))
        is_total_row = r_idx > 0 and any(str(v).strip().lower() in ("total", "jumlah", "grand total") for v in row)
        for c_idx, val in enumerate(row):
            cell = tbl.cell(r_idx, c_idx)
            cell.width = col_cms[c_idx]
            tcPr = cell._tc.get_or_add_tcPr()
            pad_tb = 140 if meta["is_signature"] else 95
            tcPr.append(parse_xml(
                f'<w:tcMar {nsdecls("w")}><w:top w:w="{pad_tb}" w:type="dxa"/><w:bottom w:w="{pad_tb}" w:type="dxa"/>'
                '<w:left w:w="130" w:type="dxa"/><w:right w:w="130" w:type="dxa"/></w:tcMar>'
            ))
            p0 = cell.paragraphs[0]
            p0.paragraph_format.space_before = 0
            p0.paragraph_format.space_after = 0
            p0.paragraph_format.line_spacing = 1.15
            if meta["is_signature"]:
                p0.alignment = WD_ALIGN_PARAGRAPH.CENTER
                _docx_runs(p0, val, size=9.5, bold=(r_idx == 1))
                for r in p0.runs:
                    r.font.name = font_name
                continue
            if c_idx in meta["right_cols"]:
                p0.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            elif c_idx in meta["center_cols"]:
                p0.alignment = WD_ALIGN_PARAGRAPH.CENTER
            else:
                p0.alignment = WD_ALIGN_PARAGRAPH.LEFT
            if r_idx == 0:
                _shade_cell(cell, pri_hex)
                _docx_runs(p0, val, size=9.5, color=white, bold=True)
            else:
                if is_total_row:
                    _shade_cell(cell, alt_hex)
                elif r_idx % 2 == 0:
                    _shade_cell(cell, alt_hex)
                _docx_runs(p0, val, size=9.5, bold=is_total_row)
            for r in p0.runs:
                r.font.name = font_name


def build_docx_print_ready(title: str, body_text: str, path: Path) -> None:
    body_text = strip_html_linebreaks(_html_tables_to_markdown(body_text))
    if is_formal_letter(title, body_text):
        build_formal_letter_docx(title, body_text, path)
        return
    after_ol = False
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.shared import Cm, Pt, RGBColor

    tpl, clean_body = resolve_template(title, body_text)
    is_letter = _is_formal_letter(title, clean_body)
    clean_body = _clean_formal_letter_body(title, clean_body)
    blocks = _strip_dup_title(title, parse_rich_blocks(clean_body))
    orient = detect_orientation(title, clean_body, blocks)
    _, pw_cm, ph_cm = detect_paper_size(title, clean_body)
    doc = Document()
    sec = doc.sections[0]
    if orient == "landscape":
        sec.orientation = WD_ORIENT.LANDSCAPE
        sec.page_width, sec.page_height = Cm(ph_cm), Cm(pw_cm)
        sec.top_margin, sec.bottom_margin = Cm(1.8), Cm(1.8)
        sec.left_margin, sec.right_margin = Cm(2.0), Cm(2.0)
    else:
        sec.orientation = WD_ORIENT.PORTRAIT
        sec.page_width, sec.page_height = Cm(pw_cm), Cm(ph_cm)
        sec.top_margin, sec.bottom_margin = Cm(2.2), Cm(2.2)
        sec.left_margin, sec.right_margin = Cm(2.5), Cm(2.2)

    navy, slate, muted = RGBColor(*hex_to_rgb(tpl["primary"])), RGBColor(*hex_to_rgb(tpl["accent"])), RGBColor(*hex_to_rgb(tpl["muted"]))
    white = RGBColor(255, 255, 255)
    pri_hex, acc_hex, tint_hex, alt_hex = tpl["primary"].lstrip("#"), tpl["accent"].lstrip("#"), tpl["tint"].lstrip("#"), tpl["alt_row"].lstrip("#")
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    normal = doc.styles["Normal"]
    normal.font.name = tpl["docx_font"]; normal.font.size = Pt(10.5)
    normal.paragraph_format.line_spacing = tpl.get("line_spacing", 1.22)
    normal.paragraph_format.space_after = Pt(5.5)
    normal.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    normal.paragraph_format.widow_control = True
    _add_page_footer(sec.footer, muted)

    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    if not is_letter:
        hp = doc.add_paragraph(); hp.paragraph_format.space_after = Pt(3)
        hr = hp.add_run(title); hr.bold = True; hr.font.size = Pt(17); hr.font.color.rgb = navy
        mp = doc.add_paragraph(); mp.paragraph_format.space_after = Pt(6)
        if tpl["banner_style"] in ("tinted_card", "left_stripe"):
            hp._p.get_or_add_pPr().append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="{tint_hex}"/>'))
            mp._p.get_or_add_pPr().append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="{tint_hex}"/>'))
            mp._p.get_or_add_pPr().append(parse_xml(f'<w:pBdr {nsdecls("w")}><w:left w:val="single" w:sz="24" w:space="8" w:color="{acc_hex}"/></w:pBdr>'))
        else:
            mp._p.get_or_add_pPr().append(parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="12" w:space="4" w:color="{acc_hex}"/></w:pBdr>'))

    for kind, content in blocks:
        if kind == "rule":
            from docx.oxml import parse_xml
            from docx.oxml.ns import nsdecls
            rp = doc.add_paragraph()
            rp.paragraph_format.space_before = Pt(3)
            rp.paragraph_format.space_after = Pt(5)
            rp._p.get_or_add_pPr().append(parse_xml(
                f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="6" w:space="1" w:color="CBD5E1"/></w:pBdr>'
            ))
        elif kind in ("title", "h2", "h3"):
            hd = doc.add_heading(content, level=1 if kind == "title" else (2 if kind == "h2" else 3))
            hd.alignment = WD_ALIGN_PARAGRAPH.LEFT
            hd.paragraph_format.keep_with_next = True
            hd.paragraph_format.space_before = Pt(11 if kind != "h3" else 8)
            hd.paragraph_format.space_after = Pt(4)
            for r in hd.runs:
                r.font.name = tpl["docx_font"]; r.font.color.rgb = navy if kind != "h3" else slate
        elif kind == "p":
            p = doc.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY; p.paragraph_format.widow_control = True; _docx_runs(p, content)
        elif kind == "quote":
            from docx.oxml import parse_xml
            from docx.oxml.ns import nsdecls
            for qln in str(content or "").splitlines():
                p = doc.add_paragraph(); p.paragraph_format.left_indent = Cm(0.65); p.paragraph_format.space_after = Pt(2.5)
                pPr = p._p.get_or_add_pPr()
                pPr.append(parse_xml(f'<w:pBdr {nsdecls("w")}><w:left w:val="single" w:sz="18" w:space="8" w:color="{acc_hex}"/></w:pBdr>'))
                pPr.append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="{tint_hex}"/>'))
                _docx_runs(p, _clean_txt(qln), color=navy)
        elif kind == "diagram":
            import tempfile
            from docx.enum.text import WD_ALIGN_PARAGRAPH
            from PIL import Image as PILImage
            from .diagram_renderer import render_diagram_to_png
            d_lang, d_code = content
            tmp_dir = tempfile.mkdtemp(prefix="omai-diag-")
            png_path = render_diagram_to_png(d_code, Path(tmp_dir) / "diagram.png", lang=d_lang)
            if png_path and png_path.is_file():
                with PILImage.open(png_path) as im:
                    iw, ih = im.size
                max_w_cm = 22.0 if orient == "landscape" else 15.5
                max_h_cm = 13.5 if orient == "landscape" else 18.0
                scale = min(max_w_cm / max(1, iw), max_h_cm / max(1, ih))
                pic_p = doc.add_paragraph()
                pic_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                pic_p.paragraph_format.space_before = Pt(6)
                pic_p.paragraph_format.space_after = Pt(2)
                pic_p.add_run().add_picture(str(png_path), width=Cm(iw * scale))
                cap_p = doc.add_paragraph()
                cap_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                cap_p.paragraph_format.space_after = Pt(8)
                cr = cap_p.add_run("Diagram Visual")
                cr.italic = True; cr.font.size = Pt(8.5); cr.font.color.rgb = muted
            else:
                p = doc.add_paragraph(); r = p.add_run(d_code)
                r.font.name = "Courier New"; r.font.size = Pt(9)
        elif kind == "code":
            p = doc.add_paragraph(); r = p.add_run(content)
            r.font.name = "Courier New"; r.font.size = Pt(9)
        elif kind == "h4":
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.35)
            p.paragraph_format.space_before = Pt(6)
            p.paragraph_format.space_after = Pt(2)
            p.paragraph_format.keep_with_next = True
            _docx_runs(p, _clean_txt(content), size=Pt(10.5), color=primary, bold=True)
        elif kind == "ul":
            for entry in content:
                sub_flag, item = entry if isinstance(entry, tuple) else (False, entry)
                is_sub = (sub_flag is True) or (isinstance(sub_flag, str) and sub_flag.lower() == "sub")
                p = doc.add_paragraph(style="List Bullet")
                p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY; p.paragraph_format.widow_control = True
                if is_sub or after_ol: p.paragraph_format.left_indent = Cm(1.25)
                p.paragraph_format.space_after = Pt(3); _docx_runs(p, _clean_txt(item))
        elif kind == "ol":
            after_ol = True
            start_num, ol_items = content if isinstance(content, tuple) else (1, content)
            for idx, item in enumerate(ol_items, start_num):
                p = doc.add_paragraph()
                p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY; p.paragraph_format.widow_control = True
                p.paragraph_format.left_indent = Cm(0.75)
                p.paragraph_format.first_line_indent = Cm(-0.5)
                p.paragraph_format.space_after = Pt(3.5)
                _docx_runs(p, f"{idx}. {item}")
        elif kind == "table" and content:
            tbl = doc.add_table(rows=len(content), cols=len(content[0]))
            tbl.style = "Table Grid"
            avail_w_cm = 25.7 if orient == "landscape" else 16.3
            _style_docx_table(tbl, content, pri_hex, alt_hex, tpl["border"].lstrip("#"), white, tpl["docx_font"], avail_w_cm)
            sp = doc.add_paragraph(); sp.paragraph_format.space_before = Pt(0); sp.paragraph_format.space_after = Pt(3)
    doc.save(str(path))

_PDF_UNICODE_FONTS_READY = False
_PDF_FONT_MAP: dict[str, tuple[str, str]] = {}
_PDF_MONO_FONT = "Courier"
_BOX_DRAWING_RE = re.compile(r"[\u2500-\u257f]")

_PDF_SYMBOL_FALLBACKS = {
    "✅": "✓",
    "✔": "✓",
    "☑️": "✓",
    "❌": "✗",
    "✖": "✗",
    "⚠️": "[!]",
    "⚠": "[!]",
    "➡️": "→",
    "⬅️": "←",
    "⬆️": "↑",
    "⬇️": "↓",
    "👉": "→",
    "🔹": "•",
    "🔸": "•",
    "▪️": "•",
    "▫️": "•",
    "\ufe0f": "",
    "\ufe0e": "",
    "\u200d": "",
}


def _pdf_sanitize_unicode(text: str) -> str:
    s = str(text or "")
    for src, dst in _PDF_SYMBOL_FALLBACKS.items():
        if src in s:
            s = s.replace(src, dst)
    s = "".join(ch for ch in s if ord(ch) <= 0xFFFF)
    return s


def _ensure_pdf_unicode_fonts() -> tuple[dict[str, tuple[str, str]], str]:
    global _PDF_UNICODE_FONTS_READY, _PDF_FONT_MAP, _PDF_MONO_FONT
    if _PDF_UNICODE_FONTS_READY:
        return _PDF_FONT_MAP, _PDF_MONO_FONT

    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.pdfmetrics import registerFontFamily
    from reportlab.pdfbase.ttfonts import TTFont

    dejavu_dir = Path("/usr/share/fonts/truetype/dejavu")
    lib_dir = Path("/usr/share/fonts/truetype/liberation")

    def _pick(*candidates: Path | None) -> Path | None:
        for cand in candidates:
            if cand is not None and cand.is_file():
                return cand
        return None

    def _reg(name: str, path: Path | None) -> bool:
        if path is None:
            return False
        try:
            if name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont(name, str(path)))
            return True
        except Exception:
            return False

    sans_reg = _pick(dejavu_dir / "DejaVuSans.ttf", lib_dir / "LiberationSans-Regular.ttf")
    sans_bold = _pick(dejavu_dir / "DejaVuSans-Bold.ttf", lib_dir / "LiberationSans-Bold.ttf", sans_reg)
    sans_ital = _pick(dejavu_dir / "DejaVuSans-Oblique.ttf", sans_reg)
    sans_bi = _pick(dejavu_dir / "DejaVuSans-BoldOblique.ttf", sans_bold)

    if _reg("OMAI-Sans", sans_reg) and _reg("OMAI-Sans-Bold", sans_bold):
        it_name = "OMAI-Sans-Italic" if _reg("OMAI-Sans-Italic", sans_ital) else "OMAI-Sans"
        bi_name = "OMAI-Sans-BoldItalic" if _reg("OMAI-Sans-BoldItalic", sans_bi) else "OMAI-Sans-Bold"
        registerFontFamily(
            "OMAI-Sans",
            normal="OMAI-Sans",
            bold="OMAI-Sans-Bold",
            italic=it_name,
            boldItalic=bi_name,
        )
        _PDF_FONT_MAP["Helvetica"] = ("OMAI-Sans", "OMAI-Sans-Bold")

    serif_reg = _pick(dejavu_dir / "DejaVuSerif.ttf", lib_dir / "LiberationSerif-Regular.ttf", sans_reg)
    serif_bold = _pick(dejavu_dir / "DejaVuSerif-Bold.ttf", lib_dir / "LiberationSerif-Bold.ttf", serif_reg)
    serif_ital = _pick(dejavu_dir / "DejaVuSerif-Italic.ttf", serif_reg)
    serif_bi = _pick(dejavu_dir / "DejaVuSerif-BoldItalic.ttf", serif_bold)

    if _reg("OMAI-Serif", serif_reg) and _reg("OMAI-Serif-Bold", serif_bold):
        it_name = "OMAI-Serif-Italic" if _reg("OMAI-Serif-Italic", serif_ital) else "OMAI-Serif"
        bi_name = "OMAI-Serif-BoldItalic" if _reg("OMAI-Serif-BoldItalic", serif_bi) else "OMAI-Serif-Bold"
        registerFontFamily(
            "OMAI-Serif",
            normal="OMAI-Serif",
            bold="OMAI-Serif-Bold",
            italic=it_name,
            boldItalic=bi_name,
        )
        _PDF_FONT_MAP["Times-Roman"] = ("OMAI-Serif", "OMAI-Serif-Bold")

    mono_reg = _pick(dejavu_dir / "DejaVuSansMono.ttf", lib_dir / "LiberationMono-Regular.ttf", sans_reg)
    mono_bold = _pick(dejavu_dir / "DejaVuSansMono-Bold.ttf", lib_dir / "LiberationMono-Bold.ttf", mono_reg)
    if _reg("OMAI-Mono", mono_reg):
        mb_name = "OMAI-Mono-Bold" if _reg("OMAI-Mono-Bold", mono_bold) else "OMAI-Mono"
        registerFontFamily(
            "OMAI-Mono",
            normal="OMAI-Mono",
            bold=mb_name,
            italic="OMAI-Mono",
            boldItalic=mb_name,
        )
        _PDF_MONO_FONT = "OMAI-Mono"

    _PDF_UNICODE_FONTS_READY = True
    return _PDF_FONT_MAP, _PDF_MONO_FONT


def _pdf_markup(text: str) -> str:
    s = _strip_html_tags(text)
    s = re.sub(r"\$\s*=\s*\\Sigma\s*\$", "= Σ", s)
    s = re.sub(r"\$([^$\n]{1,40})\$", lambda m: m.group(1).replace("\\times", "×").replace("\\Sigma", "Σ").replace("\\ge", "≥").replace("\\le", "≤").replace(">=", "≥").replace("<=", "≤"), s)
    s = s.replace(">=", "≥").replace("<=", "≤")
    from xml.sax.saxutils import escape
    _, mono_font = _ensure_pdf_unicode_fonts()
    s = escape(_pdf_sanitize_unicode(_clean_txt(s))).replace("\n", "<br/>")
    s = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"\*([^*\n]+)\*", r"<i>\1</i>", s)
    s = re.sub(r"`([^`]+)`", rf'<font name="{mono_font}">\1</font>', s)
    return s
def _strip_chat_chrome(text: str) -> str:
    """Buang badge mode spesialis, sapaan pembuka bot, penawaran lanjutan, dan menu Tindakan selanjutnya."""
    raw = str(text or "")
    if not raw.strip():
        return raw
    tpl_hdr = ""
    m_tpl = re.match(r"^(\s*<!--\s*template\s*:[^>]+-->\s*\n?)", raw, flags=re.I)
    if m_tpl:
        tpl_hdr = m_tpl.group(1)
        raw = raw[m_tpl.end():]

    lines = raw.splitlines()
    # 1. Buang baris badge "Mode Spesialis Aktif" di awal
    while lines and not lines[0].strip():
        lines.pop(0)
    if lines and re.match(r"^(?:\U0001f9ed\s*)?\*{0,2}\s*Mode Spesialis Aktif\s*:", lines[0].strip(), flags=re.I):
        lines.pop(0)
        while lines and not lines[0].strip():
            lines.pop(0)

    # 2. Rapikan sapaan pembuka percakapan (mis. "Halo, Ofu Sua. Berikut ...")
    if lines:
        ln0 = lines[0].strip()
        m_gr = re.match(r"^(?:Halo|Hai|Selamat\s+(?:pagi|siang|sore|malam))(?:\s*,?\s*[^.!\n]{0,40})?[.!]\s*", ln0, flags=re.I)
        if m_gr:
            rem = ln0[m_gr.end():].strip()
            if not rem:
                lines.pop(0)
            else:
                rem = re.sub(r"^Berikut\s+", "", rem, flags=re.I).strip()
                if rem and rem[0].islower():
                    rem = rem[0].upper() + rem[1:]
                lines[0] = rem

    # 3. Potong blok footer "Tindakan selanjutnya" ke bawah
    cut_idx = len(lines)
    for i, ln in enumerate(lines):
        if re.match(r"^(?:\u2753\s*|\?\s*)?\*{0,2}\s*Tindakan selanjutnya\b", ln.strip(), flags=re.I):
            cut_idx = i
            break
    lines = lines[:cut_idx]

    def _trim_tail_rules() -> None:
        while lines and (not lines[-1].strip() or re.fullmatch(r"[-*_\u2500-\u257F=]{3,}", lines[-1].strip())):
            lines.pop()

    _trim_tail_rules()
    # 4. Buang kalimat penawaran lanjutan bot di akhir (maks 2 baris terakhir)
    for _ in range(2):
        if not lines:
            break
        tail_low = lines[-1].strip().lower()
        if (
            "silakan pilih nomor tindakan lanjut" in tail_low
            or ("bila anda ingin, saya dapat membantu" in tail_low)
            or ("jika anda ingin, saya dapat membantu" in tail_low)
            or ("apabila anda ingin, saya dapat membantu" in tail_low)
        ):
            lines.pop()
            _trim_tail_rules()
        else:
            break

    cleaned = "\n".join(lines).strip()
    return (tpl_hdr + cleaned) if tpl_hdr else cleaned


def build_pdf_print_ready(title: str, body_text: str, path: Path) -> None:
    body_text = _strip_chat_chrome(strip_html_linebreaks(_html_tables_to_markdown(body_text)))
    if is_formal_letter(title, body_text):
        build_formal_letter_pdf(title, body_text, path)
        return
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT, TA_RIGHT
    from reportlab.lib.pagesizes import A4, landscape, portrait
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import KeepTogether, Paragraph, Preformatted, SimpleDocTemplate, Spacer, Table, TableStyle

    tpl, clean_body = resolve_template(title, body_text)
    is_letter = _is_formal_letter(title, clean_body)
    clean_body = _clean_formal_letter_body(title, clean_body)
    blocks = _strip_dup_title(title, parse_rich_blocks(clean_body))
    orient = detect_orientation(title, clean_body, blocks)
    _, pw_cm, ph_cm = detect_paper_size(title, clean_body)
    base_size = (pw_cm * cm, ph_cm * cm)
    pagesize = landscape(base_size) if orient == "landscape" else portrait(base_size)
    mx = 1.8 * cm if orient == "landscape" else 2.2 * cm
    doc = SimpleDocTemplate(
        str(path), pagesize=pagesize, leftMargin=mx, rightMargin=mx,
        topMargin=1.8 * cm, bottomMargin=2.0 * cm, title=title,
    )
    base = getSampleStyleSheet()
    font_map, mono_font = _ensure_pdf_unicode_fonts()
    p_font, p_bold = font_map.get(tpl["pdf_font"], (tpl["pdf_font"], tpl["pdf_bold"]))
    c_pri, c_acc = colors.HexColor(tpl["primary"]), colors.HexColor(tpl["accent"])
    c_tint, c_alt = colors.HexColor(tpl["tint"]), colors.HexColor(tpl["alt_row"])
    c_brd, c_mut = colors.HexColor(tpl["border"]), colors.HexColor(tpl["muted"])

    st_t = ParagraphStyle("PT", parent=base["Title"], fontName=p_bold, fontSize=16, leading=20, textColor=c_pri, alignment=0, spaceAfter=4)
    st_m = ParagraphStyle("PM", parent=base["Normal"], fontName=p_font, fontSize=8.5, textColor=c_mut, spaceAfter=6)
    st_h2 = ParagraphStyle("PH2", parent=base["Heading2"], fontName=p_bold, fontSize=12, leading=16, textColor=c_acc, spaceBefore=10, spaceAfter=4, keepWithNext=True)
    st_h3 = ParagraphStyle("PH3", parent=base["Heading3"], fontName=p_bold, fontSize=10.5, leading=14, textColor=c_pri, spaceBefore=8, spaceAfter=3, keepWithNext=True)
    st_b = ParagraphStyle("PB", parent=base["Normal"], fontName=p_font, fontSize=10, leading=tpl.get("pdf_leading", 15.0), alignment=TA_JUSTIFY, allowWidows=0, allowOrphans=0, spaceAfter=5.5)
    st_b_in_ol = ParagraphStyle("PBOL", parent=st_b, leftIndent=16, alignment=TA_JUSTIFY, spaceAfter=4.5)
    st_h4 = ParagraphStyle("PH4", parent=base["Heading4"], fontName=p_bold, fontSize=10, leading=14, textColor=c_pri, leftIndent=10, spaceBefore=6.5, spaceAfter=2.5, keepWithNext=True)
    st_l = ParagraphStyle("PL", parent=st_b, leftIndent=18, firstLineIndent=0, bulletIndent=4, bulletFontName=p_font, bulletFontSize=10, alignment=TA_JUSTIFY, spaceAfter=3.0)
    st_l_h4 = ParagraphStyle("PLH4", parent=st_b, leftIndent=28, firstLineIndent=0, bulletIndent=16, bulletFontName=p_font, bulletFontSize=10, alignment=TA_JUSTIFY, spaceAfter=2.6)
    st_l_sub = ParagraphStyle("PLS", parent=st_b, leftIndent=36, firstLineIndent=0, bulletIndent=24, bulletFontName=p_font, bulletFontSize=10, alignment=TA_JUSTIFY, spaceAfter=2.4)
    st_ol = ParagraphStyle("POL", parent=st_b, leftIndent=22, firstLineIndent=0, bulletIndent=2, bulletFontName=p_bold, bulletFontSize=10, alignment=TA_JUSTIFY, spaceAfter=3.5)
    st_q = ParagraphStyle("PQ", parent=st_b, fontName=p_font, fontSize=9.5, leading=14.0, alignment=TA_JUSTIFY, leftIndent=0, textColor=colors.HexColor(tpl["text"]), spaceAfter=0)
    st_c = ParagraphStyle("PC", parent=base["Code"], fontName=mono_font, fontSize=8.3, leading=11.5, backColor=colors.HexColor("#F1F5F9"), leftIndent=8, rightIndent=8)
    st_cell = ParagraphStyle("PCell", parent=base["Normal"], fontName=p_font, fontSize=8.5, leading=11.8, alignment=TA_JUSTIFY)
    st_hdr = ParagraphStyle("PHdr", parent=st_cell, fontName=p_bold, textColor=colors.white)

    if is_letter:
        story = []
    elif tpl["banner_style"] in ("tinted_card", "left_stripe"):
        hdr_tbl = Table([[Paragraph(_pdf_markup(title), st_t)]], colWidths=[max(200.0, doc.width - 14.0)])
        hdr_tbl.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,-1),c_tint),("LINEBEFORE",(0,0),(0,-1),4.0,c_acc),("TOPPADDING",(0,0),(-1,-1),8),("BOTTOMPADDING",(0,0),(-1,-1),8),("LEFTPADDING",(0,0),(-1,-1),12),("RIGHTPADDING",(0,0),(-1,-1),10)]))
        story = [hdr_tbl, Spacer(1, 10)]
    else:
        from reportlab.platypus import HRFlowable
        story = [Paragraph(_pdf_markup(title), st_t), HRFlowable(width="100%", thickness=1.5 if tpl["banner_style"] == "top_bar" else 0.8, color=c_acc), Spacer(1, 8)]
    in_h4 = False
    bi = 0
    while bi < len(blocks):
        kind, content = blocks[bi]
        bi += 1
        if kind == "rule":
            in_h4 = False
            from reportlab.platypus import HRFlowable
            story.extend([Spacer(1, 3), HRFlowable(width="100%", thickness=0.6, color=colors.HexColor("#CBD5E1")), Spacer(1, 5)])
        elif kind in ("title", "h2"):
            in_h4 = False
            story.append(Paragraph(_pdf_markup(content), st_h2))
        elif kind == "h3":
            in_h4 = False
            story.append(Paragraph(_pdf_markup(content), st_h3))
        elif kind == "h4":
            in_h4 = True
            h4_p = Paragraph(_pdf_markup(content), st_h4)
            if bi < len(blocks) and blocks[bi][0] == "ul" and len(blocks[bi][1]) <= 4:
                ul_group = [h4_p]
                for entry in blocks[bi][1]:
                    sub_flag, x = entry if isinstance(entry, tuple) else (False, entry)
                    is_sub = (sub_flag is True) or (isinstance(sub_flag, str) and sub_flag.lower() == "sub")
                    ul_group.append(
                        Paragraph(
                            _pdf_markup(x),
                            st_l_sub if is_sub else st_l_h4,
                            bulletText="–" if is_sub else "•",
                        )
                    )
                story.append(KeepTogether(ul_group))
                bi += 1
            else:
                story.append(h4_p)
        elif kind == "p":
            if _BOX_DRAWING_RE.search(str(content or "")):
                story.extend([Preformatted(_pdf_sanitize_unicode(content), st_c, maxLineLength=90), Spacer(1, 6)])
            else:
                story.append(Paragraph(_pdf_markup(content), st_b))
        elif kind == "quote":
            qh = "<br/>".join(_pdf_markup(ln) for ln in str(content or "").splitlines() if ln.strip())
            qt = Table([[Paragraph(qh, st_q)]], colWidths=[max(200.0, doc.width - 14.0)])
            qt.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,-1),c_tint),("LINEBEFORE",(0,0),(0,-1),3.0,c_acc),("TOPPADDING",(0,0),(-1,-1),6),("BOTTOMPADDING",(0,0),(-1,-1),6),("LEFTPADDING",(0,0),(-1,-1),10),("RIGHTPADDING",(0,0),(-1,-1),10)]))
            story.extend([Spacer(1, 2), qt, Spacer(1, 6)])
        elif kind == "diagram":
            import tempfile
            from PIL import Image as PILImage
            from reportlab.platypus import Image as RLImage
            from .diagram_renderer import render_diagram_to_png
            d_lang, d_code = content
            tmp_dir = tempfile.mkdtemp(prefix="omai-diag-pdf-")
            png_path = render_diagram_to_png(d_code, Path(tmp_dir) / "diagram.png", lang=d_lang)
            if png_path and png_path.is_file():
                with PILImage.open(png_path) as im:
                    iw, ih = im.size
                max_img_w = max(4.0 * cm, doc.width - 0.4 * cm)
                max_img_h = max(4.0 * cm, doc.height - 1.2 * cm)
                scale = min(max_img_w / max(1, iw), max_img_h / max(1, ih))
                story.extend([RLImage(str(png_path), width=iw * scale, height=ih * scale), Spacer(1, 8)])
            else:
                story.extend([Preformatted(_pdf_sanitize_unicode(d_code), st_c, maxLineLength=90), Spacer(1, 6)])
        elif kind == "code": story.extend([Preformatted(_pdf_sanitize_unicode(content), st_c, maxLineLength=90), Spacer(1, 6)])
        elif kind == "ul":
            for entry in content:
                sub_flag, x = entry if isinstance(entry, tuple) else (False, entry)
                is_sub = (sub_flag is True) or (isinstance(sub_flag, str) and sub_flag.lower() == "sub")
                story.append(
                    Paragraph(
                        _pdf_markup(x),
                        st_l_sub if is_sub else (st_l_h4 if in_h4 else st_l),
                        bulletText="–" if is_sub else "•",
                    )
                )
        elif kind == "ol":
            in_h4 = False
            start_num, ol_items = content if isinstance(content, tuple) else (1, content)
            story.extend(Paragraph(_pdf_markup(x), st_ol, bulletText=f"{idx}.") for idx, x in enumerate(ol_items, start_num))
        elif kind == "table" and content:
            tmeta = _analyze_table(content)
            w = tmeta["widths"]
            st_c_l = ParagraphStyle("PCL", parent=st_cell, alignment=TA_LEFT)
            st_c_r = ParagraphStyle("PCR", parent=st_cell, alignment=TA_RIGHT)
            st_c_c = ParagraphStyle("PCC", parent=st_cell, alignment=TA_CENTER)
            st_c_b = ParagraphStyle("PCB", parent=st_cell, fontName=p_bold, alignment=TA_RIGHT)
            data = []
            for r_i, row in enumerate(content):
                is_tot = r_i > 0 and any(str(v).strip().lower() in ("total", "jumlah", "grand total") for v in row)
                row_cells = []
                for c_i, v in enumerate(row):
                    if tmeta["is_signature"]:
                        st_use = ParagraphStyle("PSig", parent=st_cell, fontName=p_bold if r_i == 1 else p_font, alignment=TA_CENTER)
                    elif r_i == 0:
                        st_use = ParagraphStyle(f"PH{c_i}", parent=st_hdr, alignment=TA_RIGHT if c_i in tmeta["right_cols"] else (TA_CENTER if c_i in tmeta["center_cols"] else TA_LEFT))
                    elif is_tot:
                        st_use = st_c_b if c_i in tmeta["right_cols"] else ParagraphStyle("PCBL", parent=st_cell, fontName=p_bold, alignment=TA_LEFT)
                    elif c_i in tmeta["right_cols"]:
                        st_use = st_c_r
                    elif c_i in tmeta["center_cols"]:
                        st_use = st_c_c
                    else:
                        st_use = st_c_l
                    row_cells.append(Paragraph(_pdf_markup(v), st_use))
                data.append(row_cells)
            safe_tbl_w = max(200.0, doc.width - 14.0)
            t = Table(data, colWidths=[safe_tbl_w * (x / sum(w)) for x in w], repeatRows=0 if tmeta["is_signature"] else 1)
            if tmeta["is_signature"]:
                t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 10), ("BOTTOMPADDING", (0, 0), (-1, -1), 10)]))
            else:
                row_nosplit = [("NOSPLIT", (0, r_idx), (-1, r_idx)) for r_idx in range(len(data))]
                t.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, 0), c_pri),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, c_alt]),
                    ("GRID", (0, 0), (-1, -1), 0.5, c_brd),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    *row_nosplit,
                    ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                    ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ]))
            story.append(KeepTogether([t, Spacer(1, 8)]) if len(data) <= 10 else t)
            if len(data) > 10:
                story.append(Spacer(1, 8))

    def _footer(canvas, d):
        canvas.saveState(); canvas.setFont("Helvetica", 8); canvas.setFillColor(colors.HexColor("#64748B"))
        canvas.drawRightString(pagesize[0] - mx, 1.0 * cm, f"Halaman {d.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)

def build_xlsx_print_ready(title: str, body_text: str, path: Path) -> None:
    body_text = strip_html_linebreaks(_html_tables_to_markdown(body_text))
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    tpl, clean_body = resolve_template(title, body_text)
    blocks = _strip_dup_title(title, parse_rich_blocks(clean_body))
    orient = detect_orientation(title, clean_body, blocks, for_xlsx=True)
    wb = Workbook(); ws = wb.active; ws.title = "Dokumen"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE if orient == "landscape" else ws.ORIENTATION_PORTRAIT
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1; ws.page_setup.fitToHeight = 0

    pri_h, acc_h = tpl["primary"].lstrip("#"), tpl["accent"].lstrip("#")
    brd_h, alt_h, mut_h = tpl["border"].lstrip("#"), tpl["alt_row"].lstrip("#"), tpl["muted"].lstrip("#")
    x_font = tpl["docx_font"]
    thin = Side(style="thin", color=brd_h)
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    hdr_fill = PatternFill("solid", fgColor=pri_h)
    alt_fill = PatternFill("solid", fgColor=alt_h)

    row_i = 1
    ws.cell(row_i, 1, title).font = Font(name=x_font, size=14, bold=True, color=pri_h); row_i += 1
    row_i += 1

    for kind, content in blocks:
        if kind in ("title", "h2", "h3"):
            ws.cell(row_i, 1, content).font = Font(name=x_font, size=11, bold=True, color=acc_h); row_i += 1
        elif kind in ("p", "quote", "code"):
            c = ws.cell(row_i, 1, content); c.alignment = Alignment(wrap_text=True, vertical="top"); row_i += 1
        elif kind == "ul":
            for entry in content:
                _, item = entry if isinstance(entry, tuple) else (False, entry)
                c = ws.cell(row_i, 1, f"• {item}"); c.alignment = Alignment(wrap_text=True, vertical="top"); row_i += 1
        elif kind == "ol":
            start_num, ol_items = content if isinstance(content, tuple) else (1, content)
            for idx, item in enumerate(ol_items, start_num):
                c = ws.cell(row_i, 1, f"{idx}. {item}"); c.alignment = Alignment(wrap_text=True, vertical="top"); row_i += 1
        elif kind == "table" and content:
            xmeta = _analyze_table(content)
            for r_idx, r_vals in enumerate(content):
                max_lines = 1
                is_tot = r_idx > 0 and any(str(v).strip().lower() in ("total", "jumlah", "grand total") for v in r_vals)
                for c_idx, val in enumerate(r_vals, start=1):
                    clean_val = _clean_cell_text(re.sub(r"`([^`]+)`", r"\1", re.sub(r"\*\*([^*]+)\*\*", r"\1", str(val or ""))))
                    max_lines = max(max_lines, 1 + len(clean_val) // 36)
                    cell = ws.cell(row_i, c_idx, clean_val)
                    cell.border = border
                    h_align = "right" if (c_idx - 1) in xmeta["right_cols"] else ("center" if (c_idx - 1) in xmeta["center_cols"] else "left")
                    cell.alignment = Alignment(wrap_text=True, vertical="top", horizontal=h_align)
                    if r_idx == 0:
                        cell.fill = hdr_fill; cell.font = Font(name=x_font, size=10, bold=True, color="FFFFFF")
                    else:
                        if is_tot:
                            cell.fill = alt_fill; cell.font = Font(name=x_font, size=10, bold=True)
                        elif r_idx % 2 == 0:
                            cell.fill = alt_fill
                ws.row_dimensions[row_i].height = max(20, max_lines * 15)
                row_i += 1
            row_i += 1

    for col in ws.columns:
        max_len = max((len(str(c.value or "")) for c in col), default=10)
        ws.column_dimensions[get_column_letter(col[0].column)].width = max(12, min(42, max_len + 3))
    wb.save(str(path))

def _format_plain_markdown(text: str) -> str:
    """Bersihkan baris pemisah tabel Markdown dan format tabel pipe agar rapi di teks/gambar."""
    out_lines = []
    for raw in str(text or "").splitlines():
        st = raw.strip()
        if _is_sep(st) or re.fullmatch(r"[|\-: ]{4,}", st):
            continue
        if "|" in st:
            cells = [_clean_cell_text(c) for c in _split_row(st)]
            out_lines.append(" | ".join(cells))
            continue
        cleaned = re.sub(r"\*\*([^*]+)\*\*", r"\1", st)
        cleaned = re.sub(r"\*([^ *\n][^*\n]*)\*", r"\1", cleaned)
        cleaned = re.sub(r"`([^`]+)`", r"\1", cleaned)
        out_lines.append(cleaned)
    return "\n".join(out_lines).strip()


# === FORMAL LETTER RENDERER (TATA NASKAH DINAS) ===
_FL_TITLE_RE = re.compile(r"\b(surat\s+(?:permintaan|permohonan|tugas|keputusan|edaran|undangan|keterangan|pengantar|pemberitahuan|dinas|resmi|kuasa|pernyataan|balasan|penawaran)|nota\s+dinas)\b", re.I)
_FL_META_RE = re.compile(r"^\*{0,2}(Nomor|No\.?|Sifat|Lampiran|Lamp\.?|Perihal|Hal)\*{0,2}\s*:\s*(.*)$", re.I)
_FL_DATE_RE = re.compile(r"^(?:\[?(?:Kota|Tempat|Kabupaten|Kota/Kabupaten)[^\]]*\]?|[A-Z][a-zA-Z.\s]{2,28}),\s*(?:\[?Tanggal[^\]]*\]?|\d{1,2}\s+[A-Za-z]+\s+\d{4})$", re.I)
_FL_SIGN_RE = re.compile(r"^(?:Hormat\s+kami|Salam\s+hormat|Mengetahui|Yang\s+bermohon|Pemohon|Wassalamu|Kepala\s+|Dekan\s+|Direktur\s+|Ketua\s+|Sekretaris\s+|a\.n\.\s+|an\.\s+)", re.I)
_FL_INTRO_RE = re.compile(r"^(?:Halo\b|Hai\b|Berikut\b|Tentu\b|Baik\b|Silakan\b|Di\s+bawah\s+ini\b|Contoh\s+Surat\b|Template\s+Surat\b|Draf\s+Surat\b|Draft\s+Surat\b)", re.I)
_FL_OUTRO_RE = re.compile(r"^(?:Tips\s+Penyesuaian|Catatan\s+Penting|Catatan\s+Penggunaan|Panduan\s+Pengisian|Cara\s+Menggunakan|Contoh\s+Format\s+PDF|Checklist\s+Pra|Semoga\s+(?:surat|template|draf)|Jika\s+ada\s+bagian|Apabila\s+ada\s+data|Selamat\s+bekerja)", re.I)
_FL_NUM_RE = re.compile(r"^\d+[.)]\s*")

def is_formal_letter(title: str, body_text: str) -> bool:
    s = f"{title}\n{str(body_text or '')[:1500]}"
    if _FL_TITLE_RE.search(s): return True
    lo = s.lower()
    return ("kepada yth" in lo or "\nyth." in lo) and any(k in lo for k in ("nomor:", "nomor :", "perihal:", "dengan hormat"))

def _fl_md(t: str) -> str:
    s = re.sub(r"^#{1,6}\s+", "", str(t or "").strip())
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
    s = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"\1", s)
    return re.sub(r"\s{2,}", " ", re.sub(r"`([^`]+)`", r"\1", s)).strip()

def _fl_rl(t: str, bold: bool = False, ul: bool = False) -> str:
    from xml.sax.saxutils import escape as _esc
    s = _esc(str(t or "").strip())
    s = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<i>\1</i>", s)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    if ul: s = f"<u>{s}</u>"
    if bold and not (s.startswith("<b>") and s.endswith("</b>")): s = f"<b>{s}</b>"
    return s

def _fl_clean(body_text: str) -> str:
    v = re.sub(r"<!--\s*template\s*:[^>]*-->", "", str(body_text or ""), flags=re.I)
    v = re.sub(r"<br\d*(?:\s[^>]*)?/?>", "\n", v, flags=re.I)
    v = re.sub(r"</p>\s*<p[^>]*>", "\n\n", v, flags=re.I)
    v = re.sub(r"</?(?:p|div|span|b|strong|i|em|u|ul|ol|li|table|tr|td|th|thead|tbody)[^>]*>", " ", v, flags=re.I)
    v = v.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("\r\n", "\n")
    raw = v.splitlines()
    st_i = 0
    while st_i < len(raw):
        st, pl = raw[st_i].strip(), _fl_md(raw[st_i])
        if not st or re.fullmatch(r"[-*_=─━]{3,}", st) or _FL_INTRO_RE.match(pl) or (st.startswith("# ") and _FL_TITLE_RE.search(pl)):
            st_i += 1; continue
        break
    lines = raw[st_i:]
    en_i = next((i for i, l in enumerate(lines) if i > 5 and _FL_OUTRO_RE.match(_fl_md(l))), len(lines))
    out = []
    for l in lines[:en_i]:
        st = l.strip()
        if re.match(r"^#{1,4}\s*(?:\d+\.\s*)?(?:Kop\s+Surat|Nomor,\s*Lampiran|Alamat\s+Tujuan|Isi\s+Surat|Penutup\s*&?\s*Tanda)", st, re.I): continue
        if re.match(r"^\|?\s*No\s*\|\s*Paragraf\s*\|", st, re.I) or ("|" in st and re.fullmatch(r"[|:\-\s]{3,}", st)): continue
        mr = re.match(r'^\|?\s*\d+\s*\|\s*\*{0,2}[^|]+\*{0,2}\s*\|\s*"?(.+?)"?\s*\|?$', st)
        if mr: out.extend([mr.group(1).strip().strip('"'), ""]); continue
        out.append(l)
    return "\n".join(out).strip()

def _fl_blocks(blines: list[str]) -> list[tuple]:
    blks, i, n, in_l = [], 0, len(blines), False
    while i < n:
        st = blines[i].strip()
        if not st or re.fullmatch(r"[-*_=─━]{3,}", st): in_l = False; i += 1; continue
        if re.match(r"^(\d+)[.)]\s+(.+)$", st):
            its = []
            while i < n:
                m = re.match(r"^(\d+)[.)]\s+(.+)$", blines[i].strip())
                if not m: break
                its.append((m.group(1), m.group(2).strip())); i += 1
            blks.append(("ol", its)); in_l = False; continue
        is_b = bool(re.match(r"^[-*•▪▸►–]\s+", st))
        is_imp = in_l and len(st) <= 220 and not re.match(r"^(?:Demikian|Atas\s+perhatian|Laporan\s+dapat|Kami\s+memahami|Sehubungan)", st, re.I) and (st.endswith((";", "; atau", "; dan")) or (blks and blks[-1][0] == "ul"))
        if is_b or is_imp:
            its = []
            while i < n:
                cur = blines[i].strip()
                if not cur: break
                if re.match(r"^[-*•▪▸►–]\s+", cur): its.append(re.sub(r"^[-*•▪▸►–]\s+", "", cur).strip()); i += 1
                elif in_l and len(cur) <= 220 and not re.match(r"^(?:Demikian|Atas\s+perhatian|Laporan\s+dapat|Kami\s+memahami|Sehubungan|\d+[.)]\s)", cur, re.I) and (cur.endswith((";", "; atau", "; dan")) or its):
                    its.append(cur); i += 1
                    if cur.endswith(".") and not cur.endswith("dst."): in_l = False; break
                else: break
            if its:
                if blks and blks[-1][0] == "ul": blks[-1][1].extend(its)
                else: blks.append(("ul", its))
            continue
        pts = [st]; i += 1
        while i < n:
            nx = blines[i].strip()
            if not nx or re.fullmatch(r"[-*_=─━]{3,}", nx) or re.match(r"^(?:\d+[.)]\s+|[-*•▪▸►–]\s+)", nx) or pts[-1].endswith(":"): break
            if re.match(r"^(?:Dasar\s+hukum|Adapun|Laporan\s+dapat|Kami\s+memahami|Demikian|Penyampaian)", nx, re.I): break
            pts.append(nx); i += 1
        j = " ".join(pts); blks.append(("p", j)); in_l = j.rstrip().endswith(":")
    return blks

def _fl_parse(clean_text: str) -> dict:
    lines = clean_text.splitlines(); n = len(lines)
    ms = next((i for i, l in enumerate(lines) if _FL_META_RE.match(l.strip()) or re.match(r"^(?:Kepada\s+Yth|Yth\.)", _fl_md(l), re.I)), None)
    kop, top_d, cur = [], "", 0
    if ms is not None:
        for l in lines[:ms]:
            st = _fl_md(l)
            if not st or re.fullmatch(r"[-*_=─━]{3,}", st): continue
            if _FL_DATE_RE.match(st) and kop: top_d = st
            else: kop.append(st)
        cur = ms
    if not kop: kop = ["[NAMA INSTANSI / PEMERINTAH DAERAH / UNIVERSITAS]", "[NAMA PERANGKAT DAERAH / DINAS / FAKULTAS]", "[Alamat Lengkap Instansi | Telepon: ... | Email: ...]"]
    meta = []
    while cur < n:
        st, pl = lines[cur].strip(), _fl_md(lines[cur])
        if not st or re.fullmatch(r"[-*_=─━]{3,}", st): cur += 1; continue
        if _FL_DATE_RE.match(pl) and not top_d: top_d = pl; cur += 1; continue
        m = _FL_META_RE.match(st)
        if m:
            k = {"no": "Nomor", "lamp": "Lampiran", "hal": "Perihal"}.get(m.group(1).strip().rstrip(".").lower(), m.group(1).strip().rstrip(".").capitalize())
            meta.append((k, _fl_md(m.group(2)))); cur += 1; continue
        break
    rec = []
    while cur < n:
        st = _fl_md(lines[cur])
        if not st:
            if rec: cur += 1; break
            cur += 1; continue
        if re.match(r"^(?:Dengan\s+hormat|Assalamu)", st, re.I) or (not rec and not re.match(r"^(?:Kepada\s+Yth|Yth\.)", st, re.I)): break
        my = re.match(r"^(Kepada\s+Yth\.?|Yth\.?)\s+(.+)$", st, re.I)
        rec.extend([my.group(1), my.group(2).strip()] if my else [st]); cur += 1
        if re.match(r"^(?:di\s+Tempat|di\s+\[?Tempat\]?|Tempat)$", st, re.I) or len(rec) >= 6: break
    if len(rec) >= 2 and rec[-2].strip().lower() == "di":
        loc = rec.pop(); rec[-1] = f"di {loc}"
    while cur < n and not lines[cur].strip(): cur += 1
    sal = ""
    if cur < n and re.match(r"^(?:Dengan\s+hormat|Assalamu)", _fl_md(lines[cur]), re.I): sal = _fl_md(lines[cur]); cur += 1
    rest = lines[cur:]
    ti = next((i for i, l in enumerate(rest) if re.match(r"^Tembusan\s*:?$", _fl_md(l), re.I)), None)
    temb = [_fl_md(x) for x in rest[ti + 1:] if _fl_md(x)] if ti is not None else []
    pt = rest[:ti] if ti is not None else rest
    ci = max((i for i, l in enumerate(pt) if re.search(r"\b(?:Demikian\b|terima\s+kasih\.?)\b", _fl_md(l), re.I)), default=-1)
    si = next((i for i in range(ci + 1 if ci >= 0 else max(0, len(pt) - 10), len(pt)) if _fl_md(pt[i]) and (_FL_SIGN_RE.match(_fl_md(pt[i])) or _FL_DATE_RE.match(_fl_md(pt[i])))), None)
    b_raw, s_raw = (pt[:si], [_fl_md(x) for x in pt[si:] if _fl_md(x)]) if si is not None else (pt, [])
    sd, su, sn, sl = "", [], "", []
    for l in s_raw:
        if re.search(r"\(tanda\s+tangan|stempel|materai", l, re.I): continue
        if _FL_DATE_RE.match(l) and not sd: sd = l; continue
        if re.match(r"^(?:Hormat\s+kami|Salam\s+hormat|Mengetahui|Wassalamu|a\.n\.|an\.)", l, re.I): su.append(l); continue
        if re.match(r"^(?:NIP|NIDN|NRP|NIK|Jabatan)\b", l, re.I): sl.append(l); continue
        if not sn and ("nama lengkap" in l.lower() or re.search(r",\s*(?:S\.|M\.|Dr\.|Prof\.|\[Gelar\])", l) or (su and not re.match(r"^(?:Kepala|Dekan|Direktur|Ketua|Staf|Dosen|Sekretaris)\b", l, re.I))): sn = l; continue
        (su if not sn else sl).append(l)
    if not sd and not top_d: sd = "[Kota], [Tanggal Surat]"
    elif top_d and sd: sd = ""
    if not su and (sn or sl): su = ["Hormat kami,"]
    return {"kop": kop, "top_d": top_d, "meta": meta, "rec": rec, "sal": sal, "blks": _fl_blocks(b_raw), "sig": {"d": sd, "u": su, "n": sn, "l": sl}, "temb": temb}

def build_formal_letter_pdf(title: str, body_text: str, path: Path) -> None:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT, TA_RIGHT
    from reportlab.lib.pagesizes import portrait
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import HRFlowable, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    ct = _fl_clean(body_text); d = _fl_parse(ct)
    _, pw, ph = detect_paper_size(title, body_text)
    ps = portrait((pw * cm, ph * cm))
    f_r, f_b = _ensure_pdf_unicode_fonts()[0].get("Times-Roman", ("Times-Roman", "Times-Bold"))
    bul = "•" if f_r != "Times-Roman" else "-"
    dn = len(ct) > 1850
    fs, ld, sp_p, sg = (9.3, 12.0, 3.2, 1.1 * cm) if dn else (10.3, 13.5, 4.5, 1.35 * cm)
    doc = SimpleDocTemplate(str(path), pagesize=ps, leftMargin=2.2 * cm, rightMargin=2.0 * cm, topMargin=1.35 * cm, bottomMargin=1.35 * cm, title=title)
    bs, ink, mut = getSampleStyleSheet(), colors.HexColor("#111827"), colors.HexColor("#374151")
    sk1 = ParagraphStyle("LK1", parent=bs["Normal"], fontName=f_b, fontSize=12.5, leading=15, alignment=TA_CENTER, textColor=ink, spaceAfter=1)
    sk2 = ParagraphStyle("LK2", parent=bs["Normal"], fontName=f_b, fontSize=11.5, leading=14, alignment=TA_CENTER, textColor=ink, spaceAfter=1.5)
    sks = ParagraphStyle("LKS", parent=bs["Normal"], fontName=f_r, fontSize=9.0, leading=11.5, alignment=TA_CENTER, textColor=mut, spaceAfter=1)
    sdt = ParagraphStyle("LDt", parent=bs["Normal"], fontName=f_r, fontSize=fs, leading=ld, alignment=TA_RIGHT, textColor=ink, spaceAfter=4)
    sm = ParagraphStyle("LM", parent=bs["Normal"], fontName=f_r, fontSize=fs, leading=ld - 0.5, alignment=TA_LEFT, textColor=ink, spaceAfter=0)
    sl = ParagraphStyle("LL", parent=sm, spaceAfter=1.2)
    sb = ParagraphStyle("LB", parent=bs["Normal"], fontName=f_r, fontSize=fs, leading=ld, alignment=TA_JUSTIFY, textColor=ink, spaceAfter=sp_p)
    sli = ParagraphStyle("LLi", parent=sb, leftIndent=18, firstLineIndent=-13, spaceAfter=1.6)
    sth = ParagraphStyle("LTh", parent=bs["Normal"], fontName=f_b, fontSize=9.0, leading=11.5, alignment=TA_LEFT, textColor=ink, spaceAfter=1)
    stb = ParagraphStyle("LTb", parent=bs["Normal"], fontName=f_r, fontSize=8.8, leading=11.0, alignment=TA_LEFT, textColor=ink, leftIndent=10, spaceAfter=0.8)
    st = []
    for i, kl in enumerate(d["kop"]):
        ia = bool(re.search(r"\b(jalan|jl\.|telp|telepon|fax|email|website|kode\s+pos|alamat)\b", kl, re.I)) or i >= 2
        st.append(Paragraph(_fl_rl(kl if ia else kl.upper(), bold=not ia), sks if ia else (sk1 if i == 0 else sk2)))
    st.extend([Spacer(1, 3), HRFlowable(width="100%", thickness=2.0, color=ink, spaceBefore=0, spaceAfter=1.5), HRFlowable(width="100%", thickness=0.6, color=ink, spaceBefore=0, spaceAfter=7)])
    if d["top_d"]: st.append(Paragraph(_fl_rl(d["top_d"]), sdt))
    if d["meta"]:
        tr = [[Paragraph(_fl_rl(k), sm), Paragraph(":", sm), Paragraph(_fl_rl(v, bold=(k.lower() == "perihal")), sm)] for k, v in d["meta"]]
        mt = Table(tr, colWidths=[2.1 * cm, 0.35 * cm, max(6.0 * cm, doc.width - 2.45 * cm)])
        mt.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 2), ("TOPPADDING", (0, 0), (-1, -1), 0.6), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.0)]))
        st.extend([mt, Spacer(1, 5)])
    for rl in d["rec"]: st.append(Paragraph(_fl_rl(rl), sl))
    if d["rec"]: st.append(Spacer(1, 4))
    if d["sal"]: st.extend([Paragraph(_fl_rl(d["sal"]), sl), Spacer(1, 3)])
    for k, c in d["blks"]:
        if k == "p": st.append(Paragraph(_fl_rl(c), sb))
        elif k == "ol": st.extend([Paragraph(f"{nm}.&nbsp;&nbsp;{_fl_rl(it)}", sli) for nm, it in c] + [Spacer(1, 2)])
        elif k == "ul": st.extend([Paragraph(f"{bul}&nbsp;&nbsp;{_fl_rl(it)}", sli) for it in c] + [Spacer(1, 2)])
    sig = d["sig"]
    if any(sig.values()):
        se = ([Paragraph(_fl_rl(sig["d"]), sl)] if sig["d"] else []) + [Paragraph(_fl_rl(u), sl) for u in sig["u"]] + [Spacer(1, sg)]
        if sig["n"]: se.append(Paragraph(_fl_rl(sig["n"], bold=True, ul=True), sl))
        se.extend([Paragraph(_fl_rl(lo), sl) for lo in sig["l"]])
        stbl = Table([["", se]], colWidths=[doc.width * 0.54, doc.width * 0.46])
        stbl.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
        st.append(KeepTogether([Spacer(1, 5), stbl]))
    if d["temb"]:
        te = [Spacer(1, 5), Paragraph("<u>Tembusan:</u>", sth)]
        for i, tb in enumerate(d["temb"], 1):
            te.append(Paragraph(f"{i}. {_fl_rl(_FL_NUM_RE.sub('', tb))}", stb))
        st.append(KeepTogether(te))
    def _lp(cv, dobj):
        cv.saveState(); cv.setFont(f_r, 8.5); cv.setFillColor(colors.HexColor("#6B7280")); cv.drawRightString(ps[0] - 2.0 * cm, 0.9 * cm, f"Halaman {dobj.page}"); cv.restoreState()
    doc.build(st, onLaterPages=_lp)

def build_formal_letter_docx(title: str, body_text: str, path: Path) -> None:
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls
    from docx.shared import Cm, Pt, RGBColor
    ct = _fl_clean(body_text); d = _fl_parse(ct)
    _, pw, ph = detect_paper_size(title, body_text)
    doc = Document(); sec = doc.sections[0]
    sec.orientation, sec.page_width, sec.page_height = WD_ORIENT.PORTRAIT, Cm(pw), Cm(ph)
    sec.top_margin, sec.bottom_margin, sec.left_margin, sec.right_margin = Cm(1.5), Cm(1.5), Cm(2.2), Cm(2.0)
    nm = doc.styles["Normal"]; nm.font.name, nm.font.size = "Times New Roman", Pt(10.5)
    nm.paragraph_format.line_spacing, nm.paragraph_format.space_after = 1.15, Pt(4.5)
    ink = RGBColor(17, 24, 39)
    def _nb(t): t._tbl.tblPr.append(parse_xml(f'<w:tblBorders {nsdecls("w")}><w:top w:val="none"/><w:left w:val="none"/><w:bottom w:val="none"/><w:right w:val="none"/><w:insideH w:val="none"/><w:insideV w:val="none"/></w:tblBorders>'))
    for i, kl in enumerate(d["kop"]):
        p = doc.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.CENTER; p.paragraph_format.space_after = Pt(1)
        ia = bool(re.search(r"\b(jalan|jl\.|telp|telepon|fax|email|website|kode\s+pos|alamat)\b", kl, re.I)) or i >= 2
        r = p.add_run(kl if ia else kl.upper()); r.font.name, r.font.color.rgb, r.font.size, r.bold = "Times New Roman", ink, Pt(9.5 if ia else (13 if i == 0 else 12)), not ia
    pl = doc.add_paragraph(); pl.paragraph_format.space_before, pl.paragraph_format.space_after = Pt(2), Pt(7)
    pl._p.get_or_add_pPr().append(parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="double" w:sz="12" w:space="2" w:color="111827"/></w:pBdr>'))
    if d["top_d"]:
        pd = doc.add_paragraph(); pd.alignment = WD_ALIGN_PARAGRAPH.RIGHT; pd.paragraph_format.space_after = Pt(4)
        r = pd.add_run(d["top_d"]); r.font.name, r.font.size = "Times New Roman", Pt(10.5)
    if d["meta"]:
        tbl = doc.add_table(rows=len(d["meta"]), cols=3); _nb(tbl); tbl.autofit = False
        ws = [Cm(2.2), Cm(0.4), Cm(max(6.0, pw - 6.8))]
        for ri, (k, v) in enumerate(d["meta"]):
            for ci, tx in enumerate((k, ":", v)):
                cell = tbl.cell(ri, ci); cell.width = ws[ci]; p0 = cell.paragraphs[0]; p0.paragraph_format.space_after = Pt(1.2)
                r = p0.add_run(tx); r.font.name, r.font.size, r.bold = "Times New Roman", Pt(10.5), (ci == 2 and k.lower() == "perihal")
        doc.add_paragraph().paragraph_format.space_after = Pt(3)
    for rl in d["rec"]:
        p = doc.add_paragraph(); p.paragraph_format.space_after = Pt(1.2)
        r = p.add_run(rl); r.font.name, r.font.size = "Times New Roman", Pt(10.5)
    if d["rec"]: doc.add_paragraph().paragraph_format.space_after = Pt(2)
    if d["sal"]:
        p = doc.add_paragraph(); p.paragraph_format.space_after = Pt(3.5)
        r = p.add_run(d["sal"]); r.font.name, r.font.size = "Times New Roman", Pt(10.5)
    for k, c in d["blks"]:
        if k == "p":
            p = doc.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY; p.paragraph_format.space_after = Pt(4.2)
            _docx_runs(p, c, size=10.5)
            for r in p.runs: r.font.name = "Times New Roman"
        elif k in ("ol", "ul"):
            for it in c:
                tx = f"{it[0]}.\t{it[1]}" if k == "ol" else f"•\t{it}"
                p = doc.add_paragraph(); p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
                p.paragraph_format.left_indent, p.paragraph_format.first_line_indent = Cm(0.85), Cm(-0.45); p.paragraph_format.tab_stops.add_tab_stop(Cm(0.85), WD_TAB_ALIGNMENT.LEFT); p.paragraph_format.space_after = Pt(2.2)
                _docx_runs(p, tx, size=10.5)
                for r in p.runs: r.font.name = "Times New Roman"
    sig = d["sig"]
    if any(sig.values()):
        doc.add_paragraph().paragraph_format.space_after = Pt(5)
        stbl = doc.add_table(rows=1, cols=2); _nb(stbl); stbl.autofit = False
        stbl.cell(0, 0).width, rc = Cm((pw - 4.2) * 0.54), stbl.cell(0, 1); rc.width = Cm((pw - 4.2) * 0.46)
        first = [True]
        def _sl(tx, b=False, u=False, sb=0):
            p = rc.paragraphs[0] if first[0] else rc.add_paragraph(); first[0] = False
            p.paragraph_format.space_before, p.paragraph_format.space_after = Pt(sb), Pt(1.2)
            r = p.add_run(tx); r.font.name, r.font.size, r.bold, r.underline = "Times New Roman", Pt(10.5), b, u
        if sig["d"]: _sl(sig["d"])
        for u in sig["u"]: _sl(u)
        if sig["n"]: _sl(sig["n"], b=True, u=True, sb=34)
        for lo in sig["l"]: _sl(lo)
    if d["temb"]:
        pt = doc.add_paragraph(); pt.paragraph_format.space_before, pt.paragraph_format.space_after = Pt(7), Pt(1.2)
        rt = pt.add_run("Tembusan:"); rt.bold, rt.underline, rt.font.name, rt.font.size = True, True, "Times New Roman", Pt(9.5)
        for i, tb in enumerate(d["temb"], 1):
            p = doc.add_paragraph(); p.paragraph_format.left_indent, p.paragraph_format.space_after = Cm(0.4), Pt(1)
            r = p.add_run(f"{i}. {_FL_NUM_RE.sub('', tb)}"); r.font.name, r.font.size = "Times New Roman", Pt(9.5)
    doc.save(str(path))

