"""INV-ARC-019: a context's seat is read within that context's class.

Structural guard plus its mutation proof (SOP-TEST-003 §IX.A). The detector lives in
``tests/guards/context_seat_reads.py``.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from tests.guards.context_seat_reads import scan, violations

REPO = Path(__file__).resolve().parents[1]


def test_INV_ARC_019__app_reads_no_context_seat_without_class_scope():
    found = scan(REPO)
    assert not found, "Context seat read without class scope (use get_context_seat):\n" + "\n".join(
        f"{path}:{line}" for path, lines in found.items() for line in lines
    )


def test_INV_ARC_019__guard_reports_the_real_helper_with_its_class_scope_removed():
    source = (REPO / "app/services/identity_service.py").read_text()
    mutated = source.replace(", class_id=context.class_id).one_or_none()", ").one_or_none()")
    assert mutated != source
    assert violations(mutated)


@pytest.mark.parametrize("source", [
    "seat = db.session.get(Seat, context.seat_id)",
    "seat = db.session.get(Seat, ctx.seat_id) if ctx else None",
    "seat = db.session.get(Seat, class_context.seat_id)",
    "seat = db.session.get(Seat, g.canonical_context.seat_id)",
    """
    seat = db.session.get(
        Seat,
        canonical_context.seat_id,
    )
    """,
    "seat = db.session.get_or_404(Seat, context.seat_id)",
    "seat = Seat.query.get(context.seat_id)",
    "seat = Seat.query.get_or_404(int(context.seat_id))",
    "seat = Seat.query.filter_by(id=ctx.seat_id).one_or_none()",
    "seat = Seat.query.filter_by(id=ctx.seat_id, role='teacher').first()",
    "seat = Seat.query.filter(Seat.id == ctx.seat_id).first()",
    "seat = db.session.query(Seat).filter(ctx.seat_id == Seat.id).first()",
    """
    def page(context):
        seat_id = context.seat_id
        return db.session.get(Seat, seat_id)
    """,
    """
    def page(context):
        seat_id: int = context.seat_id
        return db.session.get(Seat, seat_id)
    """,
    """
    def page(context):
        seat_id = getattr(context, "seat_id", None)
        return db.session.get(Seat, seat_id) if seat_id else None
    """,
    """
    def page(class_context):
        seat_id = class_context.get("seat_id")
        return Seat.query.filter_by(id=seat_id).first()
    """,
    "seat = db.session.get(Seat, ident=context.seat_id)",
    "seat = db.session.get(entity=Seat, ident=context.seat_id)",
    "seat = db.get_or_404(entity=Seat, ident=context.seat_id)",
    "seat = Seat.query.get(ident=context.seat_id)",
    # A query split over statements is judged where it is used.
    """
    def page(context):
        query = Seat.query.filter_by(id=context.seat_id)
        return query.one_or_none()
    """,
    """
    def page(context):
        query = Seat.query.filter_by(id=context.seat_id)
        return query
    """,
    """
    def page(context):
        stmt = select(Seat).where(Seat.id == context.seat_id)
        return db.session.execute(stmt)
    """,
    """
    def page(context, narrow):
        query = Seat.query.filter_by(id=context.seat_id)
        if narrow:
            query = query.filter_by(class_id=context.class_id)
        return query.one_or_none()
    """,
    # The class condition must restrict the result, by the seat id's own context.
    """
    seat = Seat.query.filter(
        Seat.id == ctx.seat_id,
        or_(Seat.class_id == ctx.class_id, Seat.role == "student"),
    ).first()
    """,
    "seat = Seat.query.filter_by(id=ctx.seat_id, class_id=other_context.class_id).first()",
    "seat = Seat.query.filter(Seat.id == ctx.seat_id, Seat.class_id == other_ctx.class_id).first()",
    # A bare name traced to another context is still that context's class.
    """
    def page(ctx, other_context):
        class_id = other_context.class_id
        return Seat.query.filter_by(id=ctx.seat_id, class_id=class_id).first()
    """,
    # A reassignment on one branch does not clear the alias.
    """
    def page(context, transaction):
        seat_id = context.seat_id
        if transaction:
            seat_id = transaction.seat_id
        return db.session.get(Seat, seat_id)
    """,
])
def test_INV_ARC_019__guard_reports_an_unscoped_context_seat_read(source):
    assert violations(textwrap.dedent(source))


@pytest.mark.parametrize("source", [
    "seat = get_context_seat(context)",
    "seat = Seat.query.filter_by(id=context.seat_id, class_id=context.class_id).one_or_none()",
    "seat = Seat.query.filter_by(class_id=ctx.class_id).filter_by(id=ctx.seat_id).first()",
    "seat = Seat.query.filter(Seat.id == ctx.seat_id, Seat.class_id == ctx.class_id).first()",
    # Not a context's seat_id: another record's anchor is a different question.
    "seat = db.session.get(Seat, claim.target_seat_id)",
    "seat = db.session.get(Seat, transaction.seat_id)",
    # Not a Seat.
    "user = db.session.get(User, context.user_id)",
    # An alias does not leak out of the function that made it.
    """
    def one(context):
        seat_id = context.seat_id

    def two(seat_id):
        return db.session.get(Seat, seat_id)
    """,
    "seat = Seat.query.filter(and_(Seat.id == ctx.seat_id, Seat.class_id == ctx.class_id)).first()",
    "seat = Seat.query.filter((Seat.id == ctx.seat_id) & (Seat.class_id == ctx.class_id)).first()",
    """
    def page(context):
        class_id = context.class_id
        return Seat.query.filter_by(id=context.seat_id, class_id=class_id).first()
    """,
    """
    def page(context):
        query = Seat.query.filter_by(id=context.seat_id)
        return query.filter_by(class_id=context.class_id).one_or_none()
    """,
    """
    def page(context):
        query = Seat.query.filter_by(id=context.seat_id)
        query = query.filter(Seat.class_id == context.class_id)
        return query.one_or_none()
    """,
    # A class_id received as a parameter: its origin is not traced.
    """
    def status(student, *, class_id, ctx):
        seat_id = getattr(ctx, "seat_id", None) or getattr(student, "id", None)
        return Seat.query.filter(Seat.id == seat_id, Seat.class_id == class_id).first()
    """,
    # The alias was replaced before the read.
    """
    def page(context, transaction):
        seat_id = context.seat_id
        seat_id = transaction.seat_id
        return db.session.get(Seat, seat_id)
    """,
])
def test_INV_ARC_019__guard_accepts_scoped_and_unrelated_reads(source):
    assert violations(textwrap.dedent(source)) == []
