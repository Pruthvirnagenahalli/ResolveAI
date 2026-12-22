import app.models  # noqa: F401 - register ORM models on Base.metadata
from app.database.base import Base
from app.database.connection import engine


def init_db() -> None:
    """Create all registered SQLAlchemy tables safely if they do not exist."""
    Base.metadata.create_all(bind=engine, checkfirst=True)


if __name__ == "__main__":
    init_db()
