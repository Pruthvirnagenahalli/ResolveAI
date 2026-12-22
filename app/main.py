from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
import logging
from pathlib import Path

from fastapi import Depends, FastAPI, status
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.v1.auth import router as auth_router
from app.api.v1.dashboard import router as dashboard_router
from app.api.v1.tickets import router as tickets_router
from app.api.v1.users import router as users_router
from app.core.config import settings
from app.database.connection import get_db
from app.database.init_db import init_db

logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncGenerator[None, None]:
    """Initialize database schema safely on application startup."""
    try:
        init_db()
    except Exception as exc:
        logger.warning("Database initialization skipped on startup (%s).", type(exc).__name__)
    yield


app = FastAPI(title=settings.APP_NAME, lifespan=lifespan)
app.include_router(auth_router)
app.include_router(dashboard_router)
app.include_router(tickets_router)
app.include_router(users_router)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
def serve_frontend() -> FileResponse:
    """Serve the ResolveAI single-page web application."""
    return FileResponse(STATIC_DIR / "index.html")


def _db_unavailable_response() -> JSONResponse:
    """Return a sanitized 503 response without exposing connection details."""
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"status": "error", "database": "unavailable"},
    )


@app.get("/health/db")
def health_check_db(db: Session = Depends(get_db)) -> JSONResponse:
    """Verify PostgreSQL database connectivity with a lightweight query."""
    try:
        result = db.execute(text("SELECT 1")).scalar_one()
    except Exception as exc:
        logger.error("Database health check failed (%s).", type(exc).__name__)
        return _db_unavailable_response()

    if result != 1:
        return _db_unavailable_response()

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={"status": "ok", "database": "connected"},
    )
