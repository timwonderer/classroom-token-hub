#!/usr/bin/env python3
"""Scheduled encrypted backups from the operator's computer to an encrypted external drive.

    cth_backup_scheduled.py backup   # nightly point
    cth_backup_scheduled.py check    # hourly at :15: replacement baseline after a protected destruction
    cth_backup_scheduled.py status   # health: CURRENT / STALE / DEGRADED (exit 0 / 1 / 2)
    cth_backup_scheduled.py drill    # restore drill: newest point on the drive, decrypted with the identity in
                                     # ~/cth-backup/identity.txt (deleted on exit), restored and checked

Runs ``cth_db_backup.py`` (same directory), writing only to the drive, on macOS or Linux. The scheduler
is the platform's own: launchd (``macos/``) or systemd user units (``linux/``). Governed by SOP-DB-005;
install steps in ``README.md``. Uses its own tunnel port, verify container and state directory, so it never
touches what ``prerelease.sh`` owns.

Needs: Python 3.9+, ``ssh``, ``docker`` (any engine), ``pg_isready``/``pg_dump``/``pg_restore`` of the server's
major (14), ``age``, ``rclone``. Settings come from the environment, then ``~/cth-backup/scheduled/env``
(``KEY=VALUE`` lines), then the defaults below.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

HOME = Path.home()
ROOT = HOME / "cth-backup"
BASE = ROOT / "scheduled"
IDENTITY = ROOT / "identity.txt"
TOOL = Path(__file__).resolve().with_name("cth_db_backup.py")
CONTAINER = "cth-sched-verify"
REDACT = re.compile(r"postgresql://\S*@")
STAMP = re.compile(r"^cth-db-(\d{8}T\d{6}Z)-\w+\.manifest\.json$")
POINT_FILE = re.compile(r"^cth-db-(\d{8}T\d{6}Z)-")
LOCK_WAIT = {"backup": 1800, "drill": 600}  # a check finding the lock taken just exits; the next is an hour away
EX_TEMPFAIL = 75
NIGHTLY_HOUR = 3  # the backup's hour in macos/ and linux/; owner ruling 2026-11-25: that hour takes a backup, no check

DEFAULT_DRIVE = {"darwin": "/Volumes/CTH-DR"}.get(sys.platform, f"/media/{os.environ.get('USER', '')}/CTH-DR")


def settings(env=os.environ):
    file_values = {}
    with contextlib.suppress(FileNotFoundError):
        for line in (BASE / "env").read_text().splitlines():
            key, sep, value = line.strip().partition("=")
            if sep and not key.startswith("#"):
                file_values[key.strip()] = value.strip()

    def get(key, default):
        return env.get(key) or file_values.get(key) or default

    return {
        "drive": Path(get("CTH_BACKUP_DRIVE", DEFAULT_DRIVE)),
        "ssh_host": get("CTH_BACKUP_SSH_HOST", "root@cth"),
        "service": get("CTH_BACKUP_APP_SERVICE", "classroom-economy"),
        "tunnel_port": int(get("CTH_BACKUP_TUNNEL_PORT", "55435")),  # prerelease.sh: 55433 tunnel, 55432 verify
        "verify_port": int(get("CTH_BACKUP_VERIFY_PORT", "55436")),
        "pg_bin": get("CTH_BACKUP_PG_BIN", ""),
    }


def log(cmd, msg):
    print(f"{dt.datetime.now(dt.timezone.utc):%Y-%m-%dT%H:%M:%SZ} cth-backup-scheduled {cmd}: {msg}", flush=True)


def notify(msg):
    """Best effort: a desktop notification where the platform has one. The log and exit code are the record."""
    with contextlib.suppress(Exception):
        if sys.platform == "darwin":
            subprocess.run(["osascript", "-e", f'display notification "{msg}" with title "CTH database backup"'],
                           capture_output=True, timeout=10)
        elif shutil.which("notify-send"):
            subprocess.run(["notify-send", "CTH database backup", msg], capture_output=True, timeout=10)


@contextlib.contextmanager
def keep_awake():
    """Hold off system sleep for the run: after a scheduled wake the system sleeps again within minutes."""
    if sys.platform == "darwin":
        cmd = ["caffeinate", "-i", "-w", str(os.getpid())]
    elif shutil.which("systemd-inhibit"):
        cmd = ["systemd-inhibit", "--what=sleep", "--why=CTH database backup", "sleep", "86400"]
    else:
        cmd = None
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) if cmd and shutil.which(cmd[0]) else None
    try:
        yield
    finally:
        if proc:
            proc.terminate()


@contextlib.contextmanager
def run_lock(wait):
    BASE.mkdir(parents=True, exist_ok=True)
    with open(BASE / "wrapper.lock", "w") as fh:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise SystemExit(EX_TEMPFAIL)
                time.sleep(5)
        yield


def drive_mounted(path):
    # A folder left at the mount point while the drive is away is the system disk, not the drive.
    return os.path.ismount(path)


# --------------------------------------------------------------------------- points on the drive (SOP-DB-005 §VIII)


def off_drive(cfg, *paths):
    """The first path that a symlink takes off the drive, or None."""
    drive = Path(os.path.realpath(cfg["drive"]))
    return next((p for p in paths if drive not in Path(os.path.realpath(p)).parents), None)


def points_root(cfg):
    """The drive's backup folder. No point is ever written to this computer, so an absent drive refuses."""
    if not drive_mounted(cfg["drive"]):
        raise SystemExit(f"the backup drive {cfg['drive']} is not attached and unlocked; no backup is kept on this computer")
    return cfg["drive"] / "cth-db-backups"


