"""guarded-ci.sh, DO_DEPLOY_KEY's forced command: the real script, run as sshd would run it.

Only the two fixed application directories are pointed at temporary ones, and `systemctl` is a shim
that reports which of them the service runs from; every command shape and payload goes through the
script's own matching and validation. The host contract table is also run through the application's
reader, so the two copies of the login notice contract (DOM-OPS-001 §Login Page Notice) cannot drift
apart unnoticed.
"""

import base64
import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.utils.login_notice import login_notice_path, parse_login_notice

SCRIPT = Path(__file__).resolve().parent.parent / "infra/release-gate/guarded-ci.sh"
FAR_FUTURE = "2099-01-01T00:00:00Z"
POSTED = "2026-12-22T00:00:00Z"
# A fixed instant for the application reader; the host script reads its own clock, so its fixtures
# use far-future and long-past timestamps instead.
READER_NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)

pytestmark = pytest.mark.skipif(
    not (shutil.which("bash") and shutil.which("python3") and shutil.which("base64")),
    reason="needs bash, python3 and base64",
)


def _notice(**overrides):
    notice = {
        "level": "heads_up",
        "title": "Gradebook sync paused",
        "description": "Grades entered today will appear tomorrow morning.",
        "expires_at": FAR_FUTURE,
        "posted_at": POSTED,
    }
    notice.update(overrides)
    return {k: v for k, v in notice.items() if v is not _DROP}


_DROP = object()


def _b64(raw):
    return base64.b64encode(raw if isinstance(raw, bytes) else raw.encode()).decode()


@pytest.fixture
def gate(tmp_path):
    app_dir, pre_cutover = tmp_path / "opt-app", tmp_path / "root-app"
    text = SCRIPT.read_text()
    for name, fixed, temporary in (
        ("\nAPP_DIR", "/opt/classroom-economy", app_dir),
        ("\nPRE_CUTOVER_APP_DIR", "/root/classroom-economy", pre_cutover),
    ):
        temporary.mkdir()
        assert text.count(f"{name}={fixed}") == 1, f"guarded-ci.sh no longer sets{name}; update this fixture"
        text = text.replace(f"{name}={fixed}", f"{name}={temporary}")
    script = tmp_path / "guarded-ci.sh"
    script.write_text(text)
    bindir = tmp_path / "bin"
    bindir.mkdir()

    def serve_from(directory):
        shim = bindir / "systemctl"
        shim.write_text(
            '#!/bin/sh\n[ "$*" = "show -p WorkingDirectory --value classroom-economy" ] || exit 1\n'
            f"echo '{directory}'\n"
        )
        shim.chmod(0o755)

    def run(command):
        env = {"PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"}
        if command is not None:
            env["SSH_ORIGINAL_COMMAND"] = command
        return subprocess.run(
            [shutil.which("bash"), str(script)], env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL,
        )

    serve_from(app_dir)
    run.serve_from, run.app_dir, run.pre_cutover = serve_from, app_dir, pre_cutover
    run.instance = app_dir / "instance"
    return run


def _post(gate, raw):
    return gate(f"LOGIN_NOTICE_PAYLOAD='{_b64(raw)}' bash -s")


# --- Accepted operations --------------------------------------------------------------------------

@pytest.mark.parametrize("level", ["update", "reminder", "heads_up", "urgent"])
def test_guarded_ci_posts_each_valid_level(gate, level):
    raw = json.dumps(_notice(level=level))
    result = _post(gate, raw)
    assert result.returncode == 0, result.stderr
    written = gate.instance / "login_page_notice.json"
    assert written.read_text() == raw
    assert oct(written.stat().st_mode & 0o777) == "0o644"
    assert not list(gate.instance.glob(".login_page_notice.*")), "temp file left behind"


def test_guarded_ci_clears_login_notice(gate):
    assert _post(gate, json.dumps(_notice())).returncode == 0
    result = gate("LOGIN_NOTICE_PAYLOAD='' bash -s")
    assert result.returncode == 0, result.stderr
    assert not (gate.instance / "login_page_notice.json").exists()


def test_guarded_ci_follows_the_live_service_before_the_cutover(gate):
    # Both trees exist, as they do while the cutover is being staged; only the live one is written.
    gate.serve_from(gate.pre_cutover)
    raw = json.dumps(_notice())
    assert _post(gate, raw).returncode == 0
    assert (gate.pre_cutover / "instance/login_page_notice.json").read_text() == raw
    assert not gate.instance.exists()
    assert gate("LOGIN_NOTICE_PAYLOAD='' bash -s").returncode == 0
    assert not (gate.pre_cutover / "instance/login_page_notice.json").exists()


