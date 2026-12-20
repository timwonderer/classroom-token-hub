"""Root fallback start gate: checks 1-7 of f2 §VII.D.5.7.4 and the start-time check mode (§VII.D.5.11.2).

Every test drives infra/root-fallback/cth_fallback.py against a fake host (tests/helpers/root_fallback_host.py):
real files, shimmed tools, a fake clock. A refusal must name its check, leave the unit failed and masked, and
must never let the start proceed. Real systemd ordering is left to the staging injections (f2 §VII.D.1.8).
"""
import os

import pytest

from tests.helpers.root_fallback_host import FallbackHost, fb, HOST_FPR, INCIDENT, MACHINE_ID

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX host semantics")


@pytest.fixture
def host(tmp_path):
    h = FallbackHost(tmp_path)
    h.sign_manifest()
    return h


def refused(host, check):
    where, out = host.start()
    assert where == "gate", out
    assert f"gate: REFUSED check {check}:" in out, out
    assert host.unit(fb.UNIT)["UnitFileState"] == "masked"    # a refusal re-masks the unit
    assert not (host.private / "state/anchor").exists()
    return out


def test_valid_start_passes_and_leaves_both_runtimes_masked(host):
    host.authorize()
    where, out = host.start()
    assert where == "active", out
    assert "gate: PASS" in out and "recorder: PASS deadline=2027-01-16T08:00:00Z" in out
    assert host.unit(fb.UNIT)["UnitFileState"] == "masked"        # re-masked by the recorder: a reboot starts neither
    assert host.unit(fb.HARDENED)["UnitFileState"] == "masked"
    assert (host.private / "state/anchor").read_text() == "2027-01-15T08:00:00Z\n"
    assert not (host.private / "inbox/authorization").exists()      # consumed
    assert (host.private / "nonces.log").read_text().count("\n") == 1


# ---- check 1: signature -------------------------------------------------------------------------------

def test_1_signature_by_another_key_refused(host):
    host.authorize(key="someone-else")
    refused(host, "1")


def test_1_unsigned_authorization_refused(host):
    host.authorize(sign=False)
    refused(host, "1")


def test_1_tampered_after_signing_refused(host):
    p = host.authorize()
    p.write_text(p.read_text().replace("R1-startup-0001", "R1-startup-0002"))
    refused(host, "1")


def test_1_signature_in_another_namespace_refused(host):
    p = host.authorize()
    host.write_private(str(p) + ".sig", host.signature(p.read_bytes(), namespace="cth-release"))
    refused(host, "1")


def test_1_allowed_signers_not_root_only_refused(host):
    host.authorize()
    (host.private / "allowed_signers").chmod(0o644)
    refused(host, "1")


def test_1_wrong_document_type_refused(host):
    p = host.private / "inbox/authorization"
    host.doc("revocation", p, type="revocation", version="1", incident=INCIDENT, reason="test")
    refused(host, "1")


# ---- check 2: host, unit, incident -----------------------------------------------------------------------

@pytest.mark.parametrize("field,value", [
    ("machine_id", "f" * 32),
    ("host_key_fingerprint", "SHA256:" + "B" * 43),
    ("unit", "classroom-economy.service"),
    ("incident", "CUT-1999-01-01"),
    ("r_attribution", "unestablished"),
    ("no_veto", "vetoes are fine"),
])
def test_2_wrong_binding_refused(host, field, value):
    host.authorize(**{field: value})
    out = refused(host, "2")
    assert MACHINE_ID not in out and HOST_FPR not in out    # host identifiers never printed


def test_2_no_open_incident_refused(host):
    host.authorize()
    (host.private / "incident-open").unlink()
    refused(host, "2")


def test_2_host_fingerprint_unreadable_refused(host):
    host.authorize()
    host.fail("ssh-keygen -l -E sha256 -f " + host.h.host_key_path)
    refused(host, "2")


# ---- check 3: not-after ----------------------------------------------------------------------------------

def test_3_not_after_passed_refused(host):
    host.authorize(not_after=fb.utc(host.clock[0] - 1))
    refused(host, "3")


def test_3_not_after_exactly_now_refused(host):
    host.authorize(not_after=fb.utc(host.clock[0]))
    refused(host, "3")


# ---- check 4: single-use nonce ---------------------------------------------------------------------------

def test_4_replayed_authorization_refused(host):
    p = host.authorize()
    text, sig = p.read_text(), (host.private / "inbox/authorization.sig").read_text()
    assert host.start()[0] == "active"
    host.stop_fallback()
    host.write_private(p, text)
    host.write_private(str(p) + ".sig", sig)
    refused_out = host.start()
    assert refused_out[0] == "gate" and "check 4:" in refused_out[1]


def test_4_nonce_is_consumed_even_when_a_later_check_refuses(host):
    p = host.authorize(eligibility_digest="0" * 64)
    text, sig = p.read_text(), (host.private / "inbox/authorization.sig").read_text()
    refused(host, "5")
    host.write_private(p, text)
    host.write_private(str(p) + ".sig", sig)
    refused(host, "4")


# ---- check 5: E1-E3 produce the authorized digest ----------------------------------------------------------

def test_5_wrong_eligibility_digest_refused(host):
    host.authorize(eligibility_digest="a" * 64)
    refused(host, "5")


def test_5_e1_drift_refused(host):
    host.authorize()
    (host.tree / "app/__init__.py").write_text("app = 'changed'\n")
    refused(host, "E1")


