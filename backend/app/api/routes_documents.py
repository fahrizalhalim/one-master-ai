"""Endpoint generator dokumen: buat DOCX/PDF dari jawaban Master AI."""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.models.database import get_db
from app.models.user import User
from app.services.document_service import (
    create_docx,
    create_pdf,
    resolve_stored_file,
)

router = APIRouter(prefix="/api/v1/documents", tags=["documents"])


class GenerateRequest(BaseModel):
    title: str = Field(default="Dokumen ONE MASTER AI", max_length=120)
    content: str = Field(..., min_length=1, max_length=50000)
    format: str = Field(default="docx", pattern="^(docx|pdf)$")


@router.post("/generate")
def generate_document(
    data: GenerateRequest,
    current_user: User = Depends(get_current_user),
):
    try:
        if data.format == "pdf":
            path = create_pdf(data.title, data.content, current_user.id)
        else:
            path = create_docx(data.title, data.content, current_user.id)
    except Exception:
        raise HTTPException(
            status_code=500,
            detail="Gagal membuat dokumen. Coba lagi nanti.",
        )

    media_types = {
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "pdf": "application/pdf",
    }
    from app.services.document_title_helper import resolve_document_title
    import re as _re
    smart_title = resolve_document_title(data.title, data.content, prefer_content=True)
    safe_base = _re.sub(r"[^A-Za-z0-9\s_-]+", "", smart_title or "Dokumen_AI").strip()
    safe_base = _re.sub(r"\s+", "_", safe_base)[:64].strip("_") or "Dokumen_AI"
    display_name = f"{safe_base}.{data.format}"
    try:
        path.with_name(f"{path.stem}.name.txt").write_text(display_name, encoding="utf-8")
    except Exception:
        pass
    return {
        "filename": display_name,
        "download_url": f"/api/v1/documents/download/{path.name}",
        "format": data.format,
        "media_type": media_types[data.format],
    }


@router.get("/download/{filename}")
def download_document(
    filename: str,
    current_user: User = Depends(get_current_user),
):
    path = resolve_stored_file(filename, current_user.id)
    if path is None:
        raise HTTPException(status_code=404, detail="Dokumen tidak ditemukan.")

    media_type = (
        "application/pdf"
        if path.suffix == ".pdf"
        else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    )
    name_sidecar = path.with_name(f"{path.stem}.name.txt")
    dl_name = name_sidecar.read_text(encoding="utf-8").strip() if name_sidecar.is_file() else path.name
    return FileResponse(
        str(path),
        media_type=media_type,
        filename=dl_name or path.name,
    )


class ThesisReviewRequest(BaseModel):
    title: str = Field(..., min_length=3, max_length=200)
    draft_text: str = Field(..., min_length=50, max_length=80000)
    thesis_key: str | None = Field(default=None, max_length=120)


@router.post("/thesis-review")
def thesis_revision_review_endpoint(
    data: ThesisReviewRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from app.services.academic_service import run_thesis_revision_review
    from app.services.token_service import (
        cancel_reservation,
        complete_reservation,
        reserve_tokens,
    )

    # Billing sama seperti chat: reservasi dulu, settlement sesuai token
    # aktual provider (termasuk bila jatuh ke model gratis).
    estimated_prompt = (min(len(data.draft_text), 14000) + 1500) // 3
    reservation = reserve_tokens(
        db=db,
        user=current_user,
        estimated_tokens=estimated_prompt + 4096,
        estimated_prompt_tokens=estimated_prompt,
        requested_output_tokens=4096,
        reference=f"thesis-review:{current_user.id}",
        description="Pra-review skripsi AI",
    )
    try:
        res = run_thesis_revision_review(
            user_id=str(current_user.id),
            title=data.title,
            draft_text=data.draft_text,
            thesis_key=data.thesis_key,
        )
    except Exception as exc:
        try:
            cancel_reservation(db, reservation.id)
        except Exception:
            db.rollback()
        raise HTTPException(status_code=500, detail=f"Gagal memproses pra-review skripsi: {exc}")

    actual_pt = int(res.get("prompt_tokens") or 0)
    actual_ct = int(res.get("completion_tokens") or 0)
    if actual_pt + actual_ct <= 0:
        actual_pt = estimated_prompt
        actual_ct = max(1, len(str(res.get("review_notes") or "")) // 4)
    complete_reservation(
        db=db,
        reservation_id=reservation.id,
        actual_tokens=actual_pt + actual_ct,
        prompt_tokens=actual_pt,
        completion_tokens=actual_ct,
        skill="thesis_review",
        model=res.get("model") or res.get("provider"),
    )
    return res


@router.post("/generate-academic")
def generate_academic_document(
    data: GenerateRequest,
    current_user: User = Depends(get_current_user),
):
    from app.services.academic_service import create_academic_docx, create_academic_pdf
    from app.services.document_title_helper import resolve_document_title
    import re as _re

    try:
        path = (
            create_academic_pdf(data.title, data.content, current_user.id)
            if data.format == "pdf"
            else create_academic_docx(data.title, data.content, current_user.id)
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Gagal membuat dokumen akademik: {exc}")

    smart_title = resolve_document_title(data.title, data.content, prefer_content=True)
    safe_base = _re.sub(r"[^A-Za-z0-9\s_-]+", "", smart_title or "Dokumen_Akademik").strip()
    safe_base = _re.sub(r"\s+", "_", safe_base)[:64].strip("_") or "Dokumen_Akademik"
    display_name = f"{safe_base}_Akademik.{data.format}"
    try:
        path.with_name(f"{path.stem}.name.txt").write_text(display_name, encoding="utf-8")
    except Exception:
        pass
    return {
        "filename": display_name,
        "download_url": f"/api/v1/documents/download/{path.name}",
        "format": data.format,
    }
