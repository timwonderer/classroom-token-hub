"""E1 manifest, E3 credential comparison and evidence hygiene (f2 §VII.D.5.6, §VII.D.6).

E1 must notice every change to the complete executable fallback environment: content, mode, owner, ACL,
symlink targets, new Git-ignored files, .pth files, bytecode, instance/, the interpreter's packages and the
gate's own artifacts. The runtime configuration is covered by path, owner and mode only. E3 compares in
memory and reports only match, mismatch or missing per variable name. No credential value and no digest of
one may appear in any output, record, manifest, authorization or log the scripts write.
"""
import hashlib
import os
import re
from pathlib import Path

import pytest

from tests.helpers.root_fallback_host import DB_PASSWORD, SECRETS, FallbackHost, fb


@pytest.fixture
def host(tmp_path):
    h = FallbackHost(tmp_path)
    h.sign_manifest()
    return h


def e1_fails(host):
    rc, out = host.run("eligibility")
    assert rc == 1 and "FAIL E1:" in out, out
    return out


def test_eligibility_passes_on_an_unchanged_host(host):
    rc, out = host.run("eligibility")
    assert rc == 0, out
    assert f"eligibility_digest={host.eligibility_digest()}" in out
    assert "deadline=none" in out and "E2 PASS head=0042_cutover" in out


# ---- E1 drift: each mutation must fail ------------------------------------------------------------------

MUTATIONS = {
    "file content": lambda h: (h.tree / "wsgi.py").write_text("import os\n"),
    "file mode": lambda h: (h.tree / "wsgi.py").chmod(0o664),
    "file owner": lambda h: os.chown(h.tree / "wsgi.py", 0, 1),
    "directory mode": lambda h: (h.tree / "instance").chmod(0o777),
    "symlink target": lambda h: ((h.tree / "venv/bin/python3").unlink(), (h.tree / "venv/bin/python3").symlink_to("gunicorn")),
    "external symlink target content": lambda h: (h.base / "usr/bin/python3.10").write_bytes(b"\x7fELF patched"),
    "new git-ignored file": lambda h: (h.tree / "instance/override.py").write_text("x = 1\n"),
    "new .pth file": lambda h: (h.tree / "venv/lib/python3.10/site-packages/zz-evil.pth").write_text("import evil\n"),
    "changed .pth file": lambda h: (h.tree / "venv/lib/python3.10/site-packages/distutils-precedence.pth").write_text("import x\n"),
    "new bytecode": lambda h: (h.tree / "app/__pycache__/extra.cpython-310.pyc").write_bytes(b"\0"),
    "removed file": lambda h: (h.tree / "instance/config.py").unlink(),
    "new symlink": lambda h: (h.tree / "app/link.py").symlink_to("/etc/hostname"),
    "runtime config mode": lambda h: (h.tree / ".env").chmod(0o644),
    "acl on a tree file": lambda h: h.update(lambda st: st["acls"].update({str(h.tree / "wsgi.py"): ["user:cthapp:rwx", "mask::rwx"]})),
    "acl on a gate artifact": lambda h: h.update(lambda st: st["acls"].update({str(h.private / "bin/cth_fallback.py"): ["user:nobody:rwx"]})),
    "gate script edited": lambda h: (h.private / "bin/cth_fallback.py").write_text("# replaced\n"),
    "fallback unit edited": lambda h: (h.units / fb.UNIT).write_text((h.units / fb.UNIT).read_text().replace("Restart=no", "Restart=always")),
    "timer unit edited": lambda h: (h.units / fb.RECHECK_TIMER).write_text("[Timer]\nOnCalendar=daily\n"),
    "allowed signers replaced": lambda h: h.allowed_signers("approver-key-1 "),
    "interpreter package changed": lambda h: h.update(lambda st: st["dpkg_modified"].append("python3.10-minimal")),
    "gate tool package changed": lambda h: h.update(lambda st: st["dpkg_modified"].append("openssh-client")),
    "interpreter package upgraded": lambda h: h.update(lambda st: st["versions"].update({"python3.10-minimal": "3.10.13-1"})),
    "shared library from another package": lambda h: h.update(lambda st: st["dpkg_owner"].update({"/lib/x86_64-linux-gnu/libc.so.6": "evil-libc:amd64"})),
    # dpkg --verify sees only files a package owns; these are owned by none (Codex review on PR #1983)
    "new stdlib sitecustomize": lambda h: (h.base / "usr/lib/python3.10/sitecustomize.py").write_text("import evil\n"),
    "new stdlib bytecode": lambda h: ((h.base / "usr/lib/python3.10/__pycache__").mkdir(exist_ok=True),
                                      (h.base / "usr/lib/python3.10/__pycache__/os.cpython-310.pyc").write_bytes(b"\0")),
    "unowned stdlib file changed": lambda h: (h.base / "usr/lib/python3.10/os.py").write_text("# os, patched\n"),
    "new stdlib symlink": lambda h: (h.base / "usr/lib/python3.10/evil.py").symlink_to("/etc/hostname"),
}


