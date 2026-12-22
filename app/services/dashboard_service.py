from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.ticket import Ticket, TicketCategory, TicketPriority, TicketStatus
from app.models.user import User, UserRole
from app.schemas.ticket import DashboardStatsResponse
from app.services.sla import calculate_sla


def get_dashboard_stats(db: Session, current_user: User) -> DashboardStatsResponse:
    """Compute role-scoped ticket counts, SLA overdue totals, and breakdowns."""
    filters = []
    if current_user.role == UserRole.CUSTOMER:
        filters.append(Ticket.created_by == current_user.id)
    elif current_user.role == UserRole.AGENT:
        filters.append(Ticket.assigned_to == current_user.id)

    tickets = list(db.scalars(select(Ticket).where(*filters)).all())

    by_priority = {priority.value: 0 for priority in TicketPriority}
    by_category = {category.value: 0 for category in TicketCategory}
    status_counts = {status.value: 0 for status in TicketStatus}
    overdue_count = 0

    for ticket in tickets:
        status_counts[ticket.status.value] += 1
        by_priority[ticket.priority.value] += 1
        by_category[ticket.category.value] += 1
        if calculate_sla(ticket).is_overdue:
            overdue_count += 1

    return DashboardStatsResponse(
        total_tickets=len(tickets),
        open_tickets=status_counts[TicketStatus.OPEN.value],
        in_progress_tickets=status_counts[TicketStatus.IN_PROGRESS.value],
        pending_tickets=status_counts[TicketStatus.PENDING.value],
        resolved_tickets=status_counts[TicketStatus.RESOLVED.value],
        closed_tickets=status_counts[TicketStatus.CLOSED.value],
        overdue_tickets=overdue_count,
        by_priority=by_priority,
        by_category=by_category,
    )
