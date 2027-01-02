"""FEAT-IDEN-007 and FEAT-CLASS-006 manual confirmation. The opaque digest selects no target."""
import hmac
import json

from flask import current_app

from app.extensions import db
from app.models import Seat, UserRole
from app.services.class_configuration_query_service import get_all_classes_by_teacher
from app.services.credential_lifecycle import TOTP_MIN_SEED_BITS, decoded_secret_bits, evaluate_totp_code
from app.services.identity_service import session_is_current


class DestructionDenied(Exception):
    """The current locked consequence or authentication could not be confirmed."""


def destruction_scope(teacher, *, feat_id, entry, class_id=None, seat_ids=()):
    """Authenticate the exact displayed scope without serializing identity into HTML."""
    if feat_id == "FEAT-CLASS-006" and class_id and entry in {"class", "roster"}:
        # Only this class is affected and locked. Never enumerate sibling rosters.
        owned = [class_id]
    elif feat_id == "FEAT-IDEN-007":
        owned = None
    else:
        raise DestructionDenied
    # The scope is read in the deletion's own system scope (app/rls.py), so the page and
    # the final check see the same rows whichever class is active.
    from app import rls
    with rls.system_scope(db.session, rls.SystemOperation.ACCOUNT_DELETION):
        if owned is None:
            owned = sorted(row.class_id for row in get_all_classes_by_teacher(teacher.id))
        seats = db.session.query(
            Seat.class_id, Seat.id, Seat.user_id, Seat.role, Seat.claim_generation,
        ).filter(Seat.class_id.in_(owned)).order_by(Seat.id).all()
    evidence = [
        f"{feat_id}:v1", teacher.id, teacher.current_session_nonce,
        teacher.credential_generation, entry, class_id, sorted(seat_ids), owned,
        [tuple(row) for row in seats],
    ]
    key = current_app.config["SECRET_KEY"]
    return hmac.new(
        key.encode() if isinstance(key, str) else key,
        json.dumps(evidence, separators=(",", ":")).encode(), "sha256",
    ).hexdigest()


def verify_manual_destruction(teacher, *, context, session_nonce, data, entry, seat_ids=()):
    """Called only by the local destruction command after its final lock wait."""
    class_id = None if entry == "account" else context.class_id
    if (teacher.user_role != UserRole.TEACHER or teacher.id != context.user_id
            or entry not in {"account", "class", "roster"}
            or (entry != "account" and (
                not class_id or class_id != teacher.last_active_class_id
                or context.seat_id != teacher.last_active_seat_id))):
        raise DestructionDenied
    supplied = data.get("destruction_scope")
    from app.feats.base import get_active_feat_name
    expected = destruction_scope(
        teacher, feat_id=get_active_feat_name(), entry=entry, class_id=class_id, seat_ids=seat_ids,
    )
    if (not isinstance(supplied, str) or not supplied.isascii()
            or not hmac.compare_digest(supplied, expected)
            or not session_is_current(teacher, session_nonce)
            or decoded_secret_bits(teacher) < TOTP_MIN_SEED_BITS
            or not evaluate_totp_code(teacher, data.get("totp_code"))):
        raise DestructionDenied
