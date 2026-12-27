"""`infra/db-backup/cth_backup_scheduled.py` runs the backup tool only when it is safe to, and keeps one copy.

SOP-DB-005: the operator's computer (macOS or Linux) runs the runner nightly (`backup`) and hourly
(`check`). It must do nothing while the backup drive is absent or the application is stopped for a release,
and, owner ruling 2026-12-26, no point may be written to this computer: the scheduled point is the backup, and a
pre-release point sits beside it on the drive only until the next scheduled one.

The runner is loaded in-process with production, docker and the backup tool replaced, in a throwaway HOME.
Nothing reaches a network or a database.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
RUNNER = REPO / "infra" / "db-backup" / "cth_backup_scheduled.py"


@pytest.fixture
def env(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("cth_backup_scheduled", RUNNER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    root = tmp_path / "cth-backup"
    (root / "scheduled").mkdir(parents=True)
    (root / "scheduled" / "source_url").write_text("postgresql://u:p@127.0.0.1:55435/db\n")
    drive = tmp_path / "drive"
    drive.mkdir()
    monkeypatch.setattr(mod, "ROOT", root)
    monkeypatch.setattr(mod, "BASE", root / "scheduled")
    monkeypatch.setattr(mod, "IDENTITY", root / "identity.txt")
    monkeypatch.setattr(mod, "NIGHTLY_HOUR", -1)  # the suite may run at 03:xx
    monkeypatch.setenv("CTH_BACKUP_DRIVE", str(drive))

    calls = []
    state = {"mounted": True, "active": True, "tool_rc": 0}
    monkeypatch.setattr(mod, "drive_mounted", lambda path: state["mounted"])
    monkeypatch.setattr(mod, "app_active", lambda cfg: state["active"])
    monkeypatch.setattr(mod, "notify", lambda msg: calls.append(("notify", msg)))
    monkeypatch.setattr(mod, "keep_awake", contextlib.nullcontext)

    @contextlib.contextmanager
    def tunnel(cfg):
        calls.append(("tunnel", "open"))
        yield
        calls.append(("tunnel", "closed"))

    @contextlib.contextmanager
    def container(cfg, databases):
        calls.append(("container", "up"))
        yield "postgresql://postgres:verify@127.0.0.1:1"
        calls.append(("container", "removed"))

    def run_tool(args, env):
        calls.append(("tool", args, env["CTH_BACKUP_REMOTE"], env["CTH_BACKUP_KEEP_REMOTE"], env["CTH_BACKUP_KEEP_LOCAL"],
                      env["CTH_BACKUP_POINTS_DIR"]))
        return state["tool_rc"]

    monkeypatch.setattr(mod, "tunnel", tunnel)
    monkeypatch.setattr(mod, "verify_container", container)
    monkeypatch.setattr(mod, "run_tool", run_tool)
    remote = drive / "cth-db-backups" / "production"
    return {"mod": mod, "calls": calls, "state": state, "root": root, "drive": drive, "remote": remote,
            "points": drive / "cth-db-backups"}


def kinds(env):
    return [c[0] for c in env["calls"]]


def point(folder, stamp, *, verified_prerelease=False):
    points = folder / "points" if folder.name.startswith("prerelease-") else folder
    points.mkdir(parents=True, exist_ok=True)
    for ext in ("dump.age", "manifest.json"):
        (points / f"cth-db-{stamp}-manual.{ext}").write_text("x")
    if verified_prerelease:
        (folder / "restore.ok").touch()
        (folder / "state.json").write_text(json.dumps({"newest_point": {
            "stem": f"cth-db-{stamp}-manual", "taken_at": stamp, "identities": {"seats": [7]}, "off_host": False}}))


def test_backup_runs_the_tool_against_the_drive_keeping_one_point(env):
    assert env["mod"].main(["backup"]) == 0
    tool = [c for c in env["calls"] if c[0] == "tool"][0]
    assert tool[1:] == (["backup"], str(env["remote"]), "1", "1", str(env["drive"] / "cth-db-backups" / "incoming"))
    assert env["calls"][-2:] == [("container", "removed"), ("tunnel", "closed")]
    assert "notify" not in kinds(env)


def test_absent_drive_means_no_run_and_only_the_nightly_says_so(env):
    env["state"]["mounted"] = False
    assert env["mod"].main(["check"]) == 0
    assert env["calls"] == []
    assert env["mod"].main(["backup"]) == 0
    assert kinds(env) == ["notify"]
    assert not env["remote"].exists()


def test_stopped_application_means_no_backup(env):
    env["state"]["active"] = False
    assert env["mod"].main(["backup"]) == 0
    assert "tool" not in kinds(env) and "container" not in kinds(env)
    assert env["calls"][-1] == ("tunnel", "closed")


@pytest.mark.parametrize("cmd", ["drill", "status"])
def test_a_drill_or_status_that_could_not_run_fails(env, cmd):
    """Review on #1873: a skipped drill passed, so the schedule could be enabled with no drill done."""
    point(env["remote"], "20261126T031500Z")
    (env["root"] / "identity.txt").write_text("AGE-SECRET-KEY-FAKE\n")
    env["state"]["active"] = False
    assert env["mod"].main([cmd]) == 1
    assert "tool" not in kinds(env)


