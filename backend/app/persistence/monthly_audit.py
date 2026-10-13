"""Versioned historical-only disk journal. A crash can discard uncheckpointed writes."""

import hashlib
import json
import sqlite3
from collections.abc import Mapping

from app.domain.enums import JournalDecision
from app.domain.performance import _composite_key, opportunity_accounting
from app.domain.schemas import TradeJournalEntry
from app.persistence.monthly import MonthlyDecisionJournal
from app.services.monthly_checkpoint import decode, encode


class DiskEntries(Mapping):
    def __init__(self, journal):
        self.journal = journal

    def __getitem__(self, key):
        if key in self.journal.pending_entries:
            return self.journal.pending_entries[key].model_copy(deep=True)
        db = self.journal.connect()
        try:
            row = db.execute("SELECT payload FROM entries WHERE id=? AND revision<=? ORDER BY revision DESC LIMIT 1", (key, self.journal.revision)).fetchone()
            if row is None:
                raise KeyError(key)
            return TradeJournalEntry.model_validate_json(row[0])
        finally:
            db.close()

    def __iter__(self):
        db = self.journal.connect()
        try:
            for row in db.execute("SELECT DISTINCT id FROM entries WHERE revision<=?", (self.journal.revision,)):
                yield row[0]
            for key in self.journal.pending_entries:
                if not db.execute("SELECT 1 FROM entries WHERE id=? AND revision<=? LIMIT 1", (key, self.journal.revision)).fetchone():
                    yield key
        finally:
            db.close()

    def __len__(self):
        return sum(1 for _ in self)


