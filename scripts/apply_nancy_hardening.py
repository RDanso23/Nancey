from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def replace(path: str, old: str, new: str, *, count: int | None = None) -> None:
    target = ROOT / path
    text = target.read_text()
    found = text.count(old)
    if found == 0:
        raise RuntimeError(f"Expected patch pattern not found in {path}: {old[:120]!r}")
    if count is not None and found != count:
        raise RuntimeError(f"Expected {count} matches in {path}, found {found}: {old[:120]!r}")
    target.write_text(text.replace(old, new))


def insert_after(path: str, anchor: str, addition: str) -> None:
    replace(path, anchor, anchor + addition, count=1)


# 1) Configuration: bounded exceptional >4-trade gate.
insert_after(
    "backend/app/config.py",
    "    nancy_max_trades_per_day: int = 4\n",
    "    nancy_max_exceptional_trades_per_day: int = 2\n"
    "    nancy_exceptional_trade_min_expected_reward_usd: float = 500.0\n",
)

# 2) Base opportunity carries confirmations explicitly; missing evidence defaults to zero.
insert_after(
    "backend/app/domain/schemas.py",
    "    high_conviction_candidate: bool = False\n",
    "    independent_confirmation_count: int = 0\n",
)

# 3) Real Alpaca paper/basic data is fail-closed once credentials are configured.
replace(
    "backend/app/adapters/market_data/alpaca.py",
    "            except httpx.HTTPError:\n                pass\n        return self._demo_quote(symbol)\n",
    "            except httpx.HTTPError as exc:\n"
    "                raise RuntimeError(\n"
    "                    f\"Alpaca real quote request failed for {symbol}; demo fallback is disabled when credentials are configured.\"\n"
    "                ) from exc\n"
    "            raise RuntimeError(\n"
    "                f\"Alpaca real quote response for {symbol} did not contain a usable bid/ask; demo fallback is disabled.\"\n"
    "            )\n"
    "        return self._demo_quote(symbol)\n",
    count=1,
)
replace(
    "backend/app/adapters/market_data/alpaca.py",
    "            except httpx.HTTPError:\n                pass\n        return self._demo_bars(symbol, limit)\n",
    "            except httpx.HTTPError as exc:\n"
    "                raise RuntimeError(\n"
    "                    f\"Alpaca real bars request failed for {symbol}; demo fallback is disabled when credentials are configured.\"\n"
    "                ) from exc\n"
    "            raise RuntimeError(\n"
    "                f\"Alpaca real bars response for {symbol} was empty; demo fallback is disabled.\"\n"
    "            )\n"
    "        return self._demo_bars(symbol, limit)\n",
    count=1,
)
replace(
    "backend/app/adapters/market_data/alpaca.py",
    "            except httpx.HTTPError:\n                pass\n        return DEFAULT_SYMBOLS\n",
    "            except httpx.HTTPError as exc:\n"
    "                raise RuntimeError(\n"
    "                    \"Alpaca tradable-symbol request failed; default-symbol fallback is disabled when credentials are configured.\"\n"
    "                ) from exc\n"
    "            raise RuntimeError(\n"
    "                \"Alpaca returned no tradable symbols; default-symbol fallback is disabled when credentials are configured.\"\n"
    "            )\n"
    "        return DEFAULT_SYMBOLS\n",
    count=1,
)

