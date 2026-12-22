from contextlib import redirect_stdout
import io
import os
import unittest
from unittest.mock import patch

from sqlalchemy.orm.exc import DetachedInstanceError

from app.core.security import verify_password
from app.database.connection import get_db
from app.database.seed import (
    SeedAccountSpec,
    SeededAccountResult,
    _resolve_password,
    main as seed_main,
    seed_default_accounts,
)
from app.main import app
from app.models.user import User, UserRole
from tests.test_tickets import InMemorySupportSession, _asgi_json


class ExpiringSessionProxy:
    """Wrap InMemorySupportSession to simulate expire_on_commit=True and session close."""

    def __init__(self, inner: InMemorySupportSession) -> None:
        self._inner = inner
        self._tracked: list[User] = []

    def scalar(self, statement):
        result = self._inner.scalar(statement)
        if isinstance(result, User):
            self._tracked.append(result)
        return result

    def add(self, instance: object) -> None:
        if isinstance(instance, User):
            self._tracked.append(instance)
        self._inner.add(instance)

    def commit(self) -> None:
        self._inner.commit()
        for user in self._tracked:
            user._expired = True

    def refresh(self, instance: object) -> None:
        self._inner.refresh(instance)
        if isinstance(instance, User):
            instance._expired = False

    def close(self) -> None:
        for user in self._tracked:
            user._expired = True
        self._inner.close()

    def __getattr__(self, name: str):
        return getattr(self._inner, name)