@pytest.mark.parametrize("name", sorted(MUTATIONS))
def test_e1_detects(host, name):
    if name == "file owner" and os.geteuid() != 0:
        pytest.skip("changing a file's owner needs root; the CI runner is not root")
    MUTATIONS[name](host)
    e1_fails(host)


def test_e1_drift_is_recorded_privately_with_its_first_path(host):
    (host.tree / "wsgi.py").write_text("import os\n")
    e1_fails(host)
    record = (host.private / "record.log").read_text()
    assert re.search(r"event=e1-drift result=FAIL entries_differing=2 first=\S*/wsgi.py", record)


def test_runtime_config_contents_are_not_covered(host):
    """Path, owner and mode only (f2 §VII.D.5.6 E1): a changed value is E3's business, never E1's."""
    manifest = (host.private / "manifest").read_text()
    line = next(ln for ln in manifest.splitlines() if ln.startswith("C "))
    assert line.split(" ")[1].endswith("/classroom-economy/.env") and "sha256=" not in line and "size=" not in line
    env = host.tree / ".env"
    env.write_text(env.read_text() + "OPTIONAL_THING=1\n")
    env.chmod(0o600)
    rc, out = host.run("eligibility")
    assert rc == 0, out


def test_unreadable_acl_tool_output_fails_closed(host):
    host.update(lambda st: st.update(getfacl_rc=1))
    e1_fails(host)


def test_ldd_unresolved_library_fails_closed(host):
    host.update(lambda st: st.update(ldd_default="\tlibmissing.so.1 => not found\n"))
    e1_fails(host)


def test_ldd_error_fails_closed(host):
    so = str(host.tree / "venv/lib/python3.10/site-packages/ext/_speedups.cpython-310-x86_64-linux-gnu.so")
    host.update(lambda st: st["ldd_rc"].update({so: 1}))
    e1_fails(host)


def test_library_owned_by_no_package_fails_closed(host):
    host.update(lambda st: st["dpkg_owner"].pop("/lib/x86_64-linux-gnu/libssl.so.3"))
    e1_fails(host)


def test_usrmerge_path_is_resolved_through_its_lib_form(host):
    lib = "\tlibz.so.1 => /usr/lib/x86_64-linux-gnu/libz.so.1 (0x00007f0000003000)\n"
    host.update(lambda st: (st.update(ldd_default=st["ldd_default"] + lib),
                            st["dpkg_owner"].update({"/lib/x86_64-linux-gnu/libz.so.1": "zlib1g:amd64"})))
    host.sign_manifest()
    rc, out = host.run("eligibility")
    assert rc == 0, out
    assert "P interpreter zlib1g:amd64 " in (host.private / "manifest").read_text()


def test_unsigned_manifest_fails_closed(host):
    (host.private / "manifest.sig").unlink()
    e1_fails(host)


def test_manifest_records_packages_and_gate_artifacts(host):
    m = (host.private / "manifest").read_text()
    assert "P interpreter python3.10-minimal 3.10.12-1~22.04" in m
    assert "P interpreter libpython3.10-stdlib:amd64 1.0-1" in m and "P interpreter libc6:amd64" in m
    assert "P interpreter libssl3:amd64" in m
    for pkg in ("systemd", "openssh-client", "dpkg", "acl", "libc-bin", "postgresql-client-16", "python3-minimal"):
        assert f"P gate-tool {pkg} " in m
    for f in host.h.gate_files():
        assert re.search(rf"^G {re.escape(f)} \S+ \S+ acl=none size=\d+ sha256=[0-9a-f]{{64}}$", m, re.M), f
    assert re.search(r"^F \S+/venv/lib/python3\.10/site-packages/distutils-precedence\.pth ", m, re.M)
    assert re.search(r"^F \S+/app/__pycache__/__init__\.cpython-310\.pyc ", m, re.M)
    assert re.search(r"^L \S+/venv/bin/python \S+ target=\S+ resolved=\S+/usr/bin/python3\.10 ext=", m, re.M)


