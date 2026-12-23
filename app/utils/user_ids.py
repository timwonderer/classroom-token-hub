"""The one place a ``users.id`` is parsed from outside the database.

``users.id`` is a random UUID (INV-ARC-019 §VI). Code that reads it from a
``User`` row passes it along untouched. Values that arrive as text (the session
cookie) are parsed here, so a malformed
or pre-UUID value is refused before it reaches a query, where Postgres would
reject it as invalid ``uuid`` input.
"""

from __future__ import annotations

import uuid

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
    """The authenticated principal named by the session, if it names one validly."""
    return parse_user_id(session.get("user_id"))
