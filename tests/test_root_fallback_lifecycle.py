"""Activation recorder, continuing check, deadline, extensions and acceptance (f2 §VII.D.5.7-§VII.D.5.11).

Automation only ever stops and masks units: every enforcement test asserts the systemctl calls it made and
that no tool outside the host's own set was called (no Access, network or power action exists to call).
Real systemd behavior across a reboot, a masked running unit and timer firing is left to the staging
injections of f2 §VII.D.1.8; here the shim stands in for it.
"""
import re
from pathlib import Path

import pytest

from tests.helpers.root_fallback_host import FallbackHost, fb, INCIDENT, T0

HOST_TOOLS = {"systemctl", "ssh-keygen", "dpkg", "dpkg-query", "ldd", "getfacl", "psql"}


@pytest.fixture
def host(tmp_path):
    h = FallbackHost(tmp_path)
    h.sign_manifest()
    return h


@pytest.fixture
def running(host):
    host.authorize()
    where, out = host.start()
    assert where == "active", out
    return host


def stopped_and_masked(host, since):
    calls = [c["argv"] for c in host.calls(since, tool="systemctl")]
    assert ["mask", fb.UNIT] in calls and ["stop", fb.UNIT] in calls, calls
    assert calls.index(["mask", fb.UNIT]) < calls.index(["stop", fb.UNIT])
    assert host.unit(fb.UNIT)["ActiveState"] == "inactive" and host.unit(fb.UNIT)["UnitFileState"] == "masked"
    assert {c["tool"] for c in host.calls(since)} <= HOST_TOOLS
    allowed = {"show", "mask", "stop", "daemon-reload", "restart", "enable", "disable", "unmask"}
    assert {c[0] for c in calls} <= allowed


def test_enforcement_code_has_no_access_network_or_power_path():
    src = (Path(fb.__file__)).read_text()
    code = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("#"))
    code = re.sub(r'"""(.|\n)*?"""', "", code)
    for word in ("curl", "cloudflare", "urllib.request", "http.client", "import socket", "poweroff", "shutdown",
                 "halt", "reboot", "requests", "wget", "api_token", "CF_"):
        assert word not in code.lower() if word.islower() else word not in code, word
    assert set(fb.Host().tools) == {"python3", "systemctl", "ssh-keygen", "dpkg", "dpkg-query", "getfacl", "ldd", "psql"}


# ---- activation recorder ---------------------------------------------------------------------------------------

def test_first_activation_writes_anchor_then_arms_both_timers(running):
    assert (running.private / "state/anchor").read_text() == "2027-01-15T08:00:00Z\n"
    assert running.unit(fb.DEADLINE_TIMER)["UnitFileState"] == "enabled"
    assert running.unit(fb.RECHECK_TIMER)["ActiveState"] == "active"
    assert "OnCalendar=2027-01-16 08:00:00 UTC" in (running.etc / "cth-fallback-deadline.timer.d/deadline.conf").read_text()
    for layer in ("deadline", "gate-deadline", "armed"):
        assert (running.private / "state" / layer).read_text() == "2027-01-16T08:00:00Z\n"


def test_later_activations_do_not_change_the_anchor_or_deadline(running):
    running.stop_fallback()
    running.clock[0] += 3600
    running.authorize()
    where, out = running.start()
    assert where == "active", out
    assert (running.private / "state/anchor").read_text() == "2027-01-15T08:00:00Z\n"
    assert "recorder: PASS deadline=2027-01-16T08:00:00Z" in out
    assert [c for c in running.calls(tool="systemctl") if c["argv"][:1] == ["enable"]].__len__() == 2   # armed once


def test_timer_arming_failure_fails_the_start_and_the_anchor_stands(host):
    host.fail(f"systemctl enable --now {fb.DEADLINE_TIMER}")
    host.authorize()
    where, out = host.start()
    assert where == "record" and "recorder: FAIL" in out
    assert host.unit(fb.UNIT)["ActiveState"] == "failed" and host.unit(fb.UNIT)["UnitFileState"] == "masked"
    assert (host.private / "state/anchor").read_text() == "2027-01-15T08:00:00Z\n"
    assert not (host.private / "state/armed").exists()
    # The next authorized start binds anchor + 24h and the recorder completes the arming from the anchor.
    host.update(lambda st: st.update(fail=[]))
    host.stop_fallback()
    host.clock[0] += 600
    host.authorize(deadline="2027-01-16T08:00:00Z")
    where, out = host.start()
    assert where == "active", out
    assert (host.private / "state/anchor").read_text() == "2027-01-15T08:00:00Z\n"


