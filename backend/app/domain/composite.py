from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from itertools import combinations

from app.domain.enums import (
    DecisionReasonCode,
    FeedType,
    OpportunityLifecycleState,
    SignalDirection,
    SignalFamily,
)
from app.domain.schemas import (
    CompositeOpportunity,
    DataFreshness,
    DecisionReason,
    Opportunity,
    OpportunityScoreBreakdown,
    ScannerMetrics,
    ScoreComponent,
    SignalEvidence,
    utc_now,
)

BULLISH_DIRECTIONS = {
    SignalDirection.LONG,
    SignalDirection.LONG_CALL,
    SignalDirection.DEBIT_CALL_SPREAD,
}

BEARISH_DIRECTIONS = {
    SignalDirection.SHORT,
    SignalDirection.LONG_PUT,
    SignalDirection.DEBIT_PUT_SPREAD,
}

STRATEGY_FAMILIES = {
    "momentum": SignalFamily.MOMENTUM,
    "trend-following": SignalFamily.TREND,
    "relative-strength": SignalFamily.RELATIVE_STRENGTH,
    "earnings-momentum": SignalFamily.CATALYST,
    "catalyst-momentum": SignalFamily.CATALYST,
    "news-momentum": SignalFamily.CATALYST,
    "bullish-options-momentum": SignalFamily.OPTIONS,
    "bearish-options-momentum": SignalFamily.OPTIONS,
    "breakout": SignalFamily.BREAKOUT,
    "opening-range-breakout": SignalFamily.BREAKOUT,
    "volatility-breakout": SignalFamily.BREAKOUT,
    "gap-continuation": SignalFamily.CHART_PATTERN,
    "gap-fade": SignalFamily.CHART_PATTERN,
    "vwap-continuation": SignalFamily.VWAP,
    "vwap-reversal": SignalFamily.VWAP,
    "mean-reversion": SignalFamily.MEAN_REVERSION,
}

CONFLICTING_STRATEGY_PAIRS = {
    frozenset({"gap-continuation", "gap-fade"}): "Gap continuation conflicts with gap fade",
    frozenset({"vwap-continuation", "vwap-reversal"}): "VWAP continuation conflicts with VWAP reversal",
    frozenset({"breakout", "mean-reversion"}): "Breakout conflicts with mean reversion",
    frozenset({"opening-range-breakout", "mean-reversion"}): "Opening-range breakout conflicts with mean reversion",
    frozenset({"volatility-breakout", "mean-reversion"}): "Volatility breakout conflicts with mean reversion",
}

DEFAULT_FAMILY_CAPS = {
    SignalFamily.MOMENTUM.value: 16.0,
    SignalFamily.BREAKOUT.value: 16.0,
    SignalFamily.TREND.value: 14.0,
    SignalFamily.MEAN_REVERSION.value: 12.0,
    SignalFamily.CATALYST.value: 14.0,
    SignalFamily.OPTIONS.value: 10.0,
    SignalFamily.CHART_PATTERN.value: 12.0,
    SignalFamily.RELATIVE_STRENGTH.value: 12.0,
    SignalFamily.VWAP.value: 10.0,
}

INDEPENDENT_EVIDENCE_GROUPS = {
    # These are directionally related views of the same underlying
    # price-action/momentum evidence and should not each count as a
    # fully independent confirmation.
    SignalFamily.MOMENTUM: "directional_momentum",
    SignalFamily.TREND: "directional_momentum",

    # Breakouts, VWAP behavior, chart patterns, and mean reversion are
    # structural price-action evidence.
    SignalFamily.BREAKOUT: "price_structure",
    SignalFamily.VWAP: "price_structure",
    SignalFamily.CHART_PATTERN: "price_structure",
    SignalFamily.MEAN_REVERSION: "price_structure",

    # Benchmark-relative strength adds genuinely different market context.
    SignalFamily.RELATIVE_STRENGTH: "benchmark_relative_strength",

    # External/news catalysts and derivative-market evidence remain
    # genuinely independent sources.
    SignalFamily.CATALYST: "public_catalyst",
    SignalFamily.OPTIONS: "options_market",
}


def independent_evidence_group(family: SignalFamily) -> str:
    return INDEPENDENT_EVIDENCE_GROUPS.get(family, family.value)