# 4) Risk math: concentration is largest single position, sectors are dollar-weighted,
#    HC evidence defaults fail closed, and >4 entries require a $500+ risk-adjusted edge.
replace(
    "backend/app/domain/risk.py",
    "        exposure = sum(abs(p.qty * p.market_price) for p in positions)\n"
    "        concentration = exposure / equity if equity else 0\n"
    "        sectors = Counter(p.sector or \"unknown\" for p in positions)\n"
    "        top_sector_count = sectors.most_common(1)[0][1] if sectors else 0\n"
    "        sector_concentration = top_sector_count / len(positions) if positions else 0\n",
    "        position_exposures = [abs(p.qty * p.market_price) for p in positions]\n"
    "        exposure = sum(position_exposures)\n"
    "        largest_position_exposure = max(position_exposures, default=0.0)\n"
    "        concentration = largest_position_exposure / equity if equity else 0\n"
    "        sector_exposures: dict[str, float] = {}\n"
    "        for position in positions:\n"
    "            sector = position.sector or sector_for_symbol(position.symbol)\n"
    "            sector_exposures[sector] = sector_exposures.get(sector, 0.0) + abs(\n"
    "                position.qty * position.market_price\n"
    "            )\n"
    "        top_sector_exposure = max(sector_exposures.values(), default=0.0)\n"
    "        sector_concentration = top_sector_exposure / equity if equity else 0\n",
    count=1,
)
replace(
    "backend/app/domain/risk.py",
    "        if trades_today >= self.settings.nancy_max_trades_per_day:\n"
    "            score += 35\n"
    "            blockers.append(\"Maximum trades/day reached\")\n",
    "        # Trade-frequency gating is opportunity-aware and is enforced in approve_trade().\n"
    "        # Do not inflate the generic risk meter solely because the normal daily slot count is used.\n",
    count=1,
)
replace(
    "backend/app/domain/risk.py",
    "        if max_position_value <= 0:\n            reasons.append(\"No remaining buying-power or exposure capacity\")\n",
    "        if max_position_value <= 0:\n"
    "            reasons.append(\"No remaining buying-power or exposure capacity\")\n"
    "        if trades_today >= self.settings.nancy_max_trades_per_day:\n"
    "            exceptional_limit = (\n"
    "                self.settings.nancy_max_trades_per_day\n"
    "                + self.settings.nancy_max_exceptional_trades_per_day\n"
    "            )\n"
    "            if trades_today >= exceptional_limit:\n"
    "                reasons.append(\"Maximum exceptional trades/day reached\")\n"
    "            elif not self._exceptional_trade_override_pass(\n"
    "                opportunity, snapshot, max_position_value, stop_distance_pct\n"
    "            ):\n"
    "                reasons.append(\n"
    "                    \"Maximum trades/day reached; exceptional override requires a high-conviction setup with >= $500 risk-adjusted expected reward\"\n"
    "                )\n"
    "            else:\n"
    "                expected_reward = self._risk_adjusted_expected_reward(\n"
    "                    opportunity, max_position_value, stop_distance_pct\n"
    "                )\n"
    "                approval_reasons.append(\n"
    "                    f\"Exceptional trade override passed with ${expected_reward:.2f} risk-adjusted expected reward\"\n"
    "                )\n",
    count=1,
)
replace(
    "backend/app/domain/risk.py",
    "    def _high_conviction_requirements_pass(\n",
    "    def _risk_adjusted_expected_reward(\n"
    "        self, opportunity: Opportunity, position_value: float, stop_distance_pct: float\n"
    "    ) -> float:\n"
    "        gross_target_reward = max(0.0, position_value * stop_distance_pct * 2.0)\n"
    "        raw_confidence = float(getattr(opportunity, \"confidence\", opportunity.score) or 0)\n"
    "        confidence = raw_confidence / 100.0 if raw_confidence > 1.0 else raw_confidence\n"
    "        confidence = min(max(confidence, 0.0), 1.0)\n"
    "        return gross_target_reward * confidence\n"
    "\n"
    "    def _exceptional_trade_override_pass(\n"
    "        self,\n"
    "        opportunity: Opportunity,\n"
    "        snapshot: RiskSnapshot,\n"
    "        position_value: float,\n"
    "        stop_distance_pct: float,\n"
    "    ) -> bool:\n"
    "        expected_reward = self._risk_adjusted_expected_reward(\n"
    "            opportunity, position_value, stop_distance_pct\n"
    "        )\n"
    "        return (\n"
    "            self.settings.nancy_high_conviction_enabled\n"
    "            and opportunity.high_conviction_candidate\n"
    "            and opportunity.score >= 97\n"
    "            and getattr(opportunity, \"independent_confirmation_count\", 0) >= 4\n"
    "            and not getattr(opportunity, \"conflicting_signals\", [])\n"
    "            and opportunity.trend_score >= 95\n"
    "            and opportunity.chart_score >= 85\n"
    "            and opportunity.catalyst_score >= 60\n"
    "            and opportunity.execution_score >= 90\n"
    "            and snapshot.score <= 24\n"
    "            and expected_reward >= self.settings.nancy_exceptional_trade_min_expected_reward_usd\n"
    "        )\n"
    "\n"
    "    def _high_conviction_requirements_pass(\n",
    count=1,
)
replace(
    "backend/app/domain/risk.py",
    "            and getattr(opportunity, \"independent_confirmation_count\", 4) >= 4\n",
    "            and getattr(opportunity, \"independent_confirmation_count\", 0) >= 4\n",
    count=1,
)

