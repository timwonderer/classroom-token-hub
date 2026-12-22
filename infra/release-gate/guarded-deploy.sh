#!/usr/bin/env bash
# Forced command for `RELEASE_DEPLOY_KEY`, a key dedicated to release-v2.yml, installed BY HAND on the
# droplet at /root/release-gate/guarded-deploy.sh (see README.md in this directory for the install
# steps — this repository copy is the reviewable source, not the live file). Deliberately outside
# /opt/classroom-economy: that directory is reset to the release SHA on every deploy
# (`git reset --hard`, `git clean -fd docs/`), and anything inside it is something a pull request can
# edit. This file is root-owned, 0700, and nothing under version control can create, edit or delete it.
#
# This is a SEPARATE key from the shared DO_DEPLOY_KEY that login-notice.yml and
# tailscale-ssh-smoke-test.yml also authenticate with. Those two workflows send commands this script
# does not recognize (see the three-way classifier below), so forcing this script onto DO_DEPLOY_KEY's
# authorized_keys line would refuse every one of their requests the moment it was installed. Only
# RELEASE_DEPLOY_KEY's line gets this forced command. DO_DEPLOY_KEY's line is NOT left unrestricted,
# though: it gets its own forced command, guarded-ci.sh (same directory), because being a repository
# secret it could otherwise be pointed at a deploy by editing any workflow — restricting only this key
# would not have closed that gap. See guarded-ci.sh's own header for why that matters here.
#
# Why a forced command: sshd runs THIS script for every session that authenticates with this key,
# ignoring whatever command the client asked for (available below as $SSH_ORIGINAL_COMMAND). A change
# to .github/workflows/release-v2.yml can change what command release-v2.yml *tries* to send; it cannot
# change what sshd actually executes on the other end of this key.
#
# What this does NOT do, after an earlier version of this file did: it does not `exec` or otherwise run
# $SSH_ORIGINAL_COMMAND, and it does not read or forward the client's stdin into a shell. A review
# caught that passing the original command through — even after the gate and evidence checks passed —
# meant a modified release-v2.yml could send `bash -s` with arbitrary stdin and get an unrestricted
# root shell for as long as the evidence stayed fresh, which is exactly the legitimate release window.
# Root ownership and living outside the git checkout do not help against that: the deploy key itself
# runs as root, so passing its command through at all is the hole. Instead, $SSH_ORIGINAL_COMMAND is
# only ever used to CLASSIFY the request into one of three fixed, hardcoded operations below and, for
# the deploy operation, to pull out a revision that is validated as exactly 40 hex characters before
# it touches anything. No other text from the client — not the command, not stdin — is ever executed.
# A command that doesn't match one of the three known shapes refuses, rather than guessing.
#
# Consequence: if release-v2.yml's transport-check or health-check text ever changes, the matching
# clause below has to change with it, by hand, on the droplet — a mismatch fails closed (refuses
# everything) rather than open.
#
# Incident this exists to prevent: v2.4.0 (2026-10-29) was dispatched through the real, unmodified
# release-v2.yml before the maintenance window opened — an agent misread "the Cloudflare gate closes at
# 8:30" as a deadline rather than "maintenance hasn't started yet" and skipped SOP-DEP-002 steps 4-8.
# No GitHub-side control (branch protection, required review, environment reviewers, a repo secret)
# closes that gap in this repository today: the only GitHub identity here is the owner's own account,
# shared by every session acting on their behalf, and its connector scope cannot be narrowed further
# (confirmed 2026-10-29). This script is the one check that lives entirely outside that identity.
set -euo pipefail

RELEASE_GATE_DIR=/root/release-gate
EVIDENCE_JSON="$RELEASE_GATE_DIR/evidence/latest.json"
EVIDENCE_SIG="$RELEASE_GATE_DIR/evidence/latest.json.sig"
ALLOWED_SIGNERS="$RELEASE_GATE_DIR/allowed_signers"
MAX_EVIDENCE_AGE_SECONDS=7200   # one sitting: backup, counts, restore, evidence (SOP-DEP-002 §VII.A 5-7a)
GATE_URL=https://app.classroomtokenhub.com/static/manifest.json   # same probe as status_service/collector.py
ACCESS_LOGIN_DOMAIN=cloudflareaccess.com
APP_DIR=/opt/classroom-economy