def test_the_nightly_hour_takes_no_check(env, monkeypatch):
    """Owner ruling 2026-11-25: 03:15 takes the backup, not a check."""
    monkeypatch.setattr(env["mod"], "NIGHTLY_HOUR", 3)
    monkeypatch.setattr(env["mod"].time, "localtime", lambda *a: env["mod"].time.struct_time((2026, 11, 26, 3, 15, 0, 3, 330, 0)))
    assert env["mod"].main(["check"]) == 0
    assert env["calls"] == []
    assert env["mod"].main(["backup"]) == 0
    assert "tool" in kinds(env)


def test_a_drill_without_the_drive_fails(env):
    """Review on #1873: a drill with the drive absent passed without restoring anything."""
    (env["root"] / "identity.txt").write_text("AGE-SECRET-KEY-FAKE\n")
    env["state"]["mounted"] = False
    assert env["mod"].main(["drill"]) == 1


def test_a_run_that_fails_before_the_tool_makes_status_degraded(env, monkeypatch):
    """Review on #1873: a tunnel or container failure left state.json healthy, so status read CURRENT."""
    @contextlib.contextmanager
    def broken(cfg):
        raise RuntimeError("tunnel to production did not come up")
        yield

    monkeypatch.setattr(env["mod"], "tunnel", broken)
    assert env["mod"].main(["backup"]) == 1
    saved = json.loads((env["root"] / "scheduled" / "state" / "state.json").read_text())
    assert "did not come up" in saved["last_error"]["error"]


def test_tool_failure_fails_the_run_notifies_and_cleans_up(env):
    env["state"]["tool_rc"] = 1
    assert env["mod"].main(["check"]) == 1
    assert ("container", "removed") in env["calls"] and ("tunnel", "closed") in env["calls"]
    assert "notify" in kinds(env)


def test_a_failed_run_deletes_nothing(env):
    point(env["remote"], "20261126T031500Z")
    older = env["points"] / "prerelease-2026-11-25"
    point(older, "20261125T200141Z", verified_prerelease=True)
    env["state"]["tool_rc"] = 1
    env["mod"].main(["backup"])
    assert older.exists()


def test_drill_refuses_without_the_identity(env):
    point(env["remote"], "20261126T031500Z")
    assert env["mod"].main(["drill"]) == 1
    assert "tool" not in kinds(env)


def test_drill_restores_the_newest_point_and_deletes_the_identity(env):
    point(env["remote"], "20261125T031500Z")
    point(env["remote"], "20261126T031500Z")
    (env["root"] / "identity.txt").write_text("AGE-SECRET-KEY-FAKE\n")
    assert env["mod"].main(["drill"]) == 0
    args = [c for c in env["calls"] if c[0] == "tool"][0][1]
    assert args[0] == "restore" and args[2].endswith("cth-db-20261126T031500Z-manual.dump.age")
    assert not (env["root"] / "identity.txt").exists()


def test_another_run_holding_the_lock_means_this_check_exits(env):
    with env["mod"].run_lock(0):
        assert env["mod"].main(["check"]) == env["mod"].EX_TEMPFAIL
    assert env["calls"] == []


# --------------------------------------------------------------------------- one copy


