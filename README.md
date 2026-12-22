# ResolveAI — Intelligent Support Ticket Management System

ResolveAI is a full-stack MVP support ticket management platform built with **FastAPI**, **PostgreSQL (`postgresql+pg8000`)**, **SQLAlchemy 2.x**, **Argon2 (`pwdlib`)**, **JWT (`python-jose`)**, and a responsive web UI served directly by FastAPI.

---

## Architecture Overview

```text
ResolveAI/
├── app/
│   ├── api/
│   │   ├── dependencies.py       # JWT Bearer auth & role-based guards
│   │   └── v1/
│   │       ├── auth.py           # /api/v1/auth/* endpoints
│   │       ├── dashboard.py      # /api/v1/dashboard/stats endpoint
│   │       ├── tickets.py        # /api/v1/tickets/* CRUD, assign, status, history, CSV export
│   │       └── users.py          # /api/v1/users/agents endpoint (Admin)
│   ├── core/
│   │   ├── config.py             # Pydantic Settings loading .env
│   │   └── security.py           # pwdlib Argon2 hashing & python-jose JWT helpers
│   ├── database/
│   │   ├── base.py               # SQLAlchemy DeclarativeBase
│   │   ├── connection.py         # URL.create(), pg8000 engine, SessionLocal, get_db()
│   │   └── init_db.py            # Safe schema creation via Base.metadata.create_all()
│   ├── models/
│   │   ├── user.py               # User ORM model & UserRole enum
│   │   ├── ticket.py             # Ticket ORM model & category/priority/status enums
│   │   └── ticket_history.py     # TicketHistory audit log ORM model
│   ├── schemas/
│   │   ├── auth.py               # Login & JWT token schemas
│   │   ├── user.py               # Registration & public UserResponse schemas
│   │   └── ticket.py             # Ticket, SLA, Classification, History & Dashboard schemas
│   ├── services/
│   │   ├── auth_service.py       # Registration & credential verification
│   │   ├── classifier.py         # Deterministic, explainable rule-based ticket classifier
│   │   ├── dashboard_service.py  # Role-scoped dashboard metrics
│   │   ├── history_service.py    # Ticket audit trail recording & queries
│   │   ├── sla.py                # SLA target & overdue calculations
│   │   └── ticket_service.py     # Ticket CRUD, RBAC, assignment, status & CSV export
│   ├── static/
│   │   ├── index.html            # Responsive web frontend shell
│   │   ├── styles.css            # Application stylesheet
│   │   └── app.js                # Frontend state, API calls & role-aware views
│   └── main.py                   # FastAPI app, lifespan init_db, routers, static mount & /health/db
└── tests/
    ├── test_health_db.py         # Database engine, get_db & /health/db tests
    ├── test_auth.py              # Auth registration, login, JWT & RBAC tests
    └── test_tickets.py           # Classifier, SLA, tickets, history, dashboard, CSV & UI tests
```

---

## Core Features

- **Role-Based Authentication & Security**: Argon2 password hashing (`pwdlib`), JWT bearer tokens (`python-jose`), public customer registration (`POST /api/v1/auth/register`), and strict route/record-level RBAC (`customer`, `agent`, `admin`).
- **Explainable Rule-Based Classification**: Analyzes ticket `title` and `description` using keyword rules to assign `category` (`Technical`, `Billing`, `Account`, `Security`, `General`) and `priority` (`Critical`, `High`, `Medium`, `Low`), returning matched keywords, a plain rule-based explanation, and a suggested resolution.
- **SLA Management**:
  - **Critical**: 1 hour
  - **High**: 4 hours
  - **Medium**: 24 hours
  - **Low**: 72 hours
  - Calculates `due_at`, `remaining_seconds`, human-readable remaining/overdue status, and active `is_overdue` flags.
