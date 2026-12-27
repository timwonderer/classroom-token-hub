"""`infra/db-backup/prerelease.sh` closes the SSH tunnel to production that it opens.

v2.3.0 release, 2026-10-22: `backup` started `ssh -f -N -L 55433:…` and nothing ever closed it. The v2.2.4
tunnel was still listening six days later, a standing port forward to the production database on the operator's
Mac, and it made the v2.3.0 backup refuse to start. All three steps need the tunnel, so it now lives behind a
control socket: `backup` keeps it on success and closes it on failure, `counts` and `restore` reuse or reopen it,
`restore` (the last step) closes it on exit, and `close-tunnel` closes an abandoned run's.

The real script runs here against stub `ssh`, `docker`, `lsof`, `sleep`, `pg_dump`, `age-keygen` and backup tool,
in a throwaway HOME. Nothing reaches a network or a database.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "infra" / "db-backup" / "prerelease.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash unavailable")

SSH_STUB = r"""#!/bin/bash
echo "$*" >> "$STUB_LOG"
args="$*"
sock=""; prev=""
for a in "$@"; do [ "$prev" = "-S" ] && sock="$a"; prev="$a"; done
case "$args" in
  *"-O check"*) [ -f "$STUB_STATE/tunnel" ] && exit 0 || exit 255 ;;
  *"-O exit"*)  rm -f "$STUB_STATE/tunnel"; exit 0 ;;
  # Like OpenSSH: if the ControlPath is taken, the forward still starts, but with no master (an orphan).
  *" -M "*)     if python3 -c "import socket,sys; socket.socket(socket.AF_UNIX).bind(sys.argv[1])" "$sock" 2>/dev/null
                then touch "$STUB_STATE/tunnel"; else touch "$STUB_STATE/orphan"; fi; exit 0 ;;
  *"systemctl stop"*) exit "${FAKE_APP_STAYS_ACTIVE:-0}" ;;
