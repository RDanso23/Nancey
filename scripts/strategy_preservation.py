"""Mechanical AST fingerprints: observation hooks do not authorize strategy changes."""

import argparse
import ast
import hashlib
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROTECTED = [
    "backend/app/config.py", "backend/app/domain/enums.py", "backend/app/domain/schemas.py",
    "backend/app/domain/risk.py", "backend/app/domain/composite.py", "backend/app/domain/scoring.py",
    "backend/app/domain/chart.py", "backend/app/domain/trend.py", "backend/app/domain/strategies.py",
    "backend/app/services/alpha_brain.py", "backend/app/services/alpha_calibration.py",
    "backend/app/services/alpha_discovery.py", "backend/app/services/alpha_scanner.py",
    "backend/app/services/alpha_profit_v4.py", "backend/app/services/alpha_traders.py",
    "backend/app/services/paper_session.py", "backend/app/services/autonomy.py",
    "backend/app/adapters/market_data/alpaca.py", "backend/app/adapters/broker/alpaca_paper.py",
    "backend/app/adapters/market_data/monthly.py", "backend/app/adapters/broker/monthly.py",
    "backend/app/services/monthly_replay.py",
]


class WithoutObservations(ast.NodeTransformer):
    def visit_ImportFrom(self, node):
        return None if node.module == "app.services.evidence_hooks" else node

    def visit_Expr(self, node):
        if isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name) and node.value.func.id == "observe":
            return None
        return self.generic_visit(node)

    def visit_AnnAssign(self, node):
        name = getattr(node.target, "id", "")
        if name.startswith(("nancy_phase14_", "nancy_forward_", "nancy_research_")):
            return None
        return self.generic_visit(node)

    def visit_Assign(self, node):
        if any(getattr(target, "id", "") == "RESEARCH_BACKTEST" for target in node.targets):
            return None
        return self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node):
        # The network wrapper is separately reviewed/tested; broker business logic is retained.
        return None if node.name == "_request" else self.generic_visit(node)

    def visit_ExceptHandler(self, node):
        self.generic_visit(node)
        if not node.body:
            node.body = [ast.Pass()]
        if node.name and not any(isinstance(child, ast.Name) and child.id == node.name for stmt in node.body for child in ast.walk(stmt)):
            node.name = None
        return node


def digest(source):
    tree = WithoutObservations().visit(ast.parse(source))
    return hashlib.sha256(ast.dump(tree, include_attributes=False).encode()).hexdigest()


def snapshot(ref=None):
    result = {}
    for name in PROTECTED:
        source = subprocess.check_output(["git", "show", f"{ref}:{name}"], cwd=ROOT, text=True) if ref else (ROOT/name).read_text()
        result[name] = digest(source)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--write-baseline", help="Explicit reviewed integration ref; mechanical test fixture only")
    args = parser.parse_args()
    fixture = ROOT / "tests/fixtures/phase14-strategy-fingerprint.json"
    if args.write_baseline:
        fixture.parent.mkdir(parents=True, exist_ok=True)
        fixture.write_text(json.dumps({"reference": args.write_baseline, "fingerprints": snapshot(args.write_baseline)}, indent=2)+"\n")
    else:
        expected = json.loads(fixture.read_text())["fingerprints"]
        actual = snapshot()
        changed = [name for name in expected if expected[name] != actual[name]]
        print(json.dumps({"production_strategy_preserved": not changed, "changed": changed}, indent=2))
        raise SystemExit(bool(changed))