@pytest.mark.parametrize("name", [".env.bak", ".env.production", ".git-credentials", ".pgpass"])
def test_credential_bearing_file_in_tree_refuses_manifest(host, name):
    (host.tree / "instance" / name).write_text("SECRET_KEY=synthetic-secret-key-Q8f3x1\n")
    rc, out = host.run("manifest", "--cutover-head", "0042_cutover")
    assert rc == 1 and "credential-bearing file" in out
    assert "synthetic-secret-key-Q8f3x1" not in out


def test_git_config_with_url_credentials_refuses_manifest(host):
    (host.tree / ".git/config").write_text('[remote "origin"]\n\turl = https://bot:ghp_tokenvalue@github.com/x/y.git\n')
    rc, out = host.run("manifest", "--cutover-head", "0042_cutover")
    assert rc == 1 and "URL credentials" in out and "ghp_tokenvalue" not in out


def test_interpreter_inside_the_tree_refuses(host):
    (host.tree / "venv/bin/python").unlink()
    (host.tree / "venv/bin/python").write_bytes(b"\x7fELF copy")
    rc, out = host.run("manifest", "--cutover-head", "0042_cutover")
    assert rc == 1 and "system python3.X" in out


def test_special_file_in_tree_refuses(host):
    os.mkfifo(host.tree / "instance/fifo")
    rc, out = host.run("manifest", "--cutover-head", "0042_cutover")
    assert rc == 1 and "not a file, directory or symlink" in out


def test_tree_reached_through_symlink_refuses(host, tmp_path):
    link = tmp_path / "tree-link"
    link.symlink_to(host.tree)
    host.h.tree = str(link)
    rc, out = host.run("manifest", "--cutover-head", "0042_cutover")
    assert rc == 1 and "symlink" in out


@pytest.mark.parametrize("head", ["", "0042 cutover", "x" * 65, "../etc"])
def test_cutover_head_validated(host, head):
    rc, out = host.run("manifest", "--cutover-head", head)
    assert rc == 1


# ---- E3: per-variable status only -------------------------------------------------------------------------------

def _set_prod(host, **values):
    prod = host.base / "opt/classroom-economy/.env"
    lines = [ln for ln in prod.read_text().splitlines() if ln.split("=", 1)[0] not in values]
    lines += [f"{k}={v}" for k, v in values.items() if v is not None]
    prod.write_text("\n".join(lines) + "\n")


def test_e3_reports_per_variable_status_and_nothing_else(host):
    _set_prod(host, PEPPER_KEY="rotated-value-123", AUDIT_HMAC_KEY=None)
    rc, out = host.run("eligibility")
    assert rc == 1
    e3 = [ln for ln in out.splitlines() if ln.startswith("eligibility: E3 ")]
    assert e3 == [f"eligibility: E3 {n} {'mismatch' if n == 'PEPPER_KEY' else 'missing' if n == 'AUDIT_HMAC_KEY' else 'match'}"
                  for n in fb.REQUIRED_VARS]
    assert out.splitlines()[-1] == "eligibility: FAIL E3: not every required variable matches"
    for text in host.written_artifacts():
        for v in list(SECRETS.values()) + ["rotated-value-123", DB_PASSWORD]:
            assert v not in text
            assert hashlib.sha256(v.encode()).hexdigest() not in text


def test_e3_in_the_gate_prints_no_per_variable_status(host):
    _set_prod(host, SECRET_KEY="another-value")
    host.authorize()
    where, out = host.start()
    assert where == "gate" and "check E3:" in out
    assert "SECRET_KEY" not in out                               # the journal is not root-only
    assert "variable=SECRET_KEY status=mismatch" in (host.private / "record.log").read_text()


@pytest.mark.parametrize("old,new,expected", [
    ("abc", "abc", "match"),
    ("abc", "abd", "mismatch"),
    ('"abc"', "abc", "match"),
    ("'abc'", '"abc"', "match"),
    ('"a\\nb"', '"a\\nb"', "mismatch"),        # escapes make the value uncertain: never a false match
    ('"${OTHER}x"', '"${OTHER}x"', "mismatch"),  # interpolation likewise
    ("'${OTHER}x'", "'${OTHER}x'", "mismatch"),  # python-dotenv expands inside single quotes too
    ("'$OTHER'", "'$OTHER'", "mismatch"),
    ("abc # comment", "abc", "mismatch"),
    ("", "abc", "missing"),
])
def test_e3_parsing_never_produces_a_false_match(host, old, new, expected):
    env = host.tree / ".env"
    env.write_text(env.read_text().replace("SECRET_KEY=synthetic-secret-key-Q8f3x1", f"SECRET_KEY={old}"))
    _set_prod(host, SECRET_KEY=new)
    status, _ = fb.e3_compare(host.h)
    assert status["SECRET_KEY"] == expected


