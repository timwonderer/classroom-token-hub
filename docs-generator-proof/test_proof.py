"""Mutation proofs for the artifact gate and publication policy; no application/database fixtures."""
import json
from pathlib import Path

import pytest

from check import check
from build import CACHE, EDIT_URL, INSTALL_SUSPENDED, ROOT, SELF_HOSTING_ORDER, SITE, catalog_label, published_documents

# The built site is opt-in: the repository's full suite runs `pytest` on Ubuntu without
# bootstrapping Hugo (macOS-only), so these skip there and run after build.py locally.
requires_built_site = pytest.mark.skipif(
    not (CACHE / 'hugo/public/index.html').is_file(),
    reason='Hugo artifact not built; run docs-generator-proof/bootstrap.py and build.py first')


@requires_built_site
def test_shared_public_brand_sources_are_preserved():
    """Fail when the proof forks the shared CSS or drops public footer content."""
    import re
    site = CACHE / 'hugo'
    assert (site / 'static/assets/css/public.css').read_bytes() == (ROOT / 'github-pages/style.css').read_bytes()
    reference = re.search(r'<footer\b.*?</footer>', (ROOT / 'github-pages/learnmore.html').read_text(), re.S).group()
    actual = (site / 'layouts/_partials/footer.html').read_text()
    actual = re.sub(r'(<span id="current-year">)\d{4}(</span>)', r'\1\2', actual)
    assert actual == reference.replace('href="./', 'href="https://classroomtokenhub.com/')



@requires_built_site
def test_published_artifact_carries_no_theme_branding():
    """Hextra's favicons and manifest name another product; the CTH tab icon replaces them."""
    public = CACHE / 'hugo/public'
    leaked = [p.name for p in public.iterdir() if p.name.startswith(('favicon', 'android-chrome', 'apple-touch'))
              or p.name == 'site.webmanifest']
    assert leaked == []
    assert (public / 'assets/images/icon-192.png').read_bytes() == (ROOT / 'static/images/icon-192.png').read_bytes()
    assert 'href="/docs/assets/images/icon-192.png"' in (public / 'index.html').read_text()


@requires_built_site
def test_engineering_notes_are_not_published():
    """Engineering notes are not authorized for publication; neither pages nor links may ship."""
    public = CACHE / 'hugo/public'
    assert not (public / 'notes').exists()
    assert not any('/docs/notes/' in p.read_text() for p in public.rglob('*.html'))


def artifact(tmp_path):
    (tmp_path / 'index.html').write_text('<h1 id="home">Home</h1>')
    return tmp_path.resolve()


def test_valid_artifact(tmp_path):
    assert check(artifact(tmp_path), {'index.html'}, ['#home'])['failures'] == []


@pytest.mark.parametrize('ref', ['missing/', '#missing'])
def test_dead_link_or_fragment_is_rejected(tmp_path, ref):
    site = artifact(tmp_path)
    (site / 'index.html').write_text(f'<h1 id="home">Home</h1><a href="{ref}">Link</a>')
    assert check(site, {'index.html'}, ['#home'])['failures']


def test_unlinked_excluded_page_is_rejected(tmp_path):
    site = artifact(tmp_path)
    (site / 'user-guides').mkdir()
    (site / 'user-guides/index.html').write_text('<h1>Should never publish</h1>')
    assert any('Unexpected published' in x for x in check(site, {'index.html'}, ['#home'])['failures'])


def test_search_leak_is_rejected(tmp_path):
    assert check(artifact(tmp_path), {'index.html'}, ['ops/private/'])['failures']


def test_missing_canonical_edit_link_is_rejected(tmp_path):
    site = artifact(tmp_path)
    (site / 'SPEC/x').mkdir(parents=True)
    (site / 'SPEC/x/index.html').write_text('<h1 id="x">X</h1>')
    failures = check(site, {'index.html', 'SPEC/x/index.html'}, ['#home'], ['SPEC/x.md'])['failures']
    assert any('missing canonical edit link' in f for f in failures)


def test_document_missing_from_search_is_rejected(tmp_path):
    site = artifact(tmp_path)
    (site / 'SPEC/x').mkdir(parents=True)
    (site / 'SPEC/x/index.html').write_text(f'<h1 id="x">X</h1><a href="{EDIT_URL}SPEC/x.md">Edit</a>')
    expected = {'index.html', 'SPEC/x/index.html'}
    assert any('not in the search index' in f for f in check(site, expected, ['#home'], ['SPEC/x.md'])['failures'])
    assert check(site, expected, ['#home', 'SPEC/x/'], ['SPEC/x.md'])['failures'] == []


