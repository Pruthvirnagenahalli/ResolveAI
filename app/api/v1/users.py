from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dependencies import require_roles
from app.database.connection import get_db
from app.models.user import User, UserRole
from app.schemas.user import AdminUserCreate, UserResponse
from app.services.auth_service import create_user_by_admin

router = APIRouter(prefix="/api/v1/users", tags=["Users"])


@router.get("/", response_model=list[UserResponse])
def list_users(
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> list[User]:
    """List all users without exposing password hashes (admin only)."""
    stmt = select(User).order_by(User.id.asc())
    return list(db.scalars(stmt).all())


@router.post("/", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
def create_staff_or_user_account(
    payload: AdminUserCreate,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> User:
    """Securely create an admin, agent, or customer account (admin only)."""
    return create_user_by_admin(db=db, payload=payload)


@router.get("/agents", response_model=list[UserResponse])
def list_active_agents(
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> list[User]:
    """List active support agents for ticket assignment (admin only)."""
    stmt = (
        select(User)
        .where(User.role == UserRole.AGENT, User.is_active.is_(True))
        .order_by(User.full_name.asc(), User.id.asc())
    )
    return list(db.scalars(stmt).all())
