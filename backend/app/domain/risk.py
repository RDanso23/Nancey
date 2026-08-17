from app.config import Settings
from app.domain.enums import DrawdownMode, RiskLevel
from app.domain.schemas import (
    AccountSnapshot,
    Opportunity,
    Position,
    RiskSnapshot,
    TradeApproval,
)


def risk_level(score: int) -> RiskLevel:
    if score <= 24:
        return RiskLevel.LOW
    if score <= 49:
        return RiskLevel.MODERATE
    if score <= 69:
        return RiskLevel.ELEVATED
    if score <= 84:
        return RiskLevel.HIGH
    return RiskLevel.CRITICAL


class RiskManager:
    def __init__(self, settings: Settings):
        self.settings = settings

    def snapshot(
        self,
        account: AccountSnapshot,
        positions: list[Position],
        trades_today: int = 0,
        system_blockers: list[str] | None = None,
    ) -> RiskSnapshot:
        del trades_today
        blockers = list(system_blockers or [])
        equity = max(account.equity, 1)
        daily_loss_remaining = (
            equity * self.settings.nancy_daily_hard_loss_pct
        ) + account.day_pnl
        weekly_drawdown_remaining = (
            equity * self.settings.nancy_weekly_hard_drawdown_pct
        ) + account.week_pnl
        monthly_drawdown_remaining = (
            equity * self.settings.nancy_monthly_hard_drawdown_pct
        ) + account.month_pnl

        position_exposures = [abs(p.qty * p.market_price) for p in positions]
        total_exposure = sum(position_exposures)
        largest_position_exposure = max(position_exposures, default=0.0)
        concentration = largest_position_exposure / equity if equity else 0
        open_risk = self._open_risk_amount(positions)
        open_risk_pct = open_risk / equity if equity else 0.0

        sector_exposures: dict[str, float] = {}
        for position in positions:
            sector = position.sector or sector_for_symbol(position.symbol)
            sector_exposures[sector] = sector_exposures.get(sector, 0.0) + abs(
                position.qty * position.market_price
            )
        top_sector_exposure = max(sector_exposures.values(), default=0.0)
        sector_concentration = top_sector_exposure / equity if equity else 0
        drawdown_mode = self.drawdown_mode(account)

        score = 10
        score += min(int(concentration * 25), 30)
        score += min(int(sector_concentration * 25), 20)

        concentration_breach = any(
            abs(position.qty * position.market_price) / equity
            > (
                self.settings.nancy_max_high_conviction_exposure_pct
                if position.high_conviction
                else self.settings.nancy_max_position_concentration_pct
            )
            for position in positions
        )
        if concentration_breach:
            score = max(score, 75)
            blockers.append("Position concentration limit exceeded")

        total_exposure_pct = total_exposure / equity if equity else 0.0
        if total_exposure_pct >= self.settings.nancy_max_portfolio_exposure_pct:
            score = max(score, 75)
            blockers.append("Maximum portfolio exposure reached")

        if open_risk_pct >= self.settings.nancy_max_open_risk_pct:
            score = max(score, 75)
            blockers.append("Maximum open stop-risk budget reached")

        if len(positions) >= self.settings.nancy_max_simultaneous_positions:
            score = max(score, 70)
            blockers.append("Maximum simultaneous positions reached")
        if account.day_pnl < 0:
            score += min(
                int(
                    abs(account.day_pnl)
                    / equity
                    / self.settings.nancy_daily_hard_loss_pct
                    * 30
                ),
                30,
            )
        if drawdown_mode == DrawdownMode.CAUTION:
            score += 10
        elif drawdown_mode == DrawdownMode.DEFENSIVE:
            score += 25
        elif drawdown_mode == DrawdownMode.EMERGENCY_HALT:
            score = 95
            blockers.append("Drawdown emergency halt active")
        if account.day_pnl / equity >= self.settings.nancy_profit_protection_start_pct:
            score += 10
        if daily_loss_remaining <= 0:
            score = max(score, 90)
            blockers.append("Daily hard-loss threshold reached")
        if weekly_drawdown_remaining <= 0:
            score = max(score, 90)
            blockers.append("Weekly hard drawdown reached")
        if monthly_drawdown_remaining <= 0:
            score = max(score, 90)
            blockers.append("Monthly hard drawdown reached")
        if system_blockers:
            score = max(score, 85)

        score = min(max(score, 0), 100)
        correlation_note = "No material concentration detected"
        if sector_concentration >= 0.40 and len(positions) >= 2:
            correlation_note = (
                "Multiple positions share a sector; treat as correlated exposure"
            )

        return RiskSnapshot(
            score=score,
            level=risk_level(score),
            daily_loss_remaining=round(daily_loss_remaining, 2),
            weekly_drawdown_remaining=round(weekly_drawdown_remaining, 2),
            monthly_drawdown_remaining=round(monthly_drawdown_remaining, 2),
            concentration=round(concentration, 4),
            correlation_note=correlation_note,
            blockers=blockers,
        )

    def drawdown_mode(self, account: AccountSnapshot) -> DrawdownMode:
        equity = max(account.equity, 1)
        current_drawdown_pct = (
            account.current_drawdown / equity if account.current_drawdown else 0.0
        )
        daily_loss_pct = abs(min(account.day_pnl, 0)) / equity
        stress_pct = max(current_drawdown_pct, daily_loss_pct)
        if stress_pct >= self.settings.nancy_daily_hard_loss_pct:
            return DrawdownMode.EMERGENCY_HALT
        if stress_pct >= self.settings.nancy_drawdown_defensive_pct:
            return DrawdownMode.DEFENSIVE
        if stress_pct >= self.settings.nancy_drawdown_caution_pct:
            return DrawdownMode.CAUTION
        return DrawdownMode.NORMAL

    def approve_trade(
        self,
        account: AccountSnapshot,
        positions: list[Position],
        opportunity: Opportunity,
        stop_distance_pct: float,
        trades_today: int = 0,
        system_blockers: list[str] | None = None,
    ) -> TradeApproval:
        snapshot = self.snapshot(account, positions, trades_today, system_blockers)
        drawdown_mode = self.drawdown_mode(account)
        reasons: list[str] = []
        approval_reasons: list[str] = []
        if snapshot.blockers:
            reasons.extend(snapshot.blockers)
        if snapshot.score >= 70:
            reasons.append("Risk Meter too high for new entries")
        if opportunity.score < 70:
            reasons.append("Opportunity Score below minimum")
        confirmation_count = getattr(
            opportunity, "independent_confirmation_count", None
        )
        has_scanner_evidence = bool(
            getattr(opportunity, "raw_strategy_signals", [])
            or getattr(opportunity, "confirming_signals", [])
        )
        if (
            has_scanner_evidence
            and confirmation_count is not None
            and confirmation_count
            < self.settings.nancy_min_independent_confirmation_clusters
        ):
            reasons.append("Insufficient independent confirmation clusters")
        if drawdown_mode == DrawdownMode.CAUTION and opportunity.score < 78:
            reasons.append("Caution drawdown mode requires Opportunity Score >= 78")
        if drawdown_mode == DrawdownMode.DEFENSIVE and opportunity.score < 88:
            reasons.append("Defensive drawdown mode requires Opportunity Score >= 88")
        if drawdown_mode == DrawdownMode.EMERGENCY_HALT:
            reasons.append("Emergency drawdown halt prevents new orders")
        if opportunity.provenance.possible_mnpi:
            reasons.append("Possible MNPI blocked")
        if stop_distance_pct <= 0:
            reasons.append("Invalid stop distance")
        if self._material_signal_conflict(opportunity):
            reasons.append("Material signal conflict")
        if (
            opportunity.high_conviction_candidate
            and not self._high_conviction_requirements_pass(opportunity, snapshot)
        ):
            reasons.append("High-Conviction evidence requirements failed")

        equity = max(account.equity, 1)
        current_exposure = sum(abs(p.qty * p.market_price) for p in positions)
        base_risk_pct = (
            self.settings.nancy_turbo_risk_per_trade_pct
            if self.settings.nancy_turbo_enabled
            else self.settings.nancy_normal_risk_per_trade_pct
        )
        if drawdown_mode == DrawdownMode.CAUTION:
            base_risk_pct *= 0.65
        elif drawdown_mode == DrawdownMode.DEFENSIVE:
            base_risk_pct *= 0.35
        elif drawdown_mode == DrawdownMode.EMERGENCY_HALT:
            base_risk_pct = 0.0
        if account.day_pnl / equity >= self.settings.nancy_profit_protection_start_pct:
            base_risk_pct *= 0.55
        if snapshot.score >= 50:
            base_risk_pct *= 0.5
        if (
            opportunity.high_conviction_candidate
            and self.settings.nancy_high_conviction_enabled
        ):
            base_risk_pct = self.settings.nancy_high_conviction_risk_per_trade_pct

        base_planned_risk = equity * base_risk_pct
        daily_risk_capacity = max(0.0, snapshot.daily_loss_remaining)
        current_open_risk = self._open_risk_amount(positions)
        remaining_open_risk = max(
            0.0,
            equity * self.settings.nancy_max_open_risk_pct - current_open_risk,
        )
        planned_risk = min(
            base_planned_risk,
            daily_risk_capacity * 0.5,
            remaining_open_risk,
        )
        if planned_risk <= 0:
            reasons.append("No remaining daily/open stop-risk capacity")

        raw_position_value = (
            planned_risk / stop_distance_pct if stop_distance_pct else 0.0
        )
        max_concentration = (
            self.settings.nancy_max_high_conviction_exposure_pct
            if opportunity.high_conviction_candidate
            else self.settings.nancy_max_position_concentration_pct
        )
        remaining_exposure_capacity = max(
            0.0,
            equity * self.settings.nancy_max_portfolio_exposure_pct
            - current_exposure,
        )
        concentration_cap = equity * max_concentration
        max_position_value = min(
            account.buying_power,
            raw_position_value,
            concentration_cap,
            remaining_exposure_capacity,
        )
        if max_position_value <= 0:
            reasons.append("No remaining buying-power or exposure capacity")
        if trades_today >= self.settings.nancy_max_trades_per_day:
            exceptional_limit = (
                self.settings.nancy_max_trades_per_day
                + self.settings.nancy_max_exceptional_trades_per_day
            )
            if trades_today >= exceptional_limit:
                reasons.append("Maximum exceptional trades/day reached")
            elif not self._exceptional_trade_override_pass(
                opportunity,
                snapshot,
                max_position_value,
                stop_distance_pct,
            ):
                reasons.append("Maximum trades/day reached")
                reasons.append(
                    "Exceptional override requires a high-conviction setup with "
                    ">= $500 risk-adjusted expected reward"
                )
            else:
                expected_reward = self._risk_adjusted_expected_reward(
                    opportunity, max_position_value, stop_distance_pct
                )
                approval_reasons.append(
                    "Exceptional trade override passed with "
                    f"${expected_reward:.2f} risk-adjusted expected reward"
                )
        if max_position_value / equity > max_concentration + 0.001:
            reasons.append("Position concentration limit exceeded")
        if current_exposure / equity >= self.settings.nancy_max_portfolio_exposure_pct:
            reasons.append("Portfolio exposure limit exceeded")
        same_sector_exists = any(
            (position.sector or sector_for_symbol(position.symbol))
            == sector_for_symbol(opportunity.symbol)
            for position in positions
        )
        if (
            same_sector_exists
            and self._same_sector_exposure_pct(
                positions, opportunity.symbol, max_position_value, equity
            )
            > self.settings.nancy_max_sector_exposure_pct
        ):
            reasons.append("Sector/correlation exposure limit exceeded")

        approved = not reasons
        if approved:
            approval_reasons.extend(
                [
                    f"Opportunity Score {opportunity.score} passed threshold",
                    f"Risk Meter {snapshot.score} below entry cutoff",
                    f"Planned risk {planned_risk:.2f} within configured bounds",
                    f"Position cap {max_position_value:.2f} respects exposure limits",
                ]
            )

        return TradeApproval(
            approved=approved,
            max_position_value=round(max_position_value if approved else 0.0, 2),
            planned_risk=round(planned_risk if approved else 0.0, 2),
            risk_snapshot=snapshot,
            reasons=reasons,
            approval_reasons=approval_reasons,
            drawdown_mode=drawdown_mode,
        )

    def _risk_adjusted_expected_reward(
        self,
        opportunity: Opportunity,
        position_value: float,
        stop_distance_pct: float,
    ) -> float:
        gross_target_reward = max(
            0.0, position_value * stop_distance_pct * 2.0
        )
        raw_confidence = float(
            getattr(opportunity, "confidence", opportunity.score) or 0
        )
        confidence = (
            raw_confidence / 100.0 if raw_confidence > 1.0 else raw_confidence
        )
        confidence = min(max(confidence, 0.0), 1.0)
        return gross_target_reward * confidence

    def _exceptional_trade_override_pass(
        self,
        opportunity: Opportunity,
        snapshot: RiskSnapshot,
        position_value: float,
        stop_distance_pct: float,
    ) -> bool:
        expected_reward = self._risk_adjusted_expected_reward(
            opportunity, position_value, stop_distance_pct
        )
        return (
            self.settings.nancy_high_conviction_enabled
            and opportunity.high_conviction_candidate
            and opportunity.score >= 97
            and getattr(opportunity, "independent_confirmation_count", 0) >= 4
            and not getattr(opportunity, "conflicting_signals", [])
            and opportunity.trend_score >= 95
            and opportunity.chart_score >= 85
            and opportunity.catalyst_score >= 60
            and opportunity.execution_score >= 90
            and snapshot.score <= 24
            and expected_reward
            >= self.settings.nancy_exceptional_trade_min_expected_reward_usd
        )

    def _high_conviction_requirements_pass(
        self, opportunity: Opportunity, snapshot: RiskSnapshot
    ) -> bool:
        return (
            opportunity.score >= 97
            and getattr(opportunity, "independent_confirmation_count", 0) >= 4
            and not getattr(opportunity, "conflicting_signals", [])
            and opportunity.trend_score >= 95
            and opportunity.chart_score >= 85
            and opportunity.catalyst_score >= 60
            and opportunity.execution_score >= 90
            and snapshot.score <= 24
            and not opportunity.provenance.possible_mnpi
        )

    def _material_signal_conflict(self, opportunity: Opportunity) -> bool:
        if getattr(opportunity, "conflicting_signals", []):
            return True
        return (
            opportunity.trend_score >= 75
            and opportunity.chart_score <= 40
            or opportunity.trend_score <= 40
            and opportunity.chart_score >= 75
        )

    def _open_risk_amount(self, positions: list[Position]) -> float:
        total = 0.0
        for position in positions:
            if position.qty <= 0:
                continue
            if position.stop_price is not None and position.avg_entry_price > 0:
                risk_per_share = abs(
                    position.avg_entry_price - position.stop_price
                )
            else:
                risk_per_share = max(position.market_price * 0.025, 0.01)
            total += abs(position.qty) * risk_per_share
        return total

    def _same_sector_exposure_pct(
        self,
        positions: list[Position],
        symbol: str,
        proposed_value: float,
        equity: float,
    ) -> float:
        proposed_sector = sector_for_symbol(symbol)
        same_sector_exposure = proposed_value
        for position in positions:
            if (
                position.sector or sector_for_symbol(position.symbol)
            ) == proposed_sector:
                same_sector_exposure += abs(position.qty * position.market_price)
        return same_sector_exposure / equity if equity else 1.0


def sector_for_symbol(symbol: str) -> str:
    sectors = {
        "AAPL": "Technology",
        "AMD": "Semiconductors",
        "AVGO": "Semiconductors",
        "META": "Communication Services",
        "MSFT": "Technology",
        "NVDA": "Semiconductors",
        "QQQ": "Index ETF",
        "SMCI": "Semiconductors",
        "SPY": "Index ETF",
        "TSLA": "Consumer Discretionary",
    }
    return sectors.get(symbol.upper(), "unknown")
