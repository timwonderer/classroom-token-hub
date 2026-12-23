"""
Operator notice shown on the student and teacher login pages.

The notice is a small JSON file written onto the production host by the
``Login page notice (levels)`` GitHub Action (``.github/workflows/login-page-notice.yml``),
so posting or clearing it needs no deploy, no restart and no database write:

    {"level": "heads_up", "title": "...", "description": "...",
     "expires_at": "2026-10-10T05:00:00Z", "posted_at": "..."}

DOM-OPS-001 §Login Page Notice defines the contract. The production key's
forced command (``infra/release-gate/guarded-ci.sh``) enforces it before the
file is written; this reader checks it again and fails closed if it ever
differs. The notice is advisory: a reader who never opens a login page never
sees it.

It lives in Flask's instance folder by default (``instance/`` is gitignored and
untouched by the release workflow's ``git reset --hard`` / ``git clean -fd docs/``),
or at ``LOGIN_NOTICE_PATH`` when that is set.

The file is read only when a login page renders. Anything wrong with it
(missing, unreadable, malformed, expired) means "no notice": a bad notice must
never break sign-in.
"""

import json
import os
import re
import unicodedata
from datetime import datetime

from flask import current_app

from app.utils.canonical_temporal_resolver import (
    SYSTEM_LEVEL_EVALUATION,
    canonical_temporal_resolver,
)

LOGIN_NOTICE_FILENAME = "login_page_notice.json"
MAX_NOTICE_FILE_BYTES = 16 * 1024
NOTICE_FIELDS = frozenset({"level", "title", "description", "expires_at", "posted_at"})
NOTICE_LEVELS = frozenset({"update", "reminder", "heads_up", "urgent"})
NOTICE_TEXT_LIMITS = {"title": 120, "description": 1000}
_BIDI_CONTROLS = frozenset("‪‫‬‭‮⁦⁧⁨⁩")
_UTC_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", re.ASCII)


def login_notice_path():
    configured = current_app.config.get("LOGIN_NOTICE_PATH")
    if configured:
        return configured
    return os.path.join(current_app.instance_path, LOGIN_NOTICE_FILENAME)


def _utc_stamp(value):
    if not isinstance(value, str) or not _UTC_STAMP.fullmatch(value):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _later(candidate, reference):
    # A notice's expiry is platform time, not any class's calendar: SLE.
    reference = reference or canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="current_time",
    ).canonical_now_utc
    return canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=candidate, reference=reference,
    ).is_later


def parse_login_notice(raw, now=None):
    """Return ``{"level", "title", "description"}`` from raw JSON text, or None.

    Anything outside the contract means "no notice", never a guess.
    """
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or set(data) != NOTICE_FIELDS:
        return None
    if not all(isinstance(data[key], str) for key in NOTICE_FIELDS):
        return None
    if data["level"] not in NOTICE_LEVELS:
        return None
    for key, limit in NOTICE_TEXT_LIMITS.items():
        text = data[key]
        if not text.strip() or text != text.strip() or len(text) > limit:
            return None
        if any(unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") or c in _BIDI_CONTROLS for c in text):
            return None
    expires_at = _utc_stamp(data["expires_at"])
    posted_at = _utc_stamp(data["posted_at"])
    if expires_at is None or posted_at is None:
        return None
    if not _later(expires_at, posted_at) or not _later(expires_at, now):
        return None
    return {"level": data["level"], "title": data["title"], "description": data["description"]}


def get_login_notice():
    """Return the active login notice, or None."""
    try:
        with open(login_notice_path(), "rb") as handle:
            raw = handle.read(MAX_NOTICE_FILE_BYTES + 1)
        if len(raw) > MAX_NOTICE_FILE_BYTES:
            return None
        raw = raw.decode("utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        current_app.logger.warning("Login notice file could not be read", exc_info=True)
        return None
    return parse_login_notice(raw)