def test_daemon_reload_failure_fails_the_start(host):
    host.fail("systemctl daemon-reload")
    host.authorize()
    assert host.start()[0] == "record"


def test_recorder_failure_before_the_anchor_writes_no_anchor(host):
    host.authorize()
    host.systemctl("mask", fb.HARDENED)
    host.systemctl("unmask", fb.UNIT)
    host.set_unit(fb.HARDENED, ActiveState="inactive")
    rc, _ = host.run("gate")
    assert rc == 0
    (host.private / "state/active").unlink()          # the recorder's input is gone
    rc, out = host.run("record")
    assert rc == 1 and not (host.private / "state/anchor").exists()


def test_recorder_fails_when_the_unit_cannot_be_masked_again(host):
    host.authorize()
    host.fail(f"systemctl mask {fb.UNIT}")
    where, out = host.start()
    assert where == "record" and "could not be masked again" in out


def test_recorder_fails_when_a_timer_holds_another_deadline(running):
    running.stop_fallback()
    drop = running.etc / "cth-fallback-deadline.timer.d/deadline.conf"
    drop.write_text(drop.read_text().replace("2027-01-16 08:00:00", "2027-01-17 08:00:00"))
    running.systemctl("daemon-reload")
    running.authorize()
    where, out = running.start()
    assert where == "record" and "not armed with the recorded deadline" in out


def test_reboot_during_fallback(running):
    """Both units masked; nothing starts at boot; a replayed authorization is refused; a new one works."""
    used = sorted((running.private / "used").glob("*.authorization"))[0]
    # reboot: processes gone, masks persist, enabled timers come back active
    running.set_unit(fb.UNIT, ActiveState="inactive")
    assert running.unit(fb.UNIT)["UnitFileState"] == "masked" and running.unit(fb.HARDENED)["UnitFileState"] == "masked"
    rc, out = running.run("check")
    assert rc == 0 and "not running" in out
    running.write_private(running.private / "inbox/authorization", used.read_text())
    running.write_private(running.private / "inbox/authorization.sig", Path(str(used) + ".sig").read_text())
    where, out = running.start()
    assert where == "gate" and "check 4:" in out
    running.clock[0] += 1200
    running.authorize()
    where, out = running.start()
    assert where == "active", out
    assert (running.private / "state/anchor").read_text() == "2027-01-15T08:00:00Z\n"


# ---- continuing check ----------------------------------------------------------------------------------------------

def test_check_passes_and_changes_nothing(running):
    mark = running.mark()
    rc, out = running.run("check")
    assert rc == 0 and "integrity established at this check only" in out
    assert not [c for c in running.calls(mark, tool="systemctl") if c["argv"][0] in ("mask", "stop")]


def test_check_does_nothing_while_the_fallback_is_not_running(host):
    mark = host.mark()
    rc, out = host.run("check")
    assert rc == 0 and [c["argv"][0] for c in host.calls(mark)] == ["show"]


