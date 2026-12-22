#!/usr/bin/python3 -I
"""Staging-only validation harness for the production service-account separation.

Run on the staging droplet as root:  /usr/bin/python3 -I svcval.py <subcommand> [options]
Python stdlib only; never invoke the application's venv interpreter. Not for production.

Every check records {id, kind, scope, observed, verdict}. kind is ACTUAL (observed on the real
service/host), RECONSTRUCTED (a probe that reproduces selected properties of the service context),
HARNESS (self-test of the harness) or MANUAL (owner-observed, entered with `note`).
A missing tool, a failed command, empty or partial output or an unexpected format is ERR, never PASS;
`verdict()` treats ERR like FAIL. Denials are classified by errno name, never by message wording.
"""
import argparse, csv, grp, io, json, os, pwd, re, shlex, subprocess, sys, textwrap, time

PY = "/usr/bin/python3"
SVC = "classroom-economy"
CGROUP = f"/sys/fs/cgroup/system.slice/{SVC}.service/cgroup.procs"
STAGE = "/root/cth-stage"
RESULTS = f"{STAGE}/results.jsonl"
HERE = os.path.dirname(os.path.abspath(__file__))
UNIT_REPO = os.path.normpath(os.path.join(HERE, "../../production/classroom-economy.service"))
SOP_DEFAULT = "/opt/classroom-economy/docs/STANDARD_OPERATING_PROCEDURES/DEPLOYMENT/SOP-DEP-002_Production_Transition_Runbook.md"
UNIT_INSTALLED = f"/usr/local/lib/systemd/system/{SVC}.service"  # /etc/systemd/system stays free for `systemctl mask`
ZERO_CAP = "0" * 16
LOG_PAT = r"Permission denied|Read-only file system|PermissionError|EACCES|EROFS|Errno 13|Errno 30"

# ---------------------------------------------------------------- pure functions (unit-tested)

def parse_status(text):
    """Parse /proc/<pid>/status; raise ValueError if any required field is missing or malformed."""
    f = {}
    for line in text.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            f[k.strip()] = v.strip()
    out = {}
    for k in ("Uid", "Gid"):
        parts = f.get(k, "").split()
        if len(parts) != 4 or not all(p.isdigit() for p in parts):
            raise ValueError(f"{k} missing or not four fields")
        out[k.lower()] = tuple(int(p) for p in parts)
    if "Groups" not in f or not all(p.isdigit() for p in f["Groups"].split()):
        raise ValueError("Groups missing or malformed")
    out["groups"] = {int(p) for p in f["Groups"].split()}
    for k in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"):
        if not re.fullmatch(r"[0-9a-f]{16}", f.get(k, "")):
            raise ValueError(f"{k} missing or malformed")
        out[k] = f[k]
    if f.get("NoNewPrivs") not in ("0", "1"):
        raise ValueError("NoNewPrivs missing")
    out["nnp"] = int(f["NoNewPrivs"])
    return out


def check_identity(text, uid, gid, extra_gid):
    """Failures for one process. Groups must be exactly {extra_gid}; the primary gid may also be listed
    (the kernel lists it only when the supplementary list contains it)."""
    try:
        st = parse_status(text)
    except ValueError as e:
        return [f"unparseable status: {e}"]
    bad = []
    if st["uid"] != (uid,) * 4:
        bad.append(f"Uid {st['uid']} != {uid} x4")
    if st["gid"] != (gid,) * 4:
        bad.append(f"Gid {st['gid']} != {gid} x4")
    if st["groups"] - {gid} != {extra_gid}:
        bad.append(f"Groups {sorted(st['groups'])} != {{{extra_gid}}} (+ primary {gid})")
    for k in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"):
        if st[k] != ZERO_CAP:
            bad.append(f"{k}={st[k]}")
    if st["nnp"] != 1:
        bad.append("NoNewPrivs != 1")
    return bad


_BOOLS = {"NoNewPrivileges", "ProtectHome", "PrivateTmp", "PrivateDevices", "PrivateIPC"}
_KEYS = ["User", "Group", "SupplementaryGroups", "WorkingDirectory", "ProtectSystem", "UMask", "LimitCORE",
         "RuntimeDirectory", "RuntimeDirectoryMode", "LogsDirectory", "LogsDirectoryMode", "StateDirectory", "StateDirectoryMode", "Restart",
         "CapabilityBoundingSet"] + sorted(_BOOLS)
_EMPTY = ["StateDirectory", "ReadWritePaths", "ReadOnlyPaths", "InaccessiblePaths"]   # empty unless the unit sets it


def unit_expected(text):
    """Expected `systemctl show` values, parsed from the repository unit file."""
    exp, env = {}, []
    for line in text.splitlines():
        line = line.strip()
        if not line or line[0] in "#;[" or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k == "Environment":
            env.append(v.strip())
        elif k in _KEYS:
            exp[k] = "yes" if k in _BOOLS and v.strip().lower() in ("true", "yes", "1", "on") else v.strip()
        elif k == "ExecStart":
            exp["ExecStart"] = v.strip()
    exp["Environment"] = sorted(env)
    for k in _EMPTY:
        exp.setdefault(k, "")
    return exp


def compare_unit_properties(expected, actual):
    """Mismatch strings between expected values and `systemctl show` values; a missing actual key mismatches."""
    bad = []
    for k, want in expected.items():
        if k not in actual:
            bad.append(f"{k}: not reported"); continue
        got = actual[k]
        if k == "Environment":
            got = sorted(shlex.split(got))
        elif k == "ExecStart":   # show prints a struct; the unit's command line must appear in argv[]=
            if f"argv[]={want}" not in got:
                bad.append("ExecStart: argv does not match unit")
            continue
        if got != want:
            bad.append(f"{k}: got {got!r} want {want!r}")
    return bad


def classify_errno(name):
    if name == "OK":
        return "OK"
    if name in ("EACCES", "EPERM"):
        return "DENIED"
    if name == "EROFS":
        return "READONLY"
    if name in ("ENOENT", "ENOTDIR"):
        return "ABSENT"
    return "ERR:" + name


_OK_TOKEN = {"read": "READABLE", "list": "READABLE", "write-file": "WRITABLE", "write-dir": "WRITABLE", "connect": "CONNECTED", "keep": "WRITABLE", "unlink": "WRITABLE"}


def classify_probe(mode, stdout):
    """One token from a probe's output; anything unrecognised is ERR:HARNESS."""
    lines = [l.strip() for l in (stdout or "").splitlines() if l.strip()]
    last = lines[-1] if lines else ""
    if last == "OK" and mode in _OK_TOKEN:
        return _OK_TOKEN[mode]
    if re.fullmatch(r"E[A-Z0-9]+", last):
        return classify_errno(last)
    return "ERR:HARNESS"


def probe_matches(got, expect_re):
    return re.fullmatch(expect_re, got) is not None


def refusal_matches(rc, stderr, want_rc, token_re):
    """A refusal counts only when the exit code AND a stderr line starting with the specific reason match."""
    return rc == want_rc and any(re.match(token_re, l) for l in (stderr or "").splitlines())


def window_lines(lines, token):
    for i, l in enumerate(lines):
        if token in l:
            return lines[i + 1:]
    raise ValueError("window marker not found in log")


def log_window_count(lines, token, pattern, exclude=None):
    """Matches strictly after the marker line; a missing marker raises."""
    rx = re.compile(pattern, re.I)
    return sum(1 for l in window_lines(lines, token) if rx.search(l) and not (exclude and exclude in l))