DEFAULT_FRESHNESS_THRESHOLDS = {
    FeedType.QUOTES.value: 30.0,
    FeedType.TRADES.value: 15.0,
    FeedType.BARS.value: 180.0,
    FeedType.NEWS.value: 900.0,
    FeedType.SEC_FILINGS.value: 86_400.0,
    FeedType.MACRO.value: 3_600.0,
}


def signal_family(strategy: str) -> SignalFamily:
    return STRATEGY_FAMILIES.get(strategy, SignalFamily.CHART_PATTERN)


def _side(direction: SignalDirection) -> str:
    if direction in BULLISH_DIRECTIONS:
        return "bullish"
    if direction in BEARISH_DIRECTIONS:
        return "bearish"
    return "neutral"


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _freshness(
    feed_type: FeedType,
    source_timestamp: datetime,
    stale_threshold_seconds: float,
    received_at: datetime | None = None,
) -> DataFreshness:
    received_at = _aware(received_at or utc_now())
    source_at = _aware(source_timestamp)
    age = max(0.0, (received_at - source_at).total_seconds())
    return DataFreshness(
        feed_type=feed_type,
        source_timestamp=source_at,
        received_timestamp=received_at,
        age_seconds=round(age, 3),
        stale_threshold_seconds=stale_threshold_seconds,
        stale=age > stale_threshold_seconds,
    )


def _evidence(opportunity: Opportunity, cap: float = 0.0) -> SignalEvidence:
    family = signal_family(opportunity.strategy)
    return SignalEvidence(
        strategy=opportunity.strategy,
        family=family,
        direction=opportunity.direction,
        confidence=opportunity.score,
        score=opportunity.score,
        raw_score=opportunity.score,
        capped_contribution=0.0,
        family_cap=cap,
        thesis=opportunity.thesis,
    )


