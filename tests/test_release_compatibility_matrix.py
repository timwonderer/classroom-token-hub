"""The release compatibility matrix in docs/self-hosting/upgrades.md agrees
with the real tags and migration chain.

``scripts/check_release_compatibility_matrix.py`` runs against the real tags in
CI (``check-migrations.yml``). These tests feed its pure ``check()`` and
``matrix_rows()`` each violation they exist to catch (SOP-TEST-003 §IX.A),
plus the real document.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from check_release_compatibility_matrix import (  # noqa: E402
    DOC, PENDING, SECTION_HEADING, check, matrix_rows, sole_head,
)

FILES = ["revision = 'aaaaaaaaaaaa'\ndown_revision = None\n",
         "revision = 'bbbbbbbbbbbb'\ndown_revision = 'aaaaaaaaaaaa'\n"]


def _check(**overrides):
    args = dict(
        rows=[("`v9.9.9`", "`bbbbbbbbbbbb`")],
        resolve_tag=lambda tag: "c" * 40,
        chain_head=lambda tag: "bbbbbbbbbbbb",
        tag_exists=lambda tag: False,
    )
    args.update(overrides)
    return check(**args)


def test_consistent_row_passes():
    assert _check() == []


def test_mutation_head_does_not_match_the_chain():
    problems = _check(chain_head=lambda tag: "cccccccccccc")
    assert problems == ["v9.9.9's migration chain head is 'cccccccccccc', "
                         "not the matrix's declared 'bbbbbbbbbbbb'"]


def test_mutation_tag_does_not_resolve():
    problems = _check(resolve_tag=lambda tag: None)
    assert problems == ["v9.9.9 is named in the matrix but does not resolve as a git tag"]


def test_mutation_row_names_no_head():
    problems = _check(rows=[("`v9.9.9`", "pending, see above")])
    assert problems == ["v9.9.9's row does not name exactly one Alembic head: 'pending, see above'"]


def test_mutation_row_names_two_tags():
    problems = _check(rows=[("`v9.9.9` or `v9.9.8`", "`bbbbbbbbbbbb`")])
    assert problems == ["row names more than one tag: '`v9.9.9` or `v9.9.8`'"]


def test_pending_row_with_no_real_tag_yet_passes():
    assert _check(rows=[(f"`v9.9.9` — {PENDING}", "`bbbbbbbbbbbb`")]) == []


def test_mutation_pending_row_whose_tag_now_exists():
    problems = _check(rows=[(f"`v9.9.9` — {PENDING}", "`bbbbbbbbbbbb`")], tag_exists=lambda tag: True)
    assert problems == [
        f"v9.9.9 is marked {PENDING!r} but the tag now exists; "
        "update the row (remove the marker and verify its head) instead of leaving it stale"
    ]


def test_row_naming_a_range_instead_of_one_tag_is_skipped():
    assert _check(rows=[("Before v2.5.0 (v2.0.0 – v2.4.5)", "Not tracked by this handbook.")]) == []


def test_sole_head_of_a_branched_history_is_none():
    assert sole_head(FILES + ["revision = 'cccccccccccc'\ndown_revision = 'aaaaaaaaaaaa'\n"]) is None


def test_matrix_rows_reads_only_the_declared_section():
    text = (
        f"# doc\n\n## Other section\n\n| x | y |\n| --- | --- |\n| should not be read | nope |\n\n"
        f"{SECTION_HEADING}\n\n"
        "| Tagged release | a | b | Expected Alembic head |\n"
        "| --- | --- | --- | --- |\n"
        "| `v1.0.0` | a | b | `aaaaaaaaaaaa` |\n\n"
        "## Next section\n\n"
        "| should not be read either | nope |\n"
    )
    assert matrix_rows(text) == [("`v1.0.0`", "`aaaaaaaaaaaa`")]


def test_real_matrix_has_rows_under_its_declared_heading():
    text = (ROOT / DOC).read_text(encoding="utf-8")
    assert SECTION_HEADING in text
    rows = matrix_rows(text)
    assert len(rows) >= 3
    assert any("v2.5.0" in tag for tag, _head in rows)