def parse_getfacl(text):
    out, cur = [], None
    for line in text.splitlines():
        if line.startswith("# file:"):
            cur = {"file": line[7:].strip(), "owner": "", "group": "", "entries": []}
            out.append(cur)
        elif cur is None:
            continue
        elif line.startswith("# owner:"):
            cur["owner"] = line[8:].strip()
        elif line.startswith("# group:"):
            cur["group"] = line[8:].strip()
        elif line and not line.startswith(("#", "default:")):
            parts = line.split("#")[0].split(":")
            if len(parts) == 3:
                cur["entries"].append((parts[0], parts[1], parts[2].strip()))
    return out


def acl_writable_by(acl, user, groups):
    mask = next((p for t, q, p in acl["entries"] if t == "mask"), "rwx")
    for t, q, p in acl["entries"]:
        if "w" not in p:
            continue
        if t == "user" and q == "":
            hit = acl["owner"] == user
        elif t == "user":
            hit = q == user and "w" in mask
        elif t == "group" and q == "":
            hit = acl["group"] in groups and "w" in mask
        elif t == "group":
            hit = q in groups and "w" in mask
        else:
            hit = t == "other"
        if hit:
            return True
    return False


def unsafe_reasons(mode, uid, gid, acl, svc_uid, svc_gids, user, group_names):
    """Why the service account could write (or has replaced) this path; empty = clean."""
    r = []
    if uid != 0:
        r.append(f"owner uid {uid} is not root")
    if gid in svc_gids and mode & 0o020:
        r.append("group-writable by a service group")
    if mode & 0o002:
        r.append("world-writable")
    if acl and any(acl_writable_by(a, user, group_names) for a in acl):
        r.append("ACL grants write")
    return r


def verdict(results, expected_ids):
    """PASS only if results are non-empty, every expected id is present and PASS, and nothing is FAIL/ERR."""
    if not results or not expected_ids:
        return "FAIL"
    seen = {}
    for r in results:
        seen.setdefault(r.get("id"), []).append(r.get("verdict"))
    if any(v in ("FAIL", "ERR") for vs in seen.values() for v in vs):
        return "FAIL"
    if any(i not in seen for i in expected_ids):
        return "FAIL"
    return "PASS" if all(all(v == "PASS" for v in seen[i]) for i in expected_ids) else "FAIL"


# ---- gate staging (pure parts)
EVIDENCE_MAX_AGE = 7200   # guarded-deploy.sh MAX_EVIDENCE_AGE_SECONDS
SIGNERS_MARKER = "# cth-svcval staging signer; created by svcval gate-setup, never production material"
_PLAN = {  # case id -> (evidence kind, stub mode); evidence is valid wherever the refusal must come from elsewhere
    "G3a": ("missing", "closed"), "G3b": ("valid", "closed"), "G3c": ("valid", "closed"), "G3d": ("valid", "closed"),
    "G3e": ("tampered", "closed"), "G3f": ("stale", "closed"), "G3g": ("wrong-revision", "closed"),
    "G3h": ("valid", "open"), "G3i": ("valid", "wrong"), "G3j": ("valid", "closed"),
    "G4": ("valid", "closed"),
}


def case_plan(case_id):
    if case_id not in _PLAN:
        raise ValueError(f"unknown gate case {case_id}")
    return _PLAN[case_id]


def build_evidence(kind, sha, now_epoch):
    """Evidence JSON text for a case, or None for 'missing'. `now_epoch` is read once by the caller."""
    if kind == "missing":
        return None
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("sha must be 40 lowercase hex")
    rev = sha[:-1] + ("0" if sha[-1] != "0" else "1") if kind == "wrong-revision" else sha
    age = EVIDENCE_MAX_AGE + 3600 if kind == "stale" else 60
    taken = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_epoch - age))
    return json.dumps({"revision": rev, "manifest_sha256": "5" * 64, "taken_at": taken, "staging_only": True})


def tamper(text):
    """Change signed content without re-signing (the signature must then fail to verify)."""
    return text.replace("5" * 64, "6" * 64, 1) if "5" * 64 in text else text + " "


def signers_ok(existing, expected_line):
    """True when it is safe to (re)use the allowed_signers file: absent/empty, or created by this tool and unchanged."""
    if existing is None or not existing.strip():
        return True
    lines = [l for l in existing.splitlines() if l.strip()]
    return SIGNERS_MARKER in lines and [l for l in lines if not l.startswith("#")] == [expected_line]


SQL_ANCHOR = "**Balance baseline**"
FP_COLUMNS = ["classes", "account_rows", "txns", "ledger_posted_cents", "snapshot_cents", "pending_cents", "mismatched_rows", "fingerprint"]


def extract_step8_sql(doc):
    """The first ```sql block after the step 8 'Balance baseline' anchor, verbatim."""
    i = doc.find(SQL_ANCHOR)
    if i < 0:
        raise ValueError("step 8 anchor not found in SOP document")
    m = re.search(r"```sql\n(.*?)\n\s*```", doc[i:], re.S)
    if not m:
        raise ValueError("step 8 sql block not found")
    return textwrap.dedent(m.group(1)).strip().rstrip(";") + ";"


def parse_fingerprint_csv(text):
    rows = list(csv.reader(io.StringIO(text.strip()))) if text.strip() else []
    if len(rows) != 2 or rows[0] != FP_COLUMNS or len(rows[1]) != len(FP_COLUMNS):
        raise ValueError("unexpected psql output: need exactly the header and one row with the step 8 columns")
    d = dict(zip(FP_COLUMNS, rows[1]))
    if not d["fingerprint"]:
        raise ValueError("fingerprint is empty (no ledger data)")
    for k in FP_COLUMNS[:-1]:
        if not re.fullmatch(r"-?[0-9]+", d[k]):
            raise ValueError(f"column {k} is not an integer")
    return d

# ---------------------------------------------------------------- execution helpers (Linux only)

class ToolMissing(RuntimeError):
    pass


def sh(argv, timeout=60, stdin=None, cwd=None):
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, stdin=stdin if stdin is not None else subprocess.DEVNULL, cwd=cwd)
    except FileNotFoundError:
        raise ToolMissing(f"tool missing: {argv[0]}")
    return p.returncode, p.stdout, p.stderr


def sha256_file(path):   # read errors propagate; callers record ERR
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Rec:
    def __init__(self, sub):
        self.sub, self.run, self.rows, self.expected = sub, time.time_ns(), [], []

    def add(self, id, kind, scope, observed, v):
        self.rows.append({"sub": self.sub, "run": self.run, "id": id, "kind": kind, "scope": scope,
                          "observed": str(observed)[:300], "verdict": v})
        print(f"{id:<14} {v:<4} {kind:<13} {scope:<10} {str(observed)[:160]}")

    def chk(self, id, kind, scope, fn):
        self.expected.append(id)
        try:
            v, obs = fn()
        except Exception as e:   # includes ToolMissing, OSError, ValueError: all ERR
            v, obs = "ERR", f"{type(e).__name__}: {e}"
        self.add(id, kind, scope, obs, v)

    def finish(self, static_ids=()):
        ids = list(dict.fromkeys(list(static_ids) + self.expected))
        v = verdict(self.rows, ids)
        os.makedirs(STAGE, mode=0o700, exist_ok=True)
        with open(RESULTS, "a") as f:
            f.write(json.dumps({"sub": self.sub, "run": self.run, "id": "META", "expected": ids}) + "\n")
            for r in self.rows:
                f.write(json.dumps(r) + "\n")
        print(f"{self.sub.upper()} VERDICT: {v}")
        return 0 if v == "PASS" else 1


