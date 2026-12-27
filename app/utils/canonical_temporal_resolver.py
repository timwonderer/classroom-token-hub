"""
Canonical Temporal Resolver — (Read Specification at SPEC-TIME-001)

The single authoritative temporal evaluation tool for Classroom Token Hub.
Measures and evaluates time; domains interpret the results according to
their own business rules.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

import pytz



# ---------------------------------------------------------------------------
# Self-contained time helpers (no external time module dependency)
# ---------------------------------------------------------------------------

def utc_now() -> datetime:
    """The resolver's own wall clock (SPEC-TIME-001 §IX.1).

    Internal: application code obtains "now" from the ``current_time``
    primitive. Tests pin the clock by patching this function, or pass
    ``reference_time_utc``.
    """
    return datetime.now(timezone.utc)



def _get_class_timezone(class_id: str) -> pytz.BaseTzInfo:
    """Look up the IANA timezone for a class from ClassEconomy."""
    from app.extensions import db
    from app.models import ClassEconomy
    # By primary key, so repeated evaluations for one class within a session
    # read the identity map instead of issuing a query each time.
    cls = db.session.get(ClassEconomy, class_id)
    if cls is None:
        raise TemporalResolutionError(
            f"No ClassEconomy found for class_id={class_id}"
        )
    # Fail closed (SPEC-TIME-001 §IV): a class is born with a confirmed IANA
    # timezone (classes.class_timezone is NOT NULL). There is no None -> UTC
    # fallback — a missing timezone is an integrity fault, not a default.
    tz_name = getattr(cls, "class_timezone", None)
    if not tz_name:
        raise TemporalResolutionError(
            f"Class {class_id} has no confirmed timezone; cannot resolve CLE time"
        )
    try:
        return pytz.timezone(tz_name)
    except pytz.UnknownTimeZoneError:
        raise TemporalResolutionError(
            f"Unknown IANA timezone '{tz_name}' for class {class_id}"
        )

SYSTEM_LEVEL_EVALUATION = "SLE"
CLASS_LEVEL_EVALUATION = "CLE"

_VALID_EVALUATION_TYPES = {SYSTEM_LEVEL_EVALUATION, CLASS_LEVEL_EVALUATION}

_VALID_PRIMITIVES = frozenset({
    "current_time",
    "earlier_than",
    "later_than",
    "same_instant",
    "between_boundaries",
    "time_since",
    "time_until",
    "current_evaluation_day",
    "evaluation_day_boundaries",
    "evaluation_period_boundaries",
    "elapsed_duration",
    "shift_timestamp",
    "anchored_recurrence_boundary",
    "minimum_period_duration",
    "shift_calendar_days",
    "localize_timestamp",
    "calendar_days_between",
})


class TemporalResolutionError(Exception):
    """Raised when temporal resolution fails closed."""
    pass


@dataclass(frozen=True)
class CanonicalTemporalEvaluation:
    evaluation_type: str
    temporal_authority: str
    canonical_now: datetime
    canonical_now_utc: datetime
    reference_time_utc: datetime
    class_id: str | None
    result: Any

    # Convenience properties — no business semantics.

    @property
    def is_earlier(self) -> bool:
        return self.result.get("is_earlier")

    @property
    def is_later(self) -> bool:
        return self.result.get("is_later")

    @property
    def is_same(self) -> bool:
        return self.result.get("is_same")

    @property
    def is_between(self) -> bool:
        return self.result.get("is_between")

    @property
    def elapsed_seconds(self) -> int:
        return self.result.get("elapsed_seconds")

    @property
    def remaining_seconds(self) -> int:
        return self.result.get("remaining_seconds")

    @property
    def evaluation_date(self) -> date:
        return self.result.get("evaluation_date")

    @property
    def boundary_start(self) -> datetime:
        return self.result.get("boundary_start")

    @property
    def boundary_end(self) -> datetime:
        return self.result.get("boundary_end")

    @property
    def boundary_start_utc(self) -> datetime:
        return self.result.get("boundary_start_utc")

    @property
    def boundary_end_utc(self) -> datetime:
        return self.result.get("boundary_end_utc")

    @property
    def period(self) -> str:
        return self.result.get("period")

    @property
    def display_timezone(self) -> str:
        return self.result.get("display_timezone", self.temporal_authority)

    @property
    def shifted_timestamp(self) -> datetime:
        return self.result.get("shifted_timestamp")

    @property
    def shifted_timestamp_utc(self) -> datetime:
        return self.result.get("shifted_timestamp_utc")

    @property
    def boundary_date(self) -> date:
        return self.result.get("boundary_date")

    @property
    def minimum_calendar_days(self) -> int:
        return self.result.get("minimum_calendar_days")

    @property
    def shifted_date(self) -> date:
        return self.result.get("shifted_date")

    @property
    def local_timestamp(self) -> datetime:
        return self.result.get("local_timestamp")

    @property
    def calendar_days(self) -> int:
        return self.result.get("calendar_days")


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _resolve_authority(evaluation_type: str, ctx) -> tuple[str, str | None]:
    """Return (iana_timezone, class_id) for the evaluation type."""
    if evaluation_type == SYSTEM_LEVEL_EVALUATION:
        return "UTC", None

    if ctx is None:
        raise TemporalResolutionError(
            "CLE requires canonical_execution_context with class_id"
        )
    class_id = getattr(ctx, "class_id", None)
    if not class_id:
        raise TemporalResolutionError(
            "CLE requires canonical_execution_context with class_id"
        )

    tz_obj = _get_class_timezone(class_id)
    # _get_class_timezone returns a pytz object; extract the zone name string
    tz_name = tz_obj.zone if hasattr(tz_obj, 'zone') else str(tz_obj)
    try:
        pytz.timezone(tz_name)
    except pytz.UnknownTimeZoneError:
        raise TemporalResolutionError(
            f"Unknown IANA timezone '{tz_name}' for class {class_id}"
        )
    return tz_name, class_id


def _to_authority(dt: datetime, tz: pytz.BaseTzInfo) -> datetime:
    """Normalize a timestamp into the resolved temporal authority."""
    if dt.tzinfo is None:
        raise TemporalResolutionError("Naive timestamps are rejected")
    return dt.astimezone(tz)


def _ensure_aware_utc(dt: datetime | None, label: str) -> datetime:
    """Validate that a required timestamp is present and timezone-aware."""
    if dt is None:
        raise TemporalResolutionError(f"Missing required timestamp: {label}")
    if dt.tzinfo is None:
        raise TemporalResolutionError(f"Naive timestamp rejected for {label}")
    return dt.astimezone(timezone.utc)


def _make_eval(
    evaluation_type: str,
    temporal_authority: str,
    class_id: str | None,
    reference_utc: datetime,
    tz: pytz.BaseTzInfo,
    result: dict,
) -> CanonicalTemporalEvaluation:
    canonical_now_utc = reference_utc
    canonical_now = canonical_now_utc.astimezone(tz)
    if "display_timezone" not in result:
        result["display_timezone"] = temporal_authority
    return CanonicalTemporalEvaluation(
        evaluation_type=evaluation_type,
        temporal_authority=temporal_authority,
        canonical_now=canonical_now,
        canonical_now_utc=canonical_now_utc,
        reference_time_utc=reference_utc,
        class_id=class_id,
        result=result,
    )


# ---------------------------------------------------------------------------
# Primitive implementations
# ---------------------------------------------------------------------------

def _current_time(reference_utc, tz, temporal_authority, **_kw):
    return {
        "canonical_now": reference_utc.astimezone(tz),
        "canonical_now_utc": reference_utc,
        "display_timezone": temporal_authority,
    }


def _earlier_than(reference_utc, tz, **kw):
    candidate = _ensure_aware_utc(kw.get("candidate"), "candidate")
    reference = _ensure_aware_utc(kw.get("reference"), "reference")
    c_local = _to_authority(candidate, tz)
    r_local = _to_authority(reference, tz)
    return {"is_earlier": c_local < r_local}


def _later_than(reference_utc, tz, **kw):
    candidate = _ensure_aware_utc(kw.get("candidate"), "candidate")
    reference = _ensure_aware_utc(kw.get("reference"), "reference")
    c_local = _to_authority(candidate, tz)
    r_local = _to_authority(reference, tz)
    return {"is_later": c_local > r_local}


def _same_instant(reference_utc, tz, **kw):
    """SPEC-TIME-001 §IX.16: whether two timestamps are the same instant."""
    candidate = _ensure_aware_utc(kw.get("candidate"), "candidate")
    reference = _ensure_aware_utc(kw.get("reference"), "reference")
    return {"is_same": _to_authority(candidate, tz) == _to_authority(reference, tz)}


def _between_boundaries(reference_utc, tz, **kw):
    candidate = _ensure_aware_utc(kw.get("candidate"), "candidate")
    start_boundary = _ensure_aware_utc(kw.get("start_boundary"), "start_boundary")
    end_boundary = _ensure_aware_utc(kw.get("end_boundary"), "end_boundary")
    c = _to_authority(candidate, tz)
    s = _to_authority(start_boundary, tz)
    e = _to_authority(end_boundary, tz)
    if e <= s:
        raise TemporalResolutionError("end_boundary must be after start_boundary")
    return {"is_between": s <= c < e}


def _time_since(reference_utc, tz, **kw):
    start = _ensure_aware_utc(kw.get("start"), "start")
    start_utc = start.astimezone(timezone.utc)
    elapsed = int((reference_utc - start_utc).total_seconds())
    if elapsed < 0:
        raise TemporalResolutionError("Negative elapsed time in time_since")
    return {"elapsed_seconds": elapsed}


def _time_until(reference_utc, tz, **kw):
    target = _ensure_aware_utc(kw.get("target"), "target")
    target_utc = target.astimezone(timezone.utc)
    remaining = int((target_utc - reference_utc).total_seconds())
    if remaining < 0:
        raise TemporalResolutionError("Negative remaining time in time_until")
    return {"remaining_seconds": remaining}


def _current_evaluation_day(reference_utc, tz, **_kw):
    local_now = reference_utc.astimezone(tz)
    return {"evaluation_date": local_now.date()}


def _evaluation_day_boundaries(reference_utc, tz, **kw):
    eval_date = kw.get("evaluation_date")
    if eval_date is None:
        eval_date = reference_utc.astimezone(tz).date()
    if not isinstance(eval_date, date) or isinstance(eval_date, datetime):
        raise TemporalResolutionError("evaluation_date must be a date, not datetime")

    # Both ends are localized independently: a class day is [00:00, 24:00) in
    # class time (INV-ARC-015 §VIII.1), which is 23 or 25 elapsed hours on a
    # DST change, so the end is never start + 24h.
    start_local = tz.localize(datetime.combine(eval_date, time.min))
    end_local = tz.localize(datetime.combine(eval_date + timedelta(days=1), time.min))
    return {
        "boundary_start": start_local,
        "boundary_end": end_local,
        "boundary_start_utc": start_local.astimezone(timezone.utc),
        "boundary_end_utc": end_local.astimezone(timezone.utc),
    }


def _evaluation_period_boundaries(reference_utc, tz, **kw):
    period = (kw.get("period") or "").strip().lower()
    if period not in {"day", "week", "month"}:
        raise TemporalResolutionError("period must be one of: day, week, month")

    local_reference = reference_utc.astimezone(tz)
    if period == "day":
        start_day = local_reference.date()
        end_day = start_day + timedelta(days=1)
    elif period == "week":
        start_day = local_reference.date() - timedelta(days=local_reference.weekday())
        end_day = start_day + timedelta(days=7)
    else:
        start_day = date(local_reference.year, local_reference.month, 1)
        if local_reference.month == 12:
            end_day = date(local_reference.year + 1, 1, 1)
        else:
            end_day = date(local_reference.year, local_reference.month + 1, 1)

    start_local = tz.localize(datetime.combine(start_day, time.min))
    end_local = tz.localize(datetime.combine(end_day, time.min))
    return {
        "period": period,
        "boundary_start": start_local,
        "boundary_end": end_local,
        "boundary_start_utc": start_local.astimezone(timezone.utc),
        "boundary_end_utc": end_local.astimezone(timezone.utc),
    }


def _elapsed_duration(reference_utc, tz, **kw):
    intervals = kw.get("intervals")
    if not intervals:
        raise TemporalResolutionError("Empty interval list")

    normalized = []
    for i, (start, end) in enumerate(intervals):
        s = _ensure_aware_utc(start, f"interval[{i}].start")
        e = _ensure_aware_utc(end, f"interval[{i}].end")
        if e < s:
            raise TemporalResolutionError(
                f"Interval {i} has end before start"
            )
        normalized.append((s, e))

    normalized.sort(key=lambda pair: pair[0])
    for i in range(1, len(normalized)):
        if normalized[i][0] < normalized[i - 1][1]:
            raise TemporalResolutionError("Overlapping intervals detected")

    # Sum the exact intervals first and truncate once (SPEC-TIME-001 1.3):
    # truncating each interval would drop up to a second per interval.
    total = sum(((e - s) for s, e in normalized), timedelta())
    return {"elapsed_seconds": total // timedelta(seconds=1)}


def _shift_timestamp(reference_utc, tz, **kw):
    timestamp = _ensure_aware_utc(kw.get("timestamp"), "timestamp")
    elapsed_seconds = kw.get("elapsed_seconds")
    if elapsed_seconds is None:
        raise TemporalResolutionError("Missing required elapsed_seconds")
    if not isinstance(elapsed_seconds, int):
        raise TemporalResolutionError("elapsed_seconds must be an integer")

    local_timestamp = _to_authority(timestamp, tz)
    # normalize() re-labels the result with the offset in effect at the
    # shifted instant; pytz arithmetic otherwise keeps the starting offset.
    shifted = tz.normalize(local_timestamp + timedelta(seconds=elapsed_seconds))
    return {
        "shifted_timestamp": shifted,
        "shifted_timestamp_utc": shifted.astimezone(timezone.utc),
    }


_RECURRENCE_CADENCES = frozenset({"week", "month"})
_RECURRENCE_OVERFLOWS = frozenset({"roll_forward", "clamp"})
_MINIMUM_PERIOD_DAYS = {"week": 7, "month": 28}


def _month_after(anchor: date, months: int) -> tuple[int, int]:
    total = anchor.year * 12 + (anchor.month - 1) + months
    return total // 12, total % 12 + 1


def _anchored_recurrence_boundary(reference_utc, tz, **kw):
    """SPEC-TIME-001 §IX.12. Every boundary is derived from the anchor, never
    from a previous boundary, so an overflowed month cannot drift later ones."""
    anchor = kw.get("anchor_date")
    if not isinstance(anchor, date) or isinstance(anchor, datetime):
        raise TemporalResolutionError("anchor_date must be a date, not datetime")
    cadence = (kw.get("cadence") or "").strip().lower()
    if cadence not in _RECURRENCE_CADENCES:
        raise TemporalResolutionError("cadence must be one of: week, month")
    index = kw.get("index")
    if not isinstance(index, int) or isinstance(index, bool) or index < 0:
        raise TemporalResolutionError("index must be a non-negative integer")

    if cadence == "week":
        boundary_date = anchor + timedelta(days=7 * index)
    else:
        overflow = (kw.get("overflow") or "").strip().lower()
        if overflow not in _RECURRENCE_OVERFLOWS:
            raise TemporalResolutionError("month cadence requires overflow: roll_forward or clamp")
        year, month = _month_after(anchor, index)
        month_days = calendar.monthrange(year, month)[1]
        if anchor.day <= month_days:
            boundary_date = date(year, month, anchor.day)
        elif overflow == "clamp":
            boundary_date = date(year, month, month_days)
        else:
            next_year, next_month = _month_after(date(year, month, 1), 1)
            boundary_date = date(next_year, next_month, 1)

    start_local = tz.localize(datetime.combine(boundary_date, time.min))
    return {
        "boundary_date": boundary_date,
        "boundary_start": start_local,
        "boundary_start_utc": start_local.astimezone(timezone.utc),
    }


def _minimum_period_duration(reference_utc, tz, **kw):
    """SPEC-TIME-001 §IX.13: shortest possible period for a cadence."""
    cadence = (kw.get("cadence") or "").strip().lower()
    if cadence not in _RECURRENCE_CADENCES:
        raise TemporalResolutionError("cadence must be one of: week, month")
    return {"minimum_calendar_days": _MINIMUM_PERIOD_DAYS[cadence]}


def _localize_wall_time(tz, target_naive: datetime) -> datetime:
    """Localize a wall-clock time, deciding DST gaps and folds explicitly.

    * **Ambiguous** (fall back — the clock reads 01:30 twice): take the
      chronologically earlier instant, so an interval never silently lengthens.
    * **Nonexistent** (spring forward — 02:30 never happens): take the smallest
      forward shift onto a time that does exist, so 02:30 becomes 03:30.

    Both are chosen by comparing candidate instants rather than by an ``is_dst``
    flag: in Europe/Dublin the tz database models winter as *negative* DST, so
    ``is_dst=True`` on an ambiguous Dublin time returns the **later** instant.
    """
    try:
        return tz.localize(target_naive, is_dst=None)
    except pytz.exceptions.AmbiguousTimeError:
        return min(
            (tz.localize(target_naive, is_dst=flag) for flag in (True, False)),
            key=lambda candidate: candidate.astimezone(timezone.utc),
        )
    except pytz.exceptions.NonExistentTimeError:
        candidates = [
            tz.normalize(tz.localize(target_naive, is_dst=flag))
            for flag in (False, True)
        ]
        return min(
            candidates,
            key=lambda candidate: (
                candidate.replace(tzinfo=None) <= target_naive,
                abs(candidate.replace(tzinfo=None) - target_naive),
            ),
        )


def _shift_calendar_days(reference_utc, tz, **kw):
    """SPEC-TIME-001 §IX.14: move a calendar date, or a timestamp's local date,
    by whole calendar days in the resolved authority — never by N × 24 hours."""
    days = kw.get("days")
    if not isinstance(days, int) or isinstance(days, bool):
        raise TemporalResolutionError("days must be an integer")
    has_date = kw.get("date") is not None
    has_timestamp = kw.get("timestamp") is not None
    if has_date == has_timestamp:
        raise TemporalResolutionError("shift_calendar_days takes exactly one of date or timestamp")
    if has_timestamp and kw.get("time") is not None:
        raise TemporalResolutionError("time applies to a date source only")

    if has_date:
        source = kw["date"]
        if not isinstance(source, date) or isinstance(source, datetime):
            raise TemporalResolutionError("date must be a date, not datetime")
        shifted_date = source + timedelta(days=days)
        start_local = tz.localize(datetime.combine(shifted_date, time.min))
        result = {
            "shifted_date": shifted_date,
            "boundary_start": start_local,
            "boundary_start_utc": start_local.astimezone(timezone.utc),
        }
        wall_time = kw.get("time")
        if wall_time is not None:
            if not isinstance(wall_time, time) or wall_time.tzinfo is not None:
                raise TemporalResolutionError("time must be a naive local time of day")
            at = _localize_wall_time(tz, datetime.combine(shifted_date, wall_time))
            result.update(shifted_timestamp=at, shifted_timestamp_utc=at.astimezone(timezone.utc))
        return result

    local = _to_authority(_ensure_aware_utc(kw["timestamp"], "timestamp"), tz)
    shifted_date = local.date() + timedelta(days=days)
    # The local wall-clock time is kept, so 07:00 stays 07:00 across a DST change.
    shifted = _localize_wall_time(tz, datetime.combine(shifted_date, local.time().replace(tzinfo=None)))
    return {
        "shifted_date": shifted_date,
        "shifted_timestamp": shifted,
        "shifted_timestamp_utc": shifted.astimezone(timezone.utc),
    }


def _localize_timestamp(reference_utc, tz, **kw):
    """SPEC-TIME-001 §IX.15: express a supplied timestamp in the resolved authority."""
    local = _to_authority(_ensure_aware_utc(kw.get("timestamp"), "timestamp"), tz)
    return {
        "local_timestamp": local,
        "evaluation_date": local.date(),
    }


def _calendar_days_between(reference_utc, tz, **kw):
    """SPEC-TIME-001 §IX.17: class-local dates apart, never elapsed time divided into days."""
    start = _to_authority(_ensure_aware_utc(kw.get("start"), "start"), tz)
    end = _to_authority(_ensure_aware_utc(kw.get("end"), "end"), tz)
    return {"calendar_days": (end.date() - start.date()).days}


_PRIMITIVE_DISPATCH = {
    "calendar_days_between": _calendar_days_between,
    "shift_calendar_days": _shift_calendar_days,
    "localize_timestamp": _localize_timestamp,
    "same_instant": _same_instant,
    "anchored_recurrence_boundary": _anchored_recurrence_boundary,
    "minimum_period_duration": _minimum_period_duration,
    "current_time": _current_time,
    "earlier_than": _earlier_than,
    "later_than": _later_than,
    "between_boundaries": _between_boundaries,
    "time_since": _time_since,
    "time_until": _time_until,
    "current_evaluation_day": _current_evaluation_day,
    "evaluation_day_boundaries": _evaluation_day_boundaries,
    "evaluation_period_boundaries": _evaluation_period_boundaries,
    "elapsed_duration": _elapsed_duration,
    "shift_timestamp": _shift_timestamp,
}


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def canonical_temporal_resolver(
    evaluation_type: str,
    *,
    canonical_execution_context=None,
    primitive: str,
    reference_time_utc: datetime | None = None,
    **primitive_inputs,
) -> CanonicalTemporalEvaluation:
    """
    Single authoritative temporal evaluation entry point.

    See SPEC-TIME-001 for the full contract.
    """
    if evaluation_type not in _VALID_EVALUATION_TYPES:
        raise TemporalResolutionError(
            f"Unknown evaluation type: {evaluation_type}"
        )
    if primitive not in _VALID_PRIMITIVES:
        raise TemporalResolutionError(f"Unknown primitive: {primitive}")
    if primitive == "calendar_days_between" and evaluation_type != CLASS_LEVEL_EVALUATION:
        raise TemporalResolutionError("calendar_days_between counts class-local dates and requires CLE")

    temporal_authority, class_id = _resolve_authority(
        evaluation_type, canonical_execution_context
    )
    tz = pytz.timezone(temporal_authority)

    if reference_time_utc is not None:
        ref_utc = _ensure_aware_utc(reference_time_utc, "reference_time_utc")
    else:
        ref_utc = utc_now()

    handler = _PRIMITIVE_DISPATCH[primitive]
    result = handler(
        ref_utc, tz, temporal_authority=temporal_authority, **primitive_inputs
    )

    return _make_eval(
        evaluation_type=evaluation_type,
        temporal_authority=temporal_authority,
        class_id=class_id,
        reference_utc=ref_utc,
        tz=tz,
        result=result,
    )
