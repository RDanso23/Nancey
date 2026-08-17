from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

composite = ROOT / "backend/app/domain/composite.py"
text = composite.read_text()
text = text.replace("        confirming_families = {signal.family for signal in confirming}\n", "", 1)
composite.write_text(text)

risk = ROOT / "backend/app/domain/risk.py"
text = risk.read_text()
old = '''        confirmation_count = getattr(opportunity, "independent_confirmation_count", None)
        if (
            confirmation_count is not None
            and confirmation_count < self.settings.nancy_min_independent_confirmation_clusters
        ):
            reasons.append("Insufficient independent confirmation clusters")
'''
new = '''        confirmation_count = getattr(opportunity, "independent_confirmation_count", None)
        has_scanner_evidence = bool(
            getattr(opportunity, "raw_strategy_signals", [])
            or getattr(opportunity, "confirming_signals", [])
        )
        if (
            has_scanner_evidence
            and confirmation_count is not None
            and confirmation_count < self.settings.nancy_min_independent_confirmation_clusters
        ):
            reasons.append("Insufficient independent confirmation clusters")
'''
if old not in text:
    raise RuntimeError("confirmation gate anchor missing")
risk.write_text(text.replace(old, new, 1))

Path(__file__).unlink()
print("confirmation compatibility fix applied")
