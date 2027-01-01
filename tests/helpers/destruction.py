"""Exercise the actual server-issued confirmation for manual account destruction."""
import re

from app import db
from app.models import User
from app.utils.encryption import decrypt_totp
from tests.helpers.passkey import totp_code


def account_gate_phrase(client):
    """The confirmation phrase the account deletion page asks the signed-in teacher to type."""
    import html
    page = client.get('/admin/account-delete').get_data(as_text=True)
    return html.unescape(re.search(r'data-confirmation-phrase="([^"]*)"', page)[1])


def manual_proof(client, entry='account', seat_ids=()):
    if entry == 'roster':
        preview = client.post('/admin/students/deletion-preview', json={'student_ids': list(seat_ids)})
        binding = preview.get_json()['destruction_scope']
    else:
        page = client.get({'class': '/admin/class-delete', 'account': '/admin/account-delete'}[entry])
        binding = re.search(r'data-destruction-scope="([a-f0-9]+)"', page.get_data(as_text=True))[1]
    with client.session_transaction() as session:
        teacher = User.query.filter_by(current_session_nonce=session['current_session_nonce']).one()
    return {'destruction_scope': binding, 'totp_code': totp_code(decrypt_totp(teacher.totp_secret_encrypted))}


def destruction_outcomes():
    """FEAT-IDEN-007 outcome events in order, each named by the one envelope its digest proves.

    Returns ``(kind, execution_mode, error_category)`` tuples, where ``kind`` is
    ``"success"`` or ``"failure"``. The protected payload is stored only as a
    digest, so each event is matched against every lawful envelope.
    """
    from app.models import AuditEvent
    from app.services.audit_service import _compute_payload_digest
    from app.services.teacher_destruction_failure_audit import (
        EXECUTION_MODES, FAILURE_CATEGORIES, failure_fields,
    )

    envelopes = {}
    for mode in EXECUTION_MODES:
        envelopes[("success", mode, None)] = {
            "action": "ACT-IDEN-007", "execution_mode": mode, "stage_before": "active",
            "stage_after": "destroyed", "outcome": "local_destroyed",
        }
        for category in FAILURE_CATEGORIES:
            envelopes[("failure", mode, category)] = failure_fields(mode, category)
    named = []
    for event in AuditEvent.query.filter_by(
        table_name="credential_lifecycle_outcome", feat_id="FEAT-IDEN-007",
    ).order_by(AuditEvent.id):
        matches = [name for name, fields in envelopes.items() if _compute_payload_digest(
            event.table_name, event.row_pk, event.operation, event.class_id, fields,
        ) == event.payload_digest]
        assert len(matches) == 1, "FEAT-IDEN-007 outcome outside the closed envelope"
        named.append(matches[0])
    return named