class CompositeOpportunityEngine:
    def __init__(
        self,
        stale_threshold_seconds: float = 30.0,
        freshness_thresholds: dict[str, float] | None = None,
        family_caps: dict[str, float] | None = None,
        now_provider: Callable[[], datetime] = utc_now,
    ) -> None:
        self.now_provider = now_provider
        self.freshness_thresholds = {
            **DEFAULT_FRESHNESS_THRESHOLDS,
            FeedType.QUOTES.value: stale_threshold_seconds,
            **(freshness_thresholds or {}),
        }
        self.family_caps = {**DEFAULT_FAMILY_CAPS, **(family_caps or {})}

    def aggregate(
        self, raw_opportunities: list[Opportunity]
    ) -> tuple[list[CompositeOpportunity], ScannerMetrics]:
        grouped: dict[str, list[Opportunity]] = defaultdict(list)
        for opportunity in raw_opportunities:
            grouped[opportunity.symbol].append(opportunity)

        composites = [self._aggregate_symbol(symbol, items) for symbol, items in grouped.items()]
        composites.sort(key=lambda item: item.composite_opportunity_score, reverse=True)

        metrics = ScannerMetrics(
            symbols_scanned=len(grouped),
            raw_strategy_signals=len(raw_opportunities),
            qualified_symbols=len(composites),
            approved=sum(1 for item in composites if item.approval_status == "approved"),
            watching=sum(1 for item in composites if item.approval_status == "watching"),
            rejected=sum(1 for item in composites if item.approval_status == "rejected"),
            stale=sum(1 for item in composites if item.data_freshness.stale),
        )
        return composites, metrics

    def _aggregate_symbol(self, symbol: str, opportunities: list[Opportunity]) -> CompositeOpportunity:
        ranked = sorted(opportunities, key=lambda item: item.score, reverse=True)
        representative = ranked[0]
        side_scores: dict[str, int] = defaultdict(int)
        for opportunity in ranked:
            side_scores[_side(opportunity.direction)] += opportunity.score
        dominant_side = max(side_scores, key=side_scores.get)

        raw_evidence = [
            _evidence(item, self.family_caps.get(signal_family(item.strategy).value, 10.0))
            for item in ranked
        ]
        conflict_indexes, conflict_messages = self._find_conflicts(ranked, dominant_side)
        confirming: list[SignalEvidence] = []
        conflicting: list[SignalEvidence] = []
        for index, opportunity in enumerate(ranked):
            evidence = raw_evidence[index]
            if index in conflict_indexes:
                conflicting.append(evidence)
            else:
                confirming.append(evidence)

        family_raw: dict[str, float] = defaultdict(float)
        for signal in confirming:
            family_raw[signal.family.value] += signal.score * 0.1
        family_contributions = {
            family: round(min(raw, self.family_caps.get(family, raw)), 2)
            for family, raw in family_raw.items()
        }
        for signal in confirming:
            family_total = max(family_raw.get(signal.family.value, 0.0), 1.0)
            family_cap = self.family_caps.get(signal.family.value, 10.0)
            signal.family_cap = family_cap
            signal.capped_contribution = round(
                min(family_raw[signal.family.value], family_cap) * ((signal.score * 0.1) / family_total),
                2,
            )

        confirming_families = {signal.family for signal in confirming}

        # Independence is based on genuinely different evidence sources,
        # not merely different strategy labels derived from the same inputs.
        independent_groups = {
            independent_evidence_group(signal.family)
            for signal in confirming
        }
        independent_count = len(independent_groups)

        # Preserve duplicate penalty semantics for repeated signals within
        # the same family. Cross-family correlation is handled by the
        # evidence-group independence calculation above.
        duplicate_signal_count = max(
            0,
            len(confirming) - len(confirming_families),
        )

        conflict_penalty = min(
            42.0,
            len(conflict_messages) * 10.0 + len(conflicting) * 2.0,
        )
        duplicate_penalty = min(18.0, duplicate_signal_count * 1.5)
        independent_bonus = min(16.0, independent_count * 3.5)

        trend_score = round(sum(item.trend_score for item in ranked) / len(ranked))
        chart_score = round(sum(item.chart_score for item in ranked) / len(ranked))
        catalyst_score = max(item.catalyst_score for item in ranked)
        volume_liquidity_score = representative.execution_score
        relative_volume = representative.quote.relative_volume
        volatility_score = max(
            0,
            min(100, int(68 + min(relative_volume, 3.0) * 8 - representative.quote.spread_pct * 500)),
        )
        options_score = max(
            (item.score for item in ranked if signal_family(item.strategy) == SignalFamily.OPTIONS),
            default=0,
        )
        relative_strength_score = max(
            (
                item.score
                for item in ranked
                if signal_family(item.strategy) == SignalFamily.RELATIVE_STRENGTH
            ),
            default=max(0, min(100, int(50 + (trend_score - 50) * 1.1))),
        )
        catalyst_persistence_score = catalyst_score
        risk_penalty = representative.risk_meter * 0.12

        quote_freshness = _freshness(
            FeedType.QUOTES,
            representative.quote.timestamp,
            self.freshness_thresholds[FeedType.QUOTES.value],
            self.now_provider(),
        )
        bar_freshness = _freshness(
            FeedType.BARS,
            representative.bar_data_timestamp or representative.quote.timestamp,
            self.freshness_thresholds[FeedType.BARS.value],
            self.now_provider(),
        )
        freshness_by_feed = {
            FeedType.QUOTES.value: quote_freshness,
            FeedType.BARS.value: bar_freshness,
        }
        stale_feeds = [feed for feed, freshness in freshness_by_feed.items() if freshness.stale]
        freshness_penalty = 30.0 if stale_feeds else 0.0

        component_values = [
            ScoreComponent(name="trend", raw=trend_score, contribution=round(trend_score * 0.18, 2)),
            ScoreComponent(name="chart", raw=chart_score, contribution=round(chart_score * 0.16, 2)),
            ScoreComponent(
                name="volume_liquidity",
                raw=volume_liquidity_score,
                contribution=round(volume_liquidity_score * 0.12, 2),
            ),
            ScoreComponent(
                name="volatility",
                raw=volatility_score,
                contribution=round(volatility_score * 0.07, 2),
            ),
            ScoreComponent(
                name="catalyst",
                raw=catalyst_score,
                contribution=round(catalyst_score * 0.07, 2),
            ),
            ScoreComponent(
                name="relative_strength",
                raw=relative_strength_score,
                contribution=round(relative_strength_score * 0.05, 2),
            ),
            ScoreComponent(name="options", raw=options_score, contribution=round(options_score * 0.03, 2)),
        ]
        for family, contribution in family_contributions.items():
            component_values.append(
                ScoreComponent(
                    name=f"family:{family}",
                    raw=family_raw[family],
                    cap=self.family_caps.get(family),
                    contribution=contribution,
                    note="Capped so correlated strategies cannot stack unlimited confidence.",
                )
            )
        raw_component_score = sum(component.contribution for component in component_values)
        base_score = min(raw_component_score, 86.0)
        final_score = max(
            0,
            min(
                100,
                round(
                    base_score
                    + independent_bonus
                    - duplicate_penalty
                    - conflict_penalty
                    - freshness_penalty
                    - risk_penalty
                ),
            ),
        )
        confidence = final_score
        high_conviction = (
            final_score >= 97
            and independent_count >= 4
            and not conflicting
            and not stale_feeds
            and trend_score >= 95
            and chart_score >= 90
            and volume_liquidity_score >= 90
        )
        classification = (
            "high-conviction"
            if high_conviction
            else "turbo"
            if final_score >= 92 and independent_count >= 3 and not conflicting and not stale_feeds
            else "normal"
        )

        entry = representative.quote.ask if dominant_side != "bearish" else representative.quote.bid
        stop_distance = 0.035 if high_conviction else 0.04
        stop = (
            round(entry * (1 - stop_distance), 2)
            if dominant_side != "bearish"
            else round(entry * (1 + stop_distance), 2)
        )
        target = (
            round(entry * (1 + stop_distance * 2), 2)
            if dominant_side != "bearish"
            else round(entry * (1 - stop_distance * 2), 2)
        )
        reward = abs(target - entry)
        risk = abs(entry - stop)
        lifecycle = [
            OpportunityLifecycleState.SCANNED,
            OpportunityLifecycleState.QUALIFIED,
            OpportunityLifecycleState.WATCHING,
        ]
        rejection_reasons: list[str] = []
        rejection_codes: list[DecisionReasonCode] = []
        decision_reasons: list[DecisionReason] = []
        approval_status = "watching"
        if stale_feeds:
            approval_status = "rejected"
            rejection_reasons.append(f"Stale data: {', '.join(stale_feeds)}")
            rejection_codes.append(DecisionReasonCode.DATA_STALE)
            decision_reasons.append(
                DecisionReason(
                    code=DecisionReasonCode.DATA_STALE,
                    message=f"Stale feed(s): {', '.join(stale_feeds)}",
                    severity="blocker",
                )
            )
            lifecycle = [OpportunityLifecycleState.SCANNED, OpportunityLifecycleState.REJECTED]
        if conflicting:
            rejection_codes.append(DecisionReasonCode.CONFLICTING_SIGNALS)
            decision_reasons.append(
                DecisionReason(
                    code=DecisionReasonCode.CONFLICTING_SIGNALS,
                    message=f"Conflict penalty {conflict_penalty:.1f}: {'; '.join(conflict_messages)}",
                    severity="warning",
                )
            )

        breakdown = OpportunityScoreBreakdown(
            base_score=round(base_score, 2),
            family_contributions=family_contributions,
            components=component_values,
            independent_confirmation_bonus=round(independent_bonus, 2),
            duplicate_signal_penalty=round(duplicate_penalty, 2),
            conflict_penalty=round(conflict_penalty, 2),
            freshness_penalty=round(freshness_penalty, 2),
            risk_penalty=round(risk_penalty, 2),
            final_score=final_score,
            explanation=(
                f"Score {final_score}: capped base {base_score:.1f} from raw {raw_component_score:.1f} "
                f"+ independent {independent_bonus:.1f} "
                f"- duplicates {duplicate_penalty:.1f} - conflicts {conflict_penalty:.1f} "
                f"- freshness {freshness_penalty:.1f} - risk {risk_penalty:.1f}."
            ),
        )
        timeframe_scores = representative.trend_timeframe_scores

        return CompositeOpportunity(
            symbol=symbol,
            ticker=symbol,
            direction=representative.direction,
            score=final_score,
            opportunity_score=final_score,
            composite_opportunity_score=final_score,
            trend_score=trend_score,
            trend_score_1m=timeframe_scores.get("1m", trend_score),
            trend_score_5m=timeframe_scores.get("5m", trend_score),
            trend_score_15m=timeframe_scores.get("15m", trend_score),
            trend_score_1h=timeframe_scores.get("1h", trend_score),
            trend_score_daily=timeframe_scores.get("daily", trend_score),
            trend_score_weekly=timeframe_scores.get("weekly", trend_score),
            trend_timeframe_scores=timeframe_scores,
            chart_score=chart_score,
            catalyst_score=catalyst_score,
            catalyst_persistence_score=catalyst_persistence_score,
            options_score=options_score,
            execution_score=volume_liquidity_score,
            execution_quality_score=volume_liquidity_score,
            relative_strength_score=relative_strength_score,
            risk_score=representative.risk_meter,
            volume_liquidity_score=volume_liquidity_score,
            volatility_score=volatility_score,
            risk_meter=representative.risk_meter,
            high_conviction_candidate=high_conviction,
            high_conviction_eligible=high_conviction,
            strategy=", ".join(sorted({signal.family.value for signal in confirming}))
            if confirming
            else representative.strategy,
            thesis=self._thesis(confirming, conflicting, duplicate_signal_count, conflict_messages),
            quote=representative.quote,
            provenance=representative.provenance,
            trend_regime=representative.trend_regime,
            chart_patterns=representative.chart_patterns,
            support=representative.support,
            resistance=representative.resistance,
            vwap=representative.vwap,
            bar_data_timestamp=representative.bar_data_timestamp,
            detected_strategies=[item.strategy for item in ranked],
            raw_strategy_signals=raw_evidence,
            confirming_signals=confirming,
            conflicting_signals=conflicting,
            independent_confirmation_count=independent_count,
            confidence=confidence,
            classification=classification,
            proposed_entry=round(entry, 2),
            stop=stop,
            targets=[target],
            reward_risk=round(reward / risk, 2) if risk else 0,
            spread=representative.quote.spread,
            expected_slippage=round(
                max(representative.quote.spread / 2, representative.quote.last * 0.0008), 4
            ),
            risk_amount=0.0,
            proposed_position_size=0.0,
            approval_status=approval_status,
            rejection_reasons=rejection_reasons,
            approval_reasons=[],
            rejection_reason_codes=rejection_codes,
            approval_reason_codes=[],
            decision_reasons=decision_reasons,
            last_data_timestamp=representative.quote.timestamp,
            data_freshness=quote_freshness,
            freshness_by_feed=freshness_by_feed,
            lifecycle=lifecycle,
            raw_strategy_signal_count=len(ranked),
            opportunity_score_breakdown=breakdown,
        )

    def _find_conflicts(
        self, ranked: list[Opportunity], dominant_side: str
    ) -> tuple[set[int], list[str]]:
        conflict_indexes: set[int] = set()
        messages: list[str] = []
        for index, opportunity in enumerate(ranked):
            side = _side(opportunity.direction)
            if side != "neutral" and side != dominant_side:
                conflict_indexes.add(index)
                messages.append(
                    f"{opportunity.strategy} is {side} while composite direction is {dominant_side}"
                )
        for (first_index, first), (second_index, second) in combinations(enumerate(ranked), 2):
            reason = CONFLICTING_STRATEGY_PAIRS.get(frozenset({first.strategy, second.strategy}))
            if reason:
                conflict_indexes.add(first_index)
                conflict_indexes.add(second_index)
                messages.append(reason)
        return conflict_indexes, sorted(set(messages))

    def _thesis(
        self,
        confirming: list[SignalEvidence],
        conflicting: list[SignalEvidence],
        duplicate_signal_count: int,
        conflict_messages: list[str],
    ) -> str:
        confirmations = (
            ", ".join(sorted({signal.family.value.replace("_", " ") for signal in confirming}))
            or "no independent confirmation"
        )
        conflicts = ", ".join(sorted({signal.strategy.replace("_", " ") for signal in conflicting}))
        note = f"Independent confirmations: {confirmations}."
        if duplicate_signal_count:
            note += f" {duplicate_signal_count} correlated signal(s) were capped."
        if conflicts:
            note += f" Conflicts reduced confidence: {conflicts}."
        if conflict_messages:
            note += f" {'; '.join(conflict_messages)}."
        return note