# 5) Validation provenance label must match the configured replay source.
replace(
    "backend/app/domain/validation.py",
    "        data_provider = (\n"
    "            \"full_market_historical_unavailable\"\n"
    "            if request.data_mode == MarketDataMode.FULL_MARKET\n"
    "            else \"basic_demo_historical\"\n"
    "        )\n",
    "        if self.settings.nancy_replay_historical_source == \"alpaca\":\n"
    "            data_provider = (\n"
    "                f\"alpaca_{self.settings.nancy_replay_alpaca_feed}_real_1min_bars_modeled_quotes\"\n"
    "            )\n"
    "        else:\n"
    "            data_provider = (\n"
    "                \"full_market_historical_unavailable\"\n"
    "                if request.data_mode == MarketDataMode.FULL_MARKET\n"
    "                else \"basic_demo_historical\"\n"
    "            )\n",
    count=1,
)

# 6) PaperBroker period P&L is anchored to actual day/week/month boundaries.
replace(
    "backend/app/adapters/broker/paper.py",
    "        self.max_fill_participation = max_fill_participation\n",
    "        self.max_fill_participation = max_fill_participation\n"
    "        now = self.now_provider()\n"
    "        self._day_key = now.date()\n"
    "        self._week_key = (now.isocalendar().year, now.isocalendar().week)\n"
    "        self._month_key = (now.year, now.month)\n"
    "        self._day_start_equity = starting_equity\n"
    "        self._week_start_equity = starting_equity\n"
    "        self._month_start_equity = starting_equity\n",
    count=1,
)
replace(
    "backend/app/adapters/broker/paper.py",
    "        self.account.realized_pnl = round(self.realized_pnl, 2)\n"
    "        self.account.unrealized_pnl = round(unrealized, 2)\n"
    "        self.account.open_pl = round(unrealized, 2)\n"
    "        self.account.day_pnl = round(self.realized_pnl + unrealized, 2)\n"
    "        self.account.week_pnl = self.account.day_pnl\n"
    "        self.account.month_pnl = self.account.day_pnl\n",
    "        self._roll_period_anchors(equity)\n"
    "        self.account.realized_pnl = round(self.realized_pnl, 2)\n"
    "        self.account.unrealized_pnl = round(unrealized, 2)\n"
    "        self.account.open_pl = round(unrealized, 2)\n"
    "        self.account.day_pnl = round(equity - self._day_start_equity, 2)\n"
    "        self.account.week_pnl = round(equity - self._week_start_equity, 2)\n"
    "        self.account.month_pnl = round(equity - self._month_start_equity, 2)\n",
    count=1,
)
replace(
    "backend/app/adapters/broker/paper.py",
    "    async def get_positions(self) -> list[Position]:\n",
    "    def _roll_period_anchors(self, equity: float) -> None:\n"
    "        now = self.now_provider()\n"
    "        day_key = now.date()\n"
    "        week_key = (now.isocalendar().year, now.isocalendar().week)\n"
    "        month_key = (now.year, now.month)\n"
    "        if day_key != self._day_key:\n"
    "            self._day_key = day_key\n"
    "            self._day_start_equity = equity\n"
    "        if week_key != self._week_key:\n"
    "            self._week_key = week_key\n"
    "            self._week_start_equity = equity\n"
    "        if month_key != self._month_key:\n"
    "            self._month_key = month_key\n"
    "            self._month_start_equity = equity\n"
    "\n"
    "    async def get_positions(self) -> list[Position]:\n",
    count=1,
)

