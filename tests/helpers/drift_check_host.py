"""A fake production host for infra/release-gate/drift_check.py (SPEC-OPS-008 B8 and B10, governing text f2).

Installed artifacts, the deployed checkout, /proc and the service's cgroup are real files under a temporary
directory. The checkout is a real git repository. systemctl, ssh-keygen and getfacl are shims: small Python
scripts that answer from a JSON state file. No shim reaches a real systemd, a network or a real key.

Signatures: ssh-keygen is not installed everywhere these tests run, so the shim's `-Y verify` is a stand-in (an
HMAC over namespace and data, keyed by the allowed-signers entry). It checks what drift_check.py relies on:
principal, namespace, key and exact bytes.
"""
import collections
import hashlib
import hmac
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("drift_check", ROOT / "infra/release-gate/drift_check.py")
dc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dc)

APPROVER_KEY = "artifact-approver-key-1"
CTHAPP_UID, CTHAPP_GID, SETUP_GID = 998, 998, 997
Pw = collections.namedtuple("Pw", "pw_name pw_uid pw_gid pw_shell")
Gr = collections.namedtuple("Gr", "gr_name gr_gid gr_mem")

SHIM = r'''#!@PYTHON@
import hashlib, hmac, json, os, sys
STATE = @STATE@
TOOL = os.path.basename(sys.argv[0])
args = sys.argv[1:]
with open(STATE) as f:
    st = json.load(f)
if TOOL == "systemctl" and args[0] == "show":
    unit = args[1]
    props = st["units"].get(unit, {})
    out = []
    for i, a in enumerate(args):
        if a == "-p":
            p = args[i + 1]
            out.append(f"Id={unit}" if p == "Id" else f"{p}={props.get(p, '')}")
    sys.stdout.write("\n".join(out) + "\n")
    sys.exit(0)
if TOOL == "getfacl":
    for p in args:
        if p in st["acl"]:
            sys.stdout.write(f"# file: {p}\nuser:mallory:rw-\n\n")
    sys.exit(0)
if TOOL == "ssh-keygen" and args[:2] == ["-Y", "verify"]:
    opt = {args[i]: args[i + 1] for i in range(2, len(args) - 1, 2)}
    data = sys.stdin.buffer.read()
    sig = open(opt["-s"]).read().strip()
    for ln in open(opt["-f"]).read().splitlines():
        principal, ns, key = ln.split(" ")
        if principal == opt["-I"] and ns == f'namespaces="{opt["-n"]}"':
            want = hmac.new(key.encode(), opt["-n"].encode() + b"\0" + data, hashlib.sha256).hexdigest()
            if hmac.compare_digest(sig, "SIG:" + want):
                sys.exit(0)
    sys.exit(255)
sys.exit(2)
'''


def signature(data, key=APPROVER_KEY, namespace=dc.NAMESPACE):
    return "SIG:" + hmac.new(key.encode(), namespace.encode() + b"\0" + data, hashlib.sha256).hexdigest() + "\n"