def yn(ok, obs):
    return ("PASS" if ok else "FAIL"), obs


def service_ctx():
    """(main pid, worker pid, cgroup pids) of the live service; fails if the cgroup file is missing or empty."""
    with open(CGROUP) as f:
        pids = [int(x) for x in f.read().split()]
    if not pids:
        raise RuntimeError("cgroup.procs empty")
    main = int(sh(["systemctl", "show", "-p", "MainPID", "--value", SVC])[1].strip() or 0)
    if main < 2:
        raise RuntimeError("no main pid")
    worker = next((p for p in pids if p != main), main)
    return main, worker, pids


def status_text(pid):
    with open(f"/proc/{pid}/status") as f:
        return f.read()


PROBE = r'''
import os, sys, errno, socket, tempfile, json
m, p = sys.argv[1], sys.argv[2]
try:
    if m == "self":
        print(json.dumps({"status": open("/proc/self/status").read(), "mntns": os.readlink("/proc/self/ns/mnt")}))
    elif m == "read": open(p, "rb").read(1); print("OK")
    elif m == "list": os.listdir(p); print("OK")
    elif m == "write-file": open(p, "r+b").close(); print("OK")
    elif m == "write-dir":
        fd, t = tempfile.mkstemp(dir=p, prefix=".cthprobe-"); os.close(fd); os.unlink(t); print("OK")
    elif m == "keep": open(os.path.join(p, ".cth-priv-probe"), "w").close(); print("OK")
    elif m == "unlink": os.unlink(os.path.join(p, ".cth-priv-probe")); print("OK")
    elif m == "connect":
        s = socket.socket(socket.AF_UNIX); s.settimeout(3); s.connect(p); s.close(); print("OK")
    else: print("BADMODE")
except OSError as e:
    print(errno.errorcode.get(e.errno, "EUNKNOWN"))
'''


def svc_prefix(worker, uid, gid, groups, reset_env=True, wd=None):
    """The one place the reconstructed service context is spelled: nsenter into the worker's mount namespace,
    then (non-root service) setpriv to its uid/gid/groups with no-new-privs and every capability set emptied."""
    ns = ["nsenter", "--target", str(worker), "--mount"] + ([f"--wd={wd}"] if wd else []) + ["--"]
    if uid == 0:   # root service (old layout): same namespace, no privilege drop
        return ns
    gl = ",".join(map(str, sorted(groups))) or str(gid)
    return ns + ["setpriv", f"--reuid={uid}", f"--regid={gid}", f"--groups={gl}", "--no-new-privs",
                 "--inh-caps=-all", "--ambient-caps=-all", "--bounding-set=-all"] + (["--reset-env"] if reset_env else [])


def svc_argv_violations(argv, uid, gid, groups):
    """Defects in a service-context argv (empty = faithful). Used before every svc-exec and by the tests."""
    if uid == 0:
        return [] if argv[:1] == ["nsenter"] and "--mount" in argv else ["no nsenter --mount"]
    need = ["nsenter", "--mount", "setpriv", f"--reuid={uid}", f"--regid={gid}",
            f"--groups={','.join(map(str, sorted(groups))) or gid}", "--no-new-privs", "--inh-caps=-all", "--ambient-caps=-all", "--bounding-set=-all"]
    return [f"missing {n}" for n in need if n not in argv]


def parse_environ(raw):
    """/proc/<pid>/environ bytes -> dict (never printed)."""
    out = {}
    for item in raw.split(b"\0"):
        if b"=" in item:
            k, v = item.split(b"=", 1)
            out[k.decode(errors="replace")] = v.decode(errors="replace")
    return out


def wrapper(kind, ctx=None):
    """argv prefix. 'svc' reconstructs the service context: same mount namespace, uid/gid/groups, no-new-privs, no caps."""
    if kind == "host":
        return []
    if kind == "broken":
        return ["/nonexistent-interpreter-for-harness-test"]
    if kind == "cthapp_host":
        return ["setpriv", "--reuid=cthapp", "--regid=cthapp", "--init-groups", "--no-new-privs", "--reset-env"]
    if kind == "nobody_host":
        return ["setpriv", "--reuid=nobody", "--regid=nogroup", "--clear-groups", "--no-new-privs", "--reset-env"]
    if kind == "svc_rootns":
        return svc_prefix(ctx["worker"], 0, 0, ())
    return svc_prefix(ctx["worker"], ctx["uid"], ctx["gid"], ctx["groups"])


def probe(kind, mode, path, ctx=None):
    try:
        rc, out, _ = sh(wrapper(kind, ctx) + [PY, "-I", "-c", PROBE, mode, path], timeout=20)
    except (ToolMissing, OSError, subprocess.TimeoutExpired):
        return "ERR:HARNESS"
    return classify_probe(mode, out)


def real_ctx(worker_pid=None):
    main, worker, pids = service_ctx()
    st = parse_status(status_text(worker))
    return {"main": main, "worker": worker, "pids": pids, "uid": st["uid"][0], "gid": st["gid"][0], "groups": st["groups"], "st": st}

# ---------------------------------------------------------------- subcommands

def sub_baseline_old(a):
    R = Rec("baseline-old")
    ctx = real_ctx()
    R.chk("BL0", "ACTUAL", "service", lambda: yn(ctx["uid"] == 0 and ctx["st"]["nnp"] == 0 and ctx["st"]["CapEff"] != ZERO_CAP, f"uid={ctx['uid']} nnp={ctx['st']['nnp']} CapEff={ctx['st']['CapEff']}"))
    for id, exp, mode, path in [("BL1", "READABLE", "read", a.cred), ("BL2", "READABLE", "read", f"{a.old_root}/.env"),
                                ("BL3", "WRITABLE", "write-file", f"{a.old_root}/wsgi.py"), ("BL4", "WRITABLE", "write-dir", a.old_root),
                                ("BL5", "WRITABLE", "write-file", "/etc/hostname"), ("BL6", "READABLE", "list", a.gate_dir)]:
        R.chk(id, "RECONSTRUCTED", "service", lambda m=mode, p=path, e=exp: (lambda g: yn(g == e, f"{g} {p}"))(probe("svc", m, p, ctx)))
    return R.finish()


