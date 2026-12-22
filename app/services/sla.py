from datetime import datetime, timedelta, timezone

from app.models.ticket import Ticket, TicketPriority, TicketStatus
from app.schemas.ticket import SLAStatus

SLA_HOURS_BY_PRIORITY: dict[TicketPriority, int] = {
    TicketPriority.CRITICAL: 1,
    TicketPriority.HIGH: 4,
    TicketPriority.MEDIUM: 24,
    TicketPriority.LOW: 72,
}


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_duration(total_seconds: int) -> str:
    seconds = abs(total_seconds)
    days, remainder = divmod(seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, _ = divmod(remainder, 60)

    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes or not parts:
        parts.append(f"{minutes}m")
    return " ".join(parts)


def calculate_sla(ticket: Ticket, now: datetime | None = None) -> SLAStatus:
    """Compute SLA deadline, remaining time, and overdue status for a ticket."""
    current_time = _ensure_utc(now or datetime.now(timezone.utc))
    created_at = _ensure_utc(ticket.created_at)
    sla_hours = SLA_HOURS_BY_PRIORITY[ticket.priority]
    due_at = created_at + timedelta(hours=sla_hours)

    is_closed = ticket.status in (TicketStatus.RESOLVED, TicketStatus.CLOSED)
    if is_closed:
        settled_at = _ensure_utc(ticket.resolved_at or ticket.updated_at or current_time)
        sla_breached = settled_at > due_at
        remaining_seconds = 0
        is_overdue = False
        remaining_human = "Closed (SLA breached)" if sla_breached else "Met within SLA"
    else:
        delta_seconds = int((due_at - current_time).total_seconds())
        sla_breached = delta_seconds < 0
        is_overdue = delta_seconds < 0
        remaining_seconds = max(0, delta_seconds)
        if is_overdue:
            remaining_human = f"Overdue by {_format_duration(delta_seconds)}"
        else:
            remaining_human = f"{_format_duration(delta_seconds)} remaining"

    return SLAStatus(
        sla_hours=sla_hours,
        due_at=due_at,
        remaining_seconds=remaining_seconds,
        remaining_human=remaining_human,
        is_overdue=is_overdue,
        sla_breached=sla_breached,
    )
