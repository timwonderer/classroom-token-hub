#!/usr/bin/python3 -IB
"""Root fallback: start gate, activation recorder, continuing check and operator procedures.

Implements SOP-DEP-002 §VII.D.5 as approved in governing text f2 (§VII.D.1.4, §VII.D.5.6, §VII.D.5.7,
§VII.D.5.9, §VII.D.5.10.3, §VII.D.5.11, §VII.D.6). Installed BY HAND, root-owned 0700, at
/root/cth-fallback/bin/cth_fallback.py and listed in the signed fallback environment manifest (E1). This
repository copy is the reviewable source, not the live file. See README.md in this directory.

Run only as `/usr/bin/python3 -I -B <this file> <command>`: Python 3.10 standard library, no imports from the
preserved tree, no environment variable or argument changes a path, a tool or the clock. Every external tool
is called by absolute path with a fixed, minimal environment.

Commands (all fail closed: any missing tool, empty or partial output, parse error or unexpected state refuses,
and nothing here ever passes on a doubt):

  manifest --cutover-head REV    write the E1 manifest to the private directory; print its digest
  eligibility                    run E1-E3 and E5 now; print digests and E3 per-variable status
  gate                           ExecStartPre= of cth-root-fallback.service: checks 1-7, then the check mode
  record                         ExecStartPost=: anchor once, arm and verify both timers, re-mask the unit
  check                          the 5-minute continuing check; any failure stops and masks the fallback
  expire                         the deadline timer's action: stop and mask the fallback
  extend FILE                    apply a signed deadline extension to every layer, then read each back
  layers                         print the three deadline layers and the one that governs
  revoke FILE                    a signed revocation: stop and mask
  stop --class S|D|U|H|R         the approver's immediate stop and mask (f2 §VII.D.5.11.4)
  accept FILE                    formal acceptance: remove the incident marker, mask and uninstall the unit
  render-unit --tree DIR --unit FILE [--dropin FILE ...]
                                 render the fallback unit from the preserved unit, after allowlist validation

Automation here only stops and masks units. It never changes Cloudflare Access, never calls the network
(other than the database checks E2/E3 make with the preserved runtime's own DATABASE_URL), holds no API
credential and never powers anything off. Closing and reopening Access is always a manual operator action.

Evidence (§VII.D.6): nothing this program writes or prints contains a credential value or a digest derived
from one. E3 compares in memory only and reports, per variable name, match, mismatch or missing. The runtime
configuration file enters the manifest by path, owner, mode and ACL only, never by size or content digest.
Host identifiers, the authorizations, the nonce log, the full manifest and the E3 results stay in the
root-only private directory and are never printed by the gate, recorder or check (the journal is not
root-only).

Limits, stated as f2 states them: this enforcement runs on the same host as the root process it bounds, and
a compromised root process can disable it [OD-20]. The continuing check establishes integrity at each check,
not between checks. systemd's own behavior (ExecStartPre=/ExecStartPost= ordering, masking a running unit,
timers across a reboot, daemon-reload during a start) is READ only and is confirmed by the staging failure
injections of §VII.D.1.8, not by the repository tests.
"""
import calendar
import contextlib
import dataclasses
import fcntl
import glob
import hashlib
import hmac
import os
import re
import stat
import subprocess
import sys
import time
import urllib.parse

UNIT = "cth-root-fallback.service"
HARDENED = "classroom-economy.service"
DEADLINE_TIMER = "cth-fallback-deadline.timer"
DEADLINE_SERVICE = "cth-fallback-deadline.service"
RECHECK_TIMER = "cth-fallback-recheck.timer"
RECHECK_SERVICE = "cth-fallback-recheck.service"
TIMER_UNITS = (DEADLINE_TIMER, DEADLINE_SERVICE, RECHECK_TIMER, RECHECK_SERVICE)
NAMESPACE = "cth-fallback"
PRINCIPAL = "cth-fallback-approver"
NO_VETO = "no vetoing finding is unresolved and no SOP-SEC-001 V.4 response is open"
ACCEPTANCE = "baseline validated, production execution coverage, staging functional coverage, residue stated"
# app/__init__.py's startup list, with the production-only Turnstile pair (FLASK_ENV=production).
REQUIRED_VARS = ("SECRET_KEY", "DATABASE_URL", "FLASK_ENV", "ENCRYPTION_KEY", "PEPPER_KEY", "AUDIT_HMAC_KEY",
                 "TURNSTILE_SECRET_KEY", "TURNSTILE_SITE_KEY")
DEADLINE_SECONDS = 24 * 3600
RECHECK_CALENDAR = "*-*-* *:00/5:00"
LOCK_WAIT_SECONDS = 240
SUBPROCESS_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C", "LC_ALL": "C"}
REVERSE_PROPS = ("WantedBy", "RequiredBy", "RequisiteOf", "BoundBy", "UpheldBy", "TriggeredBy", "ConsistsOf",
                 "OnFailureOf", "OnSuccessOf", "ReloadPropagatedFrom")
SYSTEM_PATH_DIRS = ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin")

ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
HEX64_RE = re.compile(r"[0-9a-f]{64}")
MACHINE_ID_RE = re.compile(r"[0-9a-f]{32}")
FPR_RE = re.compile(r"SHA256:[A-Za-z0-9+/]{43}")
NONCE_RE = re.compile(r"[A-Za-z0-9_-]{22,128}")
UTC_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
ONCAL_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2} UTC")
REV_RE = re.compile(r"[A-Za-z0-9_]{1,64}")
TEXT_RE = re.compile(r"[A-Za-z0-9 ,.;:()/_+-]{1,200}")
PATH_RE = re.compile(r"/[A-Za-z0-9._/@+-]*")
SAFE_OUT = re.compile(r"[A-Za-z0-9_.@+:;/=<>,()\[\] #%~'-]*")   # final belt on every printed or recorded line
CREDENTIAL_NAMES = re.compile(r"\.env(\..*)?|\.git-credentials|\.pgpass|\.netrc")
URL_USERINFO = re.compile(rb"://[^/@\s]*:[^/@\s]*@")

DOC_KEYS = {
    "authorization": ("type", "version", "machine_id", "host_key_fingerprint", "unit", "incident", "r_finding",
                      "r_attribution", "no_veto", "eligibility_digest", "deadline", "not_after", "nonce"),
    "extension": ("type", "version", "incident", "previous_deadline", "new_deadline", "r_finding", "r_attribution",
                  "no_veto", "restoration_cause", "restoration_correction", "restoration_owner"),
    "revocation": ("type", "version", "incident", "reason"),
    "acceptance": ("type", "version", "incident", "statement"),
}


class Refuse(Exception):
    """A check did not pass. `check` names it (a gate number, an E-check or a step); `reason` is printable."""

    def __init__(self, check, reason):
        super().__init__(f"{check}: {reason}")
        self.check, self.reason = str(check), reason


@dataclasses.dataclass
class Host:
    """Every path and tool, fixed for production. Tests build their own; nothing else changes these."""
    private: str = "/root/cth-fallback"
    tree: str = "/root/classroom-economy"
    prod_config: str = "/opt/classroom-economy/.env"
    unit_dir: str = "/usr/local/lib/systemd/system"
    etc_unit_dir: str = "/etc/systemd/system"
    machine_id_path: str = "/etc/machine-id"
    host_key_path: str = "/etc/ssh/ssh_host_ed25519_key.pub"
    stdlib_root: str = "/usr/lib"
    unit_scan_dirs: tuple = ("/etc/systemd/system", "/run/systemd/system", "/run/systemd/transient",
                             "/run/systemd/generator", "/run/systemd/generator.early", "/run/systemd/generator.late",
                             "/usr/local/lib/systemd/system", "/lib/systemd/system", "/usr/lib/systemd/system")
    dbus_dirs: tuple = ("/usr/share/dbus-1/system-services", "/usr/local/share/dbus-1/system-services",
                        "/lib/dbus-1/system-services", "/etc/dbus-1/system-services")
    tools: dict = dataclasses.field(default_factory=lambda: {
        "python3": "/usr/bin/python3", "systemctl": "/usr/bin/systemctl", "ssh-keygen": "/usr/bin/ssh-keygen",
        "dpkg": "/usr/bin/dpkg", "dpkg-query": "/usr/bin/dpkg-query", "getfacl": "/usr/bin/getfacl",
        "ldd": "/usr/bin/ldd", "psql": "/usr/lib/postgresql/*/bin/psql",
    })
    trusted_uid: int = 0
    now: object = time.time
    stdout: object = None

    def p(self, *parts):
        return os.path.join(self.private, *parts)

    @property
    def script(self):
        return self.p("bin", "cth_fallback.py")

    @property
    def runtime_config(self):
        return os.path.join(self.tree, ".env")

    @property
    def fragment(self):
        return os.path.join(self.unit_dir, UNIT)

    @property
    def mask_link(self):
        return os.path.join(self.etc_unit_dir, UNIT)

    @property
    def deadline_dropin(self):
        return os.path.join(self.etc_unit_dir, DEADLINE_TIMER + ".d", "deadline.conf")

    def gate_files(self):
        return [self.fragment, self.script, self.p("allowed_signers")] + [os.path.join(self.unit_dir, u) for u in TIMER_UNITS]


# ---- output and the private record --------------------------------------------------------------------

def _safe(text):
    return text if SAFE_OUT.fullmatch(text) else "<withheld:unsafe-line>"


def say(h, text):
    print(_safe(text), file=h.stdout or sys.stdout, flush=True)


