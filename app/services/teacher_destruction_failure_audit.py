"""Separate failure audit for FEAT-IDEN-007 (DOM-OPS-002 §2.5).

A failed teacher destruction rolls back its success event together with the
rest of its transaction. After that rollback, one separate FEAT-IDEN-007
execution records a target-free failure outcome and writes nothing else.

Only an authorized command that then failed inside its own transaction is
recorded. A refusal (denied proof, changed scope, lost eligibility, a corrupt
pointer found while locking) is not a failure of local destruction. An error
raised by the commit itself leaves the outcome uncertain, so it is not recorded
as a failure either.
"""
from __future__ import annotations

import logging
import uuid
from contextvars import ContextVar
from functools import wraps

from app.feats.base import (
    InvariantViolation, generate_correlation_id, is_feat_active, requires_feat_context,
)

logger = logging.getLogger(__name__)

EXECUTION_MODES = ("interactive", "retention")
FAILURE_OUTCOME = "local_destruction_failed"
FAILURE_CATEGORIES = ("invariant", "internal")

_ATTEMPT: ContextVar = ContextVar("teacher_destruction_attempt", default=None)


class _Attempt:
    __slots__ = ("authorized", "failure")

    def __init__(self):
        self.authorized = False
        self.failure = None


def mark_authorized():
    """Called by the destruction command once its locked authorization passed."""
    attempt = _ATTEMPT.get()
    if attempt is not None:
        attempt.authorized = True


def mark_failed(error):
    """Called by the destruction command when it fails after authorization."""
    attempt = _ATTEMPT.get()
    if attempt is not None and attempt.authorized:
        attempt.failure = "invariant" if isinstance(error, InvariantViolation) else "internal"


def failure_fields(execution_mode, error_category):
    """The closed DOM-OPS-002 §2.5 envelope. Nothing in it names a principal."""
    return {
        "action": "ACT-IDEN-007",
        "execution_mode": execution_mode,
        "stage_before": "active",
        "stage_after": "active",
        "outcome": FAILURE_OUTCOME,
        "error_category": error_category,
    }


def records_destruction_failure(execution_mode):
    """Wrap a FEAT-IDEN-007 envelope so that its failure is audited after rollback.

    Apply it outside ``requires_feat_context``. The original exception always
    propagates unchanged, so callers keep their existing responses.
    """
    if execution_mode not in EXECUTION_MODES:
        raise ValueError("Unknown teacher destruction execution mode")

    def decorator(feat_fn):
        @wraps(feat_fn)
        def run(*args, **kwargs):
            attempt = _Attempt()
            token = _ATTEMPT.set(attempt)
            try:
                return feat_fn(*args, **kwargs)
            except Exception:
                if attempt.failure is not None:
                    _record_after_rollback(execution_mode, attempt.failure)
                raise
            finally:
                _ATTEMPT.reset(token)
        return run
    return decorator


def _record_after_rollback(execution_mode, error_category):
    if is_feat_active():
        # An enclosing transaction is still open, so the rollback is not
        # confirmed and an event written now would share its fate.
        logger.error("Teacher destruction failure audit skipped: rollback not confirmed")
        return
    try:
        _emit_failure_outcome(
            execution_mode=execution_mode, error_category=error_category,
            correlation_id=generate_correlation_id(),
            idempotency_key=f"feat-iden-007:failure-audit:{uuid.uuid4().hex}",
        )
    except Exception:  # noqa: BLE001 - the original failure must still surface
        logger.error("Teacher destruction failure audit could not be recorded")


@requires_feat_context("FEAT-IDEN-007")
def _emit_failure_outcome(*, execution_mode, error_category, correlation_id, idempotency_key):
    from app.services.audit_service import emit_audit_event

    if error_category not in FAILURE_CATEGORIES:
        raise ValueError("Unknown teacher destruction failure category")
    emit_audit_event(
        "credential_lifecycle_outcome", str(uuid.uuid4()), "TRANSITION",
        failure_fields(execution_mode, error_category),
        actor_type="system" if execution_mode == "retention" else "teacher",
    )
