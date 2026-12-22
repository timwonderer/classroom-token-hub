"""Drift check: SPEC-OPS-008 B8 and B10 at preflight, and the release postflight (B1-B5, B8, B10), governing text f2.

Every test drives infra/release-gate/drift_check.py against a fake host (tests/helpers/drift_check_host.py): real
files and a real git checkout, shimmed systemctl, ssh-keygen and getfacl. A failure must name its check, exit
non-zero and never print PASS for the run. Real systemd reporting is left to the staging rehearsal.
"""
import os
import re
import shutil
from pathlib import Path

import pytest

from tests.helpers.drift_check_host import CTHAPP_GID, CTHAPP_UID, SETUP_GID, DriftHost, Gr, Pw, dc

pytestmark = [
    pytest.mark.skipif(os.name != "posix", reason="POSIX host semantics"),
    pytest.mark.skipif(shutil.which("git") is None, reason="needs git"),
]

UNIT = "/usr/local/lib/systemd/system/classroom-economy.service"
DEPLOY = "/root/release-gate/guarded-deploy.sh"
FALLBACK_PY = "/root/cth-fallback/bin/cth_fallback.py"
FALLBACK_UNIT = "/usr/local/lib/systemd/system/cth-root-fallback.service"


@pytest.fixture
def host(tmp_path):
    return DriftHost(tmp_path)


def passes(host, phase):
    rc, out = host.run(phase, host.sha)
    assert rc == 0, out
    assert f"drift-check: {phase} PASS for {host.sha}" in out
    return out


def fails(host, phase, check, *, sha=None):
    rc, out = host.run(phase, sha or host.sha)
    assert rc == 1, out
    assert f"drift-check: {phase} FAIL {check}:" in out, out
    assert f"{phase} PASS for" not in out
    return out


# ---- preflight ------------------------------------------------------------------------------------------------

def test_preflight_passes_on_a_clean_host(host):
    out = passes(host, "preflight")
    assert "preflight B8 PASS" in out and "preflight B10 PASS" in out
    assert f"{host.sha} changes no hand-installed artifact" in out


def test_preflight_names_artifacts_the_candidate_changes(host):
    (host.checkout / "infra/release-gate/guarded-deploy.sh").write_text("changed in the next release\n")
    candidate = host.commit("next")
    host.git("checkout", "-q", host.sha)   # the deployed checkout is still at the previous release
    rc, out = host.run("preflight", candidate)
    assert rc == 0, out
    assert f"{candidate} changes {DEPLOY};" in out


def test_preflight_notes_a_candidate_that_is_not_fetched(host):
    rc, out = host.run("preflight", "a" * 40)
    assert rc == 0, out
    assert "is not in the checkout yet; its artifact changes were not checked" in out


@pytest.mark.parametrize("sha", ["", "abc", "g" * 40, "a" * 41])
def test_preflight_refuses_a_malformed_sha(host, sha):
    rc, out = host.run("preflight", sha)
    assert rc == 1 and "FAIL usage:" in out


# ---- B8 ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("prop,value", [
    ("DropInPaths", "/etc/systemd/system/classroom-economy.service.d/override.conf"),
    ("FragmentPath", "/etc/systemd/system/classroom-economy.service"),
    ("NeedDaemonReload", "yes"),
    ("LoadState", "masked"),
])
def test_b8_loaded_state_must_be_one_fragment_without_drop_ins(host, prop, value):
    host.state["units"][dc.SERVICE][prop] = value
    host.save()
    fails(host, "preflight", "B8")


@pytest.mark.parametrize("path", [
    "/etc/systemd/system/classroom-economy.service",            # a second copy, or a mask
    "/etc/systemd/system/classroom-economy.service.d",          # a drop-in not loaded yet
    "/run/systemd/system/classroom-economy.service.d",
    "/run/systemd/system.control/classroom-economy.service.d",  # `systemctl set-property`
    "/etc/systemd/system/service.d",                            # a drop-in for every service
])
def test_b8_unloaded_copies_and_drop_ins_on_disk_fail(host, path):
    host.path(path).parent.mkdir(parents=True, exist_ok=True)
    host.path(path).mkdir() if path.endswith(".d") else host.path(path).symlink_to("/dev/null")
    out = fails(host, "preflight", "B8")
    assert path in out


def test_b8_runs_before_any_artifact_check(host):
    host.state["units"][dc.SERVICE]["DropInPaths"] = "/etc/systemd/system/classroom-economy.service.d/x.conf"
    host.save()
    out = fails(host, "preflight", "B8")
    assert "B10" not in out