def test_heading_defects_warn_on_source_documents_and_fail_on_generated_pages(tmp_path):
    site = artifact(tmp_path)
    (site / 'SPEC/x').mkdir(parents=True)
    (site / 'SPEC/x/index.html').write_text(f'<h1 id="a">A</h1><h1 id="b">B</h1><a href="{EDIT_URL}SPEC/x.md">Edit</a>')
    (site / 'index.html').write_text('<h1 id="home">Home</h1><h3 id="skip">Skip</h3>')
    result = check(site, {'index.html', 'SPEC/x/index.html'}, ['#home', 'SPEC/x/'], ['SPEC/x.md'])
    assert result['warnings'] == ['SPEC/x/index.html: expected one h1, got 2']
    assert result['failures'] == ['index.html: heading level skip']

def test_missing_self_hosted_font_is_rejected(tmp_path):
    site = artifact(tmp_path)
    (site / 'fonts.css').write_text('@font-face {src: url(missing.woff2)}')
    assert any('CSS asset' in x for x in check(site, {'index.html'}, ['#home'])['failures'])


def test_publication_policy_excludes_new_working_state_and_user_guides(tmp_path):
    for name in ('INVARIANT/CORE/example.md', 'user-guides/help.md', 'ops/new.md',
                 'TRACKING/new.md', 'archive/old.md', 'unknown/new.md',
                 'TRACKING/DOCS_PLATFORM_ROADMAP.md',
                 'TRACKING/DOMAIN_IMPLEMENTATION_PLAN_TEMPLATE.md'):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('# Fixture')
    assert {p.as_posix() for p in published_documents(tmp_path)} == {
        'INVARIANT/CORE/example.md', 'TRACKING/DOMAIN_IMPLEMENTATION_PLAN_TEMPLATE.md'}


def test_symlinked_source_outside_the_tree_is_rejected(tmp_path):
    outside = tmp_path / 'private.md'
    outside.write_text('# Private')
    (tmp_path / 'docs/SPEC').mkdir(parents=True)
    (tmp_path / 'docs/SPEC/leak.md').symlink_to(outside)
    with pytest.raises(ValueError):
        published_documents(tmp_path / 'docs')


def test_catalog_labels_come_from_document_titles():
    """Filename-derived labels ("Pii", "Readme", stale names) give way to each document's h1."""
    assert catalog_label(Path('INVARIANT/ARCHITECTURE/INV-ARC-005_NO_PII.md'), 'INV-ARC-005: No PII Leakage') == 'INV-ARC-005 · No PII Leakage'
    assert catalog_label(Path('FEATURE-EXECUTION/FEAT-IDEN-006_PROVISION.md'), 'FEAT-IDEN-006 — Provision Student Seat') == 'FEAT-IDEN-006 · Provision Student Seat'
    assert catalog_label(Path('SOP/SOP-DB-001_Migration_Specifications.md'), 'Database Migration Specifications') == 'SOP-DB-001 · Database Migration Specifications'
    assert catalog_label(Path('self-hosting/README.md'), 'Self-hosting Classroom Token Hub') == 'Self-hosting Classroom Token Hub'


def test_self_hosting_order_lists_every_handbook_page_once():
    """The handbook's sidebar and pager follow SELF_HOSTING_ORDER; a page missing from it would sort by date."""
    pages = sorted(p.stem for p in (ROOT / 'docs/self-hosting').glob('*.md'))
    assert sorted(SELF_HOSTING_ORDER) == pages
    assert INSTALL_SUSPENDED <= set(SELF_HOSTING_ORDER)


def test_suspended_install_pages_are_withheld_and_restored_by_one_setting():
    """INSTALL_SUSPENDED alone decides whether the guided installation pages publish."""
    docs = ROOT / 'docs'
    withheld = {Path(f'self-hosting/{stem}.md') for stem in INSTALL_SUSPENDED}
    assert withheld.isdisjoint(published_documents(docs))
    assert withheld <= set(published_documents(docs, suspended=frozenset()))


