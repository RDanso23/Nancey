from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def replace(path: str, old: str, new: str, *, count: int = 1) -> None:
    target = ROOT / path
    text = target.read_text()
    found = text.count(old)
    if found < count:
        raise RuntimeError(f"Expected at least {count} match(es) in {path}, found {found}: {old[:100]!r}")
    target.write_text(text.replace(old, new, count))


def insert_after(path: str, anchor: str, addition: str) -> None:
    replace(path, anchor, anchor + addition)


# Persist a dedicated control-plane credential without reusing signing/application secrets.
insert_after(
    "backend/app/config.py",
    '    nancy_secret_key: SecretStr = Field(default=SecretStr("change-me-before-live"))\n',
    "    nancy_control_api_key: SecretStr | None = None\n",
)

# Paper session status must carry the broker snapshot through persistence/restart.
insert_after(
    "backend/app/domain/schemas.py",
    '    last_action: str = "idle"\n\n\nclass ReplayPracticeConfig',
    "    broker_state: dict[str, Any] = Field(default_factory=dict)\n\n\nclass ReplayPracticeConfig",
)

# The replacement above intentionally consumed the class separator; normalize accidental duplicate text if present.
schemas = ROOT / "backend/app/domain/schemas.py"
text = schemas.read_text()
text = text.replace(
    '    last_action: str = "idle"\n\n\nclass ReplayPracticeConfig    broker_state: dict[str, Any] = Field(default_factory=dict)\n\n\nclass ReplayPracticeConfig',
    '    last_action: str = "idle"\n    broker_state: dict[str, Any] = Field(default_factory=dict)\n\n\nclass ReplayPracticeConfig',
)
# If the generic insert produced the expected direct concatenation variant, fix it too.
text = text.replace(
    '    last_action: str = "idle"\n\n\nclass ReplayPracticeConfig    broker_state',
    '    last_action: str = "idle"\n    broker_state',
)
schemas.write_text(text)

# Broker snapshot includes P/L period anchors so restart cannot reset drawdown/P&L windows.
replace(
    "backend/app/adapters/broker/paper.py",
    '            "peak_equity": self.peak_equity,\n        }\n',
    '            "peak_equity": self.peak_equity,\n'
    '            "day_key": self._day_key.isoformat(),\n'
    '            "week_key": list(self._week_key),\n'
    '            "month_key": list(self._month_key),\n'
    '            "day_start_equity": self._day_start_equity,\n'
    '            "week_start_equity": self._week_start_equity,\n'
    '            "month_start_equity": self._month_start_equity,\n'
    '        }\n',
)
replace(
    "backend/app/adapters/broker/paper.py",
    '        self.peak_equity = float(state.get("peak_equity") or self.account.equity or self.starting_equity)\n',
    '        self.peak_equity = float(state.get("peak_equity") or self.account.equity or self.starting_equity)\n'
    '        day_key = state.get("day_key")\n'
    '        if isinstance(day_key, str):\n'
    '            self._day_key = datetime.fromisoformat(day_key).date()\n'
    '        week_key = state.get("week_key")\n'
    '        if isinstance(week_key, (list, tuple)) and len(week_key) == 2:\n'
    '            self._week_key = (int(week_key[0]), int(week_key[1]))\n'
    '        month_key = state.get("month_key")\n'
    '        if isinstance(month_key, (list, tuple)) and len(month_key) == 2:\n'
    '            self._month_key = (int(month_key[0]), int(month_key[1]))\n'
    '        self._day_start_equity = float(state.get("day_start_equity", self._day_start_equity))\n'
    '        self._week_start_equity = float(state.get("week_start_equity", self._week_start_equity))\n'
    '        self._month_start_equity = float(state.get("month_start_equity", self._month_start_equity))\n',
)

# Persist and recover paper broker state, including cash, orders, realized P/L and anchors.
replace(
    "backend/app/persistence/journal.py",
    '            risk_events=list(payload.get("risk_events", [])),\n            last_action=str(payload.get("last_action", "restored")),\n',
    '            risk_events=list(payload.get("risk_events", [])),\n'
    '            last_action=str(payload.get("last_action", "restored")),\n'
    '            broker_state=dict(payload.get("broker_state") or {}),\n',
)
replace(
    "backend/app/services/paper_session.py",
    '        restored_positions = await self.repository.open_positions()\n        if latest:\n',
    '        restored_positions = await self.repository.open_positions()\n'
    '        if latest and latest.broker_state:\n'
    '            self.broker.restore_state(latest.broker_state)\n'
    '        if latest:\n',
)
replace(
    "backend/app/services/paper_session.py",
    '    async def _save_status(self, account: AccountSnapshot) -> None:\n        self.status.realized_pnl = account.realized_pnl\n',
    '    async def _save_status(self, account: AccountSnapshot) -> None:\n'
    '        self.status.broker_state = self.broker.snapshot_state()\n'
    '        self.status.realized_pnl = account.realized_pnl\n',
)

