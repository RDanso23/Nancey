"""Explicit capability coverage. Self-declared flags and research sidecars prove nothing."""

from app.domain.monthly import fingerprint
from app.services.market_clock import EASTERN

SOURCES = {
    "bars_and_corrections": {"url": "https://www.nyse.com/data-products/catalog/daily-taq", "supports": "SIP trades/quotes, master, admin and LULD files; verify publication timestamps, sequences and correction semantics", "does_not_prove": "Original Alpaca/Nancy delivery times or vendor snapshot/cache state"},
    "halts_and_luld": {"url": "https://www.nyse.com/publicdocs/nyse/data/Daily_TAQ_Client_Spec_v3.3.pdf", "supports": "CTA/UTP admin and quote/trade LULD message history", "does_not_prove": "Completeness merely because a halt-search page returned no results"},
    "halt_search": {"url": "https://www.nasdaqtrader.com/trader.aspx?id=tradinghaltsearch", "supports": "Official searchable one-year halt history, useful corroboration", "does_not_prove": "Full intraday LULD bands, reception history, or complete machine-readable scope"},
    "corporate_actions": {"url": "https://www.nyse.com/publicdocs/nyse/NYSE_Market_Event_Feed_Factsheet.pdf", "supports": "NYSE Group actions with publish/effective-date filters and security identity", "does_not_prove": "All markets or implemented position/cash entitlement accounting"},
    "alpaca_actions": {"url": "https://docs.alpaca.markets/us/v1.1/reference/corporateactions-1", "supports": "Historical process-date actions; existing downloader can acquire them", "does_not_prove": "Original announcement visibility, absence of revisions, or action coverage completeness"},
    "security_master": {"url": "https://www.nyse.com/market-data/reference", "supports": "Historical exchange security reference files with licensing/coverage verification", "does_not_prove": "Alpaca's historical most-actives/movers responses and refresh/fallback timing"},
    "vendor_delivery": {"url": "https://docs.alpaca.markets/us/docs/real-time-stock-pricing-data", "supports": "Prospectively capture bars/updated bars, trades/corrections, status and LULD when supplied", "does_not_prove": "A past REST query re-creates original stream arrival order"},
    "snapshots_and_universe": {"url": "https://docs.alpaca.markets/us/reference/stocksnapshots-1", "supports": "Record actual snapshot and screener responses, feed, call/receive times and failures prospectively", "does_not_prove": "Regular-session volume sums reproduce dailyBar/prevDailyBar or dynamic screener semantics"},
    "news_sec_macro": {"url": "https://www.sec.gov/search-filings/edgar-application-programming-interfaces", "supports": "Actual timestamped filings plus separately licensed news/macro release and revision histories", "does_not_prove": "EDGAR alone provides news/macro feeds or original Nancy reception times"},
}


