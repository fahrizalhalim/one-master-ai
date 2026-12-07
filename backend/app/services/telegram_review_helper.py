from sqlalchemy.orm import Session
from app.models.conversation import Message
from app.models.telegram_central_update import TelegramCentralUpdate
from app.models.token_reservation import TokenReservation
from app.models.token_reservation_result import TokenReservationResult


def mark_reservation_updates_cancelled(db: Session, reservation_id: str) -> None:
    db.query(TelegramCentralUpdate).filter(
        TelegramCentralUpdate.reservation_id == reservation_id,
        TelegramCentralUpdate.status.in_(["needs_review", "reply_pending", "processing"]),
    ).update({"status": "failed", "error_code": "reservation_cancelled_by_admin"}, synchronize_session=False)
    db.commit()


def enrich_review_rows(db: Session, rows: list) -> list[dict]:
    res_ids = [i.reservation_id for i, _, _ in rows if i.reservation_id]
    res_map = {r.id: r for r in db.query(TokenReservation).filter(TokenReservation.id.in_(res_ids)).all()} if res_ids else {}
    rr_map = {r.reservation_id: r for r in db.query(TokenReservationResult).filter(TokenReservationResult.reservation_id.in_(res_ids)).all()} if res_ids else {}
    m_ids = {i.assistant_message_id for i, _, _ in rows if i.assistant_message_id} | {r.assistant_message_id for r in rr_map.values() if r.assistant_message_id}
    m_map = {m.id: m for m in db.query(Message).filter(Message.id.in_(list(m_ids))).all()} if m_ids else {}
    out = []
    for i, email, full_name in rows:
        res, rr = res_map.get(i.reservation_id), rr_map.get(i.reservation_id)
        amsg = m_map.get(i.assistant_message_id or (rr.assistant_message_id if rr else None))
        reply_prev = rr.response_content[:500] if rr and rr.response_content else (amsg.content[:500] if amsg and amsg.content else (i.document_content[:500] if i.document_content else None))
        umsg = db.query(Message).filter(Message.conversation_id == amsg.conversation_id, Message.role == "user", Message.created_at <= amsg.created_at).order_by(Message.created_at.desc()).first() if amsg else None
        out.append({
            "update_id": i.update_id,
            "user_id": i.user_id,
            "email": email,
            "full_name": full_name,
            "telegram_user_id": i.telegram_user_id,
            "status": i.status,
            "error_code": i.error_code,
            "reservation_id": i.reservation_id,
            "reservation_status": res.status if res else None,
            "reserved_topup": int(res.reserved_topup or 0) if res else None,
            "reserved_daily": int(res.reserved_daily or 0) if res else None,
            "document_title": i.document_title,
            "document_format": i.document_format,
            "user_prompt_preview": umsg.content[:400] if umsg and umsg.content else None,
            "saved_reply_preview": reply_prev,
            "created_at": i.created_at.isoformat() if i.created_at else None,
            "updated_at": i.updated_at.isoformat() if i.updated_at else None,
        })
    return out