@pytest.mark.parametrize("where", ["", "~", "/tmp/elsewhere"])
def test_guarded_ci_refuses_an_unknown_service_directory(gate, where):
    gate.serve_from(where)
    result = _post(gate, json.dumps(_notice()))
    assert result.returncode != 0 and "does not run from a known application directory" in result.stderr
    assert not gate.instance.exists() and not (gate.pre_cutover / "instance").exists()


def test_guarded_ci_refuses_a_missing_application_directory(gate):
    gate.app_dir.rmdir()
    result = _post(gate, json.dumps(_notice()))
    assert result.returncode != 0 and "does not exist" in result.stderr
    assert not gate.app_dir.exists()


def test_guarded_ci_smoke_test_still_works(gate):
    smoke = gate('set -e; echo "Connected as $(whoami) on $(hostname)"; test -d ~/classroom-economy')
    assert smoke.returncode == 0 and "Connected as" in smoke.stdout


PREVIOUS = json.dumps({"message": "Down Saturday.", "expires_at": FAR_FUTURE, "posted_at": POSTED})


def test_guarded_ci_runs_the_previous_notice_beside_the_new_one(gate):
    # Until login-notice.yml is retired, each workflow posts and clears its own file only.
    gate.serve_from(gate.pre_cutover)
    old = gate.pre_cutover / "instance/login_notice.json"
    new = gate.pre_cutover / "instance/login_page_notice.json"
    raw = json.dumps(_notice())
    assert gate(f"NOTICE_PAYLOAD='{_b64(PREVIOUS)}' bash -s").returncode == 0
    assert old.read_text() == PREVIOUS and not new.exists()
    assert _post(gate, raw).returncode == 0
    assert old.read_text() == PREVIOUS and new.read_text() == raw
    assert gate("LOGIN_NOTICE_PAYLOAD='' bash -s").returncode == 0
    assert old.read_text() == PREVIOUS and not new.exists()
    assert _post(gate, raw).returncode == 0
    assert gate("NOTICE_PAYLOAD='' bash -s").returncode == 0
    assert not old.exists() and new.read_text() == raw


@pytest.mark.parametrize("payload", [_b64("[]"), _b64("{not json"), "A" * 8004])
def test_guarded_ci_previous_notice_keeps_its_own_checks(gate, payload):
    result = gate(f"NOTICE_PAYLOAD='{payload}' bash -s")
    assert result.returncode != 0 and result.stderr.startswith("guarded-ci: notice payload")
    assert not gate.instance.exists()


def test_reader_ignores_the_previous_notice_file(app):
    with app.app_context():
        assert Path(login_notice_path()).name == "login_page_notice.json"


def test_guarded_ci_rejected_post_keeps_the_current_notice(gate):
    good = json.dumps(_notice())
    assert _post(gate, good).returncode == 0
    assert _post(gate, json.dumps(_notice(level="loud"))).returncode != 0
    assert (gate.instance / "login_page_notice.json").read_text() == good
    assert not list(gate.instance.glob(".login_page_notice.*"))


# --- Refused command shapes -----------------------------------------------------------------------

VALID_B64 = _b64(json.dumps(_notice()))


@pytest.mark.parametrize("command", [
    None,                                                          # interactive shell
    "",
    "bash",
    "RELEASE_REVISION='" + "a" * 40 + "' bash -s",                 # a deploy shape
    f"LOGIN_NOTICE_PAYLOAD='{VALID_B64}' bash -s; id",       # trailing command
    f"LOGIN_NOTICE_PAYLOAD='{VALID_B64}' bash -s\nid",       # trailing line
    f"LOGIN_NOTICE_PAYLOAD='{VALID_B64}' bash",              # wrong verb
    f" LOGIN_NOTICE_PAYLOAD='{VALID_B64}' bash -s",          # leading space
    f'LOGIN_NOTICE_PAYLOAD="{VALID_B64}" bash -s',           # double quotes
    "LOGIN_NOTICE_PAYLOAD='$(id)' bash -s",                  # substitution
    "LOGIN_NOTICE_PAYLOAD='abc'\\''; id; '\\'' bash -s",     # quote breakout
    "LOGIN_NOTICE_PAYLOAD='a b' bash -s",                    # outside the base64 alphabet
    f"LOGIN_NOTICE_PAYLOAD='{VALID_B64}' NOTICE_PAYLOAD='' bash -s",
    f"X_LOGIN_NOTICE_PAYLOAD='{VALID_B64}' bash -s",
    f"NOTICE_PAYLOAD='{VALID_B64}' bash -s; id",
], ids=lambda c: "none" if c is None else repr(c)[:40])
def test_guarded_ci_refuses_unknown_command_shapes(gate, command):
    result = gate(command)
    assert result.returncode != 0
    assert result.stderr.startswith("guarded-ci: ")
    assert not (gate.instance / "login_page_notice.json").exists()
    assert not (gate.instance / "login_notice.json").exists()


