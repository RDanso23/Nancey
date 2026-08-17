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
    '        correlation_note = (\n            "Portfolio is materially correlated by sector"\n            if sector_concentration > self.settings.nancy_max_sector_exposure_pct\n            else "No material concentration detected"\n        )\n',
    '        correlation_note = (\n            "Portfolio is materially correlated by sector"\n            if sector_concentration >= 0.40\n            else "No material concentration detected"\n        )\n',
    1,
)
risk.write_text(text)
Path(__file__).unlink()