def prerelease_dir(cfg, chosen):
    """prerelease.sh's state directory, refused unless its points land on the drive where the cleanup looks for them."""
    root = points_root(cfg)
    folder = Path(chosen) if chosen else root / f"prerelease-{dt.datetime.now(dt.timezone.utc):%Y-%m-%d}"
    # Directly in root: the cleanup reads a deeper one's parent as an abandoned run and deletes it.
    if folder.parent != root or not folder.name.startswith("prerelease-"):
        raise SystemExit(f"CTH_BACKUP_STATE_DIR must be a prerelease-* folder in {root}")
    if bad := off_drive(cfg, folder, folder / "points"):
        raise SystemExit(f"{bad} leads off the backup drive; no backup is kept on this computer")
    return folder


def newest_stamp(folder):
    """Newest verified point's UTC stamp in a folder of points ("" when none). A manifest marks a verified point."""
    with contextlib.suppress(FileNotFoundError, NotADirectoryError):
        return max((m.group(1) for n in os.listdir(folder) if (m := STAMP.match(n))), default="")
    return ""


def prerelease_folders(root):
    return sorted(p for p in root.glob("prerelease-*") if p.is_dir())


def drop_older_prerelease(root, stamp, out):
    """Delete every pre-release point older than stamp; a folder left with no point goes too."""
    for folder in prerelease_folders(root):
        # A pre-release run in progress holds its folder's run.lock (cth_db_backup.py) and may have no point yet.
        with open(folder / "run.lock", "a") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                out(f"kept {folder}: a pre-release run holds it")
                continue
            if newest_stamp(folder / "points") < stamp:  # "" (an abandoned run) sorts first
                shutil.rmtree(folder)
                out(f"deleted older point folder {folder}")
                continue
            for name in os.listdir(folder / "points"):
                if (m := POINT_FILE.match(name)) and m.group(1) < stamp:
                    (folder / "points" / name).unlink()
                    out(f"deleted older point {name}")


def save_state(state_dir, change):
    """Edit cth_db_backup.py's state.json the way it writes it."""
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / "state.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    change(state)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True))
    os.replace(tmp, path)


