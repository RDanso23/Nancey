from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from math import exp
from typing import Any, ClassVar
from zoneinfo import ZoneInfo

from app.config import Settings
from app.domain.enums import JournalDecision, SignalDirection
from app.domain.schemas import (
    Bar,
    CompositeOpportunity,
    ManagedPosition,
    Quote,
    TradeJournalEntry,
    utc_now,
)


@dataclass(slots=True)
class SetupStats:
    sample_size: int = 0
    wins: int = 0
    sum_r: float = 0.0
    gross_win_r: float = 0.0
    gross_loss_r: float = 0.0

    @property
    def win_rate(self) -> float:
        return self.wins / self.sample_size if self.sample_size else 0.0

    @property
    def expectancy_r(self) -> float:
        return self.sum_r / self.sample_size if self.sample_size else 0.0

    @property
    def profit_factor(self) -> float:
        return self.gross_win_r / self.gross_loss_r if self.gross_loss_r else 99.0 if self.gross_win_r else 0.0


@dataclass(slots=True)
class CatalystEvent:
    event_id: str
    symbol: str
    timestamp: datetime
    headline: str
    sentiment: float
    score: int
    source: str
    verified_public: bool = True


@dataclass(slots=True)
class AlphaAssessment:
    symbol: str
    fingerprint: str
    allowed: bool
    entry_price: float
    stop_price: float
    partial_target_price: float
    runner_target_price: float
    stop_distance_pct: float
    win_probability: float
    expected_value_r: float
    transaction_cost_r: float
    setup_sample_size: int
    setup_expectancy_r: float
    catalyst_aligned_score: int
    catalyst_adverse_score: int
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ExitPlan:
    stop_price: float
    runner_target_price: float
    take_partial: bool = False
    exit_reason: str | None = None
    current_r: float = 0.0
    trailing_active: bool = False