def utc(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(epoch)))


def parse_utc(text, check="parse"):
    if not isinstance(text, str) or not UTC_RE.fullmatch(text):
        raise Refuse(check, "time is not YYYY-MM-DDTHH:MM:SSZ")
    try:
        return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))
    except ValueError:
        raise Refuse(check, "time does not parse") from None


def oncalendar(epoch):
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(int(epoch)))


def parse_oncalendar(text):
    if not ONCAL_RE.fullmatch(text or ""):
        raise Refuse("timer", "deadline timer calendar is not a single UTC time")
    return calendar.timegm(time.strptime(text, "%Y-%m-%d %H:%M:%S UTC"))


def record(h, event, result, detail=""):
    """Append to the §IX.1 failure record (root-only). Values are validated; nothing secret is ever passed."""
    line = _safe(f"{utc(h.now())} event={event} result={result} {detail}".rstrip())
    fd = os.open(h.p("record.log"), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, (line + "\n").encode())
        os.fsync(fd)
    finally:
        os.close(fd)


def _record_or_say(h, event, result, detail=""):
    """Record, but never let a failed log write (a full disk, say) block the enforcement that follows."""
    try:
        record(h, event, result, detail)
    except OSError:
        say(h, f"record: could not write event={event} result={result}; continuing")


# ---- private files ----------------------------------------------------------------------------------------

def check_private_dir(h):
    for d in (h.private, h.p("state"), h.p("inbox"), h.p("used")):
        try:
            st = os.lstat(d)
        except OSError:
            raise Refuse("private", f"{d} is missing") from None
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != h.trusted_uid or st.st_mode & 0o077:
            raise Refuse("private", f"{d} is not a root-only directory")


