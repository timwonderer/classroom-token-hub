"""infra/production/inventory.py never emits a secret: allowlisted fields only, validated, else withheld."""
import importlib.util
import random
import re
import string
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("inventory", ROOT / "infra/production/inventory.py")
inv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(inv)

SECRETS = ["hunter2-PASSWORD", "tok_9f8e7d6c5b4a", "s3cr3t-Value", "AKIAXYZ123456", "ssh-ed25519AAAAC3NzaC1lZDI1NTE5AAAAIsecretblob"]


def text(out):
    return "\n".join(out.lines)


def assert_clean(out, secrets=SECRETS):
    t = text(out)
    for s in secrets:
        assert s not in t, f"secret {s!r} leaked"


SHOW = (
    "ExecStart={ path=/opt/classroom-economy/venv/bin/gunicorn ; argv[]=/opt/classroom-economy/venv/bin/gunicorn "
    "--bind 127.0.0.1:8000 --certfile-password hunter2-PASSWORD https://u:tok_9f8e7d6c5b4a@h/x wsgi:app ; ignore_errors=no ; start_time=[n/a] }\n"
    'Environment=PATH=/usr/bin:/bin "DATABASE_URL=postgresql://u:s3cr3t-Value@h/db x" SECRET_KEY=s3cr3t-Value '
    "LOG_FILE=/var/log/classroom-economy/app.log SCHEDULER_HEALTH_PATH=https://u:tok_9f8e7d6c5b4a@h/p "
    "STUDENT_SETUP_REDIS_URL=unix:///run/cth-student-setup/redis.sock\n"
    "User=cthapp\nNoNewPrivileges=yes\nCapabilityBoundingSet=\nFragmentPath=/etc/systemd/system/classroom-economy.service\n"
    "ProtectSystem=strict\nMainPID=123\n"
)


def test_systemd_show_emits_path_and_count_never_argv_or_env_values():
    out = inv.Out()
    inv.emit_unit(out, "u", inv.parse_show(SHOW))
    assert_clean(out)
    t = text(out)
    assert "u.ExecStart_path=/opt/classroom-economy/venv/bin/gunicorn" in t
    assert "u.ExecStart_arg_count=6" in t
    assert "u.env_name DATABASE_URL" in t and "u.env_name SECRET_KEY" in t
    assert "u.env LOG_FILE=/var/log/classroom-economy/app.log" in t
    assert "u.env STUDENT_SETUP_REDIS_URL=unix:///run/cth-student-setup/redis.sock" in t
    assert "u.env PATH=/usr/bin:/bin" in t
    assert "SCHEDULER_HEALTH_PATH=https" not in t and "u.env_name SCHEDULER_HEALTH_PATH" in t  # allowlisted name, bad value
    assert "u.CapabilityBoundingSet=<empty>" in t


def test_environment_quoted_multi_assignment_and_line_continuation():
    out = inv.Out()
    inv.emit_environment(out, "", 'A=1 "TOKEN=s3cr3t-Value tail" B=\\\nhunter2-PASSWORD')
    assert_clean(out)
    assert "env_name TOKEN" in text(out) and "env_name B" in text(out)


def test_environment_unparseable_is_withheld_wholesale():
    out = inv.Out()
    inv.emit_environment(out, "", "TOKEN=it's s3cr3t-Value")
    assert_clean(out)
    assert "<withheld:unparseable>" in text(out)


def test_malformed_execstart_withheld():
    out = inv.Out()
    inv.emit_execstart(out, "", "{ garbage hunter2-PASSWORD }")
    assert_clean(out)
    assert "<withheld:unparseable>" in text(out)


def test_execstart_path_with_unsafe_chars_withheld():
    out = inv.Out()
    inv.emit_execstart(out, "", "{ path=/x/y?tok_9f8e7d6c5b4a ; argv[]=/x/y a ; ignore_errors=no }")
    assert_clean(out)
    assert "ExecStart_path=<withheld:invalid>" in text(out)


def test_pip_dists_never_read_direct_url_json(tmp_path):
    sp = tmp_path / "lib/python3.10/site-packages"
    d = sp / "evil-1.0.dist-info"
    d.mkdir(parents=True)
    (d / "METADATA").write_text("Metadata-Version: 2.1\nName: evil\nVersion: 1.0\n\nDescription mentions s3cr3t-Value\n")
    (d / "direct_url.json").write_text('{"url": "https://user:tok_9f8e7d6c5b4a@host/r.git"}')
    bad = sp / "bad-1.dist-info"
    bad.mkdir()
    (bad / "METADATA").write_text("Name: hunter2-PASSWORD https://x\nVersion: 1\n")
    out = inv.Out()
    inv.emit_dists(out, "", *inv.read_dists(str(tmp_path)))
    assert_clean(out)
    t = text(out)
    assert "dist evil==1.0" in t and "dists_with_direct_url_json=2" not in t and "dists_with_direct_url_json=1" in t
    assert "<withheld:invalid>" in t


def test_pyvenv_home_and_version_only():
    out = inv.Out()
    inv.emit_pyvenv(out, "", "home = /usr/bin\nversion = 3.10.12\ncommand = /usr/bin/python3 -m venv --prompt x tok_9f8e7d6c5b4a\n")
    inv.emit_pyvenv(out, "x.", "home = https://u:tok_9f8e7d6c5b4a@h\nversion = s3cr3t-Value\n")
    assert_clean(out)
    t = text(out)
    assert "pyvenv_home=/usr/bin" in t and "pyvenv_version=3.10.12" in t and "x.pyvenv_home=<withheld:invalid>" in t


