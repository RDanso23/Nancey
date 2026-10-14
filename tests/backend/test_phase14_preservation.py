import importlib.util
import json
from pathlib import Path


def test_production_strategy_risk_scoring_settings_and_verified_gates_preserved():
    root = Path(__file__).parents[2]
    spec = importlib.util.spec_from_file_location("preservation", root/"scripts/strategy_preservation.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    expected = json.loads((root/"tests/fixtures/phase14-strategy-fingerprint.json").read_text())
    assert expected["reference"] == "1ab54dd5a7efa7ccb2dc14b68a2069d7ef1a79d0"
    assert module.snapshot() == expected["fingerprints"]
