import csv
from datetime import datetime, timezone
import io
import math

from fastapi import HTTPException, status
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models.ticket import Ticket, TicketCategory, TicketPriority, TicketStatus
from app.models.user import User, UserRole
from app.schemas.ticket import (
    TicketCreate,
    TicketHistoryResponse,
    TicketListResponse,
    TicketResponse,
    TicketUpdate,
)
from app.services.auth_service import get_user_by_id
from app.services.classifier import classify_ticket
from app.services.history_service import list_ticket_history, record_ticket_event
from app.services.sla import calculate_sla


def serialize_ticket(ticket: Ticket) -> TicketResponse:
    """Convert a Ticket ORM instance into TicketResponse with classification and SLA."""
    classification = classify_ticket(ticket.title, ticket.description)
    sla = calculate_sla(ticket)
    return TicketResponse(
        id=ticket.id,
        title=ticket.title,
        description=ticket.description,
        category=ticket.category,
        priority=ticket.priority,
        status=ticket.status,
        created_by=ticket.created_by,
        assigned_to=ticket.assigned_to,
        created_at=ticket.created_at,
        updated_at=ticket.updated_at,
        resolved_at=ticket.resolved_at,
        classification=classification,
        sla=sla,
    )


def _get_ticket_or_404(db: Session, ticket_id: int) -> Ticket:
    ticket = db.scalar(select(Ticket).where(Ticket.id == ticket_id))
    if ticket is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Ticket not found.",
        )
    return ticket


def _can_view_ticket(ticket: Ticket, user: User) -> bool:
    if user.role == UserRole.ADMIN:
        return True
    if user.role == UserRole.CUSTOMER:
        return ticket.created_by == user.id
    if user.role == UserRole.AGENT:
        return ticket.assigned_to == user.id
    return False


def _can_update_ticket(ticket: Ticket, user: User) -> bool:
    if user.role == UserRole.ADMIN:
        return True
    if user.role == UserRole.AGENT:
        return ticket.assigned_to == user.id
    return False


def _apply_status_transition(ticket: Ticket, new_status: TicketStatus, now: datetime) -> None:
    ticket.status = new_status
    if new_status in (TicketStatus.RESOLVED, TicketStatus.CLOSED):
        if ticket.resolved_at is None:
            ticket.resolved_at = now
    else:
        ticket.resolved_at = None


def _build_ticket_filters(
    current_user: User,
    status_filter: TicketStatus | None = None,
    priority_filter: TicketPriority | None = None,
    category_filter: TicketCategory | None = None,
    assigned_to_filter: int | None = None,
    search: str | None = None,
) -> list:
    if assigned_to_filter is not None and current_user.role != UserRole.ADMIN:
        if not (current_user.role == UserRole.AGENT and assigned_to_filter == current_user.id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only administrators can filter tickets by arbitrary assigned agents.",
            )

    filters = []
    if current_user.role == UserRole.CUSTOMER:
        filters.append(Ticket.created_by == current_user.id)
    elif current_user.role == UserRole.AGENT:
        filters.append(Ticket.assigned_to == current_user.id)

    if status_filter is not None:
        filters.append(Ticket.status == status_filter)
    if priority_filter is not None:
        filters.append(Ticket.priority == priority_filter)
    if category_filter is not None:
        filters.append(Ticket.category == category_filter)
    if assigned_to_filter is not None:
        filters.append(Ticket.assigned_to == assigned_to_filter)
    if search:
        pattern = f"%{search.strip()}%"
        filters.append(or_(Ticket.title.ilike(pattern), Ticket.description.ilike(pattern)))

    return filters


def create_ticket(db: Session, payload: TicketCreate, current_user: User) -> TicketResponse:
    """Create a support ticket with automatic rule-based classification and history."""
    classification = classify_ticket(payload.title, payload.description)
    now = datetime.now(timezone.utc)

    ticket = Ticket(
        title=payload.title,
        description=payload.description,
        category=payload.category or classification.category,
        priority=payload.priority or classification.priority,
        status=TicketStatus.OPEN,
        created_by=current_user.id,
        assigned_to=None,
        created_at=now,
        updated_at=now,
        resolved_at=None,
    )
    db.add(ticket)
    db.flush()

    record_ticket_event(
        db=db,
        ticket_id=ticket.id,
        action="created",
        performed_by=current_user.id,
        field_name="status",
        old_value=None,
        new_value=(
            f"Status: {ticket.status.value}, Category: {ticket.category.value}, "
            f"Priority: {ticket.priority.value}"
        ),
        created_at=now,
    )

    db.commit()
    db.refresh(ticket)
    return serialize_ticket(ticket)


