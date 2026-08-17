from collections import defaultdict

from app.config import Settings
from app.domain.enums import DrawdownMode, RiskLevel
from app.domain.schemas import AccountSnapshot, Opportunity, Position, RiskSnapshot, TradeApproval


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
        blockers = list(system_blockers or [])
        equity = max(account.equity, 1)
        day_start = max(equity - account.day_pnl, 1)
        week_start = max(equity - account.week_pnl, 1)
        month_start = max(equity - account.month_pnl, 1)
        daily_loss_remaining = (day_start * self.settings.nancy_daily_hard_loss_pct) + account.day_pnl
        weekly_drawdown_remaining = (
            week_start * self.settings.nancy_weekly_hard_drawdown_pct
        ) + account.week_pnl
        monthly_drawdown_remaining = (
            month_start * self.settings.nancy_monthly_hard_drawdown_pct
        ) + account.month_pnl

        values = [abs(position.qty * position.market_price) for position in positions]
        gross_exposure = sum(values)
        largest_position_value = max(values, default=0.0)
        concentration = largest_position_value / equity if equity else 0.0
        gross_exposure_pct = gross_exposure / equity if equity else 0.0
        sector_values: dict[str, float] = defaultdict(float)
        for position in positions:
            sector_values[position.sector or sector_for_symbol(position.symbol)] += abs(
                position.qty * position.market_price
            )
        largest_sector_value = max(sector_values.values(), default=0.0)
        sector_concentration = largest_sector_value / equity if equity else 0.0
        drawdown_mode = self.drawdown_mode(account)

        score = 10
        score += min(int(gross_exposure_pct * 20), 25)
        score += min(int(concentration * 20), 20)
        score += min(int(sector_concentration * 20), 20)
        if gross_exposure_pct >= self.settings.nancy_max_portfolio_exposure_pct:
            score = max(score, 75)
            blockers.append("Maximum portfolio exposure reached")
        if len(positions) >= self.settings.nancy_max_simultaneous_positions:
            score = max(score, 70)
            blockers.append("Maximum simultaneous positions reached")
        if account.day_pnl < 0:
            score += min(
                int(
                    abs(account.day_pnl)
                    / day_start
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
        if account.day_pnl / day_start >= self.settings.nancy_profit_protection_start_pct:
            score += 10
        if trades_today >= self.settings.nancy_max_trades_per_day:
            score += 10
        if trades_today >= self.settings.nancy_exceptional_max_trades_per_day:
            score += 35
            blockers.append("Absolute maximum trades/day reached")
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
        if sector_concentration >= 0.5:
            correlation_note = "A material share of equity is concentrated in one sector; treat as correlated exposure"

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
        day_start = max(equity - account.day_pnl, 1)
        week_start = max(equity - account.week_pnl, 1)
        month_start = max(equity - account.month_pnl, 1)
        current_drawdown_pct = account.current_drawdown / equity if account.current_drawdown else 0.0
        daily_loss_pct = abs(min(account.day_pnl, 0)) / day_start
        weekly_loss_pct = abs(min(account.week_pnl, 0)) / week_start
        monthly_loss_pct = abs(min(account.month_pnl, 0)) / month_start
        if (
            daily_loss_pct >= self.settings.nancy_daily_hard_loss_pct
            or weekly_loss_pct >= self.settings.nancy_weekly_hard_drawdown_pct
            or monthly_loss_pct >= self.settings.nancy_monthly_hard_drawdown_pct
        ):
            return DrawdownMode.EMERGENCY_HALT
        stress_pct = max(current_drawdown_pct, daily_loss_pct)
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
        if opportunity.high_conviction_candidate and not self._high_conviction_requirements_pass(
            opportunity, snapshot
        ):
            reasons.append("High-Conviction evidence requirements failed")

        equity = max(account.equity, 1)
        current_exposure = sum(abs(position.qty * position.market_price) for position in positions)
        base_risk_pct = 0.07 if self.settings.nancy_turbo_enabled else 0.02
        if drawdown_mode == DrawdownMode.CAUTION:
            base_risk_pct *= 0.65
        elif drawdown_mode == DrawdownMode.DEFENSIVE:
            base_risk_pct *= 0.35
        elif drawdown_mode == DrawdownMode.EMERGENCY_HALT:
            base_risk_pct = 0.0
        if account.day_pnl / max(equity - account.day_pnl, 1) >= self.settings.nancy_profit_protection_start_pct:
            base_risk_pct *= 0.55
        if snapshot.score >= 50:
            base_risk_pct *= 0.5
        if opportunity.high_conviction_candidate and self.settings.nancy_high_conviction_enabled:
            base_risk_pct = min(0.25, base_risk_pct * 2)
        planned_risk = equity * base_risk_pct
        raw_position_value = planned_risk / stop_distance_pct if stop_distance_pct else 0.0
        max_concentration = (
            self.settings.nancy_max_high_conviction_exposure_pct
            if opportunity.high_conviction_candidate
            else self.settings.nancy_max_position_concentration_pct
        )
        remaining_exposure_capacity = max(
            0.0,
            equity * self.settings.nancy_max_portfolio_exposure_pct - current_exposure,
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

        exceptional_override = False
        expected_reward = self._risk_adjusted_expected_reward(
            opportunity,
            max_position_value,
            stop_distance_pct,
        )
        if trades_today >= self.settings.nancy_max_trades_per_day:
            if trades_today >= self.settings.nancy_exceptional_max_trades_per_day:
                reasons.append("Absolute maximum trades/day reached")
            else:
                exceptional_reasons = self._exceptional_trade_reasons(
                    opportunity,
                    snapshot,
                    expected_reward,
                )
                if exceptional_reasons:
                    reasons.extend(exceptional_reasons)
                else:
                    exceptional_override = True
                    approval_reasons.append(
                        f"Exceptional trade override passed with risk-adjusted expected reward ${expected_reward:.2f}"
                    )

        reasons = list(dict.fromkeys(reasons))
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
            expected_reward=round(expected_reward, 2),
            exceptional_trade_override=exceptional_override and approved,
            risk_snapshot=snapshot,
            reasons=reasons,
            approval_reasons=approval_reasons,
            drawdown_mode=drawdown_mode,
        )

    def approve_pyramid(
        self,
        account: AccountSnapshot,
        positions: list[Position],
        symbol: str,
        proposed_value: float,
        trades_today: int = 0,
        system_blockers: list[str] | None = None,
    ) -> tuple[bool, float, list[str]]:
        snapshot = self.snapshot(account, positions, trades_today, system_blockers)
        reasons = [
            reason
            for reason in snapshot.blockers
            if reason not in {"Maximum simultaneous positions reached"}
        ]
        if self.drawdown_mode(account) == DrawdownMode.EMERGENCY_HALT:
            reasons.append("Emergency drawdown halt prevents pyramiding")
        if snapshot.score >= 70:
            reasons.append("Risk Meter too high for pyramiding")
        target = next((position for position in positions if position.symbol == symbol), None)
        if target is None:
            reasons.append("Pyramid target position is missing")
            return False, 0.0, list(dict.fromkeys(reasons))

        equity = max(account.equity, 1)
        current_exposure = sum(abs(position.qty * position.market_price) for position in positions)
        current_position_value = abs(target.qty * target.market_price)
        max_concentration = (
            self.settings.nancy_max_high_conviction_exposure_pct
            if target.high_conviction
            else self.settings.nancy_max_position_concentration_pct
        )
        remaining_portfolio = max(
            0.0,
            equity * self.settings.nancy_max_portfolio_exposure_pct - current_exposure,
        )
        remaining_position = max(0.0, equity * max_concentration - current_position_value)
        proposed_sector = sector_for_symbol(symbol)
        current_sector = sum(
            abs(position.qty * position.market_price)
            for position in positions
            if (position.sector or sector_for_symbol(position.symbol)) == proposed_sector
        )
        remaining_sector = max(
            0.0,
            equity * self.settings.nancy_max_sector_exposure_pct - current_sector,
        )
        allowed_value = min(
            max(0.0, proposed_value),
            max(0.0, account.buying_power),
            remaining_portfolio,
            remaining_position,
            remaining_sector,
        )
        if allowed_value <= 0:
            reasons.append("No risk capacity remains for pyramid")
        reasons = list(dict.fromkeys(reasons))
        return not reasons, round(allowed_value if not reasons else 0.0, 2), reasons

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

    def _exceptional_trade_reasons(
        self,
        opportunity: Opportunity,
        snapshot: RiskSnapshot,
        expected_reward: float,
    ) -> list[str]:
        reasons: list[str] = []
        if expected_reward < self.settings.nancy_exceptional_trade_min_expected_reward:
            reasons.append(
                "Normal daily trade cap reached; exceptional override requires "
                f"risk-adjusted expected reward >= ${self.settings.nancy_exceptional_trade_min_expected_reward:.2f}"
            )
        if opportunity.score < 97:
            reasons.append("Exceptional override requires Opportunity Score >= 97")
        if getattr(opportunity, "independent_confirmation_count", 0) < 4:
            reasons.append("Exceptional override requires at least 4 independent confirmations")
        if getattr(opportunity, "conflicting_signals", []):
            reasons.append("Exceptional override blocked by conflicting signals")
        if opportunity.trend_score < 95:
            reasons.append("Exceptional override requires Trend Score >= 95")
        if opportunity.chart_score < 90:
            reasons.append("Exceptional override requires Chart Score >= 90")
        if opportunity.execution_score < 90:
            reasons.append("Exceptional override requires Execution Score >= 90")
        if getattr(opportunity, "volume_liquidity_score", 100) < 90:
            reasons.append("Exceptional override requires Volume/Liquidity Score >= 90")
        if snapshot.score > 24:
            reasons.append("Exceptional override requires Low Risk Meter <= 24")
        if opportunity.provenance.possible_mnpi:
            reasons.append("Exceptional override blocked by possible MNPI")
        return reasons

    def _risk_adjusted_expected_reward(
        self,
        opportunity: Opportunity,
        position_value: float,
        stop_distance_pct: float,
    ) -> float:
        reward_risk = float(getattr(opportunity, "reward_risk", 0.0) or 2.0)
        reward_risk = max(0.0, min(reward_risk, 5.0))
        gross_target_reward = max(0.0, position_value) * max(0.0, stop_distance_pct) * reward_risk
        quality = min(
            opportunity.score,
            opportunity.trend_score,
            opportunity.chart_score,
            opportunity.execution_score,
        ) / 100
        return gross_target_reward * max(0.0, min(quality, 1.0))

    def _material_signal_conflict(self, opportunity: Opportunity) -> bool:
        if getattr(opportunity, "conflicting_signals", []):
            return True
        return (
            opportunity.trend_score >= 75
            and opportunity.chart_score <= 40
            or opportunity.trend_score <= 40
            and opportunity.chart_score >= 75
        )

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
            if (position.sector or sector_for_symbol(position.symbol)) == proposed_sector:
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