def watch_identities(folder, state_dir):
    """Add a pre-release point's identities to those the destruction check compares with production.

    One created after the scheduled point and destroyed after the release is then still noticed, and the
    baseline that follows deletes both points.
    """
    extra = json.loads((folder / "state.json").read_text())["newest_point"]["identities"]

    def change(state):
        if state.get("newest_point"):
            ids = state["newest_point"]["identities"]
            state["newest_point"]["identities"] = {
                k: sorted({*ids.get(k, []), *extra.get(k, [])}) for k in {*ids, *extra}}

    save_state(state_dir, change)


def watch_prerelease_points(root, state_dir):
    """Before the tool runs, so that this run's destruction check or status already covers them."""
    drive = newest_stamp(root / "production")
    for folder in prerelease_folders(root) + prerelease_folders(ROOT):
        if (folder / "restore.ok").exists() and newest_stamp(folder / "points") > drive:
            watch_identities(folder, state_dir)


def tidy_points(root, state_dir, out):
    """Owner ruling 2026-12-26: the scheduled point is the backup; a pre-release point only covers its release.

    The newest scheduled point deletes every older pre-release point. A newer pre-release point stays beside it
    until the next scheduled one, and never deletes it.
    """
    drive = newest_stamp(root / "production")
    if drive:
        drop_older_prerelease(root, drive, out)
        drop_older_prerelease(ROOT, drive, out)  # left on this computer by versions before 2026-12-26
    for working in (root / "incoming", state_dir / "points"):  # the second: this computer, before 2026-12-26
        for leftover in working.glob("cth-db-*"):
            leftover.unlink()


# --------------------------------------------------------------------------- production and the verify database


@contextlib.contextmanager
def tunnel(cfg):
    """`ssh -L` to production for the length of the run. BatchMode: a key needing a prompt fails, never hangs."""
    # Something else on the port would be connected to as production with the stored credentials.
    if port_open(cfg["tunnel_port"]):
        raise RuntimeError(f"port {cfg['tunnel_port']} is already in use; the tunnel was not opened")
    proc = subprocess.Popen(["ssh", "-N", "-o", "BatchMode=yes", "-o", "ExitOnForwardFailure=yes",
                             "-L", f"{cfg['tunnel_port']}:127.0.0.1:5432", cfg["ssh_host"]])
    try:
        deadline = time.monotonic() + 30
        while not port_open(cfg["tunnel_port"]):
            if proc.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("tunnel to production did not come up")
            time.sleep(0.5)
        if proc.poll() is not None:
            raise RuntimeError("tunnel to production did not come up")
        yield
    finally:
        proc.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=10)


def port_open(port):
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def app_active(cfg):
    return subprocess.run(["ssh", "-o", "BatchMode=yes", cfg["ssh_host"],
                           f"systemctl is-active --quiet {cfg['service']}"]).returncode == 0


def docker_answers():
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


def restart_idle_colima():
    """Restart Colima, only once a completed listing proves that nothing else is running in it.

    Colima can keep running after this computer's connection to it is lost, and only a restart brings that back.
    The listing is made inside the virtual machine because Docker cannot be reached from here. A listing that fails
    or is cut short is not an empty one, so it must exit 0 and end with the marker (owner ruling 2026-12-27).
    """
    listing = (f"sudo docker rm -f {CONTAINER} >/dev/null 2>&1; "  # this job's own container, thrown away anyway
               "sudo docker ps --quiet && echo LISTED")
    try:
        done = subprocess.run(["colima", "ssh", "--", "sh", "-c", listing], capture_output=True, text=True, timeout=60)
        lines = done.stdout.split()
        listed = done.returncode == 0 and lines[-1:] == ["LISTED"]
    except subprocess.TimeoutExpired:
        listed = False
    if not listed:
        raise RuntimeError("lost the connection to Colima; not restarted: its running containers could not be listed")
    if len(lines) > 1:
        raise RuntimeError(f"lost the connection to Colima; not restarted: {len(lines) - 1} container(s) running in it")
    log("colima", "connection lost and no container running; restarting")
    subprocess.run(["colima", "restart"], check=True, capture_output=True, timeout=300)


