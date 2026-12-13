"""The release compatibility matrix agrees with release metadata (upgrades.md).

``scripts/check_release_compatibility_matrix.py`` runs against the real tags in CI
(``check-migrations.yml``). These tests feed its pure ``check()`` each violation it
exists to catch (SOP-TEST-003 §IX.A), plus the real document and checkout.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from check_release_compatibility_matrix import (  # noqa: E402
    COLUMNS, END, MATRIX_DOC, REGISTER, START, check, parse_revisions, read_register,
)

HEADER = "| " + " | ".join(COLUMNS) + " |\n|" + " --- |" * len(COLUMNS) + "\n"
PARENTS = {"aaaa": (), "bbbb": ("aaaa",), "cccc": ("bbbb",)}
EVIDENCE = "[record](x.md)"


def _row(version, state, upgrade, rollback, head, designation=None):
    if designation is None:
        designation = "**Not yet validated**" if state == "Pending" else f"**Supported** {EVIDENCE}"
    return f"| {version} | {state} | {designation} | {upgrade} | {rollback} | `{head}` | Restore a backup. |\n"


def _doc(*rows):
    return f"intro\n{START}\n{HEADER}{''.join(rows)}{END}\n"


GOOD_ROWS = (
    _row("v9.1.0", "Released", "**Unsupported** earlier", "**Unsupported** earlier", "aaaa"),
    _row("v9.2.0", "Released", f"**Supported** v9.1.0 {EVIDENCE}", f"**Supported** v9.1.0 {EVIDENCE}", "bbbb"),
    _row("v9.3.0", "Pending", "**Unverified** v9.2.0", "**None**: forward-only", "cccc"),
)


def _check(text=None, floor="v9.1.0", tags=("v9.1.0", "v9.2.0"), tag_heads=None, parents=None, forward_only=(),
           recommended=None, operating=None, documents=None):
    return check(
        _doc(*GOOD_ROWS) if text is None else text, floor, set(tags),
        {"v9.1.0": "aaaa", "v9.2.0": "bbbb"} if tag_heads is None else tag_heads,
        PARENTS if parents is None else parents, set(forward_only), recommended, operating, documents,
    )


def test_consistent_matrix_passes():
    assert _check() == []


def test_mutation_missing_markers():
    assert _check(text="no matrix here") == [f"{MATRIX_DOC} must contain the matrix markers exactly once"]


def test_mutation_wrong_floor():
    assert any("not the oldest supported release v9.0.0" in p for p in _check(floor="v9.0.0"))


def test_recommending_a_newer_release_keeps_older_supported_rows():
    assert _check(recommended="v9.2.0") == []


def test_mutation_recommended_release_older_than_support_floor():
    problems = _check(floor="v9.2.0", recommended="v9.1.0")
    assert any("older than the oldest supported release v9.2.0" in p for p in problems)


def test_mutation_new_tag_without_row():
    assert "tag v9.4.0 has no matrix row" in _check(tags=("v9.1.0", "v9.2.0", "v9.4.0"))


def test_mutation_tagged_release_still_pending():
    problems = _check(tags=("v9.1.0", "v9.2.0", "v9.3.0"), tag_heads={"v9.1.0": "aaaa", "v9.2.0": "bbbb", "v9.3.0": "cccc"})
    assert "v9.3.0 is tagged, so its row must be Released, not Pending" in problems


def test_mutation_head_differs_from_tag():
    problems = _check(tag_heads={"v9.1.0": "aaaa", "v9.2.0": "cccc"})
    assert "v9.2.0: matrix head bbbb differs from the tag's sole head cccc" in problems


def test_mutation_new_migration_without_matrix_update():
    parents = dict(PARENTS, dddd=("cccc",))
    assert any("pending head cccc differs from this checkout's sole head dddd" in p for p in _check(parents=parents))


def test_mutation_undefined_status_word():
    rows = list(GOOD_ROWS)
    rows[2] = _row("v9.3.0", "Pending", "**Compatible** v9.2.0", "**None**", "cccc")
    assert any("must start with one of" in p for p in _check(text=_doc(*rows)))


def test_mutation_supported_without_evidence():
    rows = list(GOOD_ROWS)
    rows[1] = _row("v9.2.0", "Released", "**Supported** v9.1.0", "**None**", "bbbb")
    assert any("needs an evidence link" in p for p in _check(text=_doc(*rows)))


def test_mutation_rollback_across_forward_only_revision():
    problems = _check(forward_only=("bbbb",))
    assert any("crosses forward-only revision(s) ['bbbb']" in p for p in problems)


def test_unverified_rollback_across_forward_only_is_also_refused():
    rows = list(GOOD_ROWS)
    rows[1] = _row("v9.2.0", "Released", f"**Supported** v9.1.0 {EVIDENCE}", "**Unverified** v9.1.0", "bbbb")
    assert any("crosses forward-only" in p for p in _check(text=_doc(*rows), forward_only=("bbbb",)))


def test_mutation_pending_row_not_last():
    rows = [GOOD_ROWS[0], GOOD_ROWS[2].replace("v9.3.0", "v9.1.5"), GOOD_ROWS[1]]
    assert any("only the last row may be Pending" in p for p in _check(text=_doc(*rows)))


def test_real_matrix_pending_head_matches_checkout():
    """The tag checks need full history and run in CI; the checkout checks run here too."""
    text = (ROOT / MATRIX_DOC).read_text(encoding="utf-8")
    parents = parse_revisions(p.read_text() for p in (ROOT / "migrations/versions").glob("*.py"))
    problems = check(text, "v2.5.0", set(), {}, parents, read_register(ROOT / REGISTER))
    assert not [p for p in problems if "tag" not in p and "Released" not in p and "head" in p], problems


def test_readme_links_the_one_matrix():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "docs/self-hosting/upgrades.md#release-compatibility-matrix" in readme
    assert START not in readme


def test_versions_in_evidence_links_are_not_rollback_targets():
    rows = list(GOOD_ROWS)
    rows[1] = _row("v9.2.0", "Released", f"**Supported** v9.1.0 {EVIDENCE}",
                   "**Supported** v9.1.0 ([record](audit-v1.0.0.md))", "bbbb")
    assert _check(text=_doc(*rows)) == []


def test_versions_in_explanatory_text_are_not_rollback_targets():
    rows = list(GOOD_ROWS)
    rows[1] = _row("v9.2.0", "Released", f"**Supported** v9.1.0 {EVIDENCE}",
                   f"**Supported** v9.1.0, previously v1.0.0 {EVIDENCE}", "bbbb")
    assert _check(text=_doc(*rows)) == []


def test_mutation_rollback_entry_without_named_target():
    rows = list(GOOD_ROWS)
    rows[1] = _row("v9.2.0", "Released", f"**Supported** v9.1.0 {EVIDENCE}",
                   f"**Supported** see {EVIDENCE}", "bbbb")
    assert any("must name its target" in p for p in _check(text=_doc(*rows)))


def _with_v92_designation(designation, state="Released"):
    rows = list(GOOD_ROWS)
    rows[1] = _row("v9.2.0", state, f"**Supported** v9.1.0 {EVIDENCE}", f"**Supported** v9.1.0 {EVIDENCE}",
                   "bbbb", designation)
    return _doc(*rows)


def test_released_row_may_be_not_yet_validated_or_withdrawn():
    """A tag is a software release; it confers no self-hosting designation (SOP-DEP-002 §VII.B.5)."""
    assert _check(text=_with_v92_designation("**Not yet validated**")) == []
    assert _check(text=_with_v92_designation("**Validation withdrawn**: see the notice")) == []


def test_mutation_undefined_designation():
    problems = _check(text=_with_v92_designation("**Validated** by production"))
    assert any("self-hosting designation must start with one of" in p for p in problems)


def test_mutation_supported_designation_without_evidence():
    problems = _check(text=_with_v92_designation("**Supported** because it was released"))
    assert any("Supported self-hosting designation needs an evidence link" in p for p in problems)


def test_mutation_pending_row_designated_supported():
    rows = list(GOOD_ROWS)
    rows[2] = _row("v9.3.0", "Pending", "**Unverified** v9.2.0", "**None**: forward-only", "cccc",
                   f"**Supported** {EVIDENCE}")
    assert any("untagged release is Not yet validated" in p for p in _check(text=_doc(*rows)))


def test_mutation_fresh_install_release_not_supported():
    problems = _check(text=_with_v92_designation("**Not yet validated**"), recommended="v9.2.0")
    assert any("supported fresh-install release" in p and "must be Supported" in p for p in problems)


def _named(version):
    return {"README.md": f"**Recommended release for running installations:** [{version}](x)"}


def test_operating_release_may_be_newer_and_not_yet_validated():
    """Recommending a release for operation validates nothing; its paths keep their statuses."""
    text = _with_v92_designation("**Not yet validated**")
    assert _check(text=text, operating="v9.2.0", documents=_named("v9.2.0")) == []


def test_mutation_operating_release_not_tagged_yet():
    """The release PR must not point operators at a release they cannot download yet."""
    problems = _check(operating="v9.3.0", documents=_named("v9.3.0"))
    assert any("v9.3.0 is not tagged yet" in p for p in problems)


def test_mutation_operating_release_without_row():
    assert any("v9.9.0 has no matrix row" in p for p in _check(operating="v9.9.0"))


def test_mutation_operating_release_withdrawn():
    problems = _check(text=_with_v92_designation("**Validation withdrawn**: see notice"), operating="v9.2.0")
    assert any("cannot be the recommended release for running installations" in p for p in problems)


def test_mutation_operating_release_older_than_fresh_install_release():
    problems = _check(recommended="v9.2.0", operating="v9.1.0")
    assert any("older than the supported fresh-install release" in p for p in problems)


def test_mutation_document_names_a_different_operating_release():
    problems = _check(operating="v9.2.0", documents=_named("v9.1.0"))
    assert any("must name v9.2.0 once" in p for p in problems)
