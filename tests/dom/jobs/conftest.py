"""Rows for the Jobs rules, with the columns of DOM-JOB-001 §V and DOM-POL-001A §V.G.

The rules are pure, so a plain attribute object stands in for each row. Only the
class is real: the resolver reads its timezone (Los Angeles for chemistry_p1).
"""

from types import SimpleNamespace

import pytest

from tests.helpers import temporal
from tests.helpers.classroom_initializer import initialize


class JobRows:
    def __init__(self, class_id):
        self.class_id = class_id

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
        return SimpleNamespace(**{
            "id": 1, "class_id": self.class_id, "seat_id": 7, "posting_family_id": "family",
            "policy_uuid": "v1", "cycle_start": None, "deadline_at": None, "accepted_at": None, **columns,
        })

    def events(self, *recorded):
        """``(event type, occurred_at)`` pairs, numbered in order."""
        return [
            SimpleNamespace(event_number=n, event_type=event_type, occurred_at=occurred_at)
            for n, (event_type, occurred_at) in enumerate(recorded, start=1)
        ]

    def release(self, released_at):
        return SimpleNamespace(class_id=self.class_id, posting_family_id="family", released_at=released_at)


@pytest.fixture
def jobs(app):
    return JobRows(initialize("chemistry_p1", app).class_id)
