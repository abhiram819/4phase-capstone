from sqlalchemy import func, select

from app.sagas.models import ProbeSlotReservation, SagaOutbox
from app.sagas.orchestrator import TargetOnboardingSaga
from app.sagas.steps import build_onboarding_steps


def test_duplicate_forward_step_uses_cached_result_and_single_outbox_event(
    session_factory, onboarding_payload
) -> None:
    saga = TargetOnboardingSaga(session_factory)
    result = saga.run(onboarding_payload)
    original = saga.execute_step(result.saga_id, "assign_probe_slot", "FORWARD")
    repeated = saga.execute_step(result.saga_id, "assign_probe_slot", "FORWARD")

    assert repeated == original
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(ProbeSlotReservation)) == 1
        assert session.scalar(
            select(func.count()).select_from(SagaOutbox).where(
                SagaOutbox.event_type == "ProbeSlotAssigned"
            )
        ) == 1


def test_compensating_unexecuted_step_is_a_cached_no_op(
    session_factory, onboarding_payload, add_execution
) -> None:
    saga_id = "saga-no-op"
    add_execution(session_factory, saga_id, onboarding_payload)
    saga = TargetOnboardingSaga(session_factory, steps=build_onboarding_steps())

    first = saga.execute_step(saga_id, "release_probe_slot", "COMPENSATE")
    repeated = saga.execute_step(saga_id, "release_probe_slot", "COMPENSATE")

    assert first["no_op"] is True
    assert repeated == first
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(ProbeSlotReservation)) == 0
        assert session.scalar(
            select(func.count()).select_from(SagaOutbox).where(
                SagaOutbox.event_type == "StepCompensated"
            )
        ) == 1