#!/usr/bin/python3 -IB
"""Drift check for the production service-account baseline: SPEC-OPS-008 B8 and B10, and the release postflight.

Implements governing text f2 (SPEC-OPS-008 §VI B8 and B10, §IX; SOP-DEP-002 §VII.A step 3 host bullet and step
10, §VII.D.4). Installed BY HAND, root-owned 0700, at /root/release-gate/drift_check.py and listed in the signed
artifact manifest it checks. This repository copy is the reviewable source, not the live file. See README.md.

Run only as `/usr/bin/python3 -I -B <this file> <command>`. Python 3.10 standard library. No environment
variable or argument changes a path, a tool or what counts as a pass. Every external tool is called by absolute
path with a fixed, minimal environment.

Commands:

  preflight SHA        on the host, before any root step of the release of SHA. Static state only: the
                       application may be running or stopped. B8, then B10: installed artifacts match the signed
                       manifest and the deployed checkout's repository copies, or, for an artifact the owner updated
                       ahead of this release (VII.D.4), the release is exactly the manifest's signed revision. Before
                       git reads the checkout as root, .git must be root-owned, unwritable by others and its config
                       must set nothing that runs a program or fetches (B9). Reports, without failing, which
                       artifacts SHA changes when SHA is already present in the checkout.
  postflight SHA       on the host, after the release of SHA restarted the service. The checkout is at SHA; B8;
                       B10 against SHA's repository copies; B1-B3 effective properties; B4 for every process in
                       the service's cgroup.
  manifest SHA         on the host: write a new, unsigned artifact manifest of what is installed now, at
                       /root/release-gate/artifacts.manifest.new, and print it. SHA is the merged revision the
                       artifacts were installed from.
  verify-manifest --repo DIR FILE
                       OFF the host, in a clean checkout: compare every repository-backed entry of FILE with the
                       file at the manifest's revision. The owner runs this before signing (§VII.D.4).

Every check fails closed. A missing tool, a failed command, empty or partial output, a parse error or an
unexpected state is ERR, never PASS, and the run exits non-zero. Output names paths, checks and results only:
no file content, no environment value and no credential-derived digest (f2 §VII.D.6). The artifact digests
printed are of reviewed repository files and units that hold no credential.

Limits: this runs on the same host, as root, as what it checks. It establishes state at the time it runs, not
between runs (f2 §VII.D.5.11.3). systemd's reporting is READ only and is confirmed by the staging rehearsal.
"""
import dataclasses
import grp
import hashlib
import os
import pwd
import re
import stat
import subprocess
import sys

SERVICE = "classroom-economy.service"
NAMESPACE = "cth-artifacts"
PRINCIPAL = "cth-artifact-approver"
MANIFEST_HEADER = "cth-artifact-manifest v1"
SUBPROCESS_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C", "LC_ALL": "C", "HOME": "/nonexistent",
                  "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_NO_LAZY_FETCH": "1",
                  "GIT_TERMINAL_PROMPT": "0"}
# Repository-config keys that make git run a program, read a path of the checkout's choosing, or fetch (a promisor
# remote fetches missing objects lazily, through core.sshCommand or a remote helper). Any of them refuses.
GIT_CONFIG_VIOLATION = re.compile(
    r"core\.(hookspath|fsmonitor|sshcommand|gitproxy|pager|editor|askpass|alternaterefscommand)|filter\..*|diff\..*\.textconv"
    r"|uploadpack\..*|include\..*|includeif\..*|extensions\..*|remote\..*\.(promisor|partialclonefilter|uploadpack|vcs)"
    r"|url\..*|protocol\..*|credential\..*|http\..*|gpg\..*", re.IGNORECASE)
