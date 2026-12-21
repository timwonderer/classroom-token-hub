"""FEAT-IDEN-108 isolated exercise. No real adapter, production entry or schedule.

Each simulated snapshot is one complete, indivisible provider read. A future
paged adapter requires its own measured call accounting and integration proof.
"""
from dataclasses import dataclass
from math import isfinite
from secrets import SystemRandom
from time import monotonic
from uuid import uuid4

from flask import current_app, has_request_context

from app.extensions import db
from app.feats.base import FEATContext, generate_correlation_id
from app.models import User
from app.services.audit_service import emit_audit_event
from app.services.passkey_service import credential_match_key
from app.utils.user_ids import parse_passkey_external_id, passkey_external_id


@dataclass(frozen=True, repr=False)
class Entry:
    external: str
    credentials: tuple[str, ...]
    aliases: tuple[str, ...]
    credential_count: int
    alias_count: int


@dataclass(frozen=True, repr=False)
class Snapshot:
    tenant: str
    entries: tuple[Entry, ...]
    total: int
    complete: bool
    stable: bool


@dataclass
class Counts:
    examined: int = 0
    eligible: int = 0
    attempted: int = 0
    verified: int = 0
    deferred: int = 0
    uncertain: int = 0
    failed: int = 0
    calls: int = 0
    status: str = "complete"


def _index(snapshot, tenant):
    if (type(snapshot) is not Snapshot or snapshot.tenant != tenant
            or snapshot.complete is not True or snapshot.stable is not True
            or type(snapshot.entries) is not tuple or type(snapshot.total) is not int
            or snapshot.total != len(snapshot.entries)):
        raise ValueError
    indexed, credentials, aliases = {}, set(), set()
    for row in snapshot.entries:
        if type(row) is not Entry:
            raise ValueError
        uid = parse_passkey_external_id(row.external)
        if not uid or passkey_external_id(uid) != row.external or uid in indexed:
            raise ValueError
        for values, count, seen, normalize in (
            (row.credentials, row.credential_count, credentials, credential_match_key),
            (row.aliases, row.alias_count, aliases, str.casefold),
        ):
            if type(values) is not tuple or type(count) is not int or len(values) != count:
                raise ValueError
            for value in values:
                if type(value) is not str or not value or value.strip() != value:
                    raise ValueError
                key = normalize(value)
                if not key or key in seen:
                    raise ValueError
                seen.add(key)
        indexed[uid] = row
    return indexed


def _record(outcome):
    with FEATContext("FEAT-IDEN-108", idempotency_key=generate_correlation_id()):
        emit_audit_event(
            "credential_lifecycle_outcome", str(uuid4()), "TRANSITION",
            {"action": "ACT-IDEN-108", "execution_mode": "system",
             "stage_before": "inventory", "stage_after": "inventory", "outcome": outcome},
            actor_type="system",
        )


def _writer_ids():
    with db.session.begin():
        return {str(uid) for (uid,) in db.session.query(User.id).all()}


def exercise_orphan_sweep(simulator, *, tenant, calls, removals, seconds):
    """Simulate a single exclusive run on an isolated test writer only.

    The simulator models an externally held exclusion lease, scoped to this
    tenant and writer, including restoration and issuance exclusion. A boolean
    simulation cannot establish those properties on a real provider.
    """
    if not current_app.testing:
        raise PermissionError("Simulator requires testing mode")
    if has_request_context():
        raise PermissionError("No interactive authority")
    if db.session().in_transaction():
        raise PermissionError("Requires an independent writer session")
    if (type(tenant) is not str or not tenant.strip()
            or any(type(n) is not int or n <= 0 for n in (calls, removals))
            or type(seconds) not in (float, int) or not isfinite(seconds) or seconds <= 0):
        raise PermissionError
    result = Counts()
    budget_end = monotonic() + seconds  # a monotonic reading, not an instant (SPEC-TIME-001 exempts monotonic)

    def check():
        if simulator.exclusive(tenant) is not True or db.session().in_transaction():
            raise PermissionError
        if monotonic() >= budget_end or result.calls >= calls:
            raise TimeoutError

    def inventory():
        check()
        result.calls += 1
        snapshot = simulator.snapshot(budget_end)
        if monotonic() >= budget_end:
            raise TimeoutError
        return _index(snapshot, tenant)

    pending = dispatched = False
    try:
        check()
        _record("authorized")
        current = inventory()
        local = _writer_ids()
        if current and not local.intersection(current):
            raise ValueError
        candidates = sorted(current.keys() - local)
        result.examined, result.eligible = len(current), len(candidates)
        SystemRandom().shuffle(candidates)
        for uid in candidates:
            if result.attempted >= removals or result.calls + 3 > calls:
                result.status = "capacity"
                break
            if inventory() != current:
                raise ValueError
            check()
            _record("attempt")
            pending = True
            local = _writer_ids()
            if not local.intersection(current):
                raise ValueError
            if uid in local:
                _record("skipped")
                result.deferred += 1
                pending = False
                continue
            check()
            result.calls += 1
            result.attempted += 1
            dispatched = True
            if simulator.remove_exact(current[uid], budget_end) is not True:
                raise ValueError
            del current[uid]
            if inventory() != current or simulator.exclusive(tenant) is not True:
                raise ValueError
            _record("verified")
            result.verified += 1
            pending = dispatched = False
    except Exception as exc:
        db.session.rollback()
        result.status = "uncertain" if dispatched else (
            "capacity" if isinstance(exc, TimeoutError) else "invalid")
        result.uncertain += int(dispatched)
        result.failed += int(not dispatched and result.status == "invalid")
        if pending or result.calls:
            try:
                _record("uncertain" if dispatched else "failed")
            except Exception:
                db.session.rollback()
                result.status = "audit_failure"
    result.deferred = result.eligible - result.attempted
    return result
