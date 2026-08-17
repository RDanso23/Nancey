import pytest
from pydantic import SecretStr

from app.adapters.market_data.alpaca import AlpacaBasicProvider, AlpacaFullMarketProvider
from app.config import Settings
from app.services.ai import OpenAIProvider


def test_mutation_auth_is_fail_closed_outside_development():
    production = Settings(nancy_env="production")
    development = Settings(nancy_env="development")
    protected_development = Settings(
        nancy_env="development",
        nancy_api_mutation_token=SecretStr("operator-secret"),
    )

    assert production.mutation_auth_required is True
    assert development.mutation_auth_required is False
    assert protected_development.mutation_auth_required is True


def test_blank_secret_wrappers_do_not_count_as_configured():
    settings = Settings(
        nancy_api_mutation_token=SecretStr(""),
        alpaca_paper_api_key=SecretStr("  "),
        alpaca_paper_secret_key=SecretStr(""),
        openai_api_key=SecretStr(""),
    )

    assert settings.mutation_token_configured is False
    assert settings.is_paper_configured is False
    assert settings.is_openai_configured is False


@pytest.mark.asyncio
async def test_full_market_capability_does_not_claim_options_support():
    provider = AlpacaFullMarketProvider(
        Settings(
            alpaca_paper_api_key=SecretStr("paper-key"),
            alpaca_paper_secret_key=SecretStr("paper-secret"),
        )
    )

    capability = await provider.capability()

    assert capability.full_consolidated_equities is True
    assert capability.real_time_options is False
    assert "Options remain unavailable" in capability.message


def test_market_data_provenance_identifies_demo_vs_real():
    demo = AlpacaBasicProvider(Settings(nancy_paper_market_data_source="demo"))
    real = AlpacaBasicProvider(
        Settings(
            nancy_paper_market_data_source="alpaca",
            alpaca_paper_api_key=SecretStr("paper-key"),
            alpaca_paper_secret_key=SecretStr("paper-secret"),
        )
    )

    assert demo.provenance_source == "market_data:explicit_demo"
    assert real.provenance_source == "market_data:alpaca_iex"


def test_openai_response_text_extractor_handles_responses_api_shape():
    provider = OpenAIProvider(Settings())
    payload = {
        "output": [
            {
                "type": "message",
                "content": [
                    {"type": "output_text", "text": "Risk-aware summary."},
                ],
            }
        ]
    }

    assert provider._extract_output_text(payload) == "Risk-aware summary."
