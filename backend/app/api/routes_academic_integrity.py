"""Endpoint pemeriksaan integritas akademik online (skill academic-integrity-online).

POST /api/v1/academic-integrity/check
Body: { doc_type, language, field, title, abstract, keywords, allow_fragment_queries,
        text, references[], file_id }

Mengembalikan laporan 4 keluaran terpisah:
  textual_similarity, plagiarism_attribution_review, ai_writing_indicators,
  reference_verification.
"""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.models.academic_integrity import AcademicIntegrityCheck
from app.models.database import get_db
from app.models.user import User
from app.services.academic_integrity_service import run_academic_integrity_check

router = APIRouter(prefix="/api/v1/academic-integrity", tags=["academic-integrity"])


class ReferenceIn(BaseModel):
    doi: str | None = None
    title: str | None = None
    authors: str | None = None
    year: int | None = None
    container: str | None = None


class CheckIn(BaseModel):
    doc_type: str = Field(default="skripsi", max_length=40)
    language: str = Field(default="id", max_length=10)
    field: str | None = Field(default=None, max_length=100)
    title: str | None = Field(default=None, max_length=500)
    abstract: str | None = Field(default=None)
    keywords: str | None = Field(default=None)
    allow_fragment_queries: bool = Field(default=False)
    text: str | None = Field(default=None)
    references: list[ReferenceIn] = Field(default_factory=list)
    file_id: str | None = Field(default=None, max_length=128)
    filename: str | None = Field(default=None, max_length=255)


@router.post("/check")
def academic_integrity_check(
    payload: CheckIn,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Jalankan pemeriksaan integritas akademik online.

    Catatan operasi:
    - Pencarian sumber online mengirimkan judul/abstrak/fragmen pendek ke layanan
      terkait (OpenAlex, Crossref, Semantic Scholar, DOAJ, arXiv). Naskah penuh
      tidak dikirim ke pihak ketiga tanpa persetujuan eksplisit.
    - Keempat keluaran dipisah dan tidak digabung menjadi satu skor.
    - Hasil bukan kesimpulan otomatis plagiarisme dan bukan ekivalensi Turnitin.
    """
    import asyncio

    intake = {
        "check_id": f"ai_{current_user.id}_{payload.doc_type[:20]}",
        "user_id": current_user.id,
        "doc_type": payload.doc_type,
        "language": payload.language,
        "field": payload.field,
        "title": payload.title,
        "abstract": payload.abstract,
        "keywords": payload.keywords,
        "allow_fragment_queries": payload.allow_fragment_queries,
        "text": payload.text,
        "references": [r.model_dump() for r in payload.references],
        "file_id": payload.file_id,
        "filename": payload.filename,
    }

    try:
        report = asyncio.run(run_academic_integrity_check(intake))
    except Exception as exc:  # jaga agar API tetap merespons
        raise HTTPException(
            status_code=502,
            detail=f"Pemeriksaan integritas akademik gagal: {exc}",
        ) from exc

    # Simpan ke DB untuk riwayat & audit.
    try:
        row = AcademicIntegrityCheck(
            user_id=current_user.id,
            file_id=payload.file_id,
            filename=payload.filename,
            doc_type=payload.doc_type,
            language=payload.language,
            field=payload.field,
            title=payload.title,
            allow_fragment_queries=payload.allow_fragment_queries,
            similarity=report.get("textual_similarity", {}),
            attribution=report.get("plagiarism_attribution_review", {}),
            ai_indicators=report.get("ai_writing_indicators", {}),
            reference_verification=report.get("reference_verification", {}),
            sources_searched=report.get("search_summary", {}).get("sources_searched", []),
            full_texts_compared=report.get("search_summary", {}).get("full_texts_compared", 0),
            metadata_leads=report.get("search_summary", {}).get("metadata_leads", 0),
            limitations=report.get("limitations", []),
            excluded_sections=report.get("excluded_sections", []),
        )
        db.add(row)
        db.commit()
    except Exception:
        db.rollback()
        # Simpan gagal tidak boleh memblokir respons laporan kepada pengguna.

    return report
