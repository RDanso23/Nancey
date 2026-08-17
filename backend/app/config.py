from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", ".env.example"),
        env_prefix="",
        case_sensitive=False,
        extra="ignore",
    )

    nancy_env: str = "development"
    nancy_secret_key: SecretStr = Field(default=SecretStr("change-me-before-live"))
    nancy_control_api_key: SecretStr | None = None
    nancy_database_url: str = "sqlite+aiosqlite:///./nancy.db"
    nancy_redis_url: str = "redis://localhost:6379/0"
    nancy_trading_mode: Literal["paper", "live"] = "paper"
    nancy_market_data_mode: Literal["basic", "full_market"] = "basic"
    nancy_market_data_alpaca_feed: Literal["iex", "sip", "delayed_sip"] = "iex"
    nancy_market_data_cache_seconds: float = 10.0
    nancy_live_stream_enabled: bool = True
    nancy_live_news_stream_enabled: bool = True
    nancy_parallel_scan_concurrency: int = Field(default=12, ge=1, le=64)
    nancy_parallel_scan_failure_ratio_halt: float = Field(default=0.50, ge=0.10, le=1.0)
    nancy_simultaneous_event_window_ms: int = Field(default=250, ge=0, le=5000)
    nancy_spike_trade_window_seconds: float = Field(default=5.0, ge=0.25, le=60.0)
    nancy_spike_price_move_pct: float = Field(default=0.0125, ge=0.001, le=0.20)
    nancy_spike_relative_volume: float = Field(default=1.75, ge=1.0, le=20.0)
    nancy_replay_historical_source: Literal["demo", "alpaca"] = "demo"
    nancy_replay_alpaca_feed: Literal["iex", "sip"] = "iex"
    nancy_replay_modeled_spread_bps: float = 10.0
    nancy_replay_require_real_execution_quotes: bool = True
    nancy_replay_execution_quote_lookback_seconds: int = Field(default=120, ge=10, le=1800)
    nancy_replay_news_lookback_minutes: int = Field(default=180, ge=5, le=1440)
    nancy_replay_option_feed: Literal["indicative", "opra"] = "indicative"
    nancy_live_trading_enabled: bool = False
    nancy_turbo_enabled: bool = True
    nancy_high_conviction_enabled: bool = True
    nancy_max_trades_per_day: int = 4
    nancy_max_exceptional_trades_per_day: int = 2
    nancy_exceptional_trade_min_expected_reward_usd: float = 500.0
    nancy_min_independent_confirmation_clusters: int = 2
    nancy_symbol_reentry_cooldown_minutes: int = 60
    nancy_min_minutes_to_close_for_new_trade: int = Field(default=75, ge=0, le=240)
    nancy_stalled_trade_minutes: int = Field(default=90, ge=15, le=360)
    nancy_stalled_trade_min_mfe_r: float = Field(default=0.50, ge=0.0, le=5.0)
    nancy_runner_target_r: float = Field(default=3.0, ge=2.0, le=10.0)
    nancy_max_simultaneous_positions: int = 3
    nancy_normal_risk_per_trade_pct: float = 0.015
    nancy_turbo_risk_per_trade_pct: float = 0.025
    nancy_high_conviction_risk_per_trade_pct: float = 0.05
    nancy_max_open_risk_pct: float = 0.06
    nancy_max_portfolio_exposure_pct: float = 0.90
    nancy_max_position_concentration_pct: float = 0.38
    nancy_max_high_conviction_exposure_pct: float = 0.75
    nancy_max_sector_exposure_pct: float = 0.55
    nancy_daily_hard_loss_pct: float = 0.07
    nancy_weekly_hard_drawdown_pct: float = 0.15
    nancy_monthly_hard_drawdown_pct: float = 0.20
    nancy_drawdown_caution_pct: float = 0.04
    nancy_drawdown_defensive_pct: float = 0.06
    nancy_profit_protection_start_pct: float = 0.12
    nancy_auto_start_paper_session: bool = False
    nancy_paper_loop_interval_seconds: float = 5.0
    nancy_paper_slippage_bps: float = 8.0
    nancy_paper_stale_quote_seconds: float = 30.0
    nancy_replay_stale_quote_seconds: float = 90.0
    nancy_allow_extended_hours_paper: bool = False
    nancy_stale_trade_seconds: float = 15.0
    nancy_stale_bar_seconds: float = 180.0
    nancy_stale_news_seconds: float = 900.0
    nancy_stale_sec_filing_seconds: float = 86_400.0
    nancy_stale_macro_seconds: float = 3_600.0
    nancy_signal_family_cap_momentum: float = 16.0
    nancy_signal_family_cap_breakout: float = 16.0
    nancy_signal_family_cap_trend: float = 14.0
    nancy_signal_family_cap_mean_reversion: float = 12.0
    nancy_signal_family_cap_catalyst: float = 14.0
    nancy_signal_family_cap_options: float = 10.0
    nancy_signal_family_cap_chart_pattern: float = 12.0
    nancy_signal_family_cap_relative_strength: float = 12.0
    nancy_signal_family_cap_vwap: float = 10.0
    nancy_ai_daily_spend_limit_usd: float = 10.0

    alpaca_paper_api_key: SecretStr | None = None
    alpaca_paper_secret_key: SecretStr | None = None
    alpaca_paper_base_url: str = "https://paper-api.alpaca.markets"
    alpaca_market_data_base_url: str = "https://data.alpaca.markets"

    alpaca_live_api_key: SecretStr | None = None
    alpaca_live_secret_key: SecretStr | None = None
    alpaca_live_base_url: str = "https://api.alpaca.markets"

    fred_api_key: SecretStr | None = None
    sec_user_agent: str = "Full Nancy research system contact@example.com"

    openai_api_key: SecretStr | None = None

    @property
    def is_live_configured(self) -> bool:
        return bool(self.alpaca_live_api_key and self.alpaca_live_secret_key)

    @property
    def is_paper_configured(self) -> bool:
        return bool(self.alpaca_paper_api_key and self.alpaca_paper_secret_key)

    @property
    def freshness_thresholds_seconds(self) -> dict[str, float]:
        return {
            "quotes": self.nancy_paper_stale_quote_seconds,
            "trades": self.nancy_stale_trade_seconds,
            "bars": self.nancy_stale_bar_seconds,
            "news": self.nancy_stale_news_seconds,
            "sec_filings": self.nancy_stale_sec_filing_seconds,
            "macro": self.nancy_stale_macro_seconds,
        }

    @property
    def signal_family_caps(self) -> dict[str, float]:
        return {
            "momentum": self.nancy_signal_family_cap_momentum,
            "breakout": self.nancy_signal_family_cap_breakout,
            "trend": self.nancy_signal_family_cap_trend,
            "mean_reversion": self.nancy_signal_family_cap_mean_reversion,
            "catalyst": self.nancy_signal_family_cap_catalyst,
            "options": self.nancy_signal_family_cap_options,
            "chart_pattern": self.nancy_signal_family_cap_chart_pattern,
            "relative_strength": self.nancy_signal_family_cap_relative_strength,
            "vwap": self.nancy_signal_family_cap_vwap,
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()