# ---- B10: the signed manifest ---------------------------------------------------------------------------------

def test_b10_a_changed_installed_artifact_fails(host):
    host.install(host.artifact(DEPLOY), "edited on the host\n")
    out = fails(host, "preflight", "B10")
    assert f"{DEPLOY} does not match the signed manifest" in out


def test_b10_a_changed_mode_fails(host):
    host.path(DEPLOY).chmod(0o755)
    out = fails(host, "preflight", "B10")
    assert "0755" in out


def test_b10_an_extended_acl_fails(host):
    host.state["acl"].append(str(host.path(UNIT)))
    host.save()
    out = fails(host, "preflight", "B10")
    assert f"{UNIT} has an extended ACL" in out


def test_b10_a_symlinked_artifact_fails(host):
    real = host.tmp / "elsewhere.sh"
    real.write_text(host.path(DEPLOY).read_text())
    host.path(DEPLOY).unlink()
    host.path(DEPLOY).symlink_to(real)
    fails(host, "preflight", "B10")


def test_b10_a_missing_required_artifact_fails(host):
    host.path(DEPLOY).unlink()
    out = fails(host, "preflight", "B10")
    assert f"{DEPLOY} is in the signed manifest but not installed" in out


def test_b10_an_unsigned_manifest_fails(host):
    Path(host.h.manifest + ".sig").unlink()
    fails(host, "preflight", "B10")


def test_b10_a_manifest_edited_after_signing_fails(host):
    data = Path(host.h.manifest).read_bytes()
    Path(host.h.manifest).write_bytes(data.replace(b"0700", b"0755", 1))
    out = fails(host, "preflight", "B10")
    assert "signature does not verify" in out


@pytest.mark.parametrize("key,namespace", [("someone-else", dc.NAMESPACE), ("artifact-approver-key-1", "cth-release"),
                                           ("artifact-approver-key-1", "cth-fallback")])
def test_b10_a_signature_by_another_key_or_namespace_fails(host, key, namespace):
    host.sign_manifest(key=key, namespace=namespace)
    out = fails(host, "preflight", "B10")
    assert "signature does not verify" in out


def test_b10_the_release_evidence_signer_cannot_approve_artifacts(host):
    host.write_signers(principal="cth-release-evidence", namespace="cth-release")
    host.sign_manifest(namespace="cth-release")
    fails(host, "preflight", "B10")


def test_b10_allowed_signers_must_be_root_only(host):
    Path(host.h.signers).chmod(0o640)
    out = fails(host, "preflight", "B10")
    assert "not root-only" in out


def test_b10_a_manifest_that_omits_a_required_artifact_fails(host):
    data = b"".join(ln for ln in host.manifest_bytes().splitlines(keepends=True) if DEPLOY.encode() not in ln)
    host.sign_manifest(data)
    out = fails(host, "preflight", "B10")
    assert f"does not list {DEPLOY}" in out


def test_b10_a_manifest_that_lists_an_unknown_path_fails(host):
    data = host.manifest_bytes() + b"artifact /root/release-gate/extra.sh infra/x root:root 0700 " + b"0" * 64 + b"\n"
    host.sign_manifest(data)
    out = fails(host, "preflight", "B10")
    assert "not a known artifact" in out


def test_b10_a_manifest_cannot_loosen_an_artifacts_mode(host):
    original = host.manifest_bytes()
    host.path(DEPLOY).chmod(0o755)
    data = original.replace(b"guarded-deploy.sh infra/release-gate/guarded-deploy.sh root:root 0700",
                                         b"guarded-deploy.sh infra/release-gate/guarded-deploy.sh root:root 0755")
    host.sign_manifest(data)
    out = fails(host, "preflight", "B10")
    assert "not the required one" in out


@pytest.mark.parametrize("line", [b"artifact /x", b"artifact " + UNIT.encode() + b" a b c d e", b"\xff"])
def test_b10_an_unparseable_manifest_fails(host, line):
    host.sign_manifest(host.manifest_bytes() + line + b"\n")
    fails(host, "preflight", "B10")


def test_b10_an_installed_fallback_artifact_must_be_listed(host):
    host.install(host.artifact(FALLBACK_PY))
    out = fails(host, "preflight", "B10")
    assert f"{FALLBACK_PY} is installed but not in the signed manifest" in out


def test_b10_installed_and_listed_fallback_artifacts_pass(host):
    host.install(host.artifact(FALLBACK_PY))
    host.install(host.artifact(FALLBACK_UNIT))
    host.sign_manifest()
    passes(host, "preflight")