# Secure mutation endpoints outside local development and optionally in development when a key is set.
main_path = ROOT / "backend/app/main.py"
main = main_path.read_text()
main = main.replace(
    "from contextlib import asynccontextmanager\n\nimport structlog\nfrom fastapi import FastAPI\n",
    "from contextlib import asynccontextmanager\nimport secrets\n\nimport structlog\nfrom fastapi import FastAPI, Request\nfrom fastapi.responses import JSONResponse\n",
    1,
)
main = main.replace(
    '    settings = get_settings()\n    async with engine.begin() as connection:\n',
    '    settings = get_settings()\n'
    '    if settings.nancy_env.lower() != "development" and not settings.nancy_control_api_key:\n'
    '        raise RuntimeError("NANCY_CONTROL_API_KEY is required outside development")\n'
    '    async with engine.begin() as connection:\n',
    1,
)
anchor = '''app = FastAPI(
    title="Full Nancy API",
    description="Adaptive AI trading platform API. Defaults to paper trading and basic data.",
    version="0.1.0",
    lifespan=lifespan,
)
'''
middleware = '''app = FastAPI(
    title="Full Nancy API",
    description="Adaptive AI trading platform API. Defaults to paper trading and basic data.",
    version="0.1.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def protect_control_plane(request: Request, call_next):
    settings = get_settings()
    is_mutation = request.method.upper() in {"POST", "PUT", "PATCH", "DELETE"}
    is_control_api = request.url.path.startswith("/api/")
    configured_key = settings.nancy_control_api_key
    auth_required = settings.nancy_env.lower() != "development" or configured_key is not None
    if is_mutation and is_control_api and auth_required:
        if configured_key is None:
            return JSONResponse(status_code=503, content={"detail": "Control API authentication is not configured"})
        supplied = request.headers.get("X-Nancy-Control-Key", "")
        expected = configured_key.get_secret_value()
        if not supplied or not secrets.compare_digest(supplied, expected):
            return JSONResponse(status_code=401, content={"detail": "Invalid or missing control API key"})
    return await call_next(request)
'''
if anchor not in main:
    raise RuntimeError("FastAPI app anchor not found")
main = main.replace(anchor, middleware, 1)
main_path.write_text(main)

# Document the control key configuration without providing a real credential.
env_path = ROOT / ".env.example"
env = env_path.read_text()
if "NANCY_CONTROL_API_KEY=" not in env:
    env = env.replace("NANCY_ENV=development\n", "NANCY_ENV=development\nNANCY_CONTROL_API_KEY=\n", 1)
env_path.write_text(env)

# Regression tests: broker state restoration must preserve cash and P/L anchors.
test_path = ROOT / "tests/backend/test_restart_and_api_hardening.py"
test_path.write_text('''from datetime import UTC, datetime, timedelta\n\nfrom app.adapters.broker.paper import PaperBroker\nfrom app.config import Settings\n\n\ndef test_paper_broker_snapshot_restores_period_anchors_and_cash():\n    now = [datetime(2026, 8, 17, 14, tzinfo=UTC)]\n    broker = PaperBroker(starting_equity=2000, now_provider=lambda: now[0])\n    broker.account.cash = 2100\n    # Establish +$100 day/week/month P&L before snapshot.\n    account = __import__("asyncio").run(broker.get_account())\n    assert account.day_pnl == 100\n    state = broker.snapshot_state()\n\n    restored = PaperBroker(starting_equity=2000, now_provider=lambda: now[0])\n    restored.restore_state(state)\n    account = __import__("asyncio").run(restored.get_account())\n    assert account.cash == 2100\n    assert account.day_pnl == 100\n    assert account.week_pnl == 100\n    assert account.month_pnl == 100\n\n    now[0] += timedelta(days=1)\n    account = __import__("asyncio").run(restored.get_account())\n    assert account.day_pnl == 0\n    assert account.week_pnl == 100\n    assert account.month_pnl == 100\n\n\ndef test_control_api_key_is_optional_only_in_development():\n    dev = Settings(nancy_env="development", nancy_control_api_key=None)\n    assert dev.nancy_control_api_key is None\n    prod = Settings(nancy_env="production", nancy_control_api_key="test-control-key")\n    assert prod.nancy_control_api_key is not None\n''')

# Remove one-time patch machinery before the validated commit.
Path(__file__).unlink()
workflow = ROOT / ".github/workflows/apply-restart-api-hardening.yml"
if workflow.exists():
    workflow.unlink()

print("restart and API hardening applied")
