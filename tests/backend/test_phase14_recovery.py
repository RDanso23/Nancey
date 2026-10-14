import multiprocessing
import os

import pytest
from test_phase14_forward import frozen

from app.config import Settings
from app.services.forward_store import ForwardStore


def crash_after_durable_receipts(root):
    store = ForwardStore(root, Settings(_env_file=None))
    store.start(frozen(), "OBSERVATION_ONLY")
    store.emit("market.raw", {"message": {"T": "q", "t": "2026-10-14T14:00:00Z"}})
    store.flush()
    os._exit(0)  # Simulate this fixture process dying, never the user's application.


def test_process_crash_does_not_duplicate_ids_or_claim_continuity(tmp_path):
    child = multiprocessing.get_context("spawn").Process(target=crash_after_durable_receipts, args=(str(tmp_path),))
    child.start()
    child.join(20)
    assert child.exitcode == 0
    identifier = next((tmp_path/"forward").glob("*/manifest.json")).parent.name
    restored = ForwardStore(tmp_path, Settings(_env_file=None))
    assert restored.manifest(identifier)["state"] == "RECORDING"
    assert restored.verify(identifier)["event_count"] == 2
    restored.start(frozen(), "OBSERVATION_ONLY", identifier)
    restored.emit("market.raw", {"message": {"T": "q", "t": "2026-10-14T14:01:00Z"}})
    restored.flush(True)
    rows = list(restored.events(identifier))
    assert len({r["event_id"] for r in rows}) == len(rows) == 4
    assert restored.verify(identifier)["continuity"] == "PARTIAL"


def test_memory_and_disk_resource_faults_are_explicit(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, nancy_forward_queue_bytes_mb=4)
    store = ForwardStore(tmp_path, settings)
    store.start(frozen(), "OBSERVATION_ONLY")
    store.emit("large", {"value": "x"*(1024**2)})
    assert store.metadata["state"] == "FAULT"
    store.flush(True)
    another = ForwardStore(tmp_path/"disk", settings)
    monkeypatch.setattr(another, "_budget", lambda: (_ for _ in ()).throw(OSError("disk budget")))
    with pytest.raises(OSError, match="budget"):
        another.start(frozen(), "OBSERVATION_ONLY")
