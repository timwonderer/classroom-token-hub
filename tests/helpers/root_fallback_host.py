"""A fake production host for infra/root-fallback/cth_fallback.py (SOP-DEP-002 §VII.D.5, governing text f2).

Everything the gate touches is real files under a temporary directory, and every tool it calls (systemctl,
ssh-keygen, dpkg, dpkg-query, ldd, getfacl, psql) is a shim: one small Python script per tool that answers from
a JSON state file and logs its argv. No shim ever reaches a network, a real systemd or a real database.

What this can and cannot show: it exercises the gate's logic and its fail-closed handling of every input. It
does not show real systemd semantics (ExecStartPre=/ExecStartPost= ordering, masking a running unit, timers
across a reboot, daemon-reload during a start). `start()` below emulates only the order f2 relies on; those
semantics are confirmed by the staging failure injections of f2 §VII.D.1.8.

Signatures: ssh-keygen is not installed everywhere these tests run, so the shim implements a stand-in
`-Y verify` (an HMAC over namespace and data, keyed by the allowed-signers entry). It checks the same things
the gate depends on: principal, namespace, key and exact bytes.
"""
import hashlib
import hmac
import importlib.util
import io
import json
import os
import shutil
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "infra/root-fallback"
_spec = importlib.util.spec_from_file_location("cth_fallback", SRC / "cth_fallback.py")
fb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fb)

SECRETS = {   # synthetic credential values: none of these, nor any sha256 of them, may appear anywhere we write
    "SECRET_KEY": "synthetic-secret-key-Q8f3x1",
    "ENCRYPTION_KEY": "synthetic-encryption-key-Zp4Lr0",
    "PEPPER_KEY": "synthetic-pepper-key-Wm2Ks7",
    "AUDIT_HMAC_KEY": "synthetic-audit-hmac-key-Hn6Vy5",
    "TURNSTILE_SECRET_KEY": "synthetic-turnstile-secret-Bt9Ce4",
    "TURNSTILE_SITE_KEY": "synthetic-turnstile-site-Gd1Ja8",
}
DB_PASSWORD = "synthetic-db-password-Xv3Nq2"
DATABASE_URL = f"postgresql://cth:{DB_PASSWORD}@127.0.0.1:5432/cth"
MACHINE_ID = "0123456789abcdef0123456789abcdef"
HOST_FPR = "SHA256:" + "A" * 43
APPROVER_KEY = "approver-key-1"
HEAD = "0042_cutover"
INCIDENT = "CUT-2027-01-09"
T0 = 1_800_000_000   # 2027-01-15T08:00:00Z