- **Ticket History**: Audits creation, status transitions, assignment changes, and field updates with actor ID, actor name/email, old/new values, and UTC timestamps.
- **Dashboard & Analytics**: Total, Open, In Progress, Pending, Resolved, Closed, Overdue SLA counts, plus breakdowns by priority and category (scoped by role).
- **Search, Filtering, Pagination & CSV Export**: Search across `title`/`description`, filter by `status`, `category`, `priority`, `overdue_only`, and `assigned_to` (Admin), paginate results, and export role-scoped CSVs.
- **Responsive Web Frontend**: Built-in UI at `/` with Login, Registration, Customer/Agent/Admin Dashboards, Ticket Creation, Ticket List with filters & CSV export, and Ticket Detail view with SLA, classification insights, management actions, and History timeline.

---

## Setup & Database Configuration

1. **Activate the virtual environment and install dependencies**:

   ```powershell
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

2. **Configure `.env`** (copy `.env.example` to `.env` and fill in your PostgreSQL & JWT values; `.env` is excluded from Git via `.gitignore`):

   ```env
   APP_NAME=ResolveAI
   APP_ENV=development
   DB_HOST=localhost
   DB_PORT=5432
   DB_NAME=resolveai
   DB_USER=postgres
   DB_PASSWORD=your_postgres_password
   SECRET_KEY=replace_with_a_long_random_secret_key
   ACCESS_TOKEN_EXPIRE_MINUTES=30
   ```

3. **Create PostgreSQL tables safely**:

   ```powershell
   .\.venv\Scripts\python.exe -m app.database.init_db
   ```

4. **Seed one Admin and one Support Agent safely** (set `SEED_ADMIN_PASSWORD` and `SEED_AGENT_PASSWORD` in `.env` or enter them interactively when prompted; public registration creates `customer` accounts only):

   ```powershell
   .\.venv\Scripts\python.exe -m app.database.seed
   ```

5. **Start the application**:

   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
   ```

   Open `http://127.0.0.1:8000/` for the web UI or `http://127.0.0.1:8000/docs` for interactive OpenAPI/Swagger documentation.

---

## API Endpoints

### Health & Users
- `GET /health/db` — Verifies PostgreSQL connectivity (`SELECT 1`).
- `GET /api/v1/users/` — Lists all users without password hashes (Admin only).
- `POST /api/v1/users/` — Creates an `admin`, `agent`, or `customer` account securely (Admin only).
- `GET /api/v1/users/agents` — Lists active support agents (Admin only).

### Authentication
- `POST /api/v1/auth/register` — Register a new `customer` account.
- `POST /api/v1/auth/login` — Authenticate and receive a JWT Bearer token.
- `GET /api/v1/auth/me` — Return the authenticated user's profile.

### Tickets & Dashboard
- `GET /api/v1/dashboard/stats` — Role-scoped ticket counts, overdue SLA totals, and priority/category breakdowns.
- `POST /api/v1/tickets/` — Create a ticket (auto-classified when `category`/`priority` are omitted).
- `GET /api/v1/tickets/` — List tickets (`page`, `page_size`, `status`, `priority`, `category`, `assigned_to`, `search`, `overdue_only`).
- `GET /api/v1/tickets/export` — Download role-scoped filtered tickets as CSV.
- `GET /api/v1/tickets/{ticket_id}` — Get ticket details, SLA status, and classification explanation.
- `GET /api/v1/tickets/{ticket_id}/history` — Get chronological audit history for a ticket.
- `PATCH /api/v1/tickets/{ticket_id}` — Update ticket fields (Admin or assigned Agent).
- `PATCH /api/v1/tickets/{ticket_id}/assign` — Assign ticket to an active Agent (Admin only).
- `PATCH /api/v1/tickets/{ticket_id}/status` — Update ticket status (Admin or assigned Agent).
- `DELETE /api/v1/tickets/{ticket_id}` — Delete a ticket (Admin only).

---

## Running Tests

Run the complete test suite:

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
