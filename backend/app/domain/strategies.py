from dataclasses import dataclass

from app.domain.enums import SignalDirection
from app.domain.schemas import Bar, ChartSignal, Quote, StrategyMetric, StrategySignal, TrendScore


OPTION_DIRECTIONS = {
    SignalDirection.LONG_CALL,
    SignalDirection.LONG_PUT,
    SignalDirection.DEBIT_CALL_SPREAD,
    SignalDirection.DEBIT_PUT_SPREAD,
}


@dataclass(slots=True)
class StrategyContext:
    quote: Quote
    bars: list[Bar]
    trend: TrendScore
    chart: ChartSignal
    catalyst_score: int = 0
    news_score: int = 0
    earnings_score: int = 0
    options_score: int = 0
    options_execution_available: bool = False
    option_contract_symbol: str | None = None


class BaseStrategy:
    name = "base"

    def generate(self, context: StrategyContext) -> StrategySignal | None:
        raise NotImplementedError


class RuleBasedStrategy(BaseStrategy):
    def __init__(
        self,
        name: str,
        min_trend: int,
        min_chart: int,
        min_relative_volume: float,
        direction: SignalDirection = SignalDirection.LONG,
        required_patterns: set[str] | None = None,
        forbidden_patterns: set[str] | None = None,
        max_trend: int | None = None,
        max_chart: int | None = None,
        min_relative_strength: float | None = None,
        min_catalyst_score: int = 0,
        min_news_score: int = 0,
        min_earnings_score: int = 0,
        min_options_score: int = 0,
        require_options_execution: bool = False,
    ):
        self.name = name
        self.min_trend = min_trend
        self.min_chart = min_chart
        self.min_relative_volume = min_relative_volume
        self.direction = direction
        self.required_patterns = required_patterns or set()
        self.forbidden_patterns = forbidden_patterns or set()
        self.max_trend = max_trend
        self.max_chart = max_chart
        self.min_relative_strength = min_relative_strength
        self.min_catalyst_score = min_catalyst_score
        self.min_news_score = min_news_score
        self.min_earnings_score = min_earnings_score
        self.min_options_score = min_options_score
        self.require_options_execution = require_options_execution

    def generate(self, context: StrategyContext) -> StrategySignal | None:
        quote = context.quote
        patterns = set(context.chart.patterns)
        trend_pass = context.trend.score >= self.min_trend
        chart_pass = context.chart.score >= self.min_chart
        volume_pass = quote.relative_volume >= self.min_relative_volume
        max_trend_pass = self.max_trend is None or context.trend.score <= self.max_trend
        max_chart_pass = self.max_chart is None or context.chart.score <= self.max_chart
        relative_strength_pass = (
            self.min_relative_strength is None
            or context.trend.relative_strength >= self.min_relative_strength
        )
        patterns_pass = self.required_patterns.issubset(patterns)
        forbidden_clear = not (self.forbidden_patterns & patterns)
        evidence_pass = (
            context.catalyst_score >= self.min_catalyst_score
            and context.news_score >= self.min_news_score
            and context.earnings_score >= self.min_earnings_score
            and context.options_score >= self.min_options_score
        )
        options_pass = not self.require_options_execution or (
            context.options_execution_available and bool(context.option_contract_symbol)
        )
        if not (
            trend_pass
            and chart_pass
            and volume_pass
            and max_trend_pass
            and max_chart_pass
            and relative_strength_pass
            and patterns_pass
            and forbidden_clear
            and evidence_pass
            and options_pass
        ):
            return None

        bearish = self.direction in {SignalDirection.SHORT, SignalDirection.LONG_PUT}
        stop = round(quote.last * (1.04 if bearish else 0.96), 2)
        target = round(quote.last * (0.92 if bearish else 1.08), 2)
        directional_trend = 100 - context.trend.score if bearish else context.trend.score
        relative_strength_bonus = (
            max(0.0, context.trend.relative_strength) * 10.0
            if self.min_relative_strength is not None and not bearish
            else 0.0
        )
        evidence_bonus = max(
            context.catalyst_score,
            context.news_score,
            context.earnings_score,
            context.options_score,
        ) * 0.08
        confidence = min(
            100,
            int(
                (directional_trend + context.chart.score) / 2
                + quote.relative_volume * 3
                + relative_strength_bonus
                + evidence_bonus
            ),
        )
        metadata: dict[str, object] = {}
        if self.min_catalyst_score or self.min_news_score or self.min_earnings_score:
            verified_score = max(
                context.catalyst_score,
                context.news_score,
                context.earnings_score,
            )
            metadata.update(
                {
                    "catalyst_verified": verified_score > 0,
                    "catalyst_score": verified_score,
                    "news_score": context.news_score,
                    "earnings_score": context.earnings_score,
                }
            )
        if self.direction in OPTION_DIRECTIONS:
            metadata.update(
                {
                    "option_contract_symbol": context.option_contract_symbol,
                    "options_score": context.options_score,
                    "options_execution_available": context.options_execution_available,
                }
            )
        return StrategySignal(
            strategy=self.name,
            symbol=quote.symbol,
            direction=self.direction,
            confidence=confidence,
            thesis=(
                f"{self.name} passed trend/chart/volume validation with "
                f"{quote.relative_volume:.1f}x relative volume"
            ),
            stop_price=stop,
            target_price=target,
            metadata=metadata,
        )


