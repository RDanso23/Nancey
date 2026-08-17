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

# Preserve the correct legacy blocker while fixing its original math: total portfolio
# exposure, not the largest-position concentration, triggers this blocker.
risk_path = root / "backend/app/domain/risk.py"
risk_text = risk_path.read_text()
anchor = '''        if concentration_breach:\n            score = max(score, 75)\n            blockers.append("Position concentration limit exceeded")\n        if open_risk_pct >= self.settings.nancy_max_open_risk_pct:\n'''
replacement = '''        if concentration_breach:\n            score = max(score, 75)\n            blockers.append("Position concentration limit exceeded")\n        total_exposure_pct = total_exposure / equity if equity else 0.0\n        if total_exposure_pct >= self.settings.nancy_max_portfolio_exposure_pct:\n            score = max(score, 75)\n            blockers.append("Maximum portfolio exposure reached")\n        if open_risk_pct >= self.settings.nancy_max_open_risk_pct:\n'''
if anchor not in risk_text:
    raise RuntimeError("post-patch risk blocker anchor missing")
risk_path.write_text(risk_text.replace(anchor, replacement, 1))

Path(__file__).unlink()
print("signal-risk compatibility corrections applied")