def test_e3_duplicate_assignment_is_a_mismatch(host):
    env = host.tree / ".env"
    env.write_text(env.read_text() + "SECRET_KEY=synthetic-secret-key-Q8f3x1\n")
    assert fb.e3_compare(host.h)[0]["SECRET_KEY"] == "mismatch"


def test_database_password_reaches_psql_only_through_its_environment(host):
    rc, _ = host.run("eligibility")
    assert rc == 0
    psql = host.calls(tool="psql")
    assert psql and all(DB_PASSWORD not in " ".join(c["argv"]) and "postgresql://" not in " ".join(c["argv"]) for c in psql)
    assert [c["argv"][-1] for c in psql] == ["SELECT 1", "SELECT version_num FROM alembic_version"]


@pytest.mark.parametrize("url", ["mysql://u:p@h/db", "postgresql://u:p@h/db?options=-c%20x", "postgresql://u:p@h/", "postgresql://u:p@h:99999/db"])
def test_unusual_database_url_fails_closed(host, url):
    for cfg in (host.tree / ".env", host.base / "opt/classroom-economy/.env"):
        cfg.write_text(re.sub(r"DATABASE_URL=.*", f"DATABASE_URL={url}", cfg.read_text()))
    rc, out = host.run("eligibility")
    assert rc == 1 and "FAIL E3:" in out and "p@h" not in out


# ---- §VII.D.6.3 across a whole incident ------------------------------------------------------------------------

def test_no_credential_value_or_digest_in_anything_written(host):
    """A synthetic secret in both runtime configurations; every artifact of a full incident is scanned."""
    host.run("eligibility")
    host.authorize()
    assert host.start()[0] == "active"
    host.run("check")
    _set_prod(host, ENCRYPTION_KEY="rotated-encryption-key")
    host.run("check")                                    # forced exit, with E3 per-variable statuses recorded
    host.run("eligibility")
    texts = host.written_artifacts()
    assert any("variable=ENCRYPTION_KEY status=mismatch" in t for t in texts)
    for forbidden in host.forbidden_strings() + ["rotated-encryption-key",
                                                 hashlib.sha256(b"rotated-encryption-key").hexdigest()]:
        for text in texts:
            assert forbidden not in text


def test_private_artifacts_are_root_only(host):
    host.authorize()
    assert host.start()[0] == "active"
    for p in host.private.rglob("*"):
        if p.is_file() and not p.is_symlink():
            assert os.stat(p).st_uid == os.getuid() and os.stat(p).st_mode & 0o077 == 0, p


# ---- Copilot review on PR #1983 ---------------------------------------------------------------------------

def test_e1_refuses_a_symlink_to_a_directory_outside_the_tree(host, tmp_path):
    """Only the target's owner and mode could be recorded, not the code inside it."""
    outside = tmp_path / "outside-pkg"
    outside.mkdir()
    (outside / "__init__.py").write_text("x = 1\n")
    (host.tree / "venv/lib/python3.10/site-packages/linked_pkg").symlink_to(outside)
    with pytest.raises(fb.Refuse) as exc:
        fb.build_manifest(host.h, "0042_head")
    assert exc.value.check == "E1" and "outside the preserved tree" in exc.value.reason


def test_e1_refuses_a_symlinked_runtime_configuration_without_hashing_it(host, tmp_path):
    env = host.tree / ".env"
    real = tmp_path / "real.env"
    real.write_bytes(env.read_bytes())
    env.unlink()
    env.symlink_to(real)
    calls = []
    real_sha = fb.sha256_file
    try:
        fb.sha256_file = lambda p: (calls.append(p), real_sha(p))[1]
        with pytest.raises(fb.Refuse) as exc:
            fb.build_manifest(host.h, "0042_head")
    finally:
        fb.sha256_file = real_sha
    assert exc.value.check == "E1" and "symlink" in exc.value.reason
    assert str(real) not in [str(c) for c in calls]


