"""Session display-name caches. None holds a teacher's decrypted name.

Audit S10: ``set_admin_display_name_cache`` used to write the teacher's
decrypted display name into the Flask session -- a signed but unencrypted
cookie, which put plaintext PII at rest in conflict with INV-CORE-000 section 2
and INV-ARC-018 section VII.1 (Tim's ruling, 2026-10-12).

A teacher's name is class-scoped, so nothing here resolves it: the admin layout
context processor reads it from the seat in the request's canonical class
context, and shows no name when there is none.
``set_admin_display_name_cache`` is a no-op that only purges a legacy cookie:
callers (settings, class creation, passkey sign-in) still call it.

``get_teacher_display_name_cache`` / ``upsert_teacher_display_name_cache`` are
unrelated and unaffected: they cache only the literal placeholder string
"Teacher" keyed by teacher user id, never a decrypted name.
"""

from __future__ import annotations

from flask import session


ADMIN_DISPLAY_NAME_KEY = "admin_display_name"
ADMIN_DISPLAY_NAME_ID_KEY = "admin_display_name_user_id"
TEACHER_DISPLAY_NAME_CACHE_KEY = "teacher_display_name_cache"


def _purge_legacy_admin_display_name_cache() -> None:
    session.pop(ADMIN_DISPLAY_NAME_ID_KEY, None)
    session.pop(ADMIN_DISPLAY_NAME_KEY, None)


def set_admin_display_name_cache(*, user_id: int, display_name: str) -> None:
    """No-op (audit S10) -- kept so existing call sites need no change.

    Still purges any legacy plaintext name a pre-fix session cookie carries,
    so a caller such as login -- which goes on to set other session keys and
    redirect -- doesn't re-send that stale cookie forward unscrubbed while
    waiting for a later request to call the getter.
    """
    _purge_legacy_admin_display_name_cache()


def clear_admin_display_name_cache() -> None:
    _purge_legacy_admin_display_name_cache()


def get_teacher_display_name_cache() -> dict[str, str]:
    cache = session.get(TEACHER_DISPLAY_NAME_CACHE_KEY)
    if isinstance(cache, dict):
        return cache
    return {}


def upsert_teacher_display_name_cache(entries: dict[str, str]) -> None:
    cache = get_teacher_display_name_cache()
    cache.update(entries)
    session[TEACHER_DISPLAY_NAME_CACHE_KEY] = cache


def clear_teacher_display_name_cache() -> None:
    session.pop(TEACHER_DISPLAY_NAME_CACHE_KEY, None)