esac
exit 0
"""


@pytest.fixture
def env():
    # A short root: a control socket path must stay under the 104-byte UNIX socket limit on macOS.
    root = Path(tempfile.mkdtemp(prefix="cthpr", dir="/tmp"))
    home, stubs, state = root / "h", root / "bin", root / "s"
    for d in (home / "cth-backup", home / "cth-backup-venv" / "bin", stubs, state):
        d.mkdir(parents=True)
    (home / "cth-backup" / "source_url").write_text("postgresql://u:p@127.0.0.1:55433/db\n")
    (home / "cth-backup" / "recipients.txt").write_text("age1fake\n")

    def stub(name, body):
        path = stubs / name
        path.write_text(body if body.startswith("#!") else "#!/bin/bash\n" + body + "\n")
        path.chmod(0o755)

    stub("ssh", SSH_STUB)
    stub("docker", "exit 0")
    stub("sleep", "exit 0")
    stub("pg_dump", "echo 'pg_dump (PostgreSQL) 14.0'")
    # `docker` is a no-op stub that never actually starts a server, so the readiness poll must be told
    # the (fake) container is up immediately; exit "${FAKE_PG_NOT_READY:-0}" lets a test simulate the
    # container never becoming ready within the bound.
    stub("pg_isready", 'exit "${FAKE_PG_NOT_READY:-0}"')
    stub("lsof", 'exit "${FAKE_PORT_BUSY:-1}"')
    stub("age-keygen", 'echo "${FAKE_RECIPIENT:-age1fake}"')
    tool = home / "cth-backup-venv" / "bin" / "python"
    # FAKE_TOOL_FAILS must fail only the actual backup invocation (`$TOOL backup --reason manual`), not
    # the `--version` / `-c import psycopg2` prerequisite checks prerelease.sh now runs first — otherwise
    # a test using it to simulate the backup tool failing never gets past the prerequisite check at all.
    tool.write_text(
        '#!/bin/bash\n'
        '[[ "$*" == *cth_backup_scheduled* ]] || echo "tool $* points=${CTH_BACKUP_POINTS_DIR:-unset}"\n'
        'case "$*" in\n'
        f'  *cth_backup_scheduled*) exec {sys.executable} "$@" ;;  # the real point cleanup\n'
        '  *"backup --reason manual"*) exit "${FAKE_TOOL_FAILS:-0}" ;;\n'
        '  *) exit 0 ;;\n'
        'esac\n'
    )
    tool.chmod(0o755)

    drive = root / "d"
    drive.mkdir()
    # The script asks the real runner whether the drive is mounted; a temporary folder never is.
    (stubs / "sitecustomize.py").write_text(
        "import os\nreal = os.path.ismount\n"
        "os.path.ismount = lambda p: 'FAKE_NO_DRIVE' not in os.environ if str(p) == os.environ.get('CTH_BACKUP_DRIVE') else real(p)\n")

    base = {
        "HOME": str(home),
        "CTH_BACKUP_DRIVE": str(drive),
        "PYTHONPATH": str(stubs),
        "PATH": f"{stubs}:/usr/bin:/bin:/usr/sbin:/sbin",
        "STUB_LOG": str(state / "calls.log"),
        "STUB_STATE": str(state),
        # prerelease.sh prepends a hardcoded Homebrew postgresql@14 bin dir to PATH. On a machine where
        # that package is actually installed, its real pg_isready would resolve ahead of the stub above
        # and fail every poll (nothing is listening on 127.0.0.1:55432 in these tests), breaking the
        # success-path tests on such a host. Override it to the stub directory so the stub always wins
        # regardless of what is installed on the host running the tests.
        "CTH_BACKUP_PG_BIN": str(stubs),
    }
    yield {"root": root, "home": home, "state": state, "base": base, "points": drive / "cth-db-backups"}
    shutil.rmtree(root, ignore_errors=True)


def run(env, *args, **extra):
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        env={**env["base"], **{k: str(v) for k, v in extra.items()}},
        capture_output=True, text=True, timeout=60,
    )


def tunnel_open(env):
    """A forward to production is listening, with or without a master that can close it."""
    return (env["state"] / "tunnel").exists() or (env["state"] / "orphan").exists()


def ssh_calls(env):
    log = env["state"] / "calls.log"
    return log.read_text().splitlines() if log.exists() else []


def opened_with_control_socket(env):
    return any(" -M " in f" {c} " and "-S" in c and "-L 55433:127.0.0.1:5432" in c for c in ssh_calls(env))


def test_backup_keeps_the_tunnel_open_for_counts_and_restore(env):
    result = run(env, "backup")
    assert result.returncode == 0, result.stdout + result.stderr
    assert opened_with_control_socket(env)
    assert tunnel_open(env)


def test_backup_closes_the_tunnel_when_the_app_will_not_stop(env):
    result = run(env, "backup", FAKE_APP_STAYS_ACTIVE=1)
    assert result.returncode != 0
    assert "still active" in result.stdout
    assert not tunnel_open(env)
    assert any("-O exit" in c for c in ssh_calls(env))


def test_backup_closes_the_tunnel_when_the_backup_tool_fails(env):
    result = run(env, "backup", FAKE_TOOL_FAILS=1)
    assert result.returncode != 0
    # The tunnel must actually have been opened (i.e. the prerequisite checks and app-stop passed, and
    # the failure is the backup tool invocation itself), then closed by the ERR trap.
    assert opened_with_control_socket(env)
    assert not tunnel_open(env)
    assert any("-O exit" in c for c in ssh_calls(env))


def test_restore_closes_the_tunnel_and_deletes_the_identity(env):
    assert run(env, "backup").returncode == 0 and tunnel_open(env)
    identity = env["home"] / "cth-backup" / "identity.txt"
    identity.write_text("AGE-SECRET-KEY-FAKE\n")

    result = run(env, "restore", CTH_BACKUP_STATE_DIR=env["points"] / "prerelease-empty")
    # No point in that state dir: restore exits early, which must still close the tunnel and delete the identity.
    assert result.returncode != 0
    assert not tunnel_open(env)
    assert not identity.exists()


def test_restore_closes_the_tunnel_after_a_successful_restore(env):
    state_dir = env["points"] / "prerelease-run"
    (state_dir / "points").mkdir(parents=True)
    assert run(env, "backup", CTH_BACKUP_STATE_DIR=state_dir).returncode == 0
    (state_dir / "points" / "cth-db-20261126T200000Z-manual.dump.age").write_text("x")
    identity = env["home"] / "cth-backup" / "identity.txt"
    identity.write_text("AGE-SECRET-KEY-FAKE\n")

    result = run(env, "restore", CTH_BACKUP_STATE_DIR=state_dir)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "restore --artifact" in result.stdout
    assert "tunnel closed" in result.stdout
    assert not tunnel_open(env)
    assert not identity.exists()


def test_close_tunnel_closes_an_abandoned_run(env):
    assert run(env, "backup").returncode == 0 and tunnel_open(env)
    result = run(env, "close-tunnel")
    assert result.returncode == 0
    assert not tunnel_open(env)


def test_backup_refuses_a_port_held_by_something_it_does_not_own(env):
    result = run(env, "backup", FAKE_PORT_BUSY=0)
    assert result.returncode != 0
    assert "does not own" in result.stdout
    assert not opened_with_control_socket(env)


def test_a_stale_control_socket_is_replaced_not_reused(env):
    # Review on #1632: a socket left by a reboot has no master behind it; starting a master on that path makes
    # ssh continue without one, leaving a tunnel nothing can close.
    import socket
    sock = env["home"] / "cth-backup" / "tunnel.sock"
    socket.socket(socket.AF_UNIX).bind(str(sock))   # a dead socket: no master, so `-O check` fails
    result = run(env, "backup")
    assert result.returncode == 0, result.stdout + result.stderr
    assert opened_with_control_socket(env) and tunnel_open(env)
    assert run(env, "close-tunnel").returncode == 0 and not tunnel_open(env)


def test_backup_fails_closed_when_cth_verify_never_becomes_ready(env):
    # Issue #1819: a fixed `sleep 5` either wasted time or lost the race against postgres:14's real
    # init time. The bounded pg_isready poll must fail closed, before the tunnel opens or the app stops,
    # rather than proceed to createdb/backup against a server that was never confirmed ready.
    result = run(env, "backup", FAKE_PG_NOT_READY=1)
    assert result.returncode != 0
    assert "did not become ready" in result.stdout
    assert not tunnel_open(env)
    assert not any("systemctl stop" in c for c in ssh_calls(env))


def test_backup_aborts_before_stopping_the_app_when_the_backup_venv_python_is_missing(env):
    # Issue #1819: prerelease.sh stopped the gated app before discovering the backup venv's python was
    # gone (removed Homebrew Python it had been built against). The check must run, and fail, before
    # anything touches production.
    (env["home"] / "cth-backup-venv" / "bin" / "python").unlink()
    result = run(env, "backup")
    assert result.returncode != 0
    assert "not found or not executable" in result.stdout
    assert not any("systemctl stop" in c for c in ssh_calls(env))
    assert not tunnel_open(env)


def test_backup_aborts_before_stopping_the_app_when_the_backup_venv_python_cannot_import_psycopg2(env):
    tool = env["home"] / "cth-backup-venv" / "bin" / "python"
    tool.write_text('#!/bin/bash\ncase "$*" in\n  *"-c import psycopg2"*) exit 1 ;;\nesac\necho "tool $*"\n')
    tool.chmod(0o755)
    result = run(env, "backup")
    assert result.returncode != 0
    assert "cannot import psycopg2" in result.stdout
    assert not any("systemctl stop" in c for c in ssh_calls(env))
    assert not tunnel_open(env)


def test_restore_without_an_identity_still_closes_the_tunnel(env):
    # Review on #1632: the identity guard exited before the cleanup trap existed.
    assert run(env, "backup").returncode == 0 and tunnel_open(env)
    result = run(env, "restore")
    assert result.returncode != 0
    assert "missing" in result.stdout
    assert not tunnel_open(env)


def _point(folder, stamp):
    (folder / "points").mkdir(parents=True, exist_ok=True)
    for ext in ("dump.age", "manifest.json"):
        (folder / "points" / f"cth-db-{stamp}-manual.{ext}").write_text("x")


def test_a_passing_restore_deletes_every_older_prerelease_point(env):
    """Owner ruling 2026-11-25 (SOP-DB-005 §VIII): a verified point invalidates every older one."""
    backups = env["home"] / "cth-backup"
    current, older, newer, empty = (env["points"] / f"prerelease-{n}" for n in ("2026-11-26", "2026-11-20", "2026-11-27", "x"))
    _point(older, "20261120T200000Z")
    _point(newer, "20261127T200000Z")
    empty.mkdir(parents=True)
    (env["points"] / "prerelease-v2.2.1.sh").write_text("# a script, not a point\n")
    assert run(env, "backup", CTH_BACKUP_STATE_DIR=current).returncode == 0
    _point(current, "20261126T200000Z")
    (backups / "identity.txt").write_text("AGE-SECRET-KEY-FAKE\n")

    result = run(env, "restore", CTH_BACKUP_STATE_DIR=current)

    assert result.returncode == 0, result.stdout + result.stderr
    assert current.exists() and newer.exists()
    assert not older.exists() and not empty.exists()
    assert (env["points"] / "prerelease-v2.2.1.sh").exists()


def test_a_passing_restore_deletes_an_older_point_in_its_own_folder(env):
    """Review on #1873: two releases on one UTC day share a folder, and the tool keeps two points in it."""
    backups = env["home"] / "cth-backup"
    current = env["points"] / "prerelease-2026-11-26"
    assert run(env, "backup", CTH_BACKUP_STATE_DIR=current).returncode == 0
    _point(current, "20261126T090000Z")
    _point(current, "20261126T200000Z")
    (backups / "identity.txt").write_text("AGE-SECRET-KEY-FAKE\n")

    result = run(env, "restore", CTH_BACKUP_STATE_DIR=current)

    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(f.name for f in (current / "points").iterdir()) == [
        "cth-db-20261126T200000Z-manual.dump.age", "cth-db-20261126T200000Z-manual.manifest.json"]