# 7) Both paper and replay: no forced 1-share orders above cap, no hard break at four
#    before the exceptional gate, stale management quotes fail closed, stops/targets use
#    actual fill, all hard loss windows halt, and pyramids respect dollar exposure caps.
for path in ("backend/app/services/paper_session.py", "backend/app/services/replay_session.py"):
    replace(
        path,
        "        if self.status.trades_today >= self.settings.nancy_max_trades_per_day:\n            return []\n",
        "",
        count=1,
    )
    replace(
        path,
        "            if self.status.trades_today >= self.settings.nancy_max_trades_per_day:\n                break\n",
        "",
        count=1,
    )

replace(
    "backend/app/services/paper_session.py",
    "            if \"Daily hard-loss threshold reached\" in risk_snapshot.blockers:\n"
    "                await self.emergency_halt(\"Daily loss halt\")\n",
    "            hard_halts = {\n"
    "                \"Daily hard-loss threshold reached\",\n"
    "                \"Weekly hard drawdown reached\",\n"
    "                \"Monthly hard drawdown reached\",\n"
    "            }\n"
    "            triggered = next((item for item in risk_snapshot.blockers if item in hard_halts), None)\n"
    "            if triggered:\n"
    "                await self.emergency_halt(f\"Hard risk halt: {triggered}\")\n",
    count=1,
)
replace(
    "backend/app/services/replay_session.py",
    "            if \"Daily hard-loss threshold reached\" in risk_snapshot.blockers:\n"
    "                await self.emergency_halt()\n"
    "                return {\"action\": \"halted\", \"reason\": \"Daily hard-loss threshold reached\"}\n",
    "            hard_halts = {\n"
    "                \"Daily hard-loss threshold reached\",\n"
    "                \"Weekly hard drawdown reached\",\n"
    "                \"Monthly hard drawdown reached\",\n"
    "            }\n"
    "            triggered = next((item for item in risk_snapshot.blockers if item in hard_halts), None)\n"
    "            if triggered:\n"
    "                await self.emergency_halt()\n"
    "                return {\"action\": \"halted\", \"reason\": triggered}\n",
    count=1,
)

replace(
    "backend/app/services/paper_session.py",
    "        qty = max(1, int(approval.max_position_value / max(price, 1)))\n"
    "        self.status.nancy_state = NancyState.ENTERING\n",
    "        qty = int(approval.max_position_value / max(price, 1))\n"
    "        if qty <= 0:\n"
    "            journal.decision = JournalDecision.REJECTED\n"
    "            journal.rejection_reasons.append(\"Position cap is below one whole share\")\n"
    "            journal.rejection_reason_codes.append(DecisionReasonCode.EXECUTION_REJECTED)\n"
    "            await self.repository.append_journal(journal)\n"
    "            return {\"action\": \"rejected\", \"symbol\": opportunity.symbol, \"reasons\": journal.rejection_reasons}\n"
    "        self.status.nancy_state = NancyState.ENTERING\n",
    count=1,
)
replace(
    "backend/app/services/replay_session.py",
    "        qty = max(1, int(approval.max_position_value / max(price, 1)))\n"
    "        self.status.nancy_state = NancyState.ENTERING\n",
    "        qty = int(approval.max_position_value / max(price, 1))\n"
    "        if qty <= 0:\n"
    "            journal.decision = JournalDecision.REJECTED\n"
    "            journal.rejection_reasons.append(\"Position cap is below one whole share\")\n"
    "            journal.rejection_reason_codes.append(DecisionReasonCode.EXECUTION_REJECTED)\n"
    "            await self.repository.append_replay_journal(journal)\n"
    "            return {\"action\": \"rejected\", \"symbol\": opportunity.symbol, \"reasons\": journal.rejection_reasons}\n"
    "        self.status.nancy_state = NancyState.ENTERING\n",
    count=1,
)

