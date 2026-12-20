"""svcval's pure decision functions, mutation-tested with near-miss synthetic inputs (SOP-TEST-003 §IX.A)."""
import importlib.util
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("svcval", ROOT / "infra/staging/service-account/svcval.py")
sv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sv)

UID, GID, SSG = 990, 989, 977
GOOD = f"""Name:\tgunicorn
Uid:\t{UID}\t{UID}\t{UID}\t{UID}
Gid:\t{GID}\t{GID}\t{GID}\t{GID}
Groups:\t{SSG} {GID} 
CapInh:\t0000000000000000
CapPrm:\t0000000000000000
CapEff:\t0000000000000000
CapBnd:\t0000000000000000
CapAmb:\t0000000000000000
NoNewPrivs:\t1
"""


def _fails(text):
    return sv.check_identity(text, UID, GID, SSG)


def _verdict_of(failures):
    rows = [{"id": "IDN", "verdict": "FAIL" if failures else "PASS"}]
    return sv.verdict(rows, ["IDN"])


def test_good_status_passes():
    assert _fails(GOOD) == [] and _verdict_of(_fails(GOOD)) == "PASS"


def test_without_primary_in_groups_passes():
    assert _fails(GOOD.replace(f"{SSG} {GID} ", f"{SSG}")) == []


def _mutations():
    yield "wrong uid in one field", GOOD.replace(f"Uid:\t{UID}\t{UID}\t{UID}\t{UID}", f"Uid:\t{UID}\t{UID}\t0\t{UID}")
    yield "wrong fs gid", GOOD.replace(f"Gid:\t{GID}\t{GID}\t{GID}\t{GID}", f"Gid:\t{GID}\t{GID}\t{GID}\t0")
    yield "extra group", GOOD.replace(f"Groups:\t{SSG} {GID} ", f"Groups:\t{SSG} {GID} 4")
    yield "group missing", GOOD.replace(f"Groups:\t{SSG} {GID} ", f"Groups:\t{GID}")
    yield "nonzero CapBnd", GOOD.replace("CapBnd:\t0000000000000000", "CapBnd:\t000001ffffffffff")
    yield "nonzero CapAmb", GOOD.replace("CapAmb:\t0000000000000000", "CapAmb:\t0000000000000001")
    yield "NoNewPrivs 0", GOOD.replace("NoNewPrivs:\t1", "NoNewPrivs:\t0")
    yield "missing NoNewPrivs line", GOOD.replace("NoNewPrivs:\t1\n", "")
    yield "partial status file", GOOD[: GOOD.index("CapPrm")]
    yield "empty status", ""


def test_every_identity_mutation_makes_the_verdict_fail():
    for name, text in _mutations():
        assert _fails(text), name
        assert _verdict_of(_fails(text)) == "FAIL", name


def test_empty_cgroup_procs_is_a_failure_not_a_pass():
    assert sv.verdict([], ["IDN-CGROUP"]) == "FAIL"


