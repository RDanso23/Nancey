from pathlib import Path


def replace_once(path: str, old: str, new: str) -> None:
    file = Path(path)
    text = file.read_text()
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f"Expected one match in {path}, found {count}: {old[:100]!r}")
    file.write_text(text.replace(old, new, 1))


PAPER = "backend/app/services/paper_session.py"
RUNTIME = "backend/app/services/trading_engine.py"

replace_once(
    PAPER,
    '''    PaperSessionState,\n)\n''',
    '''    PaperSessionState,\n    SignalDirection,\n)\n''',
)

replace_once(
    PAPER,
    '''from app.services.scanner import MarketScanner\n\n\nclass AutonomousPaperTrader:\n''',
    '''from app.services.scanner import MarketScanner\n\n\nUNSUPPORTED_PAPER_DIRECTIONS = {\n    SignalDirection.SHORT,\n    SignalDirection.LONG_CALL,\n    SignalDirection.LONG_PUT,\n    SignalDirection.DEBIT_CALL_SPREAD,\n    SignalDirection.DEBIT_PUT_SPREAD,\n}\n\n\nclass AutonomousPaperTrader:\n''',
)

replace_once(
    PAPER,
    '''    async def _consider_entry(self, opportunity: CompositeOpportunity) -> dict[str, object]:\n        self.status.nancy_state = NancyState.EVALUATING\n''',
    '''    async def _consider_entry(self, opportunity: CompositeOpportunity) -> dict[str, object]:\n        if opportunity.direction in UNSUPPORTED_PAPER_DIRECTIONS:\n            reason = (\n                f"{opportunity.direction.value} execution is unavailable in autonomous paper mode; "\n                "underlying stock substitution is prohibited"\n            )\n            await self._journal_rejection(opportunity, [reason])\n            return {\"action\": \"rejected\", \"symbol\": opportunity.symbol, \"reasons\": [reason]}\n        self.status.nancy_state = NancyState.EVALUATING\n''',
)

replace_once(
    RUNTIME,
    '''            HealthCheck(name="user_authentication", ok=True, detail="Session architecture present; production IdP/passkey integration required"),\n''',
    '''            HealthCheck(\n                name="user_authentication",\n                ok=self.settings.mutation_token_configured,\n                detail=(\n                    "Operator mutation token configured"\n                    if self.settings.mutation_token_configured\n                    else "Operator authentication token not configured"\n                ),\n            ),\n''',
)

print("Applied final execution and live-readiness guards.")