FAILURES = {
    "E1 file changed": lambda h: (h.tree / "wsgi.py").write_text("changed\n"),
    "E1 new ignored file": lambda h: (h.tree / "instance/new.py").write_text("x\n"),
    "E2 head moved": lambda h: h.update(lambda st: st.update(alembic=["0043_next"])),
    "E3 mismatch": lambda h: (h.base / "opt/classroom-economy/.env").write_text(
        (h.base / "opt/classroom-economy/.env").read_text().replace("synthetic-secret-key-Q8f3x1", "rotated")),
    "E3 database refused": lambda h: h.update(lambda st: st.update(db_password="other")),
    "E5 incident closed": lambda h: (h.private / "incident-open").unlink(),
    "hardened unit unmasked": lambda h: h.systemctl("unmask", fb.HARDENED),
    "hardened unit running": lambda h: h.set_unit(fb.HARDENED, ActiveState="active"),
    "fallback unmasked": lambda h: h.systemctl("unmask", fb.UNIT),
    "deadline timer disabled": lambda h: h.set_unit(fb.DEADLINE_TIMER, UnitFileState="disabled"),
    "recheck timer stopped": lambda h: h.set_unit(fb.RECHECK_TIMER, ActiveState="inactive"),
    "deadline drop-in removed": lambda h: (h.etc / "cth-fallback-deadline.timer.d/deadline.conf").unlink(),
    # the timers' own services (Codex review on PR #1983)
    "deadline service drop-in": lambda h: h.set_unit(fb.DEADLINE_SERVICE, DropInPaths=str(h.etc / "cth-fallback-deadline.service.d/override.conf")),
    "recheck service drop-in": lambda h: h.set_unit(fb.RECHECK_SERVICE, DropInPaths=str(h.etc / "cth-fallback-recheck.service.d/override.conf")),
    "deadline service masked": lambda h: h.set_unit(fb.DEADLINE_SERVICE, LoadState="masked"),
    "recheck service moved": lambda h: h.set_unit(fb.RECHECK_SERVICE, FragmentPath=str(h.etc / fb.RECHECK_SERVICE)),
    "activation path added": lambda h: (h.etc / "x.socket").write_text(f"[Socket]\nService={fb.UNIT}\n"),
    "reverse dependency": lambda h: h.set_unit(fb.UNIT, WantedBy="multi-user.target"),
    "deadline reached": lambda h: h.clock.__setitem__(0, T0 + fb.DEADLINE_SECONDS),
    "systemctl unusable": lambda h: h.fail(f"systemctl show {fb.HARDENED} -p Id -p LoadState -p UnitFileState -p ActiveState"),
    "gate tool missing": lambda h: (h.bin / "getfacl").unlink(),
}


@pytest.mark.parametrize("name", sorted(FAILURES))
def test_check_failure_stops_and_masks(running, name):
    FAILURES[name](running)
    mark = running.mark()
    rc, out = running.run("check")
    assert rc == 1, out
    stopped_and_masked(running, mark)
    assert "the operator closes Access manually" in out
    assert re.search(r"event=enforcement-stop result=PASS reason=continuing-check-\S+", (running.private / "record.log").read_text())


def test_check_failure_records_a_failed_enforcement_when_stop_fails(running):
    (running.tree / "wsgi.py").write_text("changed\n")
    running.fail(f"systemctl stop {fb.UNIT}")
    rc, out = running.run("check")
    assert rc == 1 and "stopped=NO" in out
    assert "may still be serving traffic" in out and "unavailable because it was stopped" not in out
    assert "event=enforcement-stop result=FAIL" in (running.private / "record.log").read_text()


def test_enforcement_still_stops_when_mask_cannot_run(running, monkeypatch):
    """A mask that raises (timeout, exec error) must not skip the stop (Copilot review on PR #1983)."""
    real = fb.systemctl

    def flaky(h, *args):
        if args[:1] == ("mask",):
            raise fb.Refuse("tool", "systemctl could not be run")
        return real(h, *args)

    monkeypatch.setattr(fb, "systemctl", flaky)
    mark = running.mark()
    rc, out = running.run("expire")
    calls = [c["argv"] for c in running.calls(mark, tool="systemctl")]
    assert ["stop", fb.UNIT] in calls
    assert running.unit(fb.UNIT)["ActiveState"] == "inactive"
    assert rc == 1 and "stopped=yes" in out   # the mask command failed, so enforcement reports failure


# ---- deadline expiry, revocation and approver stops --------------------------------------------------------------------

def test_expire_stops_and_masks_without_the_operator(running):
    mark = running.mark()
    rc, out = running.run("expire")
    assert rc == 0
    stopped_and_masked(running, mark)
    assert "unavailable because it was stopped" in out and "closes Access manually" in out


def test_expire_on_a_broken_host_still_tries_to_stop(running, monkeypatch):
    monkeypatch.setattr(fb, "cmd_expire", lambda h: (_ for _ in ()).throw(RuntimeError("x")))
    mark = running.mark()
    rc, _ = running.run("expire")
    assert rc == 1
    stopped_and_masked(running, mark)


def test_signed_revocation_stops_and_masks(running):
    p = running.doc("revocation", running.private / "inbox/revocation", type="revocation", version="1",
                    incident=INCIDENT, reason="approver revoked the start")
    mark = running.mark()
    assert running.run("revoke", str(p))[0] == 0
    stopped_and_masked(running, mark)


