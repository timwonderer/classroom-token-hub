"""INV-ARC-004: deleting a removed student's rows is bound to the seat's class.

_delete_student_scoped_rows filtered pending actions and hall passes by class only
when a class_id was passed, and with no seat list it gathered every seat the user
held in any class. Its one caller always passed both, so this was contained; the
helper now refuses rather than widening.
"""
from __future__ import annotations

import inspect

import pytest
from sqlalchemy import event

from app import db
from app.utils.student_deletion import _delete_student_scoped_rows
from tests.helpers.classroom_initializer import initialize


def test_INV_ARC_004__student_row_deletion_refuses_without_class_id(app):
    classroom = initialize("chemistry_p1", app)
    seat_id = classroom.students[0].seat.id

    with pytest.raises(ValueError):
        _delete_student_scoped_rows(
            [], [], [], [seat_id], seat_ids_for_student=[seat_id], scoped_class_id=None,
        )


def test_INV_ARC_004__student_row_deletion_refuses_before_any_delete(app):
    """The refusal comes first: a caller that catches it without rolling back keeps every row."""
    classroom = initialize("chemistry_p1", app)
    seat_id = classroom.students[0].seat.id
    statements = []

    def record(_conn, _cursor, statement, *_args):
        statements.append(statement)

    event.listen(db.engine, "before_cursor_execute", record)
    try:
        with pytest.raises(ValueError):
            _delete_student_scoped_rows(
                [1], [1], [1], [seat_id], seat_ids_for_student=[seat_id], scoped_class_id=None,
            )
    finally:
        event.remove(db.engine, "before_cursor_execute", record)
    assert not [s for s in statements if s.lstrip().upper().startswith("DELETE")]


def test_INV_ARC_004__student_row_deletion_has_no_optional_class_or_seat_scope():
    params = inspect.signature(_delete_student_scoped_rows).parameters
    for name in ("seat_ids_for_student", "scoped_class_id"):
        assert params[name].default is inspect.Parameter.empty, name