class DiskMonthlyDecisionJournal(MonthlyDecisionJournal):
    def __init__(self, now, path):
        super().__init__(now)
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.revision, self.head = 0, "0" * 64
        self.pending_entries = {}
        self.entries = DiskEntries(self)
        self.counts = opportunity_accounting([]).model_dump()
        self.pending_buckets = {}
        db = self.connect()
        try:
            db.executescript("CREATE TABLE IF NOT EXISTS entries (id TEXT,revision INTEGER,payload TEXT,composite_key TEXT,executed INTEGER, PRIMARY KEY(id,revision)); CREATE INDEX IF NOT EXISTS entry_composite ON entries(composite_key,revision,id); CREATE TABLE IF NOT EXISTS heads (revision INTEGER PRIMARY KEY,sha256 TEXT); CREATE TABLE IF NOT EXISTS buckets (key TEXT PRIMARY KEY,payload TEXT); CREATE TABLE IF NOT EXISTS current_entries (id TEXT PRIMARY KEY,payload TEXT,timestamp TEXT,session_id TEXT,executed INTEGER); CREATE INDEX IF NOT EXISTS current_time ON current_entries(timestamp); CREATE INDEX IF NOT EXISTS current_executed ON current_entries(executed);")
        finally:
            db.close()

    def connect(self):
        db = sqlite3.connect(self.path)
        db.execute("PRAGMA cache_size=-2048")
        db.execute("PRAGMA temp_store=FILE")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @staticmethod
    def contribution(bucket):
        return {"raw_strategy_detections": bucket["raw"], "duplicate_correlated_signals_suppressed": bucket["suppressed"], "composite_opportunities_created": 1, "composite_opportunities_evaluated": 1, "composite_opportunities_rejected": int(bucket["rejected"] and not bucket["approved"]), "approved_opportunities": int(bucket["approved"]), "executed_trades": int(bucket["executed"])}

    @staticmethod
    def bucket_for(entry):
        raw = entry.scanner_context.get("raw_strategy_signals", [])
        raw = raw if isinstance(raw, list) else []
        families = {str(s["family"]) for s in raw if isinstance(s, dict) and s.get("family")}
        count = len(raw) if raw else 1
        return {"raw": count, "suppressed": max(0, count - len(families)) if families else 0, "rejected": entry.decision == JournalDecision.REJECTED, "approved": entry.decision in {JournalDecision.APPROVED, JournalDecision.ENTERED, JournalDecision.MANAGED, JournalDecision.EXITED}, "executed": entry.decision == JournalDecision.EXITED}

    async def append_journal(self, entry):
        entry.scanner_context["mode"] = "monthly_historical"
        key = json.dumps(_composite_key(entry))
        db = self.connect()
        try:
            row = db.execute("SELECT payload FROM buckets WHERE key=?", (key,)).fetchone()
            entries = {e.id: e for e in self.pending_entries.values() if json.dumps(_composite_key(e)) == key}
            entries[entry.id] = entry
            for payload, in db.execute("SELECT e.payload FROM entries e JOIN (SELECT id,MAX(revision) revision FROM entries WHERE composite_key=? AND revision<=? GROUP BY id) latest USING(id,revision)", (key, self.revision)):
                existing = TradeJournalEntry.model_validate_json(payload)
                entries.setdefault(existing.id, existing)
        finally:
            db.close()
        prior = self.pending_buckets.get(key) or (json.loads(row[0]) if row else None)
        bucket = self.bucket_for(entry)
        for existing in entries.values():
            value = self.bucket_for(existing)
            bucket = {k: max(bucket[k], value[k]) for k in bucket}
        if prior:
            for name, value in self.contribution(prior).items():
                self.counts[name] -= value
        for name, value in self.contribution(bucket).items():
            self.counts[name] += value
        self.pending_buckets[key] = bucket
        self.pending_entries[entry.id] = entry.model_copy(deep=True)
        return entry

    async def list_journal(self, session_id=None, limit=100):
        # Called after flush by the controller. Pending entries are included for trader reads.
        rows = list(self.pending_entries.values())
        db = self.connect()
        try:
            query = "SELECT payload FROM current_entries"
            args = []
            if session_id is not None:
                query += " WHERE session_id=?"
                args.append(session_id)
            query += " ORDER BY timestamp DESC LIMIT ?"
            args.append(limit)
            for row in db.execute(query, args):
                entry = TradeJournalEntry.model_validate_json(row[0])
                if entry.id not in self.pending_entries:
                    rows.append(entry)
        finally:
            db.close()
        rows = [e for e in rows if session_id is None or e.session_id == session_id]
        return sorted(rows, key=lambda e: e.timestamp, reverse=True)[:limit]

    def performance_entries(self):
        result = {k: e for k, e in self.pending_entries.items() if e.actual_fill}
        db = self.connect()
        try:
            for row in db.execute("SELECT id,payload FROM current_entries WHERE executed=1"):
                if row[0] not in self.pending_entries:
                    result[row[0]] = TradeJournalEntry.model_validate_json(row[1])
        finally:
            db.close()
        return list(result.values())

    def accounting(self):
        return self.counts.copy()

    async def append_equity(self, session_id, point):
        curve = self.curves.setdefault(session_id, [])
        if curve and curve[-1].timestamp.replace(second=0, microsecond=0) == point.timestamp.replace(second=0, microsecond=0):
            curve[-1] = point
        else:
            curve.append(point)

    def flush(self):
        if not self.pending_entries:
            return
        revision = self.revision + 1
        digest = hashlib.sha256(self.head.encode())
        db = self.connect()
        try:
            with db:
                for key, entry in sorted(self.pending_entries.items()):
                    payload = entry.model_dump_json()
                    digest.update(key.encode() + b"\0" + payload.encode() + b"\0")
                    db.execute("INSERT INTO entries VALUES (?,?,?,?,?)", (key, revision, payload, json.dumps(_composite_key(entry)), int(bool(entry.actual_fill and entry.actual_fill.get("filled_qty", 0) > 0))))
                    db.execute("INSERT OR REPLACE INTO current_entries VALUES (?,?,?,?,?)", (key, payload, entry.timestamp.isoformat(), entry.session_id, int(bool(entry.actual_fill and entry.actual_fill.get("filled_qty", 0) > 0))))
                for key, bucket in self.pending_buckets.items():
                    db.execute("INSERT OR REPLACE INTO buckets VALUES (?,?)", (key, json.dumps(bucket)))
                db.execute("INSERT INTO heads VALUES (?,?)", (revision, digest.hexdigest()))
        finally:
            db.close()
        self.head, self.revision = digest.hexdigest(), revision
        self.pending_entries.clear()
        self.pending_buckets.clear()

    def snapshot(self):
        self.flush()
        fields = {k: v for k, v in vars(self).items() if k not in {"now", "path", "entries", "pending_entries", "pending_buckets"}}
        return {"storage": "versioned-disk-v1", "state": encode(fields)}

    def restore_snapshot(self, snapshot):
        if snapshot.get("storage") != "versioned-disk-v1":
            raise ValueError("Unsupported historical journal checkpoint")
        state = decode(snapshot["state"])
        if set(state) != {"sessions", "positions", "curves", "reports", "revision", "head", "counts"}:
            raise ValueError("Historical journal checkpoint fields changed")
        revision = state["revision"]
        if not isinstance(revision, int) or revision < 0:
            raise ValueError("Invalid historical journal revision")
        db = self.connect()
        try:
            head = "0" * 64
            for version, expected in db.execute("SELECT revision,sha256 FROM heads WHERE revision<=? ORDER BY revision", (revision,)):
                digest = hashlib.sha256(head.encode())
                for key, payload in db.execute("SELECT id,payload FROM entries WHERE revision=? ORDER BY id", (version,)):
                    digest.update(key.encode() + b"\0" + payload.encode() + b"\0")
                head = digest.hexdigest()
                if head != expected:
                    raise ValueError("Historical journal checksum chain failed")
            if head != state["head"]:
                raise ValueError("Historical journal checkpoint revision missing")
            with db:
                db.execute("DELETE FROM entries WHERE revision>?", (revision,))
                db.execute("DELETE FROM heads WHERE revision>?", (revision,))
                db.execute("DELETE FROM buckets")
                db.execute("DELETE FROM current_entries")
                db.execute("INSERT INTO current_entries SELECT e.id,e.payload,json_extract(e.payload,'$.timestamp'),json_extract(e.payload,'$.session_id'),e.executed FROM entries e JOIN (SELECT id,MAX(revision) revision FROM entries GROUP BY id) latest USING(id,revision)")
            # Accurate family accounting is reconstructed one entry at a time, not a month-sized dict.
            self.revision = revision
            self.counts = opportunity_accounting([]).model_dump()
            # Restore counts from the verified checkpoint; composite buckets are rebuilt below.
            for payload, in db.execute("SELECT e.payload FROM entries e JOIN (SELECT id,MAX(revision) revision FROM entries GROUP BY id) latest USING(id,revision)"):
                entry = TradeJournalEntry.model_validate_json(payload)
                key = json.dumps(_composite_key(entry))
                row = db.execute("SELECT payload FROM buckets WHERE key=?", (key,)).fetchone()
                bucket = self.bucket_for(entry)
                if row:
                    prior = json.loads(row[0])
                    for name, value in self.contribution(prior).items():
                        self.counts[name] -= value
                    bucket = {k: max(prior[k], bucket[k]) for k in bucket}
                for name, value in self.contribution(bucket).items():
                    self.counts[name] += value
                db.execute("INSERT OR REPLACE INTO buckets VALUES (?,?)", (key, json.dumps(bucket)))
            db.commit()
            if self.counts != state["counts"]:
                raise ValueError("Historical composite counts failed reconciliation")
        finally:
            db.close()
        vars(self).update(state)
