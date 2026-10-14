"""Exchange-time feature diagnostics, NOT proof of original feed delivery or bar revisions."""

import math
from dataclasses import dataclass, field

MINUTE_NS = 60_000_000_000
RULE_SOURCE = "https://docs.alpaca.markets/us/docs/market-data-faq#how-are-bars-aggregated"
RULE_VERSION = "alpaca-minute-conditions-2026-09-21-v1"


def minute_rule(tape, conditions):
    """Supplier minute-bar update flags (open/close, high/low, volume).

    Tape-specific meanings matter: B is volume-only on CTA, but all-fields on UTP.
    Unknown or absent metadata cannot silently become a regular print.
    """
    if tape not in {"A", "B", "C"} or not isinstance(conditions, list) or not conditions:
        return None
    rules = []
    for condition in conditions:
        if not isinstance(condition, str):
            return None
        all_fields = condition in {"F", "K", "L", "O", "T", "X", "5", "6"}
        all_fields |= tape in {"A", "B"} and condition in {" ", "E"}
        all_fields |= tape == "C" and condition in {"@", "A", "B", "D", "Y"}
        volume_only = condition in {"C", "H", "I", "N", "P", "R", "U", "V", "Z", "4", "7"}
        volume_only |= tape in {"A", "B"} and condition == "B"
        volume_only |= tape == "C" and condition in {"G", "W"}
        if all_fields:
            rules.append((True, True, True))
        elif volume_only:
            rules.append((False, False, True))
        elif condition in {"M", "Q", "9"}:
            rules.append((False, False, False))
        else:
            return None
    return tuple(all(rule[index] for rule in rules) for index in range(3))


@dataclass
class TradeFeatureBuilder:
    symbol: str
    start_ns: int
    end_ns: int
    max_minute_identities: int = 100_000
    interval_ns: int | None = None
    last_ns: int | None = None
    cumulative_volume: int = 0
    cumulative_complete: bool = True
    open: float | None = None
    high: float | None = None
    low: float | None = None
    close: float | None = None
    volume: int = 0
    count: int = 0
    unknown_count: int = 0
    minute_ambiguities: int = 0
    oc_first_ns: int | None = None
    oc_last_ns: int | None = None
    oc_first_prices: set = field(default_factory=set)
    oc_last_prices: set = field(default_factory=set)
    identities: dict = field(default_factory=dict)
    totals: dict = field(default_factory=lambda: {"observed_trades": 0, "unknown_condition_trades": 0, "invalid_trades": 0, "duplicates_suppressed": 0, "conflicting_identities": 0, "equal_timestamp_order_ambiguities": 0, "missing_identity_metadata": 0})
    last_price: float | None = None

    def observe(self, raw, timestamp_ns):
        if not self.start_ns <= timestamp_ns < self.end_ns:
            raise ValueError("Research trade outside regular-session scope")
        if self.last_ns is not None and timestamp_ns < self.last_ns:
            raise ValueError("Raw trades not chronological")
        closed = None
        interval = timestamp_ns // MINUTE_NS * MINUTE_NS
        if self.interval_ns is not None and interval != self.interval_ns:
            closed = self.completed(self.interval_ns + MINUTE_NS)
            self.open = self.high = self.low = self.close = None
            self.volume = self.count = self.unknown_count = 0
            self.minute_ambiguities = 0
            self.oc_first_ns = self.oc_last_ns = None
            self.oc_first_prices.clear()
            self.oc_last_prices.clear()
            self.identities.clear()
        self.interval_ns = interval
        self.totals["observed_trades"] += 1
        price, size = raw.get("p"), raw.get("s")
        valid = isinstance(price, (int, float)) and not isinstance(price, bool) and math.isfinite(price) and price > 0
        valid &= isinstance(size, int) and not isinstance(size, bool) and size > 0
        rule = minute_rule(raw.get("z"), raw.get("c"))
        if self.last_ns == timestamp_ns and price != self.last_price:
            self.totals["equal_timestamp_order_ambiguities"] += 1
            self.minute_ambiguities += 1
        self.last_ns, self.last_price = timestamp_ns, price
        if not valid:
            self.totals["invalid_trades"] += 1
            self.unknown_count += 1
            self.cumulative_complete = False
            return closed
        identity = (raw.get("z"), raw.get("x"), raw.get("i"))
        content = (timestamp_ns, price, size, tuple(raw.get("c") or []))
        if isinstance(identity[0], str) and isinstance(identity[1], str) and isinstance(identity[2], (str, int)) and not isinstance(identity[2], bool):
            prior = self.identities.get(identity)
            if prior is not None:
                if prior == content:
                    self.totals["duplicates_suppressed"] += 1
                else:
                    self.totals["conflicting_identities"] += 1
                    self.unknown_count += 1
                    self.cumulative_complete = False
                return closed
            if len(self.identities) >= self.max_minute_identities:
                self.unknown_count += 1
                self.cumulative_complete = False
                raise ValueError("Minute identity budget exceeded; research fails closed")
            self.identities[identity] = content
        else:
            self.totals["missing_identity_metadata"] += 1
            self.unknown_count += 1
            self.cumulative_complete = False
        if rule is None:
            self.totals["unknown_condition_trades"] += 1
            self.unknown_count += 1
            self.cumulative_complete = False
            return closed
        oc, hl, volume = rule
        if oc:
            if self.oc_first_ns is None:
                self.oc_first_ns = timestamp_ns
            if self.oc_first_ns == timestamp_ns and len(self.oc_first_prices) < 2:
                self.oc_first_prices.add(price)
            if self.oc_last_ns != timestamp_ns:
                self.oc_last_prices.clear()
                self.oc_last_ns = timestamp_ns
            if len(self.oc_last_prices) < 2:
                self.oc_last_prices.add(price)
            if self.open is None:
                self.open = price
            self.close = price
        if hl:
            self.high = price if self.high is None else max(self.high, price)
            self.low = price if self.low is None else min(self.low, price)
        if volume:
            self.volume += size
            self.cumulative_volume += size
            self.count += 1
        return closed

    def completed(self, clock_ns):
        if self.interval_ns is None:
            return None
        available = self.interval_ns + MINUTE_NS
        if clock_ns < available:
            raise ValueError("Future completed candle requested")
        ordering_unknown = len(self.oc_first_prices) > 1 or len(self.oc_last_prices) > 1
        return {"symbol": self.symbol, "interval_start_ns": self.interval_ns, "available_ns": available, "open": self.open, "high": self.high, "low": self.low, "close": self.close, "volume": self.volume, "trade_count": self.count, "research_regular_session_cumulative_volume": self.cumulative_volume, "unknown_trades": self.unknown_count, "equal_timestamp_order_ambiguities": self.minute_ambiguities, "open_close_order_ambiguous": ordering_unknown, "feature_usable_for_research": self.unknown_count == 0 and not ordering_unknown and all(value is not None for value in (self.open, self.high, self.low, self.close)), "availability_proven": False, "fidelity": "EXCHANGE_TIME_RESEARCH_ONLY"}

    def prefix(self, clock_ns):
        if self.last_ns is None or clock_ns < (self.last_ns + 999) // 1000 * 1000:
            raise ValueError("Future raw trade requested")
        return {"source_timestamp_ns": self.last_ns, "available_ns": (self.last_ns + 999) // 1000 * 1000, "known_regular_session_volume": self.cumulative_volume, "all_conditions_supported": self.cumulative_complete, "availability_proven": False}
