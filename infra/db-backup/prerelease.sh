#!/usr/bin/env bash
# Pre-release backup and restore check from the operator's Mac (SOP-DEP-002 §VII.A steps 5-7).
#
#   bash infra/db-backup/prerelease.sh backup    # stops the app, takes and verifies one point
#   bash infra/db-backup/prerelease.sh counts    # compares that point's table counts with live production
#   bash infra/db-backup/prerelease.sh restore   # restores it with ~/cth-backup/identity.txt, then deletes the identity
#   bash infra/db-backup/prerelease.sh evidence <sha>   # signs + uploads proof of the above for release-v2.yml's
#                                                        # droplet-side gate (infra/release-gate/guarded-deploy.sh)
#   bash infra/db-backup/prerelease.sh close-tunnel   # closes the tunnel if a run is abandoned before `restore`
#
# All three steps reach production through one SSH tunnel (127.0.0.1:55433), owned through a control socket so it
# can be checked and closed exactly. `backup` opens it and keeps it open on success for `counts` and `restore`;
# `restore` closes it on exit. Until 2026-10-22 nothing closed it: the v2.2.4 tunnel was still listening six days
# later and blocked the v2.3.0 backup.
#
# Reads the source URL from ~/cth-backup/source_url (mode 600), so nobody types a password. Before `restore`, the
# operator copies the age key to the clipboard and runs:  umask 077; pbpaste > ~/cth-backup/identity.txt
# The application stays stopped; the release workflow restarts it.
set -euo pipefail

export PATH="${CTH_BACKUP_PG_BIN:-/opt/homebrew/opt/postgresql@14/bin}:$PATH"   # client major must match the server (14); override via CTH_BACKUP_PG_BIN
# colima on macOS; elsewhere Docker's own default socket.
[ -n "${DOCKER_HOST:-}" ] || [ ! -S "$HOME/.colima/default/docker.sock" ] || export DOCKER_HOST="unix://$HOME/.colima/default/docker.sock"
export CTH_BACKUP_SOURCE_URL="$(cat ~/cth-backup/source_url)"
export CTH_BACKUP_VERIFY_URL='postgresql://postgres:verify@127.0.0.1:55432/cth_backup_verify'
export CTH_BACKUP_AGE_RECIPIENTS_FILE=~/cth-backup/recipients.txt
unset CTH_BACKUP_REMOTE CTH_BACKUP_POINTS_DIR   # points go under CTH_BACKUP_STATE_DIR, which use_drive checks
PY=~/cth-backup-venv/bin/python
TOOL="$(cd "$(dirname "$0")" && pwd)/cth_db_backup.py"
REDACT='s#postgresql://[^ ]*@#postgresql://[redacted]@#g'
SOCK=~/cth-backup/tunnel.sock

tunnel_up() { [ -S "$SOCK" ] && ssh -S "$SOCK" -O check root@cth 2>/dev/null; }
open_tunnel() {
  tunnel_up && return 0
  # A socket left by a reboot or an unclean exit has no master behind it. Starting a new master on that path
  # would make ssh continue without one, an uncontrollable tunnel, so remove it first and check the result.
  rm -f "$SOCK"
  ssh -f -N -M -S "$SOCK" -o ExitOnForwardFailure=yes -L 55433:127.0.0.1:5432 root@cth
  tunnel_up || { echo "the tunnel started without its control socket; close it: lsof -nP -iTCP:55433 -sTCP:LISTEN"; exit 1; }
}
close_tunnel() {
  if tunnel_up; then ssh -S "$SOCK" -O exit root@cth 2>/dev/null || true; echo "tunnel closed"; fi
  rm -f "$SOCK"
}

