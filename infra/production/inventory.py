"""Read-only production baseline inventory, safe by construction.

Run from the owner's Mac (script on stdin, nothing written on the host):

    ssh root@cth '/usr/bin/python3 -I -' < infra/production/inventory.py

Python 3.10 stdlib only. Every emitted value passes a strict allowlist pattern; anything
else prints as <withheld:reason> and the value is never shown. Raw command output, argv,
environment values, key material, .env values and direct_url.json contents are never
printed. Tests: tests/test_production_inventory.py.
"""
import grp
import os
import pwd
import re
import shlex
import stat
import subprocess
import sys
import hashlib

PATH_RE = re.compile(r"/[A-Za-z0-9._/@+-]*")
PATHLIST_RE = re.compile(r"/[A-Za-z0-9._/@+-]*(:/[A-Za-z0-9._/@+-]*)*")
NAME_RE = re.compile(r"[a-z_][a-z0-9_-]{0,31}")
NAMELIST_RE = re.compile(r"([a-z_][a-z0-9_-]{0,31})?( [a-z_][a-z0-9_-]{0,31})*")
ENVNAME_RE = re.compile(r"[A-Z_][A-Z0-9_]{0,63}")
SHA_RE = re.compile(r"[0-9a-f]{64}")
OCTAL_RE = re.compile(r"[0-7]{3,4}")
INT_RE = re.compile(r"[0-9]{1,12}")
HEX16_RE = re.compile(r"[0-9a-f]{16}")
DISTNAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
DISTVER_RE = re.compile(r"[A-Za-z0-9._+!-]{1,40}")
VERSION_RE = re.compile(r"[0-9][0-9A-Za-z.+-]{0,24}")
COMM_RE = re.compile(r"[A-Za-z0-9._+-]{1,16}")
CAPS_RE = re.compile(r"(cap_[a-z_]+)?( cap_[a-z_]+)*")
SHELL_RE = re.compile(r"/[A-Za-z0-9._/-]{0,40}")
BRANCH_RE = re.compile(r"[A-Za-z0-9._/-]{1,100}")
SHA1_RE = re.compile(r"[0-9a-f]{40}")
ENUM = {
    "ActiveState": {"active", "inactive", "failed", "activating", "deactivating", "reloading"},
    "SubState": {"running", "dead", "failed", "exited", "start", "stop", "auto-restart", "start-pre", "start-post",
                 "stop-sigterm", "stop-sigkill", "stop-post", "final-sigterm", "final-sigkill", "reload", "listening"},
    "UnitFileState": {"enabled", "disabled", "static", "masked", "indirect", "generated", "alias", "linked", "enabled-runtime"},
    "yesno": {"yes", "no"},
    "ProtectSystem": {"no", "yes", "full", "strict"},
    "ProtectHome": {"no", "yes", "read-only", "tmpfs"},
    "Restart": {"no", "on-success", "on-failure", "on-abnormal", "on-watchdog", "on-abort", "always"},
}
ENV_ALLOW = {  # the only Environment= values ever shown, and only if they match
    "SCHEDULER_HEALTH_PATH": PATH_RE, "LOG_FILE": PATH_RE, "CTH_USER_GUIDES_DIR": PATH_RE,
    "PATH": PATHLIST_RE, "STUDENT_SETUP_REDIS_URL": re.compile(r"unix://(/[A-Za-z0-9._/@+-]*)"),
}
REQUIRED_ENV = ("SECRET_KEY", "ENCRYPTION_KEY", "PEPPER_KEY", "AUDIT_HMAC_KEY", "DATABASE_URL", "FLASK_ENV")
APP_DIRS = ("/root/classroom-economy", "/opt/classroom-economy")
GATE = "/root/release-gate"
SAFE_LINE = re.compile(r"[A-Za-z0-9_.@+:/=<>,\[\]() #-]*")  # final belt on every emitted line


class Out:
    def __init__(self):
        self.lines = []
        self.withheld = 0

    def line(self, text):
        if not SAFE_LINE.fullmatch(text):
            text, self.withheld = "<withheld:unsafe-line>", self.withheld + 1
        self.lines.append(text)

    def kv(self, key, value, check):
        """Emit key=value only if value passes check (regex, set, or callable); else a marker."""
        ok = isinstance(value, str) and (
            check.fullmatch(value) if hasattr(check, "fullmatch") else (value in check if isinstance(check, (set, frozenset)) else check(value)))
        if ok:
            self.line(f"{key}={value if value != '' else '<empty>'}")
        else:
            self.withheld += 1
            self.line(f"{key}=<withheld:invalid>")

    def marker(self, key, reason):
        self.withheld += 1
        self.line(f"{key}=<withheld:{reason}>")


