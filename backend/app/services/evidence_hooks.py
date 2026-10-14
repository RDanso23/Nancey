"""Passive instrumentation. No observer is installed until Phase 14 binds a runtime."""


def encoded_arguments(args, kwargs):
    from app.services.monthly_checkpoint import encode

    return {"arguments": encode(args), "keywords": encode(kwargs)}


def observe(owner, kind, payload):
    observer = getattr(owner, "evidence_observer", None)
    if observer is not None:
        try:
            if callable(payload):
                payload = payload()
            observer(kind, payload)
        except Exception as exc:  # noqa: BLE001 - isolate observation faults from the producer
            store = getattr(getattr(observer, "__self__", None), "store", None)
            if store:
                store.fault(f"Observation boundary failed: {type(exc).__name__}")
