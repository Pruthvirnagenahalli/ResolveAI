import asyncio
from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import patch

from fastapi import Depends
from sqlalchemy.sql.elements import BinaryExpression

from app.api.dependencies import require_roles
from app.core.security import create_access_token, verify_password
from app.database.connection import get_db
from app.database.init_db import init_db
from app.main import app
from app.models.user import User, UserRole


class InMemoryUserSession:
    """Minimal in-memory SQLAlchemy-like session for User ORM tests (no SQLite)."""

    def __init__(self) -> None:
        self.users_by_id: dict[int, User] = {}
        self.next_id = 1
        self.pending: list[User] = []

    def scalar(self, statement):
        whereclause = getattr(statement, "whereclause", None)
        if isinstance(whereclause, BinaryExpression):
            column_name = whereclause.left.key
            target_value = whereclause.right.value
            for user in self.users_by_id.values():
                if getattr(user, column_name) == target_value:
                    return user
        return None

    def add(self, instance: User) -> None:
        self.pending.append(instance)

    def commit(self) -> None:
        for instance in self.pending:
            if instance.id is None:
                instance.id = self.next_id
                self.next_id += 1
            if instance.created_at is None:
                instance.created_at = datetime.now(timezone.utc)
            if instance.is_active is None:
                instance.is_active = True
            if instance.role is None:
                instance.role = UserRole.CUSTOMER
            self.users_by_id[instance.id] = instance
        self.pending.clear()

    def rollback(self) -> None:
        self.pending.clear()

    def refresh(self, instance: User) -> None:
        return None

    def close(self) -> None:
        return None