def read_private(h, path, check, limit=1 << 26):
    """A root-owned regular file, no group or other bits, not a symlink. Anything else refuses."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        raise Refuse(check, f"{os.path.basename(path)} is missing or not a regular file") from None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != h.trusted_uid or st.st_mode & 0o077:
            raise Refuse(check, f"{os.path.basename(path)} is not a root-only file")
        data = f.read(limit + 1)
    if len(data) > limit:
        raise Refuse(check, f"{os.path.basename(path)} is too large")
    return data


def write_private(h, path, data, exclusive=False):
    """Atomic 0600 write (fsync file and directory). exclusive: refuse if it already exists, never replace."""
    d = os.path.dirname(path)
    if exclusive:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        tmp = None
    else:
        tmp = os.path.join(d, f".{os.path.basename(path)}.{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    if tmp:
        os.replace(tmp, path)
    dfd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


@contextlib.contextmanager
def private_lock(h):
    fd = os.open(h.p("lock"), os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    deadline = time.monotonic() + LOCK_WAIT_SECONDS
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise Refuse("lock", "another fallback operation holds the lock") from None
                time.sleep(1)
        yield
    finally:
        os.close(fd)


# ---- tools --------------------------------------------------------------------------------------------

def tool(h, name):
    path = h.tools.get(name, "")
    if "*" in path:
        found = sorted(glob.glob(path))
        if len(found) != 1:
            raise Refuse("tool", f"expected exactly one {name}, found {len(found)}")
        path = found[0]
    if not path.startswith("/") or not os.path.isfile(path) or not os.access(path, os.X_OK):
        raise Refuse("tool", f"required tool {name} missing")
    return path


def run(h, name, *args, stdin=b"", env=None, timeout=300):
    try:
        r = subprocess.run([tool(h, name), *args], input=stdin, capture_output=True, timeout=timeout,
                           env=env or dict(SUBPROCESS_ENV), cwd="/")
    except (OSError, subprocess.SubprocessError):
        raise Refuse("tool", f"{name} could not be run") from None
    return r.returncode, r.stdout, r.stderr


def systemctl(h, *args):
    rc, out, _ = run(h, "systemctl", *args)
    return rc, out.decode("utf-8", "replace")


def show(h, unit, props):
    """`systemctl show`, parsed. The Id line must come back as the unit asked for; anything else refuses."""
    args = ["show", unit, "-p", "Id"]
    for p in props:
        args += ["-p", p]
    rc, out = systemctl(h, *args)
    if rc != 0:
        raise Refuse("systemd", f"systemctl show {unit} failed")
    got = {}
    for ln in out.splitlines():
        k, sep, v = ln.partition("=")
        if sep and re.fullmatch(r"[A-Za-z]{1,40}", k):
            got[k] = v
    if got.get("Id") != unit:
        raise Refuse("systemd", f"systemctl show {unit} returned no usable output")
    return got


# ---- signed documents ---------------------------------------------------------------------------------

def verify_signature(h, data, sig_path, check):
    read_private(h, h.p("allowed_signers"), check, 1 << 16)   # root-only, regular, not a link
    read_private(h, sig_path, check, 1 << 16)
    rc, _, _ = run(h, "ssh-keygen", "-Y", "verify", "-f", h.p("allowed_signers"), "-I", PRINCIPAL,
                   "-n", NAMESPACE, "-s", sig_path, stdin=data)
    if rc != 0:
        raise Refuse(check, "signature does not verify against the allowed-signers file")


def parse_doc(data, kind, check):
    try:
        text = data.decode("ascii")
    except UnicodeDecodeError:
        raise Refuse(check, f"{kind} is not ASCII") from None
    if "\r" in text or not text.endswith("\n"):
        raise Refuse(check, f"{kind} is malformed")
    doc = {}
    for ln in text[:-1].split("\n"):
        k, sep, v = ln.partition("=")
        if not sep or k in doc:
            raise Refuse(check, f"{kind} has a malformed or repeated line")
        doc[k] = v
    if tuple(sorted(doc)) != tuple(sorted(DOC_KEYS[kind])) or doc["type"] != kind or doc["version"] != "1":
        raise Refuse(check, f"document is not a version 1 {kind}")
    return doc


def load_signed(h, path, kind, check):
    data = read_private(h, path, check, 1 << 16)
    verify_signature(h, data, path + ".sig", check)
    return parse_doc(data, kind, check)


def require(doc, key, regex, check):
    if not regex.fullmatch(doc.get(key, "")):
        raise Refuse(check, f"field {key} is invalid")
    return doc[key]


# ---- incident marker, anchor and the three deadline layers -------------------------------------------------

def open_incident(h, check="E5"):
    data = read_private(h, h.p("incident-open"), check, 256).decode("ascii", "replace")
    m = re.fullmatch(r"incident=(" + ID_RE.pattern + r")\n", data)
    if not m:
        raise Refuse(check, "incident-open marker is malformed")
    return m.group(1)


def read_time_file(h, name, check):
    path = h.p("state", name)
    if not os.path.lexists(path):
        return None
    data = read_private(h, path, check, 64).decode("ascii", "replace")
    if not data.endswith("\n"):
        raise Refuse(check, f"{name} is malformed")
    return parse_utc(data[:-1], check)


def anchor(h, check="7"):
    return read_time_file(h, "anchor", check)


def timer_layer(h, check="timer"):
    """The deadline the deadline timer actually holds, read from systemd, or None when it is not loaded."""
    p = show(h, DEADLINE_TIMER, ["LoadState", "ActiveState", "UnitFileState", "FragmentPath", "DropInPaths",
                                 "TimersCalendar", "Triggers"])
    if p.get("LoadState") != "loaded" or p.get("ActiveState") != "active" or p.get("UnitFileState") != "enabled":
        raise Refuse(check, "deadline timer is not loaded, active and enabled")
    if p.get("FragmentPath") != os.path.join(h.unit_dir, DEADLINE_TIMER) or p.get("DropInPaths") != h.deadline_dropin:
        raise Refuse(check, "deadline timer is not the installed unit with exactly its deadline drop-in")
    if p.get("Triggers") != DEADLINE_SERVICE:
        raise Refuse(check, "deadline timer does not trigger the deadline service")
    cals = re.findall(r"\{ OnCalendar=([^;{}]*?) ; next_elapse=[^{}]*\}", p.get("TimersCalendar", ""))
    if len(cals) != 1:
        raise Refuse(check, "deadline timer does not hold exactly one calendar time")
    return parse_oncalendar(cals[0])


def deadline_layers(h, check="7"):
    """{'recorded','gate','timer'} -> epoch, or None when no deadline exists yet (no anchor). Fail closed."""
    a = anchor(h, check)
    rec, gate = read_time_file(h, "deadline", check), read_time_file(h, "gate-deadline", check)
    if a is None:
        if rec is not None or gate is not None:
            raise Refuse(check, "a deadline is recorded without an anchor")
        return None
    if not os.path.lexists(h.p("state", "armed")):
        # The recorder wrote the anchor and failed before arming every layer. Nothing has extended the
        # deadline yet (an extension requires an armed incident), so it is exactly anchor + 24h.
        base = a + DEADLINE_SECONDS
        if rec not in (None, base) or gate not in (None, base):
            raise Refuse(check, "an unarmed deadline layer differs from anchor + 24h")
        return {"recorded": base, "gate": base, "timer": base}
    if rec is None or gate is None:
        raise Refuse(check, "a deadline layer is missing")
    return {"recorded": rec, "gate": gate, "timer": timer_layer(h, check)}


def recorded_deadline(h, check="7"):
    layers = deadline_layers(h, check)
    return None if layers is None else layers["recorded"]


def governing_deadline(h, check="7"):
    layers = deadline_layers(h, check)
    return None if layers is None else min(layers.values())


def write_timer_layer(h, epoch):
    os.makedirs(os.path.dirname(h.deadline_dropin), mode=0o755, exist_ok=True)
    tmp = h.deadline_dropin + ".tmp"
    with open(tmp, "w") as f:
        f.write(f"# Written by cth_fallback.py (SOP-DEP-002 VII.D.5.9). Do not edit by hand.\n"
                f"[Timer]\nOnCalendar=\nOnCalendar={oncalendar(epoch)}\n")
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, 0o600)   # only systemd, as root, reads it
    os.replace(tmp, h.deadline_dropin)
    for args in (("daemon-reload",), ("restart", DEADLINE_TIMER)):
        if systemctl(h, *args)[0] != 0:
            raise Refuse("timer", f"systemctl {args[0]} failed")


def verify_timers(h, deadline, check="recorder"):
    if timer_layer(h, check) != deadline:
        raise Refuse(check, "deadline timer is not armed with the recorded deadline")
    p = show(h, RECHECK_TIMER, ["LoadState", "ActiveState", "UnitFileState", "FragmentPath", "DropInPaths",
                                "TimersCalendar", "Triggers"])
    cals = re.findall(r"\{ OnCalendar=([^;{}]*?) ; next_elapse=[^{}]*\}", p.get("TimersCalendar", ""))
    if (p.get("LoadState"), p.get("ActiveState"), p.get("UnitFileState")) != ("loaded", "active", "enabled") \
            or p.get("FragmentPath") != os.path.join(h.unit_dir, RECHECK_TIMER) or p.get("DropInPaths", "") != "" \
            or p.get("Triggers") != RECHECK_SERVICE or cals != [RECHECK_CALENDAR]:
        raise Refuse(check, "5-minute re-check timer is not armed")
    # The timers are only as good as the services they start: a drop-in that replaces ExecStart, a masked
    # service or a fragment elsewhere would leave both timers looking healthy while enforcing nothing.
    for svc in (DEADLINE_SERVICE, RECHECK_SERVICE):
        sp = show(h, svc, ["LoadState", "FragmentPath", "DropInPaths"])
        if sp.get("LoadState") != "loaded" or sp.get("FragmentPath") != os.path.join(h.unit_dir, svc) \
                or sp.get("DropInPaths", "") != "":
            raise Refuse(check, f"{svc} is not the installed fragment, unmasked, with no drop-ins")


# ---- enforcement: stop and mask, nothing else ----------------------------------------------------------------

def enforce(h, reason):
    """Stop and mask the root runtime. This is fallback enforcement (f2 §VII.D.5), not remediation.

    It never changes Cloudflare Access: closing Access is the operator's manual action. Mask first so nothing
    can activate the unit again between the two steps; then stop; then read both back.
    """
    rcs = {}
    for op in ("mask", "stop"):   # each attempted on its own: a mask that cannot run must not skip the stop
        try:
            rcs[op] = systemctl(h, op, UNIT)[0]
        except Refuse:
            rcs[op] = 1
    rc_mask, rc_stop = rcs["mask"], rcs["stop"]
    try:
        p = show(h, UNIT, ["ActiveState", "UnitFileState"])
        stopped, masked = p.get("ActiveState") in ("inactive", "failed"), p.get("UnitFileState") == "masked"
    except Refuse:
        stopped = masked = False
    ok = rc_mask == 0 and rc_stop == 0 and stopped and masked
    _record_or_say(h, "enforcement-stop", "PASS" if ok else "FAIL", f"reason={reason} stopped={stopped} masked={masked}")
    _record_or_say(h, "mask-change", "PASS" if masked else "FAIL", f"unit={UNIT} masked={masked}")
    say(h, f"fallback enforcement: reason={reason} stopped={'yes' if stopped else 'NO'} masked={'yes' if masked else 'NO'}")
    if stopped:
        say(h, "Access is not changed by automation. The service is unavailable because it was stopped; "
               "the operator closes Access manually.")
    else:
        say(h, "WARNING: the root runtime could not be confirmed stopped and may still be serving traffic. "
               "Access is not changed by automation; the operator closes Access manually and stops the unit.")
    return 0 if ok else 1


def mask_after_refusal(h):
    rc, _ = systemctl(h, "mask", UNIT)
    record(h, "mask-change", "PASS" if rc == 0 else "FAIL", f"unit={UNIT} masked={'True' if rc == 0 else 'False'}")


# ---- E1: the fallback environment manifest ------------------------------------------------------------------

def q(path):
    return urllib.parse.quote(os.fsencode(path), safe="/._-+@,=~")


def acl_map(h, paths, recursive):
    """Extended ACL entries per path, from `getfacl -s` (which prints only paths that have one)."""
    args = ["-s", "-p"] + (["-R", "-P"] if recursive else []) + ["--", *paths]
    rc, out, _ = run(h, "getfacl", *args)
    if rc != 0:
        raise Refuse("E1", "getfacl failed")
    acls, cur = {}, None
    for ln in out.decode("utf-8", "surrogateescape").splitlines():
        if ln.startswith("# file: "):
            cur = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), ln[8:])
            acls[cur] = []
        elif ln.startswith("#") or not ln.strip():
            continue
        elif cur is None:
            raise Refuse("E1", "getfacl output does not parse")
        else:
            acls[cur].append(ln.strip())
    return {p: ",".join(sorted(e)) or "none" for p, e in acls.items()}


def sha256_file(path):
    h = hashlib.sha256()
    try:
        with open(path, "rb", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW)) as f:
            size = os.fstat(f.fileno()).st_size
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        raise Refuse("E1", "a file could not be read") from None
    return size, h.hexdigest()


def _within(path, root):
    return path == root or path.startswith(root.rstrip("/") + "/")


def tree_entries(h):
    """One line per directory, file and symlink under the preserved tree, Git-ignored files included."""
    tree = os.path.realpath(h.tree)
    if tree != h.tree or not os.path.isdir(tree):
        raise Refuse("E1", "preserved tree is missing or is reached through a symlink")
    acls = acl_map(h, [tree], recursive=True)
    lines = []

    def onerror(err):
        raise Refuse("E1", "the preserved tree could not be walked")

    for root, dirs, files in os.walk(tree, onerror=onerror):
        st = os.lstat(root)
        lines.append(f"D {q(root)} {st.st_uid}:{st.st_gid} {stat.S_IMODE(st.st_mode):04o} acl={acls.get(root, 'none')}")
        names = files + [d for d in dirs if os.path.islink(os.path.join(root, d))]
        dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(root, d)))
        for name in sorted(names):
            path = os.path.join(root, name)
            st = os.lstat(path)
            own, mode, acl = f"{st.st_uid}:{st.st_gid}", f"{stat.S_IMODE(st.st_mode):04o}", acls.get(path, "none")
            if CREDENTIAL_NAMES.fullmatch(name) and path != h.runtime_config:
                # Its content digest would be credential-derived (f2 §VII.D.6.3). It must leave the tree first.
                raise Refuse("E1", f"credential-bearing file {q(path)} is in the preserved tree")
            if stat.S_ISLNK(st.st_mode) and path == h.runtime_config:
                # Following it would put a credential-derived digest in the manifest (f2 §VII.D.6.3).
                raise Refuse("E1", "the preserved runtime configuration is a symlink")
            if stat.S_ISLNK(st.st_mode):
                target, resolved = os.readlink(path), os.path.realpath(path)
                ext = ""
                if not _within(resolved, tree):
                    if os.path.isdir(resolved):
                        # Only its owner and mode could be recorded, not what runs from inside it.
                        raise Refuse("E1", f"{q(path)} links to a directory outside the preserved tree")
                    if os.path.isfile(resolved):
                        rst = os.stat(resolved)
                        size, digest = sha256_file(resolved)
                        ext = f" ext={rst.st_uid}:{rst.st_gid}:{stat.S_IMODE(rst.st_mode):04o}:{size}:{digest}"
                    else:
                        ext = " ext=missing"
                lines.append(f"L {q(path)} {own} target={q(target)} resolved={q(resolved)}{ext}")
            elif not stat.S_ISREG(st.st_mode):
                raise Refuse("E1", f"{q(path)} is not a file, directory or symlink")
            elif path == h.runtime_config:
                lines.append(f"C {q(path)} {own} {mode} acl={acl}")   # path, owner, mode (and ACL): never contents
            else:
                if path == os.path.join(tree, ".git", "config"):
                    with open(path, "rb") as f:
                        if URL_USERINFO.search(f.read(1 << 20)):
                            raise Refuse("E1", "the preserved .git/config carries URL credentials")
                if name.endswith(".pth"):
                    pth_paths_within(path, tree)
                size, digest = sha256_file(path)
                lines.append(f"F {q(path)} {own} {mode} acl={acl} size={size} sha256={digest}")
    return sorted(lines, key=lambda ln: ln.split(" ", 2)[1])


def pth_paths_within(path, tree):
    """Refuse a .pth that puts a directory outside the tree on sys.path.

    site.addpackage reads each line that is not a comment or an `import` line as a directory, relative to the
    .pth's own directory, and adds it if it exists. Its file is digested, but what runs from an outside directory
    is not: a module changed there would change what the fallback imports without changing the manifest. A path
    that does not exist yet is refused too, since it could be created later.
    """
    try:
        with open(path, "rb", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW)) as f:
            data = f.read((1 << 20) + 1)
        if len(data) > 1 << 20:
            raise Refuse("E1", f"{q(path)} is larger than 1 MiB")
        text = data.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        raise Refuse("E1", f"{q(path)} could not be read") from None
    base = os.path.dirname(path)
    for ln in text.splitlines():
        s = ln.rstrip()
        if not s or s.startswith("#") or s.startswith(("import ", "import\t")):
            continue
        if not _within(os.path.realpath(os.path.join(base, s)), tree):
            raise Refuse("E1", f"{q(path)} adds an import path outside the preserved tree")


def ldd_libs(h, path, tree):
    rc, out, _ = run(h, "ldd", path)
    if rc != 0:
        raise Refuse("E1", f"ldd failed on {q(path)}")
    libs = []
    for ln in out.decode("utf-8", "replace").splitlines():
        s = ln.strip()
        if not s or s == "statically linked" or s.startswith("linux-vdso.so") or s.startswith("linux-gate.so"):
            continue
        m = re.fullmatch(r"(\S+) => (\S+) \(0x[0-9a-f]+\)", s) or re.fullmatch(r"(/\S+) \(0x[0-9a-f]+\)", s)
        if not m:
            raise Refuse("E1", f"ldd output does not parse for {q(path)}")
        lib = m.group(m.lastindex)
        if not _within(os.path.realpath(lib), tree):   # libraries bundled in the tree are covered by its digests
            libs.append(lib)
    return libs


def dpkg_owner(h, path):
    # usrmerge: dpkg records /lib/... where ldd or realpath may print /usr/lib/..., and the other way round.
    alt = "/lib/" + path[9:] if path.startswith("/usr/lib/") else "/usr" + path if path.startswith("/lib/") else None
    for candidate in [path] + ([alt] if alt else []):
        rc, out, _ = run(h, "dpkg", "-S", candidate)
        if rc != 0:
            continue
        pkgs = set()
        for ln in out.decode("utf-8", "replace").splitlines():
            if ln.startswith("diversion by") or ln.startswith("local diversion"):
                raise Refuse("E1", f"{q(path)} is diverted")
            names, sep, owned = ln.partition(": ")
            if sep and owned == candidate:
                pkgs.update(n.strip() for n in names.split(","))
        if pkgs and all(re.fullmatch(r"[a-z0-9][a-z0-9+.-]*(:[a-z0-9]+)?", n) for n in pkgs):
            return pkgs
    raise Refuse("E1", f"no package owns {q(path)}")


def package_lines(h, section, pkgs):
    lines = []
    for pkg in sorted(pkgs):
        rc, out, _ = run(h, "dpkg-query", "-W", "-f=${db:Status-Abbrev}|${Version}", pkg)
        status, sep, version = out.decode("ascii", "replace").partition("|")
        if rc != 0 or not sep or status != "ii " or not re.fullmatch(r"[A-Za-z0-9.+~:-]{1,64}", version):
            raise Refuse("E1", f"package {pkg} is not cleanly installed")
        lines.append(f"P {section} {pkg} {version}")
    rc, out, _ = run(h, "dpkg", "--verify", *sorted(pkgs))
    if rc != 0 or out.strip():
        raise Refuse("E1", f"dpkg --verify reports a changed file in the {section} packages")
    return lines


def interpreter_packages(h):
    tree = h.tree
    py = os.path.join(tree, "venv", "bin", "python")
    real = os.path.realpath(py)
    m = re.fullmatch(r".*/(python3\.[0-9]{1,2})", real)
    if _within(real, tree) or not m or not os.path.isfile(real):
        raise Refuse("E1", "the preserved interpreter does not resolve to a system python3.X")
    venv_isolated(tree, os.path.dirname(real))
    stdlib = os.path.join(h.stdlib_root, m.group(1))
    # CPython puts <prefix>/lib/python3XX.zip on sys.path ahead of the standard library even when it is absent,
    # and the manifest does not cover it: one added later would run unrecorded code. Debian ships none.
    stdlib_zip = os.path.join(h.stdlib_root, m.group(1).replace(".", "") + ".zip")
    if os.path.lexists(stdlib_zip):
        raise Refuse("E1", f"{q(stdlib_zip)} exists; the interpreter would import from it ahead of the standard library")
    dynload = sorted(glob.glob(os.path.join(stdlib, "lib-dynload", "*.so")))
    venv_so = sorted(os.path.join(r, f) for r, _, fs in os.walk(tree) for f in fs
                     if re.search(r"\.so(\.[0-9.]+)?$", f) and not os.path.islink(os.path.join(r, f)))
    files = {real, os.path.join(stdlib, "os.py"), *dynload}
    for f in [real, *dynload, *venv_so]:
        files.update(ldd_libs(h, f, tree))
    pkgs = set()
    for f in sorted(files):
        pkgs |= dpkg_owner(h, f)
    return package_lines(h, "interpreter", pkgs) + stdlib_entries(stdlib)


def venv_isolated(tree, interpreter_dir):
    """Refuse a venv that also imports from the system's site-packages.

    The manifest covers the tree and the standard library, not the global site-packages directories, so a module
    changed there would change what the fallback imports without changing the manifest. Without pyvenv.cfg the
    interpreter is not a venv at all and uses those directories too. Read as site.py reads it: the last
    include-system-site-packages line wins, and only "true", in any case, turns it on.
    """
    try:
        with open(os.path.join(tree, "venv", "pyvenv.cfg"), "rb",
                  opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW)) as f:
            text = f.read(1 << 16).decode("utf-8")
    except (OSError, UnicodeDecodeError):
        raise Refuse("E1", "the preserved venv has no readable pyvenv.cfg") from None
    system_site, home = "false", None
    for ln in text.splitlines():
        key, sep, value = ln.partition("=")
        if sep and key.strip().lower() == "include-system-site-packages":
            system_site = value.strip().lower()
        elif sep and key.strip().lower() == "home":
            home = value.strip()
    # `home` picks the installation whose standard library loads; only the inventoried system one may.
    if not home or os.path.realpath(home) != interpreter_dir:
        raise Refuse("E1", "the preserved venv's home is not the system interpreter's directory")
    if system_site == "true":
        raise Refuse("E1", "the preserved venv imports from the system site-packages, which the manifest does not cover")


def stdlib_entries(stdlib):
    """Every directory, file and symlink under the interpreter's standard-library directory.

    `dpkg --verify` checks only the files packages own, so a file added there (a `sitecustomize.py`, a `.pth`,
    a rewritten `__pycache__` entry) would otherwise run in the preserved runtime without changing E1.
    """
    root = os.path.realpath(stdlib)
    if root != stdlib or not os.path.isdir(root):
        raise Refuse("E1", "the standard-library directory is missing or is reached through a symlink")
    lines = []

    def onerror(err):
        raise Refuse("E1", "the standard-library directory could not be walked")

    for cur, dirs, files in os.walk(root, onerror=onerror):
        st = os.lstat(cur)
        lines.append(f"SD {q(cur)} {st.st_uid}:{st.st_gid} {stat.S_IMODE(st.st_mode):04o}")
        names = files + [d for d in dirs if os.path.islink(os.path.join(cur, d))]
        dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(cur, d)))
        for name in sorted(names):
            path = os.path.join(cur, name)
            st = os.lstat(path)
            own, mode = f"{st.st_uid}:{st.st_gid}", f"{stat.S_IMODE(st.st_mode):04o}"
            if stat.S_ISLNK(st.st_mode):
                resolved, ext = os.path.realpath(path), ""
                if not _within(resolved, root):
                    # Debian links sitecustomize.py into /etc: what it points at runs too, so record its content.
                    if os.path.isdir(resolved):
                        raise Refuse("E1", f"{q(path)} links to a directory outside the standard library")
                    if os.path.isfile(resolved):
                        rst = os.stat(resolved)
                        size, digest = sha256_file(resolved)
                        ext = f" ext={rst.st_uid}:{rst.st_gid}:{stat.S_IMODE(rst.st_mode):04o}:{size}:{digest}"
                    else:
                        ext = " ext=missing"
                lines.append(f"SL {q(path)} {own} target={q(os.readlink(path))} resolved={q(resolved)}{ext}")
            elif stat.S_ISREG(st.st_mode):
                size, digest = sha256_file(path)
                lines.append(f"SF {q(path)} {own} {mode} size={size} sha256={digest}")
            else:
                raise Refuse("E1", f"{q(path)} is not a file, directory or symlink")
    return sorted(lines, key=lambda ln: ln.split(" ", 2)[1])


def gate_lines(h):
    files = h.gate_files()
    for f in files:
        if not os.path.isfile(f) or os.path.islink(f):
            raise Refuse("E1", f"gate artifact {q(f)} is missing")
    acls = acl_map(h, files, recursive=False)
    lines = []
    for f in files:
        st = os.lstat(f)
        size, digest = sha256_file(f)
        lines.append(f"G {q(f)} {st.st_uid}:{st.st_gid} {stat.S_IMODE(st.st_mode):04o} acl={acls.get(f, 'none')} "
                     f"size={size} sha256={digest}")
    pkgs = set()
    for name in sorted(h.tools):
        path = tool(h, name)
        for p in {path, os.path.realpath(path)}:
            pkgs |= dpkg_owner(h, p)
    return lines + package_lines(h, "gate-tool", pkgs)


def build_manifest(h, cutover_head):
    if not REV_RE.fullmatch(cutover_head or ""):
        raise Refuse("E1", "cutover head is not a revision identifier")
    head = ["type=manifest", "version=1", f"tree={q(h.tree)}", f"runtime_config={q(h.runtime_config)}",
            f"cutover_head={cutover_head}"]
    body = tree_entries(h) + interpreter_packages(h) + gate_lines(h)
    return ("\n".join(head + body) + "\n").encode("ascii")


def e1(h):
    """Regenerate the manifest now and compare it, byte for byte, with the signed one. Returns (digest, head)."""
    signed = read_private(h, h.p("manifest"), "E1")
    verify_signature(h, signed, h.p("manifest.sig"), "E1")
    m = re.match(rb"type=manifest\nversion=1\ntree=[^\n]*\nruntime_config=[^\n]*\ncutover_head=([A-Za-z0-9_]{1,64})\n", signed)
    if not m:
        raise Refuse("E1", "signed manifest header is malformed")
    head = m.group(1).decode()
    now = build_manifest(h, head)
    if not hmac.compare_digest(now, signed):
        diff = sorted(set(signed.split(b"\n")) ^ set(now.split(b"\n")))
        first = diff[0].decode("ascii", "replace").split(" ")[1] if diff and b" " in diff[0] else "header"
        record(h, "e1-drift", "FAIL", f"entries_differing={len(diff)} first={first}")
        raise Refuse("E1", "the fallback environment does not match the signed manifest")
    return hashlib.sha256(signed).hexdigest(), head


# ---- E2, E3: database head and credential validity ----------------------------------------------------------

def parse_env(path, check="E3"):
    """KEY=VALUE lines -> {name: value}; a value whose meaning is not certain is None (compared as mismatch)."""
    try:
        with open(path, "rb", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW)) as f:
            data = f.read((1 << 20) + 1)
        if len(data) > 1 << 20:
            # load_dotenv reads the whole file: judging only a prefix could miss a later assignment.
            raise Refuse(check, "a runtime configuration file is larger than 1 MiB")
        text = data.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        raise Refuse(check, "a runtime configuration file could not be read") from None
    values, seen = {}, set()
    for ln in text.splitlines():
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        s = re.sub(r"^export\s+", "", s)
        name, sep, val = s.partition("=")
        name, val = name.strip(), val.strip()
        if not sep:
            continue   # a bare name: load_dotenv sets nothing for it
        if len(name) >= 2 and name[0] == name[-1] == "'":
            name = name[1:-1]   # python-dotenv reads 'KEY'=value as KEY (but keeps double quotes in the key)
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            # Skipping it could hide a second assignment of a required variable: refuse instead.
            raise Refuse(check, "a runtime configuration line could not be parsed")
        if val[:1] in ("'", '"') and val[0] not in val[1:].replace("\\" + val[0], ""):
            # An opening quote with no closing one on its line: python-dotenv reads the value across lines, so
            # the lines that follow are part of it, not assignments. Reading them line by line would misjudge.
            raise Refuse(check, "a runtime configuration value spans more than one line")
        if name in seen:
            values[name] = None
            continue
        seen.add(name)
        if len(val) >= 2 and val[0] == val[-1] and val[0] in "'\"":
            quote, val = val[0], val[1:-1]
            # python-dotenv expands escapes in both quote styles, and ${VAR} in both too (checked against the
            # pinned 1.2.4: S='${A}' loads as A's value), so either makes the literal text uncertain.
            values[name] = None if "\\" in val or "$" in val else val
        elif re.search(r"\s#|['\"\\$]", val):
            values[name] = None
        else:
            values[name] = val
    return values


def e3_compare(h):
    """Per required variable: match, mismatch or missing. In memory only; no value or digest leaves here."""
    old, cur = parse_env(h.runtime_config), parse_env(h.prod_config)
    status = {}
    for name in REQUIRED_VARS:
        a, b = old.get(name, ""), cur.get(name, "")
        if a == "" or b == "":
            status[name] = "missing"
        elif a is None or b is None:
            status[name] = "mismatch"
        else:
            status[name] = "match" if hmac.compare_digest(a.encode(), b.encode()) else "mismatch"
    return status, old.get("DATABASE_URL")


def pg_env(url):
    if not isinstance(url, str):
        raise Refuse("E3", "DATABASE_URL is not usable")
    u = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qs(u.query, keep_blank_values=True, strict_parsing=False)
    if u.scheme not in ("postgresql", "postgres") or u.fragment or not u.path.strip("/") \
            or any(k not in ("sslmode", "host", "connect_timeout") or len(v) != 1 for k, v in query.items()):
        raise Refuse("E3", "DATABASE_URL is not a plain postgresql URL")
    env = dict(SUBPROCESS_ENV, PGPASSFILE="/dev/null", PGSERVICEFILE="/dev/null", PGSYSCONFDIR="/nonexistent",
               PGCONNECT_TIMEOUT=query.get("connect_timeout", ["10"])[0], PGDATABASE=urllib.parse.unquote(u.path[1:]))
    if u.hostname and "host" in query:
        # libpq (and so the application) lets ?host= override the authority host; psql would follow the other.
        raise Refuse("E3", "DATABASE_URL names a host twice")
    try:
        host, port = u.hostname or query.get("host", [""])[0], u.port
    except ValueError:
        raise Refuse("E3", "DATABASE_URL has an invalid port") from None
    for key, val in (("PGHOST", host), ("PGPORT", str(port) if port else ""), ("PGSSLMODE", query.get("sslmode", [""])[0]),
                     ("PGUSER", urllib.parse.unquote(u.username or "")), ("PGPASSWORD", urllib.parse.unquote(u.password or ""))):
        if val:
            env[key] = val
    return env


def psql(h, env, sql, check):
    rc, out, _ = run(h, "psql", "-X", "-w", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c", sql, env=env, timeout=60)
    if rc != 0:
        raise Refuse(check, "the database query failed")   # psql's own message is never printed
    return [ln for ln in out.decode("utf-8", "replace").splitlines() if ln.strip()]


@dataclasses.dataclass
class Eligibility:
    e1_digest: str
    e2_head: str
    e3: dict
    digest: str


def eligibility_digest(e1_digest, head):
    return hashlib.sha256(f"cth-fallback-eligibility-v1\ne1={e1_digest}\ne2={head}\n".encode()).hexdigest()


def fixed_env_conflicts(h):
    """systemd lets EnvironmentFile= values override Environment= ones, whatever the order. So when the fallback
    unit carries the preserved runtime configuration, that file must not set a variable the unit fixes."""
    try:
        with open(h.fragment, "rb", opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW)) as f:
            unit = f.read(1 << 20).decode("utf-8")
    except (OSError, UnicodeDecodeError):
        raise Refuse("unit", "the installed fallback unit could not be read") from None
    if not any(ln.strip().startswith("EnvironmentFile=") for ln in unit.splitlines()):
        return
    names = sorted(n for n in parse_env(h.runtime_config) if n in REPLACED_ENV or _changes_what_runs(n))
    if names:
        raise Refuse("E3", "the preserved runtime configuration sets " + ", ".join(names)
                     + ", which the fallback unit fixes or which changes what code runs; its EnvironmentFile= "
                     "would apply it outside the signed manifest")


def _changes_what_runs(name):
    """Variables that pick the code or libraries a process loads (PYTHONPATH, LD_PRELOAD, PATH, ...).

    The manifest covers the code; a runtime configuration that redirects the loader would run code it does not.
    """
    return name.startswith(("PYTHON", "LD_")) or name in ("PATH", "GUNICORN_CMD_ARGS")


def eligibility(h):
    """E1-E3 executed now (never inherited). Raises on the first failure; E3 statuses go only to the record."""
    e1_digest, head = e1(h)
    fixed_env_conflicts(h)
    status, url = e3_compare(h)
    if any(v != "match" for v in status.values()):
        for name in REQUIRED_VARS:
            record(h, "e3", "PASS" if status[name] == "match" else "FAIL", f"variable={name} status={status[name]}")
        raise Refuse("E3", "a required variable does not match production (per-variable status in the private record)")
    env = pg_env(url)
    if psql(h, env, "SELECT 1", "E3") != ["1"]:
        raise Refuse("E3", "SELECT 1 did not return 1")
    rows = psql(h, env, "SELECT version_num FROM alembic_version", "E2")
    if rows != [head]:
        raise Refuse("E2", "alembic_version is not the single head of the cutover revision")
    return Eligibility(e1_digest, head, status, eligibility_digest(e1_digest, head))


# ---- check mode pieces ------------------------------------------------------------------------------------

def activation_violations(h):
    """Anything other than the fragment itself (or its /dev/null mask) that names the fallback unit."""
    bad = []
    props = show(h, UNIT, list(REVERSE_PROPS))
    bad += [f"reverse-dependency:{k}" for k in REVERSE_PROPS if props.get(k, "").strip()]
    needle = UNIT.split(".")[0].encode()

    def onerror(err):
        raise Refuse("activation", "a unit or D-Bus directory could not be read")

    for d in tuple(h.unit_scan_dirs) + tuple(h.dbus_dirs):
        if not os.path.isdir(d):
            continue
        for root, dirs, files in os.walk(d, onerror=onerror):
            for name in sorted(dirs + files):
                path = os.path.join(root, name)
                if path == h.fragment:
                    continue
                if path == h.mask_link and os.path.islink(path) and os.readlink(path) == "/dev/null":
                    continue
                if name.startswith(UNIT):
                    bad.append(q(path))
                elif os.path.islink(path):
                    if needle in os.fsencode(os.readlink(path)):
                        bad.append(q(path))
                elif os.path.isfile(path):
                    with open(path, "rb") as f:
                        if needle in f.read(1 << 20):
                            bad.append(q(path))
    return bad


def runtime_checks(h, starting):
    """The check-mode items that hold both at a start and while running: masks, the hardened unit, activation."""
    hp = show(h, HARDENED, ["LoadState", "UnitFileState", "ActiveState"])
    if hp.get("UnitFileState") != "masked" or hp.get("LoadState") != "masked":
        raise Refuse("masks", "the hardened unit is not masked")
    if hp.get("ActiveState") not in ("inactive", "failed"):
        raise Refuse("hardened", "the hardened unit is running")
    fp = show(h, UNIT, ["LoadState", "UnitFileState", "FragmentPath", "DropInPaths"])
    if starting:
        if (fp.get("LoadState"), fp.get("UnitFileState"), fp.get("FragmentPath"), fp.get("DropInPaths", "")) != \
                ("loaded", "static", h.fragment, ""):
            raise Refuse("unit", "the fallback unit is not the installed fragment, unmasked, with no drop-ins")
    elif fp.get("UnitFileState") != "masked":
        raise Refuse("masks", "the fallback unit is not masked while running")
    bad = activation_violations(h)
    if bad:
        record(h, "activation-paths", "FAIL", "found=" + ",".join(bad[:10]))
        raise Refuse("activation", f"{len(bad)} other activation path(s) refer to the fallback unit")


def active_authorization(h, check):
    data = read_private(h, h.p("state", "active"), check, 1024).decode("ascii", "replace")
    m = re.fullmatch(r"incident=(\S+)\nnonce=(\S+)\neligibility_digest=([0-9a-f]{64})\ndeadline=(\S+)\n", data)
    if not m:
        raise Refuse(check, "no active authorization is recorded")
    return {"incident": m.group(1), "nonce": m.group(2), "eligibility_digest": m.group(3), "deadline": m.group(4)}


# ---- commands --------------------------------------------------------------------------------------------

def cmd_gate(h):
    """ExecStartPre=: refuse the start unless checks 1-7 and the check-mode items all hold."""
    with private_lock(h):
        try:
            check_private_dir(h)
            inbox = h.p("inbox", "authorization")
            auth = load_signed(h, inbox, "authorization", "1")                                      # 1
            mid = _machine_id(h)
            if not hmac.compare_digest(require(auth, "machine_id", MACHINE_ID_RE, "2"), mid) \
                    or not hmac.compare_digest(require(auth, "host_key_fingerprint", FPR_RE, "2"), _host_fpr(h)):
                raise Refuse("2", "the authorization is for another host")
            if auth["unit"] != UNIT:
                raise Refuse("2", "the authorization is for another unit")
            incident = require(auth, "incident", ID_RE, "2")
            try:
                marker = open_incident(h, "2")
            except Refuse:
                raise Refuse("2", "no cutover incident is open") from None
            if incident != marker:
                raise Refuse("2", "the authorization is for another incident")
            require(auth, "r_finding", ID_RE, "2")
            if auth["r_attribution"] != "established" or auth["no_veto"] != NO_VETO:
                raise Refuse("2", "the authorization lacks an established R finding or the no-veto statement")
            if h.now() >= parse_utc(auth["not_after"], "3"):                                          # 3
                raise Refuse("3", "the not-after time has passed")
            nonce = require(auth, "nonce", NONCE_RE, "4")                                            # 4
            consume_nonce(h, nonce, inbox)
            elig = eligibility(h)                                                                     # 5
            if not hmac.compare_digest(elig.digest, require(auth, "eligibility_digest", HEX64_RE, "5")):
                raise Refuse("5", "E1-E3 executed now do not produce the authorized eligibility digest")
            if open_incident(h, "6") != incident:                                                     # 6
                raise Refuse("6", "the cutover incident is not open")
            rec, gov = recorded_deadline(h, "7"), governing_deadline(h, "7")                          # 7
            if auth["deadline"] != ("none" if rec is None else utc(rec)):
                raise Refuse("7", "the authorization does not bind the recorded deadline")
            if gov is not None and h.now() >= gov:
                raise Refuse("7", "the deadline has passed")
            runtime_checks(h, starting=True)                                                          # check mode
            write_private(h, h.p("state", "active"), (f"incident={incident}\nnonce={nonce}\n"
                          f"eligibility_digest={elig.digest}\ndeadline={auth['deadline']}\n").encode())
            record(h, "authorization", "PASS", f"incident={incident} eligibility_digest={elig.digest}")
            say(h, f"gate: PASS incident={incident} eligibility_digest={elig.digest}")
            return 0
        except Refuse as r:
            record(h, "refusal", "FAIL", f"check={r.check}")
            say(h, f"gate: REFUSED check {r.check}: {r.reason}")
            mask_after_refusal(h)
            return 1


def _machine_id(h):
    try:
        with open(h.machine_id_path, "rb") as f:
            mid = f.read(64).decode("ascii").strip()
    except (OSError, UnicodeDecodeError):
        raise Refuse("2", "machine-id is unreadable") from None
    if not MACHINE_ID_RE.fullmatch(mid):
        raise Refuse("2", "machine-id is malformed")
    return mid


def _host_fpr(h):
    rc, out, _ = run(h, "ssh-keygen", "-l", "-E", "sha256", "-f", h.host_key_path)
    m = re.fullmatch(r"[0-9]+ (SHA256:[A-Za-z0-9+/]{43}) .* \(ED25519\)\n?", out.decode("ascii", "replace"))
    if rc != 0 or not m:
        raise Refuse("2", "the SSH host key fingerprint could not be read")
    return m.group(1)


def consume_nonce(h, nonce, inbox):
    """Check 4: refuse a used nonce, then record it before anything else runs. A later refusal still uses it."""
    log = h.p("nonces.log")
    used = read_private(h, log, "4").decode("ascii", "replace").split() if os.path.lexists(log) else []
    if nonce in used:
        raise Refuse("4", "the nonce has already been used")
    fd = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, f"{nonce}\n".encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    for suffix in ("", ".sig"):
        os.replace(inbox + suffix, h.p("used", f"{nonce}.authorization{suffix}"))


def cmd_record(h):
    """ExecStartPost=: first activation writes the anchor once and arms both timers; every activation verifies."""
    with private_lock(h):
        try:
            check_private_dir(h)
            active = active_authorization(h, "recorder")
            if open_incident(h, "recorder") != active["incident"]:
                raise Refuse("recorder", "the active authorization is not for the open incident")
            a = anchor(h, "recorder")
            if a is None:
                if active["deadline"] != "none":
                    raise Refuse("recorder", "a recorded deadline is bound but no anchor exists")
                a = int(h.now())
                write_private(h, h.p("state", "anchor"), f"{utc(a)}\n".encode(), exclusive=True)
                record(h, "anchor", "PASS", f"anchor={utc(a)} deadline={utc(a + DEADLINE_SECONDS)}")
            if not os.path.lexists(h.p("state", "armed")):
                base = deadline_layers(h, "recorder")["recorded"]       # anchor + 24h, validated
                write_private(h, h.p("state", "deadline"), f"{utc(base)}\n".encode())
                write_private(h, h.p("state", "gate-deadline"), f"{utc(base)}\n".encode())
                write_timer_layer(h, base)
                for timer in (DEADLINE_TIMER, RECHECK_TIMER):
                    if systemctl(h, "enable", "--now", timer)[0] != 0:
                        raise Refuse("recorder", f"{timer} could not be armed")
                verify_timers(h, base)
                write_private(h, h.p("state", "armed"), f"{utc(base)}\n".encode(), exclusive=True)
            verify_timers(h, recorded_deadline(h, "recorder"))
            if systemctl(h, "mask", UNIT)[0] != 0 or show(h, UNIT, ["UnitFileState"]).get("UnitFileState") != "masked":
                raise Refuse("recorder", "the fallback unit could not be masked again after its start")
            record(h, "mask-change", "PASS", f"unit={UNIT} masked=True")
            record(h, "start", "PASS", f"incident={active['incident']} deadline={utc(recorded_deadline(h, 'recorder'))}")
            say(h, f"recorder: PASS deadline={utc(recorded_deadline(h, 'recorder'))}")
            return 0
        except Refuse as r:
            record(h, "start", "FAIL", f"check={r.check}")
            say(h, f"recorder: FAIL {r.check}: {r.reason}")
            mask_after_refusal(h)
            return 1


def cmd_check(h):
    """The 5-minute continuing check. Any failure stops and masks the root runtime (fallback enforcement)."""
    st = show(h, UNIT, ["ActiveState"])
    if st.get("ActiveState") not in ("active", "reloading"):
        say(h, "check: the fallback is not running; nothing to check")
        return 0
    try:
        with private_lock(h):
            check_private_dir(h)
            active = active_authorization(h, "check")
            gov = governing_deadline(h, "deadline")
            if gov is None or h.now() >= gov:
                raise Refuse("deadline", "the governing deadline has been reached")
            verify_timers(h, recorded_deadline(h, "timers"), "timers")
            elig = eligibility(h)
            if elig.digest != active["eligibility_digest"]:
                raise Refuse("E1-E3", "eligibility no longer produces the authorized digest")
            if open_incident(h) != active["incident"]:
                raise Refuse("E5", "the cutover incident is not open")
            runtime_checks(h, starting=False)
    except Refuse as r:
        record(h, "continuing-check", "FAIL", f"check={r.check}")
        say(h, f"check: FAIL {r.check}: {r.reason}")
        return enforce(h, f"continuing-check-{r.check}") or 1
    record(h, "continuing-check", "PASS")
    say(h, "check: PASS (integrity established at this check only, not between checks)")
    return 0


def cmd_expire(h):
    record(h, "deadline", "FAIL", "the deadline timer fired")
    say(h, "expire: the restoration deadline has been reached")
    return enforce(h, "deadline")


def apply_layer(h, layer, epoch):
    if layer == "recorded":
        write_private(h, h.p("state", "deadline"), f"{utc(epoch)}\n".encode())
    elif layer == "gate":
        write_private(h, h.p("state", "gate-deadline"), f"{utc(epoch)}\n".encode())
    else:
        write_timer_layer(h, epoch)


def read_layer(h, layer):
    if layer == "timer":
        return timer_layer(h, "extend")
    return read_time_file(h, "deadline" if layer == "recorded" else "gate-deadline", "extend")


def cmd_extend(h, path):
    """Apply a signed extension to every layer, timer last, then read each back. Effective only if all agree."""
    with private_lock(h):
        try:
            check_private_dir(h)
            doc = load_signed(h, path, "extension", "extend")
            if open_incident(h, "extend") != doc["incident"]:
                raise Refuse("extend", "the extension is for another incident")
            if not os.path.lexists(h.p("state", "armed")):
                raise Refuse("extend", "no armed deadline exists to extend")
            prev, new = parse_utc(doc["previous_deadline"], "extend"), parse_utc(doc["new_deadline"], "extend")
            if prev != recorded_deadline(h, "extend"):
                raise Refuse("extend", "previous_deadline is not the recorded deadline")
            if new <= prev or new <= h.now():
                raise Refuse("extend", "the new deadline is not a later, future time")
            require(doc, "r_finding", ID_RE, "extend")
            if doc["r_attribution"] != "established" or doc["no_veto"] != NO_VETO:
                raise Refuse("extend", "continuing necessity or the no-veto statement is missing")
            for k in ("restoration_cause", "restoration_correction", "restoration_owner"):
                require(doc, k, TEXT_RE, "extend")
            elig = eligibility(h)                       # current eligibility, executed now (E5 checked above)
            record(h, "extension", "PASS", f"incident={doc['incident']} previous={utc(prev)} new={utc(new)} "
                   f"r_finding={doc['r_finding']} eligibility_digest={elig.digest}")
        except Refuse as r:
            record(h, "extension", "FAIL", f"check={r.check}")
            say(h, f"extend: REFUSED {r.check}: {r.reason}")
            return 1
        applied = []
        for layer in ("recorded", "gate", "timer"):     # the timer, the only real-time layer, changes last
            try:
                apply_layer(h, layer, new)
                applied.append(layer)
            except (Refuse, OSError):
                break
        readback = {}
        for layer in ("recorded", "gate", "timer"):
            try:
                readback[layer] = read_layer(h, layer)
            except Refuse:
                readback[layer] = None
        ok = all(readback[layer] == new for layer in readback)
        known = [v for v in readback.values() if v is not None]
        gov = min(known) if known else None
        detail = " ".join(f"{k}={utc(v) if v else 'unreadable'}" for k, v in readback.items())
        record(h, "extension-readback", "PASS" if ok else "FAIL", detail)
        for k, v in readback.items():
            say(h, f"extend: layer {k} reads back {utc(v) if v else 'UNREADABLE'}")
        if ok:
            say(h, f"extend: PASS every layer reads back {utc(new)}; the extension is in effect")
            return 0
        say(h, f"extend: FAIL the extension is NOT in effect; the earliest layer governs: {utc(gov) if gov else 'none readable'}")
        return 1


def cmd_layers(h):
    try:
        layers = deadline_layers(h, "layers")
    except Refuse as r:
        say(h, f"layers: ERR {r.reason}")
        return 1
    if layers is None:
        say(h, "layers: no deadline recorded (no activation yet in this incident)")
        return 0
    for k, v in layers.items():
        say(h, f"layers: {k}={utc(v)}")
    say(h, f"layers: governing={utc(min(layers.values()))}")
    return 0


def cmd_revoke(h, path):
    try:
        doc = load_signed(h, path, "revocation", "revoke")
        require(doc, "reason", TEXT_RE, "revoke")
        _record_or_say(h, "revocation", "PASS", f"incident={doc['incident']}")
    except Refuse as r:
        _record_or_say(h, "revocation", "FAIL", f"check={r.check}")
        say(h, f"revoke: the revocation does not verify ({r.reason}); stopping and masking anyway")
        enforce(h, "revocation-unverified")
        return 1
    return enforce(h, "revocation")


def cmd_stop(h, klass):
    if klass not in ("S", "D", "U", "H", "R"):
        say(h, "stop: --class must be one of S D U H R")
        return 2
    return enforce(h, f"approver-stop-{klass}")


def cmd_accept(h, path):
    """Formal acceptance: ends the incident and all fallback eligibility, masks and uninstalls the fallback."""
    with private_lock(h):
        try:
            check_private_dir(h)
            doc = load_signed(h, path, "acceptance", "accept")
            if doc["statement"] != ACCEPTANCE or open_incident(h, "accept") != doc["incident"]:
                raise Refuse("accept", "the acceptance does not match the open incident or lacks the statement")
            if show(h, UNIT, ["ActiveState"]).get("ActiveState") not in ("inactive", "failed"):
                raise Refuse("accept", "the fallback is running")
        except Refuse as r:
            record(h, "acceptance", "FAIL", f"check={r.check}")
            say(h, f"accept: REFUSED {r.check}: {r.reason}")
            return 1
        os.unlink(h.p("incident-open"))                 # first: ends every fallback eligibility (E5)
        record(h, "acceptance", "PASS", f"incident={doc['incident']} marker=removed")
        failures = []
        if systemctl(h, "mask", UNIT)[0] != 0:
            failures.append("mask")
        for timer in (DEADLINE_TIMER, RECHECK_TIMER):
            if systemctl(h, "disable", "--now", timer)[0] != 0:
                failures.append(f"disable-{timer}")
        for f in [h.fragment, h.deadline_dropin] + [os.path.join(h.unit_dir, u) for u in TIMER_UNITS]:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(f)
        with contextlib.suppress(OSError):
            os.rmdir(os.path.dirname(h.deadline_dropin))
        if systemctl(h, "daemon-reload")[0] != 0:
            failures.append("daemon-reload")
        p = show(h, UNIT, ["UnitFileState"])
        if p.get("UnitFileState") != "masked" or os.path.lexists(h.p("incident-open")) or os.path.lexists(h.fragment):
            failures.append("readback")
        try:
            final = hashlib.sha256(_preserved_manifest(h)).hexdigest()
        except Refuse:
            final = None
        record(h, "acceptance-uninstall", "FAIL" if failures else "PASS",
               f"failures={','.join(failures) or 'none'} final_tree_digest={final or 'ERR'}")
        say(h, f"accept: marker removed; fallback masked and uninstalled: {'FAIL ' + ','.join(failures) if failures else 'PASS'}")
        say(h, f"accept: final preserved-tree manifest digest {final or 'ERR'} (record it, then destroy the preserved "
               f"material and the private directory as README.md describes)")
        return 1 if failures or final is None else 0


def _preserved_manifest(h):
    """The preserved material's final manifest: the tree portion of E1 (the gate artifacts are uninstalled)."""
    return ("\n".join(tree_entries(h)) + "\n").encode("ascii")