def test_guarded_ci_refuses_oversized_operational_payload_before_decoding(gate):
    result = gate("LOGIN_NOTICE_PAYLOAD='" + "A" * 21852 + "' bash -s")
    assert result.returncode != 0 and "exceeds 21848 base64 characters" in result.stderr
    assert not gate.instance.exists()


def test_guarded_ci_refuses_invalid_base64(gate):
    # GNU base64 rejects a lone "A"; BSD base64 decodes it to nothing, which the contract then refuses.
    result = gate("LOGIN_NOTICE_PAYLOAD='A' bash -s")
    assert result.returncode != 0 and result.stderr.startswith("guarded-ci: ")
    assert not list(gate.instance.glob("*")) and not list(gate.instance.glob(".*"))


# --- The payload contract, enforced by the host AND by the reader ---------------------------------

def _raw(notice):
    return json.dumps(notice)


CONTRACT_VIOLATIONS = {
    "not json": "{not json",
    "array": "[]",
    "not utf-8": b'{"level": "caf\xe9"}',
    "missing field": _raw(_notice(posted_at=_DROP)),
    "extra field": _raw({**_notice(), "icon": "bolt"}),
    "extra style field": _raw({**_notice(), "color": "#ff0000"}),
    "level not in set": _raw(_notice(level="critical")),
    "level display name": _raw(_notice(level="Heads Up")),
    "level not a string": _raw(_notice(level=3)),
    "title not a string": _raw(_notice(title=["x"])),
    "description null": _raw(_notice(description=None)),
    "blank title": _raw(_notice(title="   ")),
    "padded title": _raw(_notice(title=" Title")),
    "title too long": _raw(_notice(title="x" * 121)),
    "description too long": _raw(_notice(description="x" * 1001)),
    "newline in title": _raw(_notice(title="one\ntwo")),
    "control character": _raw(_notice(description="bell\u0007")),
    "bidi override": _raw(_notice(title="‮evil")),
    "line separator": _raw(_notice(description="a b")),
    "lone surrogate": '{"level": "update", "title": "\\ud800", "description": "d", '
                      f'"expires_at": "{FAR_FUTURE}", "posted_at": "{POSTED}"}}',
    "naive expiry": _raw(_notice(expires_at="2099-01-01T00:00:00")),
    "offset expiry": _raw(_notice(expires_at="2099-01-01T00:00:00+00:00")),
    "date-only expiry": _raw(_notice(expires_at="2099-01-01")),
    "expired": _raw(_notice(expires_at="2000-01-01T00:00:00Z", posted_at="1999-01-01T00:00:00Z")),
    "posted after expiry": _raw(_notice(posted_at="2099-06-01T00:00:00Z")),
    "unpadded expiry": _raw(_notice(expires_at="2099-1-1T0:0:0Z")),
    "unpadded posted_at": _raw(_notice(posted_at="2026-12-2T00:00:00Z")),
    "non-ASCII digits": _raw(_notice(expires_at="\u0662\u0660\u0669\u0669-01-01T00:00:00Z")),
    "bad posted_at": _raw(_notice(posted_at="yesterday")),
}


@pytest.mark.parametrize("name", sorted(CONTRACT_VIOLATIONS))
def test_guarded_ci_refuses_contract_violation(gate, name):
    result = _post(gate, CONTRACT_VIOLATIONS[name])
    assert result.returncode != 0, f"host accepted: {name}"
    assert "guarded-ci: login notice" in result.stderr
    assert not (gate.instance / "login_page_notice.json").exists()


@pytest.mark.parametrize("name", sorted(CONTRACT_VIOLATIONS))
def test_reader_refuses_contract_violation(name):
    raw = CONTRACT_VIOLATIONS[name]
    if isinstance(raw, bytes):
        pytest.skip("the reader opens the file as UTF-8; undecodable bytes never reach the parser")
    assert parse_login_notice(raw, now=READER_NOW) is None


def test_guarded_ci_refuses_decoded_payload_over_size_limit(gate):
    # Valid base64 within the base64 bound, but 16 KiB + 1 bytes once decoded.
    raw = _raw(_notice()) + " " * (16 * 1024 + 1 - len(_raw(_notice())))
    assert len(_b64(raw)) <= 21848
    result = _post(gate, raw)
    assert result.returncode != 0 and "exceeds 16384 bytes" in result.stderr


def test_guarded_ci_and_reader_accept_limits_exactly():
    raw = _raw(_notice(title="t" * 120, description="d" * 1000))
    assert parse_login_notice(raw, now=READER_NOW) == {
        "level": "heads_up", "title": "t" * 120, "description": "d" * 1000,
    }


def test_guarded_ci_accepts_limits_exactly(gate):
    assert _post(gate, _raw(_notice(title="t" * 120, description="d" * 1000))).returncode == 0
