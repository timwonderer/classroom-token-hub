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


def _run(tree):
    text = SCRIPT.read_text()
    fail = re.search(r"^fail\(\) .*$", text, re.M).group(0)
    funcs = "\n".join(re.search(rf"^{n}\(\) \{{.*?^\}}$", text, re.M | re.S).group(0)
                      for n in ("trusted_external", "verify_trusted_tree"))
    # TRUST_ROOT bounds the ancestor walk: pytest's temp dirs sit under /private/var or /tmp, which the test user does not own.
    env = {**os.environ, "APP_DIR": str(tree), "TRUSTED_OWNER": getpass.getuser(), "TRUST_ROOT": str(tree.parent)}
    return subprocess.run(["bash", "-c", f"{fail}\n{funcs}\nverify_trusted_tree"], env=env, capture_output=True, text=True)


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