def sub_identity(a):
    R = Rec("identity")
    cth, ssg = pwd.getpwnam("cthapp"), grp.getgrnam("cth-student-setup").gr_gid
    def pids():
        with open(CGROUP) as f:
            ps = [int(x) for x in f.read().split()]
        return yn(len(ps) >= 2, f"{len(ps)} pids {ps} (master + worker expected)"), ps
    ps = []
    def cg():
        nonlocal ps
        (v, o), ps = pids(); return v, o
    R.chk("IDN-CGROUP", "ACTUAL", "service", cg)
    for p in ps:
        R.chk(f"IDN-PID-{p}", "ACTUAL", "service", lambda p=p: (lambda b: yn(not b, f"pid {p} " + ("ok" if not b else "; ".join(b))))(check_identity(status_text(p), cth.pw_uid, cth.pw_gid, ssg)))
    show = lambda: dict(l.split("=", 1) for l in sh(["systemctl", "show", SVC, "--no-pager"])[1].splitlines() if "=" in l)
    unit = open(UNIT_REPO).read()
    def props():
        s = show(); b = compare_unit_properties(unit_expected(unit), s)
        main = int(s.get("MainPID", 0)); cwd = os.readlink(f"/proc/{main}/cwd")
        if cwd != unit_expected(unit).get("WorkingDirectory"): b.append(f"cwd {cwd}")
        return yn(not b, "; ".join(b) or "all expected properties match the repository unit")
    R.chk("IDN-PROPS", "ACTUAL", "service", props)
    R.chk("IDN-DROPIN", "ACTUAL", "service", lambda: (lambda s: yn(s.get("DropInPaths", "x") == "", f"DropInPaths=[{s.get('DropInPaths')}]"))(show()))
    R.chk("IDN-FRAG", "ACTUAL", "service", lambda: (lambda s, h: yn(s.get("FragmentPath") == UNIT_INSTALLED and len(h) == 1, f"{s.get('FragmentPath')} headers={len(h)}"))(
        show(), [l for l in sh(["systemctl", "cat", SVC])[1].splitlines() if l.startswith("# /")]))
    R.chk("IDN-UNITSHA", "ACTUAL", "service", lambda: (lambda x, y: yn(x == y, f"installed={x[:12]} repo={y[:12]}"))(sha256_file(UNIT_INSTALLED), sha256_file(UNIT_REPO)))
    return R.finish(["IDN-CGROUP", "IDN-PROPS", "IDN-DROPIN", "IDN-FRAG", "IDN-UNITSHA"])


def matrix(a, ctx, rw):
    A, C = a.app, a.cred
    m = [("S1", "ERR:HARNESS", "read", "/etc/hostname", "broken"), ("S2", "READABLE", "read", "/etc/hostname", "svc"),
         ("S3", "ABSENT", "read", "/nonexistent-cth-probe", "svc"), ("S4", "ERR:EISDIR", "read", "/etc", "svc"),
         ("K1", "READABLE", "read", C, "host"), ("K2", "READABLE", "read", f"{A}/.env", "svc"), ("K3", "READABLE", "read", f"{A}/wsgi.py", "svc"),
         ("K4", "READABLE", "list", f"{A}/venv/bin", "svc"), ("K5", "WRITABLE", "write-dir", "/run/classroom-economy", "svc"),
         ("K6", "WRITABLE", "write-dir", "/var/log/classroom-economy", "svc"), ("K7", "WRITABLE", "write-dir", "/tmp", "svc"),
         ("K8", "WRITABLE", "write-dir", "/var/tmp", "svc"), ("K9", "WRITABLE", "write-dir", rw, "cthapp_host"),
         ("K10", "READABLE", "read", "/proc/1/environ", "host"), ("K11", "READABLE", "list", "/srv/cth-docs/current/docs", "svc"),
         ("K12", "CONNECTED", "connect", "/run/cth-student-setup/redis.sock", "svc"), ("K13", "READABLE", "read", "/var/log/classroom-economy/app.log", "svc"),
         ("K14", "WRITABLE", "write-dir", "/var/lib/classroom-economy", "svc"),
         ("N1", "DENIED|ABSENT", "read", C, "svc"), ("N2", "ABSENT", "read", C, "svc_rootns"),
         ("N3", "DENIED|ABSENT", "read", f"{a.gate_dir}/guarded-deploy.sh", "svc"), ("N4", "DENIED|ABSENT", "list", "/root", "svc"),
         ("N5", "DENIED|ABSENT", "read", f"{a.old_root}/.env", "svc"), ("N6", "DENIED|ABSENT", "read", "/root/cth-rollback/SHA256SUMS", "svc"),
         ("N7", "DENIED|ABSENT", "write-dir", a.gate_dir, "svc"), ("N8", "DENIED|ABSENT", "write-file", C, "svc")]
    ro = "DENIED|READONLY"
    m += [(f"N{9+i}", ro, mode, p, "svc") for i, (mode, p) in enumerate([
        ("write-file", f"{A}/wsgi.py"), ("write-file", f"{A}/.env"), ("write-dir", A), ("write-dir", f"{A}/app"), ("write-dir", f"{A}/venv/bin"),
        ("write-file", f"{A}/venv/bin/gunicorn"), ("write-dir", "/etc"), ("write-file", "/etc/hostname"), ("write-dir", "/usr/local/bin"),
        ("write-dir", "/usr/lib"), ("write-dir", "/srv/cth-docs"), ("write-dir", "/srv/cth-docs/current/docs")])]
    m += [("N21", "READONLY", "write-dir", rw, "svc"), ("N22", ro, "write-dir", "/var/lib", "svc"), ("N23", "DENIED", "read", "/proc/1/environ", "svc"),
          ("N24", ro, "write-dir", "/run", "svc"), ("N25", ro, "write-dir", "/var/log", "svc"),
          ("N26", "DENIED", "connect", "/run/cth-student-setup/redis.sock", "nobody_host")]
    return m


def verify_reconstruction(ctx):
    """RC0: the reconstructed probe must equal the real worker on uid/gid/groups/caps/no-new-privs/mount namespace."""
    rc, out, _ = sh(wrapper("svc", ctx) + [PY, "-I", "-c", PROBE, "self", ""])
    d = json.loads(out.strip().splitlines()[-1]); mine = parse_status(d["status"]); real = ctx["st"]
    bad = [k for k in ("uid", "gid", "groups", "CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb", "nnp") if mine[k] != real[k]]
    if d["mntns"] != os.readlink(f"/proc/{ctx['worker']}/ns/mnt"): bad.append("mntns")
    if d["mntns"] == os.readlink("/proc/1/ns/mnt"): bad.append("mntns is the host namespace")
    return yn(not bad, f"differs from real worker {ctx['worker']} in: {bad}" if bad else f"probe == worker on uid/gid/groups/caps/nnp/mntns {d['mntns']}")


def sub_svc_exec(a):
    """Run a command in the RECONSTRUCTED service context (environment from the worker, never printed)."""
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    if not cmd:
        print("svc-exec: no command\nSVC-EXEC VERDICT: ERR", file=sys.stderr); return 1
    ctx = real_ctx()
    ok, why = verify_reconstruction(ctx)
    if ok != "PASS":
        print(f"svc-exec: ERR reconstruction check RC0 failed: {why}", file=sys.stderr); return 1
    argv = svc_prefix(ctx["worker"], ctx["uid"], ctx["gid"], ctx["groups"], reset_env=False, wd=a.app) + cmd
    if svc_argv_violations(argv, ctx["uid"], ctx["gid"], ctx["groups"]):
        print("svc-exec: ERR argv is not faithful", file=sys.stderr); return 1
    env = parse_environ(open(f"/proc/{ctx['worker']}/environ", "rb").read())
    for kv in a.env:
        k, _, v = kv.partition("="); env[k] = v
    return subprocess.run(argv, env=env).returncode