def capability_report(manifest, category="RETROSPECTIVE", settings=None):
    """No report or quality flag is accepted as an independently enrolled receipt."""
    source = manifest.get("source")
    raw = source == "alpaca" and manifest.get("real_data") is True
    rows = [
        {"capability": "raw_equity_archive", "status": "AVAILABLE_CHECKSUM_VALIDATED" if raw else "UNAVAILABLE", "required": True, "note": "Content integrity is checked by tape.load; it is not point-in-time proof"},
        {"capability": "point_in_time_bars_and_delivery", "status": "UNAVAILABLE", "required": True, "source_candidates": ["bars_and_corrections", "vendor_delivery"], "note": "No independently enrolled event/revision/receipt evidence adapter; final bars or reconstructed bars cannot certify availability"},
        {"capability": "historical_halts_luld", "status": "UNAVAILABLE", "required": True, "source_candidates": ["halts_and_luld", "halt_search"], "note": "Complete dated symbol/venue/session coverage, initial state, sequences and gap checks are required"},
        {"capability": "corporate_action_coverage_and_entitlements", "status": "UNAVAILABLE_OR_UNSUPPORTED", "required": True, "source_candidates": ["corporate_actions", "alpaca_actions", "security_master"], "note": "Scope/revision proof plus action-specific position/cash accounting are required; empty results cannot certify absence"},
        {"capability": "production_snapshot_volumes", "status": "UNAVAILABLE", "required": True, "source_candidates": ["snapshots_and_universe", "vendor_delivery"], "note": "dailyBar/prevDailyBar and stream volume state cannot be replaced with RTH-only reconstructed volume"},
        {"capability": "production_universe_and_driver", "status": "UNAVAILABLE", "required": True, "source_candidates": ["security_master", "snapshots_and_universe"], "note": "Original most-actives/movers, membership refresh times/failures, curated fallback, feed and event scheduling need recordings; SPY-only is not production parity"},
        {"capability": "historical_trade_condition_normalization", "status": "NOT_VERIFIED", "required": True, "note": "Cached raw trades retain CTA tape/venue codes; normalized v1 execution payloads omit them. Frozen filters accept @ but not CTA regular-sale space codes. A tape-aware, audited execution adapter is required; diagnostic aggregation does not change those filters"},
        {"capability": "news_sec_macro_where_used", "status": "UNAVAILABLE", "required": "CONDITIONAL", "source_candidates": ["news_sec_macro"], "note": "Preserve publication/acceptance, revisions and observed receive times for each enabled input"},
        {"capability": "historical_options_contracts", "status": "UNAVAILABLE", "required": False, "note": "Equities-only archive; no underlying-derived option results"},
        {"capability": "preperiod_model_provenance", "status": "UNAVAILABLE" if category == "HISTORICAL_AS_OF" else "NOT_REQUIRED_FOR_EXPLICIT_RETROSPECTIVE", "required": category == "HISTORICAL_AS_OF", "note": "Today's frozen model remains retrospective, never historically out-of-sample"},
    ]
    # True metadata flags still do not prove that independent evidence exists.
    asserted = [key for key in ("point_in_time_bars", "historical_halts_complete", "corporate_actions_complete") if manifest.get("quality", {}).get(key) is True]
    if settings:
        feed = settings.nancy_realtime_market_data_feed
        rows.append({"capability": "frozen_feed_parity", "status": "MATCHING_FEED_LABEL_ONLY" if manifest.get("feed") == feed else "MISMATCH", "required": True, "historical_feed": manifest.get("feed"), "frozen_production_feed": feed, "note": "Changing IEX/SIP changes inputs and is not exact production parity; matching labels alone do not prove snapshot/driver parity"})
    return {"format": "historical-evidence-coverage-v1", "fidelity": "VERIFIED_EXECUTION_REPLAY_UNAVAILABLE", "execution_verified": False, "official_validation": "INVALID", "source_manifest_sha256": fingerprint(manifest), "capabilities": rows, "unverified_quality_assertions": asserted, "sources": SOURCES, "research_backtest": {"separate_mode_required": True, "execution_verified": False, "official_validation": "INVALID", "note": "Exchange-time reconstructed features are useful diagnostic inputs, not proof of strategy profitability or exact fills"}}


def cached_session_coverage(tape, sessions):
    """Audit actual cached rows, even when missing universe prevents strategy preflight."""
    results = []
    symbols = sorted({symbol for symbol, kind in tape._by_key if kind in {"bar", "quote", "trade"}})
    for day in sessions:
        for symbol in symbols:
            row = {"date": day["date"], "symbol": symbol}
            for kind in ("bar", "quote", "trade"):
                counts = {"records": 0, "frozen_filter_eligible": 0, "missing_production_volume_inputs": 0}
                if hasattr(tape, "connect"):
                    import pandas as pd

                    allowed = "'R','@'" if kind == "quote" else "'@'"
                    db = tape.connect()
                    try:
                        found = db.execute("SELECT COUNT(*),COALESCE(SUM(NOT EXISTS(SELECT 1 FROM json_each(json_extract(event,'$.payload.conditions')) WHERE value NOT IN (" + allowed + "))),0),COALESCE(SUM(json_type(event,'$.payload.production_daily_volume') IS NULL OR json_type(event,'$.payload.production_previous_daily_volume') IS NULL),0) FROM events WHERE symbol=? AND kind=? AND timestamp_ns>=? AND timestamp_ns<?", (symbol, kind, pd.Timestamp(day["open"]).value, pd.Timestamp(day["close"]).value)).fetchone()
                        counts = dict(zip(counts, found, strict=True))
                    finally:
                        db.close()
                else:
                    allowed = {"R", "@"} if kind == "quote" else {"@"}
                    for event in tape.interval_events(symbol, kind, day["open"], day["close"]):
                        counts["records"] += 1
                        counts["frozen_filter_eligible"] += not set(event.payload.get("conditions", [])) - allowed
                        counts["missing_production_volume_inputs"] += not all(key in event.payload for key in ("production_daily_volume", "production_previous_daily_volume"))
                if kind == "bar":
                    counts.pop("frozen_filter_eligible")
                    counts.pop("missing_production_volume_inputs")
                elif kind == "trade":
                    counts.pop("missing_production_volume_inputs")
                row[kind] = counts
            prior = {event.timestamp.astimezone(EASTERN).date() for event in tape._by_key.get((symbol, "bar"), []) if event.available_at < day["open"]}
            row["prior_bar_dates_available"] = len(prior)
            row["normalization_note"] = "Frozen execution filters are reported unchanged; raw CTA regular-sale space codes must not be silently relabeled without a verified tape-aware adapter"
            results.append(row)
    return results
