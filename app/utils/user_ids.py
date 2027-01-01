"""The authenticated principal of a request (DOM-IDEN-006 §VIII step 1).

The signed session carries the sign-in nonce, never ``users.id``; the server
names the principal from ``users.current_session_nonce``.
"""

from __future__ import annotations

import uuid

from flask import request

_PRINCIPAL_KEY = "cth.session_principal"


def parse_user_id(value) -> str | None:
    """Return ``value`` as a canonical ``users.id`` string, or None if it is not one.

    Integers are refused: an integer is a pre-UUID id, and it names no one now.
    """
    if not isinstance(value, (str, uuid.UUID)):
        return None
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        return None


def session_user_id(session) -> str | None:
    """The ``users.id`` whose current sign-in nonce the session holds, or None.

    No match, or more than one, is no one. Looked up once per request and kept on
    the request, not ``g``, which can outlive a request.
    """
    nonce = session.get("current_session_nonce")
    if not isinstance(nonce, str) or not nonce:
        return None
    cached = request.environ.get(_PRINCIPAL_KEY)
    if cached is None or cached[0] != nonce:
        from app.models import User

        users = User.query.filter(User.current_session_nonce == nonce).limit(2).all()
        user = users[0] if len(users) == 1 else None
        # The row is held so later primary-key reads in this request reuse it.
        cached = request.environ[_PRINCIPAL_KEY] = (nonce, user.id if user else None, user)
    return cached[1]