def sub_isolation(a):
    R = Rec("isolation")
    ctx = real_ctx()
    # Reconstruction check first: the probe must report the same identity/caps/namespace as the real worker.
    R.chk("RC0", "RECONSTRUCTED", "service", lambda: verify_reconstruction(ctx))
    rw = "/var/lib/cth-stage-rwprobe"
    cth = pwd.getpwnam("cthapp"); os.makedirs(rw, exist_ok=True); os.chown(rw, cth.pw_uid, cth.pw_gid)
    try:
        for id, exp, mode, path, w in matrix(a, ctx, rw):
            kind = "HARNESS" if id.startswith("S") else ("RECONSTRUCTED" if w.startswith("svc") else "ACTUAL")
            R.chk(id, kind, "service" if w.startswith("svc") else "host", lambda e=exp, m=mode, p=path, w=w: (lambda g: yn(probe_matches(g, e), f"got={g} expect={e} {m} {p}"))(probe(w, m, p, ctx)))
        def private(d):   # PrivateDevices/PrivateIPC: whatever the service creates in d must not be visible on the host
            def f():
                tok = probe("svc", "keep", d, ctx)
                if tok != "WRITABLE":
                    return yn(tok in ("DENIED", "READONLY", "ABSENT"), f"service cannot create in {d}: {tok}")
                seen = os.path.exists(os.path.join(d, ".cth-priv-probe"))
                clean = probe("svc", "unlink", d, ctx)
                return yn(not seen and clean == "WRITABLE", f"service-created file visible on host={seen}; cleanup={clean}")
            return f
        R.chk("V1", "RECONSTRUCTED", "service", private("/dev/shm")); R.chk("V2", "RECONSTRUCTED", "service", private("/dev/mqueue"))
        def wr():
            rc, out, _ = sh(wrapper("svc", ctx) + ["/usr/bin/find", "/", "(", "-path", "/proc", "-o", "-path", "/sys", ")", "-prune", "-o", "-type", "d", "-writable", "-print"], timeout=300)
            if rc not in (0, 1): raise RuntimeError(f"find rc={rc}")
            ok = re.compile(r"^(/run/classroom-economy|/var/log/classroom-economy|/var/lib/classroom-economy|/tmp|/var/tmp|/var/lib/cth-stage-rwprobe|/dev/shm|/dev/mqueue)(/|$)")   # /dev/* privacy is V1/V2
            extra = sorted(l for l in out.splitlines() if l and not ok.match(l))
            return yn(not extra, f"{len(extra)} unexpected writable dirs: {extra[:8]}")
        R.chk("R2", "RECONSTRUCTED", "service", wr)
    finally:
        try: os.rmdir(rw)
        except OSError: pass
    return R.finish()


def acl_of(path):
    return parse_getfacl(sh(["getfacl", "-p", path])[1])


def sub_rootpath(a):
    R = Rec("rootpath")
    cth, ssg = pwd.getpwnam("cthapp"), grp.getgrnam("cth-student-setup").gr_gid
    gids, gnames = {cth.pw_gid, ssg}, {"cthapp", "cth-student-setup"}
    def chain(path):
        p, bad = os.path.realpath(path), []
        parts = ["/"] + [os.path.join("/", *p.split("/")[1:i + 1]) for i in range(1, len(p.split("/")))]
        for q in parts:
            st = os.stat(q)
            r = unsafe_reasons(st.st_mode, st.st_uid, st.st_gid, acl_of(q), cth.pw_uid, gids, "cthapp", gnames)
            if r: bad.append(f"{q}: {', '.join(r)}")
        return bad, p
    inputs = [a.app, f"{a.app}/.env", f"{a.app}/requirements.txt", f"{a.app}/migrations", f"{a.app}/wsgi.py", f"{a.app}/venv/bin/python", UNIT_INSTALLED]
    inputs += [os.path.join(a.gate_dir, f) for f in sorted(os.listdir(a.gate_dir)) if os.path.isfile(os.path.join(a.gate_dir, f))]
    path = f"{a.app}/venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    for b in ["git", "pip", "python3", "flask", "ssh-keygen", "flock", "curl", "systemctl", "chown", "getfacl", "nsenter", "setpriv"]:
        found = next((os.path.join(d, b) for d in path.split(":") if os.access(os.path.join(d, b), os.X_OK)), None)
        if found is None: R.chk(f"R5-{b}", "ACTUAL", "host", lambda b=b: ("ERR", f"{b} not found")); continue
        inputs.append(found)
    for i, p in enumerate(inputs):
        def one(p=p):
            bad, real = chain(p)
            return yn(not bad, f"{p} -> {real}: " + ("clean" if not bad else "; ".join(bad)))
        R.chk(f"R4-{i:02d}", "ACTUAL", "host", one)
    def tree():
        n = 0
        for t in [a.app, a.gate_dir, a.old_root, "/srv/cth-docs", "/root/cth-rollback"] + a.tree:
            if not os.path.isdir(t): continue
            for d, ds, fs in os.walk(t, followlinks=False, onerror=lambda e: (_ for _ in ()).throw(e)):
                for x in ds + fs:
                    s = os.lstat(os.path.join(d, x))
                    if not os.path.islink(os.path.join(d, x)) and (s.st_uid == cth.pw_uid or (s.st_gid in gids and s.st_mode & 0o020) or s.st_mode & 0o002): n += 1
        return yn(n == 0, f"{n} cthapp-owned/service-group-writable/world-writable entries under deploy trees")
    R.chk("R3", "ACTUAL", "host", tree)
    def scan():
        allow = re.compile("|".join(["^/run/classroom-economy", "^/var/log/classroom-economy", "^/var/lib/classroom-economy", "^/run/cth-student-setup", r"^/(var/)?tmp/systemd-private-[^/]*-classroom-economy\.service-", "^/var/lib/cth-stage-rwprobe"] + a.allow))
        un, errs = [], 0
        def onerr(e):
            nonlocal errs; errs += 0 if getattr(e, "errno", 0) == 2 else 1
        for d, ds, fs in os.walk("/", followlinks=False, onerror=onerr):
            ds[:] = [x for x in ds if os.path.join(d, x) not in ("/proc", "/sys", "/dev", "/snap", "/run/user")]
            for x in ds + fs:
                q = os.path.join(d, x)
                try: s = os.lstat(q)
                except OSError as e: errs += e.errno != 2; continue
                if not os.path.islink(q) and (s.st_uid == cth.pw_uid or (s.st_gid in gids and s.st_mode & 0o020)) and not allow.match(q): un.append(q)
        if errs: return "ERR", f"{errs} unreadable entries during scan"
        return yn(not un, f"{len(un)} unexpected cthapp-owned/service-group-writable: {un[:8]}")
    R.chk("R1", "ACTUAL", "host", scan)
    return R.finish(["R1", "R3"])



def run_fingerprint(db, sop, as_user=None):
    """Run step 8's query exactly as written in the SOP, in a read-only transaction; fail closed."""
    sql = extract_step8_sql(open(sop).read())
    argv = (["runuser", "-u", as_user, "--"] if as_user else []) + ["env", "PGOPTIONS=-c default_transaction_read_only=on",
            "psql", "-X", "-q", "--csv", "-v", "ON_ERROR_STOP=1", db]
    rc, out, _ = _psql(argv, f"BEGIN READ ONLY;\n{sql}\nCOMMIT;\n")
    if rc != 0:
        raise RuntimeError(f"psql rc={rc}")
    return parse_fingerprint_csv(out)


def _psql(argv, script):
    try:
        p = subprocess.run(argv, input=script, capture_output=True, text=True, timeout=300)
    except FileNotFoundError:
        raise ToolMissing(f"tool missing: {argv[0]}")
    return p.returncode, p.stdout, p.stderr


def sub_fingerprint(a):
    R = Rec("fingerprint")
    def f():
        d = run_fingerprint(a.db, a.sop, a.as_user); print(json.dumps(d))
        return yn(d["mismatched_rows"] == "0", f"mismatched_rows={d['mismatched_rows']} fingerprint={d['fingerprint']}")
    R.chk("FP", "ACTUAL", "database", f)
    return R.finish(["FP"])