replace(
    "backend/app/services/paper_session.py",
    "            quote = await self.market_data.get_quote(symbol)\n            self.broker.set_quote(quote)\n",
    "            quote = await self.market_data.get_quote(symbol)\n"
    "            quote_age = (utc_now() - quote.timestamp).total_seconds()\n"
    "            if quote_age > self.settings.nancy_paper_stale_quote_seconds:\n"
    "                managed.last_action = \"management_blocked_stale_quote\"\n"
    "                if \"Stale quote blocked position management\" not in self.status.risk_events:\n"
    "                    self.status.risk_events.append(\"Stale quote blocked position management\")\n"
    "                await self.repository.upsert_position(managed, self.status.session_id)\n"
    "                continue\n"
    "            self.broker.set_quote(quote)\n",
    count=1,
)
replace(
    "backend/app/services/replay_session.py",
    "            quote = await self.market_data.get_quote(symbol)\n            self.broker.set_quote(quote)\n",
    "            quote = await self.market_data.get_quote(symbol)\n"
    "            quote_age = (self.market_data.current_time() - quote.timestamp).total_seconds()\n"
    "            if quote_age > self.settings.nancy_replay_stale_quote_seconds:\n"
    "                managed.last_action = \"management_blocked_stale_quote\"\n"
    "                if \"Stale quote blocked replay position management\" not in self.status.risk_events:\n"
    "                    self.status.risk_events.append(\"Stale quote blocked replay position management\")\n"
    "                await self.repository.upsert_replay_position(managed, self.status.session_id)\n"
    "                continue\n"
    "            self.broker.set_quote(quote)\n",
    count=1,
)

# replay stale quote setting already exists implicitly in provider behavior; make it explicit.
insert_after(
    "backend/app/config.py",
    "    nancy_paper_stale_quote_seconds: float = 30.0\n",
    "    nancy_replay_stale_quote_seconds: float = 90.0\n",
)

replace(
    "backend/app/services/paper_session.py",
    "            journal.approval_reasons = approval.approval_reasons\n"
    "            await self.repository.append_journal(journal)\n"
    "            managed = ManagedPosition(\n"
    "                journal_id=journal.id,\n"
    "                symbol=opportunity.symbol,\n"
    "                qty=filled.filled_qty,\n"
    "                entry_price=filled.filled_avg_price or price,\n"
    "                current_price=filled.filled_avg_price or price,\n"
    "                stop_price=stop_price,\n"
    "                initial_stop_price=stop_price,\n"
    "                target_price=target_price,\n"
    "                trailing_stop_price=stop_price,\n"
    "                high_water_mark=filled.filled_avg_price or price,\n"
    "                low_water_mark=filled.filled_avg_price or price,\n",
    "            journal.approval_reasons = approval.approval_reasons\n"
    "            fill_entry = filled.filled_avg_price or price\n"
    "            filled_stop_price = round(fill_entry * (1 - stop_distance_pct), 2)\n"
    "            filled_target_price = round(fill_entry * (1 + stop_distance_pct * 2), 2)\n"
    "            journal.stop = filled_stop_price\n"
    "            journal.targets = [filled_target_price]\n"
    "            await self.repository.append_journal(journal)\n"
    "            managed = ManagedPosition(\n"
    "                journal_id=journal.id,\n"
    "                symbol=opportunity.symbol,\n"
    "                qty=filled.filled_qty,\n"
    "                entry_price=fill_entry,\n"
    "                current_price=fill_entry,\n"
    "                stop_price=filled_stop_price,\n"
    "                initial_stop_price=filled_stop_price,\n"
    "                target_price=filled_target_price,\n"
    "                trailing_stop_price=filled_stop_price,\n"
    "                high_water_mark=fill_entry,\n"
    "                low_water_mark=fill_entry,\n",
    count=1,
)
replace(
    "backend/app/services/replay_session.py",
    "            await self.repository.append_replay_journal(journal)\n"
    "            managed = ManagedPosition(\n"
    "                journal_id=journal.id,\n"
    "                symbol=opportunity.symbol,\n"
    "                qty=filled.filled_qty,\n"
    "                entry_price=filled.filled_avg_price or price,\n"
    "                current_price=filled.filled_avg_price or price,\n"
    "                stop_price=stop_price,\n"
    "                initial_stop_price=stop_price,\n"
    "                target_price=target_price,\n"
    "                trailing_stop_price=stop_price,\n"
    "                high_water_mark=filled.filled_avg_price or price,\n"
    "                low_water_mark=filled.filled_avg_price or price,\n",
    "            fill_entry = filled.filled_avg_price or price\n"
    "            filled_stop_price = round(fill_entry * (1 - stop_distance_pct), 2)\n"
    "            filled_target_price = round(fill_entry * (1 + stop_distance_pct * 2), 2)\n"
    "            journal.stop = filled_stop_price\n"
    "            journal.targets = [filled_target_price]\n"
    "            await self.repository.append_replay_journal(journal)\n"
    "            managed = ManagedPosition(\n"
    "                journal_id=journal.id,\n"
    "                symbol=opportunity.symbol,\n"
    "                qty=filled.filled_qty,\n"
    "                entry_price=fill_entry,\n"
    "                current_price=fill_entry,\n"
    "                stop_price=filled_stop_price,\n"
    "                initial_stop_price=filled_stop_price,\n"
    "                target_price=filled_target_price,\n"
    "                trailing_stop_price=filled_stop_price,\n"
    "                high_water_mark=fill_entry,\n"
    "                low_water_mark=fill_entry,\n",
    count=1,
)