def test_a_verified_point_on_the_drive_deletes_older_prerelease_points(env):
    point(env["remote"], "20261126T031500Z")
    older, newer, abandoned = (env["points"] / f"prerelease-{n}" for n in ("2026-11-25", "2026-11-27", "x"))
    point(older, "20261125T200141Z", verified_prerelease=True)
    point(newer, "20261127T200000Z")
    abandoned.mkdir()
    assert env["mod"].main(["check"]) == 0
    assert not older.exists() and not abandoned.exists()
    assert newer.exists()


def test_a_release_never_deletes_the_scheduled_point(env):
    """Owner ruling 2026-12-26: the nightly is the main backup; a pre-release point only covers its release."""
    point(env["remote"], "20261125T031500Z")
    release = env["points"] / "prerelease-2026-11-25"
    point(release, "20261125T200141Z", verified_prerelease=True)
    assert env["mod"].main(["check"]) == 0
    assert len(list(env["remote"].iterdir())) == 2
    assert release.exists()
    point(env["remote"], "20261126T031500Z")  # the next nightly
    assert env["mod"].main(["backup"]) == 0
    assert not release.exists()


def test_the_destruction_check_also_watches_the_prerelease_points_identities(env):
    """Review on #1873: an identity created after the scheduled point and destroyed after the pre-release point
    must still be noticed. Those only in the scheduled point stay watched too."""
    state = env["root"] / "scheduled" / "state"
    state.mkdir()
    (state / "state.json").write_text(json.dumps({"newest_point": {"stem": "old", "off_host": True,
                                                                   "identities": {"seats": [3]}}, "points": ["old"]}))
    point(env["remote"], "20261125T031500Z")
    point(env["points"] / "prerelease-2026-11-25", "20261125T200141Z", verified_prerelease=True)
    assert env["mod"].main(["check"]) == 0
    saved = json.loads((state / "state.json").read_text())
    assert saved["newest_point"] == {"stem": "old", "off_host": True, "identities": {"seats": [3, 7]}}


@pytest.mark.parametrize("cmd", ["check", "status", "backup"])
def test_prerelease_identities_are_watched_by_the_same_run(env, monkeypatch, cmd):
    """Review on #2040: merged after the tool ran, a destruction was missed for a run and status said CURRENT."""
    state = env["root"] / "scheduled" / "state"
    state.mkdir()
    (state / "state.json").write_text(json.dumps({"newest_point": {"identities": {"seats": [3]}}}))
    point(env["remote"], "20261125T031500Z")
    point(env["points"] / "prerelease-2026-11-25", "20261125T200141Z", verified_prerelease=True)
    seen = []
    monkeypatch.setattr(env["mod"], "run_tool", lambda args, _env: seen.append(
        json.loads((state / "state.json").read_text())["newest_point"]["identities"]) or 0)
    assert env["mod"].main([cmd]) == 0
    assert seen == [{"seats": [3, 7]}]


@pytest.mark.parametrize("name", [".", "production", "incoming"])
def test_a_link_off_the_drive_is_refused(env, tmp_path, name):
    """Review on #2040: a mounted drive does not prove that its folders are on it."""
    computer = tmp_path / "computer"
    computer.mkdir()
    link = env["points"] / name
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(computer)
    assert env["mod"].main(["backup"]) == 1
    assert "tool" not in kinds(env)
    assert list(computer.iterdir()) == []


def test_older_points_go_even_from_a_folder_with_a_newer_one(env):
    """Review on #1873: a folder holding a newer point kept its older ones."""
    point(env["remote"], "20261126T031500Z")
    folder = env["points"] / "prerelease-2026-11-27"
    point(folder, "20261125T200000Z")
    point(folder, "20261127T200000Z")
    assert env["mod"].main(["check"]) == 0
    assert sorted(f.name for f in (folder / "points").iterdir()) == [
        "cth-db-20261127T200000Z-manual.dump.age", "cth-db-20261127T200000Z-manual.manifest.json"]


