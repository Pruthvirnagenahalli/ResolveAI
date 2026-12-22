import asyncio
import json
import unittest
from unittest.mock import MagicMock, patch

from sqlalchemy.exc import OperationalError

from app.core.config import settings
from app.database.base import Base
from app.database.connection import DATABASE_URL, engine, get_db
from app.main import app


def _asgi_get(path: str) -> tuple[int, dict[str, str], dict]:
    """Invoke the FastAPI ASGI app with a synthetic GET request."""
    status_code = 0
    headers: dict[str, str] = {}
    body_chunks: list[bytes] = []

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict) -> None:
        nonlocal status_code, headers
        if message["type"] == "http.response.start":
            status_code = message["status"]
            headers = {
                k.decode("latin-1").lower(): v.decode("latin-1")
                for k, v in message.get("headers", [])
            }
        elif message["type"] == "http.response.body":
            body_chunks.append(message.get("body", b""))

    asyncio.run(app(scope, receive, send))
    raw_body = b"".join(body_chunks).decode("utf-8")
    return status_code, headers, json.loads(raw_body)


class DatabaseHealthEndpointTests(unittest.TestCase):
    """Tests for database configuration, session lifecycle, and /health/db."""

    def tearDown(self) -> None:
        app.dependency_overrides.clear()

    def test_database_engine_uses_pg8000_and_masks_password(self) -> None:
        self.assertEqual(DATABASE_URL.drivername, "postgresql+pg8000")
        self.assertEqual(engine.dialect.driver, "pg8000")
        self.assertTrue(hasattr(Base, "metadata"))
        if settings.DB_PASSWORD:
            self.assertNotIn(settings.DB_PASSWORD, str(DATABASE_URL))

    def test_get_db_closes_session(self) -> None:
        mock_session = MagicMock()
        with patch("app.database.connection.SessionLocal", return_value=mock_session):
            gen = get_db()
            yielded = next(gen)
            self.assertIs(yielded, mock_session)
            with self.assertRaises(StopIteration):
                next(gen)
        mock_session.close.assert_called_once()

    def test_get_db_closes_session_on_exception(self) -> None:
        mock_session = MagicMock()
        with patch("app.database.connection.SessionLocal", return_value=mock_session):
            gen = get_db()
            next(gen)
            with self.assertRaises(RuntimeError):
                gen.throw(RuntimeError("boom"))
        mock_session.close.assert_called_once()

    def test_health_db_returns_200_when_connected(self) -> None:
        mock_session = MagicMock()
        mock_session.execute.return_value.scalar_one.return_value = 1

        def override_get_db():
            yield mock_session

        app.dependency_overrides[get_db] = override_get_db

        status_code, _, payload = _asgi_get("/health/db")

        self.assertEqual(status_code, 200)
        self.assertEqual(payload, {"status": "ok", "database": "connected"})
        mock_session.execute.assert_called_once()
        executed_clause = mock_session.execute.call_args.args[0]
        self.assertEqual(str(executed_clause), "SELECT 1")

    def test_health_db_returns_503_without_exposing_credentials(self) -> None:
        mock_session = MagicMock()
        secret_error = OperationalError(
            "SELECT 1",
            {},
            Exception("postgresql+pg8000://secret_user:super_secret_pw@db.internal:5432/resolveai"),
        )
        mock_session.execute.side_effect = secret_error

        def override_get_db():
            yield mock_session

        app.dependency_overrides[get_db] = override_get_db

        status_code, _, payload = _asgi_get("/health/db")
        serialized = json.dumps(payload)

        self.assertEqual(status_code, 503)
        self.assertEqual(payload, {"status": "error", "database": "unavailable"})
        self.assertNotIn("super_secret_pw", serialized)
        self.assertNotIn("secret_user", serialized)
        self.assertNotIn("db.internal", serialized)


if __name__ == "__main__":
    unittest.main()
