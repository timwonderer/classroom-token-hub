#!/usr/bin/env bash
# Forced command for DO_DEPLOY_KEY, installed BY HAND on the droplet at
# /root/release-gate/guarded-ci.sh (see README.md in this directory for the install steps — this
# repository copy is the reviewable source, not the live file). Root-owned, 0700, outside
# /opt/classroom-economy, same as guarded-deploy.sh.
#
# Why this exists: DO_DEPLOY_KEY authenticates login-notice.yml and tailscale-ssh-smoke-test.yml, and
# until this script existed, DO_DEPLOY_KEY's authorized_keys line carried no forced command at all —
# any session able to use this key (which is any session able to edit a workflow in this repository,
# since it is a repository secret) could send ANY command over it and get an unrestricted root shell.
# release-v2.yml was moved off DO_DEPLOY_KEY onto its own, gated RELEASE_DEPLOY_KEY (see
# guarded-deploy.sh), but that alone does not close the gap: the same identity that could skip
# SOP-DEP-002 in the first place could just as easily edit release-v2.yml back onto DO_DEPLOY_KEY, or
# add a new workflow step that uses it, and deploy with no gate at all — DO_DEPLOY_KEY itself was the
# hole, not which workflow happened to reference it. Every key GitHub Actions can use against the
# droplet has to be forced-command-restricted for the gate to mean anything; this is DO_DEPLOY_KEY's.
#
# Same rule as guarded-deploy.sh: $SSH_ORIGINAL_COMMAND and stdin are NEVER executed as given. This
# script classifies the request into one of three fixed, hardcoded operations — exactly what
# login-page-notice.yml, login-notice.yml and tailscale-ssh-smoke-test.yml need — and, for those that
# take an argument, re-validates that argument itself rather than trusting whatever a workflow claims it already checked.
# A command that doesn't match one of those shapes refuses, rather than guessing. This necessarily includes
# every one of guarded-deploy.sh's three shapes: a deploy attempt sent over this key is refused here,
# gate and evidence aside, because this script has no deploy operation at all.
#
# The login notice does not trust the workflow at all: LOGIN_NOTICE_CONTRACT below enforces its whole
# payload contract here — exact fields, string types, the closed level set, text limits, forbidden
# characters, timestamp format, expiry in the future and decoded size — before anything reaches disk.
# DOM-OPS-001 §Login Page Notice; app/utils/login_notice.py reads the same contract and fails closed.
#
# The notice it replaces keeps working beside it until the cutover is confirmed: login-notice.yml still
# sends NOTICE_PAYLOAD, which still writes login_notice.json, the file releases up to v2.8.0 read. The
# new notice has its own command shape and its own file, so neither can disturb the other. Remove
# do_previous_login_notice and its shape when login-notice.yml is retired (README.md).
set -euo pipefail

APP_DIR=/opt/classroom-economy
PRE_CUTOVER_APP_DIR=/root/classroom-economy   # remove once the service-account cutover is final
MAX_NOTICE_BYTES=16384     # the application reads at most 16 KiB of the notice file
MAX_NOTICE_B64_LEN=21848   # base64 length of MAX_NOTICE_BYTES
MAX_PREVIOUS_NOTICE_B64_LEN=8000   # generous relative to login-notice.yml's 1000-character message cap

fail() { echo "guarded-ci: $1" >&2; exit 1; }

# Reads decoded JSON on stdin; exits nonzero with a reason on stderr unless it is exactly a valid
# login notice. Run with -I so nothing in the environment or working directory is imported.
read -r -d '' LOGIN_NOTICE_CONTRACT <<'PY' || true
import json
import sys
import unicodedata
from datetime import datetime, timezone

FIELDS = {"level", "title", "description", "expires_at", "posted_at"}
LEVELS = {"update", "reminder", "heads_up", "urgent"}
TEXT_LIMITS = {"title": 120, "description": 1000}
# Bidirectional embeddings, overrides and isolates can make text read differently than it is stored.
BIDI_CONTROLS = set("‪‫‬‭‮⁦⁧⁨⁩")
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def bad(reason):
    print(f"guarded-ci: login notice {reason}", file=sys.stderr)
    sys.exit(1)


limit = int(sys.argv[1])
raw = sys.stdin.buffer.read(limit + 1)
if len(raw) > limit:
    bad(f"exceeds {limit} bytes")
try:
    notice = json.loads(raw.decode("utf-8"))
except (UnicodeDecodeError, ValueError):
    bad("is not UTF-8 JSON")
if not isinstance(notice, dict) or set(notice) != FIELDS:
    bad("must have exactly the fields " + ", ".join(sorted(FIELDS)))
if not all(isinstance(notice[key], str) for key in FIELDS):
    bad("fields must all be strings")
if notice["level"] not in LEVELS:
    bad("level is not one of " + ", ".join(sorted(LEVELS)))
