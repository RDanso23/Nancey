from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import structlog

from app.domain.schemas import Bar, utc_now
from app.services.alpha_profit_v4 import AlphaProfitV4Brain, AlphaProfitV4MarketScanner

logger = structlog.get_logger()


class AfterHoursAlphaLab:
    """Keep Nancy researching when new orders are not allowed.

    The lab only consumes completed market data, settled shadow outcomes and completed journal
    entries. It never calls broker order methods and never marks offline observations as real fills.
    """

    def __init__(self, *, settings, runtime: Any, alpha: AlphaProfitV4Brain) -> None:
        self.settings = settings
        self.runtime = runtime
        self.alpha = alpha
        self._task: asyncio.Task[None] | None = None
        self._running = False
        self.cycles = 0
        self.skipped_market_open = 0
        self.errors = 0
        self.last_cycle_at: datetime | None = None
        self.last_cycle_observations = 0
        self.last_watchlist: list[dict[str, Any]] = []
        self.last_evolution: dict[str, Any] = {}
        self.last_market_label = "unknown"

    async def start(self) -> bool:
        if not bool(getattr(self.settings, "nancy_v4_after_hours_enabled", True)):
            return False
        if self._running:
            return True
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="nancy-v4-after-hours-lab")
        return True

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._task = None

    def status(self) -> dict[str, Any]:
        return {
            "enabled": bool(getattr(self.settings, "nancy_v4_after_hours_enabled", True)),
            "active": bool(self._task and not self._task.done()),
            "model_version": "alpha-profit-v4",
            "cycles": self.cycles,
            "skipped_market_open": self.skipped_market_open,
            "errors": self.errors,
            "last_cycle_at": self.last_cycle_at.isoformat() if self.last_cycle_at else None,
            "last_cycle_observations": self.last_cycle_observations,
            "total_offline_research_observations": self.alpha.offline_research_observations,
            "last_market_label": self.last_market_label,
            "next_session_watchlist": self.last_watchlist,
            "strategy_evolution": self.last_evolution,
            "safety": {
                "orders_submitted": 0,
                "live_trading_enabled": bool(self.settings.nancy_live_trading_enabled),
                "offline_evidence_can_promote_champion_alone": False,
            },
        }

    async def run_cycle(self, *, force: bool = False) -> dict[str, Any]:
        market = self.runtime.market_clock.status()
        self.last_market_label = market.label
        if market.orders_allowed and not force:
            self.skipped_market_open += 1
            return {"action": "skipped", "reason": "market orders are currently allowed"}

        before = self.alpha.offline_research_observations
        try:
            history = await self.runtime.repository.list_journal(
                None,
                limit=int(getattr(self.settings, "nancy_alpha_learning_history_limit", 5000)),
            )
            self.alpha.learn(history)

            scanner = self.runtime.scanner
            if isinstance(scanner, AlphaProfitV4MarketScanner):
                await scanner.settle_shadow_research()

            symbols = await self.runtime.market_data.list_tradable_symbols()
            symbol_limit = max(4, int(getattr(self.settings, "nancy_v4_after_hours_symbol_limit", 20)))
            symbols = symbols[:symbol_limit]
            bars_limit = max(90, int(getattr(self.settings, "nancy_v4_after_hours_bars", 240)))
            semaphore = asyncio.Semaphore(
                max(1, int(getattr(self.settings, "nancy_v4_after_hours_workers", 3)))
            )

            async def study(symbol: str) -> dict[str, Any] | None:
                async with semaphore:
                    try:
                        bars = await self.runtime.market_data.get_bars(symbol, limit=bars_limit)
                    except Exception as exc:  # noqa: BLE001 - one ticker cannot stop the lab
                        logger.debug(
                            "nancy_v4_after_hours_symbol_unavailable",
                            symbol=symbol,
                            error=exc.__class__.__name__,
                        )
                        return None
                return self._mine_symbol(symbol, bars)

            results = await asyncio.gather(*(study(symbol) for symbol in symbols))
            watchlist = [item for item in results if item is not None]
            watchlist.sort(key=lambda item: item["research_score"], reverse=True)
            self.last_watchlist = watchlist[:10]
            self.last_evolution = self.alpha.strategy_evolution_snapshot()
            self.cycles += 1
            self.last_cycle_at = utc_now()
            self.last_cycle_observations = self.alpha.offline_research_observations - before
            return {
                "action": "after_hours_research_completed",
                "observations_added": self.last_cycle_observations,
                "watchlist": self.last_watchlist,
                "strategy_evolution": self.last_evolution,
                "orders_submitted": 0,
            }
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - research must never take down trading runtime
            self.errors += 1
            logger.warning("nancy_v4_after_hours_cycle_error", error=exc.__class__.__name__)
            return {"action": "research_error", "error": exc.__class__.__name__}

    async def _loop(self) -> None:
        interval = max(
            60.0,
            float(getattr(self.settings, "nancy_v4_after_hours_interval_seconds", 900.0)),
        )
        while self._running:
            await self.run_cycle()
            await asyncio.sleep(interval)

    def _mine_symbol(self, symbol: str, bars: list[Bar]) -> dict[str, Any] | None:
        if len(bars) < 50:
            return None
        horizon = max(5, int(getattr(self.settings, "nancy_v4_after_hours_horizon_bars", 15)))
        lookback = max(15, int(getattr(self.settings, "nancy_v4_after_hours_lookback_bars", 20)))
        stride = max(3, int(getattr(self.settings, "nancy_v4_after_hours_sample_stride", 5)))
        if len(bars) <= lookback + horizon:
            return None

        for index in range(lookback, len(bars) - horizon, stride):
            window = bars[index - lookback : index + 1]
            future = bars[index + 1 : index + horizon + 1]
            anchor = bars[index]
            strategy = self._research_strategy(window)
            if strategy is None or not future:
                continue
            risk_pct = self._risk_pct(window, anchor.close)
            risk_dollars = max(anchor.close * risk_pct, 0.01)
            final = future[-1].close
            cost_pct = (
                float(self.settings.nancy_paper_slippage_bps) * 2.0
                + float(getattr(self.settings, "nancy_replay_modeled_spread_bps", 10.0))
            ) / 10_000.0
            cost_r = cost_pct / max(risk_pct, 0.001)
            outcome_r = (final - anchor.close) / risk_dollars - cost_r
            mfe_r = max(0.0, (max(bar.high for bar in future) - anchor.close) / risk_dollars - cost_r)
            mae_r = min(0.0, (min(bar.low for bar in future) - anchor.close) / risk_dollars - cost_r)
            fingerprint = self._offline_fingerprint(strategy, window, anchor)
            self.alpha.record_offline_research(
                observation_id=f"{symbol}:{anchor.timestamp.isoformat()}:{strategy}",
                fingerprint=fingerprint,
                strategy=strategy,
                outcome_r=outcome_r,
                mfe_r=mfe_r,
                mae_r=mae_r,
            )

        latest = bars[-1]
        recent = bars[-21:]
        mom5 = self._ret(recent, 5)
        mom15 = self._ret(recent, 15)
        volume_accel = self._volume_accel(recent)
        vwap = self._vwap(recent)
        vwap_distance = latest.close / vwap - 1.0 if vwap > 0 else 0.0
        research_score = (
            50.0
            + max(-15.0, min(20.0, mom5 * 1200.0))
            + max(-12.0, min(18.0, mom15 * 600.0))
            + max(0.0, min(12.0, (volume_accel - 1.0) * 10.0))
            + max(-8.0, min(8.0, vwap_distance * 500.0))
        )
        return {
            "symbol": symbol,
            "research_score": round(max(0.0, min(100.0, research_score)), 1),
            "mom5": round(mom5, 4),
            "mom15": round(mom15, 4),
            "volume_accel": round(volume_accel, 2),
            "vwap_distance": round(vwap_distance, 4),
            "last_completed_bar": latest.timestamp.astimezone(UTC).isoformat(),
            "purpose": "next-session research only; not an order instruction",
        }

    def _research_strategy(self, bars: list[Bar]) -> str | None:
        latest = bars[-1]
        prior = bars[:-1]
        if not prior:
            return None
        mom5 = self._ret(bars, 5)
        mom15 = self._ret(bars, 15)
        volume_accel = self._volume_accel(bars)
        vwap = self._vwap(bars)
        prior_high = max(bar.high for bar in prior[-15:])
        recent_low = min(bar.low for bar in bars[-5:])

        # The closed-market lab studies both explosive and orderly trends. It is research-only,
        # so moderate volume may create a sample; actual entries remain subject to stricter V4 gates.
        if latest.close >= prior_high * 0.998 and mom5 > 0.001 and volume_accel >= 1.03:
            return "v4_breakout"
        if vwap > 0 and recent_low <= vwap and latest.close > vwap and mom15 > 0.001:
            return "v4_pullback_reclaim"
        if mom15 > 0.004 and mom5 > 0.001 and volume_accel >= 1.03:
            return "v4_momentum"
        return None

    @staticmethod
    def _offline_fingerprint(strategy: str, bars: list[Bar], anchor: Bar) -> str:
        mom5 = AfterHoursAlphaLab._ret(bars, 5)
        volume = AfterHoursAlphaLab._volume_accel(bars)
        hour = anchor.timestamp.astimezone(UTC).hour
        return "|".join(
            [
                strategy,
                "mstrong" if mom5 >= 0.005 else "mpos" if mom5 > 0 else "mneg",
                "rv2+" if volume >= 2 else "rv1.3+" if volume >= 1.3 else "rv<1.3",
                f"utc{hour:02d}",
            ]
        )

    @staticmethod
    def _ret(bars: list[Bar], periods: int) -> float:
        if len(bars) <= periods or bars[-periods - 1].close <= 0:
            return 0.0
        return bars[-1].close / bars[-periods - 1].close - 1.0

    @staticmethod
    def _volume_accel(bars: list[Bar]) -> float:
        recent = [bar.volume for bar in bars[-5:]]
        prior = [bar.volume for bar in bars[-20:-5]]
        recent_avg = sum(recent) / len(recent) if recent else 0.0
        prior_avg = sum(prior) / len(prior) if prior else 0.0
        return recent_avg / prior_avg if prior_avg else 1.0

    @staticmethod
    def _vwap(bars: list[Bar]) -> float:
        total_volume = sum(max(0, bar.volume) for bar in bars)
        if total_volume <= 0:
            return 0.0
        return sum(
            ((bar.high + bar.low + bar.close) / 3.0) * max(0, bar.volume)
            for bar in bars
        ) / total_volume

    @staticmethod
    def _risk_pct(bars: list[Bar], price: float) -> float:
        if price <= 0 or len(bars) < 2:
            return 0.015
        ranges = []
        previous = bars[0].close
        for bar in bars[1:]:
            ranges.append(max(bar.high - bar.low, abs(bar.high - previous), abs(bar.low - previous)))
            previous = bar.close
        atr_pct = (sum(ranges) / len(ranges) / price) if ranges else 0.015
        return max(0.01, min(0.04, atr_pct * 1.5))
