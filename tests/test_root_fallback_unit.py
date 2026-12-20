"""The fallback unit and its timers (f2 §VII.D.5.7.1, §VII.D.5.9), and the reviewed renderer that fills the
unit's ExecStart=/WorkingDirectory= from the preserved pre-cutover unit.

The pre-cutover unit is not in this repository, so its command line is never written here: render-unit reads
the preserved copy at cutover and accepts only an allowlisted gunicorn command from the preserved tree. Anything
else refuses, naming the key or option, never a value.
"""
import re
import subprocess
import sys

import pytest

from tests.helpers.root_fallback_host import OLD_UNIT, SRC, fb

TREE = "/root/classroom-economy"
TEMPLATE = (SRC / "cth-root-fallback.service.in").read_text()


def render(text, *dropins, tree=TREE):
    return fb.render_unit(TEMPLATE, tree, [("classroom-economy.service", text)] + [(f"{i:02d}.conf", d) for i, d in enumerate(dropins)])


def directives(text):
    out = {}
    for ln in text.splitlines():
        if "=" in ln and not ln.lstrip().startswith("#"):
            k, v = ln.split("=", 1)
            out.setdefault(k, []).append(v)
    return out


GOOD = OLD_UNIT.format(tree=TREE)


def test_rendered_unit_has_every_f2_property():
    unit = render(GOOD)
    d = directives(unit)
    assert d["ExecStart"] == [f"{TREE}/venv/bin/gunicorn --workers 1 --bind 127.0.0.1:8000 --timeout 120 wsgi:app"]
    assert d["WorkingDirectory"] == [TREE] and d["ReadOnlyPaths"] == [TREE]
    assert d["Restart"] == ["no"] and d["Conflicts"] == ["classroom-economy.service"]
    assert "classroom-economy.service" in d["After"][0].split()      # Conflicts= stop is ordered before the gate
    assert "PYTHONDONTWRITEBYTECODE=1" in d["Environment"]
    assert "SCHEDULER_HEALTH_PATH=/run/cth-root-fallback/scheduler-heartbeat.json" in d["Environment"]
    assert "LOG_FILE=/var/log/cth-root-fallback/app.log" in d["Environment"]
    assert d["ExecStartPre"] == ["/usr/bin/python3 -I -B /root/cth-fallback/bin/cth_fallback.py gate"]
    assert d["ExecStartPost"] == ["/usr/bin/python3 -I -B /root/cth-fallback/bin/cth_fallback.py record"]
    assert not re.search(r"^\[Install\]", unit, re.M) and "WantedBy" not in d and "User" not in d   # root, never enabled
    assert not re.search(r"@[A-Z]+@", unit)


def test_drop_in_resets_apply_in_order():
    unit = render(GOOD, f"[Service]\nExecStart=\nExecStart={TREE}/venv/bin/gunicorn --workers 2 wsgi:app\n",
                  "[Service]\nEnvironment=CTH_USER_GUIDES_DIR=/srv/cth-docs/current/docs\n")
    d = directives(unit)
    assert d["ExecStart"] == [f"{TREE}/venv/bin/gunicorn --workers 2 wsgi:app"]
    assert "CTH_USER_GUIDES_DIR=/srv/cth-docs/current/docs" in d["Environment"]


def test_old_log_and_heartbeat_paths_are_replaced_not_carried():
    unit = render(GOOD.replace("Restart=always", f"Environment=LOG_FILE={TREE}/logs/app.log\nRestart=always"))
    assert f"{TREE}/logs/app.log" not in unit