@pytest.mark.parametrize("key", ["approver", "wrong"])
def test_revocation_stops_and_masks_even_when_the_record_cannot_be_written(running, monkeypatch, key):
    """A full disk must not keep the root runtime up after a revocation (Codex review on PR #1983)."""
    kwargs = {} if key == "approver" else {"key": key}
    p = running.doc("revocation", running.private / "inbox/revocation", type="revocation", version="1",
                    incident=INCIDENT, reason="approver revoked the start", **kwargs)

    def full_disk(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(fb, "record", full_disk)
    mark = running.mark()
    rc, out = running.run("revoke", str(p))
    stopped_and_masked(running, mark)
    assert "could not write" in out


def test_unverified_revocation_still_stops_but_reports_failure(running):
    p = running.doc("revocation", running.private / "inbox/revocation", key="wrong", type="revocation", version="1",
                    incident=INCIDENT, reason="x")
    mark = running.mark()
    rc, out = running.run("revoke", str(p))
    assert rc == 1 and "does not verify" in out
    stopped_and_masked(running, mark)


@pytest.mark.parametrize("klass", ["S", "D", "U", "H", "R"])
def test_approver_stop(running, klass):
    mark = running.mark()
    assert running.run("stop", "--class", klass)[0] == 0
    stopped_and_masked(running, mark)


# ---- extensions ----------------------------------------------------------------------------------------------------------

NEW = "2027-01-16T20:00:00Z"


def extension(host, key="approver-key-1", **over):
    fields = dict(type="extension", version="1", incident=INCIDENT, previous_deadline="2027-01-16T08:00:00Z",
                  new_deadline=NEW, r_finding="R2-access-0003", r_attribution="established", no_veto=fb.NO_VETO,
                  restoration_cause="ProtectSystem blocks the socket path", restoration_correction="fix-forward unit change",
                  restoration_owner="owner")
    fields.update(over)
    return host.doc("extension", host.private / "inbox/extension", key=key, **fields)


def test_extension_applied_to_every_layer_and_read_back(running):
    rc, out = running.run("extend", str(extension(running)))
    assert rc == 0, out
    assert len(re.findall(rf"layer \w+ reads back {NEW}", out)) == 3 and "the extension is in effect" in out
    assert running.run("layers")[1].endswith(f"layers: governing={NEW}\n")
    # the next start binds the new deadline
    running.stop_fallback()
    running.clock[0] = fb.parse_utc("2027-01-16T09:00:00Z")
    running.authorize(deadline=NEW)
    assert running.start()[0] == "active"


@pytest.mark.parametrize("fail_at", ["recorded", "gate", "timer"])
def test_partial_extension_is_not_in_effect_and_the_earliest_layer_governs(running, monkeypatch, fail_at):
    real = fb.apply_layer

    def flaky(h, layer, epoch):
        if layer == fail_at:
            raise OSError("injected")
        real(h, layer, epoch)

    monkeypatch.setattr(fb, "apply_layer", flaky)
    rc, out = running.run("extend", str(extension(running)))
    assert rc == 1 and "NOT in effect; the earliest layer governs: 2027-01-16T08:00:00Z" in out
    assert "layers: governing=2027-01-16T08:00:00Z" in running.run("layers")[1]


def test_timer_readback_failure_means_not_in_effect(running):
    running.fail("systemctl daemon-reload")
    rc, out = running.run("extend", str(extension(running)))
    assert rc == 1 and "NOT in effect" in out and "layer timer reads back 2027-01-16T08:00:00Z" in out


@pytest.mark.parametrize("new_layers", [("recorded",), ("gate",), ("timer",), ("recorded", "gate"), ("recorded", "timer"),
                                        ("gate", "timer")])
def test_partial_layers_in_any_order_never_let_the_unit_run_past_the_earliest(running, new_layers):
    """Staging tries each order by hand; whatever is partially applied, no start and no running past the earliest."""
    new = fb.parse_utc(NEW)
    for layer in new_layers:
        fb.apply_layer(running.h, layer, new)
    old = fb.parse_utc("2027-01-16T08:00:00Z")
    # while the layers disagree the continuing check forces an exit (a timer layer must match the recorded deadline)
    if "recorded" in new_layers and "timer" not in new_layers or "timer" in new_layers and "recorded" not in new_layers:
        mark = running.mark()
        assert running.run("check")[0] == 1
        stopped_and_masked(running, mark)
    running.stop_fallback()
    running.clock[0] = old
    rec = NEW if "recorded" in new_layers else "2027-01-16T08:00:00Z"
    running.authorize(deadline=rec, not_after=fb.utc(old + 600))
    where, out = running.start()
    assert where == "gate" and "check 7:" in out                       # the earliest deadline governs the gate


def test_partial_extension_then_check_at_the_earliest_deadline(running):
    fb.apply_layer(running.h, "timer", fb.parse_utc(NEW))     # only the timer moved: recorded and gate still say 08:00
    fb.apply_layer(running.h, "gate", fb.parse_utc(NEW))
    running.clock[0] = fb.parse_utc("2027-01-16T08:00:00Z")
    mark = running.mark()
    assert running.run("check")[0] == 1
    stopped_and_masked(running, mark)


@pytest.mark.parametrize("over,why", [
    ({"previous_deadline": "2027-01-16T07:00:00Z"}, "previous_deadline"),
    ({"new_deadline": "2027-01-16T07:00:00Z"}, "later, future"),
    ({"incident": "CUT-1999-01-01"}, "another incident"),
    ({"r_attribution": "unestablished"}, "continuing necessity"),
    ({"no_veto": "none"}, "continuing necessity"),
    ({"restoration_owner": "<script>"}, "invalid"),
    ({"key": "wrong"}, "signature"),
])
def test_extension_refused(running, over, why):
    key = over.pop("key", "approver-key-1")
    rc, out = running.run("extend", str(extension(running, key=key, **over)))
    assert rc == 1 and why in out
    assert running.run("layers")[1].endswith("layers: governing=2027-01-16T08:00:00Z\n")


def test_extension_requires_current_eligibility(running):
    (running.tree / "wsgi.py").write_text("changed\n")
    rc, out = running.run("extend", str(extension(running)))
    assert rc == 1 and "REFUSED E1" in out
    assert (running.private / "state/deadline").read_text() == "2027-01-16T08:00:00Z\n"


def test_extension_before_any_activation_refused(host):
    rc, out = host.run("extend", str(extension(host)))
    assert rc == 1 and "no armed deadline" in out


# ---- acceptance -------------------------------------------------------------------------------------------------------

def acceptance(host, **over):
    fields = dict(type="acceptance", version="1", incident=INCIDENT, statement=fb.ACCEPTANCE)
    fields.update(over)
    return host.doc("acceptance", host.private / "inbox/acceptance", **fields)


def test_acceptance_removes_the_marker_and_uninstalls(running):
    running.stop_fallback()
    rc, out = running.run("accept", str(acceptance(running)))
    assert rc == 0, out
    assert not (running.private / "incident-open").exists()
    assert running.unit(fb.UNIT)["UnitFileState"] == "masked"
    for name in (fb.UNIT,) + fb.TIMER_UNITS:
        assert not (running.units / name).exists()
    assert not (running.etc / "cth-fallback-deadline.timer.d").exists()
    assert running.unit(fb.DEADLINE_TIMER)["UnitFileState"] == "disabled"
    assert re.search(r"final preserved-tree manifest digest [0-9a-f]{64}", out)
    # every later start is refused: the incident is closed
    running.authorize()
    rc, out = running.run("gate")
    assert rc == 1 and "REFUSED check" in out


def test_acceptance_refused_while_the_fallback_runs(running):
    rc, out = running.run("accept", str(acceptance(running)))
    assert rc == 1 and "running" in out and (running.private / "incident-open").exists()


@pytest.mark.parametrize("over", [{"incident": "CUT-1999-01-01"}, {"statement": "looks fine"}])
def test_acceptance_must_match(running, over):
    running.stop_fallback()
    rc, _ = running.run("accept", str(acceptance(running, **over)))
    assert rc == 1 and (running.private / "incident-open").exists()


# ---- CLI -------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("argv", [[], ["gate", "extra"], ["extend"], ["stop", "--class", "X"], ["manifest"], ["nope"]])
def test_cli_rejects_malformed_invocations(host, argv):
    assert host.run(*argv)[0] == 2


def test_cli_refuses_a_non_root_caller(host):
    host.h.trusted_uid = 12345
    rc, out = host.run("gate")
    assert rc == 2 and "must run as root" in out