def test_guided_installation_is_restored_only_on_an_unaffected_release():
    """Publishing the install pages again needs a fresh-install release outside the class-isolation range (< v2.7.3)."""
    if INSTALL_SUSPENDED:
        pytest.skip('guided installation is suspended')
    tag = json.loads((ROOT / 'migrations/fresh/supported_release.json').read_text())['tag']
    assert tuple(int(n) for n in tag.lstrip('v').split('.')) >= (2, 7, 3), tag
    # The handbook's own suspension caution goes when publication is restored, not after.
    for page in ('README.md', 'before-you-begin.md'):
        assert 'Installation instructions are suspended' not in (ROOT / 'docs/self-hosting' / page).read_text(), page


@requires_built_site
def test_withheld_install_pages_leave_only_redirects_to_the_notice():
    """While suspended, old install URLs redirect to the landing notice and are neither indexed nor linked on this site."""
    if not INSTALL_SUSPENDED:
        pytest.skip('guided installation is not suspended')
    public = SITE / 'public'
    assert 'id="installation-suspended"' in (public / 'self-hosting/index.html').read_text()
    search = next(public.glob('en.search-data.*.json')).read_text()
    for stem in INSTALL_SUSPENDED:
        redirect = (public / f'self-hosting/{stem}/index.html').read_text()
        assert 'noindex' in redirect and '#installation-suspended' in redirect, stem
        assert f'/self-hosting/{stem}/' not in search, stem
    landing = (public / 'self-hosting/index.html').read_text()
    for page in (public / 'self-hosting').rglob('index.html'):
        for stem in INSTALL_SUSPENDED:
            assert f'href="/docs/self-hosting/{stem}/' not in page.read_text(), (page, stem)
            if page.parent.name != stem:
                # Operator pages reach withheld steps only through their repository source; the landing page not at all.
                assert (f'blob/main/docs/self-hosting/{stem}.md' in landing) is False, stem
    recovery = (public / 'self-hosting/recovery/index.html').read_text()
    assert 'blob/main/docs/self-hosting/' in recovery


def test_document_layout_preserves_fenced_examples_and_moves_history_as_blocks():
    from document_layout import arrange_document

    example = '````markdown\n```\n> v1.1 (2026-09-06) Example\n## Amendment\n```\n````\n\n'
    heading = '# Sample\n\n'
    revision = '> [!NOTE]\n> **v1.2 (2026-10-14).** Clarification.\n'
    purpose = '## I. Purpose\n\nPurpose text.\n\n'
    amendment = '## II. Amendment\n\n### Revision procedure\n\nAmendment text.\n\n'
    appendix = '## III. Appendix\n\nAppendix text.\n'
    source = heading + example + revision + '\n' + purpose + amendment + appendix

    result = arrange_document(source, 'INV-ARC-000')

    assert result.startswith(heading + example + purpose)
    assert result.index(appendix) < result.index('## II. Amendment')
    assert result.endswith('## II. Amendment\n\n' + revision + '\n### Revision procedure\n\nAmendment text.\n')


def test_document_ids_sort_by_number_and_then_appendix_suffix():
    from build import document_order

    ids = ['DOM-POL-010', 'DOM-POL-001A', 'DOM-POL-002', 'DOM-POL-001']
    paths = [Path(f'DOMAIN/{ident}_Example.md') for ident in ids]
    assert [p.name.split('_')[0] for p in sorted(paths, key=document_order)] == [
        'DOM-POL-001', 'DOM-POL-001A', 'DOM-POL-002', 'DOM-POL-010',
    ]


@requires_built_site
def test_a_renamed_document_redirects_to_its_new_page():
    """An ordinary alias leads to the renamed document and never shows the suspended-installation notice."""
    folder = SITE / 'public/STANDARD_OPERATING_PROCEDURES/DEVOPS'
    new = 'SOP-DEV-002_CANONICAL_DOMAIN_CONSTRUCTION_AND_RECONSTRUCTION_WORKFLOW'
    redirect = (folder / 'SOP-DEV-002_CANONICAL_DOMAIN_RECONSTRUCTION_WORKFLOW/index.html').read_text()
    assert f'content="0; url=https://classroomtokenhub.com/docs/STANDARD_OPERATING_PROCEDURES/DEVOPS/{new}/"' in redirect
    assert (folder / new / 'index.html').is_file()
    assert 'suspended' not in redirect
