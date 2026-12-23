import os
import re
import difflib
from pathlib import Path
from docx import Document
from docx.shared import Pt, Cm
from docx.enum.text import WD_ALIGN_PARAGRAPH
from app.core.config import DATABASE_URL
from app.services.document_service import STORAGE_DIR, parse_blocks
from app.services.master_agent import ask_ai

try:
    import psycopg
except ImportError:
    psycopg = None  # type: ignore[assignment]

_DSN = (DATABASE_URL or "").replace("postgresql+psycopg://", "postgresql://").replace("postgres://", "postgresql://")


def _slug_key(title: str) -> str:
    clean = re.sub(r"[^a-z0-9]+", "_", (title or "skripsi").lower()).strip("_")
    return (clean[:64] or "skripsi_utama")


def purge_thesis_review_history(user_id: str) -> int:
    """Hapus riwayat pra-review skripsi milik pengguna (draf + catatan AI)."""
    if not psycopg or not _DSN:
        return 0
    try:
        with psycopg.connect(_DSN, connect_timeout=3) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM thesis_review_history WHERE user_id = %s",
                    (str(user_id),),
                )
                deleted = int(cur.rowcount or 0)
            conn.commit()
        return deleted
    except Exception:
        return 0


def _compute_diff(old_text: str, new_text: str, max_chars: int = 4500) -> str:
    old_lines = [l.strip() for l in (old_text or "").splitlines() if l.strip()]
    new_lines = [l.strip() for l in (new_text or "").splitlines() if l.strip()]
    diff = list(difflib.unified_diff(old_lines, new_lines, fromfile="Draf_Sebelumnya", tofile="Draf_Revisi", lineterm="", n=1))
    summary = "\n".join(diff)
    if not summary:
        return "(Tidak ditemukan perubahan teks yang signifikan dari versi sebelumnya.)"
    return summary[:max_chars]


def run_thesis_revision_review(
    user_id: str,
    title: str,
    draft_text: str,
    thesis_key: str | None = None,
) -> dict:
    """Melakukan pra-review skripsi & melacak perubahan dibanding versi sebelumnya."""
    if not psycopg or not _DSN:
        raise RuntimeError("Koneksi PostgreSQL tidak tersedia.")

    key = _slug_key(thesis_key or title)
    prev_row = None

    with psycopg.connect(_DSN, connect_timeout=3) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT version_num, draft_text, review_notes
                FROM thesis_review_history
                WHERE user_id = %s AND thesis_key = %s
                ORDER BY version_num DESC
                LIMIT 1;
                """,
                (str(user_id), key),
            )
            prev_row = cur.fetchone()

    if prev_row is None:
        version_num = 1
        diff_text = ""
        prompt = (
            "Anda adalah dosen pembimbing dan penguji skripsi bidang Informatika.\n"
            "Lakukan PRA-REVIEW DRAF SKRIPSI (Versi 1) berikut secara terstruktur dan objektif.\n"
            "Evaluasi: (1) Kejelasan latar belakang & rumusan masalah, (2) Kesesuaian metodologi, "
            "(3) Konsistensi sitasi/referensi standar IEEE, dan (4) Daftar Poin Revisi Wajib yang bernomor.\n\n"
            f"Judul/Topik: {title}\n\n"
            f"Isi Draf:\n{draft_text[:14000]}"
        )
    else:
        prev_ver, prev_draft, prev_notes = prev_row
        version_num = int(prev_ver) + 1
        diff_text = _compute_diff(prev_draft, draft_text)
        prompt = (
            "Anda adalah dosen pembimbing skripsi bidang Informatika.\n"
            f"Mahasiswa mengunggah REVISI DRAF SKRIPSI (Versi {version_num}) berdasarkan catatan Versi {prev_ver}.\n"
            "Tugas Anda adalah membandingkan catatan sebelumnya dengan perubahan draf terbaru, lalu menyusun laporan dengan bagian wajib:\n"
            "1. **SUDAH DIPERBAIKI**: Poin revisi sebelumnya yang sudah diperbaiki beserta buktinya.\n"
            "2. **BELUM / KURANG TEPAT**: Poin revisi yang masih terlewat atau belum memenuhi standar akademik/IEEE.\n"
            "3. **TEMUAN BARU**: Ketidakkonsistenan baru antar-bab akibat revisi.\n\n"
            f"=== CATATAN PRA-REVIEW VERSI {prev_ver} ===\n{prev_notes[:4000]}\n\n"
            f"=== RINGKASAN PERUBAHAN TEKS (DIFF v{prev_ver} -> v{version_num}) ===\n{diff_text}\n\n"
            f"=== DRAF TERBARU (VERSI {version_num}) ===\n{draft_text[:10000]}"
        )

    ai_res = ask_ai(prompt, "default", prefer_sumopod=True)
    review_notes = ai_res.get("text", "").strip()

    with psycopg.connect(_DSN, connect_timeout=3) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO thesis_review_history
                (user_id, thesis_key, version_num, document_title, draft_text, review_notes, diff_summary)
                VALUES (%s, %s, %s, %s, %s, %s, %s);
                """,
                (str(user_id), key, version_num, title, draft_text, review_notes, diff_text or None),
            )
        conn.commit()

    return {
        "thesis_key": key,
        "version": version_num,
        "is_revision": version_num > 1,
        "previous_version": version_num - 1 if version_num > 1 else None,
        "diff_summary": diff_text if version_num > 1 else None,
        "review_notes": review_notes,
        "provider": ai_res.get("provider"),
        "model": ai_res.get("model"),
        "prompt_tokens": int(ai_res.get("prompt_tokens") or 0),
        "completion_tokens": int(ai_res.get("completion_tokens") or 0),
        "total_tokens": int(ai_res.get("prompt_tokens") or 0) + int(ai_res.get("completion_tokens") or 0),
    }


