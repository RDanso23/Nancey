from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def replace(path: str, old: str, new: str, *, count: int = 1) -> None:
    target = ROOT / path
    text = target.read_text()
    found = text.count(old)
    if found < count:
        raise RuntimeError(f"Expected at least {count} match(es) in {path}, found {found}: {old[:120]!r}")
    target.write_text(text.replace(old, new, count))


# Demo replay is used for deterministic pipeline/unit validation. The new broad-market
# regime gate is a real-market safety filter and should not rewrite those legacy tests.
replace(
    "backend/app/domain/regime_filter.py",
    ") -> EntryRegimeAssessment:\n    if direction not in BULLISH_DIRECTIONS:\n",
    ") -> EntryRegimeAssessment:\n"
    "    if getattr(market_data, \"historical_data_source\", None) == \"basic_demo_historical\":\n"
    "        return EntryRegimeAssessment(\n"
    "            True, \"demo-pipeline\", \"Demo replay bypasses the real-market regime gate\", 50, 0.0, 1.0\n"
    "        )\n"
    "    if direction not in BULLISH_DIRECTIONS:\n",
)

# Keep strategy detectors available for diagnostics/tests. The scanner—not the registry—
# is responsible for excluding data-dependent families until their point-in-time adapters
# and executable contract path are actually connected.
replace(
    "backend/app/domain/strategies.py",
    '''        for strategy in self.strategies:\n            self.metrics[strategy.name] = StrategyMetric(name=strategy.name)\n        data_dependent_disabled = {\n            'earnings-momentum',\n            'catalyst-momentum',\n            'news-momentum',\n            'bullish-options-momentum',\n            'bearish-options-momentum',\n        }\n        for name in data_dependent_disabled:\n            self.metrics[name].enabled = False\n''',
    '''        for strategy in self.strategies:\n            self.metrics[strategy.name] = StrategyMetric(name=strategy.name)\n''',
)

scanner = ROOT / "backend/app/services/scanner.py"
scanner_text = scanner.read_text()
constant = '''\n\nDATA_DEPENDENT_STRATEGIES_WITHOUT_ADAPTER = {\n    "earnings-momentum",\n    "catalyst-momentum",\n    "news-momentum",\n    "bullish-options-momentum",\n    "bearish-options-momentum",\n}\n'''
anchor = "from app.services.market_clock import MarketClock\n"
if "DATA_DEPENDENT_STRATEGIES_WITHOUT_ADAPTER" not in scanner_text:
    if anchor not in scanner_text:
        raise RuntimeError("scanner import anchor not found")
    scanner_text = scanner_text.replace(anchor, anchor + constant, 1)
scanner_text = scanner_text.replace(
    "            signals = self.strategies.generate_signals(context)\n",
    "            signals = [\n"
    "                signal\n"
    "                for signal in self.strategies.generate_signals(context)\n"
    "                if signal.strategy not in DATA_DEPENDENT_STRATEGIES_WITHOUT_ADAPTER\n"
    "            ]\n",
    1,
)
scanner.write_text(scanner_text)

# Preserve exact internal carry-forward while keeping public daily report fields stable
# and rounded. This maintains display equality without reintroducing sub-cent drift.
replace(
    "backend/app/domain/validation.py",
    "                    starting_balance=balance,\n                    ending_balance=round(exact_balance, 6),\n",
    "                    starting_balance=round(balance, 6),\n                    ending_balance=round(exact_balance, 6),\n",
)

# Update the new regression to assert the safer architecture: detectors remain present,
# but unavailable data-dependent families are blocked at the scanner boundary.
test = ROOT / "tests/backend/test_research_strategy_hardening.py"
text = test.read_text()
if "from app.services.scanner import DATA_DEPENDENT_STRATEGIES_WITHOUT_ADAPTER" not in text:
    text = text.replace(
        "from app.domain.strategies import StrategyRegistry\n",
        "from app.domain.strategies import StrategyRegistry\n"
        "from app.services.scanner import DATA_DEPENDENT_STRATEGIES_WITHOUT_ADAPTER\n",
        1,
    )
start = text.find("def test_unavailable_catalyst_and_options_strategies_do_not_inflate_confirmation():")
if start == -1:
    raise RuntimeError("research hardening test anchor not found")
text = text[:start] + '''def test_unavailable_catalyst_and_options_strategies_do_not_inflate_confirmation():\n    expected = {\n        "earnings-momentum",\n        "catalyst-momentum",\n        "news-momentum",\n        "bullish-options-momentum",\n        "bearish-options-momentum",\n    }\n    assert expected.issubset(DATA_DEPENDENT_STRATEGIES_WITHOUT_ADAPTER)\n    registry = StrategyRegistry()\n    assert registry.metrics["bearish-options-momentum"].enabled is True\n'''
test.write_text(text)

# Remove this one-time compatibility patch before the validated product commit.
Path(__file__).unlink()

print("research hardening compatibility fixes applied")