pyramid_capacity = (
    "        positions = await self.broker.get_positions()\n"
    "        equity = max(account.equity, 1.0)\n"
    "        current_exposure = sum(abs(p.qty * p.market_price) for p in positions)\n"
    "        current_position_value = abs(managed.qty * reference_price)\n"
    "        max_concentration = (\n"
    "            self.settings.nancy_max_high_conviction_exposure_pct\n"
    "            if managed.high_conviction\n"
    "            else self.settings.nancy_max_position_concentration_pct\n"
    "        )\n"
    "        proposed_sector = sector_for_symbol(managed.symbol)\n"
    "        same_sector_exposure = sum(\n"
    "            abs(p.qty * p.market_price)\n"
    "            for p in positions\n"
    "            if (p.sector or sector_for_symbol(p.symbol)) == proposed_sector\n"
    "        )\n"
    "        add_value = min(\n"
    "            account.buying_power,\n"
    "            equity * 0.12,\n"
    "            max(0.0, equity * max_concentration - current_position_value),\n"
    "            max(0.0, equity * self.settings.nancy_max_portfolio_exposure_pct - current_exposure),\n"
    "            max(0.0, equity * self.settings.nancy_max_sector_exposure_pct - same_sector_exposure),\n"
    "        )\n"
)
for path in ("backend/app/services/paper_session.py", "backend/app/services/replay_session.py"):
    replace(
        path,
        "        add_value = min(account.buying_power, account.equity * 0.12)\n",
        pyramid_capacity,
        count=1,
    )

# 8) Existing HC regression helper must explicitly supply its four confirmations.
replace(
    "tests/backend/test_risk_v02.py",
    "    high_conviction: bool = False,\n) -> Opportunity:\n",
    "    high_conviction: bool = False,\n    confirmations: int = 4,\n) -> Opportunity:\n",
    count=1,
)
replace(
    "tests/backend/test_risk_v02.py",
    "        high_conviction_candidate=high_conviction,\n",
    "        high_conviction_candidate=high_conviction,\n        independent_confirmation_count=confirmations,\n",
    count=1,
)

