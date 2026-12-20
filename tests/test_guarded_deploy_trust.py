"""verify_trusted_tree: root refuses to consume anything cthapp could have written (SOP-TEST-003 §IX.A)."""
import getpass
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "infra/release-gate/guarded-deploy.sh"


def _gnu_tools():
    try:
        find = subprocess.run(["find", "--version"], capture_output=True, text=True).stdout
        stat = subprocess.run(["stat", "-c", "%U", "/"], capture_output=True)
    except OSError:
        return False
    return "GNU findutils" in find and stat.returncode == 0


pytestmark = pytest.mark.skipif(not _gnu_tools(), reason="needs GNU find and stat -c (runs on Ubuntu CI)")


def _funcs(*names):
    text = SCRIPT.read_text()
    fail = re.search(r"^fail\(\) .*$", text, re.M).group(0)
    one = lambda n: re.search(rf"^{n}\(\)[^\n]*(?:\{{\n.*?^\}}$|\}}$)", text, re.M | re.S).group(0)
    return fail + "\n" + "\n".join(one(n) for n in names)


FAKE_GETFACL = "#!/bin/sh\n{body}\n"


def _run(tree, getfacl="exit 0", with_getfacl=True, without=()):
    funcs = _funcs("acl_paths", "has_extended_acl", "trusted_entry", "trusted_external", "verify_trusted_tree")
    # A PATH holding only the tools the functions use, so "getfacl missing" holds on hosts that have it.
    bindir = tree.parent / "bin"
    bindir.mkdir(exist_ok=True)
    for tool in ("find", "stat", "sed", "head", "dirname", "realpath", "readlink", "tr"):
        if tool not in without and not (bindir / tool).exists():
            (bindir / tool).symlink_to(os.path.abspath(shutil.which(tool)))
    if with_getfacl:
        (bindir / "getfacl").write_text(FAKE_GETFACL.format(body=getfacl))
        (bindir / "getfacl").chmod(0o755)
    path = str(bindir)
    # TRUST_ROOT bounds the ancestor walk: pytest's temp dirs sit under /private/var or /tmp, which the test user does not own.
    env = {**os.environ, "APP_DIR": str(tree), "TRUSTED_OWNER": getpass.getuser(), "TRUST_ROOT": str(tree.parent), "PATH": path}
    return subprocess.run([shutil.which("bash"), "-c", f"{funcs}\nverify_trusted_tree"], env=env, capture_output=True, text=True)


@pytest.fixture
def tree(tmp_path):
    root = tmp_path.resolve() / "app"
    (root / "venv/bin").mkdir(parents=True)
    (root / "venv/bin/python").write_text("")
    (root / "venv/bin/python3").symlink_to("python")
    (root / "app.py").write_text("")
    for p in [root, *root.rglob("*")]:
        if not p.is_symlink():
            p.chmod(0o755)
    return root


def test_clean_tree_passes(tree):
    assert _run(tree).returncode == 0, _run(tree).stderr


def test_group_writable_file_fails(tree):
    (tree / "app.py").chmod(0o775)
    r = _run(tree)
    assert r.returncode != 0 and "app.py" in r.stderr


def test_world_writable_dir_fails(tree):
    (tree / "venv/bin").chmod(0o757)
    r = _run(tree)
    assert r.returncode != 0 and "venv/bin" in r.stderr


def test_symlink_outside_venv_fails(tree):
    (tree / "link").symlink_to("app.py")
    r = _run(tree)
    assert r.returncode != 0 and "link" in r.stderr


def test_venv_symlink_fails(tree, tmp_path):
    real = tmp_path / "realvenv"
    shutil.move(str(tree / "venv"), real)
    (tree / "venv").symlink_to(real)
    r = _run(tree)
    assert r.returncode != 0 and "venv" in r.stderr


def test_venv_symlink_escaping_to_missing_target_fails(tree):
    (tree / "venv/bin/evil").symlink_to("/nonexistent/python")
    r = _run(tree)
    assert r.returncode != 0 and "evil" in r.stderr


def test_app_dir_symlink_fails(tree, tmp_path):
    link = tmp_path / "applink"
    link.symlink_to(tree)
    assert _run(link).returncode != 0


@pytest.mark.skipif(os.geteuid() == 0, reason="needs a target owned by someone other than the trusted owner")
def test_venv_symlink_to_foreign_owned_file_fails(tree):
    (tree / "venv/bin/foreign").symlink_to("/etc/hosts")  # root-owned, we are not root
    r = _run(tree)
    assert r.returncode != 0 and "foreign" in r.stderr


def test_venv_symlink_to_trusted_file_outside_venv_passes(tree, tmp_path):
    ok = tmp_path / "system-python"
    ok.write_text("")
    ok.chmod(0o755)
    (tree / "venv/bin/sys").symlink_to(ok)
    assert _run(tree).returncode == 0