def start_container(cfg):
    subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)
    subprocess.run(["docker", "run", "--rm", "-d", "--name", CONTAINER, "-e", "POSTGRES_PASSWORD=verify",
                    "-p", f"127.0.0.1:{cfg['verify_port']}:5432", "--tmpfs", "/var/lib/postgresql/data",
                    "postgres:14"], check=True, capture_output=True)
    ready = ["pg_isready", "-h", "127.0.0.1", "-p", str(cfg["verify_port"]), "-U", "postgres"]
    for _ in range(30):
        if subprocess.run(ready, capture_output=True).returncode == 0:
            return
        time.sleep(1)
    raise RuntimeError("verify container did not become ready")


@contextlib.contextmanager
def verify_container(cfg, databases):
    """A throwaway PostgreSQL 14 with its data on tmpfs: removing it erases the plaintext it held."""
    colima = shutil.which("colima")
    if colima and not docker_answers():
        subprocess.run(["colima", "start"], capture_output=True)  # shortcut: leaves colima running afterwards
    try:
        try:
            start_container(cfg)
        except (subprocess.CalledProcessError, RuntimeError) as exc:
            # Docker refusing the container while it answers is not a lost connection; a restart would not help.
            if not colima or (isinstance(exc, subprocess.CalledProcessError) and docker_answers()):
                raise
            restart_idle_colima()
            start_container(cfg)
        for name in databases:
            subprocess.run(["docker", "exec", CONTAINER, "createdb", "-U", "postgres", name], check=True)
        yield f"postgresql://postgres:verify@127.0.0.1:{cfg['verify_port']}"
    finally:
        subprocess.run(["docker", "rm", "-f", CONTAINER], capture_output=True)


