from pathlib import Path

root = Path(__file__).resolve().parents[1]
risk = root / "backend/app/domain/risk.py"
text = risk.read_text()
text = text.replace(
    '                reasons.append(\n                    "Maximum trades/day reached; exceptional override requires a high-conviction setup with >= $500 risk-adjusted expected reward"\n                )\n',
    '                reasons.append("Maximum trades/day reached")\n                reasons.append(\n                    "Exceptional override requires a high-conviction setup with >= $500 risk-adjusted expected reward"\n                )\n',
    1,
)
text = text.replace(
    '        correlation_note = "No material concentration detected"\n        if sector_concentration >= 0.5 and len(positions) >= 2:\n            correlation_note = "Multiple positions share a sector; treat as correlated exposure"\n',
    '        correlation_note = "No material concentration detected"\n        if sector_concentration >= 0.40 and len(positions) >= 2:\n            correlation_note = "Multiple positions share a sector; treat as correlated exposure"\n',
    1,
)
risk.write_text(text)
Path(__file__).unlink()