def _asgi_request(
    method: str,
    path: str,
    json_body: dict | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], dict]:
    """Invoke the FastAPI ASGI app with a synthetic HTTP request."""
    status_code = 0
    response_headers: dict[str, str] = {}
    body_chunks: list[bytes] = []

    raw_request_headers: list[tuple[bytes, bytes]] = []
    request_body = b""
    if json_body is not None:
        request_body = json.dumps(json_body).encode("utf-8")
        raw_request_headers.append((b"content-type", b"application/json"))
        raw_request_headers.append((b"content-length", str(len(request_body)).encode("ascii")))

    for key, value in (headers or {}).items():
        raw_request_headers.append((key.lower().encode("latin-1"), value.encode("latin-1")))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": raw_request_headers,
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }

    sent_request = False

    async def receive() -> dict:
        nonlocal sent_request
        if not sent_request:
            sent_request = True
            return {"type": "http.request", "body": request_body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        nonlocal status_code, response_headers
        if message["type"] == "http.response.start":
            status_code = message["status"]
            response_headers = {
                k.decode("latin-1").lower(): v.decode("latin-1")
                for k, v in message.get("headers", [])
            }
        elif message["type"] == "http.response.body":
            body_chunks.append(message.get("body", b""))

    asyncio.run(app(scope, receive, send))
    raw_body = b"".join(body_chunks).decode("utf-8")
    return status_code, response_headers, json.loads(raw_body) if raw_body else {}


@app.get("/api/v1/auth/_test-admin-only")
def _admin_only_probe(current_user: User = Depends(require_roles(UserRole.ADMIN))) -> dict:
    return {"id": current_user.id, "role": current_user.role.value}


class AuthenticationTests(unittest.TestCase):
    """Tests for user registration, login, JWT protection, and schema creation."""

    def setUp(self) -> None:
        self.db = InMemoryUserSession()

        def override_get_db():
            try:
                yield self.db
            finally:
                self.db.close()

        app.dependency_overrides[get_db] = override_get_db

    def tearDown(self) -> None:
        app.dependency_overrides.clear()

    def test_register_creates_customer_with_argon2_hash_and_hides_password(self) -> None:
        status_code, _, payload = _asgi_request(
            "POST",
            "/api/v1/auth/register",
            json_body={
                "full_name": "Jane Doe",
                "email": "Jane.Doe@Example.com",
                "password": "StrongPassword123!",
                "role": "admin",
            },
        )

        self.assertEqual(status_code, 201)
        self.assertEqual(payload["email"], "jane.doe@example.com")
        self.assertEqual(payload["full_name"], "Jane Doe")
        self.assertEqual(payload["role"], "customer")
        self.assertTrue(payload["is_active"])
        self.assertIn("id", payload)
        self.assertIn("created_at", payload)
        self.assertNotIn("password", payload)
        self.assertNotIn("hashed_password", payload)

        stored_user = self.db.users_by_id[payload["id"]]
        self.assertEqual(stored_user.role, UserRole.CUSTOMER)
        self.assertTrue(stored_user.hashed_password.startswith("$argon2"))
        self.assertTrue(verify_password("StrongPassword123!", stored_user.hashed_password))

    def test_register_duplicate_email_returns_409(self) -> None:
        first_status, _, _ = _asgi_request(
            "POST",
            "/api/v1/auth/register",
            json_body={
                "full_name": "Alice",
                "email": "alice@example.com",
                "password": "StrongPassword123!",
            },
        )
        self.assertEqual(first_status, 201)

        second_status, _, payload = _asgi_request(
            "POST",
            "/api/v1/auth/register",
            json_body={
                "full_name": "Alice Duplicate",
                "email": "ALICE@example.com",
                "password": "AnotherPassword123!",
            },
        )
        self.assertEqual(second_status, 409)
        self.assertEqual(payload["detail"], "Email is already registered.")

    def test_login_returns_jwt_and_me_returns_profile(self) -> None:
        _asgi_request(
            "POST",
            "/api/v1/auth/register",
            json_body={
                "full_name": "Bob Smith",
                "email": "bob@example.com",
                "password": "BobPassword123!",
            },
        )

        login_status, _, login_payload = _asgi_request(
            "POST",
            "/api/v1/auth/login",
            json_body={"email": "bob@example.com", "password": "BobPassword123!"},
        )
        self.assertEqual(login_status, 200)
        self.assertEqual(login_payload["token_type"], "bearer")
        self.assertTrue(login_payload["access_token"])

        me_status, _, me_payload = _asgi_request(
            "GET",
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {login_payload['access_token']}"},
        )
        self.assertEqual(me_status, 200)
        self.assertEqual(me_payload["email"], "bob@example.com")
        self.assertEqual(me_payload["role"], "customer")
        self.assertNotIn("hashed_password", me_payload)

    def test_login_invalid_credentials_returns_401(self) -> None:
        _asgi_request(
            "POST",
            "/api/v1/auth/register",
            json_body={
                "full_name": "Charlie",
                "email": "charlie@example.com",
                "password": "CorrectPassword123!",
            },
        )

        wrong_pw_status, _, _ = _asgi_request(
            "POST",
            "/api/v1/auth/login",
            json_body={"email": "charlie@example.com", "password": "WrongPassword!"},
        )
        self.assertEqual(wrong_pw_status, 401)

        unknown_email_status, _, _ = _asgi_request(
            "POST",
            "/api/v1/auth/login",
            json_body={"email": "nobody@example.com", "password": "WrongPassword!"},
        )
        self.assertEqual(unknown_email_status, 401)

    def test_protected_route_requires_valid_active_token_and_role(self) -> None:
        no_token_status, _, _ = _asgi_request("GET", "/api/v1/auth/me")
        self.assertEqual(no_token_status, 401)

        bad_token_status, _, _ = _asgi_request(
            "GET",
            "/api/v1/auth/me",
            headers={"Authorization": "Bearer not.a.valid.jwt"},
        )
        self.assertEqual(bad_token_status, 401)

        expired_token = create_access_token(
            subject=1,
            role="customer",
            expires_delta=timedelta(minutes=-5),
        )
        expired_status, _, _ = _asgi_request(
            "GET",
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {expired_token}"},
        )
        self.assertEqual(expired_status, 401)

        # Register customer and verify role restriction rejects customer on admin route
        reg_status, _, reg_payload = _asgi_request(
            "POST",
            "/api/v1/auth/register",
            json_body={
                "full_name": "Customer User",
                "email": "cust@example.com",
                "password": "CustomerPassword123!",
            },
        )
        self.assertEqual(reg_status, 201)
        _, _, login_payload = _asgi_request(
            "POST",
            "/api/v1/auth/login",
            json_body={"email": "cust@example.com", "password": "CustomerPassword123!"},
        )
        forbidden_status, _, _ = _asgi_request(
            "GET",
            "/api/v1/auth/_test-admin-only",
            headers={"Authorization": f"Bearer {login_payload['access_token']}"},
        )
        self.assertEqual(forbidden_status, 403)

        # Inactive user cannot access protected routes
        self.db.users_by_id[reg_payload["id"]].is_active = False
        inactive_status, _, _ = _asgi_request(
            "GET",
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {login_payload['access_token']}"},
        )
        self.assertEqual(inactive_status, 403)

    def test_init_db_calls_create_all_with_checkfirst(self) -> None:
        with patch("app.database.init_db.Base.metadata.create_all") as mock_create_all:
            init_db()
        mock_create_all.assert_called_once()
        _, kwargs = mock_create_all.call_args
        self.assertTrue(kwargs.get("checkfirst"))


if __name__ == "__main__":
    unittest.main()