def test_harness_exception_result_fails():
    r = sv.Rec("t")
    r.chk("X1", "ACTUAL", "host", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert r.rows[0]["verdict"] == "ERR" and sv.verdict(r.rows, ["X1"]) == "FAIL"


def test_missing_tool_is_err(monkeypatch):
    def nope(*a, **k):
        raise FileNotFoundError
    monkeypatch.setattr(sv.subprocess, "run", nope)
    r = sv.Rec("t")
    r.chk("T1", "ACTUAL", "host", lambda: sv.yn(sv.sh(["getfacl", "x"])[0] == 0, "ran"))
    assert r.rows[0]["verdict"] == "ERR" and sv.verdict(r.rows, ["T1"]) == "FAIL"
    assert sv.classify_probe("read", "") == "ERR:HARNESS"


def test_verdict_missing_id_and_empty_and_err():
    ok = [{"id": "A", "verdict": "PASS"}, {"id": "B", "verdict": "PASS"}]
    assert sv.verdict(ok, ["A", "B"]) == "PASS"
    assert sv.verdict(ok, ["A", "B", "C"]) == "FAIL"
    assert sv.verdict(ok + [{"id": "C", "verdict": "ERR"}], ["A", "B"]) == "FAIL"
    assert sv.verdict(ok, []) == "FAIL"
    assert sv.verdict([{"id": "A", "verdict": "PASS"}, {"id": "A", "verdict": "FAIL"}], ["A"]) == "FAIL"
    assert sv.verdict([{"id": "A", "verdict": "INFO"}], ["A"]) == "FAIL"


def test_classify_errno_by_name_not_message():
    c = sv.classify_errno
    assert (c("EACCES"), c("EPERM"), c("EROFS"), c("ENOENT"), c("ENOTDIR")) == ("DENIED", "DENIED", "READONLY", "ABSENT", "ABSENT")
    assert c("EISDIR") == "ERR:EISDIR"
    assert sv.classify_probe("write-dir", "Permission denied\n") == "ERR:HARNESS"   # wording is never trusted
    assert sv.classify_probe("write-dir", "OK\n") == "WRITABLE"
    assert not sv.probe_matches("ERR:HARNESS", "DENIED|ABSENT")
    assert not sv.probe_matches("READABLE", "DENIED|ABSENT")


def test_unit_properties_come_from_the_unit_and_compare():
    unit = (ROOT / "infra/production/classroom-economy.service").read_text()
    exp = sv.unit_expected(unit)
    assert exp["PrivateDevices"] == "yes" and exp["PrivateIPC"] == "yes" and exp["CapabilityBoundingSet"] == "" and exp["User"] == "cthapp"
    actual = {k: (" ".join(v) if isinstance(v, list) else v) for k, v in exp.items() if k not in ("ExecStart",)}
    actual["ExecStart"] = "{ path=/x ; argv[]=" + exp["ExecStart"] + " ; }"
    assert sv.compare_unit_properties(exp, actual) == []
    for key, bad in [("User", "root"), ("PrivateDevices", "no"), ("CapabilityBoundingSet", "cap_chown"), ("StateDirectory", "x")]:
        assert sv.compare_unit_properties(exp, {**actual, key: bad}), key
    assert sv.compare_unit_properties(exp, {k: v for k, v in actual.items() if k != "ProtectSystem"})   # not reported


GATE_SCRIPTS = {"guarded-deploy": "guarded-deploy.sh", "guarded-ci": "guarded-ci.sh"}


def test_refusal_needs_exit_code_and_specific_reason():
    tok = r"guarded-deploy: no release evidence at"
    good = "guarded-deploy: no release evidence at /x; run it first\n"
    assert sv.refusal_matches(1, good, 1, tok)
    assert not sv.refusal_matches(1, "guarded-deploy: command does not match a known release operation\n", 1, tok)   # right code, wrong reason
    assert not sv.refusal_matches(255, "guarded-deploy: no release evidence at\n", 1, tok)                         # ssh transport failure
    assert not sv.refusal_matches(1, "Permission denied (publickey).\n", 1, tok)
    assert not sv.refusal_matches(1, "", 1, tok)


def test_gate_case_literals_exist_in_the_gate_scripts():
    for _id, _key, _cmd, _rc, tok, literal in sv.GATE_CASES:
        src = (ROOT / "infra/release-gate" / GATE_SCRIPTS[tok.split(":")[0]]).read_text()
        assert literal in src, _id
        assert re.match(tok, tok.replace("[0-9]+", "10800"))


def test_log_window_counts_only_after_the_marker():
    lines = ["EACCES old", "WINDOW tok1", "ok", "Permission denied now", "CONTROL EACCES"]
    assert sv.log_window_count(lines, "tok1", sv.LOG_PAT) == 2
    assert sv.log_window_count(lines, "tok1", sv.LOG_PAT, exclude="CONTROL") == 1
    assert sv.log_window_count(["EACCES before", "WINDOW tok1"], "tok1", sv.LOG_PAT) == 0   # line before the marker is not counted
    try:
        sv.log_window_count(lines, "absent", sv.LOG_PAT)
    except ValueError:
        pass
    else:
        raise AssertionError("missing marker must raise")
    # positive control must be counted for a 0 to mean anything
    assert sv.log_window_count(lines, "tok1", "CONTROL.*EACCES") == 1


FACL = """# file: /opt/x/a
# owner: root
# group: cthapp
user::rw-
user:cthapp:r--\t#effective:r--
group::r--
mask::r--
other::---

# file: /opt/x/b
# owner: root
# group: root
user::rw-
user:cthapp:rw-\t#effective:rw-
group::r--
mask::rw-
other::---
default:user::rwx
"""


def test_parse_getfacl_and_write_detection():
    a, b = sv.parse_getfacl(FACL)
    assert a["file"] == "/opt/x/a" and a["owner"] == "root" and ("user", "cthapp", "r--") in a["entries"]
    names = {"cthapp", "cth-student-setup"}
    assert not sv.acl_writable_by(a, "cthapp", names)
    assert sv.acl_writable_by(b, "cthapp", names)                      # named-user write
    assert not sv.acl_writable_by({**b, "entries": [e if e[0] != "mask" else ("mask", "", "r--") for e in b["entries"]]}, "cthapp", names)
    assert sv.parse_getfacl("") == []
    assert sv.unsafe_reasons(0o640, 0, 5, None, 990, {989, 977}, "cthapp", names) == []
    assert sv.unsafe_reasons(0o660, 0, 989, None, 990, {989, 977}, "cthapp", names)
    assert sv.unsafe_reasons(0o600, 990, 0, None, 990, {989}, "cthapp", names)
    assert sv.unsafe_reasons(0o602, 0, 0, None, 990, {989}, "cthapp", names)
    assert sv.unsafe_reasons(0o644, 0, 0, [b], 990, {989}, "cthapp", names)


# ---- gate staging, fingerprint

SHA = "ab" * 20
NOW = 1_800_000_000


def _ev(kind):
    return sv.build_evidence(kind, SHA, NOW)


def _age(text):
    import calendar, time
    return NOW - calendar.timegm(time.strptime(__import__("json").loads(text)["taken_at"], "%Y-%m-%dT%H:%M:%SZ"))


def test_evidence_valid_is_fresh_and_for_the_revision():
    import json
    d = json.loads(_ev("valid"))
    assert d["revision"] == SHA and 0 <= _age(_ev("valid")) <= sv.EVIDENCE_MAX_AGE


def test_evidence_mutations_each_break_exactly_what_they_claim():
    import json
    assert _age(_ev("stale")) > sv.EVIDENCE_MAX_AGE                      # stale
    assert json.loads(_ev("stale"))["revision"] == SHA                   # ...but for the right revision
    wr = json.loads(_ev("wrong-revision"))
    assert wr["revision"] != SHA and len(wr["revision"]) == 40 and _age(_ev("wrong-revision")) <= sv.EVIDENCE_MAX_AGE
    assert _ev("missing") is None
    v = _ev("valid"); assert sv.tamper(v) != v and json.loads(sv.tamper(v))["revision"] == SHA
    assert sv.build_evidence("valid", "0" * 40, NOW) and sv.json.loads(sv.build_evidence("wrong-revision", "0" * 40, NOW))["revision"] != "0" * 40
    for bad in ("short", "AB" * 20):
        try:
            sv.build_evidence("valid", bad, NOW)
        except ValueError:
            continue
        raise AssertionError("bad sha accepted")


def test_every_gate_case_has_a_plan_and_unknown_is_refused():
    for case in [c[0] for c in sv.GATE_CASES]:
        assert sv.case_plan(case)
    assert sv.case_plan("G3e")[0] == "tampered" and sv.case_plan("G3f")[0] == "stale" and sv.case_plan("G3g")[0] == "wrong-revision"
    assert sv.case_plan("G3h")[1] == "open" and sv.case_plan("G3i")[1] == "wrong" and sv.case_plan("G3a")[0] == "missing"
    try:
        sv.case_plan("G9")
    except ValueError:
        return
    raise AssertionError


def test_signers_file_must_be_ours_or_empty():
    line = 'cth-release-evidence namespaces="cth-release" ssh-ed25519 AAAA'
    ours = sv.SIGNERS_MARKER + "\n" + line + "\n"
    assert sv.signers_ok(None, line) and sv.signers_ok("  \n", line) and sv.signers_ok(ours, line)
    prod = 'cth-release-evidence namespaces="cth-release" ssh-ed25519 PRODKEY\n'
    assert not sv.signers_ok(prod, line)                                   # production key, no marker
    assert not sv.signers_ok(sv.SIGNERS_MARKER + "\n" + prod, line)         # marker but a different key
    assert not sv.signers_ok(ours + prod, line)                             # ours plus an extra key
    assert not sv.signers_ok(line + "\n", line)                             # right key, no marker


SOP = ROOT / "docs/STANDARD_OPERATING_PROCEDURES/DEPLOYMENT/SOP-DEP-002_Production_Transition_Runbook.md"
HEADER = ",".join(sv.FP_COLUMNS)
ROW = "2,4,10,100,100,0,0,abc123"


def test_step8_sql_is_extracted_verbatim_from_the_sop():
    sql = sv.extract_step8_sql(SOP.read_text())
    assert sql.startswith("WITH s AS") and "md5(string_agg" in sql and sql.endswith("FROM r;")
    for col in sv.FP_COLUMNS:
        assert col in sql
    for bad in ("no anchor here", "**Balance baseline**\nno sql block"):
        try:
            sv.extract_step8_sql(bad)
        except ValueError:
            continue
        raise AssertionError


def test_fingerprint_csv_fails_closed():
    assert sv.parse_fingerprint_csv(f"{HEADER}\n{ROW}\n")["fingerprint"] == "abc123"
    for name, text in [("empty", ""), ("header only (zero rows)", HEADER + "\n"), ("two rows", f"{HEADER}\n{ROW}\n{ROW}\n"),
                       ("wrong columns", "a,b\n1,2\n"), ("column order changed", ",".join(reversed(sv.FP_COLUMNS)) + "\n" + ROW + "\n"),
                       ("empty fingerprint", f"{HEADER}\n2,4,10,100,100,0,0,\n"), ("non-numeric", f"{HEADER}\n2,x,10,100,100,0,0,abc\n"),
                       ("psql error text", "ERROR: relation does not exist\n")]:
        try:
            sv.parse_fingerprint_csv(text)
        except ValueError:
            continue
        raise AssertionError(name)


# ---- svc-exec argv, scheduler ingest

def _argv(**kw):
    a = sv.svc_prefix(4242, UID, GID, {SSG, GID}, **kw) + ["/bin/true"]
    return a


def test_svc_exec_argv_is_faithful_and_each_mutation_is_caught():
    argv = _argv(reset_env=False, wd="/opt/classroom-economy")
    assert sv.svc_argv_violations(argv, UID, GID, {SSG, GID}) == []
    assert "--wd=/opt/classroom-economy" in argv and "--reset-env" not in argv and argv[-1] == "/bin/true"
    mutations = {
        "no-new-privs removed": [x for x in argv if x != "--no-new-privs"],
        "inh caps kept": [x for x in argv if x != "--inh-caps=-all"],
        "ambient caps kept": [x for x in argv if x != "--ambient-caps=-all"],
        "bounding set kept": [x for x in argv if x != "--bounding-set=-all"],
        "wrong groups": [x.replace(str(SSG), "4") if x.startswith("--groups=") else x for x in argv],
        "groups dropped": [x for x in argv if not x.startswith("--groups=")],
        "wrong uid": [x.replace(f"--reuid={UID}", "--reuid=0") for x in argv],
        "mount namespace dropped": [x for x in argv if x != "--mount"],
        "setpriv dropped": [x for x in argv if x != "setpriv"],
    }
    for name, bad in mutations.items():
        assert sv.svc_argv_violations(bad, UID, GID, {SSG, GID}), name


def test_probe_and_exec_share_the_same_prefix_and_environ_parses():
    ctx = {"worker": 4242, "uid": UID, "gid": GID, "groups": {SSG, GID}}
    assert sv.wrapper("svc", ctx) == sv.svc_prefix(4242, UID, GID, {SSG, GID})
    assert sv.parse_environ(b"A=1\0B=x=y\0junk\0") == {"A": "1", "B": "x=y"}


def _sched_lines(ids):
    return "".join(json.dumps({"id": i, "kind": "HARNESS", "scope": "", "observed": {}, "verdict": "PASS"}) + "\n" for i in ids)


def test_scheduler_ingest_fails_closed():
    good = _sched_lines(sv.SCHED_STATIC["seed"])
    rows, ids = sv.scheduler_rows("seed", good, 1)
    assert sv.verdict(rows, ids) == "PASS"
    assert sv.verdict(*sv.scheduler_rows("layer2", good, 1)) == "FAIL"                       # layer2 ids are expected, absent
    assert sv.verdict(*sv.scheduler_rows("seed", good + "not json\n", 1)) == "FAIL"           # unparseable line
    assert sv.verdict(*sv.scheduler_rows("seed", "", 1)) == "FAIL"                            # empty file
    assert sv.verdict(*sv.scheduler_rows("seed", good.replace("PASS", "MAYBE"), 1)) == "FAIL"  # unknown verdict
    assert sv.verdict(*sv.scheduler_rows("seed", good.replace("PASS", "FAIL"), 1)) == "FAIL"


def _mig(*lines, uid=990, gid=989):
    return sv.check_migrate_identity("\n".join(lines), uid, gid)


def test_migrate_identity_pass_and_mutations():
    ok = "cth-migrate identity uid=990 gid=989 groups=989"
    assert _mig("noise", ok, "more") == []
    assert _mig("cth-migrate identity uid=0 gid=989 groups=989")        # root
    assert _mig("cth-migrate identity uid=990 gid=989 groups=989 977")  # extra supplementary group
    assert _mig("cth-migrate identity uid=990 gid=989 groups=")         # no groups at all
    assert _mig("cth-migrate identity uid=990 gid=0 groups=0")          # wrong gid
    assert _mig("no line here")                                         # missing
    assert _mig(ok, ok)                                                 # two lines
    assert _mig("cth-migrate identity uid=abc gid=989 groups=989")      # unparseable


def test_scheduler_subset_runs_never_pass():
    # seed/layer1 --only one job, or --no-smoke, must not read as a complete scheduler section.
    assert sv.verdict(*sv.scheduler_rows("seed", _sched_lines(["seed:distinct_classes", "seed:expired_teacher_signups"]), 1)) == "FAIL"
    assert sv.verdict(*sv.scheduler_rows("layer1", _sched_lines(["layer1:lock_held", "layer1:lock_still_held"]), 1)) == "FAIL"
    no_smoke = [i for i in sv.SCHED_STATIC["layer1"] if ":smoke:" not in i]
    assert sv.verdict(*sv.scheduler_rows("layer1", _sched_lines(no_smoke), 1)) == "FAIL"
    assert sv.verdict(*sv.scheduler_rows("layer1", _sched_lines(sv.SCHED_STATIC["layer1"]), 1)) == "PASS"


def test_scheduler_job_lists_match_the_validator_and_the_scheduler():
    spec = importlib.util.spec_from_file_location("scheduler_validation", ROOT / "infra/staging/service-account/scheduler_validation.py")
    sched = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sched)
    from app.scheduled_tasks import SCHEDULED_JOB_SPECS
    attributed = {sched.JOBS[j]["fn"] for j in sched.JOBS}
    assert sv.SCHED_JOBS == sched.ORDER
    assert sv.SCHED_SMOKE == [s.id for s in SCHEDULED_JOB_SPECS if s.func.__name__ not in attributed]


