"""Rows for the Jobs tests, with the columns of DOM-JOB-001 §V and DOM-POL-001A §V.G.

``jobs`` serves the pure rules: a plain attribute object stands in for each row
and only the class is real (Los Angeles for chemistry_p1). ``open_room`` serves
the queries: every row is recorded in the database.
"""

import secrets
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.extensions import db
from app.feats.base import FEATContext
from app.models import EconomicEngine, Seat
from app.services.context_resolver import CanonicalContext
from app.services.ledger_posting_service import create_pending_transaction
from app.services.payroll.settings import append_payroll_setting
from tests.helpers import temporal
from tests.helpers.classroom_initializer import initialize
from tests.helpers.jobs_domain import job_contract, job_event, job_posting, job_release, record_job_row


class JobRows:
    def __init__(self, classroom):
        self.class_id = classroom.class_id
        seat = classroom.students[0].seat
        self.seat_id = seat.id
        self.context = CanonicalContext(seat.user_id, self.class_id, seat.id, "student")

    def at(self, on, hour=0, minute=0, second=0):
        return temporal.class_wall_time(self.class_id, on, hour, minute, second)

    def posting(self, **columns):
        return SimpleNamespace(**{
            "policy_uuid": "v1", "class_id": self.class_id, "posting_family_id": "family",
            "job_type": "PART_TIME", "is_repeating": True, "deadline_at": None, "spots": 2,
            "payout_cents": 1000, "deposit_cents": 500, "release_cutoff_days": 2,
            "acceptance_quota": None, "cooldown_cycles": 0, "rejection_limit": None,
            "release_limit": None, "availability_state": "IN_USE", "created_at": None, **columns,
        })

    def contract(self, **columns):
        cycle_start = columns.get("cycle_start")
        return SimpleNamespace(**{
            "id": 1, "class_id": self.class_id, "seat_id": self.seat_id, "posting_family_id": "family",
            "policy_uuid": "v1", "cycle_start": None, "deadline_at": None,
            "accepted_at": cycle_start and self.at(cycle_start), **columns,
        })

    def events(self, *recorded, contract_id=1):
        """``(event type, occurred_at)`` pairs, numbered in order."""
        return [
            SimpleNamespace(class_id=self.class_id, contract_id=contract_id, event_number=n,
                            event_type=event_type, occurred_at=occurred_at)
            for n, (event_type, occurred_at) in enumerate(recorded, start=1)
        ]

    def release(self, released_at):
        return SimpleNamespace(class_id=self.class_id, posting_family_id="family", released_at=released_at)


@pytest.fixture
def jobs(app):
    return JobRows(initialize("chemistry_p1", app))


OPENED = datetime(2027, 1, 4, 17, tzinfo=timezone.utc)  # Monday 09:00 in Los Angeles


class JobRoom:
    """A class opened on Monday 2027-01-04 at 09:00, with Jobs rows recorded for it.

    It is paid weekly from Friday 2027-01-15, so its allowance periods start on
    January 4 (09:00), 11, 15, 22 and so on. CWI is $300 from the start.
    """

    def __init__(self, key, app, *, payroll=True):
        self.room = initialize(key, app, with_payroll_settings=False)
        self.class_id = self.room.class_id
        self.seats = [student.seat.id for student in self.room.students]
        self.teacher = self.room.teacher_seat.id
        self.versions = 0
        if payroll:
            self.payroll(OPENED)
        self.engine(OPENED)

    def context(self, seat=None):
        """The context of whoever sits in ``seat``; the class's teacher when none is named."""
        row = db.session.get(Seat, seat or self.teacher)
        return CanonicalContext(row.user_id, self.class_id, row.id, row.role)

    def at(self, day, hour=0, minute=0, month=1):
        return temporal.class_wall_time(self.class_id, date(2027, month, day), hour, minute)

    def _save(self, build, correlation_id=None):
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"jobs:{uuid4()}", correlation_id=correlation_id):
            row = build()
            db.session.flush()
        db.session.commit()
        return row

    def payroll(self, at, **settings):
        self._save(lambda: append_payroll_setting(
            class_id=self.class_id, effective_date=at, created_at=at,
            settings_data={"pay_rate": Decimal("0.5"), "pay_schedule_type": "weekly",
                           "first_pay_date": self.at(15), **settings},
        ))

    def engine(self, at, **values):
        """A settings version in force from ``at``; the last one saved for an instant wins.

        Its rate is a fraction of CWI.
        """
        self.versions += 1
        created_at = temporal.shifted(at, seconds=self.versions - 60)
        values = {"expected_weekly_hours": 10, **values}
        if "jobs_allowance_rate" in values:
            values["jobs_allowance_mode"] = "PERCENT"
        self._save(lambda: db.session.add(
            EconomicEngine(class_id=self.class_id, created_at=created_at, effective_at=at, **values)))

    def posting(self, created_at=OPENED, **columns):
        return self._save(lambda: record_job_row(job_posting(self.class_id, created_at=created_at, **columns)))

    def contract(self, posting, seat, accepted_at, deadline_at=None, **columns):
        """Accepted in the week of ``accepted_at`` and due at its end, unless told otherwise."""
        week = temporal.class_week_bounds(self.class_id, accepted_at)
        columns = {
            "cycle_start": temporal.class_date_of(week[0], self.class_id),
            # FEATContext adds this prefix to any other identifier, and a Ledger row must match its context.
            "correlation_id": f"corr_{uuid4().hex}", **columns,
        }
        return self._save(lambda: record_job_row(job_contract(
            posting, seat, accepted_at=accepted_at, deadline_at=deadline_at or week[1], **columns)))

    def event(self, contract, number, event_type, at, *, text=None, **columns):
        if text is not None:
            columns.update(body=text, text_nonce=secrets.token_bytes(32))
        self._save(lambda: record_job_row(
            job_event(contract, number, event_type, self.teacher, occurred_at=at, **columns)))

    def release(self, posting, at):
        self._save(lambda: record_job_row(job_release(posting, self.teacher, released_at=at)))

    def money(self, seat, amount, *, correlation_id=None, **columns):
        columns = {"type": "manual_payment", "account_type": "checking", **columns}
        return self._save(lambda: create_pending_transaction(
            seat_id=seat, target_seat_id=seat, actor_seat_id=self.teacher, class_id=self.class_id,
            mechanism="teacher", amount=Decimal(amount), description="Jobs test",
            correlation_id=correlation_id, **columns), correlation_id)

    def unclaim(self, seat):
        self._save(lambda: db.session.execute(db.text(
            "UPDATE seats SET user_id = NULL, claimed_at = NULL WHERE id = :seat"), {"seat": seat}))


@pytest.fixture
def open_room(app):
    """``open_room(key)`` opens a class whose settings are in force from ``OPENED``.

    The class is recorded a minute earlier, so its first engine version never ties with them.
    """
    with temporal.pinned_clock(temporal.shifted(OPENED, minutes=-1)):
        yield lambda key="chemistry_p1", **options: JobRoom(key, app, **options)
