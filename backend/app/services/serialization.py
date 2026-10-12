import asyncio
import logging
from functools import wraps


class TaskRLock:
    """Serialize portfolio mutations, including nested management and entry calls."""

    def __init__(self):
        self.lock = asyncio.Lock()
        self.owner = None
        self.depth = 0

    async def __aenter__(self):
        task = asyncio.current_task()
        if self.owner is not task:
            await self.lock.acquire()
            self.owner = task
        self.depth += 1

    async def __aexit__(self, *args):
        self.depth -= 1
        if self.depth == 0:
            self.owner = None
            self.lock.release()


def serialized(method):
    @wraps(method)
    async def wrapper(self, *args, **kwargs):
        async with self._state_lock:
            try:
                return await method(self, *args, **kwargs)
            except Exception:
                if method.__name__ in {
                    "tick",
                    "event_tick",
                    "_consider_entry",
                    "_exit_position",
                    "_pyramid",
                }:
                    from app.domain.enums import PaperSessionState

                    self.status.state = PaperSessionState.HALTED
                    self.status.halt_latched = True
                    self.status.risk_events.append(
                        "Autonomous loop failed closed: execution or data uncertainty"
                    )
                    try:
                        await self._save_status(self.broker.account)
                    except Exception:
                        logging.getLogger(__name__).exception("Could not persist execution halt")
                raise

    return wrapper