def test_a_passing_restore_deletes_older_points_beside_a_newer_one(env):
    """Review on #1873: another folder holding a newer point kept its older ones."""
    backups = env["home"] / "cth-backup"
    current, other = env["points"] / "prerelease-2026-11-26", env["points"] / "prerelease-2026-11-27"
    _point(other, "20261125T200000Z")
    _point(other, "20261127T200000Z")
    assert run(env, "backup", CTH_BACKUP_STATE_DIR=current).returncode == 0
    _point(current, "20261126T200000Z")
    (backups / "identity.txt").write_text("AGE-SECRET-KEY-FAKE\n")

    assert run(env, "restore", CTH_BACKUP_STATE_DIR=current).returncode == 0
    assert sorted(f.name for f in (other / "points").iterdir()) == [
        "cth-db-20261127T200000Z-manual.dump.age", "cth-db-20261127T200000Z-manual.manifest.json"]


def test_the_point_restored_is_the_boundary_not_the_newest_name(env):
    """Review on #1873: `latest` picks by mtime, so the newest name may not be the point that passed."""
    import os
    backups = env["home"] / "cth-backup"
    current = env["points"] / "prerelease-2026-11-26"
    assert run(env, "backup", CTH_BACKUP_STATE_DIR=current).returncode == 0
    _point(current, "20261126T090000Z")
    _point(current, "20261126T200000Z")
    for f in (current / "points").glob("cth-db-20261126T200000Z-*"):
        os.utime(f, (1, 1))  # older mtime: `latest` restores the 09:00 point
    (backups / "identity.txt").write_text("AGE-SECRET-KEY-FAKE\n")

    assert run(env, "restore", CTH_BACKUP_STATE_DIR=current).returncode == 0
    assert len(list((current / "points").iterdir())) == 4