def sha256_file(path):
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def read_text(path, limit=1 << 20):
    try:
        with open(path, "rb") as f:
            return f.read(limit).decode("utf-8", "replace")
    except OSError:
        return None


def parse_show(text):
    """`systemctl show` output -> dict. Unknown/garbled lines are dropped."""
    props = {}
    for ln in (text or "").splitlines():
        k, sep, v = ln.partition("=")
        if sep and re.fullmatch(r"[A-Za-z]{1,40}", k):
            props[k] = v
    return props


def parse_environment(value):
    """Environment= value -> [(name, value)] or None when it cannot be parsed with certainty."""
    try:
        toks = shlex.split((value or "").replace("\\\n", ""), posix=True)
    except ValueError:
        return None
    return [tuple(t.partition("=")[::2]) if "=" in t else (t, None) for t in toks]


def emit_environment(out, prefix, value):
    pairs = parse_environment(value)
    if pairs is None:
        return out.marker(prefix + "environment", "unparseable")
    for name, val in pairs:
        if not ENVNAME_RE.fullmatch(name) or val is None:
            out.marker(prefix + "env_name", "invalid-name")
        elif name in ENV_ALLOW and ENV_ALLOW[name].fullmatch(val):
            out.line(f"{prefix}env {name}={val}")
        else:
            out.line(f"{prefix}env_name {name}")  # value deliberately not shown


EXEC_RE = re.compile(r"\{ path=(\S+) ; argv\[\]=(.*?) ; ignore_errors=")


def emit_execstart(out, prefix, value):
    found = EXEC_RE.findall(value or "")
    if value and not found:
        return out.marker(prefix + "ExecStart", "unparseable")
    for path, argv in found:
        out.kv(prefix + "ExecStart_path", path, PATH_RE)
        out.line(f"{prefix}ExecStart_arg_count={max(len(argv.split()) - 1, 0)}")  # args never shown


def stat_line(out, label, path):
    try:
        st = os.lstat(path)
    except OSError:
        return out.line(f"stat {label} absent")
    kind = "link" if stat.S_ISLNK(st.st_mode) else "dir" if stat.S_ISDIR(st.st_mode) else "file" if stat.S_ISREG(st.st_mode) else "other"
    own = [_name(pwd.getpwuid, st.st_uid, "pw_name"), _name(grp.getgrgid, st.st_gid, "gr_name")]
    out.line(f"stat {label} type={kind} mode={stat.S_IMODE(st.st_mode):04o} uid={st.st_uid} gid={st.st_gid} owner={own[0]} group={own[1]}")
    if kind == "link":
        out.kv(f"stat {label} link_realpath", os.path.realpath(path), PATH_RE)


def _name(fn, ident, attr):
    try:
        v = getattr(fn(ident), attr)
    except (KeyError, OverflowError):
        return "unknown"
    return v if NAME_RE.fullmatch(v) else "withheld"


PROP_CHECKS = {
    "FragmentPath": PATH_RE, "WorkingDirectory": re.compile(r"(/[A-Za-z0-9._/@+-]*|~)?"), "ControlGroup": PATH_RE,
    "User": re.compile(NAME_RE.pattern + "|"), "Group": re.compile(NAME_RE.pattern + "|"),
    "SupplementaryGroups": NAMELIST_RE, "RuntimeDirectory": NAMELIST_RE, "LogsDirectory": NAMELIST_RE, "StateDirectory": NAMELIST_RE,
    "ActiveState": ENUM["ActiveState"], "SubState": ENUM["SubState"], "UnitFileState": ENUM["UnitFileState"],
    "NoNewPrivileges": ENUM["yesno"], "PrivateTmp": ENUM["yesno"], "PrivateDevices": ENUM["yesno"], "PrivateIPC": ENUM["yesno"],
    "ProtectSystem": ENUM["ProtectSystem"], "ProtectHome": ENUM["ProtectHome"], "Restart": ENUM["Restart"],
    "UMask": re.compile(r"0[0-7]{3,4}"), "LimitCORE": re.compile(r"[0-9]{1,20}|infinity"),
    "MainPID": INT_RE, "NRestarts": INT_RE, "CapabilityBoundingSet": CAPS_RE,
}
SHOW_PROPS = list(PROP_CHECKS) + ["DropInPaths", "Environment", "ExecStart", "EnvironmentFiles"]