def create_academic_docx(title: str, content: str, user_id: str | int) -> Path:
    """Membuat DOCX standar akademik A4 (margin 4-3-3-3 cm, Times New Roman 12 pt, spasi 1.5)."""
    user_dir = STORAGE_DIR / str(user_id)
    user_dir.mkdir(parents=True, exist_ok=True)
    import uuid
    out_path = user_dir / f"academic_{uuid.uuid4().hex[:12]}.docx"

    doc = Document()
    for section in doc.sections:
        section.page_width = Cm(21.0)
        section.page_height = Cm(29.7)
        section.top_margin = Cm(4.0)
        section.left_margin = Cm(4.0)
        section.bottom_margin = Cm(3.0)
        section.right_margin = Cm(3.0)

    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Times New Roman"
    normal_style.font.size = Pt(12)
    normal_style.paragraph_format.line_spacing = 1.5
    normal_style.paragraph_format.space_after = Pt(6)

    p_title = doc.add_paragraph()
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r_title = p_title.add_run(title.upper())
    r_title.bold = True
    r_title.font.name = "Times New Roman"
    r_title.font.size = Pt(14)

    for line in (content or "").splitlines():
        s = line.strip()
        if not s:
            continue
        p = doc.add_paragraph()
        if s.startswith("#") or (s.isupper() and len(s) < 90):
            clean_h = s.lstrip("#").strip()
            p.paragraph_format.space_before = Pt(10)
            p.paragraph_format.space_after = Pt(4)
            run = p.add_run(clean_h)
            run.bold = True
            run.font.name = "Times New Roman"
            run.font.size = Pt(12)
        elif s.startswith(("- ", "* ")):
            p.paragraph_format.left_indent = Cm(0.75)
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            run = p.add_run("• " + s[2:].replace("**", ""))
            run.font.name = "Times New Roman"
            run.font.size = Pt(12)
        else:
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            p.paragraph_format.first_line_indent = Cm(1.0)
            run = p.add_run(s.replace("**", ""))
            run.font.name = "Times New Roman"
            run.font.size = Pt(12)

    doc.save(str(out_path))
    return out_path


def create_academic_pdf(title: str, content: str, user_id: str | int) -> Path:
    """Konversi dokumen akademik DOCX ke PDF presisi via LibreOffice headless."""
    import subprocess
    from app.services.conversion_limits import libreoffice_slot

    docx_path = create_academic_docx(title, content, user_id)
    with libreoffice_slot():
        subprocess.run(
            ["libreoffice", "--headless", "--convert-to", "pdf", "--outdir", str(docx_path.parent), str(docx_path)],
            check=True,
            timeout=30,
        )
    pdf_path = docx_path.with_suffix(".pdf")
    try:
        docx_path.unlink()
    except Exception:
        pass
    return pdf_path
