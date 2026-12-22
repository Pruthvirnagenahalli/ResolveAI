from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user, require_roles
from app.database.connection import get_db
from app.models.ticket import TicketCategory, TicketPriority, TicketStatus
from app.models.user import User, UserRole
from app.schemas.ticket import (
    TicketAssign,
    TicketCreate,
    TicketHistoryResponse,
    TicketListResponse,
    TicketResponse,
    TicketStatusUpdate,
    TicketUpdate,
)
from app.services.ticket_service import (
    assign_ticket,
    create_ticket,
    delete_ticket,
    export_tickets_csv,
    get_ticket_detail,
    get_ticket_history,
    list_tickets,
    update_ticket,
    update_ticket_status,
)

router = APIRouter(prefix="/api/v1/tickets", tags=["Tickets"])


@router.post("/", response_model=TicketResponse, status_code=status.HTTP_201_CREATED)
def create_support_ticket(
    payload: TicketCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TicketResponse:
    """Create a support ticket with automatic rule-based classification."""
    return create_ticket(db=db, payload=payload, current_user=current_user)


@router.get("/", response_model=TicketListResponse)
def list_support_tickets(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    ticket_status: TicketStatus | None = Query(default=None, alias="status"),
    priority: TicketPriority | None = Query(default=None),
    category: TicketCategory | None = Query(default=None),
    assigned_to: int | None = Query(default=None, ge=1),
    search: str | None = Query(default=None, min_length=1, max_length=100),
    overdue_only: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TicketListResponse:
    """List tickets scoped to the current user's role with pagination and filtering."""
    return list_tickets(
        db=db,
        current_user=current_user,
        page=page,
        page_size=page_size,
        status_filter=ticket_status,
        priority_filter=priority,
        category_filter=category,
        assigned_to_filter=assigned_to,
        search=search,
        overdue_only=overdue_only,
    )


@router.get("/export")
def export_support_tickets(
    ticket_status: TicketStatus | None = Query(default=None, alias="status"),
    priority: TicketPriority | None = Query(default=None),
    category: TicketCategory | None = Query(default=None),
    assigned_to: int | None = Query(default=None, ge=1),
    search: str | None = Query(default=None, min_length=1, max_length=100),
    overdue_only: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    """Export role-scoped filtered tickets as CSV."""
    csv_content = export_tickets_csv(
        db=db,
        current_user=current_user,
        status_filter=ticket_status,
        priority_filter=priority,
        category_filter=category,
        assigned_to_filter=assigned_to,
        search=search,
        overdue_only=overdue_only,
    )
    return Response(
        content=csv_content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="resolveai_tickets.csv"'},
    )


@router.get("/{ticket_id}", response_model=TicketResponse)
def get_support_ticket(
    ticket_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TicketResponse:
    """Get details for a single support ticket."""
    return get_ticket_detail(db=db, ticket_id=ticket_id, current_user=current_user)


@router.get("/{ticket_id}/history", response_model=list[TicketHistoryResponse])
def get_support_ticket_history(
    ticket_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[TicketHistoryResponse]:
    """Get audit history entries for a support ticket."""
    return get_ticket_history(db=db, ticket_id=ticket_id, current_user=current_user)


@router.patch("/{ticket_id}", response_model=TicketResponse)
def update_support_ticket(
    ticket_id: int,
    payload: TicketUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TicketResponse:
    """Update a support ticket (admin or assigned agent)."""
    return update_ticket(
        db=db,
        ticket_id=ticket_id,
        payload=payload,
        current_user=current_user,
    )


@router.patch("/{ticket_id}/assign", response_model=TicketResponse)
def assign_support_ticket(
    ticket_id: int,
    payload: TicketAssign,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
) -> TicketResponse:
    """Assign a support ticket to an active agent (admin only)."""
    return assign_ticket(
        db=db,
        ticket_id=ticket_id,
        assigned_to=payload.assigned_to,
        current_user=current_user,
    )


@router.patch("/{ticket_id}/status", response_model=TicketResponse)
def update_support_ticket_status(
    ticket_id: int,
    payload: TicketStatusUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> TicketResponse:
    """Update the status of a support ticket (admin or assigned agent)."""
    return update_ticket_status(
        db=db,
        ticket_id=ticket_id,
        new_status=payload.status,
        current_user=current_user,
    )


@router.delete("/{ticket_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_support_ticket(
    ticket_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> Response:
    """Delete a support ticket (admin only)."""
    delete_ticket(db=db, ticket_id=ticket_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