SHIM = r'''#!@PYTHON@
import hashlib, hmac, json, os, sys
STATE = @STATE@
TOOL = os.path.basename(sys.argv[0])
args = sys.argv[1:]
with open(STATE) as f:
    st = json.load(f)
st["calls"].append({"tool": TOOL, "argv": args})

def save():
    with open(STATE, "w") as f:
        json.dump(st, f)

def done(rc=0, out="", err=""):
    save()
    sys.stdout.write(out)
    sys.stderr.write(err)
    sys.exit(rc)

if " ".join([TOOL] + args) in st["fail"]:
    done(1, err="injected failure\n")

def calendar(unit):
    if unit == "cth-fallback-recheck.timer":
        return "*-*-* *:00/5:00"
    path = st["dropin"]
    if not os.path.exists(path):
        return None
    cal = None
    for ln in open(path).read().splitlines():
        if ln.startswith("OnCalendar="):
            cal = ln[len("OnCalendar="):] or None
    return cal

def reload_timers():
    u = st["units"]["cth-fallback-deadline.timer"]
    u["Calendar"] = calendar("cth-fallback-deadline.timer")

if TOOL == "systemctl":
    cmd = args[0]
    units = st["units"]
    if cmd == "show":
        unit = args[1]
        u = units.get(unit, {"LoadState": "not-found", "ActiveState": "inactive"})
        out = []
        for i, a in enumerate(args):
            if a != "-p":
                continue
            p = args[i + 1]
            if p == "Id":
                out.append(f"Id={unit}")
            elif p == "TimersCalendar":
                cal = u.get("Calendar") if unit != "cth-fallback-recheck.timer" else "*-*-* *:00/5:00"
                out.append("TimersCalendar=" + (f"{{ OnCalendar={cal} ; next_elapse=Fri 2027-01-15 08:05:00 UTC }}" if cal else ""))
            elif p == "DropInPaths" and unit == "cth-fallback-deadline.timer":
                out.append("DropInPaths=" + (st["dropin"] if os.path.exists(st["dropin"]) else ""))
            else:
                out.append(f"{p}={u.get(p, '')}")
        done(0, "\n".join(out) + "\n")
    if cmd == "mask":
        unit = args[1]
        link = os.path.join(st["etc"], unit)
        if os.path.lexists(link) and not (os.path.islink(link) and os.readlink(link) == "/dev/null"):
            done(1, err=f"Failed to mask unit: File {link} already exists.\n")
        if not os.path.lexists(link):
            os.symlink("/dev/null", link)
        units[unit]["UnitFileState"] = "masked"
        units[unit]["LoadState"] = "masked"
        done()
    if cmd == "unmask":
        unit = args[1]
        link = os.path.join(st["etc"], unit)
        if os.path.islink(link):
            os.unlink(link)
        units[unit]["UnitFileState"] = units[unit].get("BaseUnitFileState", "static")
        units[unit]["LoadState"] = "loaded"
        done()
    if cmd == "stop":
        units[args[1]]["ActiveState"] = "inactive"
        done()
    if cmd == "daemon-reload":
        reload_timers()
        done()
    if cmd == "restart":
        units[args[1]]["ActiveState"] = "active"
        reload_timers()
        done()
    if cmd == "enable":
        unit = args[-1]
        units[unit]["UnitFileState"] = "enabled"
        if "--now" in args:
            units[unit]["ActiveState"] = "active"
        reload_timers()
        done()
    if cmd == "disable":
        unit = args[-1]
        units[unit]["UnitFileState"] = "disabled"
        if "--now" in args:
            units[unit]["ActiveState"] = "inactive"
        done()
    done(1, err="shim: unsupported systemctl call\n")

if TOOL == "ssh-keygen":
    if args[:2] == ["-Y", "verify"]:
        opt = dict(zip(args[2::2], args[3::2]))
        data = sys.stdin.buffer.read()
        sig = open(opt["-s"]).read().strip()
        for ln in open(opt["-f"]).read().splitlines():
            parts = ln.split()
            if len(parts) == 4 and parts[0] == opt["-I"] and parts[1] == f'namespaces="{opt["-n"]}"':
                want = "fake-sshsig " + hmac.new(parts[3].encode(), opt["-n"].encode() + b"\0" + data, "sha256").hexdigest()
                if hmac.compare_digest(sig, want):
                    done(0, f'Good "{opt["-n"]}" signature for {opt["-I"]}\n')
        done(255, err="Could not verify signature.\n")
    if args[:3] == ["-l", "-E", "sha256"]:
        done(0, f"256 {st['host_fpr']} root@cth (ED25519)\n")
    done(1, err="shim: unsupported ssh-keygen call\n")

if TOOL == "dpkg":
    if args[0] == "-S":
        owner = st["dpkg_owner"].get(args[1])
        if owner is None:
            done(1, err=f"dpkg-query: no path found matching pattern {args[1]}\n")
        done(0, f"{owner}: {args[1]}\n")
    if args[0] == "--verify":
        out = "".join(f"??5?????? /usr/lib/{p}/changed\n" for p in args[1:] if p in st["dpkg_modified"])
        done(0, out)
    done(1, err="shim: unsupported dpkg call\n")

if TOOL == "dpkg-query":
    done(0, f"ii |{st['versions'].get(args[-1], '1.0-1')}")

if TOOL == "ldd":
    done(st["ldd_rc"].get(args[0], 0), st["ldd"].get(args[0], st["ldd_default"]))

if TOOL == "getfacl":
    paths = args[args.index("--") + 1:]
    recursive = "-R" in args
    out = ""
    for p, entries in sorted(st["acls"].items()):
        if any(p == a or (recursive and p.startswith(a.rstrip("/") + "/")) for a in paths):
            out += f"# file: {p}\n# owner: root\n# group: root\nuser::rw-\n" + "".join(e + "\n" for e in entries) + "\n"
    done(st["getfacl_rc"], out)

if TOOL == "psql":
    if os.environ.get("PGPASSWORD") != st["db_password"] or os.environ.get("PGUSER") != "cth" \
            or os.environ.get("PGPASSFILE") != "/dev/null":
        done(2, err='psql: error: FATAL:  password authentication failed for user "cth"\n')
    sql = args[args.index("-c") + 1]
    if sql == "SELECT 1":
        done(0, "1\n")
    if sql == "SELECT version_num FROM alembic_version":
        done(0, "".join(h + "\n" for h in st["alembic"]))
    done(3, err="shim: unexpected SQL\n")

done(0)
'''

