"""Endpoint riwayat percakapan: daftar, detail, hapus."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.models.conversation import Conversation, Message
from app.models.database import get_db
from app.models.user import User
from app.services.doc_reference_markers import strip_doc_ref_markers

router = APIRouter(prefix="/api/v1/conversations", tags=["conversations"])


class ConversationItem(BaseModel):
    id: str
    title: str
    created_at: str
    updated_at: str

    class Config:
        from_attributes = True


class MessageItem(BaseModel):
    id: str
    role: str
    skill: str
    content: str
    created_at: str

    class Config:
        from_attributes = True


class ConversationDetail(ConversationItem):
    messages: list[MessageItem] = []


@router.get("", response_model=list[ConversationItem])
def list_conversations(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    convs = (
        db.query(Conversation)
        .filter(Conversation.user_id == current_user.id)
        .order_by(Conversation.updated_at.desc())
        .limit(100)
        .all()
    )
    return [
        ConversationItem(
            id=c.id,
            title=c.title,
            created_at=c.created_at.isoformat(),
            updated_at=c.updated_at.isoformat(),
        )
        for c in convs
    ]


@router.get("/{conversation_id}", response_model=ConversationDetail)
def get_conversation(
    conversation_id: str,
    after: str | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from datetime import datetime

    conv = db.get(Conversation, conversation_id)
    if conv is None or conv.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Percakapan tidak ditemukan.")

    q = db.query(Message).filter(Message.conversation_id == conv.id)
    if after:
        try:
            after_dt = datetime.fromisoformat(after.replace("Z", "+00:00")).replace(tzinfo=None)
            q = q.filter(Message.created_at > after_dt)
        except ValueError:
            pass

    msgs = q.order_by(Message.created_at.asc()).all()

    return ConversationDetail(
        id=conv.id,
        title=conv.title,
        created_at=conv.created_at.isoformat(),
        updated_at=conv.updated_at.isoformat(),
        messages=[
            MessageItem(
                id=m.id,
                role=m.role,
                skill=m.skill,
                content=strip_doc_ref_markers(m.content or ""),
                created_at=m.created_at.isoformat(),
            )
            for m in msgs
        ],
    )


@router.delete("/{conversation_id}")
def delete_conversation(
    conversation_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    conv = db.get(Conversation, conversation_id)
    if conv is None or conv.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Percakapan tidak ditemukan.")

    db.query(Message).filter(
        Message.conversation_id == conv.id
    ).delete()
    db.delete(conv)
    db.commit()
    return {"detail": "Percakapan dihapus."}


class SyncSettingsRequest(BaseModel):
    auto_sync_enabled: bool


@router.get("/sync/status")
def get_conversation_sync_status(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Status sinkronisasi sesi percakapan aktif antara Web App dan Bot Telegram."""
    from app.services.multimodal_sync_service import get_telegram_sync_status
    return get_telegram_sync_status(db, str(current_user.id))


@router.put("/sync/settings")
def update_conversation_sync_settings(
    payload: SyncSettingsRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    from app.services.multimodal_sync_service import (
        get_telegram_sync_status,
        set_auto_sync_enabled,
    )
    set_auto_sync_enabled(str(current_user.id), payload.auto_sync_enabled)
    return get_telegram_sync_status(db, str(current_user.id))


@router.post("/{conversation_id}/sync-telegram")
def sync_conversation_to_telegram(
    conversation_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Jadikan percakapan Web ini sebagai sesi aktif yang dilanjutkan di Bot Telegram."""
    from app.services.multimodal_sync_service import (
        get_telegram_sync_status,
        sync_telegram_link_conversation,
    )
    conv = db.get(Conversation, conversation_id)
    if conv is None or conv.user_id != current_user.id:
        raise HTTPException(status_code=404, detail="Percakapan tidak ditemukan.")
    ok = sync_telegram_link_conversation(db, str(current_user.id), conv.id, force=True)
    if not ok:
        raise HTTPException(status_code=400, detail="Akun Telegram belum tertaut atau belum aktif.")
    return {"ok": True, "synced_conversation_id": conv.id, **get_telegram_sync_status(db, str(current_user.id))}
