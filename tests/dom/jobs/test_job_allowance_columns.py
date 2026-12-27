"""The Jobs settings on ``economic_engine`` (DOM-CLASS-002 §V)."""

from decimal import Decimal
from uuid import uuid4

import pytest
import sqlalchemy as sa

from app.extensions import db
from app.feats.base import FEATContext
from app.models import EconomicEngine
from app.services.class_configuration_query_service import economic_engine_effective_at
from app.services.context_resolver import CanonicalContext
from app.services.economic_configuration_commands import evolve_economic_engine
from tests.helpers import temporal
from tests.helpers.classroom_initializer import initialize


def _record(class_id, **values):
    now = temporal.now()
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"engine:{uuid4()}"):
        db.session.add(EconomicEngine(class_id=class_id, created_at=now, effective_at=now, **values))
        db.session.flush()
    db.session.commit()


@pytest.mark.parametrize("values", [
    {},
    {"jobs_allowance_mode": "NO_LIMIT"},
    {"jobs_allowance_mode": "PERCENT", "jobs_allowance_rate": Decimal("1.5"), "jobs_contract_limit": 1},
])
def test_lawful_settings_are_stored(app, values):
    class_id = initialize("chemistry_p1", app).class_id
    _record(class_id, **values)
    engine = economic_engine_effective_at(class_id, temporal.now())
    assert engine.jobs_allowance_mode == values.get("jobs_allowance_mode")
    assert engine.jobs_allowance_rate == values.get("jobs_allowance_rate")
    assert engine.jobs_contract_limit == values.get("jobs_contract_limit")


@pytest.mark.parametrize("values", [
    {"jobs_allowance_mode": "PERCENT"},
    {"jobs_allowance_rate": Decimal("0.5")},
    {"jobs_allowance_mode": "NO_LIMIT", "jobs_allowance_rate": Decimal("0.5")},
    {"jobs_allowance_mode": "PERCENT", "jobs_allowance_rate": Decimal("0")},
    {"jobs_allowance_mode": "PERCENT", "jobs_allowance_rate": Decimal("NaN")},
    {"jobs_allowance_mode": "UNLIMITED"},
    {"jobs_contract_limit": 0},
])
def test_contradictory_settings_are_refused(app, values):
    class_id = initialize("chemistry_p1", app).class_id
    with pytest.raises(sa.exc.IntegrityError, match="ck_economic_engine_jobs"):
        _record(class_id, **values)
    db.session.rollback()


def test_an_unrelated_engine_change_keeps_the_jobs_settings(app):
    room = initialize("chemistry_p1", app)
    class_id = room.class_id
    context = CanonicalContext(
        user_id=room.teacher_user.id, class_id=class_id, seat_id=room.teacher_seat.id, actor_role="teacher")
    _record(class_id, jobs_allowance_mode="PERCENT", jobs_allowance_rate=Decimal("0.5"), jobs_contract_limit=3)
    with FEATContext("FEAT-CLASS-005", idempotency_key="engine:unrelated"):
        result = evolve_economic_engine(
            canonical_context=context, class_id=class_id, updates={"economy_policy_mode": "tight"},
            feature_list=["payroll"], idempotency_key="engine:unrelated")
    db.session.commit()

    assert result.success, result.error_message
    engine = economic_engine_effective_at(class_id, temporal.now())
    assert engine.economy_policy_mode == "tight"
    assert (engine.jobs_allowance_mode, engine.jobs_allowance_rate, engine.jobs_contract_limit) == (
        "PERCENT", Decimal("0.5"), 3)
