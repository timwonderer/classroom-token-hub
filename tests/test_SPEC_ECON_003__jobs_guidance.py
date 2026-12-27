"""Jobs payout reference, cooldown, deposit warning and allowance (SPEC-ECON-003 §4.10).

Pure functions of explicit inputs, so no classroom is provisioned. Expected
values are the spec's own table or worked by hand from its formulas.
"""

from decimal import Decimal

import pytest

from app.services.economic_engine import (
    job_deposit_warns,
    jobs_allowance,
    recommended_job_cooldown_cycles,
    recommended_job_payout,
)

CWI = Decimal("300")


@pytest.mark.parametrize("mode,job_type,expected", [
    ("tight", "SIDE_GIG", "30.00"),
    ("tight", "PART_TIME", "210.00"),
    ("tight", "SPECIAL_PROJECT", "900.00"),
    ("default", "SIDE_GIG", "21.43"),
    ("default", "PART_TIME", "150.00"),
    ("default", "SPECIAL_PROJECT", "642.86"),
    ("comfortable", "SIDE_GIG", "12.86"),
    ("comfortable", "PART_TIME", "90.00"),
    ("comfortable", "SPECIAL_PROJECT", "385.71"),
])
def test_payout_reference_reproduces_the_spec_table(mode, job_type, expected):
    assert str(recommended_job_payout(cwi=CWI, mode=mode, job_type=job_type)) == expected


def test_payout_reference_rounds_only_at_the_end():
    # 21.428... x 30 = 642.857; from the rounded daily figure it would be 642.90.
    side_gig = recommended_job_payout(cwi=CWI, mode="default", job_type="SIDE_GIG")
    project = recommended_job_payout(cwi=CWI, mode="default", job_type="SPECIAL_PROJECT")
    assert side_gig * 30 == Decimal("642.90")
    assert project == Decimal("642.86")


def test_unknown_job_type_is_refused():
    with pytest.raises(KeyError):
        recommended_job_payout(cwi=CWI, mode="default", job_type="EMPLOYMENT")


def _cooldown(payout, mode, job_type="PART_TIME", cwi=CWI, is_repeating=True):
    return recommended_job_cooldown_cycles(
        payout=Decimal(payout), cwi=cwi, mode=mode, job_type=job_type, is_repeating=is_repeating,
    )


# Part-Time at CWI $300: the gap from the recommended payout to $300 splits into four
# equal steps, and a payout exactly on a step belongs to the lower cooldown.
@pytest.mark.parametrize("mode,payout,expected", [
    ("tight", "1.00", 0),
    ("tight", "210.00", 0),         # the recommendation
    ("tight", "210.01", 1),         # one cent above it
    ("tight", "232.50", 1),
    ("tight", "232.51", 2),
    ("tight", "300.00", 4),         # the full reference
    ("tight", "3000.00", 4),        # far above it
    ("default", "150.00", 0),
    ("default", "150.01", 1),
    ("default", "187.50", 1),
    ("default", "187.51", 2),
    ("default", "225.00", 2),
    ("default", "225.01", 3),
    ("default", "262.50", 3),
    ("default", "262.51", 4),
    ("default", "300.00", 4),
    ("default", "3000.00", 4),
    ("comfortable", "90.00", 0),
    ("comfortable", "90.01", 1),
    ("comfortable", "142.50", 1),
    ("comfortable", "142.51", 2),
    ("comfortable", "300.00", 4),
    ("comfortable", "3000.00", 4),
])
def test_cooldown_steps(mode, payout, expected):
    assert _cooldown(payout, mode) == expected


@pytest.mark.parametrize("job_type,on_step", [("SIDE_GIG", "17.50"), ("SPECIAL_PROJECT", "525.00")])
def test_cooldown_normalizes_the_payout_to_a_week(job_type, on_step):
    # Default mode's third step ends at 0.875 of CWI: $122.50 a week at CWI $140.
    cwi = Decimal("140")
    assert _cooldown(on_step, "default", job_type, cwi) == 3
    assert _cooldown(Decimal(on_step) + Decimal("0.01"), "default", job_type, cwi) == 4