fail() { echo "guarded-deploy: $1" >&2; exit 1; }

[ -n "${SSH_ORIGINAL_COMMAND:-}" ] || fail "no command requested; this key does not grant an interactive shell"

# --- 1. The Cloudflare Access gate must be closed right now -----------------------------------------
# Same classification SPEC-OPS-006 / status_service/collector.py use: an uncredentialed request for a
# static public asset that is redirected to cloudflareaccess.com (exactly, or a subdomain of it) means
# the gate is closed. A 200, a different redirect, or a bare 401/403 does not establish a closed gate,
# and this refuses rather than guess either way.
#
# Headers are stripped of carriage returns as soon as they're captured. An HTTP/2 redirect has no
# reason phrase ("HTTP/2 302", not "HTTP/2 302 Found"), which makes the status code the LAST field on
# the line — if a trailing \r were still attached, it would land on the code itself ("302\r"), never
# match the "3??" pattern below, and misclassify a genuinely closed gate as open, blocking every
# legitimate release. Stripping \r from the whole response up front, not just from the Location line,
# closes that regardless of which field ends up last.
GATE_HEADERS=$(curl -s -o /dev/null -D - --max-time 10 "$GATE_URL" | tr -d '\r') \
  || fail "could not reach $GATE_URL to check whether the Access gate is closed"
GATE_STATUS=$(printf '%s' "$GATE_HEADERS" | head -n1 | awk '{print $2}')
# tolower($0), not awk's IGNORECASE: that flag is a gawk extension that mawk (Debian/Ubuntu's default
# /usr/bin/awk) silently ignores, which would make this match nothing and fail the deploy with no
# evidence as to why.
GATE_LOCATION=$(printf '%s' "$GATE_HEADERS" | awk 'tolower($0) ~ /^location:/{print $2; exit}')
GATE_HOST=$(python3 -c "
import sys
from urllib.parse import urlsplit
print((urlsplit(sys.argv[1]).hostname or '').lower())
" "${GATE_LOCATION:-}")
case "$GATE_STATUS" in
  3??) ;;
  *) fail "Access gate is not closed: probe returned $GATE_STATUS, expected a 3xx redirect to $ACCESS_LOGIN_DOMAIN" ;;
esac
case "$GATE_HOST" in
  "$ACCESS_LOGIN_DOMAIN"|*".$ACCESS_LOGIN_DOMAIN") ;;
  *) fail "Access gate is not closed: redirect host '$GATE_HOST' is not $ACCESS_LOGIN_DOMAIN" ;;
esac

# --- 2. A real, fresh, signed backup/restore evidence file must exist -------------------------------
[ -f "$EVIDENCE_JSON" ] && [ -f "$EVIDENCE_SIG" ] \
  || fail "no release evidence at $RELEASE_GATE_DIR/evidence/; run infra/db-backup/prerelease.sh evidence <sha> from the Mac mini first"

ssh-keygen -Y verify -f "$ALLOWED_SIGNERS" -I cth-release-evidence -n cth-release -s "$EVIDENCE_SIG" \
  < "$EVIDENCE_JSON" >/dev/null \
  || fail "release evidence signature does not verify against $ALLOWED_SIGNERS"

EVIDENCE_REVISION=$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['revision'])" "$EVIDENCE_JSON")
EVIDENCE_TAKEN_AT=$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['taken_at'])" "$EVIDENCE_JSON")
EVIDENCE_EPOCH=$(date -u -d "$EVIDENCE_TAKEN_AT" +%s) || fail "release evidence has an unparseable taken_at"
NOW_EPOCH=$(date -u +%s)
EVIDENCE_AGE=$(( NOW_EPOCH - EVIDENCE_EPOCH ))
{ [ "$EVIDENCE_AGE" -ge 0 ] && [ "$EVIDENCE_AGE" -le "$MAX_EVIDENCE_AGE_SECONDS" ]; } \
  || fail "release evidence is ${EVIDENCE_AGE}s old (limit ${MAX_EVIDENCE_AGE_SECONDS}s); run prerelease.sh backup/counts/restore/evidence again"

