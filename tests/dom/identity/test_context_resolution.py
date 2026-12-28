import pytest
from flask import session
from unittest.mock import patch

from app.models import Seat, User, UserRole
from app.services.context_resolver import (
    establish_request_context,
    CanonicalContext,
    ContextForbidden,
    ContextInvariantViolation,
    ContextMismatch,
    ContextNotEstablished,
    resolve_canonical_context,
)


USER_ID = "7a1c2e4b-9d3f-4c8a-b6e2-1f0d9c8b7a65"
OTHER_USER_ID = "3e5f7a9b-1c2d-4e6f-8a0b-2c4d6e8f0a1b"


def _seed_request_session(*, user_id=USER_ID, nonce="nonce"):
    session["user_id"] = user_id


class _SeatQueryStub:
    def __init__(self, seat):
        self._seat = seat

    def filter(self, *args, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return self

    def first(self):
        return self._seat


@patch("app.services.context_resolver.db.session.get")
def test_DOM_IDEN_006__resolve_canonical_context_rejects_sysadmin(mock_get, app):
    with app.test_request_context():
        _seed_request_session()
        mock_get.return_value = User(id=USER_ID, user_role=UserRole.SYSADMIN)
        with pytest.raises(ContextForbidden, match="System administrators cannot possess Class Context."):
            establish_request_context()  # the test stands in for the request boundary
            resolve_canonical_context()


@patch("app.services.context_resolver.db.session.get")
def test_DOM_IDEN_006__resolve_canonical_context_missing_keys(mock_get, app):
    with app.test_request_context():
        with pytest.raises(ContextNotEstablished, match="Missing user_id in session."):
            establish_request_context()  # the test stands in for the request boundary
            resolve_canonical_context()


@patch("app.services.context_resolver.db.session.get")
def test_DOM_IDEN_006__resolve_canonical_context_missing_scope_fails_closed(mock_get, app):
    with app.test_request_context():
        _seed_request_session()
        mock_get.return_value = User(id=USER_ID, user_role=UserRole.TEACHER, last_active_class_id=None)
        with pytest.raises(ContextInvariantViolation, match="Missing canonical class_id in user context."):
            establish_request_context()  # the test stands in for the request boundary
            resolve_canonical_context()


@patch("app.services.context_resolver.db.session.get")
def test_DOM_IDEN_006__resolve_canonical_context_missing_seat_pointer_fails_closed(mock_get, app):
    """A class pointer never authorizes guessing a seat from membership."""
    with app.test_request_context():
        _seed_request_session()
        mock_get.return_value = User(
            id=USER_ID,
            user_role=UserRole.STUDENT,
            last_active_class_id="some-uuid",
            last_active_seat_id=None,
        )
        with pytest.raises(ContextInvariantViolation, match="Missing canonical last_active_seat_id"):
            establish_request_context()  # the test stands in for the request boundary
            resolve_canonical_context()


@patch("app.services.context_resolver.db.session.get")
def test_DOM_IDEN_006__resolve_canonical_context_invalid_format(mock_get, app):
    with app.test_request_context():
        session["user_id"] = "not-a-uuid"
        with pytest.raises(ContextNotEstablished, match="Invalid format for user_id."):
            establish_request_context()  # the test stands in for the request boundary
            resolve_canonical_context()


@patch("app.services.context_resolver.db.session.query")
@patch("app.services.context_resolver.db.session.get")
def test_DOM_IDEN_006__resolve_canonical_context_seat_not_found(mock_get, mock_query, app):
    with app.test_request_context():
        _seed_request_session()
        def fake_get(model, ident):
            if model is User:
                return User(id=USER_ID, last_active_class_id="some-uuid", last_active_seat_id=2)
            return None
        mock_get.side_effect = fake_get
        mock_query.return_value = _SeatQueryStub(None)
        with pytest.raises(ContextInvariantViolation, match="Missing or deleted last_active_seat_id"):
            establish_request_context()  # the test stands in for the request boundary
            resolve_canonical_context()


@patch("app.services.context_resolver.db.session.query")
@patch("app.services.context_resolver.db.session.get")
def test_DOM_IDEN_006__resolve_canonical_context_seat_unclaimed(mock_get, mock_query, app):
    with app.test_request_context():
        _seed_request_session()
        def fake_get(model, ident):
            if model is User:
                return User(id=USER_ID, last_active_class_id="some-uuid", last_active_seat_id=1)
            if model is Seat:
                return Seat(id=1, user_id=USER_ID, class_id="some-uuid", role="student", claimed_at=None)
            return None
        mock_get.side_effect = fake_get
        mock_query.return_value = _SeatQueryStub(Seat(id=1, user_id=USER_ID, class_id="some-uuid", role="student", claimed_at=None))
        with pytest.raises(ContextInvariantViolation, match="Student seat is not claimed."):
            establish_request_context()  # the test stands in for the request boundary
            resolve_canonical_context()


@patch("app.services.context_resolver.db.session.query")
@patch("app.services.context_resolver.db.session.get")
def test_DOM_IDEN_006__resolve_canonical_context_seat_in_another_class(mock_get, mock_query, app):
    """The seat is read inside the active class, so one in another class is not found."""
    with app.test_request_context():
        _seed_request_session()
        def fake_get(model, ident):
            if model is User:
                return User(id=USER_ID, last_active_class_id="some-uuid", last_active_seat_id=2)
            if model is Seat:  # an unscoped read would find it
                return Seat(id=2, user_id=USER_ID, class_id="different-uuid", claimed_at="2023-01-01")
            return None
        mock_get.side_effect = fake_get
        mock_query.return_value = _SeatQueryStub(None)  # the class-scoped read finds nothing
        with pytest.raises(ContextInvariantViolation, match="Missing or deleted last_active_seat_id"):
            establish_request_context()  # the test stands in for the request boundary
            resolve_canonical_context()


@patch("app.services.context_resolver.db.session.query")
@patch("app.services.context_resolver.db.session.get")
def test_DOM_IDEN_006__resolve_canonical_context_user_mismatch(mock_get, mock_query, app):
    with app.test_request_context():
        _seed_request_session()
        def fake_get(model, ident):
            if model is User:
                return User(id=USER_ID, last_active_class_id="some-uuid", last_active_seat_id=2)
            if model is Seat:
                return Seat(id=1, user_id=OTHER_USER_ID, class_id="some-uuid", claimed_at="2023-01-01")
            return None
        mock_get.side_effect = fake_get
        mock_query.return_value = _SeatQueryStub(Seat(id=1, user_id=OTHER_USER_ID, class_id="some-uuid", claimed_at="2023-01-01"))
        with pytest.raises(ContextMismatch, match="last_active_seat_id does not belong to authenticated user."):
            establish_request_context()  # the test stands in for the request boundary
            resolve_canonical_context()


@patch("app.services.context_resolver.db.session.query")
@patch("app.services.context_resolver.db.session.get")
def test_DOM_IDEN_006__resolve_canonical_context_success(mock_get, mock_query, app):
    with app.test_request_context():
        _seed_request_session()
        def fake_get(model, ident):
            if model is User:
                return User(id=USER_ID, last_active_class_id="some-uuid", last_active_seat_id=1)
            if model is Seat:
                return Seat(id=1, user_id=USER_ID, class_id="some-uuid", claimed_at="2023-01-01", role="student")
            return None
        mock_get.side_effect = fake_get
        mock_query.return_value = _SeatQueryStub(Seat(id=1, user_id=USER_ID, class_id="some-uuid", claimed_at="2023-01-01", role="student"))
        establish_request_context()  # the test stands in for the request boundary
        context = resolve_canonical_context()
        assert context.user_id == USER_ID
        assert context.class_id == "some-uuid"
        assert context.seat_id == 1
        assert context.actor_role == "student"


@patch("app.services.context_resolver.db.session.get")
def test_DOM_IDEN_006__resolve_canonical_context_teacher_exception_returns_none(mock_get, app):
    with app.test_request_context("/admin/onboarding", method="GET"):
        _seed_request_session()
        def fake_get(model, ident):
            if model is User:
                return User(id=USER_ID, user_role=UserRole.TEACHER, last_active_class_id=None)
            return None
        mock_get.side_effect = fake_get
        with pytest.raises(ContextInvariantViolation, match="Missing canonical class_id in user context."):
            establish_request_context()  # the test stands in for the request boundary
            resolve_canonical_context()


def test_DOM_IDEN_006__canonical_context_guards():
    context = CanonicalContext(user_id=USER_ID, class_id="uuid", seat_id=1, actor_role="student")

    with pytest.raises(AttributeError, match="Strict context invariant violation: cannot access join_code"):
        _ = context.join_code

    with pytest.raises(AttributeError, match="Strict context invariant violation: cannot access teacher_id"):
        _ = context.teacher_id

    with pytest.raises(AttributeError, match="Strict context invariant violation: cannot access student_id"):
        _ = context.student_id
