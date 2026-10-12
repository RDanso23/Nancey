import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


@pytest.fixture(autouse=True)
async def isolated_api_database(request, monkeypatch):
    if request.path.name not in {"test_api.py", "test_autonomy_api.py", "test_monthly_api.py"}:
        yield
        return
    from app.persistence import autonomy, journal, monthly
    from app.persistence.models import Base
    from app.services import trading_engine

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(journal, "SessionLocal", factory)
    monkeypatch.setattr(autonomy, "SessionLocal", factory)
    monkeypatch.setattr(monthly, "SessionLocal", factory)
    monkeypatch.setattr(trading_engine, "runtime", None)
    yield
    if trading_engine.runtime is not None:
        await trading_engine.runtime.autonomy.shutdown()
        task = getattr(trading_engine.runtime.replay_session, "_task", None)
        if task:
            task.cancel()
    await engine.dispose()
