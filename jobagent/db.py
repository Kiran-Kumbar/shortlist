from functools import lru_cache
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    pass


def normalize_url(url: str) -> str:
    """Neon and most hosts hand out postgres:// URLs; SQLAlchemy needs the psycopg driver name."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def make_engine(url: str) -> Engine:
    url = normalize_url(url)
    if url.startswith("sqlite"):
        path = url.split("///", 1)[-1]
        if path and path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        return create_engine(url, connect_args={"check_same_thread": False})
    return create_engine(url, pool_pre_ping=True, pool_size=3, max_overflow=2)


@lru_cache
def get_engine() -> Engine:
    from .config import get_settings

    return make_engine(get_settings().db_url)


@lru_cache
def _factory() -> sessionmaker:
    return sessionmaker(get_engine(), expire_on_commit=False)


def new_session() -> Session:
    return _factory()()


def init_db(engine: Engine | None = None) -> None:
    from sqlalchemy import update

    from . import models  # registers tables

    engine = engine or get_engine()
    Base.metadata.create_all(engine)
    with engine.begin() as c:  # statuses left over from the removed browser autofill
        for old, new in models.OLD_STATUSES.items():
            c.execute(update(models.Match).where(models.Match.status == old).values(status=new))