SHA_RE = re.compile(r"[0-9a-f]{40}")
HEX64_RE = re.compile(r"[0-9a-f]{64}")
PATH_RE = re.compile(r"/[A-Za-z0-9._/@+-]*")
REPO_PATH_RE = re.compile(r"[A-Za-z0-9._/@+-]+")
SAFE_OUT = re.compile(r"[A-Za-z0-9_.@+:;/=<>,()\[\] #%~'-]*")
ZERO_CAP = "0" * 16
NOLOGIN_SHELLS = ("/usr/sbin/nologin", "/sbin/nologin", "/bin/false", "/usr/bin/false")
FORBIDDEN_GROUPS = ("sudo", "adm", "postgres")


@dataclasses.dataclass(frozen=True)
class Artifact:
    installed: str
    repo: str          # "-" when the installed file is rendered, not copied (verified against the manifest only)
    owner: str
    group: str
    mode: int
    required: bool     # an optional artifact is listed in the manifest exactly when it is installed


# Every hand-installed artifact (f2 §VII.D.4). Changing this list changes what the manifest must cover.
ARTIFACTS = (
    Artifact("/usr/local/lib/systemd/system/classroom-economy.service", "infra/production/classroom-economy.service",
             "root", "root", 0o644, True),
    Artifact("/root/release-gate/guarded-deploy.sh", "infra/release-gate/guarded-deploy.sh", "root", "root", 0o700, True),
    Artifact("/root/release-gate/guarded-ci.sh", "infra/release-gate/guarded-ci.sh", "root", "root", 0o700, True),
    Artifact("/root/release-gate/guarded-docs.sh", "infra/release-gate/guarded-docs.sh", "root", "root", 0o700, True),
    Artifact("/root/release-gate/docs_publish.py", "infra/release-gate/docs_publish.py", "root", "root", 0o700, True),
    Artifact("/root/release-gate/drift_check.py", "infra/release-gate/drift_check.py", "root", "root", 0o700, True),
    # Root fallback (§VII.D.5.7): installed at the cutover, uninstalled at formal acceptance.
    Artifact("/root/cth-fallback/bin/cth_fallback.py", "infra/root-fallback/cth_fallback.py", "root", "root", 0o700, False),
    Artifact("/usr/local/lib/systemd/system/cth-root-fallback.service", "-", "root", "root", 0o644, False),
    Artifact("/usr/local/lib/systemd/system/cth-fallback-deadline.timer", "infra/root-fallback/cth-fallback-deadline.timer",
             "root", "root", 0o644, False),
    Artifact("/usr/local/lib/systemd/system/cth-fallback-deadline.service", "infra/root-fallback/cth-fallback-deadline.service",
             "root", "root", 0o644, False),
    Artifact("/usr/local/lib/systemd/system/cth-fallback-recheck.timer", "infra/root-fallback/cth-fallback-recheck.timer",
             "root", "root", 0o644, False),
    Artifact("/usr/local/lib/systemd/system/cth-fallback-recheck.service", "infra/root-fallback/cth-fallback-recheck.service",
             "root", "root", 0o644, False),
)

ARTIFACTS_BY_PATH = {a.installed: a for a in ARTIFACTS}

# SPEC-OPS-008 §VI B1-B3 and B5, as `systemctl show` reports them. Hardcoded, not read from the unit file, so a
# repository change to the unit cannot weaken what this check requires (weakening is a SPEC amendment, §X).
EFFECTIVE = {
    "User": "cthapp", "Group": "cthapp", "SupplementaryGroups": "cth-student-setup",
    "NoNewPrivileges": "yes", "ProtectSystem": "strict", "ProtectHome": "yes", "PrivateTmp": "yes",
    "PrivateDevices": "yes", "PrivateIPC": "yes", "UMask": "0077", "LimitCORE": "0", "CapabilityBoundingSet": "",
    "StateDirectory": "classroom-economy", "StateDirectoryMode": "0700", "ReadWritePaths": "",
}


class Fail(Exception):
    """A check did not pass. `check` names it; `reason` is printable."""

    def __init__(self, check, reason):
        super().__init__(f"{check}: {reason}")
        self.check, self.reason = check, reason