# ---- render-unit: the fallback unit from the preserved pre-cutover unit ----------------------------------------

IGNORED_KEYS = {
    "Unit": {"Description", "Documentation", "After", "Before", "Wants", "Requires", "StartLimitIntervalSec",
             "StartLimitBurst"},
    "Service": {"Restart", "RestartSec", "TimeoutStartSec", "TimeoutStopSec", "TimeoutSec", "KillMode",
                "KillSignal", "StandardOutput", "StandardError", "SyslogIdentifier"},
    "Install": {"WantedBy", "RequiredBy", "Alias"},
}
CARRIED_KEYS = {"ExecStart", "WorkingDirectory", "Environment", "EnvironmentFile", "Type", "User", "Group"}
REPLACED_ENV = {"SCHEDULER_HEALTH_PATH", "LOG_FILE", "PYTHONDONTWRITEBYTECODE"}   # the fallback sets its own
GUNICORN_VALUE_OPTS = {"--workers": r"[1-9][0-9]?", "-w": r"[1-9][0-9]?", "--threads": r"[1-9][0-9]?",
                       "--timeout": r"[0-9]{1,4}", "-t": r"[0-9]{1,4}", "--graceful-timeout": r"[0-9]{1,4}",
                       "--keep-alive": r"[0-9]{1,4}", "--bind": r"127\.0\.0\.1:8000", "-b": r"127\.0\.0\.1:8000",
                       "--access-logfile": r"-", "--error-logfile": r"-", "--log-level": r"debug|info|warning|error|critical"}


