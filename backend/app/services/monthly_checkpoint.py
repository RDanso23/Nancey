"""Restricted JSON state codec. Never pickle or import types named by an archive."""

from collections import Counter, defaultdict, deque
from dataclasses import fields, is_dataclass
from datetime import date, datetime
from enum import Enum

from pydantic import BaseModel

from app.domain import enums, schemas
from app.services.alpha_brain import AlphaAssessment, CatalystEvent, ExitPlan, SetupStats
from app.services.alpha_calibration import ShadowObservation
from app.services.alpha_discovery import EdgeProfile, EdgeStats

TYPES = {cls.__name__: cls for module in (schemas, enums) for cls in vars(module).values() if isinstance(cls, type) and (issubclass(cls, (BaseModel, Enum)))}
TYPES.update({cls.__name__: cls for cls in (AlphaAssessment, CatalystEvent, ExitPlan, SetupStats, ShadowObservation, EdgeProfile, EdgeStats)})

EXCLUDED = {
    "alpha": {"settings"},
    "scanner": {"market_data", "strategies", "trend_engine", "chart_engine", "scorer", "composite_engine", "market_clock", "settings", "alpha"},
    "trader": {"settings", "broker", "market_data", "scanner", "risk", "execution", "repository", "analytics", "now", "_task", "_state_lock", "system_blockers", "strategy_policy", "entry_schedule", "event_sink", "execution_check", "alpha"},
    "journal": {"now"},
}


def encode(value):
    if isinstance(value, Enum):
        return {"type": value.__class__.__name__, "value": value.value}
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (datetime, date)):
        return {"type": type(value).__name__, "value": value.isoformat()}
    if isinstance(value, BaseModel):
        return {"type": type(value).__name__, "value": value.model_dump(mode="json")}
    if is_dataclass(value):
        return {"type": type(value).__name__, "fields": {f.name: encode(getattr(value, f.name)) for f in fields(value)}}
    if isinstance(value, defaultdict):
        factory = value.default_factory
        if factory is int:
            name = "int"
        elif factory in (SetupStats, EdgeStats):
            name = factory.__name__
        elif not value or isinstance(next(iter(value.values())), deque):
            name = "catalyst_deque"
        else:
            raise ValueError("Unsupported checkpoint default factory")
        return {"type": "defaultdict", "factory": name, "items": [[encode(k), encode(v)] for k, v in value.items()]}
    if isinstance(value, Counter):
        return {"type": "Counter", "items": [[encode(k), encode(v)] for k, v in value.items()]}
    if isinstance(value, dict):
        return {"type": "dict", "items": [[encode(k), encode(v)] for k, v in value.items()]}
    if isinstance(value, (list, tuple, set, deque)):
        return {"type": type(value).__name__, "items": [encode(v) for v in value], **({"maxlen": value.maxlen} if isinstance(value, deque) else {})}
    raise ValueError(f"Unsupported checkpoint value: {type(value).__name__}")


def decode(value):
    if not isinstance(value, dict):
        return value
    name = value["type"]
    if name in {"date", "datetime"}:
        return (datetime if name == "datetime" else date).fromisoformat(value["value"])
    if name in {"dict", "Counter", "defaultdict"}:
        items = [(decode(k), decode(v)) for k, v in value["items"]]
        if name == "defaultdict":
            factory = {"int": int, "SetupStats": SetupStats, "EdgeStats": EdgeStats, "catalyst_deque": lambda: deque(maxlen=50)}[value["factory"]]
            return defaultdict(factory, items)
        return (Counter if name == "Counter" else dict)(dict(items))
    if name in {"list", "tuple", "set", "deque"}:
        items = [decode(v) for v in value["items"]]
        if name == "deque":
            return deque(items, maxlen=value["maxlen"])
        return {"list": list, "tuple": tuple, "set": set}[name](items)
    cls = TYPES[name]  # explicit allowlist; no arbitrary module imports
    if issubclass(cls, BaseModel):
        return cls.model_validate(value["value"])
    if issubclass(cls, Enum):
        return cls(value["value"])
    return cls(**{k: decode(v) for k, v in value["fields"].items()})


def capture(component, name):
    return encode({k: v for k, v in vars(component).items() if k not in EXCLUDED[name]})


def restore(component, name, state):
    fields = decode(state)
    if not isinstance(fields, dict) or EXCLUDED[name] & fields.keys():
        raise ValueError("Checkpoint attempts to replace service dependencies")
    missing = set(vars(component)) - EXCLUDED[name] - fields.keys()
    if missing:
        raise ValueError(f"Checkpoint missing component fields: {sorted(missing)}")
    vars(component).update(fields)