@dataclasses.dataclass
class Host:
    """Every path, tool and lookup, fixed for production. Tests build their own; nothing else changes these."""
    root: str = ""                                   # prefix for every installed path (tests only)
    gate_dir: str = "/root/release-gate"
    app_dir: str = "/opt/classroom-economy"
    unit_dir: str = "/usr/local/lib/systemd/system"
    unit_scan_dirs: tuple = ("/etc/systemd/system", "/run/systemd/system", "/run/systemd/transient",
                             "/run/systemd/generator", "/run/systemd/generator.early", "/run/systemd/generator.late",
                             "/etc/systemd/system.control", "/run/systemd/system.control",
                             "/usr/local/lib/systemd/system", "/lib/systemd/system", "/usr/lib/systemd/system")
    cgroup: str = "/sys/fs/cgroup/system.slice/classroom-economy.service"
    proc: str = "/proc"
    tools: dict = dataclasses.field(default_factory=lambda: {
        "systemctl": "/usr/bin/systemctl", "ssh-keygen": "/usr/bin/ssh-keygen", "getfacl": "/usr/bin/getfacl",
        "git": "/usr/bin/git",
    })
    getpwnam: object = pwd.getpwnam
    getgrnam: object = grp.getgrnam
    getgrall: object = grp.getgrall
    user_name: object = lambda uid: pwd.getpwuid(uid).pw_name
    group_name: object = lambda gid: grp.getgrgid(gid).gr_name
    signers_uid: int = 0
    trusted_uid: int = 0
    stdout: object = None

    def p(self, path):
        return self.root + path

    @property
    def manifest(self):
        return self.p(self.gate_dir + "/artifacts.manifest")

    @property
    def signers(self):
        return self.p(self.gate_dir + "/artifact_signers")


# ---- output ---------------------------------------------------------------------------------------------------

def say(h, text):
    print(text if SAFE_OUT.fullmatch(text) else "<withheld:unsafe-line>", file=h.stdout or sys.stdout, flush=True)


# ---- tools ----------------------------------------------------------------------------------------------------

def run(h, name, *args, stdin=b"", cwd="/"):
    path = h.tools.get(name, "")
    if not path.startswith("/") or not os.path.isfile(path) or not os.access(path, os.X_OK):
        raise Fail("tool", f"required tool {name} missing")
    try:
        r = subprocess.run([path, *args], input=stdin, capture_output=True, timeout=120, env=dict(SUBPROCESS_ENV), cwd=cwd,
                           check=False)
    except (OSError, subprocess.SubprocessError):
        raise Fail("tool", f"{name} could not be run") from None
    return r.returncode, r.stdout


