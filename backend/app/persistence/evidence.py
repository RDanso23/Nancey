"""Isolated state migration and checksummed checkpoints, no application DB access."""

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from app.domain.monthly import canonical, fingerprint


def evidence_database(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.execute("PRAGMA synchronous=FULL")
    db.execute("PRAGMA cache_size=-4096")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == 0:
        db.executescript((Path(__file__).parent / "migrations" / "001_evidence.sql").read_text())
    elif version != 1:
        db.close()
        raise ValueError("Unsupported evidence-store schema")
    return db


class IsolatedResearchRepository:
    def __init__(self, root):
        self.path = Path(root) / "research" / "runs.sqlite3"

    async def save(self, record):
        from app.domain.research import RESEARCH_MODE, RESEARCH_WARNING

        record.update(mode=RESEARCH_MODE, official_validation="INVALID", warning=RESEARCH_WARNING)
        decision = record.pop("pending_decision", None)
        payload = canonical(record)
        with evidence_database(self.path) as db:
            if decision is not None:
                digest = fingerprint(decision)
                previous = db.execute("SELECT sha256 FROM research_decisions WHERE run_id=? AND tick=?", (record["id"], decision["tick"])).fetchone()
                if previous and previous[0] != digest:
                    raise ValueError("Duplicate research decision changed")
                db.execute("INSERT OR IGNORE INTO research_decisions VALUES (?,?,?,?)", (record["id"], decision["tick"], json.dumps(canonical(decision), allow_nan=False), digest))
            db.execute("INSERT OR REPLACE INTO runs VALUES (?,?,?,?)", (record["id"], datetime.now(UTC).isoformat(), json.dumps(payload, allow_nan=False), fingerprint(payload)))
        db.close()

    async def latest(self):
        db = evidence_database(self.path)
        try:
            row = db.execute("SELECT payload,sha256 FROM runs ORDER BY updated_at DESC LIMIT 1").fetchone()
            if not row:
                return None
            value = json.loads(row[0])
            if fingerprint(value) != row[1]:
                raise ValueError("Research checkpoint checksum failed")
            return value
        finally:
            db.close()

    def decisions(self, run_id):
        db = evidence_database(self.path)
        try:
            for payload, digest in db.execute("SELECT payload,sha256 FROM research_decisions WHERE run_id=? ORDER BY tick", (run_id,)):
                value = json.loads(payload)
                if fingerprint(value) != digest:
                    raise ValueError("Research decision journal corrupt")
                yield value
        finally:
            db.close()