def test_b10_a_listed_fallback_artifact_must_stay_installed(host):
    host.install(host.artifact(FALLBACK_PY))
    host.sign_manifest()
    host.path(FALLBACK_PY).unlink()
    out = fails(host, "preflight", "B10")
    assert f"{FALLBACK_PY} is in the signed manifest but not installed" in out


# ---- B10: the deployed release's repository copies ----------------------------------------------------------

def test_b10_an_artifact_the_deployed_release_changed_fails_until_installed(host):
    (host.checkout / "infra/production/classroom-economy.service").write_text("the unit, changed\n")
    deployed = host.commit("unit change")   # deployed without the artifact-update procedure
    out = fails(host, "preflight", "B10", sha=deployed)
    assert "artifact-update procedure" in out


def _update_unit_ahead_of_release(host):
    """VII.D.4 before the release: the owner installs the new unit from the merged SHA and signs a manifest at it.
    The deployed checkout is still at the previous release."""
    (host.checkout / "infra/production/classroom-economy.service").write_text("the unit, changed\n")
    new = host.commit("unit change")
    host.install(host.artifact(UNIT))
    host.git("checkout", "-q", host.sha)
    host.sign_manifest(host.manifest_bytes(new))
    return new


def test_b10_an_approved_transition_passes_preflight_for_exactly_that_revision(host):
    new = _update_unit_ahead_of_release(host)
    rc, out = host.run("preflight", new)
    assert rc == 0, out
    assert f"approved artifact transition to {new}: {UNIT}" in out


def test_b10_an_approved_transition_refuses_any_other_release(host):
    _update_unit_ahead_of_release(host)
    out = fails(host, "preflight", "B10", sha="b" * 40)
    assert "is not the manifest's approved revision" in out


def test_b10_an_approved_transition_passes_postflight_once_released(host):
    new = _update_unit_ahead_of_release(host)
    host.git("checkout", "-q", new)
    rc, out = host.run("postflight", new)
    assert rc == 0, out


def test_b10_an_artifact_new_in_the_release_passes_as_an_approved_transition(host):
    """The first release that carries drift_check.py: the deployed revision does not have the file yet."""
    path = host.checkout / "infra/release-gate/drift_check.py"
    path.unlink()
    old = host.commit("before the checker existed")
    path.write_text("reviewed copy of infra/release-gate/drift_check.py\n")
    new = host.commit("add the checker")
    host.git("checkout", "-q", old)
    host.sign_manifest(host.manifest_bytes(new))
    rc, out = host.run("preflight", new)
    assert rc == 0, out
    assert "/root/release-gate/drift_check.py" in out.split("approved artifact transition", 1)[1]
    out = fails(host, "preflight", "B10", sha="c" * 40)   # any other release is refused
    host.git("checkout", "-q", new)
    rc, out = host.run("postflight", new)
    assert rc == 0, out


def test_b10_an_artifact_missing_at_the_released_revision_fails_postflight(host):
    (host.checkout / "infra/release-gate/drift_check.py").unlink()
    gone = host.commit("checker removed")
    out = fails(host, "postflight", "B10", sha=gone)
    assert "is not in the checkout at" in out


def test_b10_an_unapproved_installed_change_is_not_a_transition(host):
    (host.checkout / "infra/production/classroom-economy.service").write_text("the unit, changed\n")
    new = host.commit("unit change")
    host.git("checkout", "-q", host.sha)
    host.install(host.artifact(UNIT), "the unit, changed\n")   # installed, but the manifest still names the old revision and old digest
    rc, out = host.run("preflight", new)
    assert rc == 1 and "does not match the signed manifest" in out


def test_b10_an_unreadable_checkout_fails_closed(host):
    shutil.rmtree(host.checkout / ".git")
    fails(host, "preflight", "B9")


# ---- B9: the checkout is trusted before git reads it as root -------------------------------------------------

@pytest.mark.parametrize("key,value", [
    ("core.sshCommand", "/tmp/x"), ("core.hooksPath", "/tmp"), ("core.fsmonitor", "/tmp/x"),
    ("extensions.partialClone", "origin"), ("remote.origin.promisor", "true"), ("include.path", "/tmp/c"),
    ("filter.lfs.smudge", "x"), ("url.ssh://evil/.insteadOf", "https://"), ("credential.helper", "x"),
])
def test_b9_a_checkout_config_that_runs_or_fetches_refuses(host, key, value):
    host.git("config", key, value)
    out = fails(host, "preflight", "B9")
    assert "git config sets" in out
    assert value not in out