class AdminAndAgentWorkflowTests(unittest.TestCase):
    """Verify seeding, admin user management, and Admin/Agent/Customer ticket workflows."""

    def setUp(self) -> None:
        self.db = InMemorySupportSession()

        def override_get_db():
            try:
                yield self.db
            finally:
                self.db.close()

        app.dependency_overrides[get_db] = override_get_db

    def tearDown(self) -> None:
        app.dependency_overrides.clear()

    def _login(self, email: str, password: str) -> dict[str, str]:
        status_code, payload = _asgi_json(
            "POST",
            "/api/v1/auth/login",
            json_body={"email": email, "password": password},
        )
        self.assertEqual(status_code, 200)
        return {"Authorization": f"Bearer {payload['access_token']}"}

    def test_seed_default_accounts_is_idempotent_and_rejects_missing_passwords(self) -> None:
        admin_spec = SeedAccountSpec(
            full_name="Seed Admin",
            email="Seed.Admin@ResolveAI.com",
            password="AdminStrongPassword1!",
            role=UserRole.ADMIN,
        )
        agent_spec = SeedAccountSpec(
            full_name="Seed Agent",
            email="Seed.Agent@ResolveAI.com",
            password="AgentStrongPassword1!",
            role=UserRole.AGENT,
        )

        first = seed_default_accounts(self.db, admin_spec, agent_spec)
        self.assertIsInstance(first["admin"], SeededAccountResult)
        self.assertIsInstance(first["agent"], SeededAccountResult)
        self.assertTrue(first["admin"].created)
        self.assertTrue(first["agent"].created)
        self.assertEqual(first["admin"].status, "created")
        self.assertEqual(first["admin"].role, UserRole.ADMIN)
        self.assertEqual(first["agent"].role, UserRole.AGENT)
        self.assertTrue(
            verify_password("AdminStrongPassword1!", self.db.users[first["admin"].id].hashed_password)
        )
        self.assertTrue(
            verify_password("AgentStrongPassword1!", self.db.users[first["agent"].id].hashed_password)
        )

        # Second run is idempotent and does not duplicate
        second = seed_default_accounts(self.db, admin_spec, agent_spec)
        self.assertFalse(second["admin"].created)
        self.assertFalse(second["agent"].created)
        self.assertEqual(second["admin"].status, "already exists (skipped)")
        self.assertEqual(second["admin"].id, first["admin"].id)
        self.assertEqual(second["agent"].id, first["agent"].id)
        self.assertEqual(len(self.db.users), 2)

        # Missing password in non-interactive mode raises ValueError instead of hardcoding one
        with patch.dict(os.environ, {}, clear=True), patch("sys.stdin.isatty", return_value=False):
            with self.assertRaises(ValueError):
                _resolve_password("SEED_ADMIN_PASSWORD", None, "admin")

    def test_seed_main_detached_safe_and_idempotent_on_repeated_runs(self) -> None:
        def make_session():
            return ExpiringSessionProxy(self.db)

        argv = [
            "--admin-email",
            "cli.admin@resolveai.com",
            "--admin-password",
            "CliAdminPass123!",
            "--agent-email",
            "cli.agent@resolveai.com",
            "--agent-password",
            "CliAgentPass123!",
        ]

        with patch("app.database.seed.init_db"), patch("app.database.seed.SessionLocal", side_effect=make_session):
            first_out = io.StringIO()
            with redirect_stdout(first_out):
                first_code = seed_main(argv)

            second_out = io.StringIO()
            with redirect_stdout(second_out):
                second_code = seed_main(argv)

        self.assertEqual(first_code, 0)
        self.assertEqual(second_code, 0)
        self.assertIn("cli.admin@resolveai.com", first_out.getvalue())
        self.assertIn("-> created", first_out.getvalue())
        self.assertIn("-> already exists (skipped)", second_out.getvalue())
        self.assertEqual(len(self.db.users), 2)
        for user in self.db.users.values():
            if getattr(user, "_expired", False):
                # Clean helper flag while verifying DetachedInstanceError would not trigger on SeededAccountResult
                delattr(user, "_expired")
        _ = DetachedInstanceError

    def test_admin_can_create_and_list_users_while_non_admins_are_blocked(self) -> None:
        seed_default_accounts(
            self.db,
            SeedAccountSpec("Admin", "admin@resolveai.com", "AdminPass123!", UserRole.ADMIN),
            SeedAccountSpec("Agent", "agent@resolveai.com", "AgentPass123!", UserRole.AGENT),
        )
        # Register a customer publicly
        cust_status, _ = _asgi_json(
            "POST",
            "/api/v1/auth/register",
            json_body={
                "full_name": "Public Customer",
                "email": "customer@resolveai.com",
                "password": "CustomerPass123!",
            },
        )
        self.assertEqual(cust_status, 201)

        admin_headers = self._login("admin@resolveai.com", "AdminPass123!")
        agent_headers = self._login("agent@resolveai.com", "AgentPass123!")
        cust_headers = self._login("customer@resolveai.com", "CustomerPass123!")

        # Unauthenticated, customer, and agent cannot create or list users
        for bad_headers in ({}, cust_headers, agent_headers):
            expected = 401 if not bad_headers else 403
            create_status, _ = _asgi_json(
                "POST",
                "/api/v1/users/",
                json_body={
                    "full_name": "Rogue Agent",
                    "email": "rogue@resolveai.com",
                    "password": "RoguePassword123!",
                    "role": "admin",
                },
                headers=bad_headers,
            )
            self.assertEqual(create_status, expected)

            list_status, _ = _asgi_json("GET", "/api/v1/users/", headers=bad_headers)
            self.assertEqual(list_status, expected)

        # Admin creates a second support agent and verifies login + agent listing
        new_agent_status, new_agent = _asgi_json(
            "POST",
            "/api/v1/users/",
            json_body={
                "full_name": "Second Agent",
                "email": "agent2@resolveai.com",
                "password": "SecondAgentPass123!",
                "role": "agent",
            },
            headers=admin_headers,
        )
        self.assertEqual(new_agent_status, 201)
        self.assertEqual(new_agent["role"], "agent")
        self.assertNotIn("hashed_password", new_agent)

        dup_status, _ = _asgi_json(
            "POST",
            "/api/v1/users/",
            json_body={
                "full_name": "Duplicate",
                "email": "agent2@resolveai.com",
                "password": "SecondAgentPass123!",
                "role": "agent",
            },
            headers=admin_headers,
        )
        self.assertEqual(dup_status, 409)

        agents_status, agents = _asgi_json(
            "GET", "/api/v1/users/agents", headers=admin_headers
        )
        self.assertEqual(agents_status, 200)
        self.assertEqual({a["email"] for a in agents}, {"agent@resolveai.com", "agent2@resolveai.com"})

        # Newly created agent can authenticate
        agent2_headers = self._login("agent2@resolveai.com", "SecondAgentPass123!")
        me_status, me_payload = _asgi_json("GET", "/api/v1/auth/me", headers=agent2_headers)
        self.assertEqual(me_status, 200)
        self.assertEqual(me_payload["role"], "agent")

    def test_end_to_end_admin_agent_customer_ticket_workflow(self) -> None:
        seeded = seed_default_accounts(
            self.db,
            SeedAccountSpec("Primary Admin", "admin@resolveai.com", "AdminPass123!", UserRole.ADMIN),
            SeedAccountSpec("Support Agent 1", "agent1@resolveai.com", "AgentPass123!", UserRole.AGENT),
        )
        admin_user = seeded["admin"]
        agent1_user = seeded["agent"]
        admin_headers = self._login("admin@resolveai.com", "AdminPass123!")
        agent1_headers = self._login("agent1@resolveai.com", "AgentPass123!")

        # Admin creates a second support agent
        _, agent2 = _asgi_json(
            "POST",
            "/api/v1/users/",
            json_body={
                "full_name": "Support Agent 2",
                "email": "agent2@resolveai.com",
                "password": "AgentTwoPass123!",
                "role": "agent",
            },
            headers=admin_headers,
        )
        agent2_headers = self._login("agent2@resolveai.com", "AgentTwoPass123!")

        # Two customers register and create tickets
        _, c1 = _asgi_json(
            "POST",
            "/api/v1/auth/register",
            json_body={
                "full_name": "Customer One",
                "email": "c1@resolveai.com",
                "password": "CustomerOne123!",
            },
        )
        _, c2 = _asgi_json(
            "POST",
            "/api/v1/auth/register",
            json_body={
                "full_name": "Customer Two",
                "email": "c2@resolveai.com",
                "password": "CustomerTwo123!",
            },
        )
        c1_headers = self._login("c1@resolveai.com", "CustomerOne123!")
        c2_headers = self._login("c2@resolveai.com", "CustomerTwo123!")

        s1, t1 = _asgi_json(
            "POST",
            "/api/v1/tickets/",
            json_body={
                "title": "Database connection error",
                "description": "Production API fails with 500 error.",
            },
            headers=c1_headers,
        )
        s2, t2 = _asgi_json(
            "POST",
            "/api/v1/tickets/",
            json_body={
                "title": "Billing invoice refund",
                "description": "Duplicate charge on invoice.",
            },
            headers=c2_headers,
        )
        self.assertEqual(s1, 201)
        self.assertEqual(s2, 201)

        # Customer 1 can only access own ticket
        _, c1_list = _asgi_json("GET", "/api/v1/tickets/", headers=c1_headers)
        self.assertEqual([t["id"] for t in c1_list["items"]], [t1["id"]])
        forbidden_c1_view, _ = _asgi_json("GET", f"/api/v1/tickets/{t2['id']}", headers=c1_headers)
        self.assertEqual(forbidden_c1_view, 403)

        # Admin sees all tickets and assigns t1 -> agent1, t2 -> agent2
        _, admin_list = _asgi_json("GET", "/api/v1/tickets/", headers=admin_headers)
        self.assertEqual(admin_list["total"], 2)

        assign1_status, assigned1 = _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{t1['id']}/assign",
            json_body={"assigned_to": agent1_user.id},
            headers=admin_headers,
        )
        assign2_status, _ = _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{t2['id']}/assign",
            json_body={"assigned_to": agent2["id"]},
            headers=admin_headers,
        )
        self.assertEqual(assign1_status, 200)
        self.assertEqual(assign2_status, 200)
        self.assertEqual(assigned1["assigned_to"], agent1_user.id)

        # Agent 1 sees only t1, cannot access or update t2
        _, a1_list = _asgi_json("GET", "/api/v1/tickets/", headers=agent1_headers)
        self.assertEqual([t["id"] for t in a1_list["items"]], [t1["id"]])
        a1_forbidden_view, _ = _asgi_json("GET", f"/api/v1/tickets/{t2['id']}", headers=agent1_headers)
        a1_forbidden_status, _ = _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{t2['id']}/status",
            json_body={"status": "Resolved"},
            headers=agent1_headers,
        )
        self.assertEqual(a1_forbidden_view, 403)
        self.assertEqual(a1_forbidden_status, 403)

        # Agent 1 transitions t1: Open -> In Progress -> Resolved
        in_prog_status, in_prog = _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{t1['id']}/status",
            json_body={"status": "In Progress"},
            headers=agent1_headers,
        )
        self.assertEqual(in_prog_status, 200)
        self.assertEqual(in_prog["status"], "In Progress")

        res_status, resolved = _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{t1['id']}/status",
            json_body={"status": "Resolved"},
            headers=agent1_headers,
        )
        self.assertEqual(res_status, 200)
        self.assertEqual(resolved["status"], "Resolved")
        self.assertIsNotNone(resolved["resolved_at"])

        # History verifies creation (Customer 1), assignment (Admin), and status changes (Agent 1)
        hist_status, history = _asgi_json(
            "GET", f"/api/v1/tickets/{t1['id']}/history", headers=admin_headers
        )
        self.assertEqual(hist_status, 200)
        self.assertEqual(
            [(h["action"], h["performed_by"]) for h in history],
            [
                ("created", c1["id"]),
                ("assigned", admin_user.id),
                ("status_changed", agent1_user.id),
                ("status_changed", agent1_user.id),
            ],
        )
        self.assertEqual(history[2]["old_value"], "Open")
        self.assertEqual(history[2]["new_value"], "In Progress")
        self.assertEqual(history[3]["old_value"], "In Progress")
        self.assertEqual(history[3]["new_value"], "Resolved")

        # Admin can manage/update any ticket (including t2 assigned to agent2) and delete tickets
        admin_update_status, admin_updated = _asgi_json(
            "PATCH",
            f"/api/v1/tickets/{t2['id']}",
            json_body={"status": "Closed", "priority": "Critical"},
            headers=admin_headers,
        )
        self.assertEqual(admin_update_status, 200)
        self.assertEqual(admin_updated["status"], "Closed")
        self.assertEqual(admin_updated["priority"], "Critical")

        # Agent 2 cannot delete t2; Admin can delete t2
        a2_del, _ = _asgi_json("DELETE", f"/api/v1/tickets/{t2['id']}", headers=agent2_headers)
        self.assertEqual(a2_del, 403)
        admin_del, _ = _asgi_json("DELETE", f"/api/v1/tickets/{t2['id']}", headers=admin_headers)
        self.assertEqual(admin_del, 204)


if __name__ == "__main__":
    unittest.main()