@pytest.mark.parametrize("name", sorted(fb.REPLACED_ENV))
def test_environment_file_may_not_override_a_variable_the_unit_fixes(host, name):
    frag = host.units / fb.UNIT
    frag.write_text(frag.read_text().replace("[Service]\n", f"[Service]\nEnvironmentFile={host.tree}/.env\n"))
    env = host.tree / ".env"
    env.write_text(env.read_text() + f"{name}=/somewhere/else\n")
    with pytest.raises(fb.Refuse) as exc:
        fb.fixed_env_conflicts(host.h)
    assert name in exc.value.reason


def test_fixed_variable_in_the_configuration_is_fine_without_environment_file(host):
    env = host.tree / ".env"
    env.write_text(env.read_text() + "LOG_FILE=/root/classroom-economy/app.log\n")
    fb.fixed_env_conflicts(host.h)   # load_dotenv(override=False) never beats the unit's own Environment=


# ---- Codex review on PR #1983, second round ------------------------------------------------------------------

def test_e3_quoted_key_counts_as_a_duplicate(host):
    """python-dotenv reads 'SECRET_KEY'=x as SECRET_KEY, so a second quoted assignment must not be skipped."""
    env = host.tree / ".env"
    env.write_text(env.read_text() + "'SECRET_KEY'=different\n")
    assert fb.e3_compare(host.h)[0]["SECRET_KEY"] == "mismatch"


def test_e3_unparseable_assignment_refuses(host):
    env = host.tree / ".env"
    env.write_text(env.read_text() + "SECRET-KEY=different\n")
    with pytest.raises(fb.Refuse) as exc:
        fb.e3_compare(host.h)
    assert exc.value.check == "E3"


def test_database_url_with_two_hosts_refuses():
    with pytest.raises(fb.Refuse) as exc:
        fb.pg_env("postgresql://cth:pw@127.0.0.1:5432/cth?host=other-db")
    assert "host" in exc.value.reason


def test_database_url_with_only_a_query_host_is_used():
    env = fb.pg_env("postgresql://cth:pw@/cth?host=/var/run/postgresql")
    assert env["PGHOST"] == "/var/run/postgresql"


# ---- Codex review on PR #1983, third round ----------------------------------------------------------------------

def test_e1_records_the_content_behind_an_external_stdlib_symlink(host, tmp_path):
    """Debian links sitecustomize.py to /etc; a change behind the link must be drift."""
    target = tmp_path / "etc-sitecustomize.py"
    target.write_text("# site\n")
    (host.base / "usr/lib/python3.10/sitecustomize.py").symlink_to(target)
    before = fb.build_manifest(host.h, "0042_head")
    target.write_text("import evil\n")
    assert fb.build_manifest(host.h, "0042_head") != before


def test_e1_refuses_a_stdlib_symlink_to_an_outside_directory(host, tmp_path):
    outside = tmp_path / "pkg"
    outside.mkdir()
    (host.base / "usr/lib/python3.10/linked").symlink_to(outside)
    with pytest.raises(fb.Refuse) as exc:
        fb.build_manifest(host.h, "0042_head")
    assert "outside the standard library" in exc.value.reason


@pytest.mark.parametrize("name", ["PYTHONPATH", "PYTHONHOME", "LD_PRELOAD", "LD_LIBRARY_PATH", "PATH", "GUNICORN_CMD_ARGS"])
def test_environment_file_may_not_redirect_what_code_runs(host, name):
    frag = host.units / fb.UNIT
    frag.write_text(frag.read_text().replace("[Service]\n", f"[Service]\nEnvironmentFile={host.tree}/.env\n"))
    env = host.tree / ".env"
    env.write_text(env.read_text() + f"{name}=/outside/the/manifest\n")
    with pytest.raises(fb.Refuse) as exc:
        fb.fixed_env_conflicts(host.h)
    assert name in exc.value.reason


def test_e3_double_quoted_key_refuses(host):
    """python-dotenv keeps double quotes in a key, so "SECRET_KEY"=x is not SECRET_KEY: never a silent match."""
    env = host.tree / ".env"
    env.write_text(re.sub(r"(?m)^SECRET_KEY=", '"SECRET_KEY"=', env.read_text()))
    with pytest.raises(fb.Refuse):
        fb.e3_compare(host.h)


def test_e3_refuses_an_oversized_configuration(host):
    env = host.tree / ".env"
    env.write_text(env.read_text() + "#" + "x" * (1 << 20) + "\nSECRET_KEY=changed\n")
    with pytest.raises(fb.Refuse) as exc:
        fb.e3_compare(host.h)
    assert "larger than 1 MiB" in exc.value.reason