def parse_unit_text(text, label):
    entries, section = [], None
    for raw in text.splitlines():
        s = raw.strip()
        if not s or s[0] in "#;":
            continue
        if raw.rstrip().endswith("\\"):
            raise Refuse("render", f"{label}: line continuation is not accepted")
        m = re.fullmatch(r"\[([A-Za-z]+)\]", s)
        if m:
            section = m.group(1)
            continue
        k, sep, v = s.partition("=")
        if not sep or section is None:
            raise Refuse("render", f"{label}: a line does not parse")
        entries.append((section, k.strip(), v.strip()))
    return entries


def render_unit(template, tree, unit_texts):
    """The fallback unit from the preserved unit and its drop-ins, in systemd order. Strict allowlist only."""
    tree = os.path.normpath(tree)
    if not PATH_RE.fullmatch(tree):
        raise Refuse("render", "the preserved tree path is not plain")
    execs, envs, envfiles, scalar = [], [], [], {}
    for label, text in unit_texts:
        for section, k, v in parse_unit_text(text, label):
            if k in CARRIED_KEYS and section == "Service":
                if "%" in v:
                    raise Refuse("render", f"{label}: {k} uses a specifier")
                if k == "ExecStart":
                    execs = [] if v == "" else execs + [v]
                elif k == "Environment":
                    envs = [] if v == "" else envs + [v]
                elif k == "EnvironmentFile":
                    envfiles = [] if v == "" else envfiles + [v]
                else:
                    scalar[k] = v
            elif k not in IGNORED_KEYS.get(section, set()):
                raise Refuse("render", f"{label}: [{section}] {k} is not in the allowlist")
    if len(execs) != 1:
        raise Refuse("render", "the preserved unit does not have exactly one ExecStart")
    if scalar.get("WorkingDirectory") != tree:
        raise Refuse("render", "WorkingDirectory is not the preserved tree")
    if scalar.get("User", "root") != "root" or scalar.get("Group", "root") != "root":
        raise Refuse("render", "the preserved unit does not run as root")
    unit_type = scalar.get("Type", "simple")
    if unit_type not in ("simple", "exec"):
        raise Refuse("render", "Type is not simple or exec")
    argv = execs[0].split(" ")
    if not argv or argv[0] != f"{tree}/venv/bin/gunicorn" or any(not re.fullmatch(r"[A-Za-z0-9_./:=-]+", a) for a in argv):
        raise Refuse("render", "ExecStart is not the preserved tree's gunicorn with plain arguments")
    i, apps = 1, []
    while i < len(argv):
        a = argv[i]
        opt, eq, val = a.partition("=")
        if a == "--preload":
            i += 1
        elif opt in GUNICORN_VALUE_OPTS and (eq or i + 1 < len(argv)):
            val = val if eq else argv[i + 1]
            if not re.fullmatch(GUNICORN_VALUE_OPTS[opt], val):
                raise Refuse("render", f"ExecStart {opt} has a value outside the allowlist")
            i += 1 if eq else 2
        elif opt in ("--config", "-c") and (eq or i + 1 < len(argv)):
            val = val if eq else argv[i + 1]
            if val != f"{tree}/gunicorn.conf.py":
                raise Refuse("render", "ExecStart --config is not the preserved tree's gunicorn.conf.py")
            i += 1 if eq else 2
        elif a.startswith("-"):
            raise Refuse("render", f"ExecStart option {opt} is not in the allowlist")
        else:
            apps.append(a)
            i += 1
    if apps != ["wsgi:app"]:
        raise Refuse("render", "ExecStart does not serve exactly wsgi:app")
    env_lines = []
    for value in envs:
        for tok in value.split(" "):
            name, sep, val = tok.partition("=")
            if not sep or not re.fullmatch(r"[A-Z_][A-Z0-9_]*", name) or '"' in tok or "'" in tok:
                raise Refuse("render", "an Environment= assignment is not a plain NAME=value")
            if name in REPLACED_ENV:
                continue
            ok = {
                "PATH": lambda x: all(p in SYSTEM_PATH_DIRS or p == f"{tree}/venv/bin" for p in x.split(":")),
                "STUDENT_SETUP_REDIS_URL": lambda x: x == "unix:///run/cth-student-setup/redis.sock",
                "CTH_USER_GUIDES_DIR": lambda x: bool(PATH_RE.fullmatch(x)) and ".." not in x,
            }.get(name)
            if ok is None or not ok(val):
                raise Refuse("render", f"Environment {name} is not in the allowlist")   # the value is never shown
            env_lines.append(f"Environment={name}={val}")
    for ef in envfiles:
        if ef.lstrip("-") != f"{tree}/.env":
            raise Refuse("render", "EnvironmentFile is not the preserved runtime configuration")
    env_text = "".join(f"{ln}\n" for ln in env_lines) + "".join(f"EnvironmentFile={ef}\n" for ef in envfiles)
    out = (template.replace("@TYPE@", unit_type).replace("@WORKDIR@", tree).replace("@TREE@", tree)
           .replace("@EXECSTART@", " ".join(argv)).replace("@ENVIRONMENT@\n", env_text))
    if re.search(r"@[A-Z]+@", out):
        raise Refuse("render", "the template has an unfilled field")
    return out