class AlphaIntelligenceBrain:
    """EV, catalyst, setup-learning and adaptive-exit layer; never expands hard risk."""

    POSITIVE: ClassVar[dict[str, int]] = {
        "raises guidance": 28,
        "raises outlook": 26,
        "beats estimates": 24,
        "record revenue": 22,
        "wins contract": 25,
        "fda approval": 32,
        "share repurchase": 18,
        "strategic partnership": 18,
        "upgraded to": 18,
    }
    NEGATIVE: ClassVar[dict[str, int]] = {
        "cuts guidance": 30,
        "lowers guidance": 30,
        "misses estimates": 24,
        "secondary offering": 28,
        "public offering": 22,
        "dilution": 28,
        "investigation": 22,
        "sec charges": 35,
        "bankruptcy": 40,
        "recall": 25,
    }
    DILUTIVE_FORMS: ClassVar[set[str]] = {
        "S-1",
        "S-3",
        "S-3ASR",
        "424B3",
        "424B5",
        "F-1",
        "F-3",
    }

    def __init__(self, settings: Settings):
        self.settings = settings
        self.features: dict[str, dict[str, float | str | None]] = {}
        self.catalysts: dict[str, deque[CatalystEvent]] = defaultdict(lambda: deque(maxlen=50))
        self.setup_stats: dict[str, SetupStats] = defaultdict(SetupStats)
        self.strategy_stats: dict[str, SetupStats] = defaultdict(SetupStats)
        self._seen_events: set[str] = set()
        self._learned_trades: set[str] = set()
        self.last_assessments: dict[str, AlphaAssessment] = {}
        self.news_events_ingested = 0
        self.sec_events_ingested = 0
        self.assessments_made = 0
        self.entries_blocked_by_alpha = 0

    def reset_learning(self) -> None:
        self.setup_stats.clear()
        self.strategy_stats.clear()
        self._learned_trades.clear()
        self.last_assessments.clear()
        self.features.clear()
        self.catalysts.clear()
        self._seen_events.clear()

    def observe_market(self, symbol, quote: Quote, bars: list[Bar], trend, chart) -> None:
        closes = [bar.close for bar in bars if bar.close > 0]
        atr_pct = self._atr_pct(bars, quote.last)
        recent = [bar.volume for bar in bars[-5:]]
        prior = [bar.volume for bar in bars[-20:-5]]
        recent_avg = sum(recent) / len(recent) if recent else 0.0
        prior_avg = sum(prior) / len(prior) if prior else 0.0
        self.features[symbol] = {
            "atr_pct": atr_pct,
            "mom5": self._ret(closes, 5),
            "mom15": self._ret(closes, 15),
            "volume_accel": recent_avg / prior_avg if prior_avg else 1.0,
            "rvol": quote.relative_volume,
            "vwap": chart.vwap,
            "support": chart.support,
            "resistance": chart.resistance,
            "regime": trend.regime_note,
        }

    def ingest_news(
        self,
        *,
        event_id: str,
        symbols: Iterable[str],
        headline: str,
        summary: str,
        source: str,
        timestamp: datetime,
        url: str | None = None,
    ) -> list[CatalystEvent]:
        del url
        if event_id in self._seen_events:
            return []
        self._seen_events.add(event_id)
        sentiment, score = self._classify_news(headline, summary)
        events = []
        for raw in symbols:
            symbol = str(raw).upper().strip()
            if not symbol:
                continue
            event = CatalystEvent(
                f"news:{event_id}:{symbol}",
                symbol,
                self._utc(timestamp),
                headline[:500],
                sentiment,
                score,
                f"alpaca_news:{source or 'unknown'}",
            )
            self.catalysts[symbol].append(event)
            events.append(event)
        if events:
            self.news_events_ingested += 1
        return events

    def ingest_sec_filing(
        self,
        *,
        event_id: str | None = None,
        accession: str | None = None,
        symbol: str,
        form: str,
        timestamp: datetime,
        url: str | None = None,
        primary_document: str | None = None,
    ) -> CatalystEvent | None:
        del url, primary_document
        key = event_id or f"sec:{accession}:{symbol}"
        if key in self._seen_events:
            return None
        self._seen_events.add(key)
        form = form.upper()
        adverse = form in self.DILUTIVE_FORMS
        event = CatalystEvent(
            key,
            symbol,
            self._utc(timestamp),
            f"SEC {form} filing",
            -0.75 if adverse else 0.0,
            72 if adverse else 38 if form in {"8-K", "6-K"} else 24,
            "sec_edgar",
        )
        self.catalysts[symbol].append(event)
        self.sec_events_ingested += 1
        return event

    def catalyst_context(
        self,
        symbol: str,
        direction: SignalDirection,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        bullish = direction in {
            SignalDirection.LONG,
            SignalDirection.LONG_CALL,
            SignalDirection.DEBIT_CALL_SPREAD,
        }
        now = self._utc(now or utc_now())
        aligned = adverse = 0.0
        events = []
        max_age = float(getattr(self.settings, "nancy_alpha_catalyst_max_age_seconds", 1800.0))
        for event in reversed(self.catalysts.get(symbol, ())):
            age = max(0.0, (now - event.timestamp).total_seconds())
            if age > max_age:
                continue
            strength = event.score * exp(-age / max(max_age / 2, 1))
            if (bullish and event.sentiment > 0.15) or (
                not bullish and event.sentiment < -0.15
            ):
                aligned = max(aligned, strength)
            elif (bullish and event.sentiment < -0.15) or (
                not bullish and event.sentiment > 0.15
            ):
                adverse = max(adverse, strength)
            events.append(
                {"source": event.source, "headline": event.headline, "score": event.score}
            )
            if len(events) >= 5:
                break
        return {
            "verified": bool(events),
            "aligned_score": round(min(100, aligned)),
            "adverse_score": round(min(100, adverse)),
            "events": events,
            "summaries": [item["headline"] for item in events[:3]],
        }

    def learn(self, history: Iterable[TradeJournalEntry]) -> None:
        for entry in history:
            self.record_trade(entry)

    def record_trade(self, entry: TradeJournalEntry) -> None:
        if entry.id in self._learned_trades or (
            entry.decision != JournalDecision.EXITED and entry.holding_time_seconds <= 0
        ):
            return
        r = self._journal_r(entry)
        if r is None:
            return
        self._learned_trades.add(entry.id)
        fingerprint = str(
            (entry.scanner_context.get("alpha") or {}).get("fingerprint")
            or f"{entry.setup_type}|legacy"
        )
        self._update(self.setup_stats[fingerprint], r)
        self._update(self.strategy_stats[entry.setup_type], r)

    def assess(self, opportunity: CompositeOpportunity) -> AlphaAssessment:
        entry = opportunity.quote.ask or opportunity.quote.last
        feature = self.features.get(opportunity.symbol, {})
        atr = float(feature.get("atr_pct") or 0.02)
        stop_pct = max(
            float(getattr(self.settings, "nancy_alpha_min_stop_pct", 0.012)),
            min(
                float(getattr(self.settings, "nancy_alpha_max_stop_pct", 0.045)),
                atr * 1.6,
            ),
        )
        support = feature.get("support")
        if isinstance(support, (float, int)) and support < entry:
            structural = (entry - float(support)) / entry
            if 0.008 <= structural <= 0.045:
                stop_pct = max(0.012, min(0.045, structural * 1.08))
        risk = max(entry * stop_pct, 0.01)
        stop = entry - risk
        partial = entry + risk * float(
            getattr(self.settings, "nancy_alpha_partial_profit_r", 1.5)
        )
        runner = entry + risk * float(
            getattr(self.settings, "nancy_alpha_runner_target_r", 3.0)
        )
        catalyst = self.catalyst_context(
            opportunity.symbol,
            opportunity.direction,
            opportunity.quote.timestamp,
        )
        fingerprint = self._fingerprint(opportunity, catalyst)
        setup = self.setup_stats.get(fingerprint, SetupStats())
        strategy = self.strategy_stats.get(opportunity.strategy, SetupStats())
        consensus = self._consensus(opportunity)
        p = (
            0.3
            + opportunity.score / 500
            + opportunity.execution_score / 1000
            + min(opportunity.quote.relative_volume, 3) * 0.025
        )
        p += (
            (consensus - 0.67) * 0.18
            + catalyst["aligned_score"] / 1000
            - catalyst["adverse_score"] / 700
        )
        if float(feature.get("mom5") or 0) > 0 and float(
            feature.get("volume_accel") or 1
        ) > 1.1:
            p += 0.03
        prior = max(0.3, min(0.65, p))
        strength = float(getattr(self.settings, "nancy_alpha_bayesian_prior_strength", 20.0))
        if strategy.sample_size:
            posterior = (strategy.wins + prior * strength) / (strategy.sample_size + strength)
            p = p * 0.8 + posterior * 0.2
        if setup.sample_size:
            posterior = (setup.wins + prior * strength) / (setup.sample_size + strength)
            weight = min(0.6, setup.sample_size / 50)
            p = p * (1 - weight) + posterior * weight
        p = max(0.15, min(0.78, p))
        cost_r = (
            opportunity.quote.spread_pct + self.settings.nancy_paper_slippage_bps / 10000
        ) / stop_pct
        expected_r = p * 1.9 - (1 - p) - cost_r
        min_sample = int(getattr(self.settings, "nancy_alpha_min_sample_for_suppression", 12))
        suppressed = setup.sample_size >= min_sample and setup.expectancy_r < 0
        allowed = (
            not suppressed
            and p >= float(getattr(self.settings, "nancy_alpha_min_win_probability", 0.42))
            and expected_r
            >= float(getattr(self.settings, "nancy_alpha_min_expected_value_r", 0.08))
            and catalyst["adverse_score"] < 80
        )
        reason = (
            "positive expected value"
            if allowed
            else "learned negative setup"
            if suppressed
            else "insufficient modeled edge"
        )
        result = AlphaAssessment(
            opportunity.symbol,
            fingerprint,
            allowed,
            round(entry, 4),
            round(stop, 2),
            round(partial, 2),
            round(runner, 2),
            round(stop_pct, 5),
            round(p, 4),
            round(expected_r, 4),
            round(cost_r, 4),
            setup.sample_size,
            round(setup.expectancy_r, 4),
            catalyst["aligned_score"],
            catalyst["adverse_score"],
            reason,
        )
        self.last_assessments[opportunity.symbol] = result
        self.assessments_made += 1
        if not allowed:
            self.entries_blocked_by_alpha += 1
        return result

    def apply_assessment(self, opportunity: CompositeOpportunity) -> AlphaAssessment:
        result = self.assess(opportunity)
        opportunity.proposed_entry = result.entry_price
        opportunity.stop = result.stop_price
        opportunity.targets = [result.partial_target_price, result.runner_target_price]
        opportunity.reward_risk = 1.9
        opportunity.expected_slippage = result.transaction_cost_r
        return result

    def assessment_for(self, opportunity: CompositeOpportunity) -> AlphaAssessment:
        return self.last_assessments.get(opportunity.symbol) or self.apply_assessment(opportunity)

    def management_plan(
        self,
        managed: ManagedPosition,
        quote: Quote,
        bars: list[Bar],
        now: datetime | None = None,
    ) -> ExitPlan:
        risk = max(
            abs(managed.entry_price - managed.initial_stop_price),
            managed.entry_price * 0.01,
        )
        current_r = (quote.last - managed.entry_price) / risk
        stop = managed.stop_price
        trailing = False
        if current_r >= 0.75:
            stop = max(stop, managed.entry_price - 0.25 * risk)
        if current_r >= 1:
            stop = max(stop, managed.entry_price + 0.05 * risk)
        if current_r >= 1.5:
            stop = max(stop, managed.entry_price + 0.45 * risk)
        if current_r >= 2:
            trail = max(
                self._atr_pct(bars, quote.last)
                * quote.last
                * float(getattr(self.settings, "nancy_alpha_trailing_atr_multiplier", 1.6)),
                0.75 * risk,
            )
            stop = max(stop, managed.high_water_mark - trail)
            trailing = True
        age = (
            self._utc(now or utc_now()) - self._utc(managed.opened_at)
        ).total_seconds() / 60
        exit_reason = (
            "alpha_time_stop"
            if age >= float(getattr(self.settings, "nancy_alpha_time_stop_minutes", 120))
            and current_r < 0.35
            else None
        )
        feature = self.features.get(managed.symbol, {})
        if (
            current_r < 0
            and age >= 15
            and feature.get("vwap")
            and quote.last < float(feature["vwap"])
            and float(feature.get("mom5") or 0) < -0.002
        ):
            exit_reason = "alpha_thesis_failure"
        if (
            self.catalyst_context(managed.symbol, SignalDirection.LONG, now)["adverse_score"]
            >= 80
            and current_r < 0.5
        ):
            exit_reason = "adverse_public_catalyst"
        partial_r = float(getattr(self.settings, "nancy_alpha_partial_profit_r", 1.5))
        runner = managed.entry_price + risk * float(
            getattr(self.settings, "nancy_alpha_runner_target_r", 3.0)
        )
        return ExitPlan(
            round(stop, 2),
            round(runner, 2),
            current_r >= partial_r and not managed.partial_profit_taken and managed.qty >= 2,
            exit_reason,
            round(current_r, 3),
            trailing,
        )

    def should_pyramid(self, managed: ManagedPosition, quote: Quote, bars: list[Bar]) -> bool:
        assessment = self.last_assessments.get(managed.symbol)
        risk = abs(managed.entry_price - managed.initial_stop_price)
        return bool(
            managed.partial_profit_taken
            and managed.pyramid_count == 0
            and risk > 0
            and assessment
            and assessment.allowed
            and assessment.expected_value_r >= 0.2
            and (quote.last - managed.entry_price) / risk >= 2
            and quote.relative_volume >= 1.5
            and bars
        )

    def status(self, account: Any | None = None) -> dict[str, Any]:
        ranked = sorted(
            (
                {
                    "setup": key,
                    "sample_size": value.sample_size,
                    "win_rate": round(value.win_rate, 3),
                    "expectancy_r": round(value.expectancy_r, 3),
                    "profit_factor": round(value.profit_factor, 2),
                }
                for key, value in self.setup_stats.items()
                if value.sample_size
            ),
            key=lambda item: (item["expectancy_r"], item["sample_size"]),
            reverse=True,
        )
        return {
            "enabled": bool(getattr(self.settings, "nancy_alpha_brain_enabled", True)),
            "objective": {
                "weekly_usd": float(
                    getattr(self.settings, "nancy_weekly_profit_objective_usd", 250)
                ),
                "monthly_usd": float(
                    getattr(self.settings, "nancy_monthly_profit_objective_usd", 1000)
                ),
                "weekly_pnl": getattr(account, "week_pnl", None),
                "monthly_pnl": getattr(account, "month_pnl", None),
                "policy": (
                    "stretch objective only; never force trades, leverage, or risk to catch up"
                ),
            },
            "learning": {
                "completed_trades_learned": len(self._learned_trades),
                "setup_fingerprints": len(self.setup_stats),
                "top_setups": ranked[:10],
            },
            "catalysts": {
                "news_events_ingested": self.news_events_ingested,
                "sec_events_ingested": self.sec_events_ingested,
            },
            "decisions": {
                "assessments_made": self.assessments_made,
                "entries_blocked_by_alpha": self.entries_blocked_by_alpha,
            },
        }

    def _fingerprint(
        self,
        opportunity: CompositeOpportunity,
        catalyst: dict[str, Any],
    ) -> str:
        feature = self.features.get(opportunity.symbol, {})
        rvol = float(feature.get("rvol") or opportunity.quote.relative_volume)
        regime = (
            str(feature.get("regime") or opportunity.trend_regime or "unknown")
            .lower()
            .replace(" ", "_")[:20]
        )
        cat = (
            "cat+"
            if catalyst["aligned_score"] >= 55
            else "cat-"
            if catalyst["adverse_score"] >= 55
            else "cat0"
        )
        hour = self._utc(opportunity.quote.timestamp).astimezone(
            ZoneInfo("America/New_York")
        ).hour
        return "|".join(
            [
                opportunity.strategy,
                f"s{opportunity.score // 5 * 5}",
                f"t{opportunity.trend_score // 10 * 10}",
                "rv2+" if rvol >= 2 else "rv1.5+" if rvol >= 1.5 else "rv<1.5",
                regime,
                cat,
                "open" if hour < 11 else "mid" if hour < 14 else "late",
            ]
        )

    @staticmethod
    def _update(stats: SetupStats, r: float) -> None:
        stats.sample_size += 1
        stats.sum_r += r
        if r > 0:
            stats.wins += 1
            stats.gross_win_r += r
        elif r < 0:
            stats.gross_loss_r += abs(r)

    @staticmethod
    def _journal_r(entry: TradeJournalEntry) -> float | None:
        price = float(entry.entry_proposal.get("price", 0) or 0)
        stop = float(entry.stop or 0)
        if price > 0 and stop > 0 and entry.pnl_pct:
            risk_pct = abs(price - stop) / price
            return max(-5.0, min(8.0, entry.pnl_pct / risk_pct)) if risk_pct else None
        return (
            max(-5.0, min(8.0, entry.realized_pnl / entry.risk_amount))
            if entry.risk_amount and entry.realized_pnl
            else None
        )

    @classmethod
    def _classify_news(cls, headline: str, summary: str) -> tuple[float, int]:
        text = f"{headline} {summary}".lower()
        pos = sum(value for key, value in cls.POSITIVE.items() if key in text)
        neg = sum(value for key, value in cls.NEGATIVE.items() if key in text)
        if pos == neg == 0:
            return 0.0, 20
        sentiment = (pos - neg) / max(pos + neg, 1)
        score = min(95, 45 + abs(pos - neg))
        return (
            (0.0, min(score, 45))
            if abs(sentiment) < 0.35
            else (max(-1.0, min(1.0, sentiment)), score)
        )

    @staticmethod
    def _consensus(opportunity: CompositeOpportunity) -> float:
        yes = sum(max(0, signal.score) for signal in opportunity.confirming_signals)
        no = sum(max(0, signal.score) for signal in opportunity.conflicting_signals)
        return yes / (yes + no) if yes + no else 0.0

    @staticmethod
    def _ret(closes: list[float], periods: int) -> float:
        return (
            closes[-1] / closes[-periods - 1] - 1
            if len(closes) > periods and closes[-periods - 1] > 0
            else 0.0
        )

    @staticmethod
    def _atr_pct(bars: list[Bar], price: float) -> float:
        if price <= 0 or len(bars) < 2:
            return 0.02
        ranges = []
        prev = bars[0].close
        for bar in bars[1:][-20:]:
            ranges.append(max(bar.high - bar.low, abs(bar.high - prev), abs(bar.low - prev)))
            prev = bar.close
        return max(0.002, min(0.08, sum(ranges) / len(ranges) / price)) if ranges else 0.02

    @staticmethod
    def _utc(value: datetime) -> datetime:
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
