from collections import Counter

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
        enforce_normal_trade_budget: bool = False,
    ) -> RiskSnapshot:
        blockers = list(system_blockers or [])
        equity = max(account.equity, 1)
        daily_loss_remaining = (equity * self.settings.nancy_daily_hard_loss_pct) + account.day_pnl
        weekly_drawdown_remaining = (
            equity * self.settings.nancy_weekly_hard_drawdown_pct
        ) + account.week_pnl
        monthly_drawdown_remaining = (
            equity * self.settings.nancy_monthly_hard_drawdown_pct
        ) + account.month_pnl

        exposure = sum(abs(p.qty * p.market_price) for p in positions)
        concentration = exposure / equity if equity else 0
        sectors = Counter(p.sector or "unknown" for p in positions)
        top_sector_count = sectors.most_common(1)[0][1] if sectors else 0
        sector_concentration = top_sector_count / len(positions) if positions else 0
        drawdown_mode = self.drawdown_mode(account)

        score = 10
        score += min(int(concentration * 25), 30)
        score += min(int(sector_concentration * 25), 20)
        if concentration >= self.settings.nancy_max_portfolio_exposure_pct:
            score = max(score, 75)
            blockers.append("Maximum portfolio exposure reached")
        if len(positions) >= self.settings.nancy_max_simultaneous_positions:
            score = max(score, 70)
            blockers.append("Maximum simultaneous positions reached")
        if account.day_pnl < 0:
            score += min(
                int(abs(account.day_pnl) / equity / self.settings.nancy_daily_hard_loss_pct * 30),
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

        # The absolute cap is never bypassable. The normal four-trade budget is an admission
        # rule, not market risk, so scanners do not inherit a fake risk penalty after trade four.
        if trades_today >= self.settings.nancy_max_trades_per_day:
            score += 35
            blockers.append("Maximum trades/day reached")
        elif (
            enforce_normal_trade_budget
            and trades_today >= self.settings.nancy_normal_trades_per_day
        ):
            score += 35
            blockers.append("Maximum trades/day reached")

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
        if sector_concentration >= 0.5 and len(positions) >= 2:
            correlation_note = "Multiple positions share a sector; treat as correlated exposure"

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
        current_drawdown_pct = account.current_drawdown / equity if account.current_drawdown else 0.0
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
        exceptional_precheck = self._exceptional_trade_precheck(opportunity, trades_today)
        snapshot = self.snapshot(
            account,
            positions,
            trades_today,
            system_blockers,
            enforce_normal_trade_budget=not exceptional_precheck,
        )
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
        if (
            opportunity.high_conviction_candidate
            and not self._high_conviction_requirements_pass(opportunity, snapshot)
        ):
            reasons.append("High-Conviction evidence requirements failed")

        equity = max(account.equity, 1)
        current_exposure = sum(abs(p.qty * p.market_price) for p in positions)
        base_risk_pct = 0.07 if self.settings.nancy_turbo_enabled else 0.02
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
            (position.sector or sector_for_symbol(position.symbol)) == sector_for_symbol(opportunity.symbol)
            for position in positions
        )
        if (
            same_sector_exists
            and self._same_sector_exposure_pct(
                positions,
                opportunity.symbol,
                max_position_value,
                equity,
            )
            > self.settings.nancy_max_sector_exposure_pct
        ):
            reasons.append("Sector/correlation exposure limit exceeded")

        exceptional_override = False
        if trades_today >= self.settings.nancy_normal_trades_per_day:
            if trades_today >= self.settings.nancy_max_trades_per_day:
                if "Maximum trades/day reached" not in reasons:
                    reasons.append("Maximum trades/day reached")
            elif not exceptional_precheck:
                if "Maximum trades/day reached" not in reasons:
                    reasons.append("Maximum trades/day reached")
            else:
                estimated_profit = self._estimated_target_profit(
                    max_position_value,
                    stop_distance_pct,
                )
                if estimated_profit < self.settings.nancy_exceptional_min_expected_profit_usd:
                    reasons.append(
                        "Exceptional trade projected profit below "
                        f"${self.settings.nancy_exceptional_min_expected_profit_usd:.0f} threshold"
                    )
                elif snapshot.score > self.settings.nancy_exceptional_max_risk_meter:
                    reasons.append("Exceptional trade risk meter above configured maximum")
                else:
                    exceptional_override = True
                    approval_reasons.append(
                        "Exceptional post-cap trade gate passed: "
                        f"modeled target profit ${estimated_profit:.2f}"
                    )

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
            if exceptional_override:
                approval_reasons.append(
                    f"Trade {trades_today + 1} allowed beyond normal daily budget under exceptional gate"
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

    def _exceptional_trade_precheck(self, opportunity: Opportunity, trades_today: int) -> bool:
        if not self.settings.nancy_exceptional_trade_extension_enabled:
            return False
        if trades_today < self.settings.nancy_normal_trades_per_day:
            return False
        if trades_today >= self.settings.nancy_max_trades_per_day:
            return False
        if not self.settings.nancy_high_conviction_enabled or not opportunity.high_conviction_candidate:
            return False
        return (
            opportunity.score >= self.settings.nancy_exceptional_min_score
            and getattr(opportunity, "independent_confirmation_count", 4)
            >= self.settings.nancy_exceptional_min_confirmations
            and not getattr(opportunity, "conflicting_signals", [])
            and opportunity.trend_score >= 95
            and opportunity.chart_score >= 85
            and opportunity.catalyst_score >= 60
            and opportunity.execution_score >= 90
            and opportunity.risk_meter <= self.settings.nancy_exceptional_max_risk_meter
            and not opportunity.provenance.possible_mnpi
        )

    def _estimated_target_profit(self, position_value: float, stop_distance_pct: float) -> float:
        if position_value <= 0 or stop_distance_pct <= 0:
            return 0.0
        target_move_pct = stop_distance_pct * 2
        modeled_round_trip_slippage_pct = (self.settings.nancy_paper_slippage_bps / 10_000) * 2
        net_target_move_pct = max(0.0, target_move_pct - modeled_round_trip_slippage_pct)
        return round(position_value * net_target_move_pct, 2)

    def _high_conviction_requirements_pass(
        self,
        opportunity: Opportunity,
        snapshot: RiskSnapshot,
    ) -> bool:
        return (
            opportunity.score >= 97
            and getattr(opportunity, "independent_confirmation_count", 4) >= 4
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
