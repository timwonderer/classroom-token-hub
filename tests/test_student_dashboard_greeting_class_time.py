"""The dashboard greeting follows class time, not the browser clock (SPEC-TIME-001, #1902)."""

from datetime import datetime, timezone

import pytest

from tests.helpers.classroom_initializer import initialize_as_student
from tests.helpers.temporal import pinned_clock


@pytest.mark.parametrize("utc_hour, period, text", [
    (23, "morning", "Good morning"),  # 08:00 JST
    (4, "midday", "Good day"),        # 13:00 JST
    (9, "evening", "Good evening"),   # 18:00 JST
])
def test_SPEC_TIME_001__greeting_period_uses_class_time(client, app, utc_hour, period, text):
    # Tokyo is 9 hours ahead of UTC, so the UTC hour alone would pick a different period.
    with pinned_clock(datetime(2026, 9, 25, utc_hour, 0, tzinfo=timezone.utc)):
        initialize_as_student("tz_tokyo_p1", client, app)
        page = client.get("/student/dashboard").get_data(as_text=True)

    assert f'data-greeting-period="{period}">{text}</span>' in page
    assert "getHours" not in page
