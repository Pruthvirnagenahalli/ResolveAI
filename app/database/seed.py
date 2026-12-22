import argparse
from dataclasses import dataclass
from getpass import getpass
import os
from pathlib import Path
import sys

from dotenv import load_dotenv
from pydantic import EmailStr, TypeAdapter
from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.database.connection import SessionLocal
from app.database.init_db import init_db
from app.models.user import User, UserRole
from app.services.auth_service import get_user_by_email

BASE_DIR = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class SeedAccountSpec:
    """Specification for a seeded ResolveAI account."""

    full_name: str
    email: str
    password: str
    role: UserRole


@dataclass(frozen=True)
class SeededAccountResult:
    """Detached-safe summary of a seeded or existing account."""

    id: int
    email: str
    role: UserRole
    created: bool

    @property
    def status(self) -> str:
        return "created" if self.created else "already exists (skipped)"


def seed_account(db: Session, spec: SeedAccountSpec) -> SeededAccountResult:
    """Idempotently create a user account and return a detached-safe summary.

    Returns SeededAccountResult with created=False if the email already existed.
    Raises ValueError if the password is too short or the existing user has a different role.
    """
    normalized_email = spec.email.strip().lower()
    if not normalized_email:
        raise ValueError(f"Email is required for {spec.role.value} seed account.")
    normalized_email = str(TypeAdapter(EmailStr).validate_python(normalized_email)).lower()

    existing = get_user_by_email(db, normalized_email)
    if existing is not None:
        if existing.role != spec.role:
            raise ValueError(
                f"User '{normalized_email}' already exists with role '{existing.role.value}', "
                f"expected '{spec.role.value}'."
            )
        return SeededAccountResult(
            id=existing.id,
            email=existing.email,
            role=existing.role,
            created=False,
        )

    if len(spec.password) < 8:
        raise ValueError(
            f"Password for {spec.role.value} seed account must be at least 8 characters."
        )

    user = User(
        full_name=spec.full_name.strip() or spec.role.value.title(),
        email=normalized_email,
        hashed_password=hash_password(spec.password),
        role=spec.role,
        is_active=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return SeededAccountResult(
        id=user.id,
        email=user.email,
        role=user.role,
        created=True,
    )


def seed_default_accounts(
    db: Session,
    admin_spec: SeedAccountSpec,
    agent_spec: SeedAccountSpec,
) -> dict[str, SeededAccountResult]:
    """Seed one admin and one support agent account safely."""
    if admin_spec.email.strip().lower() == agent_spec.email.strip().lower():
        raise ValueError("Admin and support agent seed accounts must use distinct email addresses.")

    admin_result = seed_account(db, admin_spec)
    agent_result = seed_account(db, agent_spec)
    return {
        "admin": admin_result,
        "agent": agent_result,
    }


def _resolve_password(env_var: str, cli_value: str | None, label: str) -> str:
    if cli_value:
        return cli_value
    env_value = os.getenv(env_var)
    if env_value:
        return env_value
    if sys.stdin.isatty():
        return getpass(f"Enter password for {label} (min 8 chars): ")
    raise ValueError(
        f"Missing {env_var}. Set {env_var} in .env/environment or run interactively."
    )


def main(argv: list[str] | None = None) -> int:
    load_dotenv(BASE_DIR / ".env")

    parser = argparse.ArgumentParser(
        description="Safely seed one Admin and one Support Agent account into PostgreSQL."
    )
    parser.add_argument(
        "--admin-email",
        default=os.getenv("SEED_ADMIN_EMAIL", "admin@resolveai.com"),
    )
    parser.add_argument(
        "--admin-name",
        default=os.getenv("SEED_ADMIN_NAME", "ResolveAI Admin"),
    )
    parser.add_argument("--admin-password", default=None)
    parser.add_argument(
        "--agent-email",
        default=os.getenv("SEED_AGENT_EMAIL", "agent@resolveai.com"),
    )
    parser.add_argument(
        "--agent-name",
        default=os.getenv("SEED_AGENT_NAME", "ResolveAI Support Agent"),
    )
    parser.add_argument("--agent-password", default=None)
    args = parser.parse_args(argv)

    try:
        admin_password = _resolve_password(
            "SEED_ADMIN_PASSWORD", args.admin_password, f"admin ({args.admin_email})"
        )
        agent_password = _resolve_password(
            "SEED_AGENT_PASSWORD", args.agent_password, f"agent ({args.agent_email})"
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    init_db()
    db = SessionLocal()
    try:
        results = seed_default_accounts(
            db,
            admin_spec=SeedAccountSpec(
                full_name=args.admin_name,
                email=args.admin_email,
                password=admin_password,
                role=UserRole.ADMIN,
            ),
            agent_spec=SeedAccountSpec(
                full_name=args.agent_name,
                email=args.agent_email,
                password=agent_password,
                role=UserRole.AGENT,
            ),
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()

    for key, summary in results.items():
        print(f"{key}: {summary.email} [id={summary.id}, role={summary.role.value}] -> {summary.status}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