@pytest.mark.parametrize("mutate,why", [
    (lambda u: u.replace("wsgi:app", "--env X=1 wsgi:app"), "option --env"),
    (lambda u: u.replace("wsgi:app", "--chdir /tmp wsgi:app"), "option --chdir"),
    (lambda u: u.replace("127.0.0.1:8000", "0.0.0.0:8000"), "--bind has a value"),
    (lambda u: u.replace("wsgi:app", "other:app"), "exactly wsgi:app"),
    (lambda u: u.replace("wsgi:app", "wsgi:app extra:app"), "exactly wsgi:app"),
    (lambda u: u.replace(f"ExecStart={TREE}/venv/bin/gunicorn", "ExecStart=/usr/bin/gunicorn"), "preserved tree's gunicorn"),
    (lambda u: u.replace(f"ExecStart={TREE}", f"ExecStart=-{TREE}"), "preserved tree's gunicorn"),
    (lambda u: u.replace("ExecStart=", "ExecStart=/bin/sh -c x\nExecStart="), "exactly one ExecStart"),
    (lambda u: u.replace("--workers 1", "--workers %i"), "specifier"),
    (lambda u: u.replace("User=root", "User=www-data"), "does not run as root"),
    (lambda u: u.replace(f"WorkingDirectory={TREE}", "WorkingDirectory=/opt/classroom-economy"), "WorkingDirectory"),
    (lambda u: u.replace("Restart=always", "Environment=DATABASE_URL=postgresql://u:hunter2@h/db"), "Environment DATABASE_URL"),
    (lambda u: u.replace("Restart=always", "Environment=PATH=/tmp/evil:/usr/bin"), "Environment PATH"),
    (lambda u: u.replace("Restart=always", "EnvironmentFile=/etc/other.env"), "EnvironmentFile"),
    (lambda u: u.replace("Restart=always", "ExecStartPre=/bin/true"), "ExecStartPre"),
    (lambda u: u.replace("Restart=always", "LD_PRELOAD=x"), "LD_PRELOAD"),
    (lambda u: u.replace("Restart=always", "Type=forking"), "Type"),
    (lambda u: u.replace("--timeout 120", "--timeout 120 \\\n --preload"), "continuation"),
])
def test_render_refuses(mutate, why):
    with pytest.raises(fb.Refuse) as e:
        render(mutate(GOOD))
    assert why in e.value.reason
    assert "hunter2" not in e.value.reason


def test_render_accepts_the_preserved_runtime_configuration_as_environment_file():
    unit = render(GOOD.replace("Restart=always", f"EnvironmentFile=-{TREE}/.env"))
    assert f"EnvironmentFile=-{TREE}/.env" in unit


def test_render_unit_cli(tmp_path):
    old = tmp_path / "old.service"
    old.write_text(GOOD)
    r = subprocess.run([sys.executable, "-I", str(SRC / "cth_fallback.py"), "render-unit", "--tree", TREE, "--unit", str(old)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout == render(GOOD)
    bad = tmp_path / "bad.service"
    bad.write_text(GOOD.replace("Restart=always", "Environment=SECRET_KEY=hunter2"))
    r = subprocess.run([sys.executable, "-I", str(SRC / "cth_fallback.py"), "render-unit", "--tree", TREE, "--unit", str(bad)],
                       capture_output=True, text=True)
    assert r.returncode == 1 and "Environment SECRET_KEY" in r.stdout and "hunter2" not in r.stdout + r.stderr


# ---- timer units -------------------------------------------------------------------------------------------------

def test_deadline_timer_and_service():
    timer = directives((SRC / fb.DEADLINE_TIMER).read_text())
    assert timer["Unit"] == [fb.DEADLINE_SERVICE] and timer["Persistent"] == ["true"] and timer["WantedBy"] == ["timers.target"]
    assert "OnCalendar" not in timer        # the deadline is written by the recorder and the extension procedure only
    svc = directives((SRC / fb.DEADLINE_SERVICE).read_text())
    assert svc["Type"] == ["oneshot"] and svc["ExecStart"] == ["/usr/bin/python3 -I -B /root/cth-fallback/bin/cth_fallback.py expire"]


def test_recheck_timer_every_five_minutes():
    timer = directives((SRC / fb.RECHECK_TIMER).read_text())
    assert timer["OnCalendar"] == [fb.RECHECK_CALENDAR] and timer["Unit"] == [fb.RECHECK_SERVICE]
    svc = directives((SRC / fb.RECHECK_SERVICE).read_text())
    assert svc["ExecStart"] == ["/usr/bin/python3 -I -B /root/cth-fallback/bin/cth_fallback.py check"]


def test_timer_units_never_name_the_fallback_unit():
    # The continuing check treats any other unit file that names the fallback unit as an activation path.
    for name in fb.TIMER_UNITS:
        assert "cth-root-fallback" not in (SRC / name).read_text(), name


def test_unit_paths_agree_with_the_script():
    h = fb.Host()
    assert h.fragment == "/usr/local/lib/systemd/system/cth-root-fallback.service"
    assert h.script == "/root/cth-fallback/bin/cth_fallback.py" and h.tree == "/root/classroom-economy"
    assert h.prod_config == "/opt/classroom-economy/.env"
    for name in fb.TIMER_UNITS + ("cth-root-fallback.service.in",):
        for ln in (SRC / name).read_text().splitlines():
            if ln.startswith("Exec") and "@" not in ln:
                assert h.script in ln
