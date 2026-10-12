from uuid import uuid4

from sqlalchemy import desc, select

from app.domain.enums import JournalDecision
from app.domain.schemas import PaperSessionStatus
from app.persistence.database import SessionLocal
from app.persistence.models import MonthlyReplayRecord


class MonthlyRunRepository:
    async def save(self, payload):
        async with SessionLocal() as session:
            row = await session.get(MonthlyReplayRecord, payload["id"])
            if not row:
                row = MonthlyReplayRecord(id=payload["id"], state=payload["state"])
                session.add(row)
            row.state = payload["state"]
            row.payload = payload
            await session.commit()

    async def latest(self):
        async with SessionLocal() as session:
            row = (await session.execute(select(MonthlyReplayRecord).order_by(desc(MonthlyReplayRecord.created_at)).limit(1))).scalar_one_or_none()
            return row.payload if row else None


class MonthlyDecisionJournal:
    """Production repository interface backed exclusively by a monthly checkpoint."""

    def __init__(self, now):
        self.now = now
        self.sessions = {}
        self.entries = {}
        self.positions = {}
        self.curves = {}
        self.reports = {}

    async def create_session(self, starting_equity):
        status = PaperSessionStatus(session_id=str(uuid4()), started_at=self.now(), starting_equity=starting_equity)
        self.sessions[status.session_id] = status
        return status

    async def update_session(self, status, ending_equity):
        self.sessions[status.session_id] = status.model_copy(deep=True)

    async def append_journal(self, entry):
        entry.scanner_context["mode"] = "monthly_historical"
        self.entries[entry.id] = entry.model_copy(deep=True)
        return entry

    async def update_journal(self, entry):
        return await self.append_journal(entry)

    async def list_journal(self, session_id=None, limit=100):
        rows = [e for e in self.entries.values() if session_id is None or e.session_id == session_id]
        return sorted(rows, key=lambda e: e.timestamp, reverse=True)[:limit]

    async def upsert_position(self, position, session_id):
        self.positions[position.symbol] = position.model_copy(deep=True)

    async def close_position(self, position):
        self.positions.pop(position.symbol, None)

    async def append_equity(self, session_id, point):
        self.curves.setdefault(session_id, []).append(point)

    async def equity_curve(self, session_id):
        return self.curves.get(session_id, [])

    async def save_eod_report(self, report):
        self.reports[report.session_id] = report
        return report

    def dump(self):
        return {"sessions": {k: v.model_dump(mode="json") for k, v in self.sessions.items()}, "journal": [e.model_dump(mode="json") for e in self.entries.values()], "positions": [p.model_dump(mode="json") for p in self.positions.values()], "completed": sum(e.decision == JournalDecision.EXITED for e in self.entries.values())}
