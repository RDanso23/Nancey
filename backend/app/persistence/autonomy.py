from datetime import UTC, datetime

from sqlalchemy import desc, select

from app.persistence.database import SessionLocal
from app.persistence.models import AutonomousControlRecord, SystemEvent


class AutonomousRepository:
    async def load(self):
        async with SessionLocal() as session:
            record = await session.get(AutonomousControlRecord, "paper_auto")
            return record.payload if record else None

    async def save(self, payload):
        async with SessionLocal() as session:
            record = await session.get(AutonomousControlRecord, "paper_auto")
            if record is None:
                record = AutonomousControlRecord(id="paper_auto")
                session.add(record)
            record.payload = payload
            record.updated_at = datetime.now(UTC)
            await session.commit()

    async def event(self, code, message, severity="info", **payload):
        async with SessionLocal() as session:
            session.add(
                SystemEvent(
                    severity=severity,
                    message=message,
                    payload={
                        "code": code,
                        "mode": "paper_auto",
                        **payload,
                    },
                )
            )
            await session.commit()

    async def events(self, limit=30):
        async with SessionLocal() as session:
            result = await session.execute(
                select(SystemEvent).order_by(desc(SystemEvent.id)).limit(limit)
            )
            return [
                {
                    "id": row.id,
                    "severity": row.severity,
                    "message": row.message,
                    "timestamp": (
                        row.created_at
                        if row.created_at.tzinfo
                        else row.created_at.replace(tzinfo=UTC)
                    ).isoformat(),
                    **row.payload,
                }
                for row in result.scalars()
            ]
