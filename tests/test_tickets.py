import asyncio
import csv
from datetime import datetime, timedelta, timezone
import io
import json
import unittest

from sqlalchemy.sql.elements import BinaryExpression, BooleanClauseList, False_, True_
from sqlalchemy.sql.operators import ilike_op, is_

from app.core.security import create_access_token, hash_password
from app.database.connection import get_db
from app.main import app
from app.models.ticket import Ticket, TicketCategory, TicketPriority, TicketStatus
from app.models.ticket_history import TicketHistory
from app.models.user import User, UserRole
from app.services.classifier import classify_ticket
from app.services.sla import calculate_sla


def _match_expr(row: object, expr) -> bool:
    if isinstance(expr, BooleanClauseList):
        op_name = getattr(expr.operator, "__name__", "")
        results = [_match_expr(row, clause) for clause in expr.clauses]
        return any(results) if "or" in op_name else all(results)

    if isinstance(expr, BinaryExpression):
        column_name = expr.left.key
        value = getattr(row, column_name)
        if isinstance(expr.right, True_):
            target = True
        elif isinstance(expr.right, False_):
            target = False
        else:
            target = getattr(expr.right, "value", None)
        if expr.operator is ilike_op:
            needle = str(target).strip("%").lower()
            return needle in str(value or "").lower()
        if expr.operator is is_:
            return value is target
        return value == target

    return True


class InMemorySupportSession:
    """In-memory SQLAlchemy-like session for User, Ticket, and TicketHistory tests (no SQLite)."""

    def __init__(self) -> None:
        self.users: dict[int, User] = {}
        self.tickets: dict[int, Ticket] = {}
        self.history: dict[int, TicketHistory] = {}
        self.next_user_id = 1
        self.next_ticket_id = 1
        self.next_history_id = 1
        self.pending: list[object] = []

    def _rows_for_entity(self, entity: type) -> list:
        if entity is User:
            return list(self.users.values())
        if entity is Ticket:
            return list(self.tickets.values())
        if entity is TicketHistory:
            return list(self.history.values())
        return []

    def _filtered_rows(self, entity: type, statement) -> list:
        rows = self._rows_for_entity(entity)
        whereclause = getattr(statement, "whereclause", None)
        if whereclause is None:
            return rows
        return [row for row in rows if _match_expr(row, whereclause)]

    def scalar(self, statement):
        selected = statement.column_descriptions[0]
        entity = selected.get("entity")
        if entity is None:
            return len(self._filtered_rows(Ticket, statement))

        rows = self._filtered_rows(entity, statement)
        return rows[0] if rows else None

    def scalars(self, statement):
        entity = statement.column_descriptions[0]["entity"]
        rows = self._filtered_rows(entity, statement)
        if entity is Ticket:
            rows.sort(key=lambda t: (t.created_at, t.id), reverse=True)
        elif entity is TicketHistory:
            rows.sort(key=lambda h: (h.created_at, h.id))
        elif entity is User:
            rows.sort(key=lambda u: (u.full_name, u.id))

        offset = getattr(statement, "_offset", None) or 0
        limit = getattr(statement, "_limit", None)
        sliced = rows[offset : offset + limit] if limit is not None else rows[offset:]

        class _Result:
            def __init__(self, items: list) -> None:
                self._items = items

            def all(self) -> list:
                return self._items

        return _Result(sliced)

    def add(self, instance: object) -> None:
        self.pending.append(instance)

    def flush(self) -> None:
        now = datetime.now(timezone.utc)
        for instance in list(self.pending):
            if isinstance(instance, User):
                if instance.id is None:
                    instance.id = self.next_user_id
                    self.next_user_id += 1
                instance.created_at = instance.created_at or now
                if instance.is_active is None:
                    instance.is_active = True
                if instance.role is None:
                    instance.role = UserRole.CUSTOMER
                self.users[instance.id] = instance
            elif isinstance(instance, Ticket):
                if instance.id is None:
                    instance.id = self.next_ticket_id
                    self.next_ticket_id += 1
                instance.created_at = instance.created_at or now
                instance.updated_at = instance.updated_at or now
                self.tickets[instance.id] = instance
            elif isinstance(instance, TicketHistory):
                if instance.id is None:
                    instance.id = self.next_history_id
                    self.next_history_id += 1
                instance.created_at = instance.created_at or now
                self.history[instance.id] = instance
        self.pending.clear()

    def delete(self, instance: Ticket) -> None:
        self.tickets.pop(instance.id, None)
        for hid in [k for k, v in self.history.items() if v.ticket_id == instance.id]:
            self.history.pop(hid, None)

    def commit(self) -> None:
        self.flush()

    def rollback(self) -> None:
        self.pending.clear()

    def refresh(self, instance: object) -> None:
        return None

    def close(self) -> None:
        return None