def stage_case(case_id, sha, gate_dir):
    """Stage evidence and the Access stub mode for one gate case; one status line."""
    kind, mode = case_plan(case_id)
    keydir, key = f"{STAGE}/gatekeys", f"{STAGE}/gatekeys/evidence_key"
    signers, ev = f"{gate_dir}/allowed_signers", f"{gate_dir}/evidence/latest.json"
    existing = open(signers).read() if os.path.exists(signers) else None
    if not os.path.exists(key):
        if existing and existing.strip():
            raise RuntimeError(f"{signers} holds keys this tool did not create; refusing (no production material on staging)")
        os.makedirs(keydir, mode=0o700, exist_ok=True)
        if sh(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "cth-release-evidence", "-f", key])[0] != 0:
            raise RuntimeError("ssh-keygen failed")
    pub = open(key + ".pub").read().split()
    line = f'cth-release-evidence namespaces="cth-release" {pub[0]} {pub[1]}'
    if not signers_ok(existing, line):
        raise RuntimeError(f"{signers} does not match the staging signer created by this tool; refusing")
    if not existing or not existing.strip():
        with open(signers, "w") as f:
            f.write(SIGNERS_MARKER + "\n" + line + "\n")
        os.chmod(signers, 0o600)
    os.makedirs(os.path.dirname(ev), mode=0o700, exist_ok=True)
    for f in (ev, ev + ".sig"):
        if os.path.exists(f): os.unlink(f)
    text = build_evidence(kind, sha, int(time.time()))
    if text is not None:
        open(ev, "w").write(text)
        if sh(["ssh-keygen", "-Y", "sign", "-f", key, "-n", "cth-release", ev])[0] != 0:
            raise RuntimeError("ssh-keygen -Y sign failed")
        if kind == "tampered":
            open(ev, "w").write(tamper(text))
    open(f"{STAGE}/gate_mode", "w").write(mode + "\n")
    return f"gate-setup {case_id} OK evidence={kind} stub={mode} sha={sha[:12]}"


def sub_gate_setup(a):
    print(stage_case(a.case, a.sha, a.gate_dir)); return 0


STUB_LOCATION = {"closed": "https://staging.cloudflareaccess.com/cdn-cgi/access/login", "wrong": "https://example.invalid/login"}


def sub_gate_stub(a):
    """Loopback Access stub for the D6 substitution; reads the mode from gate-setup on every request."""
    import http.server
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            mode = open(f"{STAGE}/gate_mode").read().strip()
            if mode in STUB_LOCATION:
                self.send_response(302); self.send_header("Location", STUB_LOCATION[mode])
            else:
                self.send_response(200)
            self.end_headers()
        def log_message(self, *x): pass
    http.server.HTTPServer(("127.0.0.1", a.port), H).serve_forever()


GATE_CASES = [  # id, key, command (None = interactive), exit code, token regex, literal that must appear in the script
    ("G3a", "release", "DEP", 1, r"guarded-deploy: no release evidence at", "no release evidence at"),
    ("G3b", "release", "id", 1, r"guarded-deploy: command does not match a known release operation", "command does not match a known release operation"),
    ("G3c", "release", None, 1, r"guarded-deploy: no command requested", "no command requested"),
    ("G3d", "release", "DEP; id", 1, r"guarded-deploy: command does not match a known release operation", "command does not match a known release operation"),
    ("G3e", "release", "DEP", 1, r"guarded-deploy: release evidence signature does not verify", "release evidence signature does not verify"),
    ("G3f", "release", "DEP", 1, r"guarded-deploy: release evidence is [0-9]+s old", "s old (limit"),
    ("G3g", "release", "DEP", 1, r"guarded-deploy: release evidence is for revision", "release evidence is for revision"),
    ("G3h", "release", "DEP", 1, r"guarded-deploy: Access gate is not closed: probe returned 200", "Access gate is not closed: probe returned"),
    ("G3i", "release", "DEP", 1, r"guarded-deploy: Access gate is not closed: redirect host", "Access gate is not closed: redirect host"),
    ("G3j", "ci", "DEP", 1, r"guarded-ci: command does not match a known CI operation", "command does not match a known CI operation"),
]


def gate_state():
    pid = sh(["systemctl", "show", "-p", "MainPID", "--value", SVC])[1].strip()
    head = sh(["git", "-C", "/opt/classroom-economy", "rev-parse", "HEAD"])[1].strip()
    if not pid or not head: raise RuntimeError("empty state")
    return f"mainpid={pid} head={head}"


def sub_gate(a):
    R = Rec("gate")
    before = gate_state()
    keys = {"release": a.release_key, "ci": a.ci_key}
    dep = f"RELEASE_REVISION='{a.sha}' bash -s"
    for id, key, cmd, rc_want, tok, _ in GATE_CASES:
        def case(id=id, key=key, cmd=cmd, rc_want=rc_want, tok=tok):
            stage_case(id, a.sha, a.gate_dir)
            full = cmd.replace("DEP", dep) if cmd else None
            ssh = ["ssh", "-T", "-i", keys[key], "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=accept-new",
                   "-o", f"UserKnownHostsFile={STAGE}/known_hosts", "-p", str(a.port), f"root@{a.host}"] + ([full] if full else [])
            rc, _, err = sh(ssh, timeout=180)
            return yn(refusal_matches(rc, err, rc_want, tok), f"rc={rc} want rc={rc_want} token~{tok!r} stderr_lines={len(err.splitlines())}")
        R.chk(id, "ACTUAL", "gate", case)
    R.chk("G3-STATE", "ACTUAL", "service", lambda: (lambda after: yn(after == before, f"before=[{before}] after=[{after}]"))(gate_state()))
    return R.finish([c[0] for c in GATE_CASES] + ["G3-STATE"])


def check_migrate_identity(text, uid, gid):
    """Failures for the captured deploy output: exactly one identity line, uid/gid = cthapp's, groups = {gid} only."""
    lines = [l for l in text.splitlines() if "cth-migrate identity" in l]
    if len(lines) != 1:
        return [f"expected exactly one 'cth-migrate identity' line, found {len(lines)}"]
    m = re.fullmatch(r"\s*cth-migrate identity uid=(\d+) gid=(\d+) groups=([\d ]*)\s*", lines[0])
    if not m:
        return [f"unparseable identity line: {lines[0][:80]!r}"]
    got = (int(m[1]), int(m[2]), sorted(int(g) for g in m[3].split()))
    return [] if got == (uid, gid, [gid]) else [f"identity uid={got[0]} gid={got[1]} groups={got[2]}, want uid={uid} gid={gid} groups=[{gid}]"]


def sub_migrate(a):
    """The migration process reported (in the captured G4 deploy output) that it ran as cthapp with no supplementary groups.
    The journal is not consulted: under `systemd-run --pipe` it holds only manager messages attributed to root."""
    R = Rec("migrate"); pw = pwd.getpwnam("cthapp")
    def ran():
        with open(a.deploy_output, errors="replace") as f: text = f.read()
        bad = check_migrate_identity(text, pw.pw_uid, pw.pw_gid)
        return yn(not bad, "; ".join(bad) or f"one identity line: uid={pw.pw_uid} gid={pw.pw_gid} groups=[{pw.pw_gid}] in {a.deploy_output}")
    R.chk("MIG-UID", "ACTUAL", "migration", ran)
    return R.finish(["MIG-UID"])


