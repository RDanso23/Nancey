from dataclasses import dataclass

from app.domain.enums import SignalDirection
from app.domain.schemas import Bar, ChartSignal, Quote, StrategyMetric, StrategySignal, TrendScore


@dataclass(slots=True)
class StrategyContext:
    quote: Quote
    bars: list[Bar]
    trend: TrendScore
    chart: ChartSignal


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
    ):
        self.name = name
        self.min_trend = min_trend
        self.min_chart = min_chart
        self.min_relative_volume = min_relative_volume
        self.direction = direction

    def generate(self, context: StrategyContext) -> StrategySignal | None:
        quote = context.quote
        trend_pass = context.trend.score >= self.min_trend
        chart_pass = context.chart.score >= self.min_chart
        volume_pass = quote.relative_volume >= self.min_relative_volume
        if not (trend_pass and chart_pass and volume_pass):
            return None

        stop = round(quote.last * 0.96, 2)
        target = round(quote.last * 1.08, 2)
        confidence = min(100, int((context.trend.score + context.chart.score) / 2 + quote.relative_volume * 3))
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
        )


class StrategyRegistry:
    def __init__(self) -> None:
        self.metrics: dict[str, StrategyMetric] = {}
        self.strategies: list[BaseStrategy] = [
            RuleBasedStrategy("momentum", 68, 62, 1.2),
            RuleBasedStrategy("breakout", 70, 70, 1.4),
            RuleBasedStrategy("opening-range-breakout", 65, 68, 1.5),
            RuleBasedStrategy("gap-continuation", 66, 64, 1.3),
            RuleBasedStrategy("gap-fade", 58, 60, 1.8),
            RuleBasedStrategy("trend-following", 72, 58, 1.0),
            RuleBasedStrategy("vwap-continuation", 64, 65, 1.15),
            RuleBasedStrategy("vwap-reversal", 55, 62, 1.6),
            RuleBasedStrategy("mean-reversion", 50, 58, 1.4),
            RuleBasedStrategy("earnings-momentum", 69, 64, 1.5),
            RuleBasedStrategy("catalyst-momentum", 68, 62, 1.3),
            RuleBasedStrategy("news-momentum", 68, 60, 1.4),
            RuleBasedStrategy("volatility-breakout", 66, 68, 1.7),
            RuleBasedStrategy("relative-strength", 70, 58, 1.1),
            RuleBasedStrategy("bullish-options-momentum", 74, 70, 1.5, SignalDirection.LONG_CALL),
            RuleBasedStrategy("bearish-options-momentum", 26, 35, 1.5, SignalDirection.LONG_PUT),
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
            elif metric.sample_size >= 30 and metric.expectancy > 0 and metric.profit_factor >= 1.2:
                current.weight = min(1.5, current.weight * 1.1)
            if metric.drawdown > 0.15:
                current.enabled = False
            self.metrics[current.name] = current
            updated.append(current)
        return updated
