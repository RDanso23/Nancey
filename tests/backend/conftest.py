import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool


@pytest_asyncio.fixture
async def isolated_database(tmp_path, monkeypatch):
    """Give integration tests their own initialized database and runtime."""
    from app import main
    from app.persistence import database, journal
    from app.persistence.models import Base
    from app.services import trading_engine

    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'nancy-test.db'}", poolclass=NullPool
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", sessions)
    monkeypatch.setattr(journal, "SessionLocal", sessions)
    monkeypatch.setattr(main, "engine", engine)
    monkeypatch.setattr(trading_engine, "runtime", None)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    try:
        yield engine
    finally:
        if trading_engine.runtime is not None:
            await trading_engine.runtime.shutdown()
        await engine.dispose()