def test_a_passing_restore_never_deletes_a_folder_whose_run_is_in_progress(env):
    """Review on #1873: the older folder's run.lock is held by a pre-release run still writing into it."""
    import fcntl
    backups = env["home"] / "cth-backup"
    current, running = env["points"] / "prerelease-2026-11-26", env["points"] / "prerelease-2026-11-20"
    running.mkdir(parents=True)
    assert run(env, "backup", CTH_BACKUP_STATE_DIR=current).returncode == 0
    _point(current, "20261126T200000Z")
    (backups / "identity.txt").write_text("AGE-SECRET-KEY-FAKE\n")
    with open(running / "run.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert run(env, "restore", CTH_BACKUP_STATE_DIR=current).returncode == 0
    assert running.exists()


def test_a_failed_restore_deletes_no_older_point(env):
    backups = env["home"] / "cth-backup"
    current, older = env["points"] / "prerelease-2026-11-26", env["points"] / "prerelease-2026-11-20"
    _point(older, "20261120T200000Z")
    _point(current, "20261126T200000Z")

    result = run(env, "restore", CTH_BACKUP_STATE_DIR=current)  # no identity: refuses before restoring

    assert result.returncode != 0
    assert older.exists()


def test_restore_accepts_an_identity_that_is_one_of_several_recipients(env):
    """recipients.txt holds several recipients: the owner's key and a YubiKey (SOP-DB-005 D6)."""
    backups = env["home"] / "cth-backup"
    (backups / "recipients.txt").write_text("age1yubikey1one\nage1fake\nage1yubikey1two\n")
    current = env["points"] / "prerelease-2026-11-26"
    _point(current, "20261126T200000Z")
    (backups / "identity.txt").write_text("AGE-SECRET-KEY-FAKE\n")

    assert run(env, "restore", CTH_BACKUP_STATE_DIR=current).returncode == 0


def test_restore_refuses_an_identity_that_is_no_recipient(env):
    backups = env["home"] / "cth-backup"
    current = env["points"] / "prerelease-2026-11-26"
    _point(current, "20261126T200000Z")
    (backups / "identity.txt").write_text("AGE-SECRET-KEY-FAKE\n")

    result = run(env, "restore", CTH_BACKUP_STATE_DIR=current, FAKE_RECIPIENT="age1someoneelse")

    assert result.returncode != 0
    assert "not one of the keys" in result.stdout


def test_no_drive_means_no_backup_and_production_is_never_touched(env):
    """Owner ruling 2026-12-26: points go to the drive only, never to this computer."""
    result = run(env, "backup", FAKE_NO_DRIVE=1)
    assert result.returncode != 0
    assert "not attached" in result.stderr
    assert ssh_calls(env) == []


def test_a_folder_on_this_computer_is_refused(env):
    for folder in (env["home"] / "cth-backup" / "prerelease-2026-12-26",
                   f"{env['points']}/prerelease-x/../../../h/cth-backup"):
        result = run(env, "backup", CTH_BACKUP_STATE_DIR=folder)
        assert result.returncode != 0 and "CTH_BACKUP_STATE_DIR must" in result.stderr
    assert ssh_calls(env) == []


def test_a_nested_state_directory_is_refused(env):
    """Review on #2040: the cleanup would delete its parent, and with it the point just restored."""
    result = run(env, "backup", CTH_BACKUP_STATE_DIR=env["points"] / "prerelease-x" / "run")
    assert result.returncode == 1
    assert "must be a prerelease-* folder in" in result.stdout + result.stderr
    assert ssh_calls(env) == []


@pytest.mark.parametrize("link", ["prerelease-x", "prerelease-x/points"])
def test_a_link_off_the_drive_is_refused(env, link):
    """Review on #2040: the folder's name was checked, not where it leads."""
    path = env["points"] / link
    path.parent.mkdir(parents=True)
    path.symlink_to(env["home"])
    result = run(env, "backup", CTH_BACKUP_STATE_DIR=env["points"] / "prerelease-x")
    assert result.returncode == 1
    assert "leads off the backup drive" in result.stdout + result.stderr
    assert ssh_calls(env) == []


def test_an_exported_points_dir_cannot_move_the_point_off_the_drive(env):
    """Review on #2040: the tool prefers CTH_BACKUP_POINTS_DIR to the checked CTH_BACKUP_STATE_DIR."""
    result = run(env, "backup", CTH_BACKUP_POINTS_DIR=env["home"] / "cth-backup" / "points")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "backup --reason manual points=unset" in result.stdout


def test_restore_without_the_drive_still_deletes_the_identity(env):
    identity = env["home"] / "cth-backup" / "identity.txt"
    identity.write_text("AGE-SECRET-KEY-FAKE\n")
    assert run(env, "restore", FAKE_NO_DRIVE=1).returncode != 0
    assert not identity.exists()