def emit_unit(out, unit, props):
    p = unit + "."
    for key, check in PROP_CHECKS.items():
        if key in props:
            out.kv(p + key, props[key], check)
    for path in props.get("DropInPaths", "").split():
        out.kv(p + "dropin", path, PATH_RE)
        digest = sha256_file(path) if PATH_RE.fullmatch(path) else None
        out.kv(p + "dropin_sha256", digest or "", SHA_RE)
    if props.get("FragmentPath") and PATH_RE.fullmatch(props["FragmentPath"]):
        out.kv(p + "unit_sha256", sha256_file(props["FragmentPath"]) or "", SHA_RE)
    if "EnvironmentFiles" in props:
        ef = props["EnvironmentFiles"].split(" (")[0]
        out.kv(p + "EnvironmentFiles", ef, re.compile(r"(/[A-Za-z0-9._/@+-]*)?"))
    emit_environment(out, p, props.get("Environment", ""))
    emit_execstart(out, p, props.get("ExecStart", ""))


def systemctl(*args):
    try:
        r = subprocess.run(["/usr/bin/systemctl", *args], capture_output=True, text=True, timeout=30,
                           env={"PATH": "/usr/bin:/bin", "LANG": "C"}, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def parse_status(text):
    return {k: v.strip() for k, _, v in (ln.partition(":") for ln in (text or "").splitlines()) if k}


def emit_process(out, pid, status, environ_raw, exe, cwd):
    p = f"proc[{pid}]."
    st = parse_status(status)
    ids = {}
    for key in ("Uid", "Gid"):
        parts = st.get(key, "").split()
        if len(parts) == 4 and all(INT_RE.fullmatch(x) for x in parts):
            ids[key] = parts
            out.line(f"{p}{key}={','.join(parts)} uniform={'yes' if len(set(parts)) == 1 else 'NO'}")
        else:
            out.marker(p + key, "invalid")
    groups = st.get("Groups", "").split()
    out.kv(p + "Groups", ",".join(groups), re.compile(r"([0-9]{1,10}(,[0-9]{1,10})*)?"))
    out.kv(p + "NoNewPrivs", st.get("NoNewPrivs", ""), {"0", "1"})
    caps = []
    for key in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"):
        out.kv(p + key, st.get(key, ""), HEX16_RE)
        caps.append(st.get(key, ""))
    out.line(f"{p}caps_all_zero={'yes' if all(c == '0' * 16 for c in caps) else 'NO'}")
    out.kv(p + "comm", st.get("Name", ""), COMM_RE)
    out.kv(p + "exe", exe or "", PATH_RE)
    out.kv(p + "cwd", cwd or "", PATH_RE)
    for n in sorted({e.partition(b"=")[0].decode("ascii", "replace") for e in (environ_raw or b"").split(b"\0") if e}):
        out.kv(p + "env_name", n, ENVNAME_RE)


def cgroup_pids(cg):
    t = read_text("/sys/fs/cgroup" + cg + "/cgroup.procs") if PATH_RE.fullmatch(cg) and ".." not in cg else None
    return [x for x in (t or "").split() if INT_RE.fullmatch(x)]


def parse_pyvenv(text):
    cfg = {}
    for ln in (text or "").splitlines():
        k, _, v = ln.partition("=")
        cfg[k.strip()] = v.strip()
    return cfg


def emit_pyvenv(out, prefix, text):
    cfg = parse_pyvenv(text)
    out.kv(prefix + "pyvenv_home", cfg.get("home", ""), PATH_RE)
    out.kv(prefix + "pyvenv_version", cfg.get("version", cfg.get("version_info", "")), VERSION_RE)


def parse_metadata(text):
    """First header block of METADATA -> (name, version); body and other headers ignored."""
    hdr = {}
    for ln in (text or "").split("\n\n")[0].splitlines():
        k, sep, v = ln.partition(": ")
        if sep and k in ("Name", "Version") and k not in hdr:
            hdr[k] = v.strip()
    return hdr.get("Name"), hdr.get("Version")


def emit_dists(out, prefix, metas, direct_url_count):
    for name, ver in sorted(metas, key=lambda m: str(m[0]).lower()):
        if DISTNAME_RE.fullmatch(name or "") and DISTVER_RE.fullmatch(ver or ""):
            out.line(f"{prefix}dist {name}=={ver}")
        else:
            out.marker(prefix + "dist", "invalid")
    out.line(f"{prefix}dist_count={len(metas)}")
    out.line(f"{prefix}dists_with_direct_url_json={direct_url_count}")  # contents never read


def read_dists(venv):
    metas, direct = [], 0
    for sp in _site_packages(venv):
        for e in sorted(os.listdir(sp)):
            if e.endswith(".dist-info"):
                t = read_text(f"{sp}/{e}/METADATA", 16384)
                if t is not None:
                    metas.append(parse_metadata(t))
                direct += os.path.exists(f"{sp}/{e}/direct_url.json")
    return metas, direct


def emit_authorized_keys(out, text, gate_sha=sha256_file):
    n = 0
    for ln in (text or "").splitlines():
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        n += 1
        opts = re.match(r'(?:[^\s"]|"(?:[^"\\]|\\.)*")*', s).group(0)  # options field only; key blob never inspected
        m = re.search(r'(?:^|,)command="((?:[^"\\]|\\.)*)"', opts)
        out.line(f"authkey[{n}] forced_command={'yes' if m else 'no'}")
        if not m:
            continue
        cmd = (m.group(1).split() or [""])[0]
        if PATH_RE.fullmatch(cmd) and cmd.startswith(GATE + "/") and ".." not in cmd:
            out.kv(f"authkey[{n}] command_path", cmd, PATH_RE)
            out.kv(f"authkey[{n}] command_sha256", gate_sha(cmd) or "", SHA_RE)
        else:
            out.marker(f"authkey[{n}] command_path", "not-under-release-gate")
    out.line(f"authorized_keys_lines={n}")


def emit_env_names(out, prefix, text):
    names, bad, dup = [], 0, set()
    for ln in (text or "").splitlines():
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        s = re.sub(r"^export\s+", "", s)
        name, sep, _ = s.partition("=")  # value is discarded here
        name = name.strip()
        if sep and ENVNAME_RE.fullmatch(name):
            (dup if name in names else set()).add(name)
            names.append(name)
        else:
            bad += 1
    have = set(names)
    for name in sorted(have):
        out.line(f"{prefix}env_name {name}{' DUP' if name in dup else ''}{'' if name in REQUIRED_ENV else ' optional'}")
    for name in REQUIRED_ENV:
        out.line(f"{prefix}required {name} {'present' if name in have else 'REQUIRED-MISSING'}")
    out.line(f"{prefix}env_lines_withheld={bad}")


def emit_accounts(out):
    for u in ("cthapp", "redis", "postgres"):
        try:
            e = pwd.getpwnam(u)
        except KeyError:
            out.line(f"user {u} ABSENT")
            continue
        out.line(f"user {u} uid={e.pw_uid} gid={e.pw_gid}")
        out.kv(f"user {u} home", e.pw_dir, PATH_RE)
        out.kv(f"user {u} shell", e.pw_shell, SHELL_RE)
    for g in ("cthapp", "cth-student-setup", "cth-rate-limit", "redis"):
        try:
            e = grp.getgrnam(g)
        except KeyError:
            out.line(f"group {g} ABSENT")
            continue
        out.line(f"group {g} gid={e.gr_gid}")
        out.kv(f"group {g} members", " ".join(e.gr_mem), NAMELIST_RE)


def scan_tree(out, app):
    """Top two levels: world-writable and non-root-owned entries (paths validated)."""
    for top in sorted(os.listdir(app)) if os.path.isdir(app) else []:
        for rel in (top,) + tuple(os.path.join(top, c) for c in (sorted(os.listdir(os.path.join(app, top))) if os.path.isdir(os.path.join(app, top)) and not os.path.islink(os.path.join(app, top)) else [])):
            p = os.path.join(app, rel)
            try:
                st = os.lstat(p)
            except OSError:
                continue
            if (st.st_mode & 0o002 and not stat.S_ISLNK(st.st_mode)) or st.st_uid != 0:
                out.kv("tree_notable", f"{p}", PATH_RE)


def collect(out):
    out.line("inventory_version=1")
    out.line(f"python={sys.version_info[0]}.{sys.version_info[1]}")
    out.line(f"euid={os.geteuid()}")
    unit = "classroom-economy"
    txt = systemctl("show", unit, *[a for p in SHOW_PROPS for a in ("-p", p)])
    if txt is None:
        out.marker("systemctl_show", "failed")
    else:
        props = parse_show(txt)
        emit_unit(out, unit, props)
        cg = props.get("ControlGroup", "")
        pids = cgroup_pids(cg)
        out.line(f"service_pid_count={len(pids)}")
        if not pids:
            out.marker("service_pids", "none-found")
        for pid in pids:
            emit_process(out, pid, read_text(f"/proc/{pid}/status") or "",
                         _read_bytes(f"/proc/{pid}/environ"), _readlink(f"/proc/{pid}/exe"), _readlink(f"/proc/{pid}/cwd"))
    s = systemctl("show", "cth-student-setup", "-p", "FragmentPath", "-p", "ActiveState", "-p", "User", "-p", "Group")
    if s is None:
        out.marker("cth-student-setup.systemctl_show", "failed")
    else:
        emit_unit(out, "cth-student-setup", parse_show(s))
    lf = systemctl("list-unit-files", "--no-legend", "classroom-economy*", "cth-*")
    for ln in (lf or "").splitlines():
        f = ln.split()
        if len(f) >= 2 and re.fullmatch(r"[A-Za-z0-9@._-]+\.(service|timer|socket)", f[0]) and f[1] in ENUM["UnitFileState"]:
            out.line(f"unit_file {f[0]} {f[1]}")
    for app in APP_DIRS:
        if not os.path.isdir(app):
            out.line(f"app {app} ABSENT")
            continue
        a = f"app[{app}]."
        out.kv(a + "realpath", os.path.realpath(app), PATH_RE)
        head = (read_text(app + "/.git/HEAD") or "").strip()
        if head.startswith("ref: "):
            ref = head[5:]
            out.kv(a + "branch", ref.replace("refs/heads/", "", 1), BRANCH_RE)
            head = (read_text(f"{app}/.git/{ref}") or "").strip() if BRANCH_RE.fullmatch(ref) and ".." not in ref else ""
        out.kv(a + "head_sha", head, SHA1_RE)
        for sub in ("", "/.env", "/.git", "/venv", "/instance"):
            stat_line(out, a + (sub or "/"), app + sub)
        scan_tree(out, app)
        emit_env_names(out, a, read_text(app + "/.env"))
        venv = os.path.realpath(app + "/venv")
        out.kv(a + "venv_realpath", venv, PATH_RE)
        emit_pyvenv(out, a, read_text(venv + "/pyvenv.cfg"))
        emit_dists(out, a, *read_dists(venv))
    emit_authorized_keys(out, read_text("/root/.ssh/authorized_keys"))
    for p in ("/root/.ssh", "/root/.ssh/authorized_keys", GATE, "/srv/cth-docs", "/srv/cth-docs/current", "/srv/cth-docs/releases",
              "/run/cth-student-setup", "/run/cth-student-setup/redis.sock", "/run/classroom-economy", "/var/log/classroom-economy", "/var/lib/classroom-economy",
              "/etc/cth-student-setup/redis.conf", "/etc/systemd/system/cth-student-setup.service",
              "/etc/systemd/system/classroom-economy.service", "/usr/local/lib/systemd/system/classroom-economy.service",
              "/etc/systemd/system/classroom-economy.service.d"):
        stat_line(out, p, p)
    for p in ("/etc/cth-student-setup/redis.conf", "/etc/systemd/system/cth-student-setup.service"):
        out.kv(f"sha256 {p}", sha256_file(p) or "", SHA_RE)
    # Digests only: the coordinator compares them to the repository copy at the deployed SHA locally.
    for name in sorted(os.listdir(GATE)) if os.path.isdir(GATE) else []:
        p = f"{GATE}/{name}"
        if not PATH_RE.fullmatch(p):
            out.marker("gate_file", "invalid-name")
        elif os.path.isfile(p):
            out.kv(f"gate_sha256 {name}", sha256_file(p) or "", SHA_RE)
        else:
            out.line(f"gate_dir {name}")
    cron = read_text("/var/spool/cron/crontabs/root")
    out.line(f"root_crontab_active_lines={sum(1 for l in (cron or '').splitlines() if l.strip() and not l.strip().startswith('#'))}")
    out.line(f"status={'INCOMPLETE' if out.withheld else 'OK'} withheld={out.withheld}")


def _read_bytes(path):
    try:
        with open(path, "rb") as f:
            return f.read(1 << 20)
    except OSError:
        return b""


def _readlink(path):
    try:
        return os.readlink(path)
    except OSError:
        return None


def _site_packages(venv):
    lib = venv + "/lib"
    try:
        return [f"{lib}/{d}/site-packages" for d in sorted(os.listdir(lib)) if d.startswith("python") and os.path.isdir(f"{lib}/{d}/site-packages")]
    except OSError:
        return []


def main():
    out = Out()
    try:
        collect(out)
    except Exception as exc:  # a broken harness must not look like a clean inventory
        out.line(f"status=ERROR exception={type(exc).__name__}")
    print("\n".join(out.lines))


if __name__ == "__main__":
    main()