OLD_UNIT = """[Unit]
Description=Classroom Token Hub
After=network.target postgresql.service

[Service]
User=root
WorkingDirectory={tree}
Environment=PATH={tree}/venv/bin:/usr/local/bin:/usr/bin:/bin
ExecStart={tree}/venv/bin/gunicorn --workers 1 --bind 127.0.0.1:8000 --timeout 120 wsgi:app
Restart=always

[Install]
WantedBy=multi-user.target
"""


def env_text(values):
    return "".join(f"{k}={v}\n" for k, v in values.items())


class FallbackHost:
    def __init__(self, tmp_path):
        base = tmp_path.resolve()
        self.base = base
        self.tree = base / "root/classroom-economy"
        self.private = base / "root/cth-fallback"
        self.units = base / "usr/local/lib/systemd/system"
        self.etc = base / "etc/systemd/system"
        self.dbus = base / "usr/share/dbus-1/system-services"
        self.bin = base / "bin"
        self.state_path = base / "state.json"
        self.clock = [T0]
        self.outputs = []
        for d in (self.units, self.etc, self.dbus, self.bin, base / "opt/classroom-economy", base / "evidence"):
            d.mkdir(parents=True, exist_ok=True)
        for d in (self.private, self.private / "state", self.private / "inbox", self.private / "used", self.private / "bin"):
            d.mkdir(parents=True, exist_ok=True)
            d.chmod(0o700)
        self._build_tree()
        self._build_system()
        self._build_shims()
        self.h = self.host()
        self._install_units()
        self.allowed_signers(APPROVER_KEY)
        self.write_private(self.private / "incident-open", f"incident={INCIDENT}\n")
        shutil.copy(SRC / "cth_fallback.py", self.private / "bin/cth_fallback.py")
        (self.private / "bin/cth_fallback.py").chmod(0o700)

    # ---- construction ----------------------------------------------------------------------------------

    def _build_tree(self):
        t = self.tree
        for d in ("app", "venv/bin", "venv/lib/python3.10/site-packages/ext", "app/__pycache__", "instance", ".git"):
            (t / d).mkdir(parents=True, exist_ok=True)
        (t / "wsgi.py").write_text("from app import app\n")
        (t / "gunicorn.conf.py").write_text("def post_worker_init(worker):\n    pass\n")
        (t / "app/__init__.py").write_text("app = object()\n")
        (t / "app/__pycache__/__init__.cpython-310.pyc").write_bytes(b"\x6f\x0d\x0d\x0a" + b"\0" * 12)
        (t / "instance/config.py").write_text("DEBUG = False\n")
        (t / ".git/config").write_text("[remote \"origin\"]\n\turl = git@github.com:example/classroom-economy.git\n")
        (t / "venv/bin/gunicorn").write_text("#!/root/classroom-economy/venv/bin/python\n")
        (t / "venv/pyvenv.cfg").write_text(f"home = {self.base}/usr/bin\ninclude-system-site-packages = false\nversion = 3.10.12\n")
        (t / "venv/lib/python3.10/site-packages/distutils-precedence.pth").write_text("import os\n")
        (t / "venv/lib/python3.10/site-packages/ext/_speedups.cpython-310-x86_64-linux-gnu.so").write_bytes(b"\x7fELF")
        (t / ".env").write_text(env_text({**SECRETS, "DATABASE_URL": DATABASE_URL, "FLASK_ENV": "production"}))
        (t / ".env").chmod(0o600)
        (self.base / "opt/classroom-economy/.env").write_text(
            env_text({**SECRETS, "DATABASE_URL": DATABASE_URL, "FLASK_ENV": "production"}))
        (self.base / "opt/classroom-economy/.env").chmod(0o640)

    def _build_system(self):
        b = self.base
        (b / "usr/bin").mkdir(parents=True, exist_ok=True)
        (b / "usr/bin/python3.10").write_bytes(b"\x7fELF python")
        (b / "usr/lib/python3.10/lib-dynload").mkdir(parents=True, exist_ok=True)
        (b / "usr/lib/python3.10/os.py").write_text("# os\n")
        (b / "usr/lib/python3.10/lib-dynload/_ssl.cpython-310-x86_64-linux-gnu.so").write_bytes(b"\x7fELF")
        (self.tree / "venv/bin/python").symlink_to(b / "usr/bin/python3.10")
        (self.tree / "venv/bin/python3").symlink_to("python")
        (b / "etc/machine-id").write_text(MACHINE_ID + "\n")
        (b / "etc/ssh").mkdir(parents=True, exist_ok=True)
        (b / "etc/ssh/ssh_host_ed25519_key.pub").write_text("ssh-ed25519 AAAAhostkey root@cth\n")

    def _build_shims(self):
        tools = ("python3", "systemctl", "ssh-keygen", "dpkg", "dpkg-query", "getfacl", "ldd", "psql")
        for name in tools:
            p = self.bin / name
            p.write_text(SHIM.replace("@PYTHON@", sys.executable).replace("@STATE@", repr(str(self.state_path))))
            p.chmod(0o755)
        b = str(self.base)
        owners = {
            f"{b}/usr/bin/python3.10": "python3.10-minimal",
            f"{b}/usr/lib/python3.10/os.py": "libpython3.10-minimal:amd64",
            f"{b}/usr/lib/python3.10/lib-dynload/_ssl.cpython-310-x86_64-linux-gnu.so": "libpython3.10-stdlib:amd64",
            "/lib/x86_64-linux-gnu/libc.so.6": "libc6:amd64",
            "/lib64/ld-linux-x86-64.so.2": "libc6:amd64",
            "/lib/x86_64-linux-gnu/libssl.so.3": "libssl3:amd64",
        }
        tool_pkgs = {"python3": "python3-minimal", "systemctl": "systemd", "ssh-keygen": "openssh-client",
                     "dpkg": "dpkg", "dpkg-query": "dpkg", "getfacl": "acl", "ldd": "libc-bin", "psql": "postgresql-client-16"}
        owners.update({str(self.bin / t): pkg for t, pkg in tool_pkgs.items()})
        libc = ("\tlinux-vdso.so.1 (0x00007ffd0000000)\n"
                "\tlibc.so.6 => /lib/x86_64-linux-gnu/libc.so.6 (0x00007f0000000000)\n"
                "\t/lib64/ld-linux-x86-64.so.2 (0x00007f0000001000)\n")
        timer = lambda name: {"LoadState": "loaded", "UnitFileState": "disabled", "ActiveState": "inactive",
                              "FragmentPath": str(self.units / name), "DropInPaths": "",
                              "Triggers": name.replace(".timer", ".service"), "BaseUnitFileState": "disabled"}
        service = lambda name: {"LoadState": "loaded", "UnitFileState": "static", "ActiveState": "inactive",
                                "FragmentPath": str(self.units / name), "DropInPaths": "",
                                "BaseUnitFileState": "static"}
        state = {
            "calls": [], "fail": [], "etc": str(self.etc), "dropin": str(self.etc / "cth-fallback-deadline.timer.d/deadline.conf"),
            "host_fpr": HOST_FPR, "dpkg_owner": owners, "dpkg_modified": [], "versions": {"python3.10-minimal": "3.10.12-1~22.04"},
            "ldd": {f"{b}/usr/lib/python3.10/lib-dynload/_ssl.cpython-310-x86_64-linux-gnu.so":
                    libc + "\tlibssl.so.3 => /lib/x86_64-linux-gnu/libssl.so.3 (0x00007f0000002000)\n"},
            "ldd_default": libc, "ldd_rc": {}, "acls": {}, "getfacl_rc": 0,
            "db_password": DB_PASSWORD, "alembic": [HEAD],
            "units": {
                fb.UNIT: {"LoadState": "masked", "UnitFileState": "masked", "ActiveState": "inactive",
                          "FragmentPath": str(self.units / fb.UNIT), "DropInPaths": "", "BaseUnitFileState": "static"},
                fb.HARDENED: {"LoadState": "loaded", "UnitFileState": "enabled", "ActiveState": "active",
                              "BaseUnitFileState": "enabled"},
                fb.DEADLINE_TIMER: timer(fb.DEADLINE_TIMER), fb.RECHECK_TIMER: timer(fb.RECHECK_TIMER),
                fb.DEADLINE_SERVICE: service(fb.DEADLINE_SERVICE), fb.RECHECK_SERVICE: service(fb.RECHECK_SERVICE),
            },
        }
        self.state_path.write_text(json.dumps(state))
        os.symlink("/dev/null", self.etc / fb.UNIT)   # installed masked (f2 §VII.D.1.5.5)

    def host(self):
        b = str(self.base)
        return fb.Host(
            private=str(self.private), tree=str(self.tree), prod_config=f"{b}/opt/classroom-economy/.env",
            unit_dir=str(self.units), etc_unit_dir=str(self.etc), machine_id_path=f"{b}/etc/machine-id",
            host_key_path=f"{b}/etc/ssh/ssh_host_ed25519_key.pub", stdlib_root=f"{b}/usr/lib",
            unit_scan_dirs=(str(self.etc), str(self.units), f"{b}/run/systemd/system"), dbus_dirs=(str(self.dbus),),
            tools={t: str(self.bin / t) for t in ("python3", "systemctl", "ssh-keygen", "dpkg", "dpkg-query",
                                                     "getfacl", "ldd", "psql")},
            trusted_uid=os.getuid(), now=lambda: self.clock[0],
        )

    def _install_units(self):
        old = self.base / "evidence/classroom-economy.service"
        old.write_text(OLD_UNIT.format(tree=self.tree))
        template = (SRC / "cth-root-fallback.service.in").read_text()
        rendered = fb.render_unit(template, str(self.tree), [("classroom-economy.service", old.read_text())])
        (self.units / fb.UNIT).write_text(rendered)
        for name in fb.TIMER_UNITS:
            shutil.copy(SRC / name, self.units / name)

    # ---- state and tools ----------------------------------------------------------------------------------

    def state(self):
        return json.loads(self.state_path.read_text())

    def update(self, fn):
        st = self.state()
        fn(st)
        self.state_path.write_text(json.dumps(st))

    def unit(self, name):
        return self.state()["units"][name]

    def set_unit(self, name, **props):
        self.update(lambda st: st["units"][name].update(props))

    def fail(self, *calls):
        self.update(lambda st: st["fail"].extend(calls))

    def calls(self, since=0, tool=None):
        return [c for c in self.state()["calls"][since:] if tool is None or c["tool"] == tool]

    def mark(self):
        return len(self.state()["calls"])

    def systemctl(self, *args):
        """An operator's own systemctl call, through the shim."""
        import subprocess
        return subprocess.run([str(self.bin / "systemctl"), *args], capture_output=True).returncode

    def run(self, *argv):
        buf = io.StringIO()
        self.h.stdout = buf
        rc = fb.main(list(argv), self.h)
        self.outputs.append(buf.getvalue())
        return rc, buf.getvalue()

    # ---- signed documents ---------------------------------------------------------------------------------

    @staticmethod
    def write_private(path, text):
        path = Path(path)
        path.write_bytes(text.encode() if isinstance(text, str) else text)
        path.chmod(0o600)

    def allowed_signers(self, key):
        self.write_private(self.private / "allowed_signers", f'{fb.PRINCIPAL} namespaces="{fb.NAMESPACE}" fake-ed25519 {key}\n')

    @staticmethod
    def signature(data, key=APPROVER_KEY, namespace=fb.NAMESPACE):
        return "fake-sshsig " + hmac.new(key.encode(), namespace.encode() + b"\0" + data, "sha256").hexdigest() + "\n"

    def sign_file(self, path, key=APPROVER_KEY, namespace=fb.NAMESPACE):
        data = Path(path).read_bytes()
        self.write_private(str(path) + ".sig", self.signature(data, key, namespace))

    def doc(self, kind, path, key=APPROVER_KEY, sign=True, **fields):
        text = "".join(f"{k}={fields[k]}\n" for k in fb.DOC_KEYS[kind])
        self.write_private(path, text)
        if sign:
            self.sign_file(path, key)
        return Path(path)

    def sign_manifest(self, head=HEAD):
        rc, out = self.run("manifest", "--cutover-head", head)
        assert rc == 0, out
        self.sign_file(self.private / "manifest")
        return out

    def eligibility_digest(self):
        e1 = hashlib.sha256((self.private / "manifest").read_bytes()).hexdigest()
        return fb.eligibility_digest(e1, HEAD)

    _nonce = [0]

    def authorize(self, key=APPROVER_KEY, sign=True, **overrides):
        FallbackHost._nonce[0] += 1
        fields = {
            "type": "authorization", "version": "1", "machine_id": MACHINE_ID, "host_key_fingerprint": HOST_FPR,
            "unit": fb.UNIT, "incident": INCIDENT, "r_finding": "R1-startup-0001", "r_attribution": "established",
            "no_veto": fb.NO_VETO, "eligibility_digest": self.eligibility_digest(), "deadline": self.deadline_field(),
            "not_after": fb.utc(self.clock[0] + 1800), "nonce": f"nonce-{FallbackHost._nonce[0]:04d}-abcdefghijklmnop",
        }
        fields.update(overrides)
        return self.doc("authorization", self.private / "inbox/authorization", key=key, sign=sign, **fields)

    def deadline_field(self):
        p = self.private / "state/deadline"
        return p.read_text().strip() if p.exists() else "none"

    # ---- an emulated authorized start ---------------------------------------------------------------------

    def start(self):
        """The approver's sequence and systemd's start of the fallback, as f2 §VII.D.5.7 describes them.

        Emulated, not real systemd: mask the hardened unit, unmask the fallback, start. Conflicts= stops the
        hardened unit first; ExecStartPre= (gate) must pass before ExecStart=; ExecStartPost= (recorder) runs
        after the main process starts; a failure of either leaves the unit stopped.
        """
        self.systemctl("mask", fb.HARDENED)
        self.systemctl("unmask", fb.UNIT)
        self.set_unit(fb.HARDENED, ActiveState="inactive")
        self.set_unit(fb.UNIT, ActiveState="activating")
        rc, gate_out = self.run("gate")
        if rc != 0:
            self.set_unit(fb.UNIT, ActiveState="failed")
            return "gate", gate_out
        rc, rec_out = self.run("record")
        if rc != 0:
            self.set_unit(fb.UNIT, ActiveState="failed")
            return "record", gate_out + rec_out
        self.set_unit(fb.UNIT, ActiveState="active")
        return "active", gate_out + rec_out

    def stop_fallback(self):
        self.set_unit(fb.UNIT, ActiveState="inactive")

    # ---- evidence hygiene -----------------------------------------------------------------------------------

    def forbidden_strings(self):
        values = list(SECRETS.values()) + [DB_PASSWORD, DATABASE_URL]
        out = []
        for v in values:
            out += [v, hashlib.sha256(v.encode()).hexdigest(), hashlib.sha1(v.encode()).hexdigest(),
                    hashlib.md5(v.encode()).hexdigest()]
        for cfg in (self.tree / ".env", self.base / "opt/classroom-economy/.env"):
            out.append(hashlib.sha256(cfg.read_bytes()).hexdigest())
        return out

    def written_artifacts(self):
        """Everything the scripts wrote or printed: outputs, the private directory, drop-ins, units, shim argv."""
        texts = list(self.outputs)
        for root in (self.private, self.etc, self.units):
            for p in root.rglob("*"):
                if p.is_file() and not p.is_symlink():
                    texts.append(p.read_bytes().decode("utf-8", "replace"))
        texts.append(json.dumps([c["argv"] for c in self.state()["calls"]]))
        return texts


def file_mode(p):
    return stat.S_IMODE(os.lstat(p).st_mode)
