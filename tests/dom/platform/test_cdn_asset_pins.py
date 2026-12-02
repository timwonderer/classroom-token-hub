"""Assets loaded from jsDelivr name a version, and EasyMDE is checked against a known hash.

EasyMDE was loaded as `npm/easymde/dist/...`, with no version and no SRI, on three teacher
pages and one student page: whatever npm next tagged `latest` would have run there, and the CSP
admits all of `cdn.jsdelivr.net`. It is now pinned to 2.21.0, the version that URL served, with
SRI hashes checked against the npm tarball's published integrity.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
TEMPLATES = REPO_ROOT / "templates"

# The package may be followed by a path or end the URL (jsDelivr serves the package's default file).
_JSDELIVR_NPM = re.compile(r"cdn\.jsdelivr\.net/npm/((?:@[^/\"'\s?#]+/)?[^/@\"'\s?#]+)(@[^/\"'\s?#]+)?(?=[/\"'\s?#]|$)")
_EASYMDE_TAG = re.compile(r"<(?:script|link)\b[^>]*cdn\.jsdelivr\.net/npm/easymde[^>]*>", re.IGNORECASE)
# Whole attribute names only: `data-integrity` supplies no SRI.
_SRI = re.compile(r"""(?<=\s)integrity=["']sha(?:384|512)-[A-Za-z0-9+/=]+["']""")
_CORS = re.compile(r"""(?<=\s)crossorigin=["']anonymous["']""")


def _unpinned_packages(source: str) -> list[str]:
    """jsDelivr npm packages referenced without `@<version>`. Pure over the text."""
    return [m.group(1) for m in _JSDELIVR_NPM.finditer(source) if not m.group(2)]


def _easymde_tags_without_sri(source: str) -> list[str]:
    return [tag for tag in _EASYMDE_TAG.findall(source) if not (_SRI.search(tag) and _CORS.search(tag))]


def _templates():
    return sorted(TEMPLATES.rglob("*.html"))


def test_every_jsdelivr_asset_names_a_version():
    offenders = {str(p.relative_to(REPO_ROOT)): found
                 for p in _templates() if (found := _unpinned_packages(p.read_text(encoding="utf-8")))}
    assert offenders == {}


def test_every_easymde_tag_carries_sri():
    offenders = {str(p.relative_to(REPO_ROOT)): found
                 for p in _templates() if (found := _easymde_tags_without_sri(p.read_text(encoding="utf-8")))}
    assert offenders == {}


def test_easymde_is_loaded_somewhere():
    # Guards the two tests above against passing because the tags moved out of reach.
    assert any(_EASYMDE_TAG.search(p.read_text(encoding="utf-8")) for p in _templates())


@pytest.mark.parametrize("source, package", [
    ('<script src="https://cdn.jsdelivr.net/npm/easymde/dist/easymde.min.js"></script>', "easymde"),
    ('<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/easymde/dist/easymde.min.css">', "easymde"),
    ("<script src='https://cdn.jsdelivr.net/npm/@scope/pkg/dist/x.js'></script>", "@scope/pkg"),
    ('<script src="https://cdn.jsdelivr.net/npm/jquery"></script>', "jquery"),
    ("<script src='https://cdn.jsdelivr.net/npm/@scope/pkg'></script>", "@scope/pkg"),
])
def test_guard_reports_an_unversioned_package(source, package):
    assert _unpinned_packages(source) == [package]


@pytest.mark.parametrize("source", [
    '<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>',
    '<script src="https://cdn.jsdelivr.net/npm/jquery@3.7.1"></script>',
    "<script src='https://cdn.jsdelivr.net/npm/@scope/pkg@1.2.3'></script>",
])
def test_guard_accepts_a_versioned_package(source):
    assert _unpinned_packages(source) == []


_PINNED = ('<script src="https://cdn.jsdelivr.net/npm/easymde@2.21.0/dist/easymde.min.js" '
           'integrity="sha384-abc=" crossorigin="anonymous"></script>')


def test_guard_accepts_easymde_with_sri():
    assert _easymde_tags_without_sri(_PINNED) == []


@pytest.mark.parametrize("tag", [
    '<script src="https://cdn.jsdelivr.net/npm/easymde@2.21.0/dist/easymde.min.js"></script>',
    '<script src="https://cdn.jsdelivr.net/npm/easymde@2.21.0/dist/easymde.min.js" crossorigin="anonymous"></script>',
    '<script src="https://cdn.jsdelivr.net/npm/easymde@2.21.0/dist/easymde.min.js" integrity="sha256-abc=" crossorigin="anonymous"></script>',
    '<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/easymde@2.21.0/dist/easymde.min.css" integrity="sha384-abc=">',
    _PINNED.replace(" integrity=", " data-integrity="),
    _PINNED.replace(" crossorigin=", " data-crossorigin="),
])
def test_guard_reports_easymde_without_sri(tag):
    assert len(_easymde_tags_without_sri(tag)) == 1
