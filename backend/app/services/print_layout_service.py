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

def _clean_txt(t: str) -> str:
    v = str(t or "")
    for a, b in _GLYPH_MAP.items():
        v = v.replace(a, b)
    v = _BAD_GLYPH.sub("", v)
    v = re.sub(r"\$\s*\\pm\s*([0-9.,]+)\s*\$", r"+/- \1", v)
    v = re.sub(r"\$([^$]{1,24})\$", r"\1", v)
    v = re.sub(r"[ \t]{2,}", " ", v)
    v = re.sub(r"\s+([,.;:!?])", lambda m: m.group(1), v)
    return _strip_orphan_bold(v)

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
    return all(bool(re.fullmatch(r":?[-=\u2500-\u257F]{2,}:?", c)) for c in non_empty)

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

def parse_rich_blocks(text: str) -> list[tuple]:
    lines = _normalize_markdown_lists(text).splitlines()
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
    from docx.enum.text import WD_ALIGN_PARAGRAPH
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
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.shared import Cm, Pt, RGBColor

    tpl, clean_body = resolve_template(title, body_text)
    blocks = _strip_dup_title(title, parse_rich_blocks(clean_body))
    orient = detect_orientation(title, clean_body, blocks)
    doc = Document()
    sec = doc.sections[0]
    if orient == "landscape":
        sec.orientation = WD_ORIENT.LANDSCAPE
        sec.page_width, sec.page_height = Cm(29.7), Cm(21.0)
        sec.top_margin, sec.bottom_margin = Cm(1.8), Cm(1.8)
        sec.left_margin, sec.right_margin = Cm(2.0), Cm(2.0)
    else:
        sec.orientation = WD_ORIENT.PORTRAIT
        sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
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
    hp = doc.add_paragraph(); hp.paragraph_format.space_after = Pt(3)
    hr = hp.add_run(title); hr.bold = True; hr.font.size = Pt(17); hr.font.color.rgb = navy
    mp = doc.add_paragraph(); mp.paragraph_format.space_after = Pt(10)
    mr = mp.add_run(f"Dihasilkan oleh ONE MASTER AI  •  Template: {tpl['label']}  •  {_now_label()}")
    mr.font.size = Pt(8.5); mr.font.color.rgb = muted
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
        elif kind == "ul":
            ul_style = st_l_sub if after_ol else st_l
            for entry in content:
                sub, item = entry if isinstance(entry, tuple) else (False, entry)
                p = doc.add_paragraph(style="List Bullet")
                p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY; p.paragraph_format.widow_control = True
                if sub: p.paragraph_format.left_indent = Cm(1.25)
                p.paragraph_format.space_after = Pt(3); _docx_runs(p, _clean_txt(item))
        elif kind == "ol":
            after_ol = True
            for idx, item in enumerate(content, start=1):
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
    s = str(text or "")
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"\$\s*=\s*\\Sigma\s*\$", "= Σ", s)
    s = re.sub(r"\$([^$\n]{1,40})\$", lambda m: m.group(1).replace("\\times", "×").replace("\\Sigma", "Σ").replace("\\ge", "≥").replace("\\le", "≤").replace(">=", "≥").replace("<=", "≤"), s)
    s = s.replace(">=", "≥").replace("<=", "≤")
    from xml.sax.saxutils import escape
    _, mono_font = _ensure_pdf_unicode_fonts()
    s = escape(_pdf_sanitize_unicode(_clean_txt(text)))
    s = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"\*([^*\n]+)\*", r"<i>\1</i>", s)
    s = re.sub(r"`([^`]+)`", rf'<font name="{mono_font}">\1</font>', s)
    return s
def build_pdf_print_ready(title: str, body_text: str, path: Path) -> None:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT, TA_RIGHT
    from reportlab.lib.pagesizes import A4, landscape, portrait
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import KeepTogether, Paragraph, Preformatted, SimpleDocTemplate, Spacer, Table, TableStyle

    tpl, clean_body = resolve_template(title, body_text)
    blocks = _strip_dup_title(title, parse_rich_blocks(clean_body))
    orient = detect_orientation(title, clean_body, blocks)
    pagesize = landscape(A4) if orient == "landscape" else portrait(A4)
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
    st_l = ParagraphStyle("PL", parent=st_b, leftIndent=16, firstLineIndent=-16, alignment=TA_JUSTIFY, spaceAfter=3.0)
    st_l_sub = ParagraphStyle("PLS", parent=st_b, leftIndent=28, firstLineIndent=-12, alignment=TA_JUSTIFY, spaceAfter=2.5)
    st_q = ParagraphStyle("PQ", parent=st_b, fontName=p_font, fontSize=9.5, leading=14.0, alignment=TA_JUSTIFY, leftIndent=0, textColor=colors.HexColor(tpl["text"]), spaceAfter=0)
    st_c = ParagraphStyle("PC", parent=base["Code"], fontName=mono_font, fontSize=8.3, leading=11.5, backColor=colors.HexColor("#F1F5F9"), leftIndent=8, rightIndent=8)
    st_cell = ParagraphStyle("PCell", parent=base["Normal"], fontName=p_font, fontSize=8.5, leading=11.8, alignment=TA_JUSTIFY)
    st_hdr = ParagraphStyle("PHdr", parent=st_cell, fontName=p_bold, textColor=colors.white)

    meta_line = f"Dihasilkan oleh ONE MASTER AI  •  Template: {tpl['label']}  •  {_now_label()}"
    if tpl["banner_style"] in ("tinted_card", "left_stripe"):
        hdr_tbl = Table([[Paragraph(_pdf_markup(title), st_t)], [Paragraph(meta_line, st_m)]], colWidths=[max(200.0, doc.width - 14.0)])
        hdr_tbl.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,-1),c_tint),("LINEBEFORE",(0,0),(0,-1),4.0,c_acc),("TOPPADDING",(0,0),(-1,-1),8),("BOTTOMPADDING",(0,0),(-1,-1),6),("LEFTPADDING",(0,0),(-1,-1),12),("RIGHTPADDING",(0,0),(-1,-1),10)]))
        story = [hdr_tbl, Spacer(1, 10)]
    else:
        from reportlab.platypus import HRFlowable
        story = [Paragraph(_pdf_markup(title), st_t), Paragraph(meta_line, st_m), HRFlowable(width="100%", thickness=1.5 if tpl["banner_style"] == "top_bar" else 0.8, color=c_acc), Spacer(1, 8)]
    for kind, content in blocks:
        if kind == "rule":
            from reportlab.platypus import HRFlowable
            story.extend([Spacer(1, 3), HRFlowable(width="100%", thickness=0.6, color=colors.HexColor("#CBD5E1")), Spacer(1, 5)])
        elif kind in ("title", "h2"): story.append(Paragraph(_pdf_markup(content), st_h2))
        elif kind == "h3": story.append(Paragraph(_pdf_markup(content), st_h3))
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
                sub, x = entry if isinstance(entry, tuple) else (False, entry)
                story.append(Paragraph(f"{'-' if sub else '•'}  {_pdf_markup(x)}", st_l_sub if sub else st_l))
        elif kind == "ol":
            start_num, ol_items = content if isinstance(content, tuple) else (1, content)
            story.extend(Paragraph(f"{idx}.  {_pdf_markup(x)}", st_l) for idx, x in enumerate(ol_items, start_num))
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
    ws.cell(row_i, 1, f"Dihasilkan oleh ONE MASTER AI • Template: {tpl['label']} • {_now_label()}").font = Font(name=x_font, size=9, color=mut_h); row_i += 2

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
            for idx, item in enumerate(content, start=1):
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