# --- 3. Classify the request into exactly one hardcoded operation, then run OUR code, not theirs ----
# $SSH_ORIGINAL_COMMAND is only ever matched against these shapes. Nothing it or stdin contains is
# executed as a command past this point — see the file header for why.

do_transport_check() {
  test -d "$APP_DIR"
  echo "SSH transport ready on $(hostname)"
}

do_health_check() {
  local deadline=$((SECONDS + 30))
  while [ "$SECONDS" -lt "$deadline" ]; do
    if [ "$(curl --fail --silent --max-time 2 http://127.0.0.1:8000/health || true)" = "ok" ]; then
      echo "Production health passed"
      return 0
    fi
    sleep 2
  done
  echo "Health check failed: /health on 127.0.0.1:8000 did not return ok within 30s"
  return 1
}

# One directory entry root will look up: owned by $owner, not group/world-writable, no extended ACL.
# TRUST_ROOT bounds the walk: directories strictly above it are skipped. It defaults to / (production)
# and is only lowered by tests. A failed stat is untrusted: an empty substitution never compares as fine.
trusted_entry() {
  local p="$1" owner="${TRUSTED_OWNER:-root}" stop="${TRUST_ROOT:-/}" o m
  if [ "$p" != "$stop" ] && { [ "$p" = / ] || [ "${stop#"$p"/}" != "$stop" ]; }; then return 0; fi
  o=$(stat -c %U "$p") && m=$(stat -c %a "$p") || return 1
  [ "$o" = "$owner" ] && [ $(( 8#$m & 8#22 )) -eq 0 ] || return 1
  ! has_extended_acl "$p"
}

# Resolve absolute path $1 the way the kernel does, one component at a time, and trust it only if
# cthapp can swap nothing on the way: every directory searched is a trusted_entry, and each symlink
# hop restarts from its own target (realpath would hide a writable intermediate link). It must end at
# a trusted regular file, or at a directory inside $2 (venv-internal directory links).
trusted_external() {
  local rest="$1" inside="${2:-}" dir=/ comp next t hops=0
  case "$rest" in (/*) ;; (*) return 1 ;; esac
  while :; do
    while [ "${rest#/}" != "$rest" ]; do rest=${rest#/}; done
    [ -n "$rest" ] || break
    comp=${rest%%/*}
    if [ "$comp" = "$rest" ]; then rest=; else rest=${rest#*/}; fi
    case "$comp" in (.) continue ;; (..) dir=$(dirname "$dir"); continue ;; esac
    trusted_entry "$dir" || return 1
    next="${dir%/}/$comp"
    if [ -L "$next" ]; then
      hops=$((hops + 1)); [ "$hops" -le 40 ] || return 1
      t=$(readlink "$next") || return 1
      case "$t" in (/*) dir=/ ;; esac
      rest="$t${rest:+/$rest}"
    else
      dir=$next
    fi
  done
  if [ -n "$inside" ] && [ -d "$dir" ]; then
    case "$dir/" in ("$inside"/*) trusted_entry "$dir"; return ;; esac
    return 1
  fi
  [ -f "$dir" ] && trusted_entry "$dir"
}

# An extended ACL can grant cthapp write access that mode bits and owner do not show. `getfacl -s`
# prints only entries that have one, as "# file: <path>" headers; anything printed, or any getfacl
# failure, counts as an ACL (fail closed). verify_trusted_tree checks the tool exists first.
acl_paths() { sed -n 's/^# file: //p'; }
has_extended_acl() {
  local out
  out=$(getfacl -s -p -- "$@" 2>/dev/null) || return 0
  [ -n "$(printf '%s\n' "$out" | acl_paths)" ]
}

# Names of repo-config keys that make git run code or read a path of cthapp's choosing (stdin is
# `git config --name-only --list`; names print one per line, nothing printed = clean).
git_config_violations() {
  grep -Eix 'core\.(hookspath|fsmonitor|sshcommand|pager|editor)|filter\..*|diff\..*\.textconv|uploadpack\..*|include\..*|includeif\..*' || true
}

hardened_git() { git -c core.hooksPath=/dev/null -c core.fsmonitor=false -c protocol.file.allow=never "$@"; }

# Root must never consume (source, import, exec, follow) anything cthapp can write, so this runs
# BEFORE each privileged step, not only after; fails closed naming the first offending path.
verify_trusted_tree() {
  local owner="${TRUSTED_OWNER:-root}" bad link venv="$APP_DIR/venv"
  command -v getfacl >/dev/null || fail "untrusted: acl tool missing (install the acl package)"
  for t in find stat realpath readlink dirname; do command -v "$t" >/dev/null || fail "untrusted: required tool $t missing"; done
  [ ! -L "$APP_DIR" ] || fail "untrusted: $APP_DIR is a symlink"
  [ ! -L "$venv" ] && [ -d "$venv" ] || fail "untrusted: $venv is a symlink or not a directory"
  trusted_external "$venv/bin/python" \
    || fail "untrusted: interpreter $venv/bin/python resolves through or to a path cthapp could change (every hop must be a $owner-owned, non-writable entry)"
  bad=$(find "$APP_DIR" -xdev ! -type l \( ! -user "$owner" -o -perm /022 \) -print -quit) || fail "untrusted: find failed on $APP_DIR"
  [ -z "$bad" ] || fail "untrusted: $bad is not owned by $owner or is group/world-writable"
  bad=$(getfacl -R -P -s -p "$APP_DIR" 2>&1) || fail "untrusted: getfacl failed on $APP_DIR"
  bad=$(printf '%s\n' "$bad" | acl_paths | head -n1)
  [ -z "$bad" ] || fail "untrusted: $bad has an extended ACL"
  bad=$(find "$APP_DIR" -xdev -path "$venv" -prune -o -type l -print -quit) || fail "untrusted: find failed on $APP_DIR"
  [ -z "$bad" ] || fail "untrusted: unexpected symlink $bad"
  venv=$(realpath "$venv")
  bad=$(find "$APP_DIR/venv" -xdev -type l -print0 | while IFS= read -r -d '' link; do
    trusted_external "$link" "$venv" || echo "$link"
  done; [ "${PIPESTATUS[0]}" -eq 0 ] || echo "@find-failed@")   # no early break: under pipefail a SIGPIPE to find would exit without this message
  [ "$bad" != "@find-failed@" ] || fail "untrusted: find failed on $APP_DIR/venv"
  [ -z "$bad" ] || fail "untrusted: venv symlink $bad resolves through or to a path not owned by $owner or writable by others"
}

do_deploy() {
  local revision="$1"   # already validated below: exactly 40 hex characters, nothing else
  set -euo pipefail
  # Shared with guarded-docs.sh (SOP-DEP-003): a release and a docs publish never interleave.
  exec 9>"$RELEASE_GATE_DIR/deploy.lock"
  flock -w 600 9 || fail "a docs publish holds $RELEASE_GATE_DIR/deploy.lock"
  # Privileged steps run in a minimal, fixed environment, not whatever the SSH session carried.
  umask 022
  export PATH=/usr/sbin:/usr/bin:/sbin:/bin PIP_CONFIG_FILE=/dev/null PIP_NO_INPUT=1
  unset PYTHONPATH PYTHONHOME PYTHONSTARTUP PIP_INDEX_URL PIP_EXTRA_INDEX_URL GIT_DIR GIT_CONFIG_GLOBAL GIT_CONFIG_SYSTEM LD_PRELOAD LD_LIBRARY_PATH
  verify_trusted_tree
  local bad
  bad=$(git config --file "$APP_DIR/.git/config" --name-only --list) || fail "untrusted: cannot read $APP_DIR/.git/config"
  bad=$(printf '%s\n' "$bad" | git_config_violations)
  [ -z "$bad" ] || fail "untrusted: $APP_DIR/.git/config sets $(printf '%s' "$bad" | tr '\n' ' ')"
  # SPEC-OPS-008 B8 and B10 (SOP-DEP-002 VII.A step 3): static state, before any root step, and only after the
  # trust checks above, because it reads the checkout with git. Any failure stops here.
  /usr/bin/python3 -I -B "$RELEASE_GATE_DIR/drift_check.py" preflight "$revision" \
    || fail "drift preflight did not pass; nothing was changed (SOP-DEP-002 VII.D.5.5)"
  cd "$APP_DIR"
  hardened_git fetch --no-tags origin "$revision"
  hardened_git reset --hard "$revision"
  hardened_git clean -fd docs/
  # -I: ignore PYTHON* and user site. Residual risk: a .pth/sitecustomize file shipped by a dependency
  # still runs here (supply chain, not tree tampering).
  "$APP_DIR/venv/bin/python" -I -m pip install --requirement requirements.txt
  verify_trusted_tree   # pip just wrote the venv
  # The app runs as cthapp: readable, never writable, by it.
  chown -hR root:cthapp "$APP_DIR"
  chmod -R g+rX,g-w,o-rwx "$APP_DIR"   # explicit grant: a 0600 file from umask 077 must stay readable to cthapp
  chmod 0640 "$APP_DIR/.env"
  verify_trusted_tree
  # Migration context: cthapp (never root), no capabilities, read-only filesystem, private /tmp, /dev and
  # IPC, no supplementary groups; distinct from the service unit. LOG_FILE=/dev/null: the rotating
  # handler never rolls a non-regular file over, and the filesystem is read-only anyway. The process prints
  # its own identity (--pipe sends it to this session, not the journal) so the staging harness can verify it.
  systemd-run --wait --pipe --collect --quiet --unit=cth-migrate -p User=cthapp -p Group=cthapp \
    -p WorkingDirectory="$APP_DIR" -p NoNewPrivileges=yes -p ProtectSystem=strict -p ProtectHome=yes \
    -p PrivateTmp=yes -p PrivateDevices=yes -p PrivateIPC=yes -p CapabilityBoundingSet= -p UMask=0077 \
    -p Environment=PYTHONDONTWRITEBYTECODE=1 -p Environment=LOG_FILE=/dev/null \
    /bin/sh -c 'echo "cth-migrate identity uid=$(id -u) gid=$(id -g) groups=$(id -G)"; exec "$0" "$@"' \
    "$APP_DIR/venv/bin/python" -I "$APP_DIR/venv/bin/flask" db upgrade
  systemctl restart classroom-economy
  systemctl is-active --quiet classroom-economy
  # Postflight (SOP-DEP-002 VII.A step 10): B8, B10 against this release, B1-B5 effective properties, B4 for
  # every service process. A failure fails the release run, and Access stays closed.
  /usr/bin/python3 -I -B "$RELEASE_GATE_DIR/drift_check.py" postflight "$revision" \
    || fail "drift postflight did not pass; keep Access closed (SOP-DEP-002 VII.D.3)"
  echo "Released exact revision $revision"
}

if [ "$SSH_ORIGINAL_COMMAND" = 'set -e; test -d ~/classroom-economy; echo "SSH transport ready on $(hostname)"' ]; then
  do_transport_check

elif [ "$SSH_ORIGINAL_COMMAND" = 'deadline=$((SECONDS + 30)); while [ "$SECONDS" -lt "$deadline" ]; do if [ "$(curl --fail --silent --max-time 2 http://127.0.0.1:8000/health || true)" = "ok" ]; then echo "Production health passed"; exit 0; fi; sleep 2; done; echo "Health check failed: /health on 127.0.0.1:8000 did not return ok within 30s"; exit 1' ]; then
  do_health_check

elif [[ "$SSH_ORIGINAL_COMMAND" =~ ^RELEASE_REVISION=\'([0-9a-fA-F]{40})\'\ bash\ -s$ ]]; then
  REQUESTED_REVISION=$(printf '%s' "${BASH_REMATCH[1]}" | tr 'A-F' 'a-f')   # evidence.revision is lowercased on write
  [ "$EVIDENCE_REVISION" = "$REQUESTED_REVISION" ] \
    || fail "release evidence is for revision $EVIDENCE_REVISION, not the requested $REQUESTED_REVISION"
  do_deploy "$REQUESTED_REVISION" </dev/null   # the heredoc stdin release-v2.yml sends is never read; see file header

else
  fail "command does not match a known release operation"
fi