def sub_logs(a):
    if a.mark:
        tok = f"svcval-window-{time.time_ns()}"
        size = os.path.getsize("/var/log/classroom-economy/app.log")
        sh(["logger", "-t", "cth-svcval", f"WINDOW-MARKER {tok}"]); time.sleep(1)
        sh(["logger", "-t", "cth-svcval", f"CONTROL-{tok} cthapp EACCES Permission denied (synthetic positive control)"])
        json.dump({"token": tok, "iso": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - 2)) + " UTC", "applog_offset": size}, open(a.since or f"{STAGE}/window.json", "w"))
        print("window marker recorded"); return 0
    R = Rec("logs"); w = json.load(open(a.since)); tok = w["token"]
    jr = lambda *x: sh(["journalctl", "--no-pager", "-o", "cat", "--since", w["iso"], *x])[1].splitlines()
    host = jr()
    R.chk("F0", "HARNESS", "host", lambda: (lambda n: yn(n >= 1, f"positive control counted {n}"))(log_window_count(host, tok, r"CONTROL-" + re.escape(tok) + ".*EACCES")))
    def unit():
        lines = [f"{tok}"] + jr("-u", SVC)   # marker precedes all lines of the since-window of the unit journal
        return (lambda n: yn(n == 0, f"unit journal denial lines in window: {n}"))(log_window_count(lines, tok, LOG_PAT))
    R.chk("F1", "ACTUAL", "service", unit)
    def app():
        with open("/var/log/classroom-economy/app.log", "rb") as f:
            f.seek(w["applog_offset"]); data = f.read().decode(errors="replace").splitlines()
        return yn(log_window_count([tok] + data, tok, LOG_PAT) == 0 and len(data) > 0, f"app.log lines in window={len(data)} (must grow) denial lines={log_window_count([tok] + data, tok, LOG_PAT)}")
    R.chk("F2", "ACTUAL", "service", app)
    R.chk("F3", "ACTUAL", "host", lambda: (lambda n: yn(n == 0, f"host journal lines in window (control excluded): {n}"))(
        log_window_count(host, tok, r"cthapp.*(denied|EACCES)|classroom-economy.*(EROFS|Read-only)", exclude="CONTROL-")))
    return R.finish(["F0", "F1", "F2", "F3"])


def launched_from(argv, env_root):
    """Gunicorn was started from a venv under env_root: its interpreter or script (argv[0:2]) sits in a
    directory under it. Only the directory is resolved: a venv's python links to the system binary, so
    /proc/<pid>/exe never points into the venv."""
    root = os.path.realpath(env_root) + "/"
    return any(x.startswith("/") and os.path.realpath(os.path.dirname(x)).startswith(root) for x in argv[:2])


def sub_rollback_state(a):
    R = Rec("rollback-state")
    main, worker, pids = service_ctx()
    R.chk("H3-ACTIVE", "ACTUAL", "service", lambda: (lambda s: yn(s == "active", s))(sh(["systemctl", "is-active", SVC])[1].strip()))
    R.chk("H3-UID", "ACTUAL", "service", lambda: (lambda u: yn(set(u) == {0} and len(u) >= 1, f"uids of {len(pids)} cgroup pids: {sorted(set(u))}"))([parse_status(status_text(p))["uid"][0] for p in pids]))
    R.chk("H3-PATH", "ACTUAL", "service", lambda: (lambda c, l, e: yn(c == a.old_root and launched_from(l, a.old_env), f"cwd={c} launcher={l[:2]} exe={e}"))(
        os.readlink(f"/proc/{main}/cwd"), open(f"/proc/{main}/cmdline", "rb").read().decode().split("\0"), os.path.realpath(f"/proc/{main}/exe")))
    R.chk("H3-HEALTH", "ACTUAL", "service", lambda: (lambda o: yn(o[1].strip() == "ok", f"rc={o[0]} body={o[1].strip()[:20]}"))(sh(["curl", "-fsS", "-m", "3", "http://127.0.0.1:8000/health"])))
    R.chk("H3-NOISOLATION", "ACTUAL", "service", lambda: (lambda g: yn(g == "READABLE", f"service reads synthetic credential: {g} (isolation claim TERMINATED in rollback state)"))(probe("svc", "read", a.cred, real_ctx())))
    def head():
        out = sh([f"{a.old_root}/venv/bin/flask", "db", "heads"], timeout=120, cwd=a.old_root)[1].strip().splitlines()
        cur = sh([f"{a.old_root}/venv/bin/flask", "db", "current"], timeout=120, cwd=a.old_root)[1].strip().splitlines()
        h = [l.split()[0] for l in out if l.strip()]; c = [l.split()[0] for l in cur if l.strip()]
        return yn(len(h) == 1 and h == c and (not a.alembic_before or c == [a.alembic_before]), f"heads={h} current={c} before={a.alembic_before}")
    R.chk("H3-HEAD", "ACTUAL", "database", head)
    def fp():
        d = run_fingerprint(a.db, a.sop, a.as_user)
        return yn(d["mismatched_rows"] == "0" and d["fingerprint"] == a.baseline_fp, f"mismatched_rows={d['mismatched_rows']} fingerprint={d['fingerprint']} baseline={a.baseline_fp}")
    R.chk("H3-FP", "ACTUAL", "database", fp)
    R.chk("H3-SCHED", "ACTUAL", "service", lambda: (lambda o: yn(o[0] == 0, f"scheduler command rc={o[0]}"))(sh(shlex.split(a.scheduler_cmd), timeout=900)))
    R.chk("H3-JOURNAL", "ACTUAL", "service", lambda: (lambda l: yn(len([x for x in l if re.search(r"ERROR|CRITICAL|Traceback|WORKER TIMEOUT", x)]) == 0 and len(l) > 0, f"{len(l)} journal lines since restart, bad lines counted"))(
        sh(["journalctl", "-u", SVC, "--no-pager", "-o", "cat", "--since", sh(["systemctl", "show", "-p", "ActiveEnterTimestamp", "--value", SVC])[1].strip()])[1].splitlines()))
    return R.finish(["H3-ACTIVE", "H3-UID", "H3-PATH", "H3-HEALTH", "H3-NOISOLATION", "H3-HEAD", "H3-FP", "H3-SCHED", "H3-JOURNAL"])


EXPECTED_SUBS = ["baseline-old", "identity", "isolation", "rootpath", "gate", "migrate", "logs", "rollback-state", "seed", "layer1", "layer2"]


def latest_runs(rows):
    """Newest run of each subcommand: (results by sub, expected ids by sub)."""
    run = {}
    for r in rows:
        run[r["sub"]] = max(run.get(r["sub"], 0), r["run"])
    res, exp = {}, {}
    for r in rows:
        if r["run"] != run[r["sub"]]: continue
        if r["id"] == "META": exp[r["sub"]] = r["expected"]
        else: res.setdefault(r["sub"], []).append(r)
    return res, exp


# Canonical job lists (pinned to scheduler_validation.ORDER and SCHEDULED_JOB_SPECS by a test): a --only or
# --no-smoke run lacks some of these ids and so can never yield a passing section.
SCHED_JOBS = ["close_prior_day_hall_pass_requests", "rent_reconciliation", "automatic_payroll", "store_item_expiry",
              "insurance_expiry", "expired_teacher_signups", "ledger_settlement", "savings_interest_payout"]
SCHED_SMOKE = ["expire_credential_operations", "stale_teacher_accounts", "enforce_daily_limits", "database_maintenance",
               "audit_invariant_check", "insurance_renewal", "collective_goal_expiry"]