def test_5_e2_wrong_head_refused(host):
    host.authorize()
    host.update(lambda st: st.update(alembic=["0043_later"]))
    refused(host, "E2")


def test_5_e2_two_heads_refused(host):
    host.authorize()
    host.update(lambda st: st.update(alembic=["0042_cutover", "0043_branch"]))
    refused(host, "E2")


def test_5_e3_mismatch_refused(host):
    host.authorize()
    prod = host.base / "opt/classroom-economy/.env"
    prod.write_text(prod.read_text().replace("synthetic-pepper-key-Wm2Ks7", "rotated-pepper"))
    refused(host, "E3")


def test_5_e3_database_unreachable_refused(host):
    host.authorize()
    host.update(lambda st: st.update(db_password="not-the-same"))
    refused(host, "E3")


# ---- check 6: E5 -------------------------------------------------------------------------------------------

def test_6_incident_closed_during_the_gate_refused(host, monkeypatch):
    host.authorize()
    real = fb.eligibility

    def closing(h):
        result = real(h)
        (host.private / "incident-open").unlink()
        return result

    monkeypatch.setattr(fb, "eligibility", closing)
    refused(host, "6")


# ---- check 7: the recorded deadline --------------------------------------------------------------------------

def test_7_start_after_the_deadline_refused(host):
    host.authorize()
    assert host.start()[0] == "active"
    host.stop_fallback()
    host.clock[0] += fb.DEADLINE_SECONDS
    host.authorize()
    where, out = host.start()
    assert where == "gate" and "check 7:" in out


def test_7_authorization_must_bind_the_recorded_deadline(host):
    host.authorize()
    assert host.start()[0] == "active"
    host.stop_fallback()
    host.authorize(deadline="none")
    where, out = host.start()
    assert where == "gate" and "check 7:" in out
    host.authorize(deadline=fb.utc(host.clock[0] + 10 * fb.DEADLINE_SECONDS))
    where, out = host.start()
    assert where == "gate" and "check 7:" in out


def test_7_first_start_must_not_claim_a_deadline(host):
    host.authorize(deadline=fb.utc(host.clock[0] + 3600))
    refused(host, "7")


# ---- start-time check mode -------------------------------------------------------------------------------------

def test_hardened_unit_not_masked_refused(host):
    host.authorize()
    host.systemctl("unmask", fb.UNIT)
    host.set_unit(fb.UNIT, ActiveState="activating")
    rc, out = host.run("gate")
    assert rc == 1 and "REFUSED check masks:" in out


def test_hardened_unit_whose_file_is_in_etc_cannot_be_masked(host):
    # Real systemctl refuses to mask a unit whose file sits in /etc/systemd/system (the shim models that).
    (host.etc / fb.HARDENED).write_text("[Service]\nExecStart=/bin/true\n")
    host.authorize()
    assert host.systemctl("mask", fb.HARDENED) != 0
    where, out = host.start()
    assert where == "gate" and "check masks:" in out


def test_activation_path_via_wants_symlink_refused(host):
    host.authorize()
    wants = host.etc / "multi-user.target.wants"
    wants.mkdir()
    (wants / fb.UNIT).symlink_to(host.units / fb.UNIT)
    refused(host, "activation")


def test_activation_path_via_another_unit_refused(host):
    host.authorize()
    (host.etc / "sneaky.path").write_text(f"[Path]\nPathExists=/tmp/x\nUnit={fb.UNIT}\n")
    refused(host, "activation")


def test_activation_path_via_dbus_name_refused(host):
    host.authorize()
    (host.dbus / "org.example.Fallback.service").write_text(f"[D-BUS Service]\nName=org.example.Fallback\nSystemdService={fb.UNIT}\n")
    refused(host, "activation")


def test_reverse_dependency_reported_by_systemd_refused(host):
    host.authorize()
    host.set_unit(fb.UNIT, TriggeredBy="sneaky.socket")
    refused(host, "activation")


def test_fallback_drop_in_refused(host):
    host.authorize()
    d = host.etc / f"{fb.UNIT}.d"
    d.mkdir()
    (d / "override.conf").write_text("[Service]\nExecStart=\nExecStart=/bin/sh\n")
    refused(host, "activation")


def test_fallback_unit_shadowed_by_another_fragment_refused(host):
    host.authorize()
    host.set_unit(fb.UNIT, FragmentPath=str(host.etc / "elsewhere.service"))
    where, out = host.start()
    assert where == "gate" and "check unit:" in out


# ---- fail closed on the gate's own environment -------------------------------------------------------------------

@pytest.mark.parametrize("tool", ["getfacl", "dpkg", "ldd", "psql", "ssh-keygen"])
def test_missing_tool_refuses(host, tool):
    host.authorize()
    (host.bin / tool).unlink()
    where, out = host.start()
    assert where == "gate" and "REFUSED" in out
    assert host.unit(fb.UNIT)["UnitFileState"] == "masked"


def test_private_directory_group_readable_refuses(host):
    host.authorize()
    (host.private / "state").chmod(0o750)
    refused(host, "private")


def test_unexpected_exception_still_masks(host, monkeypatch):
    host.authorize()

    def boom(h):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(fb, "cmd_gate", boom)
    where, out = host.start()
    assert where == "gate" and "ERR RuntimeError" in out
    assert host.unit(fb.UNIT)["UnitFileState"] == "masked"