def _asgi_request(
    method: str,
    path: str,
    query_string: str = "",
    json_body: dict | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], str]:
    """Invoke the FastAPI ASGI app and return (status_code, headers, raw_body)."""
    status_code = 0
    response_headers: dict[str, str] = {}
    body_chunks: list[bytes] = []

    raw_headers: list[tuple[bytes, bytes]] = []
    request_body = b""
    if json_body is not None:
        request_body = json.dumps(json_body).encode("utf-8")
        raw_headers.append((b"content-type", b"application/json"))
        raw_headers.append((b"content-length", str(len(request_body)).encode("ascii")))

    for key, value in (headers or {}).items():
        raw_headers.append((key.lower().encode("latin-1"), value.encode("latin-1")))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": query_string.encode("ascii"),
        "headers": raw_headers,
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }

    async def _run() -> None:
        nonlocal status_code, response_headers
        sent = False
        disconnect_event = asyncio.Event()

        async def receive() -> dict:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": request_body, "more_body": False}
            await disconnect_event.wait()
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
                if not message.get("more_body", False):
                    disconnect_event.set()

        await app(scope, receive, send)

    asyncio.run(_run())
    raw_body = b"".join(body_chunks).decode("utf-8")
    return status_code, response_headers, raw_body


def _asgi_json(
    method: str,
    path: str,
    query_string: str = "",
    json_body: dict | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict]:
    status_code, _, raw_body = _asgi_request(
        method,
        path,
        query_string=query_string,
        json_body=json_body,
        headers=headers,
    )
    return status_code, json.loads(raw_body) if raw_body else {}