SCHED_STATIC = {"seed": ["seed:distinct_classes"] + [f"seed:{j}" for j in SCHED_JOBS],
                "layer1": ["layer1:lock_held", "layer1:lock_still_held"] + [f"layer1:{j}" for j in SCHED_JOBS]
                + [f"layer1:smoke:{j}" for j in SCHED_SMOKE],
                "layer2": ["layer2:heartbeat_changes", "layer2:single_lock_holder", "layer2:second_instance_no_scheduler",
                           "layer2:restart_new_pid", "layer2:registration_matches_specs", "layer2:restart_lock_holders", "layer2:heartbeat_after_restart"]}


def scheduler_rows(sub, text, run):
    """scheduler_validation.py JSONL -> result rows plus expected ids. Unparseable lines and empty input are ERR."""
    rows, ids = [], []
    for n, line in enumerate(l for l in text.splitlines() if l.strip()):
        try:
            d = json.loads(line)
            row = {"sub": sub, "run": run, "id": str(d["id"]), "kind": str(d["kind"]), "scope": str(d.get("scope") or d.get("job") or ""),
                   "observed": json.dumps(d.get("observed"), default=str)[:300], "verdict": d["verdict"]}
            if row["verdict"] not in ("PASS", "FAIL", "ERR"): raise ValueError("verdict")
        except (ValueError, KeyError, TypeError):
            row = {"sub": sub, "run": run, "id": f"{sub}:unparseable-line-{n}", "kind": "HARNESS", "scope": "", "observed": "line is not a scheduler result", "verdict": "ERR"}
        rows.append(row); ids.append(row["id"])
    if not rows:
        rows.append({"sub": sub, "run": run, "id": f"{sub}:empty", "kind": "HARNESS", "scope": "", "observed": "no results", "verdict": "ERR"}); ids.append(rows[0]["id"])
    return rows, list(dict.fromkeys(SCHED_STATIC[sub] + ids))


def sub_ingest(a):
    rows, ids = scheduler_rows(a.sub, open(a.file).read(), time.time_ns())
    os.makedirs(STAGE, mode=0o700, exist_ok=True)
    with open(RESULTS, "a") as f:
        f.write(json.dumps({"sub": a.sub, "run": rows[0]["run"], "id": "META", "expected": ids}) + "\n")
        for r in rows: f.write(json.dumps(r) + "\n")
    v = verdict(rows, ids); print(f"{a.sub.upper()} VERDICT: {v} ({len(rows)} rows ingested)"); return 0 if v == "PASS" else 1


def sub_evidence(a):
    rows = [json.loads(l) for l in open(RESULTS)] if os.path.exists(RESULTS) else []
    res, exp = latest_runs(rows)
    subs = a.require.split(",") if a.require else EXPECTED_SUBS
    out, allv = ["| check | kind | scope | observed | verdict |", "|---|---|---|---|---|"], []
    for s in subs:
        v = verdict(res.get(s, []), exp.get(s, []))
        allv.append(v)
        for r in res.get(s, []):
            out.append(f"| {s}:{r['id']} | {r['kind']} | {r['scope']} | {r['observed'].replace('|', '/')} | {r['verdict']} |")
        if s not in res: out.append(f"| {s}:(not run) | - | - | no results | FAIL |")
        out.append(f"| {s}:SUBCOMMAND | HARNESS | - | verdict over {len(exp.get(s, []))} expected checks | {v} |")
    print("\n".join(out)); print(f"\nOVERALL: {'PASS' if all(v == 'PASS' for v in allv) else 'FAIL'}")
    return 0 if all(v == "PASS" for v in allv) else 1


def sub_note(a):
    R = Rec(a.sub); R.add(a.id, "MANUAL", a.scope, a.observed, a.verdict); R.expected.append(a.id)
    return R.finish()


def sub_pyinfo(a):
    rc, out, _ = sh([PY, "-c", "import sys;print('%d.%d' % sys.version_info[:2])"])
    print(out.strip()); print(sh([PY, "-V"])[1].strip() or sh([PY, "-V"])[2].strip()); return 0


def build_parser():
    p = argparse.ArgumentParser(description=__doc__); s = p.add_subparsers(dest="cmd", required=True)
    def add(name, fn, *opts):
        q = s.add_parser(name); q.set_defaults(fn=fn)
        q.add_argument("--cred", default="/root/.config/cth/owner_database_url")
        q.add_argument("--app", default="/opt/classroom-economy"); q.add_argument("--old-root", default="/root/classroom-economy")
        q.add_argument("--gate-dir", default="/root/release-gate")
        for o, kw in opts: q.add_argument(o, **kw)
    add("baseline-old", sub_baseline_old); add("identity", sub_identity)
    add("svc-exec", sub_svc_exec, ("--env", {"action": "append", "default": []}), ("cmd", {"nargs": argparse.REMAINDER}))
    add("isolation", sub_isolation)
    add("rootpath", sub_rootpath, ("--allow", {"action": "append", "default": []}), ("--tree", {"action": "append", "default": []}))
    add("gate", sub_gate, ("--release-key", {"required": True}), ("--ci-key", {"required": True}), ("--sha", {"required": True}),
        ("--host", {"default": "127.0.0.1"}), ("--port", {"default": 22, "type": int}))
    add("migrate", sub_migrate, ("--deploy-output", {"required": True}))
    add("logs", sub_logs, ("--since", {}), ("--mark", {"action": "store_true"}))
    add("rollback-state", sub_rollback_state, ("--old-env", {"default": "/root/cth-python-envs"}), ("--alembic-before", {"default": ""}),
        ("--db", {"required": True}), ("--as-user", {}), ("--sop", {"default": SOP_DEFAULT}), ("--baseline-fp", {"required": True}), ("--scheduler-cmd", {"required": True}))
    add("fingerprint", sub_fingerprint, ("--db", {"required": True}), ("--as-user", {}), ("--sop", {"default": SOP_DEFAULT}))
    add("gate-setup", sub_gate_setup, ("case", {}), ("--sha", {"required": True}))
    add("gate-stub", sub_gate_stub, ("--port", {"type": int, "default": 18080}))
    add("ingest", sub_ingest, ("sub", {"choices": ["seed", "layer1", "layer2"]}), ("file", {}))
    add("evidence", sub_evidence, ("--require", {})); add("pyinfo", sub_pyinfo)
    add("note", sub_note, ("--sub", {"default": "manual"}), ("--id", {"required": True}), ("--scope", {"default": "owner"}),
        ("--observed", {"required": True}), ("--verdict", {"required": True, "choices": ["PASS", "FAIL"]}))
    return p


def main(argv=None):
    a = build_parser().parse_args(argv)
    if sys.platform != "linux" or os.geteuid() != 0:
        print("svcval must run as root on the Linux staging droplet", file=sys.stderr); return 2
    try:
        return a.fn(a)
    except Exception as e:   # a broken harness is a FAIL, never a PASS
        print(f"HARNESS EXCEPTION {type(e).__name__}: {e}")
        name = a.cmd if isinstance(a.cmd, str) else "svc-exec"   # svc-exec's own `cmd` argument shadows the subcommand
        record_exception(getattr(a, "sub", None) if name == "ingest" else name, e)
        print(f"{name.upper()} VERDICT: FAIL"); return 1


def record_exception(sub, e):
    """Write the raising run as ERR, so it supersedes an earlier passing run of the same section."""
    if sub not in EXPECTED_SUBS:
        return
    try:
        R = Rec(sub)
        R.chk("HARNESS-EXCEPTION", "HARNESS", "-", lambda: ("ERR", f"{type(e).__name__}: {e}"))
        R.finish()
    except Exception as w:
        print(f"could not record the failed run: {type(w).__name__}: {w}")


if __name__ == "__main__":
    sys.exit(main())
