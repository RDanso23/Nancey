"""Authenticated append-only evidence with bounded background writes and sealed segments."""

import gzip
import hashlib
import hmac
import json
import os
import queue
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
from collections import OrderedDict
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from app.domain.monthly import canonical, fingerprint
from app.persistence.evidence import evidence_database
from app.services.historical_ingestion import atomic_json, digest_file

ZERO = "0"*64


def private_payload(value):
    value = canonical(value)
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            lower = key.lower()
            if lower.endswith(("secret", "secret_key", "api_key", "password", "access_token", "control_token", "database_url", "redis_url")) or lower in {"key", "token", "authorization", "headers"}:
                result[key] = "REDACTED"
            elif lower == "account_id" and item:
                result[key] = "account-"+fingerprint(item)[:16]
            else:
                result[key] = private_payload(item)
        return result
    if isinstance(value, list):
        return [private_payload(item) for item in value]
    return value


class ForwardStore:
    def __init__(self, root, settings, fault_sink=None):
        self.root, self.settings = Path(root) / "forward", settings
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        key = self.root / ".authentication.key"
        if not key.exists():
            try:
                fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(secrets.token_bytes(32))
                    stream.flush()
                    os.fsync(stream.fileno())
            except FileExistsError:
                pass
        self.key = key.read_bytes()
        if len(self.key) != 32:
            raise ValueError("Recording authentication key invalid")
        self.fault_sink = fault_sink
        self.metadata = None
        self._queue = queue.Queue(maxsize=settings.nancy_forward_queue_size)
        self._lock = threading.Lock()
        self._metadata_lock = threading.RLock()
        self._thread = None
        self._fault = None
        self._accepted = 0
        self._queued_bytes = 0
        self._queue_sizes = {}
        self.process_id = str(uuid4())
        self.capture_max_ns = 0

    def authenticate(self, value):
        return hmac.new(self.key, fingerprint(value).encode(), hashlib.sha256).hexdigest()

    def directory(self, session_id):
        path = (self.root / str(UUID(session_id))).resolve()
        if not path.is_relative_to(self.root.resolve()):
            raise ValueError("Recording directory escapes private root")
        return path

    def manifest(self, session_id):
        value = json.loads((self.directory(session_id) / "manifest.json").read_text())
        signature = value.pop("authentication")
        if not hmac.compare_digest(self.authenticate(value), signature):
            raise ValueError("Recording manifest authentication failed")
        return value

    def _save(self):
        with self._metadata_lock:
            directory = self.directory(self.metadata["id"])
            value = canonical(self.metadata)
            atomic_json(directory / "manifest.json", {**value, "authentication": self.authenticate(value)})

    def _budget(self):
        used = sum(p.stat().st_size for p in self.root.rglob("*") if p.is_file())
        free = shutil.disk_usage(self.root).free
        if used >= self.settings.nancy_forward_disk_budget_mb*1024**2 or free < self.settings.nancy_forward_min_free_mb*1024**2:
            raise OSError("Recording disk budget/free-space limit")
        return used

    def start(self, frozen, mode, session_id=None):
        if self._thread and self._thread.is_alive():
            raise ValueError("Recording already active")
        self._budget()
        self._fault = None
        if session_id:
            self.metadata = self.manifest(session_id)
            if self.metadata["state"] == "EXPIRED":
                raise ValueError("Recording expired; replay/resume unavailable")
            if any(self.metadata["frozen"][k] != frozen[k] for k in ("source_hash", "settings_hash")):
                raise ValueError("Recording source/configuration changed; new session required")
            if self.metadata["mode"] != mode:
                raise ValueError("Resume requires the original recording mode and explicit authorization")
            verification = self.verify(session_id)
            self.metadata.update(event_count=verification["event_count"], head=verification["head"], type_counts=verification["type_counts"], state="RECORDING", restart_gap=True)
            self.metadata["warnings"].append("Restart gap: uncommitted receipts may have been lost; original feed continuity unverified")
        else:
            session_id = str(uuid4())
            self.metadata = {"format": "forward-evidence-v1", "id": session_id, "state": "RECORDING", "mode": mode,
                "started_at": datetime.now(UTC).isoformat(), "event_count": 0, "head": ZERO, "segments": [], "active": "active.sqlite3", "frozen": private_payload(frozen), "restart_gap": False, "warnings": [], "type_counts": {}, "official_validation": "INVALID"}
            self.directory(session_id).mkdir(mode=0o700)
        self._accepted = self.metadata["event_count"]
        self._queued_bytes = 0
        self._queue_sizes.clear()
        self._queue = queue.Queue(maxsize=self.settings.nancy_forward_queue_size)
        self._save()
        self._thread = threading.Thread(target=self._writer, daemon=True, name="nancy-evidence-writer")
        self._thread.start()
        self.emit("recorder.start" if not self.metadata["restart_gap"] else "recorder.restart_gap", {"mode": mode, "process_id": self.process_id})
        return session_id

    def fault(self, reason):
        if not self._fault:
            self._fault = reason
            if self.metadata:
                with self._metadata_lock:
                    self.metadata["state"] = "FAULT"
                    self.metadata["warnings"].append(reason)
                    try:
                        self._save()
                    except OSError:
                        pass
            if self.fault_sink:
                self.fault_sink(reason)

    def emit(self, kind, payload, scope=None):
        if not self.metadata or self.metadata["state"] != "RECORDING":
            return None
        with self._lock:
            try:
                reception = datetime.now(UTC).isoformat()
                monotonic = time.monotonic_ns()
                clean = private_payload(payload)
                size = len(json.dumps(clean, allow_nan=False))
                if size > 2*1024**2:
                    raise ValueError("Recording event exceeds bounded payload size")
                estimate = size*4+2048
                if self._queued_bytes+estimate > self.settings.nancy_forward_queue_bytes_mb*1024**2:
                    raise ValueError("Recording queue memory budget exceeded")
                self._accepted += 1
                row = {"sequence": self._accepted, "session_id": self.metadata["id"], "kind": kind, "scope": scope,
                    "event_id": f"{self.metadata['id']}:{self._accepted}", "received_at": reception,
                    "monotonic_ns": monotonic, "process_id": self.process_id, "payload": clean}
                self._queue.put_nowait(row)
                self._queue_sizes[row["sequence"]] = estimate
                self._queued_bytes += estimate
                self.capture_max_ns = max(self.capture_max_ns, time.monotonic_ns()-monotonic)
                return row["sequence"]
            except (queue.Full, ValueError, TypeError) as exc:
                self.fault(f"Recording capture failed: {type(exc).__name__}; completeness lost")
                return None

    def _seal(self, db):
        db.close()
        directory = self.directory(self.metadata["id"])
        source = directory / self.metadata["active"]
        target = directory / f"segment-{len(self.metadata['segments']):06}.sqlite3.gz"
        temporary = target.with_suffix(".tmp")
        with source.open("rb") as inp, gzip.open(temporary, "wb", compresslevel=3) as out:
            shutil.copyfileobj(inp, out, 1024*1024)
        with temporary.open("rb") as stream:
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        self.metadata["segments"].append({"path": target.name, "sha256": digest_file(target), "uncompressed_sha256": digest_file(source), "through_sequence": self.metadata["event_count"]})
        source.unlink()
        self._save()
        return evidence_database(source)

    def _writer(self):
        db = None
        try:
            db = evidence_database(self.directory(self.metadata["id"]) / self.metadata["active"])
            segment_count = db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            estimated_usage = self._budget()
            identical = OrderedDict()
            while True:
                item = self._queue.get()
                if isinstance(item, tuple):
                    action, done = item
                    db.commit()
                    self._save()
                    done.set()
                    self._queue.task_done()
                    if action == "stop":
                        break
                    continue
                with self._lock:
                    self._queued_bytes -= self._queue_sizes.pop(item["sequence"])
                estimated_usage += len(json.dumps(item["payload"]))*2+4096
                if estimated_usage >= self.settings.nancy_forward_disk_budget_mb*1024**2:
                    raise OSError("Recording storage budget exceeded")
                if item["kind"] == "market.raw":
                    identity = fingerprint(item["payload"])
                    if identity in identical:
                        item["payload"]["identical_payload_observed_before_sequence"] = identical[identity]
                    identical[identity] = item["sequence"]
                    while len(identical) > 1024:
                        identical.popitem(last=False)
                body = {**item, "payload_sha256": fingerprint(item["payload"]), "previous_sha256": self.metadata["head"]}
                digest = fingerprint(body)
                values = (item["sequence"], item["session_id"], item["kind"], item["scope"], item["event_id"], item["received_at"], item["monotonic_ns"], item["process_id"], json.dumps(item["payload"], allow_nan=False), body["payload_sha256"], body["previous_sha256"], digest, self.authenticate(body))
                with db:
                    db.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", values)
                with self._metadata_lock:
                    self.metadata["event_count"] = item["sequence"]
                    self.metadata["head"] = digest
                    self.metadata["last_received_at"] = item["received_at"]
                    counts = self.metadata["type_counts"]
                    counts[item["kind"]] = counts.get(item["kind"], 0)+1
                    if item["kind"] == "market.raw":
                        provider_kind = "market.type."+str(item["payload"].get("message", {}).get("T", "UNKNOWN"))
                        counts[provider_kind] = counts.get(provider_kind, 0)+1
                segment_count += 1
                if segment_count % 100 == 0:
                    estimated_usage = self._budget()
                    self._save()
                if segment_count >= self.settings.nancy_forward_segment_events:
                    db = self._seal(db)
                    segment_count = 0
                self._queue.task_done()
        except Exception as exc:  # noqa: BLE001 - any persistence uncertainty invalidates coverage
            self.fault(f"Recording persistence failed: {type(exc).__name__}; coverage unverified")
        finally:
            if db:
                db.close()

    def flush(self, stop=False):
        if not self._thread or not self._thread.is_alive():
            if self._fault:
                raise RuntimeError(self._fault)
            return
        done = threading.Event()
        self._queue.put(("stop" if stop else "flush", done), timeout=5)
        if not done.wait(10):
            self.fault("Recording flush timed out")
            raise RuntimeError("Recording flush timed out")
        if stop:
            self._thread.join(5)
            self.metadata["state"] = "FAULT" if self._fault else "STOPPED"
            self.metadata["stopped_at"] = datetime.now(UTC).isoformat()
            self._save()

    def events(self, session_id, scope=None, kind=None, sequence_start=None):
        metadata = self.manifest(session_id)
        directory = self.directory(session_id)
        with tempfile.TemporaryDirectory(prefix="nancy-recording-") as temporary:
            sources = []
            for segment in metadata["segments"]:
                if sequence_start is not None and segment["through_sequence"] < sequence_start:
                    continue
                archive = (directory / segment["path"]).resolve()
                if not archive.is_relative_to(directory.resolve()) or digest_file(archive) != segment["sha256"]:
                    raise ValueError("Recording segment checksum/path failed")
                path = Path(temporary) / "segment.sqlite3"
                with gzip.open(archive, "rb") as inp, path.open("wb") as out:
                    copied = 0
                    while chunk := inp.read(1024*1024):
                        copied += len(chunk)
                        if copied > self.settings.nancy_forward_disk_budget_mb*1024**2:
                            raise ValueError("Recording decompression resource budget exceeded")
                        out.write(chunk)
                if digest_file(path) != segment["uncompressed_sha256"]:
                    raise ValueError("Recording decompressed checksum failed")
                yield from self._rows(path, scope, kind, sequence_start)
            active = (directory / metadata["active"]).resolve()
            if not active.is_relative_to(directory.resolve()):
                raise ValueError("Recording active path invalid")
            if active.exists():
                sources.append(active)
            for source in sources:
                yield from self._rows(source, scope, kind, sequence_start)

    @staticmethod
    def _rows(path, scope, kind, sequence_start):
        db = sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        clauses, args = [], []
        for name, value in (("scope", scope), ("kind", kind)):
            if value is not None:
                clauses.append(name+"=?")
                args.append(value)
        if sequence_start is not None:
            clauses.append("sequence>=?")
            args.append(sequence_start)
        where = " WHERE "+" AND ".join(clauses) if clauses else ""
        try:
            for row in db.execute("SELECT * FROM events"+where+" ORDER BY sequence", args):
                result = dict(row)
                result["payload"] = json.loads(result["payload"])
                yield result
        finally:
            db.close()

    def verify(self, session_id):
        metadata = self.manifest(session_id)
        if metadata["state"] == "EXPIRED":
            raise ValueError("Raw recording expired; integrity/replay unavailable")
        head, count, monotonic, types = ZERO, 0, {}, {}
        for row in self.events(session_id):
            signature = row.pop("authentication")
            digest = row.pop("sha256")
            if row["session_id"] != session_id or row["sequence"] != count+1 or row["previous_sha256"] != head or fingerprint(row["payload"]) != row["payload_sha256"] or fingerprint(row) != digest or not hmac.compare_digest(self.authenticate(row), signature):
                raise ValueError("Recording sequence/checksum/authentication failed")
            stamp = datetime.fromisoformat(row["received_at"])
            if stamp.tzinfo is None or row["monotonic_ns"] <= monotonic.get(row["process_id"], -1):
                raise ValueError("Recording receipt ordering invalid")
            monotonic[row["process_id"]] = row["monotonic_ns"]
            head, count = digest, count+1
            types[row["kind"]] = types.get(row["kind"], 0)+1
        if metadata["state"] == "STOPPED" and (count != metadata["event_count"] or head != metadata["head"]):
            raise ValueError("Sealed recording head/count mismatch")
        return {"integrity": "VERIFIED", "event_count": count, "head": head, "type_counts": types, "continuity": "PARTIAL" if metadata.get("restart_gap") or metadata["warnings"] else "PARTIAL_UNTIL_PROVIDER_COVERAGE_PROVEN"}

    def retain(self, session_id):
        metadata = self.manifest(session_id)
        if metadata["state"] != "STOPPED" or self.metadata and self.metadata["id"] == session_id and self._thread and self._thread.is_alive():
            raise ValueError("Cannot prune an active/unsealed recording")
        metadata.update(state="EXPIRED", warnings=[*metadata["warnings"], "Raw recording removed by explicit retention action; replay unavailable"])
        for path in self.directory(session_id).iterdir():
            if path.name != "manifest.json":
                path.unlink()
        atomic_json(self.directory(session_id)/"manifest.json", {**metadata, "authentication": self.authenticate(metadata)})