def test_failed_rerun_supersedes_an_earlier_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(sv, "STAGE", str(tmp_path)); monkeypatch.setattr(sv, "RESULTS", str(tmp_path / "results.jsonl"))
    R = sv.Rec("identity"); R.chk("IDN-X", "ACTUAL", "service", lambda: ("PASS", "ok")); assert R.finish() == 0
    sv.record_exception("identity", KeyError("getpwnam(): name not found: 'cthapp'"))
    res, exp = sv.latest_runs([json.loads(l) for l in open(sv.RESULTS)])
    assert sv.verdict(res["identity"], exp["identity"]) == "FAIL"
    sv.record_exception("gate-stub", RuntimeError("x"))   # not an evidence section: nothing written
    assert "gate-stub" not in {json.loads(l)["sub"] for l in open(sv.RESULTS)}


def test_rollback_launcher_is_judged_by_venv_directory_not_exe(tmp_path):
    env = tmp_path / "envs/old/venv/bin"
    env.mkdir(parents=True)
    root = tmp_path / "classroom-economy"
    root.mkdir()
    (root / "venv").symlink_to(tmp_path / "envs/old/venv")      # production's venv symlink
    (env / "python").symlink_to("/usr/bin/env")                 # exe resolves outside the venv
    argv = [str(root / "venv/bin/python"), str(root / "venv/bin/gunicorn"), "wsgi:app"]
    assert sv.launched_from(argv, str(tmp_path / "envs"))
    assert not sv.launched_from(["/usr/bin/python3", "/opt/classroom-economy/venv/bin/gunicorn"], str(tmp_path / "envs"))
    assert not sv.launched_from(["gunicorn", "wsgi:app"], str(tmp_path / "envs"))   # relative argv proves nothing
