from pydantic import BaseModel


class OptionContract(BaseModel):
    symbol: str
    underlying: str
    expiration: str
    strike: float
    right: str
    bid: float
    ask: float
    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None
    vega: float | None = None
    implied_volatility: float | None = None
    open_interest: int | None = None
    volume: int | None = None


class OptionsIntelligenceEngine:
    @staticmethod
    def valid_quote(contract: OptionContract) -> bool:
        """Fail closed for invalid or crossed option quotes."""
        from math import isfinite

        return (
            isfinite(contract.bid)
            and isfinite(contract.ask)
            and 0 <= contract.bid <= contract.ask
            and contract.ask > 0
        )

    def rank_long_premium(self, contracts: list[OptionContract]) -> list[OptionContract]:
        def quality(contract: OptionContract) -> float:
            mid = (contract.bid + contract.ask) / 2
            spread = (contract.ask - contract.bid) / mid if mid else 1
            liquidity = (contract.volume or 0) + (contract.open_interest or 0) * 0.1
            delta_quality = 1 - abs((abs(contract.delta or 0.45)) - 0.45)
            return liquidity * delta_quality - spread * 1000

        return sorted((c for c in contracts if self.valid_quote(c)), key=quality, reverse=True)


class ExpectedMoveEngine:
    def from_atm_straddle(self, call_mid: float, put_mid: float, underlying_price: float) -> float:
        if underlying_price <= 0:
            return 0.0
        return round((call_mid + put_mid) / underlying_price, 4)

    def actual_exceeds_expected(self, actual_move_pct: float, expected_move_pct: float) -> bool:
        return actual_move_pct > expected_move_pct > 0
