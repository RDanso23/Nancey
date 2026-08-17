from pathlib import Path

root = Path(__file__).resolve().parents[1]

# Correct regression fixtures so they isolate the intended invariants.
test_path = root / "tests/backend/test_signal_risk_integrity.py"
text = test_path.read_text()
text = text.replace(
    '    short = engine._score_bars(bars(count=10))\n    long = engine._score_bars(bars(count=60))\n',
    '    short = engine._score_bars(bars(drift=0.005 / 9, count=10))\n    long = engine._score_bars(bars(drift=0.005 / 59, count=60))\n',
    1,
)
text = text.replace(
    '    existing = Position(symbol="AAPL", qty=20, avg_entry_price=100, market_price=100, stop_price=95)\n',
    '    existing = Position(symbol="NVDA", qty=5, avg_entry_price=100, market_price=100, stop_price=80)\n',
    1,
)
text = text.replace(
    '    trend = TrendScore(symbol="X", score=90, timeframe_scores={"1m": 90})\n',
    '    trend = TrendScore(symbol="X", score=90, timeframe_scores={"1m": 90}, relative_strength=0.5, regime_note="bullish")\n',
    1,
)
if (
    'drift=0.005 / 9' not in text
    or 'symbol="NVDA", qty=5' not in text
    or 'relative_strength=0.5' not in text
):
    raise RuntimeError("signal-risk test fixture correction failed")
test_path.write_text(text)

Path(__file__).unlink()
print("signal-risk test fixtures corrected")
