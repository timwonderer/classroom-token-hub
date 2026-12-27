"""Rows for the Jobs rules, with the columns of DOM-JOB-001 §V and DOM-POL-001A §V.G.

The rules are pure, so a plain attribute object stands in for each row. Only the
class is real: the resolver reads its timezone (Los Angeles for chemistry_p1).
"""

from types import SimpleNamespace

import pytest

from app.services.context_resolver import CanonicalContext
from tests.helpers import temporal
from tests.helpers.classroom_initializer import initialize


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