def run_tool(args, env):
    proc = subprocess.Popen([sys.executable, str(TOOL), *args], env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    for line in proc.stdout:
        sys.stdout.write(REDACT.sub("postgresql://[redacted]@", line))
    return proc.wait()


# --------------------------------------------------------------------------- main


def run(cmd, cfg):
    def out(msg):
        log(cmd, msg)

    if cmd == "check" and time.localtime().tm_hour == NIGHTLY_HOUR:
        out("the nightly backup runs this hour; nothing done")
        return 0
    root = cfg["drive"] / "cth-db-backups"
    remote = root / "production"
    state_dir = BASE / "state"
    if not drive_mounted(cfg["drive"]):
        out(f"{cfg['drive']} is not mounted; nothing done")
        if cmd == "backup":  # a check every hour saying so would be noise
            notify("Nightly backup skipped: the backup drive is not attached and unlocked.")
        return 0 if cmd in ("backup", "check") else 1
    if bad := off_drive(cfg, remote, root / "incoming"):
        raise RuntimeError(f"{bad} leads off the backup drive; no backup is kept on this computer")
    remote.mkdir(parents=True, exist_ok=True)
    (root / "incoming").mkdir(exist_ok=True)  # a check that finishes an earlier run lists it

    env = dict(os.environ)
    path = [cfg["pg_bin"]] if cfg["pg_bin"] else []
    env["PATH"] = os.pathsep.join(path + ["/opt/homebrew/bin", "/usr/local/bin", env.get("PATH", "/usr/bin:/bin")])
    colima_sock = HOME / ".colima" / "default" / "docker.sock"
    if "DOCKER_HOST" not in env and colima_sock.exists():
        env["DOCKER_HOST"] = f"unix://{colima_sock}"
    os.environ.update(PATH=env["PATH"], **({"DOCKER_HOST": env["DOCKER_HOST"]} if "DOCKER_HOST" in env else {}))
    env.update(
        CTH_BACKUP_STATE_DIR=str(state_dir),
        CTH_BACKUP_POINTS_DIR=str(root / "incoming"),  # the working copy is on the drive too, never on this computer
        CTH_BACKUP_REMOTE=str(remote),
        # Owner ruling 2026-11-25 (SOP-DB-005 §VIII): one scheduled point; tidy_points() removes the working copy after.
        CTH_BACKUP_KEEP_REMOTE="1",
        CTH_BACKUP_KEEP_LOCAL="1",
        CTH_BACKUP_AGE_RECIPIENTS_FILE=str(ROOT / "recipients.txt"),
    )

    with tunnel(cfg):
        # A stopped application means a release (prerelease.sh stops it; the release restarts it after migrating)
        # or an outage. A backup then could hold locks a migration needs (plan §8 F10), so do nothing.
        if not app_active(cfg):
            out(f"{cfg['service']} is not active (release or outage in progress); nothing done")
            if cmd == "backup":
                notify("Nightly backup skipped: the application is stopped.")
            # Skipping is success only for the scheduled runs; a drill or status that did not run must not pass.
            return 0 if cmd in ("backup", "check") else 1
        env["CTH_BACKUP_SOURCE_URL"] = (BASE / "source_url").read_text().strip()

        watch_prerelease_points(root, state_dir)
        if cmd == "status":
            return run_tool(["status"], env)

        if cmd == "drill":
            if not IDENTITY.exists():
                out(f"missing {IDENTITY}")
                return 1
            points = sorted(remote.glob("cth-db-*.dump.age"))
            if not points:
                out("no point on the drive")
                return 1
            artifact = points[-1]
            with verify_container(cfg, ["cth_backup_verify", "cth_restore_check"]) as pg:
                env["CTH_BACKUP_VERIFY_URL"] = f"{pg}/cth_backup_verify"
                return run_tool(["restore", "--artifact", str(artifact),
                                 "--manifest", str(artifact).removesuffix(".dump.age") + ".manifest.json",
                                 "--identity", str(IDENTITY), "--target-url", f"{pg}/cth_restore_check",
                                 "--live-url", env["CTH_BACKUP_SOURCE_URL"]], env)

        with verify_container(cfg, ["cth_backup_verify"]) as pg:
            env["CTH_BACKUP_VERIFY_URL"] = f"{pg}/cth_backup_verify"
            out("start")
            rc = run_tool([cmd], env)
    if rc == 0:
        tidy_points(root, state_dir, out)
        out("done")
    return rc


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0] not in ("backup", "check", "status", "drill"):
        print(f"usage: {Path(sys.argv[0]).name} backup|check|status|drill")
        return 2
    cmd = argv[0]
    cfg = settings()
    rc = 1
    try:
        with run_lock(LOCK_WAIT.get(cmd, 0)), keep_awake():
            rc = run(cmd, cfg)
    except SystemExit as exc:
        if exc.code == EX_TEMPFAIL:
            log(cmd, "another run holds the lock; nothing done")
            return EX_TEMPFAIL
        raise
    except Exception as exc:  # recorded and notified; the exit code tells the scheduler
        error = REDACT.sub("postgresql://[redacted]@", str(exc))
        log(cmd, f"error: {error}")
        if cmd in ("backup", "check"):  # a run that failed before the tool started still makes status DEGRADED
            with contextlib.suppress(Exception):
                save_state(BASE / "state", lambda state: state.update(last_error={
                    "at": dt.datetime.now(dt.timezone.utc).isoformat(), "error": error[:2000]}))
        rc = 1
    finally:
        if cmd == "drill" and IDENTITY.exists():
            IDENTITY.unlink()
            log(cmd, "identity deleted")
    if rc != 0 and cmd != "status":
        log(cmd, f"failed (exit {rc})")
        notify(f"{cmd} failed (exit {rc}). See the backup log.")
    return rc


if __name__ == "__main__":
    sys.exit(main())