class ClassifierAndSLATests(unittest.TestCase):
    """Tests for rule-based classification and SLA calculation."""

    def test_security_and_critical_classification(self) -> None:
        result = classify_ticket(
            "Unauthorized access and data breach",
            "We noticed suspicious login attempts indicating a potential breach.",
        )
        self.assertEqual(result.category, TicketCategory.SECURITY)
        self.assertEqual(result.priority, TicketPriority.CRITICAL)
        self.assertIn("breach", result.matched_keywords)
        self.assertIn("unauthorized", result.matched_keywords)
        self.assertIn("Rule-based", result.explanation)
        self.assertNotIn("machine learning", result.explanation.lower())
        self.assertTrue(result.suggested_resolution)

    def test_billing_account_technical_and_general_classification(self) -> None:
        billing = classify_ticket(
            "Double charge on invoice",
            "I was overcharged on my credit card renewal and need a refund.",
        )
        self.assertEqual(billing.category, TicketCategory.BILLING)
        self.assertEqual(billing.priority, TicketPriority.HIGH)
        self.assertIn("invoice", billing.matched_keywords)

        account = classify_ticket(
            "Cannot reset password on my account",
            "My profile is locked out during 2FA verification.",
        )
        self.assertEqual(account.category, TicketCategory.ACCOUNT)
        self.assertIn("password", account.matched_keywords)

        technical = classify_ticket(
            "API returns 500 error",
            "The webhook integration fails with a database timeout.",
        )
        self.assertEqual(technical.category, TicketCategory.TECHNICAL)
        self.assertEqual(technical.priority, TicketPriority.HIGH)

        general = classify_ticket(
            "Question about team workflow",
            "Could you clarify how team onboarding works?",
        )
        self.assertEqual(general.category, TicketCategory.GENERAL)
        self.assertEqual(general.priority, TicketPriority.LOW)
        self.assertTrue(general.explanation)

    def test_sla_targets_remaining_time_and_overdue(self) -> None:
        base_time = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)
        for priority, expected_hours in (
            (TicketPriority.CRITICAL, 1),
            (TicketPriority.HIGH, 4),
            (TicketPriority.MEDIUM, 24),
            (TicketPriority.LOW, 72),
        ):
            ticket = Ticket(
                id=1,
                title="Test SLA",
                description="Testing SLA target calculation",
                category=TicketCategory.TECHNICAL,
                priority=priority,
                status=TicketStatus.OPEN,
                created_by=1,
                created_at=base_time,
                updated_at=base_time,
            )
            within = calculate_sla(ticket, now=base_time + timedelta(minutes=30))
            self.assertEqual(within.sla_hours, expected_hours)
            self.assertFalse(within.is_overdue)
            self.assertGreater(within.remaining_seconds, 0)

            overdue = calculate_sla(ticket, now=base_time + timedelta(hours=expected_hours, minutes=15))
            self.assertTrue(overdue.is_overdue)
            self.assertEqual(overdue.remaining_seconds, 0)
            self.assertIn("Overdue", overdue.remaining_human)

        # Resolved ticket is no longer actively overdue
        resolved_ticket = Ticket(
            id=2,
            title="Resolved overdue",
            description="Resolved after SLA",
            category=TicketCategory.TECHNICAL,
            priority=TicketPriority.CRITICAL,
            status=TicketStatus.RESOLVED,
            created_by=1,
            created_at=base_time,
            updated_at=base_time + timedelta(hours=2),
            resolved_at=base_time + timedelta(hours=2),
        )
        settled = calculate_sla(resolved_ticket, now=base_time + timedelta(hours=5))
        self.assertFalse(settled.is_overdue)
        self.assertTrue(settled.sla_breached)


