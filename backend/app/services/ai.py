from abc import ABC, abstractmethod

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
        return opportunity.high_conviction_candidate


class OpenAIProvider(HeuristicAIProvider):
    def __init__(self, settings: Settings):
        self.settings = settings

    async def summarize_daily_plan(self, plan: DailyPlan) -> str:
        if not self.settings.openai_api_key:
            return await self.summarize_premarket(plan.top_candidates)
        return await self.summarize_premarket(plan.top_candidates)
