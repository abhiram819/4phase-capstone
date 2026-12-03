from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.sagas.models import ProbeSlotReservation, SagaAlertRule, SagaExecution, SagaTarget


class SagaStepError(RuntimeError):
    pass


StepHandler = Callable[[Session, SagaExecution], dict[str, Any]]


@dataclass(frozen=True)
class SagaStep:
    name: str
    forward: StepHandler
    compensate: StepHandler


class TargetOnboardingSteps:
    def register_node(
        self, session: Session, execution: SagaExecution
    ) -> dict[str, Any]:
        payload = execution.payload_json
        target_id = payload["device_id"]
        target = session.get(SagaTarget, target_id)
        if target is not None:
            if target.saga_id != execution.saga_id:
                raise SagaStepError(f"Target '{target_id}' is already registered")
            return {"target_id": target_id, "status": target.status}

        session.add(
            SagaTarget(
                target_id=target_id,
                saga_id=execution.saga_id,
                name=payload["name"],
                device_type=payload["device_type"],
                ip_address=payload["ip_address"],
                location=payload.get("location"),
                status="PROVISIONING",
            )
        )
        return {"target_id": target_id, "status": "PROVISIONING"}

    def assign_probe_slot(
        self, session: Session, execution: SagaExecution
    ) -> dict[str, Any]:
        target_id = execution.payload_json["device_id"]
        target = session.get(SagaTarget, target_id)
        if target is None:
            raise SagaStepError(f"Target '{target_id}' is not registered")
        reservation = session.get(ProbeSlotReservation, target_id)
        if reservation is not None:
            if reservation.saga_id != execution.saga_id:
                raise SagaStepError(f"Target '{target_id}' has another probe reservation")
            return {"target_id": target_id, "slot_id": reservation.slot_id}

        reservation = ProbeSlotReservation(
            target_id=target_id,
            saga_id=execution.saga_id,
            slot_id=str(uuid4()),
            ip_address=target.ip_address,
        )
        session.add(reservation)
        return {"target_id": target_id, "slot_id": reservation.slot_id}

    def enable_alert_rule(
        self, session: Session, execution: SagaExecution
    ) -> dict[str, Any]:
        target_id = execution.payload_json["device_id"]
        target = session.get(SagaTarget, target_id)
        if target is None:
            raise SagaStepError(f"Target '{target_id}' is not registered")
        rule = session.get(SagaAlertRule, target_id)
        if rule is None:
            rule = SagaAlertRule(target_id=target_id, threshold_seconds=300, enabled=True)
            session.add(rule)
        else:
            rule.enabled = True
        target.status = "ACTIVE"
        return {"target_id": target_id, "enabled": True}

    def disable_alert_rule(
        self, session: Session, execution: SagaExecution
    ) -> dict[str, Any]:
        target_id = execution.payload_json["device_id"]
        rule = session.get(SagaAlertRule, target_id)
        if rule is None or not rule.enabled:
            return {"target_id": target_id, "no_op": True}
        rule.enabled = False
        return {"target_id": target_id, "enabled": False}

    def release_probe_slot(
        self, session: Session, execution: SagaExecution
    ) -> dict[str, Any]:
        target_id = execution.payload_json["device_id"]
        reservation = session.get(ProbeSlotReservation, target_id)
        if reservation is None:
            return {"target_id": target_id, "no_op": True}
        slot_id = reservation.slot_id
        session.delete(reservation)
        return {"target_id": target_id, "slot_id": slot_id, "released": True}

    def deactivate_node(
        self, session: Session, execution: SagaExecution
    ) -> dict[str, Any]:
        target_id = execution.payload_json["device_id"]
        target = session.get(SagaTarget, target_id)
        if target is None or target.status == "INACTIVE":
            return {"target_id": target_id, "no_op": True}
        target.status = "INACTIVE"
        return {"target_id": target_id, "status": "INACTIVE"}

    def as_steps(self) -> list[SagaStep]:
        return [
            SagaStep("register_node", self.register_node, self.deactivate_node),
            SagaStep("assign_probe_slot", self.assign_probe_slot, self.release_probe_slot),
            SagaStep("enable_alert_rule", self.enable_alert_rule, self.disable_alert_rule),
        ]


def build_onboarding_steps() -> list[SagaStep]:
    return TargetOnboardingSteps().as_steps()