# New hardening regression tests.
(ROOT / "tests/backend/test_hardening_regressions.py").write_text(
    '''from datetime import UTC, datetime, timedelta\n\nimport httpx\nimport pytest\nfrom pydantic import SecretStr\n\nfrom app.adapters.broker.paper import PaperBroker\nfrom app.adapters.market_data.alpaca import AlpacaBasicProvider\nfrom app.config import Settings\nfrom app.domain.enums import InformationStatus, SignalDirection\nfrom app.domain.risk import RiskManager\nfrom app.domain.schemas import AccountSnapshot, InformationProvenance, Opportunity, Position, Quote\n\n\ndef opportunity(*, score=98, high=True, confirmations=4, confidence=100):\n    item = Opportunity(\n        symbol="MSFT", direction=SignalDirection.LONG, score=score, trend_score=97,\n        chart_score=92, catalyst_score=90, execution_score=96, risk_meter=10,\n        high_conviction_candidate=high, independent_confirmation_count=confirmations,\n        strategy="momentum", thesis="test",\n        quote=Quote(symbol="MSFT", bid=100, ask=100.1, last=100, volume=1_000_000, avg_volume=500_000),\n        provenance=InformationProvenance(source="public", public_status=InformationStatus.PUBLIC, reliability=0.9),\n    )\n    object.__setattr__(item, "confidence", confidence)\n    return item\n\n\ndef test_risk_snapshot_concentration_is_largest_position_not_total_exposure():\n    manager = RiskManager(Settings())\n    account = AccountSnapshot(equity=2000, buying_power=1000, cash=1000)\n    positions = [\n        Position(symbol="MSFT", qty=4, avg_entry_price=100, market_price=100, sector="Technology"),\n        Position(symbol="TSLA", qty=3, avg_entry_price=100, market_price=100, sector="Consumer Discretionary"),\n    ]\n    snap = manager.snapshot(account, positions)\n    assert snap.concentration == 0.2\n\n\ndef test_missing_hc_confirmations_fail_closed():\n    manager = RiskManager(Settings())\n    account = AccountSnapshot(equity=20_000, buying_power=20_000, cash=20_000)\n    approval = manager.approve_trade(account, [], opportunity(confirmations=0), 0.04)\n    assert not approval.approved\n    assert "High-Conviction evidence requirements failed" in approval.reasons\n\n\ndef test_fifth_trade_needs_500_dollar_risk_adjusted_expected_reward():\n    manager = RiskManager(Settings())\n    small = AccountSnapshot(equity=2000, buying_power=2000, cash=2000)\n    small_approval = manager.approve_trade(small, [], opportunity(), 0.04, trades_today=4)\n    assert not small_approval.approved\n    assert any("$500" in reason for reason in small_approval.reasons)\n\n    large_settings = Settings(\n        nancy_max_high_conviction_exposure_pct=1.0,\n        nancy_max_portfolio_exposure_pct=1.0,\n        nancy_max_sector_exposure_pct=1.0,\n    )\n    large_manager = RiskManager(large_settings)\n    large = AccountSnapshot(equity=20_000, buying_power=20_000, cash=20_000)\n    large_approval = large_manager.approve_trade(large, [], opportunity(), 0.04, trades_today=4)\n    assert large_approval.approved\n    assert any("Exceptional trade override passed" in reason for reason in large_approval.approval_reasons)\n\n\n@pytest.mark.asyncio\nasync def test_configured_alpaca_failure_never_returns_demo_quote():\n    settings = Settings(\n        alpaca_paper_api_key=SecretStr("bad"),\n        alpaca_paper_secret_key=SecretStr("bad"),\n    )\n    provider = AlpacaBasicProvider(settings)\n    original = httpx.AsyncClient\n\n    class FakeClient:\n        def __init__(self, *args, **kwargs): pass\n        async def __aenter__(self): return self\n        async def __aexit__(self, *args): return None\n        async def get(self, *args, **kwargs):\n            return httpx.Response(401, request=httpx.Request("GET", "https://data.alpaca.markets/test"))\n\n    httpx.AsyncClient = FakeClient\n    try:\n        with pytest.raises(RuntimeError, match="demo fallback is disabled"):\n            await provider.get_quote("SPY")\n    finally:\n        httpx.AsyncClient = original\n\n\n@pytest.mark.asyncio\nasync def test_paper_broker_rolls_day_pnl_anchor():\n    now = [datetime(2026, 8, 17, 14, tzinfo=UTC)]\n    broker = PaperBroker(starting_equity=2000, now_provider=lambda: now[0])\n    broker.account.cash = 2100\n    account = await broker.get_account()\n    assert account.day_pnl == 100\n    now[0] += timedelta(days=1)\n    account = await broker.get_account()\n    assert account.day_pnl == 0\n''' 
)

# One-time patch machinery should not remain in the product branch.
for disposable in (
    ROOT / "scripts/apply_nancy_hardening.py",
    ROOT / ".github/workflows/apply-nancy-hardening.yml",
):
    if disposable.exists():
        disposable.unlink()

print("Nancy hardening patches applied")
