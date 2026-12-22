"""The production unit runs the app as cthapp from /opt, hardened, and the release gate agrees."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UNIT = ROOT / "infra/production/classroom-economy.service"
GATE_FILES = [
    ROOT / "infra/release-gate/guarded-deploy.sh",
    ROOT / "infra/release-gate/guarded-ci.sh",
    ROOT / "infra/release-gate/docs_publish.py",
]
EXPECTED = {
    "User": "cthapp",
    "NoNewPrivileges": "true",
    "ProtectSystem": "strict",
    "ProtectHome": "true",
    "PrivateTmp": "true",
    "PrivateDevices": "true",   # no /dev/shm or /dev/mqueue use: grep of app/, wsgi.py, gunicorn.conf.py, requirements.txt
    "PrivateIPC": "true",
    "CapabilityBoundingSet": "",   # empty: no capability in any service process
    "UMask": "0077",
    "LimitCORE": "0",
    "StateDirectory": "classroom-economy",   # SPEC-OPS-008 amendment A1: the nightly audit result only
    "StateDirectoryMode": "0700",
}


def _directives(text):
    out = {}
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            out.setdefault(key.strip(), []).append(value.strip())
    return out


def unit_violations(text):
    d = _directives(text)
    found = []
    for key, want in EXPECTED.items():
        if d.get(key) != [want]:
            found.append(f"{key} must be {want}, got {d.get(key)}")
    for key in ("WorkingDirectory", "ExecStart"):
        if not all(v.startswith("/opt/classroom-economy") for v in d.get(key, [])) or not d.get(key):
            found.append(f"{key} must be under /opt/classroom-economy")
    if "cth-student-setup" not in " ".join(d.get("SupplementaryGroups", [])).split():
        found.append("SupplementaryGroups must include cth-student-setup")
    body = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
    if re.search(r"/root\b", body):
        found.append("unit must not reference /root")
    return found


def test_production_unit_has_no_violations():
    assert unit_violations(UNIT.read_text()) == []


def test_unit_violations_catches_near_misses():
    good = UNIT.read_text()
    mutations = {
        "User=root": good.replace("User=cthapp", "User=root"),
        "ProtectHome": good.replace("ProtectHome=true", "ProtectHome=read-only"),
        "ExecStart": good.replace("ExecStart=/opt/", "ExecStart=/root/"),
        "dropped ProtectSystem": good.replace("ProtectSystem=strict\n", ""),
        "UMask": good.replace("UMask=0077", "UMask=0022"),
        "bounding set granted": good.replace("CapabilityBoundingSet=\n", "CapabilityBoundingSet=CAP_NET_BIND_SERVICE\n"),
        "bounding set dropped": good.replace("CapabilityBoundingSet=\n", ""),
        "PrivateDevices": good.replace("PrivateDevices=true\n", ""),
        "PrivateIPC off": good.replace("PrivateIPC=true", "PrivateIPC=false"),
        "groups": good.replace("SupplementaryGroups=cth-student-setup\n", ""),
        "state folder dropped": good.replace("StateDirectory=classroom-economy\n", ""),
        "state folder widened": good.replace("StateDirectoryMode=0700", "StateDirectoryMode=0755"),
    }
    for name, text in mutations.items():
        assert unit_violations(text), name


def test_release_gate_app_dir_matches_unit_working_directory():
    workdir = _directives(UNIT.read_text())["WorkingDirectory"][0]
    for path in GATE_FILES:
        match = re.search(r'^APP_DIR\s*=\s*(?:Path\()?"?([^")\s]+)', path.read_text(), re.M)
        assert match and match.group(1) == workdir, path.name