# ---- entry point --------------------------------------------------------------------------------------------

def cmd_manifest(h, head):
    with private_lock(h):
        try:
            check_private_dir(h)
            data = build_manifest(h, head)
        except Refuse as r:
            say(h, f"manifest: ERR {r.check}: {r.reason}")
            return 1
        write_private(h, h.p("manifest"), data)
        digest = hashlib.sha256(data).hexdigest()
        record(h, "manifest", "PASS", f"e1_manifest_digest={digest}")
        say(h, f"manifest: written to the private directory, e1_manifest_digest={digest}")
        say(h, "manifest: the approver signs it off-host (namespace cth-fallback) and installs manifest.sig beside it")
        return 0


def cmd_eligibility(h):
    with private_lock(h):
        try:
            check_private_dir(h)
            e1_digest, head = e1(h)
            say(h, f"eligibility: E1 PASS e1_manifest_digest={e1_digest}")
            status, url = e3_compare(h)
            for name in REQUIRED_VARS:
                say(h, f"eligibility: E3 {name} {status[name]}")
                record(h, "e3", "PASS" if status[name] == "match" else "FAIL", f"variable={name} status={status[name]}")
            if any(v != "match" for v in status.values()):
                raise Refuse("E3", "not every required variable matches")
            env = pg_env(url)
            if psql(h, env, "SELECT 1", "E3") != ["1"]:
                raise Refuse("E3", "SELECT 1 did not return 1")
            say(h, "eligibility: E3 PASS (database SELECT 1)")
            if psql(h, env, "SELECT version_num FROM alembic_version", "E2") != [head]:
                raise Refuse("E2", "alembic_version is not the single cutover head")
            say(h, f"eligibility: E2 PASS head={head}")
            incident = open_incident(h)
            say(h, f"eligibility: E5 PASS incident={incident}")
            rec = recorded_deadline(h, "7")
            say(h, f"eligibility: eligibility_digest={eligibility_digest(e1_digest, head)} "
                   f"deadline={'none' if rec is None else utc(rec)}")
            say(h, "eligibility: E4 is the approver's signed statement, not a host check")
            return 0
        except Refuse as r:
            say(h, f"eligibility: FAIL {r.check}: {r.reason}")
            return 1


