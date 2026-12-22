from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.ticket import TicketCategory, TicketPriority, TicketStatus


def _clean_required_text(value: str, field_label: str, min_length: int) -> str:
    cleaned = value.strip()
    if len(cleaned) < min_length:
        raise ValueError(f"{field_label} must be at least {min_length} non-whitespace characters.")
    return cleaned


class ClassificationResult(BaseModel):
    """Explainable rule-based classification output for a support ticket."""

    category: TicketCategory
    priority: TicketPriority
    matched_keywords: list[str]
    explanation: str
    suggested_resolution: str | None = None


class SLAStatus(BaseModel):
    """SLA target and remaining/overdue status for a ticket."""

    sla_hours: int
    due_at: datetime
    remaining_seconds: int
    remaining_human: str
    is_overdue: bool
    sla_breached: bool


class TicketCreate(BaseModel):
    """Request schema for creating a support ticket."""

    title: str = Field(..., min_length=3, max_length=255)
    description: str = Field(..., min_length=5, max_length=5000)
    category: TicketCategory | None = None
    priority: TicketPriority | None = None

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        return _clean_required_text(value, "Title", 3)

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str) -> str:
        return _clean_required_text(value, "Description", 5)


class TicketUpdate(BaseModel):
    """Request schema for updating an existing support ticket."""

    title: str | None = Field(default=None, min_length=3, max_length=255)
    description: str | None = Field(default=None, min_length=5, max_length=5000)
    category: TicketCategory | None = None
    priority: TicketPriority | None = None
    status: TicketStatus | None = None

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _clean_required_text(value, "Title", 3)

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _clean_required_text(value, "Description", 5)

    @model_validator(mode="after")
    def ensure_at_least_one_field(self) -> "TicketUpdate":
        if all(
            getattr(self, field) is None
            for field in ("title", "description", "category", "priority", "status")
        ):
            raise ValueError("At least one field must be provided for update.")
        return self


class TicketAssign(BaseModel):
    """Request schema for assigning a ticket to an agent."""

    assigned_to: int = Field(..., ge=1)


class TicketStatusUpdate(BaseModel):
    """Request schema for updating only a ticket's status."""

    status: TicketStatus


class TicketResponse(BaseModel):
    """Response schema for a support ticket with classification and SLA details."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    description: str
    category: TicketCategory
    priority: TicketPriority
    status: TicketStatus
    created_by: int
    assigned_to: int | None
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None
    classification: ClassificationResult
    sla: SLAStatus


class TicketListResponse(BaseModel):
    """Paginated response schema for listing support tickets."""

    items: list[TicketResponse]
    total: int
    page: int
    page_size: int
    total_pages: int


class TicketHistoryResponse(BaseModel):
    """Audit trail entry response for a support ticket."""

    id: int
    ticket_id: int
    action: str
    field_name: str | None = None
    old_value: str | None = None
    new_value: str | None = None
    performed_by: int
    performed_by_name: str | None = None
    performed_by_email: str | None = None
    created_at: datetime


class DashboardStatsResponse(BaseModel):
    """Aggregated ticket statistics scoped by caller role."""

    total_tickets: int
    open_tickets: int
    in_progress_tickets: int
    pending_tickets: int
    resolved_tickets: int
    closed_tickets: int
    overdue_tickets: int
    by_priority: dict[str, int]
    by_category: dict[str, int]
