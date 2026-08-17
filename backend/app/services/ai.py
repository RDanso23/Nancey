from abc import ABC, abstractmethod

import httpx

from app.config import Settings
from app.domain.schemas import DailyPlan, Opportunity


class AIProvider(ABC):
    @abstractmethod
    async def summarize_premarket(self, opportunities: list[Opportunity]) -> str:
        raise NotImplementedError

    @abstractmethod
    async def review_high_conviction(self, opportunity: Opportunity) -> bool:
        raise NotImplementedError


class HeuristicAIProvider(AIProvider):
    async def summarize_premarket(self, opportunities: list[Opportunity]) -> str:
        if not opportunities:
            return "No validated opportunities yet. Stay patient."
        top = opportunities[0]
        return f"{top.symbol} leads the current paper-mode scan with score {top.score}."

    async def review_high_conviction(self, opportunity: Opportunity) -> bool:
        # Deterministic risk/evidence gates remain authoritative for trading decisions.
        return opportunity.high_conviction_candidate


class OpenAIProvider(HeuristicAIProvider):
    def __init__(self, settings: Settings):
        self.settings = settings

    async def summarize_daily_plan(self, plan: DailyPlan) -> str:
        return await self.summarize_premarket(plan.top_candidates)

    async def summarize_premarket(self, opportunities: list[Opportunity]) -> str:
        if not self.settings.is_openai_configured:
            return await super().summarize_premarket(opportunities)
        if not opportunities:
            return "No validated opportunities yet. Stay patient."

        candidates = [
            {
                "symbol": item.symbol,
                "score": item.score,
                "trend_score": item.trend_score,
                "chart_score": item.chart_score,
                "catalyst_score": item.catalyst_score,
                "execution_score": item.execution_score,
                "risk_meter": item.risk_meter,
                "high_conviction_candidate": item.high_conviction_candidate,
            }
            for item in opportunities[:5]
        ]
        input_text = (
            "Summarize this paper-trading scan in at most 3 concise sentences. "
            "Do not promise profits, do not invent facts, and do not override Nancy's deterministic "
            f"risk gates. Candidates: {candidates}"
        )
        assert self.settings.openai_api_key is not None
        headers = {
            "Authorization": f"Bearer {self.settings.openai_api_key.get_secret_value().strip()}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.settings.nancy_openai_model,
            "input": input_text,
            "max_output_tokens": 180,
        }
        try:
            async with httpx.AsyncClient(base_url="https://api.openai.com", timeout=20) as client:
                response = await client.post("/v1/responses", headers=headers, json=payload)
                response.raise_for_status()
                text = self._extract_output_text(response.json())
        except (httpx.HTTPError, TypeError, ValueError, KeyError):
            fallback = await super().summarize_premarket(opportunities)
            return f"OpenAI summary unavailable; deterministic scan only. {fallback}"
        if not text:
            fallback = await super().summarize_premarket(opportunities)
            return f"OpenAI returned no summary; deterministic scan only. {fallback}"
        return text

    async def review_high_conviction(self, opportunity: Opportunity) -> bool:
        # LLM output is advisory only and never grants High-Conviction status.
        return await super().review_high_conviction(opportunity)

    def _extract_output_text(self, payload: dict) -> str:
        chunks: list[str] = []
        for item in payload.get("output", []):
            for content in item.get("content", []):
                if content.get("type") == "output_text" and content.get("text"):
                    chunks.append(str(content["text"]))
        return "\n".join(chunks).strip()
