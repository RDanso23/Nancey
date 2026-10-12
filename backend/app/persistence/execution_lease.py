from pathlib import Path

from filelock import FileLock, Timeout
from sqlalchemy import text


class ExecutionLease:
    """One executing backend per account database; competing workers fail startup."""

    def __init__(self, engine):
        self.engine = engine
        self.file_lock = None
        self.connection = None

    async def __aenter__(self):
        if self.engine.url.get_backend_name() == "postgresql":
            self.connection = await self.engine.connect()
            acquired = await self.connection.scalar(text("SELECT pg_try_advisory_lock(7040010)"))
            if not acquired:
                await self.connection.close()
                self.connection = None
                raise RuntimeError("Another Nancy backend owns autonomous execution")
        elif self.engine.url.get_backend_name() == "sqlite":
            database = self.engine.url.database
            path = Path(
                database if database and database != ":memory:" else "nancy-memory"
            ).resolve()
            self.file_lock = FileLock(str(path) + ".engine.lock")
            try:
                self.file_lock.acquire(timeout=0)
            except Timeout as exc:
                raise RuntimeError("Another Nancy backend owns autonomous execution") from exc
        else:
            raise RuntimeError("Unsupported database execution lease; fail closed")
        return self

    async def __aexit__(self, *args):
        if self.file_lock:
            self.file_lock.release()
        if self.connection:
            try:
                await self.connection.execute(text("SELECT pg_advisory_unlock(7040010)"))
            finally:
                await self.connection.close()

    async def assert_owned(self):
        if self.file_lock is not None:
            if not self.file_lock.is_locked:
                raise RuntimeError("Paper execution lease lost")
        elif self.connection is not None:
            await self.connection.scalar(text("SELECT 1"))
        else:
            raise RuntimeError("Paper execution lease unavailable")
