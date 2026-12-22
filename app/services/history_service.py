from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.ticket_history import TicketHistory
from app.models.user import User
from app.schemas.ticket import TicketHistoryResponse
from app.services.auth_service import get_user_by_id


def _truncate_value(value: str | None, max_len: int = 500) -> str | None:
    if value is None:
        return None
    if len(value) <= max_len:
        return value
    return f"{value[: max_len - 3]}..."


def record_ticket_event(
    db: Session,
    ticket_id: int,
    action: str,
    performed_by: int,
    field_name: str | None = None,
    old_value: str | None = None,
    new_value: str | None = None,
    created_at: datetime | None = None,
) -> TicketHistory:
    """Add a TicketHistory audit entry to the current database session."""
    entry = TicketHistory(
        ticket_id=ticket_id,
        action=action,
        field_name=field_name,
        old_value=_truncate_value(old_value),
        new_value=_truncate_value(new_value),
        performed_by=performed_by,
        created_at=created_at or datetime.now(timezone.utc),
    )
    db.add(entry)
    return entry


def list_ticket_history(db: Session, ticket_id: int) -> list[TicketHistoryResponse]:
    """Return chronological history entries for a ticket with actor details."""
    stmt = (
        select(TicketHistory)
        .where(TicketHistory.ticket_id == ticket_id)
        .order_by(TicketHistory.created_at.asc(), TicketHistory.id.asc())
    )
    entries = list(db.scalars(stmt).all())

    actor_cache: dict[int, User | None] = {}
    responses: list[TicketHistoryResponse] = []

    for entry in entries:
        if entry.performed_by not in actor_cache:
            actor_cache[entry.performed_by] = entry.actor or get_user_by_id(db, entry.performed_by)
        actor = actor_cache[entry.performed_by]
        responses.append(
            TicketHistoryResponse(
                id=entry.id,
                ticket_id=entry.ticket_id,
                action=entry.action,
                field_name=entry.field_name,
                old_value=entry.old_value,
                new_value=entry.new_value,
                performed_by=entry.performed_by,
                performed_by_name=actor.full_name if actor else None,
                performed_by_email=actor.email if actor else None,
                created_at=entry.created_at,
            )
        )

    return responses
