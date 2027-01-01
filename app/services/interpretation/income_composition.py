"""Q5 — Income Composition compute (SPEC-ITR-001 §10).

Maps the one income classification (:mod:`app.services.income_classification`)
onto the two Q5 candidates over the window's posted rows:

* **Q5-C1** — each income category's share of total income.
* **Q5-C2** — labor-derived income as a share of total income.

Total income is labor-derived, passive and teacher-injected income (§10.2.1).
Nothing else is counted, reported or stored.
"""

from __future__ import annotations

from typing import Any

from app.services.income_classification import (
    JOBS,
    PASSIVE,
    PAYROLL,
    TEACHER_INJECTED,
    WAGE_CORRECTION,
    class_income_cents,
)
from app.services.interpretation.observation_builders import (
    category_fractions_value,
    observation_entry,
    ratio_value,
)
from app.utils.canonical_temporal_resolver import (
    SYSTEM_LEVEL_EVALUATION,
    canonical_temporal_resolver,
)


def compute_q5(class_id: str, window_start, window_end) -> list[dict[str, Any]]:
    """Compute Q5-C1 and Q5-C2 for the window ``[window_start, window_end)``.

    Returns the two entries in candidate_id order (``Q5-C1`` then ``Q5-C2``),
    both derived from one classification so the shares and the ratio agree.
    """
    def _before(candidate, reference) -> bool:
        return canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="earlier_than",
            candidate=candidate, reference=reference,
        ).is_earlier

    cents = class_income_cents(
        class_id,
        include=lambda ts: not _before(ts, window_start) and _before(ts, window_end),
    )
    categories = {
        # A wage correction is a payroll operation, so it sits with payroll.
        "payroll": cents[PAYROLL] + cents[WAGE_CORRECTION],
        "jobs": cents[JOBS],
        "passive": cents[PASSIVE],
        "teacher_injected": cents[TEACHER_INJECTED],
    }
    total_cents = sum(categories.values())

    q5_c1 = observation_entry(
        "Q5-C1",
        semantic_kind="descriptive_observation",
        subject="class_id",
        observation_basis="transaction_id",
        aggregation="class_share_by_category",
        reference_dependency="none",
        value=category_fractions_value(categories, total_cents),
    )
    q5_c2 = observation_entry(
        "Q5-C2",
        semantic_kind="descriptive_observation",
        subject="class_id",
        observation_basis="transaction_id",
        aggregation="class_ratio",
        reference_dependency="none",
        value=ratio_value(categories["payroll"] + categories["jobs"], total_cents),
    )

    return [q5_c1, q5_c2]