for key, most in TEXT_LIMITS.items():
    text = notice[key]
    if not text.strip() or text != text.strip():
        bad(f"{key} is blank or has surrounding whitespace")
    if len(text) > most:
        bad(f"{key} is longer than {most} characters")
    if any(unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") or c in BIDI_CONTROLS for c in text):
        bad(f"{key} contains a control, separator or bidirectional character")
stamps = {}
for key in ("expires_at", "posted_at"):
    try:
        stamps[key] = datetime.strptime(notice[key], STAMP).replace(tzinfo=timezone.utc)
    except ValueError:
        stamps[key] = None
    # strptime also takes unpadded parts such as 2026-1-1T0:0:0Z, which the application refuses to show.
    if stamps[key] is None or stamps[key].strftime(STAMP) != notice[key]:
        bad(f"{key} is not a UTC timestamp like 2026-10-10T05:00:00Z")
if stamps["expires_at"] <= datetime.now(timezone.utc):
    bad("expires_at is not in the future")
if stamps["posted_at"] >= stamps["expires_at"]:
    bad("posted_at is not before expires_at")
PY

[ -n "${SSH_ORIGINAL_COMMAND:-}" ] || fail "no command requested; this key does not grant an interactive shell"

# --- Classify the request into exactly one hardcoded operation, then run OUR code, not theirs -------
# $SSH_ORIGINAL_COMMAND is only ever matched against these shapes. Nothing it or stdin contains is
# executed as a command past this point — see the file header for why.

# The application reads notices from the tree its service runs in, and that tree moves at the
# service-account cutover. Follow the live unit, but only ever to one of the two fixed trees above.
resolve_app_dir() {
  local live
  live="$(systemctl show -p WorkingDirectory --value classroom-economy 2>/dev/null)" || live=""
  case "$live" in
    "$APP_DIR") ;;
    "$PRE_CUTOVER_APP_DIR") APP_DIR="$PRE_CUTOVER_APP_DIR" ;;
    *) fail "classroom-economy does not run from a known application directory" ;;
  esac
  [ -d "$APP_DIR" ] || fail "application directory $APP_DIR does not exist"
}

do_smoke_test() {
  resolve_app_dir
  echo "Connected as $(whoami) on $(hostname)"
  test -d "$APP_DIR"
}

do_login_notice() {
  local payload_b64="$1"   # already shape-validated below: base64 alphabet, bounded length
  resolve_app_dir
  local dir="$APP_DIR/instance"
  local path="$dir/login_page_notice.json"

  if [ -z "$payload_b64" ]; then
    rm -f "$path"
    echo "Login notice cleared."
    return 0
  fi

  mkdir -p "$dir"
  local tmp
  tmp="$(mktemp "$dir/.login_page_notice.XXXXXX")"
  # Decoded straight to the temp file, never through a shell variable, then validated from that file:
  # what is checked is byte-for-byte what gets renamed into place.
  if ! printf '%s' "$payload_b64" | base64 -d > "$tmp" 2>/dev/null; then
    rm -f "$tmp"
    fail "notice payload is not valid base64"
  fi
  if ! python3 -I -c "$LOGIN_NOTICE_CONTRACT" "$MAX_NOTICE_BYTES" < "$tmp"; then
    rm -f "$tmp"
    exit 1
  fi
  chmod 644 "$tmp"
  mv -f "$tmp" "$path"
  echo "Login notice posted."
}

do_previous_login_notice() {
  local payload_b64="$1"   # already shape-validated below: base64 alphabet, bounded length
  resolve_app_dir
  local dir="$APP_DIR/instance"
  local path="$dir/login_notice.json"

  if [ -z "$payload_b64" ]; then
    rm -f "$path"
    echo "Login notice cleared."
    return 0
  fi

  local decoded
  decoded=$(printf '%s' "$payload_b64" | base64 -d 2>/dev/null) \
    || fail "notice payload is not valid base64"
  printf '%s' "$decoded" | python3 -I -c 'import json,sys; obj=json.load(sys.stdin); assert isinstance(obj, dict)' 2>/dev/null \
    || fail "notice payload does not decode to a JSON object"

  mkdir -p "$dir"
  local tmp
  tmp="$(mktemp "$dir/.login_notice.XXXXXX")"
  printf '%s' "$decoded" > "$tmp"
  chmod 644 "$tmp"
  mv -f "$tmp" "$path"
  echo "Login notice posted."
}

if [ "$SSH_ORIGINAL_COMMAND" = 'set -e; echo "Connected as $(whoami) on $(hostname)"; test -d ~/classroom-economy' ]; then
  do_smoke_test

elif [[ "$SSH_ORIGINAL_COMMAND" =~ ^LOGIN_NOTICE_PAYLOAD=\'([A-Za-z0-9+/]*={0,2})\'\ bash\ -s$ ]]; then
  PAYLOAD="${BASH_REMATCH[1]}"
  [ "${#PAYLOAD}" -le "$MAX_NOTICE_B64_LEN" ] || fail "notice payload exceeds ${MAX_NOTICE_B64_LEN} base64 characters"
  do_login_notice "$PAYLOAD" </dev/null   # stdin is never read

elif [[ "$SSH_ORIGINAL_COMMAND" =~ ^NOTICE_PAYLOAD=\'([A-Za-z0-9+/]*={0,2})\'\ bash\ -s$ ]]; then
  PAYLOAD="${BASH_REMATCH[1]}"
  [ "${#PAYLOAD}" -le "$MAX_PREVIOUS_NOTICE_B64_LEN" ] || fail "notice payload exceeds ${MAX_PREVIOUS_NOTICE_B64_LEN} base64 characters"
  do_previous_login_notice "$PAYLOAD" </dev/null   # the heredoc stdin login-notice.yml sends is never read

else
  fail "command does not match a known CI operation"
fi