def test_a_prerelease_run_in_progress_is_never_deleted(env):
    """Review on #1873: a scheduled run could delete the folder a pre-release dump was writing into."""
    point(env["remote"], "20261126T031500Z")
    running = env["points"] / "prerelease-2026-11-27"
    running.mkdir(parents=True)
    import fcntl
    with open(running / "run.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert env["mod"].main(["check"]) == 0
        assert running.exists()


def test_an_unverified_prerelease_point_deletes_nothing_on_the_drive(env):
    point(env["remote"], "20261125T031500Z")
    point(env["points"] / "prerelease-2026-11-25", "20261125T200141Z")  # no restore.ok
    assert env["mod"].main(["check"]) == 0
    assert list(env["remote"].iterdir()) != []


def test_the_working_copy_is_on_the_drive_and_does_not_outlive_the_run(env, monkeypatch):
    def run_tool(args, tool_env):
        point(Path(tool_env["CTH_BACKUP_POINTS_DIR"]), "20261126T031500Z")
        point(env["remote"], "20261126T031500Z")
        return 0

    monkeypatch.setattr(env["mod"], "run_tool", run_tool)
    assert env["mod"].main(["backup"]) == 0
    assert list((env["points"] / "incoming").iterdir()) == []
    assert len(list(env["remote"].iterdir())) == 2
    assert not [f for f in env["root"].rglob("*") if f.name.startswith("cth-db-")]


def test_points_an_earlier_version_left_on_this_computer_are_deleted(env):
    """Review on #2040: after the move to the drive nothing cleaned up the old folders on the computer."""
    old, newer = env["root"] / "prerelease-2026-11-25", env["root"] / "prerelease-2026-11-27"
    point(old, "20261125T200141Z", verified_prerelease=True)
    point(newer, "20261127T200000Z", verified_prerelease=True)
    leftover = env["root"] / "scheduled" / "state" / "points"
    point(leftover, "20261125T031500Z")
    point(env["remote"], "20261126T031500Z")
    assert env["mod"].main(["check"]) == 0
    assert not old.exists() and newer.exists()
    assert list(leftover.iterdir()) == []


def test_the_audit_copies_manifests_only_where_points_may_be_written(tmp_path, monkeypatch):
    """Review on #2040: the audit copied each manifest into the state directory on the computer."""
    spec = importlib.util.spec_from_file_location("cth_db_backup_audit", RUNNER.with_name("cth_db_backup.py"))
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    points = tmp_path / "drive"
    points.mkdir()
    cfg = tool.Config({"CTH_BACKUP_STATE_DIR": str(tmp_path / "computer"), "CTH_BACKUP_POINTS_DIR": str(points),
                       "CTH_BACKUP_REMOTE": "remote"})
    stem, copied = "cth-db-20261126T031500Z-scheduled", []

    def rclone(cfg, verb, src, dst):
        copied.append(Path(dst))
        Path(dst).write_text(json.dumps({"artifact_sha256": "abc"}))

    monkeypatch.setattr(tool, "remote_names", lambda cfg: [f"{stem}.dump.age", f"{stem}.manifest.json"])
    monkeypatch.setattr(tool, "remote_sha256", lambda cfg, name: "abc")
    monkeypatch.setattr(tool, "rclone", rclone)
    tool.audit_remote(cfg)
    assert copied and all(points in p.parents for p in copied)


def test_usage():
    import subprocess, sys
    proc = subprocess.run([sys.executable, str(RUNNER), "bogus"], capture_output=True, text=True)
    assert proc.returncode == 2 and "usage" in proc.stdout


def _load():
    spec = importlib.util.spec_from_file_location("cth_backup_scheduled_real", RUNNER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_a_folder_at_the_mount_point_is_not_the_drive(tmp_path):
    mod = _load()
    assert mod.drive_mounted("/")
    assert not mod.drive_mounted(tmp_path)


def test_a_tunnel_that_never_listens_fails_the_run(tmp_path, monkeypatch):
    mod = _load()
    stub = tmp_path / "ssh"
    stub.write_text("#!/bin/sh\nexit 255\n")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    with pytest.raises(RuntimeError, match="did not come up"):
        with mod.tunnel({"tunnel_port": 1, "ssh_host": "nowhere"}):
            pass


def test_a_port_already_in_use_is_never_taken_for_production(tmp_path, monkeypatch):
    """Review on #1873: with another listener on the port the run went ahead after ssh had failed."""
    import socket
    mod = _load()
    stub = tmp_path / "ssh"
    stub.write_text("#!/bin/sh\nexit 255\n")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        with pytest.raises(RuntimeError, match="already in use"):
            with mod.tunnel({"tunnel_port": other.getsockname()[1], "ssh_host": "nowhere"}):
                pass


@pytest.fixture
def colima(tmp_path, monkeypatch):
    """Colima running, with this computer's connection to it lost until it is restarted."""
    mod = _load()
    real_run = subprocess.run
    for name, body in {"sudo": 'exec "$@"', "docker": '[ "$1" = ps ] && exit "$PS_RC"; exit 0'}.items():
        (tmp_path / name).write_text(f"#!/bin/sh\n{body}\n")
        (tmp_path / name).chmod(0o755)
    vm = {"connected": False, "ports": True, "run_rc": 0, "listing": (0, "LISTED\n"), "commands": []}

    def run(args, **kwargs):
        vm["commands"].append(args[:2])
        rc, stdout = 0, ""
        if args[:2] == ["colima", "ssh"]:
            if vm["listing"] == "timeout":
                raise subprocess.TimeoutExpired(args, 60)
            if isinstance(vm["listing"], int):  # run the real command; `docker ps` prints nothing and exits with this
                done = real_run(args[3:], capture_output=True, text=True,
                                env={"PATH": f"{tmp_path}:/usr/bin:/bin", "PS_RC": str(vm["listing"])})
                rc, stdout = done.returncode, done.stdout
            else:
                rc, stdout = vm["listing"]
        elif args[:2] == ["colima", "restart"]:
            vm["connected"] = vm["ports"] = True
        elif args[0] == "docker":
            rc = 0 if vm["connected"] else 1
            if args[1] == "run" and vm["connected"]:
                rc = vm["run_rc"]
        elif args[0] == "pg_isready":
            rc = 0 if vm["ports"] else 2
        if rc and kwargs.get("check"):
            raise subprocess.CalledProcessError(rc, args)
        return subprocess.CompletedProcess(args, rc, stdout, "")

    monkeypatch.setattr(mod.subprocess, "run", run)
    monkeypatch.setattr(mod.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(mod.time, "sleep", lambda seconds: None)
    vm["start"] = lambda: mod.verify_container({"verify_port": 1}, ["db"]).__enter__()
    vm["restarts"] = lambda: vm["commands"].count(["colima", "restart"])
    return vm


@pytest.mark.parametrize("lost", ["docker", "port"])
def test_a_lost_connection_restarts_an_idle_colima_once(colima, lost):
    if lost == "port":  # Docker answers but the container's port is not forwarded (2026-12-26)
        colima.update(connected=True, ports=False)
    assert colima["start"]().startswith("postgresql://")
    assert colima["restarts"]() == 1


@pytest.mark.parametrize("listing", [
    (1, ""), (255, ""), (0, ""), (0, "\n"), (1, "LISTED\n"), (0, "LISTED\ntruncated"), (0, "abc123\n"), "timeout",
], ids=repr)
def test_containers_that_could_not_be_listed_are_not_zero_containers(colima, listing):
    """Owner ruling 2026-12-27: failing to list the running containers never permits a restart."""
    colima["listing"] = listing
    with pytest.raises(RuntimeError, match="could not be listed"):
        colima["start"]()
    assert colima["restarts"]() == 0


def test_the_listing_command_itself_tells_a_failure_from_none(colima):
    """Review on #2040: `;` in place of `&&` would print the marker after a failed `docker ps`."""
    colima["listing"] = 1
    with pytest.raises(RuntimeError, match="could not be listed"):
        colima["start"]()
    assert colima["restarts"]() == 0
    colima["listing"] = 0
    colima["start"]()
    assert colima["restarts"]() == 1


def test_a_running_container_stops_the_restart(colima):
    colima["listing"] = (0, "abc123\ndef456\nLISTED\n")
    with pytest.raises(RuntimeError, match="2 container"):
        colima["start"]()
    assert colima["restarts"]() == 0


def test_a_container_docker_refuses_is_not_a_lost_connection(colima):
    colima.update(connected=True, run_rc=125)
    with pytest.raises(subprocess.CalledProcessError):
        colima["start"]()
    assert colima["restarts"]() == 0