class StrategyRegistry:
    def __init__(self) -> None:
        self.metrics: dict[str, StrategyMetric] = {}
        self.strategies: list[BaseStrategy] = [
            RuleBasedStrategy("momentum", 68, 62, 1.2),
            RuleBasedStrategy(
                "breakout",
                70,
                70,
                1.4,
                required_patterns={"breakout_pressure"},
            ),
            RuleBasedStrategy(
                "opening-range-breakout",
                65,
                68,
                1.5,
                required_patterns={"breakout_pressure"},
            ),
            # Gap strategies stay disabled until replay/live scanners have true prior-session
            # gap context. Using generic trend thresholds here created false conflicts.
            RuleBasedStrategy("trend-following", 72, 58, 1.0),
            RuleBasedStrategy(
                "vwap-continuation",
                64,
                65,
                1.15,
                required_patterns={"vwap_reclaim_or_hold"},
                forbidden_patterns={"support_test"},
            ),
            RuleBasedStrategy(
                "vwap-reversal",
                35,
                45,
                1.6,
                required_patterns={"below_vwap", "support_test"},
                forbidden_patterns={"breakout_pressure", "vwap_reclaim_or_hold"},
                max_trend=60,
                max_chart=64,
            ),
            RuleBasedStrategy(
                "mean-reversion",
                30,
                45,
                1.4,
                required_patterns={"support_test"},
                forbidden_patterns={"breakout_pressure"},
                max_trend=58,
                max_chart=64,
            ),
            RuleBasedStrategy(
                "earnings-momentum",
                69,
                64,
                1.5,
                min_earnings_score=60,
            ),
            RuleBasedStrategy(
                "catalyst-momentum",
                68,
                62,
                1.3,
                min_catalyst_score=60,
            ),
            RuleBasedStrategy(
                "news-momentum",
                68,
                60,
                1.4,
                min_news_score=60,
            ),
            RuleBasedStrategy(
                "volatility-breakout",
                66,
                68,
                1.7,
                required_patterns={"breakout_pressure"},
            ),
            RuleBasedStrategy(
                "relative-strength",
                70,
                58,
                1.1,
                min_relative_strength=0.10,
            ),
            # These are structural detectors only. The scanner/portfolio layer suppresses any
            # option signal unless a real contract and executable point-in-time option quote are
            # available. This keeps diagnostic logic testable without pretending bars are BBO.
            RuleBasedStrategy(
                "bullish-options-momentum",
                74,
                70,
                1.5,
                SignalDirection.LONG_CALL,
                required_patterns={"vwap_reclaim_or_hold"},
            ),
            RuleBasedStrategy(
                "bearish-options-momentum",
                0,
                35,
                1.5,
                SignalDirection.LONG_PUT,
                required_patterns={"below_vwap"},
                forbidden_patterns={"breakout_pressure", "vwap_reclaim_or_hold"},
                max_trend=40,
                max_chart=60,
            ),
        ]
        for strategy in self.strategies:
            self.metrics[strategy.name] = StrategyMetric(name=strategy.name)

    def generate_signals(self, context: StrategyContext) -> list[StrategySignal]:
        signals: list[StrategySignal] = []
        for strategy in self.strategies:
            metric = self.metrics[strategy.name]
            if not metric.enabled:
                continue
            signal = strategy.generate(context)
            if signal:
                signal.confidence = min(100, int(signal.confidence * metric.weight))
                signals.append(signal)
        return signals

    def adaptive_update(self, metrics: list[StrategyMetric]) -> list[StrategyMetric]:
        updated: list[StrategyMetric] = []
        for metric in metrics:
            current = self.metrics.get(metric.name, metric)
            current.win_rate = metric.win_rate
            current.expectancy = metric.expectancy
            current.profit_factor = metric.profit_factor
            current.drawdown = metric.drawdown
            current.sample_size = metric.sample_size
            if metric.sample_size >= 30 and metric.expectancy < 0:
                current.weight = max(0.25, current.weight * 0.7)
            elif (
                metric.sample_size >= 30
                and metric.expectancy > 0
                and metric.profit_factor >= 1.2
            ):
                current.weight = min(1.5, current.weight * 1.1)
            if metric.drawdown > 0.15:
                current.enabled = False
            self.metrics[current.name] = current
            updated.append(current)
        return updated
