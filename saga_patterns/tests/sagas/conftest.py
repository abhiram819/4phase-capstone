import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

import app.db.models
import app.sagas.models
from app.db.session import Base
from app.models import DeviceCreate


@pytest.fixture
def session_factory():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory
    engine.dispose()


@pytest.fixture
def onboarding_payload() -> dict[str, str | None]:
    return DeviceCreate(
        device_id="router-saga-1",
        name="Saga router",
        device_type="router",
        ip_address="192.0.2.40",
        location="Lab",
    ).model_dump()


@pytest.fixture
def add_execution():
    def add(session_factory, saga_id: str, payload: dict) -> None:
        from app.sagas.models import SagaExecution

        with session_factory() as session:
            session.add(
                SagaExecution(
                    saga_id=saga_id,
                    correlation_id="correlation-test",
                    workflow_type="TargetOnboarding",
                    status="PENDING",
                    current_step_index=0,
                    payload_json=payload,
                )
            )
            session.commit()

    return add