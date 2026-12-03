from collections import defaultdict
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Protocol
from uuid import uuid4

from pydantic import BaseModel, Field


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class EventEnvelope(BaseModel):
    event_id: str = Field(default_factory=lambda: str(uuid4()))
    correlation_id: str
    causation_id: str | None = None
    timestamp: datetime = Field(default_factory=utc_now)


class ProbeMarkedOffline(EventEnvelope):
    device_id: str


class IncidentOpened(EventEnvelope):
    incident_id: str
    device_id: str


class EscalationNotified(EventEnvelope):
    incident_id: str
    device_id: str


class EscalationFailed(EventEnvelope):
    incident_id: str
    device_id: str
    reason: str


EventHandler = Callable[[EventEnvelope], None]


class EventBus(Protocol):
    def subscribe(self, event_type: type[EventEnvelope], handler: EventHandler) -> None: ...

    def publish(self, event: EventEnvelope) -> None: ...


class InMemoryEventBus:
    def __init__(self) -> None:
        self._handlers: dict[type[EventEnvelope], list[EventHandler]] = defaultdict(list)
        self._seen_event_ids: set[str] = set()
        self.published_events: list[EventEnvelope] = []

    def subscribe(self, event_type: type[EventEnvelope], handler: EventHandler) -> None:
        self._handlers[event_type].append(handler)

    def publish(self, event: EventEnvelope) -> None:
        if event.event_id in self._seen_event_ids:
            return
        self._seen_event_ids.add(event.event_id)
        self.published_events.append(event)
        for handler in self._handlers[type(event)]:
            handler(event)


class IncidentService:
    def __init__(self, event_bus: EventBus) -> None:
        self._event_bus = event_bus
        self.incidents: dict[str, dict[str, str]] = {}
        event_bus.subscribe(ProbeMarkedOffline, self._open_incident)
        event_bus.subscribe(EscalationFailed, self._compensate_escalation)

    def _open_incident(self, event: EventEnvelope) -> None:
        assert isinstance(event, ProbeMarkedOffline)
        incident_id = f"incident-{event.device_id}"
        self.incidents.setdefault(
            incident_id, {"device_id": event.device_id, "status": "OPEN"}
        )
        self._event_bus.publish(
            IncidentOpened(
                incident_id=incident_id,
                device_id=event.device_id,
                correlation_id=event.correlation_id,
                causation_id=event.event_id,
            )
        )

    def _compensate_escalation(self, event: EventEnvelope) -> None:
        assert isinstance(event, EscalationFailed)
        incident = self.incidents.get(event.incident_id)
        if incident is not None:
            incident["status"] = "ESCALATION_UNDELIVERED"


class NotificationService:
    def __init__(
        self,
        event_bus: EventBus,
        dispatch: Callable[[IncidentOpened], None] | None = None,
        max_attempts: int = 3,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least one")
        self._event_bus = event_bus
        self._dispatch = dispatch or (lambda event: None)
        self._max_attempts = max_attempts
        event_bus.subscribe(IncidentOpened, self._notify)

    def _notify(self, event: EventEnvelope) -> None:
        assert isinstance(event, IncidentOpened)
        for _ in range(self._max_attempts):
            try:
                self._dispatch(event)
                self._event_bus.publish(
                    EscalationNotified(
                        incident_id=event.incident_id,
                        device_id=event.device_id,
                        correlation_id=event.correlation_id,
                        causation_id=event.event_id,
                    )
                )
                return
            except Exception as error:
                reason = str(error)
        self._event_bus.publish(
            EscalationFailed(
                incident_id=event.incident_id,
                device_id=event.device_id,
                reason=reason,
                correlation_id=event.correlation_id,
                causation_id=event.event_id,
            )
        )