class TicketEndpointTests(unittest.TestCase):
    """Tests for tickets, SLA, history, dashboard, CSV export, RBAC, and frontend."""

    def setUp(self) -> None:
        self.db = InMemorySupportSession()

        def override_get_db():
            try:
                yield self.db
            finally:
                self.db.close()

        app.dependency_overrides[get_db] = override_get_db

        self.customer_one = self._create_user("Customer One", "c1@example.com", UserRole.CUSTOMER)
        self.customer_two = self._create_user("Customer Two", "c2@example.com", UserRole.CUSTOMER)
        self.agent_one = self._create_user("Agent One", "a1@example.com", UserRole.AGENT)
        self.agent_two = self._create_user("Agent Two", "a2@example.com", UserRole.AGENT)
        self.inactive_agent = self._create_user(
            "Inactive Agent",
            "inactive@example.com",
            UserRole.AGENT,
            is_active=False,
        )
        self.admin = self._create_user("Admin User", "admin@example.com", UserRole.ADMIN)

    def tearDown(self) -> None:
        app.dependency_overrides.clear()

    def _create_user(
        self,
        full_name: str,
        email: str,
        role: UserRole,
        is_active: bool = True,
    ) -> User:
        user = User(
            full_name=full_name,
            email=email,
            hashed_password=hash_password("TestPassword123!"),
            role=role,
            is_active=is_active,
        )
        self.db.add(user)
        self.db.commit()
        return user

    def _auth_headers(self, user: User) -> dict[str, str]:
        token = create_access_token(subject=user.id, role=user.role.value)
        return {"Authorization": f"Bearer {token}"}

    def _create_ticket_api(
        self,
        user: User,
        title: str,
        description: str,
        category: str | None = None,
        priority: str | None = None,
    ) -> tuple[int, dict]:
        body: dict[str, object] = {"title": title, "description": description}
        if category is not None:
            body["category"] = category
        if priority is not None:
            body["priority"] = priority
        return _asgi_json(
            "POST",
            "/api/v1/tickets/",
            json_body=body,
            headers=self._auth_headers(user),
        )

    def test_create_ticket_auto_classifies_includes_sla_and_validates(self) -> None:
        unauth_status, _ = _asgi_json(
            "POST",
            "/api/v1/tickets/",
            json_body={"title": "Server crash", "description": "Database timeout error."},
        )
        self.assertEqual(unauth_status, 401)

        invalid_status, _ = _asgi_json(
            "POST",
            "/api/v1/tickets/",
            json_body={"title": "ab", "description": "short"},
            headers=self._auth_headers(self.customer_one),
        )
        self.assertEqual(invalid_status, 422)

        status_code, payload = self._create_ticket_api(
            self.customer_one,
            "Billing invoice refund request",
            "I was overcharged on my monthly subscription payment.",
        )
        self.assertEqual(status_code, 201)
        self.assertEqual(payload["category"], "Billing")
        self.assertEqual(payload["priority"], "High")
        self.assertEqual(payload["status"], "Open")
        self.assertEqual(payload["created_by"], self.customer_one.id)
        self.assertIsNone(payload["assigned_to"])
        self.assertEqual(payload["sla"]["sla_hours"], 4)
        self.assertFalse(payload["sla"]["is_overdue"])
        self.assertIn("refund", payload["classification"]["matched_keywords"])

    def test_list_tickets_pagination_filtering_and_role_scoping(self) -> None:
        _, t1 = self._create_ticket_api(
            self.customer_one,
            "API 500 error",
            "Webhook endpoint fails with 500 error.",
        )
        _, t2 = self._create_ticket_api(
            self.customer_one,
            "Password reset help",
            "Cannot reset password on account login.",
        )
        _, t3 = self._create_ticket_api(
            self.customer_two,
            "Double charge on invoice",
            "Need a refund for duplicate billing charge.",
        )

        # Assign t1 to agent_one
        assign_status, _ = _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{t1['id']}/assign",
            json_body={"assigned_to": self.agent_one.id},
            headers=self._auth_headers(self.admin),
        )
        self.assertEqual(assign_status, 200)

        # Customer cannot filter by assigned_to
        cust_filter_assigned, _ = _asgi_json(
            "GET",
            "/api/v1/tickets/",
            query_string=f"assigned_to={self.agent_one.id}",
            headers=self._auth_headers(self.customer_one),
        )
        self.assertEqual(cust_filter_assigned, 403)

        # Customer one sees only own tickets (t1, t2)
        c1_status, c1_list = _asgi_json(
            "GET",
            "/api/v1/tickets/",
            headers=self._auth_headers(self.customer_one),
        )
        self.assertEqual(c1_status, 200)
        self.assertEqual(c1_list["total"], 2)
        self.assertEqual({item["id"] for item in c1_list["items"]}, {t1["id"], t2["id"]})

        # Agent one sees only assigned ticket (t1)
        a1_status, a1_list = _asgi_json(
            "GET",
            "/api/v1/tickets/",
            headers=self._auth_headers(self.agent_one),
        )
        self.assertEqual(a1_status, 200)
        self.assertEqual(a1_list["total"], 1)
        self.assertEqual(a1_list["items"][0]["id"], t1["id"])

        # Admin sees all 3 with pagination, assigned_to filter, and search
        admin_page1_status, admin_page1 = _asgi_json(
            "GET",
            "/api/v1/tickets/",
            query_string="page=1&page_size=2",
            headers=self._auth_headers(self.admin),
        )
        self.assertEqual(admin_page1_status, 200)
        self.assertEqual(admin_page1["total"], 3)
        self.assertEqual(admin_page1["total_pages"], 2)
        self.assertEqual(len(admin_page1["items"]), 2)

        admin_assigned_status, admin_assigned = _asgi_json(
            "GET",
            "/api/v1/tickets/",
            query_string=f"assigned_to={self.agent_one.id}",
            headers=self._auth_headers(self.admin),
        )
        self.assertEqual(admin_assigned_status, 200)
        self.assertEqual(admin_assigned["total"], 1)
        self.assertEqual(admin_assigned["items"][0]["id"], t1["id"])

        filtered_status, filtered = _asgi_json(
            "GET",
            "/api/v1/tickets/",
            query_string="category=Billing&search=refund",
            headers=self._auth_headers(self.admin),
        )
        self.assertEqual(filtered_status, 200)
        self.assertEqual(filtered["total"], 1)
        self.assertEqual(filtered["items"][0]["id"], t3["id"])

    def test_ticket_history_tracks_creation_assignment_updates_and_status(self) -> None:
        _, ticket = self._create_ticket_api(
            self.customer_one,
            "Database timeout error",
            "Queries are slow and hitting database timeout.",
        )
        ticket_id = ticket["id"]

        _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{ticket_id}/assign",
            json_body={"assigned_to": self.agent_one.id},
            headers=self._auth_headers(self.admin),
        )
        _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{ticket_id}",
            json_body={"title": "Database timeout mitigated"},
            headers=self._auth_headers(self.agent_one),
        )
        _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{ticket_id}/status",
            json_body={"status": "Resolved"},
            headers=self._auth_headers(self.agent_one),
        )

        # Unauthorized customer cannot view history
        other_hist_status, _ = _asgi_json(
            "GET",
            f"/api/v1/tickets/{ticket_id}/history",
            headers=self._auth_headers(self.customer_two),
        )
        self.assertEqual(other_hist_status, 403)

        hist_status, history = _asgi_json(
            "GET",
            f"/api/v1/tickets/{ticket_id}/history",
            headers=self._auth_headers(self.customer_one),
        )
        self.assertEqual(hist_status, 200)
        self.assertEqual(
            [entry["action"] for entry in history],
            ["created", "assigned", "updated", "status_changed"],
        )
        self.assertEqual(history[0]["performed_by"], self.customer_one.id)
        self.assertEqual(history[1]["performed_by"], self.admin.id)
        self.assertEqual(history[2]["performed_by"], self.agent_one.id)
        self.assertEqual(history[3]["new_value"], "Resolved")
        self.assertEqual(history[1]["performed_by_name"], "Admin User")

    def test_dashboard_stats_and_overdue_count(self) -> None:
        _, t1 = self._create_ticket_api(
            self.customer_one,
            "Critical security breach",
            "Unauthorized access detected across service.",
        )
        _, t2 = self._create_ticket_api(
            self.customer_one,
            "Question about billing",
            "General billing receipt question.",
        )
        _, t3 = self._create_ticket_api(
            self.customer_two,
            "Server 500 error",
            "API endpoint returns 500 error.",
        )

        # Make t1 overdue by shifting created_at 3 hours into the past (Critical SLA is 1h)
        self.db.tickets[t1["id"]].created_at = datetime.now(timezone.utc) - timedelta(hours=3)
        _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{t3['id']}/assign",
            json_body={"assigned_to": self.agent_one.id},
            headers=self._auth_headers(self.admin),
        )
        _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{t3['id']}/status",
            json_body={"status": "In Progress"},
            headers=self._auth_headers(self.agent_one),
        )
        _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{t2['id']}/status",
            json_body={"status": "Resolved"},
            headers=self._auth_headers(self.admin),
        )

        # Admin sees all 3 tickets
        admin_status, admin_stats = _asgi_json(
            "GET",
            "/api/v1/dashboard/stats",
            headers=self._auth_headers(self.admin),
        )
        self.assertEqual(admin_status, 200)
        self.assertEqual(admin_stats["total_tickets"], 3)
        self.assertEqual(admin_stats["open_tickets"], 1)
        self.assertEqual(admin_stats["in_progress_tickets"], 1)
        self.assertEqual(admin_stats["resolved_tickets"], 1)
        self.assertEqual(admin_stats["overdue_tickets"], 1)
        self.assertEqual(admin_stats["by_priority"]["Critical"], 1)
        self.assertEqual(admin_stats["by_category"]["Security"], 1)

        # Agent sees only assigned ticket (t3)
        agent_status, agent_stats = _asgi_json(
            "GET",
            "/api/v1/dashboard/stats",
            headers=self._auth_headers(self.agent_one),
        )
        self.assertEqual(agent_status, 200)
        self.assertEqual(agent_stats["total_tickets"], 1)
        self.assertEqual(agent_stats["in_progress_tickets"], 1)

        # Overdue filter on tickets list
        overdue_status, overdue_list = _asgi_json(
            "GET",
            "/api/v1/tickets/",
            query_string="overdue_only=true",
            headers=self._auth_headers(self.admin),
        )
        self.assertEqual(overdue_status, 200)
        self.assertEqual(overdue_list["total"], 1)
        self.assertEqual(overdue_list["items"][0]["id"], t1["id"])

    def test_csv_export_respects_role_access(self) -> None:
        _, t1 = self._create_ticket_api(
            self.customer_one,
            "Customer one issue",
            "Database timeout in checkout.",
        )
        _, t2 = self._create_ticket_api(
            self.customer_two,
            "Customer two issue",
            "Invoice refund needed.",
        )
        _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{t2['id']}/assign",
            json_body={"assigned_to": self.agent_one.id},
            headers=self._auth_headers(self.admin),
        )

        # Customer one export includes only t1
        c1_status, c1_headers, c1_csv = _asgi_request(
            "GET",
            "/api/v1/tickets/export",
            headers=self._auth_headers(self.customer_one),
        )
        self.assertEqual(c1_status, 200)
        self.assertIn("text/csv", c1_headers["content-type"])
        c1_rows = list(csv.DictReader(io.StringIO(c1_csv)))
        self.assertEqual([int(r["id"]) for r in c1_rows], [t1["id"]])

        # Agent one export includes only assigned t2
        a1_status, _, a1_csv = _asgi_request(
            "GET",
            "/api/v1/tickets/export",
            headers=self._auth_headers(self.agent_one),
        )
        self.assertEqual(a1_status, 200)
        a1_rows = list(csv.DictReader(io.StringIO(a1_csv)))
        self.assertEqual([int(r["id"]) for r in a1_rows], [t2["id"]])

        # Admin export includes both
        admin_status, _, admin_csv = _asgi_request(
            "GET",
            "/api/v1/tickets/export",
            headers=self._auth_headers(self.admin),
        )
        self.assertEqual(admin_status, 200)
        admin_rows = list(csv.DictReader(io.StringIO(admin_csv)))
        self.assertEqual(len(admin_rows), 2)

    def test_role_based_access_updates_and_status_transitions(self) -> None:
        _, ticket = self._create_ticket_api(
            self.customer_one,
            "Database timeout error",
            "Queries are slow and hitting database timeout.",
        )
        ticket_id = ticket["id"]

        other_view_status, _ = _asgi_json(
            "GET",
            f"/api/v1/tickets/{ticket_id}",
            headers=self._auth_headers(self.customer_two),
        )
        self.assertEqual(other_view_status, 403)

        cust_patch_status, _ = _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{ticket_id}",
            json_body={"priority": "Critical"},
            headers=self._auth_headers(self.customer_one),
        )
        self.assertEqual(cust_patch_status, 403)

        unassigned_patch, _ = _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{ticket_id}",
            json_body={"status": "In Progress"},
            headers=self._auth_headers(self.agent_one),
        )
        self.assertEqual(unassigned_patch, 403)

        _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{ticket_id}/assign",
            json_body={"assigned_to": self.agent_one.id},
            headers=self._auth_headers(self.admin),
        )

        agent_patch, updated = _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{ticket_id}",
            json_body={"title": "Database connection timeout resolved", "priority": "Critical"},
            headers=self._auth_headers(self.agent_one),
        )
        self.assertEqual(agent_patch, 200)
        self.assertEqual(updated["priority"], "Critical")

        empty_patch, _ = _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{ticket_id}",
            json_body={},
            headers=self._auth_headers(self.agent_one),
        )
        self.assertEqual(empty_patch, 422)

        resolve_status, resolved_ticket = _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{ticket_id}/status",
            json_body={"status": "Resolved"},
            headers=self._auth_headers(self.agent_one),
        )
        self.assertEqual(resolve_status, 200)
        self.assertIsNotNone(resolved_ticket["resolved_at"])

        reopen_status, reopened_ticket = _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{ticket_id}/status",
            json_body={"status": "In Progress"},
            headers=self._auth_headers(self.admin),
        )
        self.assertEqual(reopen_status, 200)
        self.assertIsNone(reopened_ticket["resolved_at"])

        agent_delete, _ = _asgi_json(
            "DELETE",
            f"/api/v1/tickets/{ticket_id}",
            headers=self._auth_headers(self.agent_one),
        )
        self.assertEqual(agent_delete, 403)

        admin_delete, _ = _asgi_json(
            "DELETE",
            f"/api/v1/tickets/{ticket_id}",
            headers=self._auth_headers(self.admin),
        )
        self.assertEqual(admin_delete, 204)

    def test_assignment_agents_endpoint_and_invalid_ticket_ids(self) -> None:
        # Admin can list active agents; customer cannot
        cust_agents_status, _ = _asgi_json(
            "GET",
            "/api/v1/users/agents",
            headers=self._auth_headers(self.customer_one),
        )
        self.assertEqual(cust_agents_status, 403)

        admin_agents_status, agents = _asgi_json(
            "GET",
            "/api/v1/users/agents",
            headers=self._auth_headers(self.admin),
        )
        self.assertEqual(admin_agents_status, 200)
        self.assertEqual(len(agents), 2)
        self.assertTrue(all("hashed_password" not in a for a in agents))

        _, ticket = self._create_ticket_api(
            self.customer_one,
            "Account login issue",
            "Cannot sign in to dashboard after update.",
        )
        ticket_id = ticket["id"]

        for non_admin in (self.customer_one, self.agent_one):
            forbidden_assign, _ = _asgi_json(
                "PATCH",
                f"/api/v1/tickets/{ticket_id}/assign",
                json_body={"assigned_to": self.agent_one.id},
                headers=self._auth_headers(non_admin),
            )
            self.assertEqual(forbidden_assign, 403)

        missing_user_status, _ = _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{ticket_id}/assign",
            json_body={"assigned_to": 99999},
            headers=self._auth_headers(self.admin),
        )
        self.assertEqual(missing_user_status, 404)

        customer_assign_status, _ = _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{ticket_id}/assign",
            json_body={"assigned_to": self.customer_two.id},
            headers=self._auth_headers(self.admin),
        )
        self.assertEqual(customer_assign_status, 400)

        inactive_assign_status, _ = _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{ticket_id}/assign",
            json_body={"assigned_to": self.inactive_agent.id},
            headers=self._auth_headers(self.admin),
        )
        self.assertEqual(inactive_assign_status, 400)

        for method, path, body in (
            ("GET", "/api/v1/tickets/99999", None),
            ("GET", "/api/v1/tickets/99999/history", None),
            ("PATCH", "/api/v1/tickets/99999", {"priority": "Low"}),
            ("PATCH", "/api/v1/tickets/99999/assign", {"assigned_to": self.agent_one.id}),
            ("PATCH", "/api/v1/tickets/99999/status", {"status": "Closed"}),
            ("DELETE", "/api/v1/tickets/99999", None),
        ):
            code, _ = _asgi_json(
                method,
                path,
                json_body=body,
                headers=self._auth_headers(self.admin),
            )
            self.assertEqual(code, 404)

        bad_id_code, _ = _asgi_json(
            "GET",
            "/api/v1/tickets/not-an-id",
            headers=self._auth_headers(self.admin),
        )
        self.assertEqual(bad_id_code, 422)

    def test_frontend_routes_serve_html_and_static_assets(self) -> None:
        html_status, html_headers, html_body = _asgi_request("GET", "/")
        self.assertEqual(html_status, 200)
        self.assertIn("text/html", html_headers["content-type"])
        self.assertIn("ResolveAI", html_body)

        js_status, js_headers, js_body = _asgi_request("GET", "/static/app.js")
        self.assertEqual(js_status, 200)
        self.assertIn("javascript", js_headers["content-type"])
        self.assertIn("/api/v1/tickets/", js_body)

        css_status, css_headers, _ = _asgi_request("GET", "/static/styles.css")
        self.assertEqual(css_status, 200)
        self.assertIn("text/css", css_headers["content-type"])


if __name__ == "__main__":
    unittest.main()
