from app.domain.schemas import utc_now


class NotificationAdapter:
    async def send(self, subject: str, payload: dict[str, object]) -> dict[str, object]:
        return {"subject": subject, "payload": payload, "sent_at": utc_now().isoformat(), "channel": "audit"}


class NotificationRouter:
    def __init__(self) -> None:
        self.adapters = [NotificationAdapter()]

    async def notify(self, subject: str, payload: dict[str, object]) -> list[dict[str, object]]:
        return [await adapter.send(subject, payload) for adapter in self.adapters]