def git(h, *args):
    """Read-only git in the deployed checkout. Hooks, fsmonitor, filters and textconv never run for these reads."""
    rc, out = run(h, "git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                  "-c", "protocol.allow=never", "-c", "core.sshCommand=/bin/false", "-c", f"safe.directory={h.p(h.app_dir)}", "-C", h.p(h.app_dir), *args)
    return rc, out


def show(h, unit, props):
    args = ["show", unit, "-p", "Id"]
    for p in props:
        args += ["-p", p]
    rc, out = run(h, "systemctl", *args)
    if rc != 0:
        raise Fail("systemd", f"systemctl show {unit} failed")
    got = {}
    for ln in out.decode("utf-8", "replace").splitlines():
        k, sep, v = ln.partition("=")
        if sep and re.fullmatch(r"[A-Za-z]{1,40}", k):
            got[k] = v
    if got.get("Id") != unit or any(p not in got for p in props):
        raise Fail("systemd", f"systemctl show {unit} returned no usable output")
    return got


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def read_regular(path, check, limit=1 << 24):
    """A regular file's bytes, opened without following a final symlink."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        raise Fail(check, f"{path} is missing") from None
    except OSError:
        raise Fail(check, f"{path} cannot be opened (a symlink or unreadable)") from None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise Fail(check, f"{path} is not a regular file")
        data = f.read(limit + 1)
    if len(data) > limit:
        raise Fail(check, f"{path} is too large")
    return st, data


def has_extended_acl(h, path, check):
    rc, out = run(h, "getfacl", "-s", "-p", "--", path)
    if rc != 0:
        raise Fail(check, f"getfacl failed on {path}")
    return any(ln.startswith("# file: ") for ln in out.decode("utf-8", "replace").splitlines())


# ---- B8: one fragment, no drop-ins ------------------------------------------------------------------------------

def check_b8(h):
    fragment = h.unit_dir + "/" + SERVICE
    got = show(h, SERVICE, ["FragmentPath", "DropInPaths", "NeedDaemonReload", "LoadState"])
    if got["LoadState"] != "loaded":
        raise Fail("B8", f"{SERVICE} LoadState is {got['LoadState'] or 'empty'}, not loaded")
    if got["FragmentPath"] != fragment:
        raise Fail("B8", f"{SERVICE} loads from {got['FragmentPath'] or 'nothing'}, not {fragment}")
    if got["DropInPaths"].strip():
        raise Fail("B8", f"{SERVICE} has drop-ins loaded: {got['DropInPaths'].strip()}")
    if got["NeedDaemonReload"] != "no":
        raise Fail("B8", f"{SERVICE} on disk differs from what systemd loaded (NeedDaemonReload={got['NeedDaemonReload']})")
    # On disk too: a drop-in or second copy that systemd has not loaded yet still loads at the next reload or boot.
    found = []
    for d in h.unit_scan_dirs:
        for name in (SERVICE, SERVICE + ".d", "service.d"):
            path = d + "/" + name
            if os.path.lexists(h.p(path)) and path != fragment:
                found.append(path)
    if found:
        raise Fail("B8", "other unit files or drop-in directories exist: " + " ".join(sorted(found)))


# ---- B10: artifacts ----------------------------------------------------------------------------------------------

def parse_manifest(data, check="B10"):
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        raise Fail(check, "the manifest is not ASCII") from None
    lines = text.split("\n")
    if lines[-1] != "" or len(lines) < 3 or lines[0] != MANIFEST_HEADER:
        raise Fail(check, "the manifest header does not parse")
    rev = lines[1].split(" ")
    if len(rev) != 2 or rev[0] != "revision" or not SHA_RE.fullmatch(rev[1]):
        raise Fail(check, "the manifest revision line does not parse")
    entries = {}
    for ln in lines[2:-1]:
        f = ln.split(" ")
        if (len(f) != 6 or f[0] != "artifact" or not PATH_RE.fullmatch(f[1])
                or not (f[2] == "-" or REPO_PATH_RE.fullmatch(f[2])) or not re.fullmatch(r"[a-z_][a-z0-9_-]*:[a-z_][a-z0-9_-]*", f[3])
                or not re.fullmatch(r"0[0-7]{3}", f[4]) or not HEX64_RE.fullmatch(f[5])):
            raise Fail(check, "a manifest line does not parse")
        if f[1] in entries:
            raise Fail(check, f"the manifest lists {f[1]} twice")
        entries[f[1]] = {"repo": f[2], "owner": f[3], "mode": f[4], "sha256": f[5]}
    known = {a.installed: a for a in ARTIFACTS}
    for path, e in entries.items():
        a = known.get(path)
        if a is None:
            raise Fail(check, f"the manifest lists {path}, which is not a known artifact")
        if (e["repo"], e["owner"], e["mode"]) != (a.repo, f"{a.owner}:{a.group}", f"{a.mode:04o}"):
            raise Fail(check, f"the manifest's source, owner or mode for {path} is not the required one")
    for a in ARTIFACTS:
        if a.required and a.installed not in entries:
            raise Fail(check, f"the manifest does not list {a.installed}")
    return rev[1], entries


def verify_signature(h, data):
    st, _ = read_regular(h.signers, "B10", 1 << 16)
    if st.st_uid != h.signers_uid or stat.S_IMODE(st.st_mode) & 0o077:
        raise Fail("B10", "the artifact allowed-signers file is not root-only")
    read_regular(h.manifest + ".sig", "B10", 1 << 16)
    rc, _ = run(h, "ssh-keygen", "-Y", "verify", "-f", h.signers, "-I", PRINCIPAL, "-n", NAMESPACE,
                "-s", h.manifest + ".sig", stdin=data)
    if rc != 0:
        raise Fail("B10", "the artifact manifest's signature does not verify against the allowed-signers file")


def installed_state(h, a, check="B10"):
    """(sha256, 'owner:group', '0mode') of one installed artifact; refuses an extended ACL or a symlink."""
    st, data = read_regular(h.p(a.installed), check)
    try:
        owner = f"{h.user_name(st.st_uid)}:{h.group_name(st.st_gid)}"
    except KeyError:
        raise Fail(check, f"{a.installed} has an owner or group with no name") from None
    if has_extended_acl(h, h.p(a.installed), check):
        raise Fail(check, f"{a.installed} has an extended ACL")
    return sha256_bytes(data), owner, f"{stat.S_IMODE(st.st_mode):04o}"


def check_b10_manifest(h):
    """Installed artifacts match the owner-signed approved manifest. Returns the manifest entries."""
    _, data = read_regular(h.manifest, "B10", 1 << 20)
    verify_signature(h, data)
    revision, entries = parse_manifest(data)
    for a in ARTIFACTS:
        present = os.path.lexists(h.p(a.installed))
        if a.installed not in entries:
            if present:
                raise Fail("B10", f"{a.installed} is installed but not in the signed manifest")
            continue
        if not present:
            raise Fail("B10", f"{a.installed} is in the signed manifest but not installed")
        digest, owner, mode = installed_state(h, a)
        e = entries[a.installed]
        if owner != e["owner"] or mode != e["mode"]:
            raise Fail("B10", f"{a.installed} is {owner} {mode}, the manifest says {e['owner']} {e['mode']}")
        if digest != e["sha256"]:
            raise Fail("B10", f"{a.installed} does not match the signed manifest")
    return revision, entries


def repo_blob_digest(h, revision, repo_path, missing_ok=False):
    """sha256 of a file at a revision of the checkout. None when it is not there and `missing_ok`."""
    rc, out = git(h, "cat-file", "blob", f"{revision}:{repo_path}")
    if rc != 0:
        if missing_ok:
            return None
        raise Fail("B10", f"{repo_path} is not in the checkout at {revision}")
    return sha256_bytes(out)


def check_checkout(h):
    """Before git reads the checkout as root: .git is root-owned, not writable by anyone else, holds no symlink, and
    its config sets nothing that runs a program or fetches (SPEC-OPS-008 B9). Runs before any other git call."""
    top = h.p(h.app_dir + "/.git")
    try:
        st = os.lstat(top)
    except OSError:
        raise Fail("B9", "the deployed checkout has no .git directory") from None
    if not stat.S_ISDIR(st.st_mode):
        raise Fail("B9", "the deployed checkout's .git is not a directory")

    def onerror(err):
        raise Fail("B9", "the deployed checkout's .git cannot be read")
    entries = [top]
    for dirpath, dirs, files in os.walk(top, onerror=onerror):
        entries += [os.path.join(dirpath, x) for x in dirs + files]
    for path in entries:
        s = os.lstat(path)
        if stat.S_ISLNK(s.st_mode):
            raise Fail("B9", f"{path[len(h.root):]} is a symlink")
        if s.st_uid != h.trusted_uid or stat.S_IMODE(s.st_mode) & 0o022:
            raise Fail("B9", f"{path[len(h.root):]} is not owned by root or is group- or world-writable")
    rc, out = run(h, "git", "config", "--file", top + "/config", "--name-only", "--list")
    if rc != 0:
        raise Fail("B9", "the deployed checkout's git config cannot be read")
    bad = sorted(n for n in out.decode("utf-8", "replace").split() if GIT_CONFIG_VIOLATION.fullmatch(n))
    if bad:
        raise Fail("B9", "the deployed checkout's git config sets " + " ".join(bad))


def deployed_head(h):
    rc, out = git(h, "rev-parse", "--verify", "HEAD^{commit}")
    head = out.decode("ascii", "replace").strip()
    if rc != 0 or not SHA_RE.fullmatch(head):
        raise Fail("B10", "the deployed checkout's HEAD cannot be read")
    return head


def check_b10_repo(h, entries, revision, approved=None, candidate=None):
    """Every repository-backed artifact matches the repository copy at `revision`.

    At preflight, `revision` is the deployed revision. An artifact that differs from it is accepted only as an
    approved transition: the owner installed it from the signed manifest's revision `approved` and verified it
    there off-host (VII.D.4), and the release being made is exactly that revision. Returns the transitioning paths.
    """
    pending = []
    for a in ARTIFACTS:
        # An artifact the deployed revision does not have yet (a new one) differs from it, so it too can only pass
        # as an approved transition.
        if (a.installed in entries and a.repo != "-"
                and entries[a.installed]["sha256"] != repo_blob_digest(h, revision, a.repo, missing_ok=approved is not None)):
            pending.append(a.installed)
    if pending and (approved is None or candidate != approved):
        raise Fail("B10", f"{pending[0]} differs from {ARTIFACTS_BY_PATH[pending[0]].repo} at {revision}"
                          + (f", and the release is not the manifest's approved revision {approved}" if approved else "")
                          + "; install it through the artifact-update procedure (SOP-DEP-002 VII.D.4)")
    return pending


def candidate_changes(h, entries, sha):
    """Artifacts the candidate release changes, when the candidate is already in the checkout. Never a failure."""
    rc, _ = git(h, "cat-file", "-e", f"{sha}^{{commit}}")
    if rc != 0:
        return None
    changed = []
    for a in ARTIFACTS:
        if a.installed in entries and a.repo != "-":
            rc, out = git(h, "cat-file", "blob", f"{sha}:{a.repo}")
            if rc != 0 or sha256_bytes(out) != entries[a.installed]["sha256"]:
                changed.append(a.installed)
    return changed


# ---- B1-B5: effective properties and process identity -------------------------------------------------------------

def check_account(h):
    try:
        pw = h.getpwnam("cthapp")
        setup_gid = h.getgrnam("cth-student-setup").gr_gid
        groups = list(h.getgrall())
    except KeyError:
        raise Fail("B1", "the cthapp account or the cth-student-setup group does not exist") from None
    if pw.pw_uid == 0 or pw.pw_uid >= 1000:
        raise Fail("B1", "cthapp is not a system account")
    if pw.pw_shell not in NOLOGIN_SHELLS:
        raise Fail("B1", f"cthapp has a login shell ({pw.pw_shell})")
    for g in groups:
        if g.gr_name in FORBIDDEN_GROUPS and ("cthapp" in g.gr_mem or g.gr_gid == pw.pw_gid):
            raise Fail("B1", f"cthapp is a member of {g.gr_name}")
    return pw.pw_uid, pw.pw_gid, setup_gid


def check_properties(h):
    got = show(h, SERVICE, ["ActiveState"] + list(EFFECTIVE))
    if got["ActiveState"] != "active":
        raise Fail("B3", f"{SERVICE} is {got['ActiveState'] or 'not reported'}, not active")
    for k, want in EFFECTIVE.items():
        if got[k].strip() != want:
            raise Fail("B5" if k in ("StateDirectory", "StateDirectoryMode", "ReadWritePaths") else "B3",
                       f"{k} is {got[k].strip() or 'empty'}, required {want or 'empty'}")


def parse_status(text):
    f = {}
    for line in text.splitlines():
        k, sep, v = line.partition(":")
        if sep:
            f[k.strip()] = v.strip()
    out = {}
    for k in ("Uid", "Gid"):
        parts = f.get(k, "").split()
        if len(parts) != 4 or not all(p.isdigit() for p in parts):
            raise ValueError(k)
        out[k] = tuple(int(p) for p in parts)
    if "Groups" not in f or not all(p.isdigit() for p in f["Groups"].split()):
        raise ValueError("Groups")
    out["Groups"] = {int(p) for p in f["Groups"].split()}
    for k in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"):
        if not re.fullmatch(r"[0-9a-f]{16}", f.get(k, "")):
            raise ValueError(k)
        out[k] = f[k]
    if f.get("NoNewPrivs") not in ("0", "1"):
        raise ValueError("NoNewPrivs")
    out["NoNewPrivs"] = f["NoNewPrivs"]
    return out


def cgroup_pids(h):
    pids = set()
    base = h.p(h.cgroup)
    if not os.path.isdir(base):
        raise Fail("B4", f"{h.cgroup} does not exist")
    for dirpath, _, files in os.walk(base):
        if "cgroup.procs" in files:
            try:
                with open(os.path.join(dirpath, "cgroup.procs")) as f:
                    text = f.read()
            except OSError:
                raise Fail("B4", "a cgroup.procs file cannot be read") from None
            for ln in text.split():
                if not ln.isdigit():
                    raise Fail("B4", "a cgroup.procs file does not parse")
                pids.add(int(ln))
    return sorted(pids)


def check_processes(h, uid, gid, setup_gid):
    checked = 0
    for pid in cgroup_pids(h):
        try:
            with open(h.p(f"{h.proc}/{pid}/status")) as f:
                text = f.read()
        except FileNotFoundError:
            continue   # exited between the two reads
        except OSError:
            raise Fail("B4", f"process {pid}'s status cannot be read") from None
        try:
            st = parse_status(text)
        except ValueError as e:
            raise Fail("B4", f"process {pid}'s status does not parse ({e})") from None
        if st["Uid"] != (uid,) * 4 or st["Gid"] != (gid,) * 4:
            raise Fail("B4", f"process {pid} does not run as cthapp in every uid and gid field")
        if st["Groups"] - {gid} != {setup_gid}:
            raise Fail("B4", f"process {pid}'s supplementary groups are not exactly cth-student-setup")
        for k in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"):
            if st[k] != ZERO_CAP:
                raise Fail("B4", f"process {pid} has {k}={st[k]}")
        if st["NoNewPrivs"] != "1":
            raise Fail("B4", f"process {pid} has NoNewPrivs={st['NoNewPrivs']}")
        checked += 1
    if checked == 0:
        raise Fail("B4", f"no process found in {h.cgroup}")
    return checked


# ---- commands -----------------------------------------------------------------------------------------------------

def _sha(arg):
    sha = (arg or "").lower()
    if not SHA_RE.fullmatch(sha):
        raise Fail("usage", "SHA must be a full 40-character commit SHA")
    return sha


def cmd_preflight(h, sha):
    sha = _sha(sha)
    check_b8(h)
    say(h, "drift-check: preflight B8 PASS")
    revision, entries = check_b10_manifest(h)
    check_checkout(h)
    head = deployed_head(h)
    pending = check_b10_repo(h, entries, head, approved=revision, candidate=sha)
    say(h, f"drift-check: preflight B10 PASS (installed artifacts match the signed manifest and the checkout at {head})")
    if pending:
        say(h, "drift-check: preflight note: approved artifact transition to " + sha + ": " + " ".join(pending)
            + " installed from the signed manifest's revision ahead of the release; the postflight checks them against it")
    changed = candidate_changes(h, entries, sha)
    if changed is None:
        say(h, f"drift-check: preflight note: {sha} is not in the checkout yet; its artifact changes were not checked")
    elif changed:
        say(h, f"drift-check: preflight note: {sha} changes " + " ".join(changed)
            + "; the postflight fails until each is installed through the artifact-update procedure (VII.D.4)")
    else:
        say(h, f"drift-check: preflight note: {sha} changes no hand-installed artifact")
    say(h, f"drift-check: preflight PASS for {sha}")


def cmd_postflight(h, sha):
    sha = _sha(sha)
    check_checkout(h)
    head = deployed_head(h)
    if head != sha:
        raise Fail("release", f"the checkout is at {head}, not {sha}")
    check_b8(h)
    say(h, "drift-check: postflight B8 PASS")
    _, entries = check_b10_manifest(h)
    check_b10_repo(h, entries, sha)
    say(h, f"drift-check: postflight B10 PASS (installed artifacts match the signed manifest and {sha})")
    uid, gid, setup_gid = check_account(h)
    check_properties(h)
    say(h, "drift-check: postflight B1-B3 B5 PASS (account and effective properties)")
    n = check_processes(h, uid, gid, setup_gid)
    say(h, f"drift-check: postflight B4 PASS ({n} processes)")
    say(h, f"drift-check: postflight PASS for {sha}")


def build_manifest(h, sha):
    lines = [MANIFEST_HEADER, f"revision {sha}"]
    for a in ARTIFACTS:
        if not os.path.lexists(h.p(a.installed)):
            if a.required:
                raise Fail("manifest", f"{a.installed} is not installed")
            continue
        digest, owner, mode = installed_state(h, a, "manifest")
        if owner != f"{a.owner}:{a.group}" or mode != f"{a.mode:04o}":
            raise Fail("manifest", f"{a.installed} is {owner} {mode}, required {a.owner}:{a.group} {a.mode:04o}")
        lines.append(f"artifact {a.installed} {a.repo} {owner} {mode} {digest}")
    return ("\n".join(lines) + "\n").encode("ascii")


def cmd_manifest(h, sha):
    sha = _sha(sha)
    data = build_manifest(h, sha)
    path = h.manifest + ".new"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    for ln in data.decode("ascii").splitlines():
        say(h, ln)
    say(h, f"drift-check: manifest written to {h.gate_dir}/artifacts.manifest.new (sha256 {sha256_bytes(data)})")


def cmd_verify_manifest(h, repo, path):
    """Off the host: every repository-backed entry equals the file at the manifest's revision in REPO."""
    try:
        with open(path, "rb") as f:
            data = f.read(1 << 20)
    except OSError:
        raise Fail("verify", f"{path} cannot be read") from None
    revision, entries = parse_manifest(data, "verify")
    vh = dataclasses.replace(h, app_dir=os.path.abspath(repo), root="")
    unverified = []
    for a in ARTIFACTS:
        e = entries.get(a.installed)
        if e is None:
            continue
        if a.repo == "-":
            unverified.append(a.installed)
            continue
        if e["sha256"] != repo_blob_digest(vh, revision, a.repo):
            raise Fail("verify", f"{a.installed} does not match {a.repo} at {revision}")
        say(h, f"drift-check: verify {a.installed} matches {a.repo} at {revision}")
    for p in unverified:
        say(h, f"drift-check: verify note: {p} is rendered, not copied; compare its digest with the rendered file by hand")
    say(h, f"drift-check: verify PASS for {revision} (sha256 {sha256_bytes(data)})")


def main(argv, h=None):
    h = h or Host()
    args = list(argv)
    try:
        if len(args) == 2 and args[0] == "preflight":
            cmd_preflight(h, args[1])
        elif len(args) == 2 and args[0] == "postflight":
            cmd_postflight(h, args[1])
        elif len(args) == 2 and args[0] == "manifest":
            cmd_manifest(h, args[1])
        elif len(args) == 4 and args[0] == "verify-manifest" and args[1] == "--repo":
            cmd_verify_manifest(h, args[2], args[3])
        else:
            raise Fail("usage", "preflight SHA | postflight SHA | manifest SHA | verify-manifest --repo DIR FILE")
    except Fail as e:
        phase = args[0] if args else "usage"
        say(h, f"drift-check: {phase} FAIL {e.check}: {e.reason}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
