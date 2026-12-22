from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import create_access_token, hash_password, verify_password
from app.models.user import User, UserRole
from app.schemas.auth import TokenResponse
from app.schemas.user import AdminUserCreate, UserRegister


def get_user_by_email(db: Session, email: str) -> User | None:
    """Fetch a user by normalized email address."""
    normalized_email = email.strip().lower()
    return db.scalar(select(User).where(User.email == normalized_email))


def get_user_by_id(db: Session, user_id: int) -> User | None:
    """Fetch a user by primary key ID."""
    return db.scalar(select(User).where(User.id == user_id))


def create_user_account(
    db: Session,
    full_name: str,
    email: str,
    password: str,
    role: UserRole,
    is_active: bool = True,
) -> User:
    """Create a user account with an explicit role, rejecting duplicate emails."""
    normalized_email = email.strip().lower()
    existing_user = get_user_by_email(db, normalized_email)
    if existing_user is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email is already registered.",
        )

    user = User(
        full_name=full_name.strip(),
        email=normalized_email,
        hashed_password=hash_password(password),
        role=role,
        is_active=is_active,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email is already registered.",
        ) from None
    db.refresh(user)
    return user


def register_user(db: Session, payload: UserRegister) -> User:
    """Register a new public customer account (always defaults to customer role)."""
    return create_user_account(
        db=db,
        full_name=payload.full_name,
        email=payload.email,
        password=payload.password,
        role=UserRole.CUSTOMER,
        is_active=True,
    )


def create_user_by_admin(db: Session, payload: AdminUserCreate) -> User:
    """Create a user with a specified role on behalf of an administrator."""
    return create_user_account(
        db=db,
        full_name=payload.full_name,
        email=payload.email,
        password=payload.password,
        role=payload.role,
        is_active=payload.is_active,
    )


def authenticate_user(db: Session, email: str, password: str) -> User:
    """Verify user credentials and active status, returning the User."""
    user = get_user_by_email(db, email)
    if user is None or not verify_password(password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is inactive.",
        )

    return user


def create_user_token(user: User) -> TokenResponse:
    """Issue a signed JWT bearer token for an authenticated user."""
    token = create_access_token(subject=user.id, role=user.role.value)
    return TokenResponse(access_token=token, token_type="bearer")