class DriftHost:
    def __init__(self, tmp):
        self.tmp = Path(tmp).resolve()
        self.root = self.tmp / "host"
        self.state_path = self.tmp / "state.json"
        self.state = {"units": {}, "acl": []}
        self.uid, self.gid = os.getuid(), os.getgid()
        self.out = io.StringIO()
        self.passwd = {"cthapp": Pw("cthapp", CTHAPP_UID, CTHAPP_GID, "/usr/sbin/nologin")}
        self.groups = {"cthapp": Gr("cthapp", CTHAPP_GID, []), "cth-student-setup": Gr("cth-student-setup", SETUP_GID, ["cthapp"]),
                       "sudo": Gr("sudo", 27, []), "adm": Gr("adm", 4, []), "postgres": Gr("postgres", 120, [])}
        bindir = self.tmp / "bin"
        bindir.mkdir()
        tools = {}
        for name in ("systemctl", "ssh-keygen", "getfacl"):
            p = bindir / name
            p.write_text(SHIM.replace("@PYTHON@", sys.executable).replace("@STATE@", repr(str(self.state_path))))
            p.chmod(0o755)
            tools[name] = str(p)
        tools["git"] = shutil.which("git")
        self.h = dc.Host(root=str(self.root), tools=tools, stdout=self.out,
                         getpwnam=lambda n: self.passwd[n], getgrnam=lambda n: self.groups[n],
                         getgrall=lambda: list(self.groups.values()),
                         user_name=lambda u: "root" if u == self.uid else "other",
                         group_name=lambda g: "root" if g == self.gid else "other",
                         signers_uid=self.uid, trusted_uid=self.uid)
        self.checkout = self.path(self.h.app_dir)
        self.checkout.mkdir(parents=True)
        self.git("init", "-q")
        for a in dc.ARTIFACTS:
            if a.repo != "-":
                f = self.checkout / a.repo
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(f"reviewed copy of {a.repo}\n")
        self.sha = self.commit("release")
        for a in dc.ARTIFACTS:
            if a.required:
                self.install(a)
        self.path(self.h.unit_dir + "/" + dc.SERVICE).parent.mkdir(parents=True, exist_ok=True)
        self.state["units"][dc.SERVICE] = {"LoadState": "loaded", "ActiveState": "active",
                                           "FragmentPath": self.h.unit_dir + "/" + dc.SERVICE, "DropInPaths": "",
                                           "NeedDaemonReload": "no", **dc.EFFECTIVE}
        self.save()
        self.write_signers()
        self.sign_manifest()
        self.processes = {}
        self.add_process(101)
        self.add_process(102)

    # ---- filesystem -----------------------------------------------------------------------------------------
    def path(self, p):
        return Path(str(self.root) + p)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.checkout), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)
        return self.git("rev-parse", "HEAD")

    def install(self, a, content=None):
        dst = self.path(a.installed)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if content is None:
            content = (self.checkout / a.repo).read_text() if a.repo != "-" else "rendered fallback unit\n"
        dst.write_text(content)
        dst.chmod(a.mode)
        return dst

    def artifact(self, installed):
        return next(a for a in dc.ARTIFACTS if a.installed == installed)

    def save(self):
        self.state_path.write_text(json.dumps(self.state))

    # ---- signing --------------------------------------------------------------------------------------------
    def write_signers(self, key=APPROVER_KEY, principal=dc.PRINCIPAL, namespace=dc.NAMESPACE, mode=0o600):
        p = Path(self.h.signers)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f'{principal} namespaces="{namespace}" {key}\n')
        p.chmod(mode)

    def manifest_bytes(self, revision=None):
        return dc.build_manifest(self.h, revision or self.sha)

    def sign_manifest(self, data=None, key=APPROVER_KEY, namespace=dc.NAMESPACE):
        data = self.manifest_bytes() if data is None else data
        Path(self.h.manifest).write_bytes(data)
        Path(self.h.manifest + ".sig").write_text(signature(data, key, namespace))
        return data

    # ---- processes ------------------------------------------------------------------------------------------
    def add_process(self, pid, uid=CTHAPP_UID, gid=CTHAPP_GID, groups=(SETUP_GID,), caps="0" * 16, nnp="1", text=None):
        cg = self.path(self.h.cgroup)
        cg.mkdir(parents=True, exist_ok=True)
        self.processes[pid] = True
        (cg / "cgroup.procs").write_text("".join(f"{p}\n" for p in self.processes))
        d = self.path(f"{self.h.proc}/{pid}")
        d.mkdir(parents=True, exist_ok=True)
        if text is None:
            text = (f"Name:\tgunicorn\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\nGid:\t{gid}\t{gid}\t{gid}\t{gid}\n"
                    f"Groups:\t{' '.join(str(g) for g in groups)}\nNoNewPrivs:\t{nnp}\n"
                    + "".join(f"{k}:\t{caps}\n" for k in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb")))
        (d / "status").write_text(text)

    # ---- running ----------------------------------------------------------------------------------------------
    def run(self, *argv):
        self.out.seek(0)
        self.out.truncate()
        rc = dc.main(list(argv), self.h)
        return rc, self.out.getvalue()
