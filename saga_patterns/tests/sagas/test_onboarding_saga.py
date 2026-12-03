from sqlalchemy import func, select

from app.sagas.models import (
    ProbeSlotReservation,
    SagaAlertRule,
    SagaDeadLetter,
    SagaExecution,
    SagaOutbox,
    SagaTarget,
)
from app.sagas.orchestrator import TargetOnboardingSaga
from app.sagas.steps import SagaStep, build_onboarding_steps


def test_onboarding_happy_path(session_factory, onboarding_payload) -> None:
    result = TargetOnboardingSaga(session_factory).run(
        onboarding_payload, correlation_id="correlation-happy"
    )

    assert result.status == "COMPLETED"
    with session_factory() as session:
        assert session.get(SagaExecution, result.saga_id).status == "COMPLETED"
        assert session.get(SagaTarget, "router-saga-1").status == "ACTIVE"
        assert session.get(ProbeSlotReservation, "router-saga-1") is not None
        assert session.get(SagaAlertRule, "router-saga-1").enabled is True
        assert session.scalar(select(func.count()).select_from(SagaOutbox)) == 3


def test_step_failure_compensates_completed_steps_in_reverse(
    session_factory, onboarding_payload
) -> None:
    steps = build_onboarding_steps()
    compensation_order: list[str] = []
    register = steps[0]
    assign = steps[1]
    alert = steps[2]

    def fail_alert(session, execution):
        raise RuntimeError("alert service unavailable")

    def release(session, execution):
        compensation_order.append("release_probe_slot")
        return assign.compensate(session, execution)

    def deactivate(session, execution):
        compensation_order.append("deactivate_node")
        return register.compensate(session, execution)

    steps[0] = SagaStep(register.name, register.forward, deactivate)
    steps[1] = SagaStep(assign.name, assign.forward, release)
    steps[2] = SagaStep(alert.name, fail_alert, alert.compensate)

    result = TargetOnboardingSaga(session_factory, steps=steps, sleep=lambda _: None).run(
        onboarding_payload
    )

    assert result.status == "ROLLED_BACK"
    assert compensation_order == ["release_probe_slot", "deactivate_node"]
    with session_factory() as session:
        assert session.get(SagaTarget, "router-saga-1").status == "INACTIVE"
        assert session.get(ProbeSlotReservation, "router-saga-1") is None


def test_transient_compensation_failure_succeeds_on_third_attempt(
    session_factory, onboarding_payload
) -> None:
    steps = build_onboarding_steps()
    register, assign, alert = steps
    attempts = 0

    def fail_alert(session, execution):
        raise RuntimeError("alert service unavailable")

    def retry_release(session, execution):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise RuntimeError("simulated database deadlock")
        return assign.compensate(session, execution)

    steps[1] = SagaStep(assign.name, assign.forward, retry_release)
    steps[2] = SagaStep(alert.name, fail_alert, alert.compensate)

    result = TargetOnboardingSaga(
        session_factory,
        steps=steps,
        sleep=lambda _: None,
        jitter=lambda _: 0,
    ).run(onboarding_payload)

    assert result.status == "ROLLED_BACK"
    assert attempts == 3


def test_failed_compensation_is_dead_lettered_and_can_resume(
    session_factory, onboarding_payload
) -> None:
    steps = build_onboarding_steps()
    register, assign, alert = steps
    attempts = 0
    fail_release = True

    def fail_alert(session, execution):
        raise RuntimeError("alert service unavailable")

    def release_or_fail(session, execution):
        nonlocal attempts
        attempts += 1
        if fail_release:
            raise RuntimeError("persistent database lock")
        return assign.compensate(session, execution)

    steps[1] = SagaStep(assign.name, assign.forward, release_or_fail)
    steps[2] = SagaStep(alert.name, fail_alert, alert.compensate)
    saga = TargetOnboardingSaga(
        session_factory,
        steps=steps,
        sleep=lambda _: None,
        jitter=lambda _: 0,
    )

    result = saga.run(onboarding_payload)

    assert result.status == "COMPENSATION_FAILED"
    assert attempts == 3
    with session_factory() as session:
        dead_letter = session.scalar(select(SagaDeadLetter))
        assert dead_letter is not None
        assert dead_letter.step_name == "assign_probe_slot"
        assert dead_letter.failed_step_index == 1
        assert "persistent database lock" in dead_letter.exception_trace
        assert session.scalar(
            select(SagaOutbox).where(SagaOutbox.event_type == "SagaInterventionRequired")
        ) is not None

    fail_release = False
    recovered = saga.resume_failed_compensation(result.saga_id)

    assert recovered.status == "ROLLED_BACK"
    with session_factory() as session:
        assert session.get(SagaTarget, "router-saga-1").status == "INACTIVE"
        assert session.get(ProbeSlotReservation, "router-saga-1") is None
        assert session.scalar(select(SagaDeadLetter)).resolved_at is not None