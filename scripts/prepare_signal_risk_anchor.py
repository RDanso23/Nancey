from pathlib import Path

root = Path(__file__).resolve().parents[1]

# Prepare the current frozen-validation metadata for the main patch's expected block.
validation = root / "backend/app/domain/validation.py"
text = validation.read_text()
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
validation.write_text(text.replace(old, prepared, 1))

# Preserve a correct total-portfolio exposure blocker when the main patch replaces
# the legacy (incorrect) concentration-vs-portfolio comparison.
risk = root / "backend/app/domain/risk.py"
risk_text = risk.read_text()
legacy = '''        if concentration >= self.settings.nancy_max_portfolio_exposure_pct:
            score = max(score, 75)
            blockers.append("Maximum portfolio exposure reached")
'''
correct_total = legacy + '''        total_exposure_pct = total_exposure / equity if equity else 0.0
        if total_exposure_pct >= self.settings.nancy_max_portfolio_exposure_pct:
            score = max(score, 75)
            blockers.append("Maximum portfolio exposure reached")
'''
if legacy not in risk_text:
    raise RuntimeError("legacy portfolio exposure blocker not found")
risk.write_text(risk_text.replace(legacy, correct_total, 1))

Path(__file__).unlink()
print("signal-risk anchors prepared")