def test_external_symlink_target_writable_fails(tree, tmp_path):
    bad = tmp_path / "writable-lib"
    bad.write_text("")
    bad.chmod(0o775)
    (tree / "venv/bin/lib").symlink_to(bad)
    r = _run(tree)
    assert r.returncode != 0 and "lib" in r.stderr


def test_external_symlink_target_in_writable_dir_fails(tree, tmp_path):
    d = tmp_path / "shared"
    d.mkdir()
    f = d / "lib"
    f.write_text("")
    f.chmod(0o755)
    d.chmod(0o777)
    (tree / "venv/bin/lib").symlink_to(f)
    r = _run(tree)
    assert r.returncode != 0 and "lib" in r.stderr


def _hop_through_writable_dir(tmp_path):
    """A trusted final file reached through a link in a directory cthapp could write."""
    ok = tmp_path / "system-python"
    ok.write_text("")
    ok.chmod(0o755)
    run = tmp_path / "run"
    run.mkdir()
    (run / "python-link").symlink_to(ok)
    run.chmod(0o777)
    return run / "python-link"


def test_venv_symlink_through_writable_intermediate_link_fails(tree, tmp_path):
    (tree / "venv/bin/sys").symlink_to(_hop_through_writable_dir(tmp_path))
    r = _run(tree)
    assert r.returncode != 0 and "sys" in r.stderr


def test_interpreter_through_writable_intermediate_link_fails(tree, tmp_path):
    (tree / "venv/bin/python").unlink()
    (tree / "venv/bin/python").symlink_to(_hop_through_writable_dir(tmp_path))
    r = _run(tree)
    assert r.returncode != 0 and "untrusted: interpreter" in r.stderr


def test_trusted_multi_hop_and_venv_directory_links_pass(tree, tmp_path):
    ok = tmp_path / "system-python"
    ok.write_text("")
    ok.chmod(0o755)
    (tmp_path / "python3").symlink_to("system-python")         # relative hop in a trusted directory
    (tree / "venv/bin/sys").symlink_to(tmp_path / "python3")
    (tree / "venv/lib").mkdir(mode=0o755)
    (tree / "venv/lib64").symlink_to("lib")                     # venv-internal directory link
    r = _run(tree)
    assert r.returncode == 0, r.stderr


def test_venv_directory_link_outside_venv_fails(tree, tmp_path):
    d = tmp_path / "elsewhere"
    d.mkdir(mode=0o755)
    (tree / "venv/lib64").symlink_to(d)
    r = _run(tree)
    assert r.returncode != 0 and "lib64" in r.stderr


def test_interpreter_resolving_to_writable_external_file_fails(tree, tmp_path):
    py = tmp_path / "python-ext"
    py.write_text("")
    py.chmod(0o777)
    (tree / "venv/bin/python").unlink()
    (tree / "venv/bin/python").symlink_to(py)
    r = _run(tree)
    assert r.returncode != 0 and "untrusted: interpreter" in r.stderr


def test_deploy_grants_group_read_after_chmod():
    assert "chmod -R g+rX,g-w,o-rwx" in SCRIPT.read_text()


def test_deploy_runs_migrations_as_cthapp_after_ownership_and_pip_isolated():
    body = SCRIPT.read_text().split("do_deploy() {", 1)[1].split("\n}\n", 1)[0]
    mig = body.index("systemd-run")
    assert "-p User=cthapp" in body[mig:] and "db upgrade" in body[mig:]
    assert 'echo "cth-migrate identity uid=$(id -u) gid=$(id -g) groups=$(id -G)"; exec "$0" "$@"' in body[mig:]
    assert body[mig:].index("cth-migrate identity") < body[mig:].index("db upgrade")
    assert "-p CapabilityBoundingSet=" in body and "-p SupplementaryGroups" not in body
    assert not re.search(r"^\s*flask db upgrade", body, re.M)
    assert body.index("chown -hR root:cthapp") < body.index("chmod 0640") < mig
    assert body.rindex("verify_trusted_tree", 0, mig) > body.index("chmod 0640")
    assert 'venv/bin/python" -I -m pip install' in body and "activate" not in body
    assert "umask 022" in body and "unset PYTHONPATH" in body and "PIP_CONFIG_FILE=/dev/null" in body
    for cmd in ("fetch", "reset", "clean"):
        assert f"hardened_git {cmd}" in body
    assert "-c core.hooksPath=/dev/null" in SCRIPT.read_text() and "protocol.file.allow=never" in SCRIPT.read_text()


# ---- extended ACLs (getfacl is faked: runs without the acl package) -----------------------------

ACL_OUT = "# file: app.py\nuser::rw-\nuser:cthapp:rwx\ngroup::r--\nmask::rwx\nother::---\n"