def _fetch_matching_tickets(
    db: Session,
    current_user: User,
    status_filter: TicketStatus | None = None,
    priority_filter: TicketPriority | None = None,
    category_filter: TicketCategory | None = None,
    assigned_to_filter: int | None = None,
    search: str | None = None,
    overdue_only: bool = False,
) -> list[Ticket]:
    filters = _build_ticket_filters(
        current_user=current_user,
        status_filter=status_filter,
        priority_filter=priority_filter,
        category_filter=category_filter,
        assigned_to_filter=assigned_to_filter,
        search=search,
    )
    stmt = (
        select(Ticket)
        .where(*filters)
        .order_by(Ticket.created_at.desc(), Ticket.id.desc())
    )
    tickets = list(db.scalars(stmt).all())
    if overdue_only:
        tickets = [ticket for ticket in tickets if calculate_sla(ticket).is_overdue]
    return tickets


def list_tickets(
    db: Session,
    current_user: User,
    page: int = 1,
    page_size: int = 20,
    status_filter: TicketStatus | None = None,
    priority_filter: TicketPriority | None = None,
    category_filter: TicketCategory | None = None,
    assigned_to_filter: int | None = None,
    search: str | None = None,
    overdue_only: bool = False,
) -> TicketListResponse:
    """List tickets scoped by the caller's role with filtering and pagination."""
    matching = _fetch_matching_tickets(
        db=db,
        current_user=current_user,
        status_filter=status_filter,
        priority_filter=priority_filter,
        category_filter=category_filter,
        assigned_to_filter=assigned_to_filter,
        search=search,
        overdue_only=overdue_only,
    )
    total = len(matching)
    offset = (page - 1) * page_size
    page_items = matching[offset : offset + page_size]
    total_pages = math.ceil(total / page_size) if total > 0 else 0

    return TicketListResponse(
        items=[serialize_ticket(ticket) for ticket in page_items],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


def export_tickets_csv(
    db: Session,
    current_user: User,
    status_filter: TicketStatus | None = None,
    priority_filter: TicketPriority | None = None,
    category_filter: TicketCategory | None = None,
    assigned_to_filter: int | None = None,
    search: str | None = None,
    overdue_only: bool = False,
) -> str:
    """Export role-scoped filtered tickets as a CSV string."""
    tickets = _fetch_matching_tickets(
        db=db,
        current_user=current_user,
        status_filter=status_filter,
        priority_filter=priority_filter,
        category_filter=category_filter,
        assigned_to_filter=assigned_to_filter,
        search=search,
        overdue_only=overdue_only,
    )

    buffer = io.StringIO()
    fieldnames = [
        "id",
        "title",
        "description",
        "category",
        "priority",
        "status",
        "created_by",
        "assigned_to",
        "sla_hours",
        "sla_due_at",
        "is_overdue",
        "created_at",
        "updated_at",
        "resolved_at",
    ]
    writer = csv.DictWriter(buffer, fieldnames=fieldnames)
    writer.writeheader()

    for ticket in tickets:
        sla = calculate_sla(ticket)
        writer.writerow(
            {
                "id": ticket.id,
                "title": ticket.title,
                "description": ticket.description,
                "category": ticket.category.value,
                "priority": ticket.priority.value,
                "status": ticket.status.value,
                "created_by": ticket.created_by,
                "assigned_to": ticket.assigned_to if ticket.assigned_to is not None else "",
                "sla_hours": sla.sla_hours,
                "sla_due_at": sla.due_at.isoformat(),
                "is_overdue": sla.is_overdue,
                "created_at": ticket.created_at.isoformat(),
                "updated_at": ticket.updated_at.isoformat(),
                "resolved_at": ticket.resolved_at.isoformat() if ticket.resolved_at else "",
            }
        )

    return buffer.getvalue()


def get_ticket_detail(db: Session, ticket_id: int, current_user: User) -> TicketResponse:
    """Retrieve a single ticket if the user is authorized to view it."""
    ticket = _get_ticket_or_404(db, ticket_id)
    if not _can_view_ticket(ticket, current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to view this ticket.",
        )
    return serialize_ticket(ticket)


def get_ticket_history(
    db: Session,
    ticket_id: int,
    current_user: User,
) -> list[TicketHistoryResponse]:
    """Retrieve audit history for a ticket if the user is authorized to view it."""
    ticket = _get_ticket_or_404(db, ticket_id)
    if not _can_view_ticket(ticket, current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to view this ticket's history.",
        )
    return list_ticket_history(db=db, ticket_id=ticket.id)


def update_ticket(
    db: Session,
    ticket_id: int,
    payload: TicketUpdate,
    current_user: User,
) -> TicketResponse:
    """Update ticket fields and record history entries."""
    ticket = _get_ticket_or_404(db, ticket_id)
    if not _can_update_ticket(ticket, current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to update this ticket.",
        )

    now = datetime.now(timezone.utc)
    if payload.title is not None and payload.title != ticket.title:
        record_ticket_event(
            db, ticket.id, "updated", current_user.id, "title", ticket.title, payload.title, now
        )
        ticket.title = payload.title

    if payload.description is not None and payload.description != ticket.description:
        record_ticket_event(
            db,
            ticket.id,
            "updated",
            current_user.id,
            "description",
            ticket.description,
            payload.description,
            now,
        )
        ticket.description = payload.description

    if payload.category is not None and payload.category != ticket.category:
        record_ticket_event(
            db,
            ticket.id,
            "updated",
            current_user.id,
            "category",
            ticket.category.value,
            payload.category.value,
            now,
        )
        ticket.category = payload.category

    if payload.priority is not None and payload.priority != ticket.priority:
        record_ticket_event(
            db,
            ticket.id,
            "updated",
            current_user.id,
            "priority",
            ticket.priority.value,
            payload.priority.value,
            now,
        )
        ticket.priority = payload.priority

    if payload.status is not None and payload.status != ticket.status:
        old_status = ticket.status.value
        _apply_status_transition(ticket, payload.status, now)
        record_ticket_event(
            db,
            ticket.id,
            "status_changed",
            current_user.id,
            "status",
            old_status,
            payload.status.value,
            now,
        )

    ticket.updated_at = now
    db.commit()
    db.refresh(ticket)
    return serialize_ticket(ticket)


def assign_ticket(
    db: Session,
    ticket_id: int,
    assigned_to: int,
    current_user: User,
) -> TicketResponse:
    """Assign a ticket to an active agent and record the assignment in history."""
    ticket = _get_ticket_or_404(db, ticket_id)
    assignee = get_user_by_id(db, assigned_to)
    if assignee is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Assignee user not found.",
        )
    if not assignee.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot assign ticket to an inactive user.",
        )
    if assignee.role != UserRole.AGENT:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tickets can only be assigned to users with the agent role.",
        )

    now = datetime.now(timezone.utc)
    old_assignee = get_user_by_id(db, ticket.assigned_to) if ticket.assigned_to else None
    old_label = (
        f"{old_assignee.full_name} (#{old_assignee.id})"
        if old_assignee
        else (f"#{ticket.assigned_to}" if ticket.assigned_to else "Unassigned")
    )
    new_label = f"{assignee.full_name} (#{assignee.id})"

    ticket.assigned_to = assignee.id
    ticket.updated_at = now

    record_ticket_event(
        db=db,
        ticket_id=ticket.id,
        action="assigned",
        performed_by=current_user.id,
        field_name="assigned_to",
        old_value=old_label,
        new_value=new_label,
        created_at=now,
    )

    db.commit()
    db.refresh(ticket)
    return serialize_ticket(ticket)


def update_ticket_status(
    db: Session,
    ticket_id: int,
    new_status: TicketStatus,
    current_user: User,
) -> TicketResponse:
    """Update a ticket's status and record the transition in history."""
    ticket = _get_ticket_or_404(db, ticket_id)
    if not _can_update_ticket(ticket, current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to update this ticket's status.",
        )

    now = datetime.now(timezone.utc)
    old_status = ticket.status.value
    _apply_status_transition(ticket, new_status, now)
    ticket.updated_at = now

    if old_status != new_status.value:
        record_ticket_event(
            db=db,
            ticket_id=ticket.id,
            action="status_changed",
            performed_by=current_user.id,
            field_name="status",
            old_value=old_status,
            new_value=new_status.value,
            created_at=now,
        )

    db.commit()
    db.refresh(ticket)
    return serialize_ticket(ticket)


def delete_ticket(db: Session, ticket_id: int) -> None:
    """Delete a ticket (admin-only at route level)."""
    ticket = _get_ticket_or_404(db, ticket_id)
    db.delete(ticket)
    db.commit()