# Owner ruling 2026-12-26 (SOP-DB-005 §VIII): points are written to the backup drive only, never to this computer.
use_drive() {
  local root
  root="$("$PY" -c 'import sys; sys.path.insert(0, sys.argv[1]); import cth_backup_scheduled as s; print(s.points_root(s.settings()))' \
    "$(dirname "$TOOL")")" || exit 1
  export CTH_BACKUP_STATE_DIR="${CTH_BACKUP_STATE_DIR:-$root/prerelease-$(date -u +%F)}"
  case "$CTH_BACKUP_STATE_DIR" in
    *..*) echo "CTH_BACKUP_STATE_DIR must not contain .."; exit 1 ;;
    "$root"/prerelease-*) ;;
    *) echo "CTH_BACKUP_STATE_DIR must be a prerelease-* folder in $root"; exit 1 ;;
  esac
}

latest() { ls -t "$CTH_BACKUP_STATE_DIR"/points/*."$1" 2>/dev/null | head -1 || true; }   # this run's state dir only
# A verified pre-release point deletes every older pre-release one, never the scheduled point (SOP-DB-005 §VIII).
# The scheduled runner's cleanup does it, holding each folder's run.lock so a run in progress is never touched.
drop_older_prerelease() {
  "$PY" -c 'import sys; sys.path.insert(0, sys.argv[1]); import cth_backup_scheduled as s; s.drop_older_prerelease(s.points_root(s.settings()), sys.argv[2], print)' \
    "$(dirname "$TOOL")" "$1"
}

case "${1:-}" in
backup)
  pg_dump --version
  # Prerequisite validation BEFORE anything touches production: a removed or relocated backup-venv
  # interpreter (e.g. the Homebrew Python it was built against gets upgraded out from under it) must
  # fail here, not after classroom-economy is already stopped with nothing able to back it up.
  [ -x "$PY" ] || { echo "$PY not found or not executable: rebuild the backup venv (see infra/db-backup/README.md) before releasing"; exit 1; }
  "$PY" --version >/dev/null 2>&1 \
    || { echo "$PY does not run ('$PY --version' failed): rebuild the backup venv before releasing"; exit 1; }
  "$PY" -c 'import psycopg2' >/dev/null 2>&1 \
    || { echo "$PY cannot import psycopg2: rebuild the backup venv (pip install psycopg2-binary) before releasing"; exit 1; }
  use_drive   # before production is touched
  # A new point invalidates any earlier counts/restore receipt for this state dir: `evidence` must not
  # be able to read a stale .ok left over from a previous point taken the same day.
  rm -f "$CTH_BACKUP_STATE_DIR/counts.ok" "$CTH_BACKUP_STATE_DIR/restore.ok"
  if ! tunnel_up && lsof -nP -iTCP:55433 -sTCP:LISTEN >/dev/null; then
    echo "port 55433 is already in use by something this script does not own (a tunnel from before control"
    echo "sockets?): close it first, e.g. lsof -nP -iTCP:55433 -sTCP:LISTEN"; exit 1
  fi
  docker rm -f cth-verify >/dev/null 2>&1 || true
  docker run --rm -d --name cth-verify -e POSTGRES_PASSWORD=verify \
    -p 127.0.0.1:55432:5432 --tmpfs /var/lib/postgresql/data postgres:14
  # Bounded, polling readiness wait in place of a fixed sleep: the container's postgres:14 init time
  # varies by host load, so a fixed sleep either wastes time or (as happened during the v2.5.0 release)
  # loses the race and leaves cth-verify not yet accepting connections when createdb runs. Fail closed
  # if it never comes up within the bound rather than proceeding against a server that isn't ready.
  ready=0
  for _ in $(seq 1 30); do
    if pg_isready -h 127.0.0.1 -p 55432 -U postgres >/dev/null 2>&1; then
      ready=1
      break
    fi
    sleep 1
  done
  if [ "$ready" -ne 1 ]; then
    echo "cth-verify postgres:14 container did not become ready on 127.0.0.1:55432 within 30s"
    docker rm -f cth-verify >/dev/null 2>&1 || true
    exit 1
  fi
  docker exec cth-verify createdb -U postgres cth_backup_verify
  docker exec cth-verify createdb -U postgres cth_restore_check

  open_tunnel
  trap 'close_tunnel' ERR   # a failed backup leaves nothing open; a successful one keeps it for counts and restore
  # Refuse to back up while the app could still be writing.
  ssh root@cth 'systemctl stop classroom-economy; ! systemctl is-active --quiet classroom-economy' \
    || { echo "classroom-economy is still active: not backing up"; close_tunnel; exit 1; }
  echo "classroom-economy inactive"

  "$PY" "$TOOL" backup --reason manual 2>&1 | sed -E "$REDACT"
  trap - ERR
  latest manifest.json
  ;;
counts)
  use_drive
  # Live counts must be read with the application still stopped, or they drift from the point.
  M=$(latest manifest.json); [ -n "$M" ] || { echo "no point in $CTH_BACKUP_STATE_DIR (set CTH_BACKUP_STATE_DIR to the backup's directory)"; exit 1; }
  open_tunnel
  python3 - "$M" <<'EOF' | psql -X -q -At -F' ' "$CTH_BACKUP_SOURCE_URL" > /tmp/cth_live_counts.$$
import json, sys
tables = sorted(json.load(open(sys.argv[1]))["table_counts"])
print(" UNION ALL ".join(f"SELECT '{t}', count(*) FROM public.\"{t}\"" for t in tables) + ";")
EOF
  python3 - "$M" /tmp/cth_live_counts.$$ <<'EOF'
import json, sys
m = json.load(open(sys.argv[1]))
live = {t: int(n) for t, n in (line.split() for line in open(sys.argv[2]) if line.strip())}
bad = {t: (n, live.get(t)) for t, n in m["table_counts"].items() if live.get(t) != n}
print(m["stem"], "revision", m["alembic_revision"], "sha256", m["artifact_sha256"])
print(f"{len(m['table_counts'])} tables, {sum(m['table_counts'].values())} rows;",
      "manifest == live" if not bad else f"MISMATCH {bad}")
sys.exit(1 if bad else 0)
EOF
  rm -f /tmp/cth_live_counts.$$
  # Reached only on a real "manifest == live" pass: `set -e` aborts above on any mismatch or error,
  # so `evidence` can trust this receipt without re-deriving the comparison itself.
  touch "$CTH_BACKUP_STATE_DIR/counts.ok"
  ;;
restore)
  ID=~/cth-backup/identity.txt
  # Last step: the tunnel is closed and any identity deleted however this exits, including the guards below.
  trap 'if [ -f "$ID" ]; then { rm -P "$ID" 2>/dev/null || rm -f "$ID"; }; echo "identity deleted"; fi; close_tunnel' EXIT
  [ -f "$ID" ] || { echo "missing $ID"; exit 1; }
  use_drive
  # recipients.txt may hold several keys (the owner's and a YubiKey, SOP-DB-005 D6); this identity must be one.
  grep -qxF "$(age-keygen -y "$ID")" "$CTH_BACKUP_AGE_RECIPIENTS_FILE" \
    || { echo "identity is not one of the keys in recipients.txt"; exit 1; }
  P=$(latest dump.age); [ -n "$P" ] || { echo "no point in $CTH_BACKUP_STATE_DIR (set CTH_BACKUP_STATE_DIR to the backup's directory)"; exit 1; }
  open_tunnel   # --live-url reaches production through it for the no-resurrection check
  "$PY" "$TOOL" restore \
    --artifact "$P" --manifest "${P%.dump.age}.manifest.json" --identity "$ID" \
    --target-url 'postgresql://postgres:verify@127.0.0.1:55432/cth_restore_check' \
    --live-url "$CTH_BACKUP_SOURCE_URL" 2>&1 | sed -E "$REDACT"
  docker stop cth-verify
  # Reached only after the restore + no-resurrection checks both passed (pipefail plus `set -e` abort
  # the script above on either failing); `evidence` requires this receipt rather than trusting that a
  # manifest alone means restore was ever actually run.
  touch "$CTH_BACKUP_STATE_DIR/restore.ok"
  # The boundary is the point just restored, not the newest name in the folder: `latest` picks by mtime.
  S=$(basename "$P" | sed -E 's#^cth-db-([0-9]{8}T[0-9]{6}Z)-.*#\1#')
  [[ "$S" =~ ^[0-9]{8}T[0-9]{6}Z$ ]] || { echo "cannot read the stamp of $P; older points kept"; exit 1; }
  drop_older_prerelease "$S"
  ;;
evidence)
  # Signs and uploads the one artifact infra/release-gate/guarded-deploy.sh will accept: proof that
  # THIS run's backup, counts and restore all passed, for THIS exact revision, recently. Run after
  # `restore` reports PASS and before tagging/dispatching (SOP-DEP-002 §VII.A step 7a). Needs
  # ~/cth-backup/evidence_signing_key, a key that never leaves this Mac and is never uploaded anywhere
  # except its already-public counterpart in the droplet's allowed_signers file — see
  # infra/release-gate/README.md.
  REVISION="${2:-}"
  [[ "$REVISION" =~ ^[0-9a-fA-F]{40}$ ]] || { echo "usage: $0 evidence <40-character revision SHA>"; exit 2; }
  use_drive
  M=$(latest manifest.json); [ -n "$M" ] || { echo "no point in $CTH_BACKUP_STATE_DIR (run backup first)"; exit 1; }
  # A manifest existing only means `backup` once produced a point in this state dir — it says nothing
  # about whether `counts` or `restore` were ever run against it, let alone passed. Require both
  # receipts, which only `counts` and `restore` themselves create, and only on a real pass.
  [ -f "$CTH_BACKUP_STATE_DIR/counts.ok" ] || { echo "no counts.ok in $CTH_BACKUP_STATE_DIR; run counts first"; exit 1; }
  [ -f "$CTH_BACKUP_STATE_DIR/restore.ok" ] || { echo "no restore.ok in $CTH_BACKUP_STATE_DIR; run restore first"; exit 1; }
  KEY=~/cth-backup/evidence_signing_key
  [ -f "$KEY" ] || { echo "missing $KEY (infra/release-gate/README.md step 1)"; exit 1; }
  E="$CTH_BACKUP_STATE_DIR/evidence.json"
  # taken_at is the manifest's own backup timestamp, not "now": evidence must attest to how old the
  # verified point actually is, not how recently someone ran this command against an old one.
  python3 - "$M" "$REVISION" > "$E" <<'EOF'
import json, sys
manifest = json.load(open(sys.argv[1]))
print(json.dumps({
    "revision": sys.argv[2].lower(),
    "manifest_sha256": manifest["artifact_sha256"],
    "taken_at": manifest["taken_at"],
}))
EOF
  rm -f "$E.sig"
  ssh-keygen -Y sign -f "$KEY" -n cth-release "$E" >/dev/null
  ssh root@cth 'mkdir -p /root/release-gate/evidence && chmod 700 /root/release-gate /root/release-gate/evidence'
  # Uploaded as two separate files; a run interrupted between them leaves either a signature with no
  # matching data or data with a stale signature — guarded-deploy.sh's verify step rejects either and
  # fails closed, so there is no unsafe partial state to guard against here.
  scp -q "$E.sig" root@cth:/root/release-gate/evidence/latest.json.sig
  scp -q "$E" root@cth:/root/release-gate/evidence/latest.json
  echo "evidence uploaded for revision $REVISION: $(cat "$E")"
  ;;
close-tunnel)
  close_tunnel
  ;;
*) echo "usage: $0 backup|counts|restore|evidence|close-tunnel"; exit 2 ;;
esac
