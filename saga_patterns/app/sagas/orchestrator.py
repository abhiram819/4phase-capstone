import logging
import random
import time
import traceback
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.sagas.models import (
    SagaDeadLetter,
    SagaExecution,
    SagaOutbox,
    SagaStepLog,
    utc_now,
)
from app.sagas.steps import SagaStep, SagaStepError, build_onboarding_steps

Direction = Literal["FORWARD", "COMPENSATE"]
COMPLETED_STEP_STATUSES = {"SUCCEEDED", "NO_OP_COMPENSATED"}
FORWARD_EVENTS = {
    "register_node": "NodeRegistered",
    "assign_probe_slot": "ProbeSlotAssigned",
    "enable_alert_rule": "AlertRuleEnabled",
}


@dataclass(frozen=True)
class SagaResult:
    saga_id: str
    correlation_id: str
    status: str


class TargetOnboardingSaga:
    def __init__(
        self,
        session_factory: Callable[[], Session],
        steps: Sequence[SagaStep] | None = None,
        max_compensation_attempts: int = 3,
        backoff_base_seconds: float = 0.1,
        sleep: Callable[[float], None] | None = None,
        jitter: Callable[[float], float] | None = None,
    ) -> None:
        if max_compensation_attempts < 1:
            raise ValueError("max_compensation_attempts must be at least one")
        self._session_factory = session_factory
        self._steps = list(steps or build_onboarding_steps())
        self._steps_by_name = {step.name: step for step in self._steps}
        self._compensations_by_name = {
            step.compensate.__name__: step for step in self._steps
        }
        self._max_compensation_attempts = max_compensation_attempts
        self._backoff_base_seconds = backoff_base_seconds
        self._sleep = sleep or time.sleep
        self._jitter = jitter or (lambda limit: random.uniform(0, limit))
        self._logger = logging.getLogger(__name__)

    def run(
        self,
        payload: Any,
        correlation_id: str | None = None,
        saga_id: str | None = None,
    ) -> SagaResult:
        saga_id = saga_id or str(uuid4())
        payload_json = payload.model_dump() if hasattr(payload, "model_dump") else dict(payload)
        correlation_id = correlation_id or str(uuid4())
        session = self._session_factory()
        try:
            execution = session.get(SagaExecution, saga_id)
            if execution is None:
                execution = SagaExecution(
                    saga_id=saga_id,
                    correlation_id=correlation_id,
                    workflow_type="TargetOnboarding",
                    status="PENDING",
                    current_step_index=0,
                    payload_json=payload_json,
                )
                session.add(execution)
                session.commit()
            else:
                correlation_id = execution.correlation_id
                payload_json = execution.payload_json
                if execution.status in {"COMPLETED", "ROLLED_BACK", "COMPENSATION_FAILED"}:
                    return SagaResult(saga_id, correlation_id, execution.status)
        finally:
            session.close()

        self._set_state(saga_id, "RUNNING")
        completed: list[tuple[int, SagaStep]] = []
        for index, step in enumerate(self._steps):
            try:
                self._execute_step(saga_id, step, "FORWARD")
            except Exception as error:
                self._set_state(saga_id, "COMPENSATING", index, str(error))
                self._compensate(saga_id, completed)
                return self._result(saga_id)
            completed.append((index, step))
            self._set_state(saga_id, "RUNNING", index + 1)

        self._set_state(saga_id, "COMPLETED", len(self._steps))
        return self._result(saga_id)

    def execute_step(self, saga_id: str, step_name: str, direction: Direction) -> dict[str, Any]:
        if direction == "FORWARD":
            step = self._steps_by_name[step_name]
        else:
            step = self._compensations_by_name[step_name]
        return self._execute_step(saga_id, step, direction)

    def resume_failed_compensation(self, saga_id: str) -> SagaResult:
        session = self._session_factory()
        try:
            execution = session.get(SagaExecution, saga_id)
            if execution is None:
                raise ValueError(f"Saga '{saga_id}' was not found")
            if execution.status != "COMPENSATION_FAILED":
                return SagaResult(saga_id, execution.correlation_id, execution.status)
            forward_logs = session.scalars(
                select(SagaStepLog).where(
                    SagaStepLog.saga_id == saga_id,
                    SagaStepLog.direction == "FORWARD",
                    SagaStepLog.status == "SUCCEEDED",
                )
            ).all()
            compensated = session.scalars(
                select(SagaStepLog).where(
                    SagaStepLog.saga_id == saga_id,
                    SagaStepLog.direction == "COMPENSATE",
                    SagaStepLog.status.in_(COMPLETED_STEP_STATUSES),
                )
            ).all()
            compensated_names = {log.step_name for log in compensated}
            completed = [
                (index, step)
                for index, step in enumerate(self._steps)
                if step.name in {log.step_name for log in forward_logs}
                and step.name not in compensated_names
            ]
        finally:
            session.close()

        self._set_state(saga_id, "COMPENSATING")
        self._compensate(saga_id, completed)
        return self._result(saga_id)

    def _execute_step(
        self, saga_id: str, step: SagaStep, direction: Direction
    ) -> dict[str, Any]:
        idempotency_key = f"{saga_id}:{step.name}:{direction}"
        session = self._session_factory()
        try:
            execution = session.get(SagaExecution, saga_id)
            if execution is None:
                raise ValueError(f"Saga '{saga_id}' was not found")
            existing = session.scalar(
                select(SagaStepLog).where(SagaStepLog.idempotency_key == idempotency_key)
            )
            if existing is not None and existing.status in COMPLETED_STEP_STATUSES:
                return existing.result_json or {}

            handler = step.forward if direction == "FORWARD" else step.compensate
            result = handler(session, execution)
            status = "NO_OP_COMPENSATED" if direction == "COMPENSATE" and result.get("no_op") else "SUCCEEDED"
            if existing is None:
                existing = SagaStepLog(
                    saga_id=saga_id,
                    step_name=step.name,
                    direction=direction,
                    idempotency_key=idempotency_key,
                    status=status,
                    result_json=result,
                    completed_at=utc_now(),
                )
                session.add(existing)
            else:
                existing.status = status
                existing.result_json = result
                existing.completed_at = utc_now()

            event_type = (
                FORWARD_EVENTS.get(step.name, "StepCompleted")
                if direction == "FORWARD"
                else "StepCompensated"
            )
            session.add(
                SagaOutbox(
                    event_type=event_type,
                    payload_json={
                        "kind": "StepCompleted" if direction == "FORWARD" else "StepCompensated",
                        "saga_id": saga_id,
                        "correlation_id": execution.correlation_id,
                        "step_name": step.name,
                        "direction": direction,
                        "result": result,
                    },
                )
            )
            session.commit()
            self._logger.info(
                "Saga step committed",
                extra={"saga_id": saga_id, "correlation_id": execution.correlation_id,
                       "step_name": step.name, "direction": direction},
            )
            return result
        except Exception as error:
            session.rollback()
            self._record_failure(saga_id, step, direction, idempotency_key)
            if isinstance(error, SagaStepError):
                raise
            raise SagaStepError(f"Saga step '{step.name}' failed: {error}") from error
        finally:
            session.close()

    def _record_failure(
        self, saga_id: str, step: SagaStep, direction: Direction, idempotency_key: str
    ) -> None:
        session = self._session_factory()
        try:
            log = session.scalar(
                select(SagaStepLog).where(SagaStepLog.idempotency_key == idempotency_key)
            )
            if log is None:
                log = SagaStepLog(
                    saga_id=saga_id,
                    step_name=step.name,
                    direction=direction,
                    idempotency_key=idempotency_key,
                    status="FAILED",
                    completed_at=utc_now(),
                )
                session.add(log)
            elif log.status not in COMPLETED_STEP_STATUSES:
                log.status = "FAILED"
                log.completed_at = utc_now()
            session.commit()
        finally:
            session.close()

    def _compensate(self, saga_id: str, completed: Sequence[tuple[int, SagaStep]]) -> bool:
        for index, step in reversed(completed):
            last_error: Exception | None = None
            for attempt in range(self._max_compensation_attempts):
                try:
                    self._execute_step(saga_id, step, "COMPENSATE")
                    last_error = None
                    break
                except Exception as error:
                    last_error = error
                    if attempt + 1 < self._max_compensation_attempts:
                        delay = self._backoff_base_seconds * (2**attempt)
                        self._sleep(delay + self._jitter(delay))
            if last_error is not None:
                self._mark_compensation_failed(saga_id, index, step, last_error)
                return False
        self._finish_rollback(saga_id)
        return True

    def _mark_compensation_failed(
        self, saga_id: str, index: int, step: SagaStep, error: Exception
    ) -> None:
        session = self._session_factory()
        try:
            execution = session.get(SagaExecution, saga_id)
            execution.status = "COMPENSATION_FAILED"
            execution.current_step_index = index
            execution.error_reason = str(error)
            dead_letter = session.scalar(
                select(SagaDeadLetter).where(
                    SagaDeadLetter.saga_id == saga_id,
                    SagaDeadLetter.resolved_at.is_(None),
                )
            )
            if dead_letter is None:
                dead_letter = SagaDeadLetter(
                    saga_id=saga_id,
                    step_name=step.name,
                    direction="COMPENSATE",
                    failed_step_index=index,
                    exception_trace="".join(
                        traceback.format_exception(type(error), error, error.__traceback__)
                    ),
                    payload_json=execution.payload_json,
                )
                session.add(dead_letter)
            else:
                dead_letter.step_name = step.name
                dead_letter.failed_step_index = index
                dead_letter.exception_trace = "".join(
                    traceback.format_exception(type(error), error, error.__traceback__)
                )
            session.add(
                SagaOutbox(
                    event_type="SagaInterventionRequired",
                    payload_json={
                        "saga_id": saga_id,
                        "correlation_id": execution.correlation_id,
                        "step_name": step.name,
                        "failed_step_index": index,
                        "priority": "HIGH",
                    },
                )
            )
            session.commit()
        finally:
            session.close()

    def _finish_rollback(self, saga_id: str) -> None:
        session = self._session_factory()
        try:
            execution = session.get(SagaExecution, saga_id)
            execution.status = "ROLLED_BACK"
            execution.error_reason = None
            for dead_letter in session.scalars(
                select(SagaDeadLetter).where(
                    SagaDeadLetter.saga_id == saga_id,
                    SagaDeadLetter.resolved_at.is_(None),
                )
            ):
                dead_letter.resolved_at = utc_now()
            session.commit()
        finally:
            session.close()

    def _set_state(
        self, saga_id: str, status: str, step_index: int | None = None,
        error_reason: str | None = None,
    ) -> None:
        session = self._session_factory()
        try:
            execution = session.get(SagaExecution, saga_id)
            execution.status = status
            if step_index is not None:
                execution.current_step_index = step_index
            execution.error_reason = error_reason
            session.commit()
        finally:
            session.close()

    def _result(self, saga_id: str) -> SagaResult:
        session = self._session_factory()
        try:
            execution = session.get(SagaExecution, saga_id)
            return SagaResult(saga_id, execution.correlation_id, execution.status)
        finally:
            session.close()