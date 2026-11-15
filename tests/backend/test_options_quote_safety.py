from app.domain.options import OptionContract, OptionsIntelligenceEngine


def contract(bid: float, ask: float) -> OptionContract:
    return OptionContract(
        symbol="NVDA261120C00165000",
        underlying="NVDA",
        expiration="2026-11-20",
        strike=165.0,
        right="call",
        bid=bid,
        ask=ask,
        volume=100,
        open_interest=100,
    )


def test_invalid_quotes_are_excluded_from_ranking():
    engine = OptionsIntelligenceEngine()
    valid = contract(0.50, 0.60)
    crossed = contract(0.70, 0.60)
    zero_ask = contract(0, 0)
    negative = contract(-0.10, 0.60)
    assert engine.rank_long_premium([crossed, zero_ask, valid, negative]) == [valid]


def test_all_invalid_quotes_produce_no_candidates():
    engine = OptionsIntelligenceEngine()
    assert engine.rank_long_premium([contract(1.20, 1.00)]) == []