# These fakes answer only the recursive tree scan; the interpreter walk's per-entry calls stay clean.
def test_acl_on_app_file_fails(tree):
    r = _run(tree, getfacl=f"case \"$*\" in *-R*) printf '%s' '{ACL_OUT}';; esac")
    assert r.returncode != 0 and "app.py has an extended ACL" in r.stderr


def test_getfacl_error_fails_closed(tree):
    r = _run(tree, getfacl='case "$*" in *-R*) echo boom >&2; exit 2;; esac')
    assert r.returncode != 0 and "getfacl failed" in r.stderr


def test_getfacl_error_on_interpreter_walk_fails_closed(tree):
    r = _run(tree, getfacl='case "$*" in *-R*) exit 0;; esac; exit 2')
    assert r.returncode != 0 and "untrusted: interpreter" in r.stderr


def test_missing_getfacl_fails(tree):
    r = _run(tree, with_getfacl=False)
    assert r.returncode != 0 and "acl tool missing" in r.stderr


def test_acl_on_external_symlink_target_fails(tree, tmp_path):
    ok = tmp_path / "system-python"
    ok.write_text("")
    ok.chmod(0o755)
    (tree / "venv/bin/sys").symlink_to(ok)
    # clean for the recursive tree scan, an ACL only on the external target
    r = _run(tree, getfacl=f'case "$*" in *-R*) exit 0;; *system-python*) printf "# file: %s\\nuser:cthapp:rwx\\n" "$4";; esac')
    assert r.returncode != 0 and "sys" in r.stderr


def test_acl_parser_reports_only_file_headers():
    script = _funcs("acl_paths") + "\nacl_paths"
    run = lambda text: subprocess.run(["bash", "-c", script], input=text, capture_output=True, text=True).stdout
    assert run(ACL_OUT) == "app.py\n"
    assert run("") == ""
    assert run("user:cthapp:rwx\n") == ""   # an entry line alone is not a path header


# ---- repo git config ---------------------------------------------------------------------------

def _git_violations(names):
    script = _funcs("git_config_violations") + "\ngit_config_violations"
    return subprocess.run(["bash", "-c", script], input=names, capture_output=True, text=True).stdout.split()


@pytest.mark.parametrize("name", [
    "core.hookspath", "core.fsmonitor", "core.sshcommand", "core.pager", "core.editor",
    "filter.lfs.smudge", "diff.word.textconv", "uploadpack.packobjectshook",
    "include.path", "includeif.gitdir:/x/.path",
])
def test_git_config_dangerous_key_reported(name):
    assert _git_violations(f"core.repositoryformatversion\nremote.origin.url\n{name}\n") == [name]


def test_git_config_clean_and_near_misses_pass():
    clean = "core.repositoryformatversion\ncore.bare\nremote.origin.url\nremote.origin.fetch\nbranch.main.remote\ndiff.renames\ncore.hookspathx\n"
    assert _git_violations(clean) == []


@pytest.mark.parametrize("tool", ["find", "stat", "realpath", "readlink"])
def test_missing_required_tool_fails_closed(tree, tool):
    r = _run(tree, without=(tool,))
    assert r.returncode != 0 and f"required tool {tool} missing" in r.stderr


def test_find_failure_fails_closed_with_message(tree):
    # find exists (passes the tool check) but errors: must not be read as "nothing bad found".
    r = _run(tree, getfacl="exit 0")
    assert r.returncode == 0
    bindir = tree.parent / "bin"
    real = (bindir / "find").resolve()
    (bindir / "find").unlink()
    (bindir / "find").write_text(f"#!/bin/sh\n[ \"$1\" = --version ] && exec {real} \"$@\"\necho boom >&2\nexit 2\n")
    (bindir / "find").chmod(0o755)
    r = _run(tree)
    assert r.returncode != 0 and "find failed" in r.stderr


def test_stat_failure_in_trusted_external_is_untrusted(tree, tmp_path):
    ext = tmp_path / "ext"
    ext.write_text("")
    ext.chmod(0o644)
    bindir = tree.parent / "bin"
    bindir.mkdir(exist_ok=True)
    (bindir / "stat").write_text("#!/bin/sh\nexit 1\n")
    (bindir / "stat").chmod(0o755)
    funcs = _funcs("acl_paths", "has_extended_acl", "trusted_entry", "trusted_external")
    env = {**os.environ, "TRUSTED_OWNER": getpass.getuser(), "TRUST_ROOT": str(tmp_path), "PATH": str(bindir) + ":/usr/bin:/bin"}
    r = subprocess.run([shutil.which("bash"), "-c", f'{funcs}\ntrusted_external "{ext}"'], env=env)
    assert r.returncode != 0
