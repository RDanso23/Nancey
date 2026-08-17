from pathlib import Path

root = Path(__file__).resolve().parents[1]
path = root / "backend/app/domain/validation.py"
text = path.read_text()
old = '''            "position_sizing_rules": {
                "max_position_concentration_pct": self.settings.nancy_max_position_concentration_pct,
                "max_high_conviction_exposure_pct": self.settings.nancy_max_high_conviction_exposure_pct,
                "max_simultaneous_positions": self.settings.nancy_max_simultaneous_positions,
            },
'''
prepared = '''            "position_sizing_rules": {
                "turbo_risk_pct": 0.07,
                "normal_risk_pct": 0.02,
                "max_concentration_pct": self.settings.nancy_max_position_concentration_pct,
                "max_high_conviction_exposure_pct": self.settings.nancy_max_high_conviction_exposure_pct,
            },
'''
if old not in text:
    raise RuntimeError("current validation position-sizing block not found")
path.write_text(text.replace(old, prepared, 1))
Path(__file__).unlink()
print("signal-risk validation anchor prepared")