KEYS = (
    'command="/root/release-gate/guarded-deploy.sh --token hunter2-PASSWORD",no-pty,no-port-forwarding '
    "ssh-ed25519AAAAC3NzaC1lZDI1NTE5AAAAIsecretblob owner@mac\n"
    'command="/usr/bin/evil tok_9f8e7d6c5b4a" ssh-rsa AAAAB3 c\n'
    "# comment s3cr3t-Value\n"
    "from=\"1.2.3.4\" ssh-ed25519 AAAAC3 plain\n"
)


def test_authorized_keys_only_counts_flags_and_gate_digest():
    out = inv.Out()
    inv.emit_authorized_keys(out, KEYS, gate_sha=lambda p: "a" * 64)
    assert_clean(out)
    t = text(out)
    assert "authorized_keys_lines=3" in t
    assert "authkey[1] forced_command=yes" in t and "authkey[1] command_sha256=" + "a" * 64 in t
    assert "authkey[1] command_path=/root/release-gate/guarded-deploy.sh" in t
    assert "authkey[2] command_path=<withheld:not-under-release-gate>" in t
    assert "authkey[3] forced_command=no" in t


ENVFILE = "SECRET_KEY=s3cr3t-Value\nexport DATABASE_URL=postgresql://u:hunter2-PASSWORD@h/d\n# OLD=tok_9f8e7d6c5b4a\nEXTRA=1\nEXTRA=2\nbad name=tok_9f8e7d6c5b4a\nnoequals\nlower=x\n"


def test_env_names_only_and_required_flags():
    out = inv.Out()
    inv.emit_env_names(out, "", ENVFILE)
    assert_clean(out)
    t = text(out)
    assert "env_name SECRET_KEY" in t and "env_name EXTRA DUP optional" in t
    assert "required SECRET_KEY present" in t and "required DATABASE_URL present" in t
    for missing in ("ENCRYPTION_KEY", "PEPPER_KEY", "AUDIT_HMAC_KEY", "FLASK_ENV"):
        assert f"required {missing} REQUIRED-MISSING" in t
    assert "env_lines_withheld=3" in t


def test_process_status_validated_and_harness_failure_not_clean():
    good = "Name:\tgunicorn\nUid:\t990\t990\t990\t990\nGid:\t990\t990\t990\t990\nGroups:\t991\nNoNewPrivs:\t1\n" + "".join(
        f"{k}:\t0000000000000000\n" for k in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"))
    out = inv.Out()
    inv.emit_process(out, 5, good, b"A=hunter2-PASSWORD\0SECRET_KEY=s3cr3t-Value\0", "/usr/bin/python3", "/opt/x")
    t = text(out)
    assert "caps_all_zero=yes" in t and "Uid=990,990,990,990 uniform=yes" in t and "env_name=SECRET_KEY" in t
    assert_clean(out)
    empty = inv.Out()
    inv.emit_process(empty, 5, "", b"", None, None)  # unreadable /proc must not look like a PASS
    assert "caps_all_zero=yes" not in text(empty) or empty.withheld > 0
    assert empty.withheld > 0


def test_unsafe_line_belt():
    out = inv.Out()
    out.line("x=" + SECRETS[0] + "\n; rm -rf $(x)")
    assert text(out) == "<withheld:unsafe-line>"


def test_property_random_secrets_never_appear(tmp_path):
    rnd = random.Random(1234)
    for _ in range(200):
        sec = "".join(rnd.choice(string.ascii_letters + string.digits + "-_.:@$!?&=#%~") for _ in range(rnd.randint(12, 30))) + "q9?$"
        out = inv.Out()
        show = (f"ExecStart={{ path=/b/g ; argv[]=/b/g --pw {sec} {sec} ; ignore_errors=no }}\n"
                f'Environment=X_{sec.upper()[:3]}={sec} "Y={sec} z" SCHEDULER_HEALTH_PATH={sec} LOG_FILE=/l/{sec}?q={sec}\n'
                f"User={sec}\nFragmentPath=/x/{sec}?{sec}\nDropInPaths=/d/{sec}?{sec}\nControlGroup={sec}\n")
        inv.emit_unit(out, "u", inv.parse_show(show))
        inv.emit_environment(out, "", f'A={sec} "B=C {sec}" D=\\\n{sec}')
        inv.emit_pyvenv(out, "", f"home = {sec}\nversion = {sec}\n")
        inv.emit_authorized_keys(out, f'command="/x {sec}",no-pty ssh-ed25519 {sec} {sec}\nssh-rsa {sec}\n')
        inv.emit_env_names(out, "", f"{sec}={sec}\nSECRET_KEY={sec}\nexport {sec}\n")
        inv.emit_process(out, 1, f"Name:\t{sec}\nUid:\t{sec}\nGroups:\t{sec}\nNoNewPrivs:\t{sec}\nCapEff:\t{sec}\n", sec.encode() + b"=" + sec.encode(), sec, sec)
        d = tmp_path / sec.replace("/", "_")[:20] / "lib/python3.10/site-packages/p-1.dist-info"
        d.mkdir(parents=True, exist_ok=True)
        (d / "METADATA").write_text(f"Name: {sec}\nVersion: {sec}\n")
        (d / "direct_url.json").write_text(sec)
        inv.emit_dists(out, "", *inv.read_dists(str(d.parents[2].parent)))
        assert_clean(out, [sec])
        assert out.withheld > 0
