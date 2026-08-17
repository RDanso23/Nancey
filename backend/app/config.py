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
    nancy_api_mutation_token: SecretStr | None = None
    nancy_database_url: str = "sqlite+aiosqlite:///./nancy.db"
    nancy_redis_url: str = "redis://localhost:6379/0"
    nancy_trading_mode: Literal["paper", "live"] = "paper"
    nancy_market_data_mode: Literal["basic", "full_market"] = "basic"
    nancy_paper_market_data_source: Literal["demo", "alpaca"] = "demo"
    nancy_replay_historical_source: Literal["demo", "alpaca"] = "demo"
    nancy_replay_alpaca_feed: Literal["iex", "sip"] = "iex"
    nancy_replay_modeled_spread_bps: float = 10.0
    nancy_live_trading_enabled: bool = False
    nancy_turbo_enabled: bool = True
    nancy_high_conviction_enabled: bool = True
    nancy_max_trades_per_day: int = 4
    nancy_exceptional_max_trades_per_day: int = 8
    nancy_exceptional_trade_min_expected_reward: float = 500.0
    nancy_max_simultaneous_positions: int = 3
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
    nancy_openai_model: str = "gpt-5.6"

    alpaca_paper_api_key: SecretStr | None = None
    alpaca_paper_secret_key: SecretStr | None = None
    alpaca_paper_base_url: str = "https://paper-api.alpaca.markets"
    alpaca_market_data_base_url: str = "https://data.alpaca.markets"

    alpaca_live_api_key: SecretStr | None = None
    alpaca_live_secret_key: SecretStr | None = None
    alpaca_live_base_url: str = "https://api.alpaca.markets"

    openai_api_key: SecretStr | None = None

    @staticmethod
    def _secret_is_set(secret: SecretStr | None) -> bool:
        return bool(secret and secret.get_secret_value().strip())

    @property
    def is_live_configured(self) -> bool:
        return self._secret_is_set(self.alpaca_live_api_key) and self._secret_is_set(
            self.alpaca_live_secret_key
        )

    @property
    def is_paper_configured(self) -> bool:
        return self._secret_is_set(self.alpaca_paper_api_key) and self._secret_is_set(
            self.alpaca_paper_secret_key
        )

    @property
    def is_openai_configured(self) -> bool:
        return self._secret_is_set(self.openai_api_key)

    @property
    def mutation_token_configured(self) -> bool:
        return self._secret_is_set(self.nancy_api_mutation_token)

    @property
    def mutation_auth_required(self) -> bool:
        return self.nancy_env.lower() not in {"development", "test"} or self.mutation_token_configured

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
