"""Exercise the actual server-issued confirmation for manual account destruction."""
import re

from app import db
from app.models import User
from app.utils.encryption import decrypt_totp
from tests.helpers.passkey import totp_code


def manual_proof(client, entry='account', seat_ids=()):
    if entry == 'roster':
        preview = client.post('/admin/students/deletion-preview', json={'student_ids': list(seat_ids)})
        binding = preview.get_json()['destruction_scope']
    else:
        page = client.get({'class': '/admin/class-delete', 'account': '/admin/account-delete'}[entry])
        binding = re.search(r'data-destruction-scope="([a-f0-9]+)"', page.get_data(as_text=True))[1]
    with client.session_transaction() as session:
        teacher = db.session.get(User, session['user_id'])
    return {'destruction_scope': binding, 'totp_code': totp_code(decrypt_totp(teacher.totp_secret_encrypted))}
