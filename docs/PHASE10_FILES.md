# Phase 10 File Manifest

New functionality is concentrated in the autonomous supervisor, verified paper adapter,
control persistence, serialized execution, paper session, API and Paper Auto UI.
Several otherwise unchanged modules received import/unused-noqa fixes required by the
repository lint settings. Screenshot artifacts contain local demo accounts only.

- `.env.example`
- `.gitignore`
- `README.md`
- `backend/app/adapters/broker/alpaca.py`
- `backend/app/adapters/broker/alpaca_paper.py`
- `backend/app/adapters/broker/paper.py`
- `backend/app/adapters/market_data/alpaca.py`
- `backend/app/adapters/market_data/replay.py`
- `backend/app/api/routes.py`
- `backend/app/config.py`
- `backend/app/domain/autonomy.py`
- `backend/app/domain/risk.py`
- `backend/app/domain/schemas.py`
- `backend/app/domain/strategy_guard.py`
- `backend/app/domain/validation.py`
- `backend/app/main.py`
- `backend/app/persistence/autonomy.py`
- `backend/app/persistence/database.py`
- `backend/app/persistence/execution_lease.py`
- `backend/app/persistence/journal.py`
- `backend/app/persistence/models.py`
- `backend/app/services/after_hours_lab.py`
- `backend/app/services/alpha_discovery.py`
- `backend/app/services/alpha_realtime.py`
- `backend/app/services/alpha_runtime.py`
- `backend/app/services/alpha_traders.py`
- `backend/app/services/autonomy.py`
- `backend/app/services/market_clock.py`
- `backend/app/services/paper_session.py`
- `backend/app/services/realtime_event_brain.py`
- `backend/app/services/serialization.py`
- `backend/app/services/trading_engine.py`
- `backend/migrations/005_autonomous_control.sql`
- `backend/pyproject.toml`
- `docs/PHASE10_AUTONOMY.md`
- `docs/PHASE10_FILES.md`
- `docs/phase10-desktop.png`
- `docs/phase10-mobile.png`
- `frontend/app/autonomy.test.ts`
- `frontend/app/autonomy.ts`
- `frontend/app/components/AutonomyPanel.tsx`
- `frontend/app/globals.css`
- `frontend/app/page.tsx`
- `frontend/next-env.d.ts`
- `frontend/next.config.ts`
- `frontend/package-lock.json`
- `frontend/package.json`
- `frontend/playwright.config.ts`
- `frontend/tests/autonomy.spec.ts`
- `frontend/vitest.config.mts`
- `pytest.ini`
- `tests/backend/conftest.py`
- `tests/backend/test_alpaca_paper_phase10.py`
- `tests/backend/test_alpha_calibration.py`
- `tests/backend/test_alpha_discovery.py`
- `tests/backend/test_alpha_profit_v4.py`
- `tests/backend/test_autonomous_phase10.py`
- `tests/backend/test_autonomy_api.py`
- `tests/backend/test_paper_session_v02.py`
- `tests/backend/test_parallel_brain.py`
- `tests/backend/test_real_historical_replay.py`
- `tests/backend/test_realtime_event_brain.py`
- `tests/backend/test_validation_system.py`