def test_readme_command_prefix_is_quoted():
    readme = (Path(fb.__file__).parent / "README.md").read_text()
    assert "F='/usr/bin/python3 -I -B /root/cth-fallback/bin/cth_fallback.py'" in readme


# ---- Codex review on PR #1983, fifth round ----------------------------------------------------------------------

@pytest.mark.parametrize("quote", ["'", '"'])
def test_e3_refuses_a_value_that_spans_lines(host, quote):
    """python-dotenv reads a quoted value across lines, so required names inside it are not assignments."""
    env = host.tree / ".env"
    env.write_text(f"UNRELATED={quote}\n" + env.read_text() + f"{quote}\n")
    with pytest.raises(fb.Refuse) as exc:
        fb.e3_compare(host.h)
    assert "more than one line" in exc.value.reason


def test_e3_accepts_an_escaped_quote_inside_a_one_line_value(host):
    env = host.tree / ".env"
    env.write_text(env.read_text() + "NOTE='it\\'s fine'\n")
    assert fb.e3_compare(host.h)[0]["SECRET_KEY"] == "match"


def test_e1_refuses_a_pth_that_adds_an_outside_import_path(host, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "helper.py").write_text("x = 1\n")
    (host.tree / "venv/lib/python3.10/site-packages/zz-extra.pth").write_text(f"{outside}\n")
    with pytest.raises(fb.Refuse) as exc:
        fb.build_manifest(host.h, "0042_head")
    assert "outside the preserved tree" in exc.value.reason


def test_e1_refuses_a_pth_naming_an_outside_path_that_does_not_exist_yet(host, tmp_path):
    (host.tree / "venv/lib/python3.10/site-packages/zz-extra.pth").write_text(f"{tmp_path / 'later'}\n")
    with pytest.raises(fb.Refuse):
        fb.build_manifest(host.h, "0042_head")


def test_e1_accepts_a_pth_with_import_lines_and_paths_inside_the_tree(host):
    site = host.tree / "venv/lib/python3.10/site-packages"
    (site / "inside").mkdir()
    (site / "zz-ok.pth").write_text("# comment\nimport os\ninside\n../../../../app\n")
    fb.build_manifest(host.h, "0042_head")


# ---- Codex review on PR #1983, sixth round ----------------------------------------------------------------------

@pytest.mark.parametrize("value", ["true", "True", " TRUE "])
def test_e1_refuses_a_venv_that_includes_system_site_packages(host, value):
    cfg = host.tree / "venv/pyvenv.cfg"
    cfg.write_text(cfg.read_text().replace("include-system-site-packages = false",
                                           f"include-system-site-packages ={value}"))
    with pytest.raises(fb.Refuse) as exc:
        fb.build_manifest(host.h, "0042_head")
    assert "system site-packages" in exc.value.reason


def test_e1_refuses_a_venv_with_no_pyvenv_cfg(host):
    (host.tree / "venv/pyvenv.cfg").unlink()
    with pytest.raises(fb.Refuse) as exc:
        fb.build_manifest(host.h, "0042_head")
    assert "pyvenv.cfg" in exc.value.reason


def test_e1_accepts_an_isolated_venv(host):
    fb.build_manifest(host.h, "0042_head")


def test_e1_refuses_a_standard_library_zip_on_the_import_path(host):
    """CPython searches <prefix>/lib/python310.zip ahead of the standard library, even in a venv."""
    (host.base / "usr/lib/python310.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    with pytest.raises(fb.Refuse) as exc:
        fb.build_manifest(host.h, "0042_head")
    assert "python310.zip" in exc.value.reason


@pytest.mark.parametrize("home", ["/opt/otherpython/bin", "", None])
def test_e1_refuses_a_venv_whose_home_is_not_the_system_interpreter(host, home, tmp_path):
    """`home` chooses the standard library CPython loads, so it must be the inventoried system installation."""
    cfg = host.tree / "venv/pyvenv.cfg"
    lines = [ln for ln in cfg.read_text().splitlines() if not ln.startswith("home")]
    if home is not None:
        lines.insert(0, f"home = {home}")
    cfg.write_text("\n".join(lines) + "\n")
    with pytest.raises(fb.Refuse) as exc:
        fb.build_manifest(host.h, "0042_head")
    assert "home" in exc.value.reason