@pytest.mark.parametrize("mode,job_type,cwi,recommended", [
    ("default", "SIDE_GIG", "300", "21.43"),            # 21.4285... rounds up
    ("comfortable", "SPECIAL_PROJECT", "300", "385.71"),  # 385.7142... rounds down
    ("default", "PART_TIME", "300.01", "150.01"),       # 150.005 rounds half up
])
def test_cooldown_is_measured_from_the_rounded_recommendation(mode, job_type, cwi, recommended):
    cwi, cent = Decimal(cwi), Decimal("0.01")
    reference = recommended_job_payout(cwi=cwi, mode=mode, job_type=job_type)
    assert str(reference) == recommended
    assert [_cooldown(reference + step, mode, job_type, cwi) for step in (-cent, 0, cent)] == [0, 0, 1]


@pytest.mark.parametrize("payout,expected", [
    # Side Gig, default, CWI $200: full reference $28.5714..., recommended $14.2857... = $14.29.
    # From $14.29 the steps end at 17.8603..., 21.4307... and 25.0010... Measured from the
    # unrounded reference, 17.86 and 21.43 would each be one cycle more.
    ("17.86", 1), ("17.87", 2), ("21.43", 2), ("21.44", 3), ("25.00", 3), ("25.01", 4),
    ("28.57", 4), ("28.58", 4),
])
def test_cooldown_steps_after_rounding(payout, expected):
    assert _cooldown(payout, "default", "SIDE_GIG", Decimal("200")) == expected


def test_cooldown_when_rounding_reaches_the_full_reference():
    # CWI $0.07: a full day is $0.01, and 70% of it also rounds to $0.01.
    assert _cooldown("0.01", "tight", "SIDE_GIG", Decimal("0.07")) == 0
    assert _cooldown("0.02", "tight", "SIDE_GIG", Decimal("0.07")) == 4


def test_one_time_posting_has_no_cooldown():
    assert _cooldown("3000.00", "default") == 4
    assert _cooldown("3000.00", "default", is_repeating=False) == 0


@pytest.mark.parametrize("payout,deposit,warns", [
    ("10.00", "0.00", False),
    ("10.00", "4.99", False),
    ("10.00", "5.00", True),
    ("10.00", "5.01", True),
    ("10.01", "5.00", False),   # half is 5.005, not rounded down to 5.00
    ("10.01", "5.01", True),
])
def test_deposit_warns_from_half_the_payout(payout, deposit, warns):
    assert job_deposit_warns(payout=Decimal(payout), deposit=Decimal(deposit)) is warns


@pytest.mark.parametrize("cwi,percent,days,expected", [
    ("300", "1", 7, "300.00"),
    ("300", "0.50", 14, "300.00"),
    ("300", "1.50", 7, "450.00"),       # above 100%
    ("300", "1", 1, "42.86"),           # short period, proportionally small
    ("300", "1", 31, "1328.57"),        # rounding the daily figure first gives 1328.66
    ("33.33", "0.50", 14, "33.33"),     # rounding the weekly figure first gives 33.34
    ("0.07", "0.50", 1, "0.01"),        # half a cent rounds up
])
def test_allowance_is_rounded_once_at_the_end(cwi, percent, days, expected):
    allowance = jobs_allowance(
        cwi=Decimal(cwi), allowance_percent=Decimal(percent), period_days=days,
    )
    assert str(allowance) == expected


def test_a_class_without_a_percentage_gets_no_allowance_figure():
    """"No limit" and "not yet chosen" both lack a percentage and mean opposite
    things, so the formula must answer for neither."""
    with pytest.raises(TypeError):
        jobs_allowance(cwi=CWI, allowance_percent=None, period_days=7)