def main(argv, h=None):
    h = h or Host()
    os.umask(0o077)
    cmd, args = (argv[0] if argv else ""), argv[1:]
    if cmd == "render-unit":            # reads the preserved unit copy and prints; changes nothing
        return _cli_render(h, args)
    if os.geteuid() != h.trusted_uid:
        say(h, "cth_fallback: must run as root")
        return 2
    try:
        if cmd in ("gate", "record", "check", "expire", "layers", "eligibility") and not args:
            return {"gate": cmd_gate, "record": cmd_record, "check": cmd_check, "expire": cmd_expire,
                    "layers": cmd_layers, "eligibility": cmd_eligibility}[cmd](h)
        if cmd == "manifest" and len(args) == 2 and args[0] == "--cutover-head":
            return cmd_manifest(h, args[1])
        if cmd in ("extend", "revoke", "accept") and len(args) == 1:
            return {"extend": cmd_extend, "revoke": cmd_revoke, "accept": cmd_accept}[cmd](h, os.path.abspath(args[0]))
        if cmd == "stop" and len(args) == 2 and args[0] == "--class":
            return cmd_stop(h, args[1])
    except Exception as exc:   # a broken host must never look like a pass
        reason = exc.reason if isinstance(exc, Refuse) else type(exc).__name__
        say(h, f"{cmd}: ERR {reason}")
        if cmd in ("check", "expire", "revoke"):
            enforce(h, f"{cmd}-error")
        elif cmd in ("gate", "record"):
            with contextlib.suppress(Exception):
                mask_after_refusal(h)
        return 1
    say(h, "usage: see the header of cth_fallback.py")
    return 2


def _cli_render(h, args):
    tree, unit, dropins = None, None, []
    for flag, value in zip(args[::2], args[1::2]):
        if flag == "--tree" and tree is None:
            tree = value
        elif flag == "--unit" and unit is None:
            unit = value
        elif flag == "--dropin":
            dropins.append(value)
        else:
            unit = tree = None
            break
    if len(args) % 2 or not tree or not unit:
        say(h, "render-unit: usage: --tree DIR --unit FILE [--dropin FILE ...]")
        return 2
    template_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cth-root-fallback.service.in")
    try:
        with open(template_path) as f:
            template = f.read()
        texts = []
        # Drop-ins apply after the fragment, in file-name order (systemd's order within one unit's .d directory).
        for u in [unit] + sorted(dropins, key=os.path.basename):
            with open(u) as f:
                texts.append((os.path.basename(u), f.read()))
        out = render_unit(template, tree, texts)
    except (OSError, UnicodeDecodeError):
        say(h, "render-unit: ERR a file could not be read")
        return 1
    except Refuse as r:
        say(h, f"render-unit: REFUSED {r.reason}")
        return 1
    (h.stdout or sys.stdout).write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
