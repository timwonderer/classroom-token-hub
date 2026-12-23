"""
Operator notices shown on the student and teacher login pages.

Two independent notices share this module: the maintenance notice
(``login_notice.json``) and one general operational notice
(``operational_notice.json``, DOM-OPS-001 §In-Application Operational Notices),
posted by ``.github/workflows/operational-notice.yml``. Both are advisory: a
reader who never opens a login page never sees them.

The maintenance notice:

The notice is a small JSON file written onto the production host by the
``Login page notice`` GitHub Action (``.github/workflows/login-notice.yml``),
so posting or clearing it needs no deploy, no restart and no database write:

    {"message": "...", "expires_at": "2026-10-10T05:00:00Z", "posted_at": "..."}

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

LOGIN_NOTICE_FILENAME = "login_notice.json"
MAX_MESSAGE_LENGTH = 1000
MAX_NOTICE_FILE_BYTES = 16 * 1024

# The operational notice contract. infra/release-gate/guarded-ci.sh enforces the
# same one before the file is written; this copy fails closed if it ever differs.
OPERATIONAL_NOTICE_FILENAME = "operational_notice.json"
OPERATIONAL_NOTICE_FIELDS = frozenset({"level", "title", "description", "expires_at", "posted_at"})
OPERATIONAL_NOTICE_LEVELS = frozenset({"update", "reminder", "heads_up", "urgent"})
OPERATIONAL_NOTICE_TEXT_LIMITS = {"title": 120, "description": 1000}
_BIDI_CONTROLS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
_UTC_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


def login_notice_path():
    configured = current_app.config.get("LOGIN_NOTICE_PATH")
    if configured:
        return configured
    return os.path.join(current_app.instance_path, LOGIN_NOTICE_FILENAME)


def parse_login_notice(raw, now=None):
    """Return the notice message from raw JSON text, or None if it should not show.

    ``expires_at`` must be an ISO 8601 timestamp carrying a UTC offset; a naive
    timestamp is refused rather than guessed at.
    """
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None

    message = data.get("message")
    if not isinstance(message, str) or not message.strip():
        return None

    expires_raw = data.get("expires_at")
    if not isinstance(expires_raw, str):
        return None
    try:
        expires_at = datetime.fromisoformat(expires_raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if expires_at.tzinfo is None:
        return None

    if not _still_open(expires_at, now):
        return None
    message = message.strip()[:MAX_MESSAGE_LENGTH]
    try:
        # JSON can carry lone surrogates ("\ud800"), which would fail when
        # the page is encoded.
        message.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return message


def _still_open(expires_at, now):
    # A notice's expiry is platform time, not any class's calendar: SLE.
    now = now or canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="current_time",
    ).canonical_now_utc
    return canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=expires_at, reference=now,
    ).is_later


def _read_notice_file(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read(MAX_NOTICE_FILE_BYTES)
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        current_app.logger.warning("Login page notice file could not be read", exc_info=True)
        return None


def get_login_notice():
    """Return the active login notice message, or None."""
    raw = _read_notice_file(login_notice_path())
    return None if raw is None else parse_login_notice(raw)


def operational_notice_path():
    configured = current_app.config.get("OPERATIONAL_NOTICE_PATH")
    if configured:
        return configured
    return os.path.join(current_app.instance_path, OPERATIONAL_NOTICE_FILENAME)


def _utc_stamp(value):
    if not isinstance(value, str) or not _UTC_STAMP.fullmatch(value):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_operational_notice(raw, now=None):
    """Return ``{"level", "title", "description"}`` from raw JSON text, or None.

    Anything outside the contract (DOM-OPS-001 §In-Application Operational
    Notices) means "no notice", never a guess.
    """
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or set(data) != OPERATIONAL_NOTICE_FIELDS:
        return None
    if not all(isinstance(data[key], str) for key in OPERATIONAL_NOTICE_FIELDS):
        return None
    if data["level"] not in OPERATIONAL_NOTICE_LEVELS:
        return None
    for key, limit in OPERATIONAL_NOTICE_TEXT_LIMITS.items():
        text = data[key]
        if not text.strip() or text != text.strip() or len(text) > limit:
            return None
        if any(unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") or c in _BIDI_CONTROLS for c in text):
            return None
    expires_at = _utc_stamp(data["expires_at"])
    posted_at = _utc_stamp(data["posted_at"])
    if expires_at is None or posted_at is None:
        return None
    if not _still_open(expires_at, posted_at) or not _still_open(expires_at, now):
        return None
    return {"level": data["level"], "title": data["title"], "description": data["description"]}


def get_operational_notice():
    """Return the active general operational notice, or None."""
    raw = _read_notice_file(operational_notice_path())
    return None if raw is None else parse_operational_notice(raw)
