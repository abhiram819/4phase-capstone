from app.sagas.choreography import (
    EscalationFailed,
    EscalationNotified,
    IncidentOpened,
    IncidentService,
    InMemoryEventBus,
    NotificationService,
    ProbeMarkedOffline,
)


def test_notification_failure_emits_compensation_event_without_loop() -> None:
    bus = InMemoryEventBus()
    incidents = IncidentService(bus)
    attempts = 0

    def fail_dispatch(event: IncidentOpened) -> None:
        nonlocal attempts
        attempts += 1
        raise RuntimeError("webhook unavailable")

    NotificationService(bus, dispatch=fail_dispatch, max_attempts=2)
    offline = ProbeMarkedOffline(
        device_id="router-offline-1", correlation_id="correlation-escalation"
    )

    bus.publish(offline)

    assert attempts == 2
    assert [type(event) for event in bus.published_events] == [
        ProbeMarkedOffline,
        IncidentOpened,
        EscalationFailed,
    ]
    assert incidents.incidents["incident-router-offline-1"]["status"] == (
        "ESCALATION_UNDELIVERED"
    )
    assert all(
        event.correlation_id == offline.correlation_id
        for event in bus.published_events
    )
    assert bus.published_events[1].causation_id == offline.event_id
    failed = bus.published_events[2]
    assert isinstance(failed, EscalationFailed)
    assert failed.causation_id == bus.published_events[1].event_id

    event_count = len(bus.published_events)
    bus.publish(failed)
    assert len(bus.published_events) == event_count


def test_successful_notification_emits_escalation_notified() -> None:
    bus = InMemoryEventBus()
    IncidentService(bus)
    NotificationService(bus)
    bus.publish(
        ProbeMarkedOffline(device_id="router-online-1", correlation_id="correlation-ok")
    )

    notified = bus.published_events[-1]
    assert isinstance(notified, EscalationNotified)
    assert notified.correlation_id == "correlation-ok"
    assert notified.causation_id == bus.published_events[-2].event_id