def test_b9_a_group_writable_git_entry_refuses(host):
    (host.checkout / ".git/config").chmod(0o664)
    out = fails(host, "preflight", "B9")
    assert ".git/config" in out


def test_b9_a_symlink_in_git_refuses(host):
    (host.checkout / ".git/hooks/pre-commit").symlink_to("/tmp/x")
    fails(host, "preflight", "B9")


def test_b9_runs_before_any_other_git_call(host, monkeypatch):
    host.git("config", "core.sshCommand", "/tmp/x")
    calls = []
    real = dc.run
    monkeypatch.setattr(dc, "run", lambda h, name, *a, **k: (calls.append((name, a[:1])), real(h, name, *a, **k))[1])
    fails(host, "postflight", "B9")
    assert [c for c in calls if c[0] == "git"] == [("git", ("config",))]


def test_b9_git_reads_cannot_reach_a_transport():
    assert "protocol.allow=never" in Path(dc.__file__).read_text()
    assert dc.SUBPROCESS_ENV["GIT_NO_LAZY_FETCH"] == "1"


# ---- postflight ----------------------------------------------------------------------------------------------

def test_postflight_passes_on_a_clean_host(host):
    out = passes(host, "postflight")
    assert "postflight B4 PASS (2 processes)" in out


def test_postflight_refuses_a_checkout_at_another_revision(host):
    (host.checkout / "README").write_text("x\n")
    host.commit("later")
    out = fails(host, "postflight", "release")
    assert "not " + host.sha in out


@pytest.mark.parametrize("prop,value,check", [
    ("User", "root", "B3"), ("Group", "root", "B3"), ("SupplementaryGroups", "cth-student-setup sudo", "B3"),
    ("NoNewPrivileges", "no", "B3"), ("ProtectSystem", "full", "B3"), ("ProtectHome", "read-only", "B3"),
    ("PrivateTmp", "no", "B3"), ("PrivateDevices", "no", "B3"), ("PrivateIPC", "no", "B3"), ("UMask", "0022", "B3"),
    ("LimitCORE", "infinity", "B3"), ("CapabilityBoundingSet", "cap_net_bind_service", "B3"),
    ("StateDirectory", "", "B5"), ("StateDirectory", "classroom-economy other", "B5"), ("StateDirectoryMode", "0755", "B5"),
    ("ReadWritePaths", "/opt/classroom-economy", "B5"),
    ("ActiveState", "failed", "B3"),
])
def test_postflight_effective_properties(host, prop, value, check):
    host.state["units"][dc.SERVICE][prop] = value
    host.save()
    fails(host, "postflight", check)


def test_postflight_a_property_systemd_does_not_report_fails(host):
    del host.state["units"][dc.SERVICE]["PrivateIPC"]
    host.save()
    fails(host, "postflight", "B3")


@pytest.mark.parametrize("change", [
    {"uid": 0}, {"gid": 0}, {"groups": (SETUP_GID, 27)}, {"groups": ()}, {"caps": "0000000000000400"}, {"nnp": "0"},
])
def test_postflight_b4_every_process(host, change):
    host.add_process(103, **change)
    out = fails(host, "postflight", "B4")
    assert "process 103" in out


def test_postflight_b4_a_mixed_uid_fails(host):
    host.add_process(104, text=f"Uid:\t{CTHAPP_UID}\t0\t{CTHAPP_UID}\t{CTHAPP_UID}\n")
    fails(host, "postflight", "B4")


def test_postflight_b4_primary_group_listed_is_allowed(host):
    host.add_process(105, groups=(CTHAPP_GID, SETUP_GID))
    passes(host, "postflight")


def test_postflight_b4_unparseable_status_fails(host):
    host.add_process(106, text="Name:\tgunicorn\n")
    out = fails(host, "postflight", "B4")
    assert "does not parse" in out


def test_postflight_b4_a_process_that_exited_is_skipped(host):
    host.processes[107] = True
    (host.path(host.h.cgroup) / "cgroup.procs").write_text("101\n102\n107\n")
    passes(host, "postflight")


def test_postflight_b4_processes_in_child_cgroups_are_checked(host):
    child = host.path(host.h.cgroup) / "sub"
    child.mkdir()
    (child / "cgroup.procs").write_text("108\n")
    host.add_process(108, uid=0)
    (host.path(host.h.cgroup) / "cgroup.procs").write_text("101\n102\n")
    fails(host, "postflight", "B4")


def test_postflight_b4_an_empty_cgroup_fails(host):
    (host.path(host.h.cgroup) / "cgroup.procs").write_text("")
    out = fails(host, "postflight", "B4")
    assert "no process found" in out


