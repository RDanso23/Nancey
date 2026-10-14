from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    nancy_phase14_dir: str = "validation-evidence"
    nancy_research_disk_budget_mb: int = Field(default=8192, ge=512)
    nancy_forward_queue_size: int = Field(default=4096, ge=64, le=65536)
    nancy_forward_queue_bytes_mb: int = Field(default=32, ge=4, le=512)
    nancy_forward_segment_events: int = Field(default=20000, ge=100, le=1000000)
    nancy_forward_disk_budget_mb: int = Field(default=1024, ge=16)
    nancy_forward_min_free_mb: int = Field(default=128, ge=1)
    nancy_phase14_control_token: SecretStr | None = None
    nancy_monthly_archive_dir: str = "historical-archives"
    nancy_historical_cache_dir: str = "historical-cache"
    nancy_historical_data_rpm: int = Field(default=120, ge=1, le=10000)
    nancy_historical_endpoint_rpm: int = Field(default=60, ge=1, le=10000)
    nancy_historical_max_retries: int = Field(default=5, ge=0, le=8)
    nancy_historical_max_wait_seconds: float = Field(default=300, ge=1, le=3600)
    model_config = SettingsConfigDict(
        env_file=(".env.example", ".env"),
        env_prefix="",
        case_sensitive=False,
        extra="ignore",
    )

    nancy_env: str = "development"
    nancy_secret_key: SecretStr = Field(default=SecretStr("change-me-before-live"))
    nancy_database_url: str = "sqlite+aiosqlite:///./nancy.db"
    nancy_redis_url: str = "redis://localhost:6379/0"
    nancy_trading_mode: Literal["paper", "live"] = "paper"
    nancy_market_data_mode: Literal["basic", "full_market"] = "basic"
    nancy_replay_historical_source: Literal["demo", "alpaca"] = "demo"
    nancy_replay_alpaca_feed: Literal["iex", "sip"] = "iex"
    nancy_replay_modeled_spread_bps: float = 10.0
    nancy_live_trading_enabled: bool = False
    nancy_turbo_enabled: bool = True
    nancy_high_conviction_enabled: bool = True
    nancy_parallel_scan_workers: int = 8
    nancy_symbol_analysis_timeout_seconds: float = 6.0

    nancy_realtime_event_brain_enabled: bool = True
    nancy_realtime_market_data_feed: Literal["iex", "sip"] = "iex"
    nancy_realtime_symbol_limit: int = 30
    nancy_realtime_event_queue_size: int = 1024
    nancy_realtime_event_debounce_seconds: float = 1.0
    nancy_realtime_spike_window_seconds: float = 15.0
    nancy_realtime_spike_move_pct: float = 0.004
    nancy_realtime_bar_volume_multiplier: float = 1.5
    nancy_realtime_reconnect_max_seconds: float = 30.0

    nancy_normal_trades_per_day: int = 4
    nancy_max_trades_per_day: int = Field(default=4, ge=1, le=6)
    nancy_exceptional_trade_extension_enabled: bool = True
    nancy_exceptional_min_expected_profit_usd: float = 500.0
    nancy_exceptional_min_score: int = 98
    nancy_exceptional_min_confirmations: int = 4
    nancy_exceptional_max_risk_meter: int = 20

    # Stretch objectives, never quotas. Nancy may become more selective when edge is weak.
    nancy_profit_objective_enabled: bool = True
    nancy_weekly_profit_objective_usd: float = 250.0
    nancy_monthly_profit_objective_usd: float = 1000.0
    nancy_turbo_min_entry_score: int = 82
    nancy_profit_quality_min_confirmations: int = 2
    nancy_profit_quality_min_execution_score: int = 72
    nancy_profit_quality_max_risk_meter: int = 45
    nancy_profit_quality_min_signal_consensus: float = 0.67

    # Alpha Intelligence Brain: EV, setup learning, adaptive exits and public catalysts.
    nancy_alpha_brain_enabled: bool = True
    nancy_alpha_min_expected_value_r: float = 0.08
    nancy_alpha_min_win_probability: float = 0.42
    nancy_alpha_min_sample_for_suppression: int = 12
    nancy_alpha_bayesian_prior_strength: float = 20.0
    nancy_alpha_min_stop_pct: float = 0.012
    nancy_alpha_max_stop_pct: float = 0.045
    nancy_alpha_partial_profit_r: float = 1.5
    nancy_alpha_runner_target_r: float = 3.0
    nancy_alpha_trailing_atr_multiplier: float = 1.6
    nancy_alpha_time_stop_minutes: float = 120.0
    nancy_alpha_min_directional_catalyst_score: int = 55
    nancy_alpha_catalyst_max_age_seconds: float = 1800.0
    nancy_alpha_news_enabled: bool = True
    nancy_alpha_sec_enabled: bool = True
    nancy_alpha_sec_poll_seconds: float = 120.0
    nancy_alpha_learning_history_limit: int = 5000
    nancy_alpha_relative_strength_min_5m: float = 0.0
    nancy_alpha_relative_strength_min_15m: float = 0.001
    nancy_alpha_benchmark_headwind_15m: float = -0.002
    nancy_alpha_headwind_relative_strength_15m: float = 0.003
    nancy_alpha_reentry_cooldown_minutes: float = 30.0

    # Alpha calibration: conservative cold-start EV + fast past-only negative learning.
    nancy_alpha_calibration_enabled: bool = True
    nancy_alpha_calibrated_base_win_probability: float = 0.34
    nancy_alpha_calibrated_min_win_probability: float = 0.435
    nancy_alpha_calibrated_min_expected_value_r: float = 0.10
    nancy_alpha_calibrated_effective_reward_r: float = 1.65
    # Unproven/watch setups may not assume the full learned payoff profile.
    # Increase reward expectations only after actual evidence exists.
    nancy_alpha_calibrated_cold_start_reward_r: float = 0.85
    nancy_alpha_calibrated_learning_prior_strength: float = 6.0
    nancy_alpha_cold_start_min_score: int = 84
    nancy_alpha_cold_start_min_relative_strength_5m: float = 0.0005
    nancy_alpha_cold_start_min_relative_strength_15m: float = 0.0025
    nancy_alpha_negative_setup_min_samples: int = 3
    nancy_alpha_negative_setup_expectancy_r: float = -0.08
    nancy_alpha_negative_setup_max_profit_factor: float = 0.75
    nancy_alpha_negative_strategy_min_samples: int = 4
    nancy_alpha_negative_strategy_expectancy_r: float = -0.08
    nancy_alpha_negative_strategy_max_profit_factor: float = 0.65
    nancy_alpha_persistent_strategy_min_samples: int = 6
    nancy_alpha_persistent_strategy_max_profit_factor: float = 0.90
    nancy_alpha_negative_learning_override_score: int = 90
    nancy_alpha_negative_learning_override_expected_r: float = 0.20
    nancy_alpha_late_day_probability_penalty: float = 0.025
    nancy_alpha_low_volatility_atr_pct: float = 0.0025
    nancy_alpha_low_volatility_probability_penalty: float = 0.02
    nancy_alpha_broad_selloff_probability_penalty: float = 0.025

    # Shadow learning labels rejected/watch setups only after the horizon has elapsed.
    # It never submits an order and is lower-weighted than executed-trade evidence.
    nancy_alpha_shadow_learning_enabled: bool = True
    nancy_alpha_shadow_horizon_minutes: float = 30.0
    nancy_alpha_shadow_cooldown_minutes: float = 30.0
    nancy_alpha_shadow_min_samples: int = 12
    nancy_alpha_shadow_max_probability_weight: float = 0.20
    nancy_alpha_shadow_negative_min_samples: int = 20
    nancy_alpha_shadow_negative_expectancy_r: float = -0.05
    nancy_alpha_shadow_negative_max_profit_factor: float = 0.80

    # Alpha Discovery V3 promotes only statistically supported setup families. Executed
    # trades remain stronger evidence than shadow observations, and the live gate is separate.
    nancy_alpha_discovery_champion_samples: int = 40
    nancy_alpha_discovery_challenger_samples: int = 15

    # Shadow observations may teach ranking, but cannot independently
    # promote learned reward/exit authority.
    nancy_alpha_discovery_challenger_min_executed_samples: int = 3
    nancy_alpha_discovery_champion_min_executed_samples: int = 10

    # Executed-evidence bootstrap lane.
    #
    # Calibration and negative-shadow circuit breakers remain authoritative.
    # Only exceptional WATCH setups that already passed calibration may use
    # this reduced-risk lane to collect the first few executed observations.
    nancy_alpha_discovery_bootstrap_enabled: bool = True
    nancy_alpha_discovery_bootstrap_max_executed_samples: int = 3
    nancy_alpha_discovery_bootstrap_max_authorizations_per_day: int = 1
    nancy_alpha_discovery_bootstrap_min_score: int = 92
    nancy_alpha_discovery_bootstrap_min_confirmations: int = 3
    nancy_alpha_discovery_bootstrap_min_win_probability: float = 0.455
    nancy_alpha_discovery_bootstrap_min_expected_value_r: float = 0.10
    nancy_alpha_discovery_bootstrap_max_risk_meter: int = 25
    nancy_alpha_discovery_bootstrap_position_fraction: float = 0.08

    nancy_alpha_discovery_disable_samples: int = 20
    nancy_alpha_promotion_min_executed_trades: int = 100
    nancy_alpha_promotion_min_profit_factor: float = 1.25
    nancy_alpha_promotion_min_expectancy_r: float = 0.08
    nancy_alpha_promotion_max_top_winner_dependency: float = 0.35
    nancy_alpha_promotion_min_champions: int = 2

    # Alpha Profit V4: aggressive, evidence-driven scaling and closed-market research.
    # The $1k/month target remains a stretch objective, never a forced income floor.
    nancy_v4_enabled: bool = True
    nancy_v4_min_entry_quality: int = 60
    nancy_v4_champion_min_entry_quality: int = 52
    nancy_v4_champion_min_executed_samples: int = 20
    nancy_v4_elite_champion_min_executed_samples: int = 30
    nancy_v4_max_qualified_trades_per_day: int = 8
    nancy_v4_extended_min_expectancy_r: float = 0.10
    nancy_v4_extended_min_profit_factor: float = 1.30
    nancy_v4_extended_min_expected_value_r: float = 0.20
    nancy_v4_extended_min_win_probability: float = 0.52
    nancy_v4_extended_max_risk_meter: int = 30
    nancy_v4_after_hours_enabled: bool = True
    nancy_v4_after_hours_interval_seconds: float = 900.0
    nancy_v4_after_hours_symbol_limit: int = 20
    nancy_v4_after_hours_workers: int = 3
    nancy_v4_after_hours_bars: int = 240
    nancy_v4_after_hours_horizon_bars: int = 15
    nancy_v4_after_hours_lookback_bars: int = 20
    nancy_v4_after_hours_sample_stride: int = 5

    # SEC automated access requires a declared operator User-Agent. Blank disables SEC polling.
    nancy_sec_user_agent: str = ""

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
    nancy_paper_broker: Literal["local", "alpaca"] = "local"
    nancy_autonomous_schedule_enabled: bool = False
    nancy_autonomous_start_time: str = "09:30"
    nancy_autonomous_end_time: str = "16:00"
    nancy_autonomous_close_buffer_minutes: int = Field(default=5, ge=1, le=30)
    nancy_autonomous_analysis_extended_hours: bool = True
    nancy_autonomous_health_interval_seconds: float = Field(default=5, ge=1)
    nancy_autonomous_reconnect_max_seconds: float = Field(default=60, ge=5)
    nancy_alpaca_order_poll_seconds: float = Field(default=0.5, ge=0.05)
    nancy_alpaca_order_wait_seconds: float = Field(default=5, ge=0, le=60)
    nancy_risk_profile: Literal["conservative", "balanced", "aggressive"] = "balanced"
    nancy_max_portfolio_stop_risk_pct: float = Field(default=0.02, gt=0, le=0.05)
    nancy_strategy_disable_min_trades: int = Field(default=50, ge=30)
    nancy_strategy_disable_min_sessions: int = Field(default=20, ge=10)
    nancy_strategy_disable_alpha: float = Field(default=0.01, gt=0, le=0.05)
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

    alpaca_paper_api_key: SecretStr | None = None
    alpaca_paper_secret_key: SecretStr | None = None
    alpaca_paper_base_url: str = "https://paper-api.alpaca.markets"
    alpaca_market_data_base_url: str = "https://data.alpaca.markets"

    alpaca_live_api_key: SecretStr | None = None
    alpaca_live_secret_key: SecretStr | None = None
    alpaca_live_base_url: str = "https://api.alpaca.markets"

    openai_api_key: SecretStr | None = None

    @property
    def is_live_configured(self) -> bool:
        return bool(self.alpaca_live_api_key and self.alpaca_live_api_key.get_secret_value().strip()
                    and self.alpaca_live_secret_key and self.alpaca_live_secret_key.get_secret_value().strip())

    @property
    def is_paper_configured(self) -> bool:
        return bool(self.alpaca_paper_api_key and self.alpaca_paper_api_key.get_secret_value().strip()
                    and self.alpaca_paper_secret_key and self.alpaca_paper_secret_key.get_secret_value().strip())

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
