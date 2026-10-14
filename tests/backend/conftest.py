import asyncio

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


@pytest.fixture(autouse=True)
def isolated_provider_credentials(monkeypatch):
    from app.config import get_settings

    # Developer .env credentials must never turn a unit test into a broker/data call.
    for name in (
        "ALPACA_PAPER_API_KEY", "ALPACA_PAPER_SECRET_KEY",
        "ALPACA_LIVE_API_KEY", "ALPACA_LIVE_SECRET_KEY",
    ):
        monkeypatch.setenv(name, "")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
async def isolated_api_database(request, monkeypatch, tmp_path):
    if request.path.name not in {"test_api.py", "test_autonomy_api.py", "test_monthly_api.py"}:
        yield
        return
    from app.persistence import autonomy, journal, monthly
    from app.persistence.models import Base
    from app.services import trading_engine

    # Cancellation can invalidate a connection; a replacement must retain the schema.
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'api.sqlite3'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(journal, "SessionLocal", factory)
    monkeypatch.setattr(autonomy, "SessionLocal", factory)
    monkeypatch.setattr(monthly, "SessionLocal", factory)
    monkeypatch.setattr(trading_engine, "runtime", None)
    try:
        yield
    finally:
        try:
            if trading_engine.runtime is not None:
                task = getattr(trading_engine.runtime.replay_session, "_task", None)
                if task:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                monthly_replay = getattr(trading_engine.runtime, "monthly_replay", None)
                if monthly_replay:
                    await monthly_replay.shutdown()
                await trading_engine.runtime.autonomy.shutdown()
        finally:
            await engine.dispose()