@pytest.mark.parametrize("passwd,groups", [
    (Pw("cthapp", CTHAPP_UID, CTHAPP_GID, "/bin/bash"), None),
    (Pw("cthapp", 1001, CTHAPP_GID, "/usr/sbin/nologin"), None),
    (None, {"sudo": Gr("sudo", 27, ["cthapp"])}),
    (None, {"postgres": Gr("postgres", 120, ["cthapp"])}),
    (None, {"adm": Gr("adm", CTHAPP_GID, [])}),
])
def test_postflight_b1_account(host, passwd, groups):
    if passwd:
        host.passwd["cthapp"] = passwd
    if groups:
        host.groups.update(groups)
    fails(host, "postflight", "B1")


def test_postflight_runs_b8_and_b10_too(host):
    host.install(host.artifact(DEPLOY), "edited on the host\n")
    fails(host, "postflight", "B10")


# ---- fail closed ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("tool", ["systemctl", "ssh-keygen", "getfacl", "git"])
def test_a_missing_tool_fails_closed(host, tool):
    host.h.tools[tool] = str(host.tmp / "nowhere" / tool)
    rc, out = host.run("postflight", host.sha)
    assert rc == 1 and "postflight PASS" not in out


def test_unknown_commands_fail(host):
    assert host.run("check")[0] == 1
    assert host.run("preflight")[0] == 1
    assert host.run()[0] == 1


# ---- manifest and off-host verification --------------------------------------------------------------------

def test_manifest_writes_a_new_unsigned_manifest(host):
    rc, out = host.run("manifest", host.sha)
    assert rc == 0, out
    new = Path(host.h.manifest + ".new")
    assert new.read_bytes() == host.manifest_bytes()
    assert oct(new.stat().st_mode & 0o777) == "0o600"
    assert Path(host.h.manifest + ".sig").exists()   # the signed manifest is untouched


def test_manifest_refuses_an_artifact_with_the_wrong_mode(host):
    host.path(DEPLOY).chmod(0o755)
    rc, out = host.run("manifest", host.sha)
    assert rc == 1 and "FAIL manifest:" in out


def test_verify_manifest_passes_against_the_repository(host, tmp_path):
    host.install(host.artifact(FALLBACK_UNIT))
    f = tmp_path / "artifacts.manifest"
    f.write_bytes(host.manifest_bytes())
    rc, out = host.run("verify-manifest", "--repo", str(host.checkout), str(f))
    assert rc == 0, out
    assert f"{FALLBACK_UNIT} is rendered, not copied" in out


def test_verify_manifest_catches_an_installed_copy_that_is_not_the_reviewed_one(host, tmp_path):
    host.install(host.artifact(DEPLOY), "not what was reviewed\n")
    f = tmp_path / "artifacts.manifest"
    f.write_bytes(host.manifest_bytes())
    rc, out = host.run("verify-manifest", "--repo", str(host.checkout), str(f))
    assert rc == 1 and f"{DEPLOY} does not match" in out


# ---- evidence handling (f2 §VII.D.6) ------------------------------------------------------------------------

def test_output_never_carries_artifact_content(host):
    host.install(host.artifact(DEPLOY), "MARKER-CONTENT-Zq7\n")
    for phase in ("preflight", "postflight", "manifest"):
        _, out = host.run(phase, host.sha)
        assert "MARKER-CONTENT-Zq7" not in out
        assert all(dc.SAFE_OUT.fullmatch(ln) for ln in out.splitlines())


# ---- the release path ---------------------------------------------------------------------------------------

def test_guarded_deploy_runs_preflight_after_the_trust_checks_before_any_root_step_and_postflight_after_restart():
    text = (Path(dc.__file__).parent / "guarded-deploy.sh").read_text()
    body = text[text.index("do_deploy() {"):]
    order = [m.start() for m in (re.search(p, body) for p in (
        r"\n  verify_trusted_tree", r"git_config_violations", r"drift_check\.py\" preflight", r"hardened_git fetch",
        r"systemctl restart classroom-economy", r"drift_check\.py\" postflight", r"echo \"Released exact"))]
    assert order == sorted(order)


def test_every_artifact_the_release_path_installs_is_covered():
    installed = {a.installed for a in dc.ARTIFACTS}
    assert "/root/release-gate/drift_check.py" in installed   # the checker covers itself (f2 §VII.D.4)
    for name in os.listdir(Path(dc.__file__).parent):
        if name.endswith((".sh", ".py")):
            assert f"/root/release-gate/{name}" in installed, name
